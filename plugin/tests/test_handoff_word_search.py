"""SPK-694: every call hand-off waited the whole 1.2 s word-search budget before routing started.

Each word's full-text hits were joined back to their message rows to keep only the person's own
recent lines in the offered chats; a common word has tens of thousands of recent hits on a large
history, so the join alone ran 0.5-1.3 s per word. Those lines are now read once when the call
starts and each word is matched from the index's row ids only. Invented chats only."""
from __future__ import annotations

import sqlite3
import time

from speakeasy import continuity

from test_thread_routing import workspace

ASK = "keep going on the thread routing fix"


def _rows_read(monkeypatch) -> list[int]:
    """Count every message row a word search reads (a cold page each on a large history)."""
    seen: list[int] = []
    real_open = continuity._open

    def counting_open(path):
        db = real_open(path)
        if db is not None:
            db.create_function("row_read", 1, lambda i: seen.append(i) or 1)
        return db
    monkeypatch.setattr(continuity, "_open", counting_open)
    monkeypatch.setattr(continuity, "_HUMAN", continuity._HUMAN + " AND row_read(m.id) = 1")
    return seen


def test_a_prepared_call_searches_words_without_reading_message_rows(tmp_path, monkeypatch):
    db = workspace(tmp_path)
    base = continuity.prepare(db)
    assert base is not None and base.human, "the call start reads the person's own lines once"
    seen = _rows_read(monkeypatch)
    warm = continuity.conversations_with_context(db, ASK, base=base)
    assert seen == [], f"the word search read {len(seen)} message rows on the user's wait"
    cold = continuity.conversations_with_context(db, ASK)   # the old way: reads rows, same answer
    assert seen, "the unprepared search should still filter rows"
    assert [(c.conv.session_id, c.hits) for c in warm] == [(c.conv.session_id, c.hits) for c in cold]
    assert {c.conv.session_id: c.hits for c in warm}["s_build"] >= continuity.MIN_SCORE


def test_assistant_and_machine_lines_never_count_as_the_persons_words(tmp_path):
    db = workspace(tmp_path)
    con = sqlite3.connect(db)
    con.executemany("INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)",
                    [("s_trip", "assistant", "zanzibarish zanzibarish", None, time.time() - 50),
                     ("s_trip", "user", "[SYSTEM: zanzibarish notice]", None, time.time() - 40)])
    con.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
    con.commit()
    con.close()
    base = continuity.prepare(db)
    found = continuity.conversations_with_context(db, "zanzibarish plans", base=base)
    assert {c.conv.session_id: c.hits for c in found}.get("s_trip", 0) == 0


def test_a_message_sent_after_the_call_started_still_counts(tmp_path):
    db = workspace(tmp_path)
    base = continuity.prepare(db)
    con = sqlite3.connect(db)
    con.execute("INSERT INTO messages (session_id, role, content, tool_calls, timestamp) VALUES (?,?,?,?,?)",
                ("s_trip", "user", "[sam] the quokkaville ferry and the quokkaville museum", None, time.time() - 5))
    con.execute("INSERT INTO messages_fts(messages_fts) VALUES ('rebuild')")
    con.commit()
    con.close()
    found = continuity.conversations_with_context(db, "quokkaville ferry times", base=base)
    assert {c.conv.session_id: c.hits for c in found}["s_trip"] >= continuity.MIN_SCORE


def test_a_prepared_call_without_a_full_text_index_still_matches(tmp_path):
    db = workspace(tmp_path, fts=False)
    base = continuity.prepare(db)
    found = continuity.conversations_with_context(db, ASK, base=base)
    assert {c.conv.session_id: c.hits for c in found}["s_build"] >= continuity.MIN_SCORE


def test_too_many_lines_to_hold_falls_back_to_the_row_search(tmp_path, monkeypatch):
    db = workspace(tmp_path)
    monkeypatch.setattr(continuity, "HUMAN_MAX", 1)
    base = continuity.prepare(db)
    assert base is not None and base.human is None
    found = continuity.conversations_with_context(db, ASK, base=base)
    assert {c.conv.session_id: c.hits for c in found}["s_build"] >= continuity.MIN_SCORE

"""SPK-407: a job Home's chat started says in the thread when it is done, unprompted.

Before: every assistant row in Home's thread was written inside a user turn, and nothing called into
HomeChat when a job settled, so a job that finished with nothing newer sent only changed its card in
place ("it forgot to let me know"). Now the store's settle listener posts one short assistant line
under the message that started the job: the job's own answer in a sentence or two, linked to its card.
Exactly one per run, also across a repeated final event or a restart; none when the answer was
already opened or heard on a call. Invented data only; the coordinator and Hermes are faked."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from fakes import http, locked_db, wait_for
from speakeasy import home_chat as HC
from test_home_chat import coordinator, post, stream
from test_push import relay  # noqa: F401  (fixture: the fake push relay)

SPOKEN = "Riverside Beans opens at 6 and stays quiet until nine. Second sentence here. A third one."
ASK = {"reply": "Let me find you a quiet cafe.", "action": "start",
       "request": "Find a quiet cafe near the river that opens early"}


def assistant_rows(service, run_id):
    """Every assistant row in Home's thread linked to this run (the turn's reply and any later line)."""
    with locked_db(service.store) as db:
        rows = db.execute(
            "SELECT id, text, reply_to, at FROM home_messages WHERE role='assistant' AND run_id=? ORDER BY at, rowid",
            (run_id,)).fetchall()
    return [dict(zip(("id", "text", "reply_to", "at"), r)) for r in rows]


def finish_lines(service, run_id):
    return [r for r in assistant_rows(service, run_id) if "Riverside Beans" in r["text"] or "stopped" in r["text"]
            or "question" in r["text"].lower()]


def start_held(server, service, hermes, client_id="c_cafe"):
    """A Home message starts a job that keeps running until the test finishes it."""
    hermes.hold = True
    hermes.responder = lambda prompt, sid: f"Found one.\nDONE: Cafe found\nSPOKEN: {SPOKEN}"
    coordinator(service, ASK)
    status, body = post(server, {"text": "find me a quiet cafe near the river, early", "client_id": client_id})
    # Under load the turn may answer "pending" (its acknowledgement went up first): wait for the whole
    # turn (reply posted, job started, every row linked) before anything is compared.
    assert status == 200 and body["action"] in {"start", "pending"}, body
    mid = body["message"]["id"][2:]
    wait_for(lambda: not service.home_chat.pending("m:" + mid), timeout=60)
    row = service.home_chat._rows("WHERE id=?", (mid,), limit=1)[0]
    assert row["action"] == "start" and row["run_id"], row
    run_id = row["run_id"]
    wait_for(lambda: run_id in hermes.runs)
    return run_id, mid


def finish(service, hermes, run_id):
    hermes.runs[run_id]["status"] = "completed"
    hermes.runs[run_id]["done"].set()
    key = service.store.key_for_run(run_id)
    wait_for(lambda: service.store.run_status(key) == "completed")
    return key


def test_a_home_job_that_finishes_says_so_once_in_the_thread(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, user_id = start_held(server, service, hermes)
    before = assistant_rows(service, run_id)
    assert not [r for r in before if "Riverside" in r["text"]]
    key = finish(service, hermes, run_id)

    # No further user turn: the thread gets one new assistant row for the job, with its answer.
    new = wait_for(lambda: [r for r in assistant_rows(service, run_id) if r["id"] not in {b["id"] for b in before}])
    assert len(new) == 1, new
    line = new[0]
    # SPK-648: the job sent no card, so its whole answer (here the fuller spoken one) is the line.
    assert line["text"] == SPOKEN
    assert line["reply_to"] == user_id                     # under the message that started it
    # A repeated final event, a second listener call and a restart never add a second line.
    service.store.settle(key, "completed", result={"spoken": "Something else."})
    service.home_chat.note_settled(key, "completed")
    HC.HomeChat(service)
    service.home_chat = HC.HomeChat(service)
    service.home_chat.deliver_due(time.time() + 10_000)
    after = [r for r in assistant_rows(service, run_id) if r["id"] not in {b["id"] for b in before}]
    assert [r["id"] for r in after] == [line["id"]]
    # It reaches the phone as the job's answer line (SPK-314's id and shape): tied to its card (a tap
    # opens the job), not a reply of any exchange, and only once at the bottom.
    entries = stream(server)
    mine = [e for e in entries if e["id"] == f"d:{run_id}"]
    assert len(mine) == 1 and mine[0]["answer"] is True and mine[0]["run_id"] == run_id
    assert mine[0]["text"] == line["text"] and mine[0]["role"] == "assistant"
    card = next(e for e in entries if e["kind"] == "card" and e["id"] == f"c:{run_id}")
    assert mine[0]["item_id"] == card["item_id"]
    assert mine[0]["reply_to"] == "m:" + user_id
    assert entries.index(card) < entries.index(mine[0])


def test_a_newer_message_while_it_ran_still_gets_one_line_at_the_bottom(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    coordinator(service, {"reply": "Ha, fair.", "action": "none"})
    post(server, {"text": "coffee is life", "client_id": "c_chat"})
    finish(service, hermes, run_id)
    wait_for(lambda: finish_lines(service, run_id))
    entries = stream(server)
    bottom = [e for e in entries if e.get("run_id") == run_id and e.get("answer")]
    # One line: the stored one (the job's spoken words), in place of SPK-314's made-up one (its headline).
    assert len(bottom) == 1 and bottom[0]["id"] == f"d:{run_id}", bottom
    assert bottom[0]["text"].endswith("A third one.")   # SPK-648: the whole answer (no card)
    assert entries[-1]["id"] == bottom[0]["id"]


def test_after_its_grace_the_line_goes_up_though_the_chat_worker_marked_it_told(server, service, hermes):
    """The trap: a typed chat's worker marks each answer it relays as spoken (runs.seen), the moment
    the job finishes. That is not you hearing it, so the line still goes up after the grace."""
    chat = service.home_chat
    now = [time.time()]
    chat.clock = lambda: now[0]
    # Exercise delayed delivery of legacy rows independently of the new instant written path.
    chat._finish_grace = lambda status: 600
    run_id, _ = start_held(server, service, hermes)
    key = finish(service, hermes, run_id)
    wait_for(lambda: _state(service, run_id) == "due" and service.store.is_seen(key))
    assert chat.deliver_due() == [] and not finish_lines(service, run_id)   # still in its grace
    now[0] += 601
    assert chat.deliver_due() == [run_id]
    assert len(finish_lines(service, run_id)) == 1


def test_an_answer_opened_or_heard_on_the_call_before_the_line_lands_gets_none(server, service, hermes, monkeypatch):
    chat = service.home_chat
    now = [time.time()]
    chat.clock = lambda: now[0]
    # Exercise delayed delivery of legacy rows independently of the new instant written path.
    chat._finish_grace = lambda status: 600
    opened, _ = start_held(server, service, hermes, "c_open")
    finish(service, hermes, opened)
    wait_for(lambda: chat.deliver_due() == [] and _state(service, opened) == "due")
    status, body = http(server.base_url, "POST", f"/voice/tasks/{opened}/seen", {}, server.token)
    assert status == 200 and body["seen"] is True             # opened in the app
    heard, _ = start_held(server, service, hermes, "c_heard")
    key = finish(service, hermes, heard)
    wait_for(lambda: _state(service, heard) == "due")
    # A voice call followed the job and read its answer out, then ended before the line came due
    # (calls.talking_about(spoke=True) records it in the call's spoken_tasks).
    told = float(service.store.run_row(key)["settled_at"]) + 5
    ended = SimpleNamespace(lock=threading.Lock(), runs={"t_cafe": SimpleNamespace(idem_key=key)},
                            interaction_id="vi_call_1", spoken_tasks={"t_cafe": told}, call_closed=True)
    monkeypatch.setattr(service, "interactions", {"vi_call_1": ended})
    now[0] += 601
    assert chat.deliver_due() == []
    monkeypatch.undo()
    assert not finish_lines(service, opened) and not finish_lines(service, heard)
    assert _state(service, opened) == _state(service, heard) == "skipped"


def test_a_line_due_while_the_plugin_was_down_goes_up_once_after_the_restart(server, service, hermes):
    chat = service.home_chat
    # Exercise delayed delivery of legacy rows independently of the new instant written path.
    chat._finish_grace = lambda status: 600
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: _state(service, run_id) == "due")
    assert not finish_lines(service, run_id)                   # still in its grace
    later = time.time() + 601
    HC.HomeChat(service, clock=lambda: later)                  # the restart: its timer was lost
    HC.HomeChat(service, clock=lambda: later)
    wait_for(lambda: _state(service, run_id) == "posted")      # each new HomeChat re-arms a timer
    time.sleep(1.5)                                            # both timers have fired
    assert len(finish_lines(service, run_id)) == 1


def test_a_status_asked_on_a_call_while_it_ran_is_not_hearing_its_answer(server, service, hermes, monkeypatch):
    """calls.answer_status ("how's it going?") also lands in spoken_tasks, before the job finished."""
    chat = service.home_chat
    now = [time.time()]
    chat.clock = lambda: now[0]
    # Exercise delayed delivery of legacy rows independently of the new instant written path.
    chat._finish_grace = lambda status: 600
    run_id, _ = start_held(server, service, hermes)
    key = service.store.key_for_run(run_id)
    asked = time.time()
    time.sleep(1.2)
    finish(service, hermes, run_id)
    wait_for(lambda: _state(service, run_id) == "due")
    ended = SimpleNamespace(lock=threading.Lock(), runs={"t_cafe": SimpleNamespace(idem_key=key)},
                            interaction_id="vi_call_4", spoken_tasks={"t_cafe": asked}, call_closed=True)
    monkeypatch.setattr(service, "interactions", {"vi_call_4": ended})
    now[0] += 601
    assert chat.deliver_due() == [run_id]
    monkeypatch.undo()
    assert len(finish_lines(service, run_id)) == 1


def test_a_reply_to_the_line_after_its_card_left_home_quotes_the_job(server, service, hermes, monkeypatch):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: finish_lines(service, run_id))
    monkeypatch.setattr(service.now_model, "build", lambda **kw: {"items": []})   # the card is gone
    quote = service.home_chat._quote(f"d:{run_id}")
    title = service.store.title(service.store.key_for_run(run_id))
    assert quote == {"id": f"r:{run_id}", "role": "card", "text": title or "A job", "run_id": run_id}


def test_a_live_call_following_the_job_gets_longer_to_tell_it(server, service, hermes, monkeypatch):
    chat = service.home_chat
    now = [time.time()]
    chat.clock = lambda: now[0]
    # Exercise delayed delivery of legacy rows independently of the new instant written path.
    chat._finish_grace = lambda status: 600
    chat.done_call_grace_s = 900
    run_id, _ = start_held(server, service, hermes)
    key = finish(service, hermes, run_id)
    wait_for(lambda: _state(service, run_id) == "due")
    call = SimpleNamespace(lock=threading.Lock(), runs={"t_cafe": SimpleNamespace(idem_key=key)},
                           focus_task_id=None, talking_about=None, talking_at=0.0, interaction_id="vi_call_2",
                           spoken_tasks={})
    monkeypatch.setattr(service.now_model, "live_call", lambda: call)   # the call follows it, hasn't told it
    now[0] += 601
    assert chat.deliver_due() == [] and _state(service, run_id) == "due"   # waits for the voice
    now[0] += 400                                             # past settled_at + 900 s (settled_at is real time)
    assert chat.deliver_due() == [run_id]                     # never told on the call: the line goes up
    assert len(finish_lines(service, run_id)) == 1


def test_a_failed_job_says_it_stopped(server, service, hermes):
    """It fails at once: the run settles before the turn links its message to it (_if_settled)."""
    service.home_chat.done_grace_s = 0
    hermes.fail_with = "the provider refused the request"
    coordinator(service, ASK)
    status, body = post(server, {"text": "find me a quiet cafe near the river, early", "client_id": "c_fail"})
    assert status == 200, body
    mid = body["message"]["id"][2:]
    wait_for(lambda: not service.home_chat.pending("m:" + mid), timeout=60)
    run_id = service.home_chat._rows("WHERE id=?", (mid,), limit=1)[0]["run_id"]
    assert run_id
    lines = wait_for(lambda: [r for r in assistant_rows(service, run_id) if "stopped before finishing" in r["text"]])
    assert len(lines) == 1
    from speakeasy.home_words import short_title
    title = service.store.title(service.store.key_for_run(run_id))
    name = (short_title(title) or title) if title else None   # the card's own short title
    assert lines[0]["text"].startswith(f"{name} stopped before finishing." if name else "It stopped before finishing.")


def test_an_interrupted_line_is_corrected_in_place_when_the_real_result_lands(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    key = service.store.key_for_run(run_id)
    service.store.settle(key, "interrupted", result=None)      # the startup sweep's guess
    first = wait_for(lambda: finish_lines(service, run_id))
    assert len(first) == 1 and "stopped before finishing. Speakeasy restarted" in first[0]["text"]
    service.store.settle(key, "completed", result={"spoken": SPOKEN})   # Hermes' own final event
    fixed = wait_for(lambda: [r for r in finish_lines(service, run_id) if "Riverside" in r["text"]])
    assert [r["id"] for r in finish_lines(service, run_id)] == [first[0]["id"]] == [fixed[0]["id"]]


def test_a_job_that_asks_says_its_question(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    key = service.store.key_for_run(run_id)
    service.store.settle(key, "completed", result={
        "spoken": "Two cafes fit.", "question": {"question": "Do you want outdoor seating?",
                                                 "options": [{"text": "Yes"}, {"text": "No"}]}})
    lines = wait_for(lambda: finish_lines(service, run_id))
    assert len(lines) == 1 and lines[0]["text"].endswith("has a question before it goes on: Do you want outdoor seating?")


def test_a_call_continuing_a_home_job_posts_nothing_on_home(server, service, hermes):
    """A call's spoken choice card on a Home job (record_finished_run(about=...)) is the call's: its
    question is asked by the voice, not posted into Home's thread."""
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    parent = finish(service, hermes, run_id)
    wait_for(lambda: finish_lines(service, run_id))
    service.store.record_finished_run("call_choice_1", "vi_call_3", "d_choice", "Pick a cafe",
                                      {"spoken": "Which one?", "question": {"question": "Which cafe?"}}, about=parent)
    time.sleep(0.3)
    with locked_db(service.store) as db:
        rows = db.execute("SELECT run_id FROM home_done").fetchall()
    assert [r[0] for r in rows] == [run_id]


def test_a_stopped_job_or_one_started_elsewhere_gets_no_line(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    key = service.store.key_for_run(run_id)
    service.store.settle(key, "cancelled", result=None)        # you stopped it: the reply already said so
    hermes.hold = False
    status, other = http(server.base_url, "POST", "/voice/work", {"text": "Plan the tomato beds"}, server.token)
    assert status in (200, 202), other
    other_key = wait_for(lambda: service.store.key_for_run(other["run_id"]))
    wait_for(lambda: service.store.run_status(other_key) == "completed")
    time.sleep(0.3)
    with locked_db(service.store) as db:
        n = db.execute("SELECT count(*) FROM home_done").fetchone()[0]
        posted = db.execute("SELECT count(*) FROM home_messages WHERE part='done'").fetchone()[0]
    assert posted == 0 and n == 0


def test_a_retried_send_still_gets_the_coordinators_reply_not_the_finish_line(server, service, hermes):
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: finish_lines(service, run_id))
    again = post(server, {"text": "find me a quiet cafe near the river, early", "client_id": "c_cafe"})[1]
    assert again["replayed"] is True and "Riverside" not in again["reply"]["text"]


def test_finish_line_words():
    card = [{"kind": "list", "items": [{"text": "x"}]}]
    assert HC.finish_line("completed", {"spoken": "A. B. C.", "views": card}) == "A. B."
    assert HC.finish_line("completed", {"views": card}, "The summary.") == "The summary."
    assert HC.finish_line("completed", {"headline": "Three found", "views": card}) == "Three found"
    assert HC.finish_line("completed", {}, title="Cafe search") == "Cafe search is done."
    assert HC.finish_line("completed", {"spoken": "x"}, asking="Which day?") == "One question before it goes on: Which day?"
    assert (HC.finish_line("completed", {}, title="Cafe search", asking="Which day?")
            == "Cafe search has a question before it goes on: Which day?")
    assert HC.finish_line("failed", {}, reason="The disk was full.") == "It stopped before finishing. The disk was full."
    assert (HC.finish_line("interrupted", {}, title="Cafe search", reason="Speakeasy restarted.")
            == "Cafe search stopped before finishing. Speakeasy restarted.")
    from speakeasy.failures import NO_REASON
    assert HC.finish_line("failed", {}, reason=NO_REASON) == "It stopped before finishing."
    assert HC.finish_line("cancelled", {"spoken": "x"}) is None
    assert len(HC.finish_line("completed", {"spoken": "word " * 200, "views": card}) or "") <= HC.DONE_CHARS


def test_an_answer_with_no_card_says_all_of_it_on_home():
    """SPK-648: no card means no panel to open, so Home's line is the whole answer, its paragraphs
    and lists kept; a card's answer keeps the short summary (the whole answer is in its panel)."""
    full = ("The bus runs every 12 minutes until 9 PM. After that it runs every 30 minutes.\n\n"
            "- Last bus: 12:40 AM\n- First bus: 5:15 AM\n\nWeekends start an hour later.")
    assert HC.finish_line("completed", {"spoken": "Every 12 minutes.", "full": full}) == full
    assert HC.finish_line("completed", {}, "The summary.") == "The summary."
    long = "word " * 400
    assert HC.finish_line("completed", {"full": long}) == long.strip()      # far past the old 280
    assert len(HC.finish_line("completed", {"full": "w " * 5000}) or "") <= HC.DONE_FULL_CHARS
    with_card = HC.finish_line("completed", {"spoken": "A. B. C.", "full": full, "images": [{"url": "x"}]})
    assert with_card == "A. B."
    assert HC.has_card({"views": [{}]}) and not HC.has_card({"spoken": "x", "full": "y"})


def _state(service, run_id):
    with locked_db(service.store) as db:
        row = db.execute("SELECT state FROM home_done WHERE run_id=?", (run_id,)).fetchone()
    return row[0] if row else None


# -- SPK-520 x SPK-407: one notification per finished Home job, finish line or not ------------------

def test_a_finished_home_job_notifies_once_with_its_finish_line_in_the_thread(server, service, hermes, relay):
    """SPK-520 sends a Home job's result to a closed phone as Home's answer (calls.push_result). The
    finish line SPK-407 posts is that same answer in the thread: it must never push a second time,
    not when it goes up, not on a repeated final event, a second listener call or a restart."""
    from test_home_push import _open, away_phone
    service.settings.patch({"assistant_name": "Juniper"})
    seal = away_phone(server, service)
    service.home_chat.done_grace_s = 0
    run_id, _ = start_held(server, service, hermes, client_id="c_push")
    time.sleep(0.3)
    assert relay.notifies == []                            # the turn's reply only announced the job
    key = finish(service, hermes, run_id)
    lines = wait_for(lambda: finish_lines(service, run_id))
    assert len(lines) == 1                                 # the finish row is there...
    (payload, _), = wait_for(lambda: relay.notifies)
    opened = _open(seal, payload["sealed"])
    assert opened["title"] == "Juniper" and opened["home"] == f"c:{run_id}" and opened["run_id"] == run_id
    # ...and stays the only push: repeated final event, a second listener call, a restart, a Home read.
    service.store.settle(key, "completed", result={"spoken": "Something else."})
    service.home_chat.note_settled(key, "completed")
    service.home_chat = HC.HomeChat(service)
    service.home_chat.deliver_due(time.time() + 10_000)
    stream(server)
    time.sleep(0.5)
    assert len(finish_lines(service, run_id)) == 1
    assert len(relay.notifies) == 1, [p for p, _ in relay.notifies]

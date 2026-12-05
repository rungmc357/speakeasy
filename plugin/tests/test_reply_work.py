"""Additive narration evidence for every history source; no real conversations."""
import json
from speakeasy import history as H


def row(n, role, content="", calls=None, call_id=None, tool=None):
    return dict(id=n, role=role, content=content, timestamp=float(n),
                tool_calls=json.dumps(calls) if calls is not None else None,
                tool_call_id=call_id, tool_name=tool)


def test_tool_commentary_is_not_an_answer_and_keeps_status_detail():
    entries = H.build_entries([
        row(1, "user", "Check the build"),
        row(2, "assistant", "STATUS: Checking the report\nDETAIL: Reading the saved log", [
            {"id": "a", "function": {"name": "terminal", "arguments": json.dumps({"command": "printf sample"})}}]),
        row(3, "tool", "sample", call_id="a", tool="terminal"),
        row(4, "assistant", "The build passed.\n```sh\nprintf sample\n```"),
    ])
    # Geo, 12-05: a chat task's STATUS note is its update to the person, shown in the thread in order
    # (``update``), never folded into the work row; the live line still gets the STATUS words.
    update = entries[1]
    assert update["update"] is True and update["status_update"] is True and "narration" not in update
    assert update["text"] == "Checking the report — Reading the saved log"
    assert update["status"] == "Checking the report"
    assert "narration" not in entries[-1]
    assert "```sh\nprintf sample\n```" in entries[-1]["text"]
    assert entries[2]["kind"] == "tools"
    assert entries[2]["items"][0]["result"] == "sample"


def test_status_only_without_tool_calls_stays_narration():
    entry = H.build_entries([row(1, "assistant", "STATUS: Checking the report\nDETAIL: Reading its log")])[0]
    assert entry["narration"] is True
    assert entry["text"] == "Checking the report"
    assert entry["work_detail"] == "Reading its log"


def test_ordinary_final_with_status_keeps_full_answer():
    entry = H.build_entries([row(1, "assistant", "STATUS: Build checked\n\nThe written answer has all the findings.")])[0]
    assert "narration" not in entry
    assert "The written answer has all the findings." in entry["text"]


def test_plain_tool_commentary_is_a_step_of_the_work_not_a_headline_or_a_message():
    # Geo, 12-05: "Now the patch." as the work row's headline only made sense next to the step before it.
    entries = H.build_entries([row(1, "assistant", "Now the patch.", [
        {"id": "a", "function": {"name": "read_file", "arguments": "{}"}}])])
    assert [e["kind"] for e in entries] == ["tools"]
    assert entries[0]["items"][0]["text"] == "Now the patch."


def test_a_kanban_workers_tool_commentary_keeps_the_old_narration():
    entries = H.build_entries([row(1, "assistant", "STATUS: Checking the report\nDETAIL: Reading its log", [
        {"id": "a", "function": {"name": "read_file", "arguments": "{}"}}])], worker=True)
    assert entries[0]["narration"] is True and entries[0]["text"] == "Checking the report"


def test_plain_answer_is_not_inferred_from_its_wording():
    entry = H.build_entries([row(1, "assistant", "Now checking is unnecessary: the report already passed.")])[0]
    assert "narration" not in entry


def test_detail_redaction_is_preserved():
    redact_text = H.redact_text
    text = "Contact build@example.test about the saved report"
    entry = H.build_entries([row(1, "assistant", "STATUS: Checking the report\nDETAIL: " + text)])[0]
    assert entry["work_detail"] == redact_text(text)


# SPK-698: a background report resumes the same job; the reply before it ended a turn and stays a message.
def _bg_job(final="All 6 flights compared; the 9:05 is cheapest.\nDONE: Flights compared"):
    call = lambda cid, name: [{"id": cid, "function": {"name": name, "arguments": "{}"}}]
    return [
        row(1, "user", "Find me a flight to Denver"),
        row(2, "assistant", "STATUS: Searching three airline sites\nDETAIL: Starting the fare check", call("a", "terminal")),
        row(3, "tool", "started proc_1", call_id="a", tool="terminal"),
        row(4, "assistant", "I started the fare check; I'll tell you when it's back."),
        row(5, "user", "[IMPORTANT: Background process proc_1 completed normally (exit code 0).]"),
        row(6, "assistant", "STATUS: Comparing the fares", call("b", "read_file")),
        row(7, "tool", "fares", call_id="b", tool="read_file"),
        row(8, "assistant", final),
    ]


def test_background_report_marks_the_resumed_work_and_keeps_the_in_between_reply():
    entries = H.build_entries(_bg_job())
    kinds = [(e["kind"], e.get("narration", False), e.get("resumed", False)) for e in entries]
    interim = next(i for i, e in enumerate(entries) if e.get("text", "").startswith("I started the fare check"))
    assert "narration" not in entries[interim]
    after = entries[interim + 1]
    assert after["kind"] == "tools" and after["resumed"] is True, kinds
    assert after["items"][0]["text"] == "A background job finished"
    assert sum(1 for e in entries if e.get("resumed")) == 1, kinds


def test_final_answer_carries_its_done_label_and_hides_the_line():
    final = H.build_entries(_bg_job())[-1]
    assert final["done_label"] == "Flights compared"
    assert "DONE:" not in final["text"]
    plain = H.build_entries(_bg_job("All 6 flights compared."))[-1]
    assert "done_label" not in plain


def test_no_resumed_mark_without_a_hidden_report():
    rows = [r for r in _bg_job() if r["id"] != 5]
    assert not any(e.get("resumed") for e in H.build_entries(rows))


def test_background_waiting_reads_the_live_registry(monkeypatch):
    import types, sys
    running = [types.SimpleNamespace(notify_on_complete=True, parent_session_id="s1", exited=False)]
    registry = types.SimpleNamespace(_any_running=lambda pred: any(pred(s) for s in running))
    mod = types.ModuleType("tools.process_registry")
    mod.process_registry = registry
    monkeypatch.setitem(sys.modules, "tools.process_registry", mod)
    assert H.background_waiting(["s1"]) is True
    assert H.background_waiting(["other", None]) is False
    running[0].notify_on_complete = False
    assert H.background_waiting(["s1"]) is False
    monkeypatch.setitem(sys.modules, "tools.process_registry", None)
    assert H.background_waiting(["s1"]) is False

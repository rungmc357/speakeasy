"""A tool note written as prose, for the tools Home had before retry and start-now.

The coordinator sometimes copies a history note ("(message_job called: job j1)") into its reply
without calling the tool. For start_job, message_job and cancel_job the note is taken out and the turn
goes on as it always has: no second ask because of the note, and never a "not done" line. This file runs
unchanged against the main branch. Invented data only; the coordinator and Hermes are faked."""
from __future__ import annotations

import pytest

from fakes import wait_for
from test_home_chat import coordinator, post, stream
from test_home_chat_says_when_done import start_held

ASKS = {"message_job": "make it nonstop only", "cancel_job": "stop the cafe search"}
CALLS = {"message_job": {"tool": "message_job", "text": "",
                         "args": {"job": "j1", "request": "Nonstop flights only", "reply": "Got it, nonstop only."}},
         "cancel_job": {"tool": "cancel_job", "text": "", "args": {"job": "j1", "reply": "Stopping the cafe search."}}}
RUNNING, NEW = "the running job", "a new job"
ASKED_AGAIN = ("(Note from the app, not the user: you wrote that you're doing it, but no tool was called, so nothing "
               "started. Call start_job now, once for each ask that needs work, with the same short reply.)")
# (tool, the second answer) -> (action, reply, the job the turn ends on, words sent to the running job, stopped)
WANT = {
    ("message_job", "a tool call"): ("follow_up", "Got it, nonstop only.", RUNNING, ["Nonstop flights only"], False),
    ("message_job", "plain chat"): ("none", "Which part should change?", None, [], False),
    ("message_job", "a work claim"): ("follow_up", "On it.", RUNNING, ["make it nonstop only"], False),
    ("message_job", "another note"): ("none", "Done.", None, [], False),
    ("message_job", "no second answer"): ("follow_up", "On it.", RUNNING, ["make it nonstop only"], False),
    ("cancel_job", "a tool call"): ("cancel", "Stopping the cafe search.", RUNNING, [], True),
    ("cancel_job", "plain chat"): ("none", "Which part should change?", None, [], False),
    ("cancel_job", "a work claim"): ("start", "Okay, taking a look now.", NEW, [], False),
    ("cancel_job", "another note"): ("none", "Done.", None, [], False),
    ("cancel_job", "no second answer"): ("start", "Okay, taking a look now.", NEW, [], False),
}


def second_answers(tool):
    return {"a tool call": [CALLS[tool]], "plain chat": ["Which part should change?"],
            "a work claim": ["Looking into it now."], "another note": [f"Done.\n({tool} called: job j1)"],
            "no second answer": []}


@pytest.fixture(autouse=True)
def the_body_is_the_whole_turn(service):
    service.home_chat.deadline_s = 60   # the body is the turn's result, never "pending" on a slow host


@pytest.fixture
def running(server, service, hermes, monkeypatch):
    """One running Home job, with what the turn sends it or stops recorded instead of done."""
    run_id, _ = start_held(server, service, hermes)
    sent: list[str] = []
    stopped: list[str] = []
    monkeypatch.setattr(service, "task_message",
                        lambda rid, msg, *a, **k: sent.append(msg["text"]) or {"run_id": rid})
    monkeypatch.setattr(service, "stop_task", lambda rid, *a, **k: stopped.append(rid) or {})
    return run_id, sent, stopped


def said(server):
    return [e["text"] for e in stream(server) if e["kind"] == "message" and e.get("role") == "assistant"]


@pytest.mark.parametrize("tool,second", sorted(WANT))
def test_a_message_or_cancel_note_then_a_second_answer_goes_as_it_always_did(
        server, service, hermes, running, tool, second):
    run_id, sent, stopped = running
    seen = coordinator(service, f"On it.\n({tool} called: job j1)", *second_answers(tool)[second])
    status, body = post(server, {"text": ASKS[tool], "client_id": "c_note"})
    assert status == 200, body
    # "On it." claims work, so the model is asked once more, shown its line without the note.
    assert len(seen) == 2 and seen[1][-2]["content"] == "On it."
    assert seen[1][-1]["content"] == ASKED_AGAIN
    where = {None: None, run_id: RUNNING}.get(body["run_id"], NEW)
    assert (body["action"], body["reply"]["text"], where, sent, stopped == [run_id]) == WANT[tool, second]
    if where == NEW:
        call = wait_for(lambda: hermes.calls[1:])[0]
        assert ASKS[tool] in str(call["input"])
    else:
        assert len(hermes.calls) == 1
    assert not [line for line in said(server) if "called" in line or "Ask me once more" in line]


@pytest.mark.parametrize("tool", sorted(ASKS))
def test_a_message_or_cancel_note_under_a_line_that_claims_no_work_is_posted_without_a_second_ask(
        server, service, hermes, running, tool):
    _, sent, stopped = running
    seen = coordinator(service, f"Told it.\n({tool} called: job j1)")
    body = post(server, {"text": ASKS[tool], "client_id": "c_note"})[1]
    assert len(seen) == 1
    assert (body["action"], body["run_id"], body["reply"]["text"]) == ("none", None, "Told it.")
    assert said(server)[-1] == "Told it." and sent == [] and stopped == [] and len(hermes.calls) == 1


def test_a_start_job_note_is_asked_again_only_when_its_line_claims_work(server, service, hermes):
    seen = coordinator(service, "Looking that up.\n(start_job called: job j1)")
    body = post(server, {"text": "what's the capital of France?", "client_id": "c_paris"})[1]
    assert len(seen) == 1 and (body["action"], body["reply"]["text"]) == ("none", "Looking that up.")
    seen = coordinator(service, "Looking into that.\n(start_job called: job j1)", "Paris is the capital of France.")
    body = post(server, {"text": "and of France, again?", "client_id": "c_paris2"})[1]
    assert (body["action"], body["run_id"], body["reply"]["text"]) == ("none", None, "Paris is the capital of France.")
    assert seen[1][-2:] == [{"role": "assistant", "content": "Looking into that."},
                            {"role": "user", "content": ASKED_AGAIN}]
    assert said(server) == ["Looking that up.", "Paris is the capital of France."] and not hermes.calls

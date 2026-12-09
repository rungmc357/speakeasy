"""The coordinator's Home tools: retry a stopped job, start a held job now, clear Home and undo it.

Each goes through the path the app's own button uses (the job's message route, ``start-now``,
``clear-seen``). A tool call is outside input: an unknown job, a job in the wrong state or a missing
argument gets a plain reply and nothing is done. Invented data only; the coordinator and Hermes are faked."""
from __future__ import annotations

import pytest

from fakes import http, wait_for
from speakeasy import home_chat as HC
from test_home_chat import coordinator, post, stream
from test_home_chat_says_when_done import finish, start_held
from test_home_held_jobs import items, quick, repo, two  # noqa: F401  (quick and repo are fixtures)
from test_staged_attachments import jpeg, reads_images, stage  # noqa: F401  (reads_images is a fixture)

WHICH = {"reply": "I couldn't tell which job you mean. Which one?", "action": "none", "run_id": None,
         "request": None, "extra": []}


def tool(name, **args):
    return {"tool": name, "text": "", "args": args}


def said(server):
    return [e["text"] for e in stream(server) if e["kind"] == "message" and e.get("role") == "assistant"]


def kind_of(server, run_id):
    return next((i["kind"] for i in items(server) if i.get("run_id") == run_id), None)


def failed_job(server, service, hermes):
    """A Home job that stopped at once; its card says so."""
    hermes.fail_with = "the provider refused the request"
    coordinator(service, tool("start_job", request="Move the photo archive", more_jobs=[], reply="Moving the photos."))
    body = post(server, {"text": "move the photo archive", "client_id": "c_move"})[1]
    wait_for(lambda: not service.home_chat.pending(body["message"]["id"]), timeout=60)
    run_id = service.home_chat._rows("WHERE id=?", (body["message"]["id"][2:],), limit=1)[0]["run_id"]
    wait_for(lambda: kind_of(server, run_id) == "stopped")
    hermes.fail_with = None
    return run_id


def test_the_action_set_is_closed_and_every_tool_maps_into_it():
    assert HC.ACTIONS == {"none", "start", "follow_up", "cancel", "quick", "retry", "start_now", "clear", "restore"}
    names = [t["function"]["name"] for t in HC.TOOLS]
    assert names == ["start_job", "message_job", "quick_lookup", "cancel_job", "retry_job", "start_job_now", "clear_home"]
    assert {HC._TOOL_ACTION[n] for n in names} | {"none", "restore"} == HC.ACTIONS
    assert set(HC.JOB_STATE) == set(HC.WRONG_STATE) == set(HC.STATE_LINE) == {"retry", "start_now"}


@pytest.mark.parametrize("raw,want", [
    (tool("retry_job", job="j1", reply="Trying it again."),
     {"reply": "Trying it again.", "action": "retry", "run_id": "run_1", "request": None, "extra": []}),
    (tool("functions.retry_job", job="J 1", reply=""),
     {"reply": "", "action": "retry", "run_id": "run_1", "request": None, "extra": []}),
    (tool("start_job_now", job="j1", reply="Starting it now."),
     {"reply": "Starting it now.", "action": "start_now", "run_id": "run_1", "request": None, "extra": []}),
    (tool("clear_home", undo=False, reply="Cleared."),
     {"reply": "Cleared.", "action": "clear", "run_id": None, "request": None, "extra": []}),
    (tool("clear_home", undo=True, reply="It's all back."),
     {"reply": "It's all back.", "action": "restore", "run_id": None, "request": None, "extra": []}),
    (tool("retry_job", job="j7", reply="Trying it again."), WHICH),
    (tool("retry_job", reply="Trying it again."), WHICH),
    (tool("retry_job", job=7, reply="Trying it again."), WHICH),
    (tool("start_job_now", job="", reply="Starting it."), WHICH),
    ('{"reply":"Again.","action":"retry"}', WHICH),
    (tool("clear_home", reply="Cleared."),
     {"reply": "Do you want Home cleared, or the last clear brought back?", "action": "none", "run_id": None,
      "request": None, "extra": []}),
    (tool("clear_home", undo="yes", reply="Cleared."),
     {"reply": "Do you want Home cleared, or the last clear brought back?", "action": "none", "run_id": None,
      "request": None, "extra": []}),
    ("Trying it again. (retry_job called: job j1)",
     {"reply": "Trying it again.", "action": "none", "run_id": None, "request": None, "unkept": "retry_job"}),
    ("Cleared.\n(clear_home called)",
     {"reply": "Cleared.", "action": "none", "run_id": None, "request": None, "unkept": "clear_home"}),
    ("Cleared it for you.", {"reply": "Cleared it for you.", "action": "none", "run_id": None, "request": None}),
])
def test_parse_checks_a_tool_call_before_anything_is_done(raw, want):
    assert HC.parse(raw, {"j1": "run_1"}) == want


def test_tools_that_would_approve_send_or_delete_are_not_tools():
    for name in ("approve", "answer_approval", "delete_job", "send_email", "delete_schedule", "set_model"):
        assert HC.parse(tool(name, job="j1", reply="Done."), {"j1": "run_1"}) is None


def test_retry_sends_the_stopped_job_the_retry_buttons_words(server, service, hermes):
    run_id = failed_job(server, service, hermes)
    title = service.home_chat._run_title(run_id)
    seen = coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    status, body = post(server, {"text": "try that again", "client_id": "c_again"})
    assert status == 200 and body["action"] == "retry", body
    assert body["reply"]["text"] == "Trying the photo move again."
    assert "(stopped, started" in seen[0][0]["content"]
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert f"That failed. Please try again: {title}" in str(call["input"])
    # The next turn sees which call went with that line.
    seen = coordinator(service, "Sure.")
    post(server, {"text": "thanks", "client_id": "c_ty"})
    assert any(m["role"] == "assistant" and m["content"].startswith("Trying the photo move again.\n(retry_job called: job")
               for m in seen[0])


def test_retry_without_a_line_from_the_model_still_says_what_it_did(server, service, hermes):
    run_id = failed_job(server, service, hermes)
    coordinator(service, tool("retry_job", job="j1", reply=""))
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert service.home_chat._jobs[run_id] == {"kind": "stopped", "title": "Move the photo archive",
                                               "startable": False, "grouped": False}
    assert body["action"] == "retry" and body["reply"]["text"] == "Trying \u201cMove the photo archive\u201d again."


def test_retrying_a_running_job_says_so_and_does_nothing(server, service, hermes, monkeypatch):
    run_id, _ = start_held(server, service, hermes)
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying it again."))
    body = post(server, {"text": "retry the cafe one", "client_id": "c_r"})[1]
    name = HC.job_name(service.home_chat._jobs[run_id]["title"])
    assert body["action"] == "none" and body["run_id"] is None
    assert body["reply"]["text"] == f"I can only retry a job that stopped, and {name} hasn't."
    assert sent == [] and len(hermes.calls) == 1 and kind_of(server, run_id) == "working"


def test_retrying_a_finished_job_says_so_and_does_nothing(server, service, hermes):
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: kind_of(server, run_id) in {"new_answer", "seen_answer"})
    coordinator(service, tool("retry_job", job="j1", reply="Trying it again."))
    body = post(server, {"text": "retry the cafe one", "client_id": "c_r"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"].startswith("I can only retry a job that stopped, and ")
    assert len(hermes.calls) == 1


def test_a_job_the_model_made_up_gets_a_question_and_no_job(server, service, hermes):
    coordinator(service, tool("retry_job", job="j4", reply="Trying it again."))
    body = post(server, {"text": "retry it", "client_id": "c_r"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "I couldn't tell which job you mean. Which one?"
    assert not hermes.calls


def test_start_job_now_starts_the_held_job_beside_the_other(server, service, hermes, repo):  # noqa: F811
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")
    seen = coordinator(service, tool("start_job_now", job="j1", reply="Starting the settings refactor now."))
    status, body = post(server, {"text": "just start it", "client_id": "c_now"})
    assert status == 200 and body["action"] == "start_now", body
    assert body["reply"]["text"] == "Starting the settings refactor now."
    assert "(waiting on another job, started" in seen[0][0]["content"]
    wait_for(lambda: len(hermes.calls) == 2)
    assert "settings page" in str(hermes.calls[1]["input"])


def test_start_job_now_on_a_running_job_says_so_and_does_nothing(server, service, hermes, monkeypatch):
    run_id, _ = start_held(server, service, hermes)
    started: list[str] = []
    monkeypatch.setattr(service, "start_now", lambda run: started.append(run) or {})
    coordinator(service, tool("start_job_now", job="j1", reply="Starting it now."))
    body = post(server, {"text": "start it now", "client_id": "c_n"})[1]
    name = HC.job_name(service.home_chat._jobs[run_id]["title"])
    assert body["action"] == "none"
    assert body["reply"]["text"] == f"I can only start a job early while it waits on another, and {name} isn't waiting."
    assert started == []


def test_clear_home_moves_finished_jobs_to_earlier_and_undo_brings_them_back(server, service, hermes):
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: kind_of(server, run_id) in {"new_answer", "seen_answer"})
    coordinator(service, tool("clear_home", undo=False, reply="Cleared. Say undo if you want it back."))
    status, body = post(server, {"text": "clear my home screen", "client_id": "c_clear"})
    assert status == 200 and body["action"] == "clear" and body["run_id"] is None, body
    assert kind_of(server, run_id) is None
    assert said(server) == ["Cleared. Say undo if you want it back."]   # the older chat went with it; this line stays
    seen = coordinator(service, tool("clear_home", undo=True, reply="It's all back."))
    body = post(server, {"text": "undo that", "client_id": "c_undo"})[1]
    assert body["action"] == "restore" and body["reply"]["text"] == "It's all back."
    assert seen[0][-2]["content"] == "Cleared. Say undo if you want it back.\n(clear_home called)"
    assert kind_of(server, run_id) in {"new_answer", "seen_answer"}
    assert said(server)[-2:] == ["Cleared. Say undo if you want it back.", "It's all back."]


def test_clear_home_with_nothing_finished_says_so_and_clears_nothing(server, service, hermes):
    coordinator(service, "Hey.")
    post(server, {"text": "hi", "client_id": "c_hi"})
    coordinator(service, tool("clear_home", undo=False, reply="Cleared."))
    body = post(server, {"text": "clear home", "client_id": "c_clear"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "There's nothing finished on Home to clear."
    assert service.store.get_meta("now_cleared_at") is None
    assert said(server) == ["Hey.", "There's nothing finished on Home to clear."]


def test_undo_with_no_clear_before_it_says_so(server, service, hermes):
    coordinator(service, tool("clear_home", undo=True, reply="It's all back."))
    body = post(server, {"text": "undo that", "client_id": "c_undo"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "There's no clear to undo."
    assert service.store.get_meta("now_cleared_at") is None


def test_a_clear_that_fails_says_so_and_the_turn_still_answers(server, service, hermes, monkeypatch):
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: kind_of(server, run_id) in {"new_answer", "seen_answer"})

    def broken(body, undo=False):
        raise RuntimeError("store is busy")
    monkeypatch.setattr(service, "now_clear_seen", broken)
    coordinator(service, tool("clear_home", undo=False, reply="Cleared."))
    status, body = post(server, {"text": "clear home", "client_id": "c_clear"})
    assert status == 200 and body["action"] == "none"
    assert body["reply"]["text"] == "That didn't go through. Try again in a moment."


def cleared_home(server, service, hermes):
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: kind_of(server, run_id) in {"new_answer", "seen_answer"})
    coordinator(service, tool("clear_home", undo=False, reply="Cleared. Say undo if you want it back."))
    assert post(server, {"text": "clear my home screen", "client_id": "c_clear"})[1]["action"] == "clear"
    return run_id


def test_a_tool_note_written_as_prose_is_asked_again_and_the_call_then_counts(server, service, hermes):
    # Seen live (grok-4-5): "undo that" answered "Brought them back.\n(clear_home called)" with no call.
    run_id = cleared_home(server, service, hermes)
    seen = coordinator(service, "Brought them back.\n(clear_home called)",
                       tool("clear_home", undo=True, reply="Brought them back."))
    body = post(server, {"text": "undo that", "client_id": "c_undo"})[1]
    assert body["action"] == "restore" and body["reply"]["text"] == "Brought them back."
    assert seen[1][-2:] == [{"role": "assistant", "content": "Brought them back."},
                            {"role": "user", "content": HC.UNKEPT_NOTE}]
    assert kind_of(server, run_id) in {"new_answer", "seen_answer"}


def test_a_tool_note_written_twice_without_the_call_is_never_posted_as_done(server, service, hermes):
    run_id = cleared_home(server, service, hermes)
    coordinator(service, "Brought them back.\n(clear_home called)", "Brought them back.")
    body = post(server, {"text": "undo that", "client_id": "c_undo"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "I said that without doing it. Ask me once more?"
    assert kind_of(server, run_id) is None and len(hermes.calls) == 1


def test_the_prompt_names_each_new_tool_once_and_stays_near_its_size():
    for name in ("retry_job", "start_job_now", "clear_home"):
        assert HC._PROMPT.count(f"- {name} ") == 1
    assert len(HC._PROMPT) <= 5814 * 1.15


def test_retry_reaches_the_stopped_job_itself(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    sent: list[tuple[str, str]] = []
    real = service.task_message
    monkeypatch.setattr(service, "task_message",
                        lambda rid, msg, *a, **k: sent.append((rid, msg["text"])) or real(rid, msg, *a, **k))
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "retry"
    assert sent == [(run_id, "That failed. Please try again: Move the photo archive")]


def test_retry_keeps_its_job_when_another_turn_rereads_the_list(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    chat = service.home_chat
    checked = chat._checked
    monkeypatch.setattr(chat, "_checked", lambda d: (lambda out: (chat._jobs.clear(), out)[1])(checked(d)))
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "retry" and body["reply"]["text"] == "Trying the photo move again."
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert "That failed. Please try again: Move the photo archive" in str(call["input"])


def test_retrying_a_card_that_stands_for_several_stopped_jobs_asks_which(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    chat = service.home_chat
    jobs = chat.jobs

    def grouped():
        out = jobs()
        chat._jobs[run_id]["grouped"] = True
        return out
    monkeypatch.setattr(chat, "jobs", grouped)
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying those again."))
    body = post(server, {"text": "try those again", "client_id": "c_those"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"] == "A few jobs stopped together. Open that card and retry the one you want."
    assert sent == []


def test_two_jobs_stopped_on_one_cause_fold_into_one_card_and_retry_points_at_it(server, service, hermes, monkeypatch):
    hermes.fail_with = "Provider authentication failed: invalid api key"
    runs = []
    for n, what in enumerate(("Move the photo archive", "Rename the scans")):
        coordinator(service, tool("start_job", request=what, more_jobs=[], reply="On it."))
        body = post(server, {"text": what.lower(), "client_id": f"c_fold{n}"})[1]
        wait_for(lambda: not service.home_chat.pending(body["message"]["id"]), timeout=60)
        runs.append(service.home_chat._rows("WHERE id=?", (body["message"]["id"][2:],), limit=1)[0]["run_id"])
    hermes.fail_with = None
    card = wait_for(lambda: [i for i in items(server) if i.get("stopped_count") == 2])[0]
    assert sorted(g["run_id"] for g in card["group"]) == sorted(runs)
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying those again."))
    body = post(server, {"text": "try those again", "client_id": "c_foldretry"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"] == "A few jobs stopped together. Open that card and retry the one you want."
    assert sent == []


def test_start_job_now_on_a_job_that_cannot_start_early_says_so(server, service, hermes, monkeypatch):
    run_id, _ = start_held(server, service, hermes)
    chat = service.home_chat
    jobs = chat.jobs

    def waiting_in_its_own_chat():
        out = jobs()
        chat._jobs[run_id].update(kind="waiting", startable=False)
        return out
    monkeypatch.setattr(chat, "jobs", waiting_in_its_own_chat)
    started: list[str] = []
    monkeypatch.setattr(service, "start_now", lambda rid: started.append(rid))
    coordinator(service, tool("start_job_now", job="j1", reply="Starting it now."))
    body = post(server, {"text": "just start it", "client_id": "c_now"})[1]
    assert body["action"] == "none" and started == []
    assert body["reply"]["text"].startswith("I can only start a job early while it waits on another, and ")


def test_a_picture_with_a_clear_starts_a_job_and_never_says_cleared(server, service, hermes, reads_images):
    a = stage(server, jpeg())[1]["id"]
    cleared: list[int] = []
    real = service.now_clear_seen
    service.now_clear_seen = lambda *x, **k: cleared.append(1) or real(*x, **k)
    coordinator(service, tool("clear_home", undo=False, reply="Cleared. Say undo if you want it back."))
    status, body = post(server, {"text": "clear my home", "attachments": [a], "client_id": "c_pic"})
    assert status == 200
    assert body["action"] == "start" and cleared == []
    wait_for(lambda: hermes.calls)
    assert not any("Cleared" in line for line in said(server))

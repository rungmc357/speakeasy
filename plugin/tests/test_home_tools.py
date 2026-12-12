"""The coordinator's Home tools: retry a stopped job, start a held job now.

Each goes through the path the app's own button uses (the job's message route, ``start-now``).
A tool call is outside input: an unknown job, a job in the wrong state or a missing
argument gets a plain reply and nothing is done. Invented data only; the coordinator and Hermes are faked."""
from __future__ import annotations

import threading

import pytest

from fakes import http, wait_for
from speakeasy import home_chat as HC
from speakeasy.service import ServiceError
from test_home_chat import coordinator, post, stream
from test_home_chat_says_when_done import finish, start_held
from test_home_held_jobs import items, quick, repo, two  # noqa: F401  (quick and repo are fixtures)
from test_staged_attachments import jpeg, reads_images, stage  # noqa: F401  (reads_images is a fixture)

WHICH = {"reply": "I couldn't tell which job you mean. Which one?", "action": "none", "run_id": None,
         "request": None, "extra": []}


@pytest.fixture(autouse=True)
def the_body_is_the_whole_turn(request):
    """A turn that passes its deadline (about 1.8 s) answers "pending" and finishes later. These tests
    read the turn's result from the response body, so the deadline is far above a loaded host's noise
    (as test_home_ack.py sets it)."""
    if "service" in request.fixturenames:
        request.getfixturevalue("service").home_chat.deadline_s = 60


def tool(name, **args):
    return {"tool": name, "text": "", "args": args}


GIFT = tool("start_job", request="Find Sam a birthday gift", more_jobs=[], reply="And a gift for Sam.")


def said(server):
    return [e["text"] for e in stream(server) if e["kind"] == "message" and e.get("role") == "assistant"]


def kind_of(server, run_id):
    return next((i["kind"] for i in items(server) if i.get("run_id") == run_id), None)


def card_shows(monkeypatch, service, run_id, **fields):
    """Home's items with one job's card changed: a state the fake Hermes can't reach cheaply."""
    build = service.now_model.build

    def changed(*args, **kwargs):
        out = build(*args, **kwargs)
        for item in out["items"]:
            if item.get("run_id") == run_id:
                item.update(fields)
        return out
    monkeypatch.setattr(service.now_model, "build", changed)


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
    assert HC.ACTIONS == {"none", "start", "follow_up", "cancel", "quick", "retry", "start_now"}
    names = [t["function"]["name"] for t in HC.TOOLS]
    assert names == ["start_job", "message_job", "quick_lookup", "cancel_job", "retry_job", "start_job_now"]
    assert {HC._TOOL_ACTION[n] for n in names} | {"none"} == HC.ACTIONS
    assert set(HC.JOB_STATE) == set(HC.WRONG_STATE) == set(HC.STATE_LINE) == {"retry", "start_now"}


@pytest.mark.parametrize("raw,want", [
    (tool("retry_job", job="j1", reply="Trying it again."),
     {"reply": "Trying it again.", "action": "retry", "run_id": "run_1", "request": None, "extra": []}),
    (tool("functions.retry_job", job="J 1", reply=""),
     {"reply": "", "action": "retry", "run_id": "run_1", "request": None, "extra": []}),
    (tool("start_job_now", job="j1", reply="Starting it now."),
     {"reply": "Starting it now.", "action": "start_now", "run_id": "run_1", "request": None, "extra": []}),
    (tool("retry_job", job="j7", reply="Trying it again."), WHICH),
    (tool("retry_job", reply="Trying it again."), WHICH),
    (tool("retry_job", job=7, reply="Trying it again."), WHICH),
    (tool("start_job_now", job="", reply="Starting it."), WHICH),
    ('{"reply":"Again.","action":"retry"}', WHICH),
    ({**tool("retry_job", job="j7", reply="Trying it again."), "more": [GIFT]},
     {**WHICH, "extra": ["Find Sam a birthday gift"]}),
    ("Trying it again. (retry_job called: job j1)",
     {"reply": "Trying it again.", "action": "none", "run_id": None, "request": None, "unkept": "retry_job"}),
    ("Starting it now.\n(start_job_now called: job j1)",
     {"reply": "Starting it now.", "action": "none", "run_id": None, "request": None, "unkept": "start_job_now"}),
    # Only a note that ends the reply is a claim; one quoted mid-sentence or broken over lines is not.
    ("It says (retry_job called: job j1) in the log.",
     {"reply": "It says in the log.", "action": "none", "run_id": None, "request": None}),
    ("The log ends with (retry_job called:\njob j1)",
     {"reply": "The log ends with (retry_job called:\njob j1)", "action": "none", "run_id": None, "request": None}),
    ("Told it.\n(message_job called: job j1)",
     {"reply": "Told it.", "action": "none", "run_id": None, "request": None}),
    ("Stopped it. (cancel_job called: job j1)",
     {"reply": "Stopped it.", "action": "none", "run_id": None, "request": None}),
    ("Cleared it for you.", {"reply": "Cleared it for you.", "action": "none", "run_id": None, "request": None}),
    ("Cleared.\n(clear_home called)",
     {"reply": "Cleared.\n(clear_home called)", "action": "none", "run_id": None, "request": None}),
])
def test_parse_checks_a_tool_call_before_anything_is_done(raw, want):
    assert HC.parse(raw, {"j1": "run_1"}) == want


def test_tools_that_would_approve_send_or_delete_are_not_tools():
    for name in ("approve", "answer_approval", "delete_job", "send_email", "delete_schedule", "set_model"):
        assert HC.parse(tool(name, job="j1", reply="Done."), {"j1": "run_1"}) is None


def test_retry_sends_the_stopped_job_the_retry_buttons_words(server, service, hermes):
    failed_job(server, service, hermes)
    seen = coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    status, body = post(server, {"text": "try that again", "client_id": "c_again"})
    assert status == 200 and body["action"] == "retry", body
    assert body["reply"]["text"] == "Trying the photo move again."
    assert "Trying the photo move again." in said(server)
    assert "(stopped, started" in seen[0][0]["content"]
    call = wait_for(lambda: hermes.calls[1:])[0]
    # The job's request as the Mac reads it: the user's own words, not the card's title.
    assert "That failed. Please try again: move the photo archive" in str(call["input"])
    # The next turn sees which call went with that line.
    seen = coordinator(service, "Sure.")
    post(server, {"text": "thanks", "client_id": "c_ty"})
    assert any(m["role"] == "assistant" and m["content"].startswith("Trying the photo move again.\n(retry_job called: job")
               for m in seen[0])


def test_retry_without_a_line_from_the_model_still_says_what_it_did(server, service, hermes):
    run_id = failed_job(server, service, hermes)
    assert service.home_chat.jobs()[2] == {run_id: {"kind": "stopped", "title": "Move the photo archive",
                                                    "startable": False, "grouped": False}}
    coordinator(service, tool("retry_job", job="j1", reply=""))
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "retry" and body["reply"]["text"] == "Trying \u201cMove the photo archive\u201d again."


@pytest.mark.parametrize("card,line", [
    ({}, "The A quiet cafe near the river is still running."),
    ({"kind": "seen_answer", "canceled": True}, "I can only retry a job that stopped."),
    ({"kind": "waiting", "can_start_now": True}, "I can only retry a job that stopped."),
])
def test_retrying_a_job_that_has_not_stopped_says_why_and_does_nothing(
        server, service, hermes, monkeypatch, card, line):
    run_id, _ = start_held(server, service, hermes)
    card_shows(monkeypatch, service, run_id, **card)
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying it again."))
    body = post(server, {"text": "retry the cafe one", "client_id": "c_r"})[1]
    assert body["action"] == "none" and body["run_id"] is None
    assert body["reply"]["text"] == line
    assert sent == [] and len(hermes.calls) == 1


def test_retrying_a_finished_job_says_so_and_does_nothing(server, service, hermes):
    run_id, _ = start_held(server, service, hermes)
    finish(service, hermes, run_id)
    wait_for(lambda: kind_of(server, run_id) in {"new_answer", "seen_answer"})
    coordinator(service, tool("retry_job", job="j1", reply="Trying it again."))
    body = post(server, {"text": "retry the cafe one", "client_id": "c_r"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"] == "The A quiet cafe near the river already finished. Want me to run it again?"
    assert len(hermes.calls) == 1


def test_a_refused_retry_still_starts_the_messages_other_ask(server, service, hermes, monkeypatch):
    start_held(server, service, hermes)
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, {**tool("retry_job", job="j1", reply="Trying it again."), "more": [GIFT]})
    body = post(server, {"text": "retry the cafe one and find Sam a birthday gift", "client_id": "c_two"})[1]
    assert body["action"] == "none" and body["run_id"] is None
    assert body["reply"]["text"] == "The A quiet cafe near the river is still running."
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert "Find Sam a birthday gift" in str(call["input"]) and sent == []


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


@pytest.mark.parametrize("refusal", [ServiceError(409, "That job isn't waiting, so there's nothing to start."),
                                     ServiceError(404, "I couldn't find that task."), RuntimeError("the store is closed")])
def test_start_job_now_that_the_service_refuses_says_so_and_never_says_starting(
        server, service, hermes, repo, monkeypatch, refusal):  # noqa: F811
    # The job started or ended between the turn's read of the list and the call.
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")

    def refuse(run_id):
        raise refusal
    monkeypatch.setattr(service, "start_now", refuse)
    coordinator(service, tool("start_job_now", job="j1", reply="Starting the settings refactor now."))
    status, body = post(server, {"text": "just start it", "client_id": "c_now"})
    assert status == 200 and body["action"] == "none" and body["run_id"] is None
    assert body["reply"]["text"] == ("I couldn't start \u201cRefactor the settings page\u201d. "
                                     "It may have already started or finished.")
    assert not [line for line in said(server) if "Starting" in line]
    assert len(hermes.calls) == 1 and kind_of(server, second["run_id"]) == "waiting"


def test_a_start_job_now_the_service_refuses_still_starts_the_messages_other_ask(
        server, service, hermes, repo, monkeypatch):  # noqa: F811
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")

    def refuse(run_id):
        raise ServiceError(409, "That job isn't waiting, so there's nothing to start.")
    monkeypatch.setattr(service, "start_now", refuse)
    coordinator(service, {**tool("start_job_now", job="j1", reply="Starting the settings refactor now."),
                          "more": [GIFT]})
    body = post(server, {"text": "just start it, and find Sam a birthday gift", "client_id": "c_now"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == (
        "I couldn't start \u201cRefactor the settings page\u201d. It may have already started or finished.")
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert "Find Sam a birthday gift" in str(call["input"])
    assert kind_of(server, second["run_id"]) == "waiting"


def test_start_job_now_refused_after_an_acknowledgement_ends_with_the_plain_line(
        server, service, hermes, repo, monkeypatch):  # noqa: F811
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")

    def refuse(run_id):
        raise ServiceError(409, "That job isn't waiting, so there's nothing to start.")
    monkeypatch.setattr(service, "start_now", refuse)
    chat = service.home_chat
    coordinator(service, tool("start_job_now", job="j1", reply="Starting the settings refactor now."))
    answer, held = chat._call, threading.Event()
    chat._call = lambda messages: (held.wait(30), answer(messages))[1]
    chat._ack_call = lambda messages: ("JOB: One moment on the settings refactor.", None)
    chat.deadline_s = 2   # the acknowledgement goes up while the coordinator is still out
    status, body = post(server, {"text": "just start it", "client_id": "c_now"})
    assert status == 200 and body["action"] == "pending", body
    assert body["reply"]["text"] == "One moment on the settings refactor."
    held.set()
    wait_for(lambda: not chat.pending(body["message"]["id"]), timeout=60)
    assert said(server)[-2:] == ["One moment on the settings refactor.",
                                 "I couldn't start \u201cRefactor the settings page\u201d. "
                                 "It may have already started or finished."]
    assert not [line for line in said(server) if "Starting" in line]
    row = chat._rows("WHERE id=?", (body["message"]["id"][2:],), limit=1)[0]
    assert (row["action"], row["run_id"]) == ("none", None)
    assert len(hermes.calls) == 1 and kind_of(server, second["run_id"]) == "waiting"


def test_start_job_now_on_a_running_job_says_so_and_does_nothing(server, service, hermes, monkeypatch):
    run_id, _ = start_held(server, service, hermes)
    started: list[str] = []
    monkeypatch.setattr(service, "start_now", lambda run: started.append(run) or {})
    coordinator(service, tool("start_job_now", job="j1", reply="Starting it now."))
    body = post(server, {"text": "start it now", "client_id": "c_n"})[1]
    assert body["action"] == "none" and kind_of(server, run_id) == "working"
    assert body["reply"]["text"] == ("I can only start a job early while it waits on another, and the A quiet cafe "
                                     "near the river isn't waiting.")
    assert started == []


def test_a_tool_note_written_as_prose_is_asked_again_and_the_call_then_counts(server, service, hermes):
    # Seen live (grok-4-5): a reply ending in "(<tool> called)" with no call behind it.
    failed_job(server, service, hermes)
    seen = coordinator(service, "Trying the photo move again.\n(retry_job called: job j1)",
                       tool("retry_job", job="j1", reply="Trying the photo move again."))
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "retry" and body["reply"]["text"] == "Trying the photo move again."
    assert seen[1][-2:] == [{"role": "assistant", "content": "Trying the photo move again."}, {
        "role": "user", "content": "(Note from the app, not the user: you ended your reply with a retry_job note, "
                                   "but no tool was called, so nothing happened. Call retry_job now, with the same "
                                   "short reply.)"}]
    wait_for(lambda: hermes.calls[1:])


def test_a_tool_note_written_twice_without_the_call_is_never_posted_as_done(server, service, hermes):
    run_id = failed_job(server, service, hermes)
    coordinator(service, "Trying the photo move again.\n(retry_job called: job j1)", "Trying the photo move again.")
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "That didn't go through. Ask me once more?"
    assert kind_of(server, run_id) == "stopped" and len(hermes.calls) == 1


def test_a_tool_note_in_the_second_answer_only_is_not_done_and_starts_no_job(server, service, hermes):
    run_id = failed_job(server, service, hermes)
    coordinator(service, "On it.", "Trying the photo move again.\n(retry_job called: job j1)")
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "That didn't go through. Ask me once more?"
    assert kind_of(server, run_id) == "stopped" and len(hermes.calls) == 1
    assert "Trying the photo move again." not in said(server)


NOW_NOTE = "Starting the settings refactor now.\n(start_job_now called: job j1)"


@pytest.mark.parametrize("answers", [(NOW_NOTE, NOW_NOTE), (NOW_NOTE, "Starting the settings refactor now."),
                                     ("On it.", NOW_NOTE)])
def test_a_start_job_now_note_without_the_call_is_never_posted_as_done(
        server, service, hermes, repo, monkeypatch, answers):  # noqa: F811
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")
    started: list[str] = []
    monkeypatch.setattr(service, "start_now", lambda rid: started.append(rid))
    coordinator(service, *answers)
    body = post(server, {"text": "just start it", "client_id": "c_now"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "That didn't go through. Ask me once more?"
    assert started == [] and len(hermes.calls) == 1 and kind_of(server, second["run_id"]) == "waiting"
    assert not [line for line in said(server) if "Starting" in line]


def test_clearing_home_is_not_a_tool():
    assert HC.parse(tool("clear_home", undo=False, reply="Cleared."), {"j1": "run_1"}) is None
    assert "clear_home" not in HC._PROMPT


def test_a_clear_home_call_from_old_habit_clears_nothing_and_the_users_words_run_as_a_job(
        server, service, hermes, monkeypatch):
    # Any tool Home doesn't offer goes the way it goes on main: the user's own words become a job.
    cleared: list[tuple] = []
    monkeypatch.setattr(service, "now_clear_seen", lambda *a, **k: cleared.append((a, k)) or {})
    coordinator(service, tool("clear_home", undo=False, reply="Cleared."))
    status, body = post(server, {"text": "clear my home screen", "client_id": "c_clear"})
    assert status == 200 and body["action"] == "start" and body["run_id"]
    call = wait_for(lambda: hermes.calls)[0]
    assert "clear my home screen" in str(call["input"])
    assert cleared == [] and service.store.get_meta("now_cleared_at") is None
    assert "Cleared." not in said(server)


def test_the_prompt_names_each_new_tool_once_and_stays_near_its_size():
    for name in ("retry_job", "start_job_now"):
        assert HC._PROMPT.count(f"- {name} ") == 1
    assert ("Only for a job listed as stopped, and only when the user asks for it in this message (a yes to your "
            "offer counts). To run a finished job again, start_job.") in HC._PROMPT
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
    assert sent == [(run_id, "That failed. Please try again: move the photo archive")]


def test_retry_keeps_its_job_when_another_turn_rereads_the_list(server, service, hermes, monkeypatch):
    # Turns run side by side on one HomeChat: another turn reads a changed Home while this turn's
    # model call is out, after this turn's own read and before its check.
    failed_job(server, service, hermes)
    chat = service.home_chat
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    answer, build = chat._call, service.now_model.build
    reread = []

    def while_another_turn_reads_an_empty_home(messages):
        with monkeypatch.context() as m:
            m.setattr(service.now_model, "build", lambda *a, **k: {**build(*a, **k), "items": []})
            reread.append(chat.jobs())
        return answer(messages)
    chat._call = while_another_turn_reads_an_empty_home
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "retry" and body["reply"]["text"] == "Trying the photo move again."
    assert reread == [("(none)", {}, {})]
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert "That failed. Please try again: move the photo archive" in str(call["input"])


def test_retry_after_the_cards_own_retry_ran_leaves_the_new_run_alone(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    chat = service.home_chat
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    answer, real = chat._call, service.task_message
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda rid, *a, **k: sent.append(rid) or real(rid, *a, **k))

    def while_the_card_retries(messages):
        # After this turn's own read of the list: the card's Retry button, as the Mac sends it.
        real(run_id, {"text": "That failed. Please try again: move the photo archive", "source": "typed"}, None)
        wait_for(lambda: kind_of(server, run_id) != "stopped")
        return answer(messages)
    chat._call = while_the_card_retries
    body = post(server, {"text": "try that again", "client_id": "c_again"})[1]
    assert body["action"] == "none" and body["run_id"] is None
    assert body["reply"]["text"] == ("I couldn't retry \u201cMove the photo archive\u201d. "
                                     "Open its card to see where it stands.")
    wait_for(lambda: len(hermes.calls) == 2)
    assert sent == []
    assert "Trying the photo move again." not in said(server)


def test_retrying_a_card_that_stands_for_several_stopped_jobs_points_at_the_card(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    card_shows(monkeypatch, service, run_id, group=[{"run_id": run_id}, {"run_id": "run_other"}])
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying those again."))
    body = post(server, {"text": "try those again", "client_id": "c_those"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"] == "Those jobs stopped together. Open that card to retry one."
    assert sent == []


def test_two_jobs_stopped_on_one_cause_fold_into_one_card_and_retry_points_at_it(server, service, hermes, monkeypatch):
    hermes.fail_with = "Provider authentication failed: invalid api key"
    runs = []
    for n, what in enumerate(("Move the photo archive", "Rename the scans")):
        coordinator(service, tool("start_job", request=what, more_jobs=[], reply="On it."))
        body = post(server, {"text": what.lower(), "client_id": f"c_fold{n}"})[1]
        wait_for(lambda: not service.home_chat.pending(body["message"]["id"]), timeout=60)
        runs.append(service.home_chat._rows("WHERE id=?", (body["message"]["id"][2:],), limit=1)[0]["run_id"])
    card = wait_for(lambda: [i for i in items(server) if i.get("stopped_count") == 2])[0]
    assert sorted(g["run_id"] for g in card["group"]) == sorted(runs)
    hermes.fail_with = None   # only once both read as stopped, as failed_job does
    sent: list[str] = []
    monkeypatch.setattr(service, "task_message", lambda *a, **k: sent.append(a[0]) or {})
    coordinator(service, tool("retry_job", job="j1", reply="Trying those again."))
    body = post(server, {"text": "try those again", "client_id": "c_foldretry"})[1]
    assert body["action"] == "none"
    assert body["reply"]["text"] == "Those jobs stopped together. Open that card to retry one."
    assert sent == []


@pytest.mark.parametrize("card,line", [
    # Queued in its own chat: now.py's waiting card without "can_start_now".
    ({"kind": "waiting"}, "I can't start the A quiet cafe near the river early. Open its card to see what it's waiting on."),
    ({"kind": "waiting", "dismissed_question": True}, "The A quiet cafe near the river is waiting on your answer."),
    ({"kind": "question"}, "The A quiet cafe near the river is waiting on your answer."),
])
def test_start_job_now_on_a_waiting_job_that_cannot_start_early_says_why(
        server, service, hermes, monkeypatch, card, line):
    run_id, _ = start_held(server, service, hermes)
    card_shows(monkeypatch, service, run_id, **card)
    started: list[str] = []
    monkeypatch.setattr(service, "start_now", lambda rid: started.append(rid))
    coordinator(service, tool("start_job_now", job="j1", reply="Starting it now."))
    body = post(server, {"text": "just start it", "client_id": "c_now"})[1]
    assert body["action"] == "none" and started == []
    assert body["reply"]["text"] == line


def test_a_picture_with_a_retry_starts_a_job_and_never_says_it_retried(
        server, service, hermes, reads_images, monkeypatch):
    run_id = failed_job(server, service, hermes)
    a = stage(server, jpeg())[1]["id"]
    sent: list[str] = []
    real = service.task_message
    monkeypatch.setattr(service, "task_message", lambda rid, *x, **k: sent.append(rid) or real(rid, *x, **k))
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    status, body = post(server, {"text": "try that again", "attachments": [a], "client_id": "c_pic"})
    assert status == 200 and body["action"] == "start"
    wait_for(lambda: hermes.calls[1:])
    assert sent == [] and kind_of(server, run_id) == "stopped"
    assert "Trying the photo move again." not in said(server)


def test_a_picture_with_a_retry_note_written_twice_starts_a_job_and_says_nothing_false(
        server, service, hermes, reads_images):
    run_id = failed_job(server, service, hermes)
    a = stage(server, jpeg())[1]["id"]
    note = "Trying the photo move again.\n(retry_job called: job j1)"
    coordinator(service, note, note)
    status, body = post(server, {"text": "try that again", "attachments": [a], "client_id": "c_pic"})
    assert status == 200 and body["action"] == "start" and body["reply"] is None
    wait_for(lambda: hermes.calls[1:])
    assert kind_of(server, run_id) == "stopped"
    assert not [line for line in said(server) if "Trying" in line or "Ask me once more" in line]


def test_a_picture_with_a_start_job_now_starts_a_job_and_never_says_it_started(
        server, service, hermes, repo, reads_images, monkeypatch):  # noqa: F811
    _, second, _ = two(server, service, hermes, repo)
    wait_for(lambda: kind_of(server, second["run_id"]) == "waiting")
    a = stage(server, jpeg())[1]["id"]
    started: list[str] = []
    real = service.start_now
    monkeypatch.setattr(service, "start_now", lambda rid: started.append(rid) or real(rid))
    coordinator(service, tool("start_job_now", job="j1", reply="Starting the settings refactor now."))
    status, body = post(server, {"text": "just start it", "attachments": [a], "client_id": "c_pic"})
    assert status == 200 and body["action"] == "start"
    call = wait_for(lambda: hermes.calls[1:])[0]
    assert "settings page" not in str(call["input"])
    assert started == [] and kind_of(server, second["run_id"]) == "waiting"
    assert not [line for line in said(server) if "Starting" in line]


def test_a_retry_sends_a_long_request_as_one_line_cut_to_what_a_message_holds(server, service, hermes, monkeypatch):
    run_id = failed_job(server, service, hermes)
    monkeypatch.setattr(service.home_chat, "_request", lambda rid: "move the photo\narchive " + "x" * 5000)
    sent: list[str] = []
    real = service.task_message
    monkeypatch.setattr(service, "task_message",
                        lambda rid, msg, *a, **k: sent.append(msg["text"]) or real(rid, msg, *a, **k))
    coordinator(service, tool("retry_job", job="j1", reply="Trying the photo move again."))
    body = post(server, {"text": "try that again", "client_id": "c_long"})[1]
    assert body["action"] == "retry"
    assert sent == ["That failed. Please try again: move the photo archive " + "x" * 377]


def test_a_state_note_before_a_full_stop_still_counts_and_a_numeric_extra_is_ignored():
    noted = HC.parse("Trying it again.\n(retry_job called: job j1).", {"j1": "run_1"})
    assert noted["unkept"] == "retry_job" and noted["reply"] == "Trying it again."
    assert HC.parse('{"action": "retry", "job": "j9", "reply": "Again.", "extra": 3}', {"j1": "run_1"}) == {
        "reply": "I couldn't tell which job you mean. Which one?", "action": "none", "run_id": None,
        "request": None, "extra": []}

"""SPK-686: a card button the agent offered (Start the fix) shows its own progress on the card.

No pop-up asks first (only a button that interrupts, destroys or spends does), the press reaches its
task once however many times or places it is tapped, and every read of the task says what became
of it: Sent, Queued, Working on it, Done, or Didn't go through."""
import json

from fakes import http, wait_for
from test_routing import start_call, tasks
from test_task_messages import one_task

from speakeasy import card_press as CP
from speakeasy import views

PR = {"kind": "pr", "repo": "fieldnote/app", "number": 418, "title": "Share sheet fix", "state": "failing",
      "reason": "UI tests failed on the share sheet.", "checks": [{"name": "UI tests", "state": "failed"}],
      "url": "https://github.com/fieldnote/app/pull/418",
      "actions": [{"label": "Start the fix", "primary": True}, {"label": "Restart the runner"}]}
PR_SAID = "PR #418 Share sheet fix is failing UI tests."


def press(server, run_id, action="do_0", view=0):
    return http(server.base_url, "POST", f"/voice/work/{run_id}/card-action", {"view": view, "action": action},
                server.token)


def finished_with_card(server, service, worker, words="Why is PR 418 failing?"):
    task = one_task(server, worker, words, status="completed")
    [card] = views.shape([views.clean(PR)], PR_SAID, "")
    key = service.store.key_for_run(task["run_id"])
    result = service.store.run_result(task["run_id"])[1]
    service.store.set_result(key, {**result, "views": [card]})
    return task, card


# -- what asks first -----------------------------------------------------------------------------------

def test_an_offered_next_step_goes_without_a_pop_up_and_harmful_or_paid_ones_still_ask():
    [card] = views.shape([views.clean(PR)], PR_SAID, "")
    assert [(a["label"], a["style"], a["confirm"]) for a in card["actions"]] == [
        ("Start the fix", "primary", False), ("Restart the runner", "destructive", True)]
    paid = {**PR, "actions": [{"label": "Buy the bigger runner"}, {"label": "Rebase on main"}]}
    [card] = views.shape([views.clean(paid)], PR_SAID, "")
    assert [(a["label"], a["confirm"]) for a in card["actions"]] == [
        ("Buy the bigger runner", True), ("Rebase on main", False)]


# -- the press, followed -------------------------------------------------------------------------------

def test_a_press_starts_the_work_once_and_the_card_follows_it_to_done(server, service, hermes):
    _, worker = start_call(server, service)
    task, _ = finished_with_card(server, service, worker)
    status, body = press(server, task["run_id"])
    assert status == 200, body
    assert body["progress"]["state"] in ("started", "done") and body["progress"]["run_id"]
    wait_for(lambda: len(hermes.calls) >= 2)
    assert "Start the fix (PR #418)." in hermes.calls[1]["input"]
    # The same button again (a second tap, the Mac and the iPhone): never a second start.
    status, again = press(server, task["run_id"])
    assert status == 200 and again["progress"]["run_id"] == body["progress"]["run_id"]
    assert len(hermes.calls) == 2
    # Every read of the task draws it on the button; the follow-up finishing makes it Done.
    wait_for(lambda: [t for t in tasks(server) if t.get("run_id") == body["progress"]["run_id"]
                      and t["status"] == "completed"])
    shown = service.store.work(task["run_id"])["result"]["views"][0]["actions"]
    assert shown[0]["progress"]["state"] == "done" and shown[0]["progress"]["label"] == "Done"
    assert "progress" not in shown[1]
    assert CP.PRESSES not in service.store.work(task["run_id"])["result"]      # kept server-side only


def test_a_press_into_a_running_task_reads_sent_then_working(server, service, hermes):
    hermes.hold = True
    _, worker = start_call(server, service)
    task = one_task(server, worker, "Check the share sheet tests")
    [card] = views.shape([views.clean(PR)], PR_SAID, "")
    key = service.store.key_for_run(task["run_id"])
    service.store.set_result(key, {"views": [card]})
    status, body = press(server, task["run_id"])
    assert status == 200, body
    assert body["progress"]["state"] in ("sent", "queued"), body
    assert len(hermes.steers) + len(service.store.queued_messages([key])) == 1


def test_a_press_that_did_not_go_through_says_so_and_can_be_pressed_again(server, service, hermes):
    _, worker = start_call(server, service)
    task, _ = finished_with_card(server, service, worker)
    key = service.store.key_for_run(task["run_id"])
    result = service.store.run_result(task["run_id"])[1]
    failed = {"client_id": CP.client_id(task["run_id"], 0, "do_0", 0), "at": 1.0, "attempt": 0,
              "error": "Couldn't reach Hermes"}
    service.store.set_result(key, CP.record(result, 0, "do_0", failed))
    shown = service.store.work(task["run_id"])["result"]["views"][0]["actions"][0]
    assert shown["progress"] == {"state": "failed", "label": "Couldn't reach Hermes", "at": 1.0}
    status, body = press(server, task["run_id"])
    assert status == 200 and body["progress"]["state"] in ("started", "done"), body
    stored = service.store.run_result(task["run_id"])[1][CP.PRESSES]["0|do_0"]
    assert stored["attempt"] == 1 and stored["client_id"] != failed["client_id"]


# -- what each record reads as -------------------------------------------------------------------------

def _resolve(press, queued=None, steered=None, runs=None):
    return CP.resolve(press, queued=lambda c: queued, steered=lambda c: steered,
                      run_status=lambda r: (runs or {}).get(r))


def test_each_record_reads_as_one_plain_state():
    assert _resolve({"delivered_as": "queued", "client_id": "c"}, queued={"state": "queued"})["state"] == "queued"
    assert _resolve({"delivered_as": "queued", "client_id": "c"}, queued={"state": "unused"})["state"] == "failed"
    sent_on = {"state": "sent", "reply": {"delivered_as": "follow_up", "run_id": "run_2"}}
    assert _resolve({"delivered_as": "queued", "client_id": "c"}, queued=sent_on,
                    runs={"run_2": "running"})["state"] == "started"
    assert _resolve({"delivered_as": "steer", "client_id": "c", "run_id": "run_1"},
                    steered={"state": "sent"})["state"] == "sent"
    assert _resolve({"delivered_as": "steer", "client_id": "c", "run_id": "run_1"},
                    steered={"state": "seen"}, runs={"run_1": "completed"})["state"] == "done"
    assert _resolve({"delivered_as": "steer", "client_id": "c"}, steered={"state": "unused"})["label"] == \
        "The task stopped before reading this"
    assert _resolve({"delivered_as": "steer", "client_id": "c"},
                    steered={"state": "follow_up", "follow_up_run": "run_3"}, runs={"run_3": "failed"})["state"] == "failed"
    assert _resolve({"delivered_as": "follow_up", "run_id": "run_4"}, runs={"run_4": "cancelled"})["label"] == \
        "It stopped before finishing"
    assert json.dumps(_resolve({"delivered_as": "pending"}))


def test_a_started_press_carries_the_task_s_own_live_line():
    lines = {"run_5": "  Rebasing   on main ", "run_6": None}
    resolve = lambda press, runs: CP.resolve(press, queued=lambda c: None, steered=lambda c: None,
                                             run_status=lambda r: runs.get(r), run_line=lambda r: lines.get(r))
    started = resolve({"delivered_as": "follow_up", "run_id": "run_5"}, {"run_5": "running"})
    assert (started["state"], started["label"]) == ("started", "Rebasing on main")
    assert resolve({"delivered_as": "follow_up", "run_id": "run_6"}, {"run_6": "running"})["label"] == "Working on it"
    # A finished one says Done, never its last live line.
    assert resolve({"delivered_as": "follow_up", "run_id": "run_5"}, {"run_5": "completed"})["label"] == "Done"

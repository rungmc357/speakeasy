"""SPK-645: a Home message that clarifies a running job goes into that job (a steer), never a second
job; an ambiguous one asks which job; the job's card says it was updated. The coordinator model is
scripted (test_home_chat.coordinator). Invented data only."""
from __future__ import annotations

import pytest

from fakes import http, wait_for
from speakeasy import steer_match as SM
from test_home_chat import coordinator, post
from test_routing import tasks


def now_items(server):
    return http(server.base_url, "GET", "/voice/now?tz=America/New_York", None, server.token)[1]["items"]


def start(server, service, hermes, words, request, cid):
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": request, "more_jobs": [], "reply": "Let me look into that."}})
    run_id = post(server, {"text": words, "client_id": cid})[1]["run_id"]
    wait_for(lambda: (service.store.work(run_id) or {}).get("status") == "running")
    return run_id


def working(server, run_id):
    return [i for i in now_items(server) if i.get("run_id") == run_id and i.get("kind") == "working"]


# -- the match rule (pure) --------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["make it nonstop only", "actually under $300", "only nonstop please",
                                  "skip the red-eyes", "no, Friday instead", "make that a window seat"])
def test_changes_are_recognized(text):
    assert SM.is_change(text)


@pytest.mark.parametrize("text", ["what's the weather in Denver?", "find me a dentist open Saturday",
                                  "book a table for two at 7", "how are you", "also find a birthday gift for a cyclist",
                                  "make me a packing list for a beach weekend with the kids and the dog please now"])
def test_new_asks_are_not_changes(text):
    assert not SM.is_change(text)


@pytest.mark.parametrize("said, words", [("make it nonstop only", "nonstop only"),
                                         ("Actually, make it under $300 please", "under $300"),
                                         ("Nonstop only", "nonstop only"), ("switch it to Friday", "Friday")])
def test_the_card_names_the_change_in_few_words(said, words):
    assert SM.change_words(said) == words


def test_matching_by_topic_then_by_the_conversation():
    running = {"r1": {"title": "Flights to Denver", "line": ""}, "r2": {"title": "Hotels near the lake", "line": ""}}
    assert SM.matches("make it nonstop only", "Find nonstop flights to Denver", running, None) == ["r1"]
    assert SM.matches("make it nonstop only", "Make it nonstop only", running, "r2") == ["r2"]
    assert sorted(SM.matches("make it nonstop only", "Make it nonstop only", running, None)) == ["r1", "r2"]
    assert SM.matches("skip the pool", None, {"r1": running["r1"]}, None) == []    # own topic, no match
    assert SM.pick_from_answer("the flights one", ["r1", "r2"], {"r1": "Flights to Denver",
                                                                 "r2": "Hotels near the lake"}) == "r1"
    assert SM.pick_from_answer("the second", ["r1", "r2"], {}) == "r2"


# -- through Home -----------------------------------------------------------------------------------

def test_a_clarification_steers_the_running_job_with_no_duplicate(server, service, hermes):
    hermes.hold = True
    run_id = start(server, service, hermes, "find flights to Denver next Friday", "Find flights to Denver next Friday",
                   "c_fl1")
    # The model misreads the clarification as new work: the check still sends it into the running job.
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": "Find nonstop-only flights to Denver next Friday", "more_jobs": [],
                                   "reply": "Got it, nonstop only."}})
    status, body = post(server, {"text": "make it nonstop only", "client_id": "c_fl2"})
    assert status == 200 and body["action"] == "follow_up", body
    steered = wait_for(lambda: hermes.steers)
    assert steered[0][0] == run_id and "nonstop" in steered[0][1].lower()
    assert len(hermes.calls) == 1 and len(tasks(server)) == 1            # no second job
    item = wait_for(lambda: working(server, run_id))[0]
    assert item["line"] == "Updated: nonstop only" and item["updated"] == "nonstop only"


def test_a_message_job_call_also_marks_the_card(server, service, hermes):
    hermes.hold = True
    run_id = start(server, service, hermes, "find flights to Denver", "Find flights to Denver", "c_mj1")
    coordinator(service, {"tool": "message_job", "text": "",
                          "args": {"job": "j1", "request": "Only nonstop flights", "reply": "Nonstop only, got it."}})
    assert post(server, {"text": "make it nonstop only", "client_id": "c_mj2"})[1]["action"] == "follow_up"
    wait_for(lambda: hermes.steers)
    assert len(tasks(server)) == 1
    assert wait_for(lambda: working(server, run_id))[0]["line"] == "Updated: nonstop only"


def test_an_unrelated_message_starts_a_new_job(server, service, hermes):
    hermes.hold = True
    start(server, service, hermes, "find flights to Denver", "Find flights to Denver", "c_un1")
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": "Find a dentist open Saturday", "more_jobs": [],
                                   "reply": "Looking for a dentist."}})
    body = post(server, {"text": "find me a dentist open saturday", "client_id": "c_un2"})[1]
    assert body["action"] == "start"
    wait_for(lambda: len(hermes.calls) == 2)
    assert not hermes.steers and len(tasks(server)) == 2


def test_an_ambiguous_change_asks_which_job_then_steers_the_one_named(server, service, hermes):
    hermes.hold = True
    flights = start(server, service, hermes, "find flights to Denver", "Find flights to Denver", "c_am1")
    hotels = start(server, service, hermes, "find a hotel near the lake", "Find a hotel near the lake", "c_am2")
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": "Make it cheaper", "more_jobs": [], "reply": "Sure."}})
    status, body = post(server, {"text": "make it cheaper", "client_id": "c_am3"})
    assert status == 200 and body["action"] == "none" and body["run_id"] is None
    asked = body["reply"]["text"]
    assert asked.startswith("Which one should I change") and "flights" in asked.lower() and "hotel" in asked.lower()
    assert not hermes.steers and len(hermes.calls) == 2                  # nothing guessed, nothing started
    # The answer names the job: the change goes there.
    coordinator(service, {"reply": "Okay.", "action": "none"})
    body = post(server, {"text": "the flights one", "client_id": "c_am4"})[1]
    assert body["action"] == "follow_up"
    assert body["reply"]["text"] == "Cheaper."
    steered = wait_for(lambda: hermes.steers)
    assert steered[0][0] == flights and "cheaper" in steered[0][1].lower()
    assert len(tasks(server)) == 2
    assert wait_for(lambda: working(server, flights))[0]["line"] == "Updated: cheaper"
    assert "updated" not in working(server, hotels)[0]


def test_three_asks_in_one_turn_stay_three_jobs_while_a_job_runs(server, service, hermes):
    """SPK-172's replay: several asks in one message are separate jobs, never steers."""
    hermes.hold = True
    start(server, service, hermes, "find flights to Denver", "Find flights to Denver", "c_3a")
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": "Only show nonstop flights to Denver",
                                   "more_jobs": ["Find a hotel near the lake", "Rent a car at the Denver airport"],
                                   "reply": "Three things, on it."}})
    body = post(server, {"text": "only nonstop, and a hotel near the lake, and a rental car",
                         "client_id": "c_3b"})[1]
    assert body["action"] == "start"
    wait_for(lambda: len(hermes.calls) == 4)
    assert not hermes.steers


def test_a_change_with_nothing_running_is_left_to_the_coordinator(server, service, hermes):
    coordinator(service, {"tool": "start_job", "text": "",
                          "args": {"request": "Find nonstop flights to Denver", "more_jobs": [],
                                   "reply": "Looking for nonstop flights."}})
    body = post(server, {"text": "only nonstop flights to Denver", "client_id": "c_none"})[1]
    assert body["action"] == "start"
    wait_for(lambda: hermes.calls)
    assert not hermes.steers

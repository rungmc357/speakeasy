"""SPK-766 call replay, invented wording: "is the Marlow 4.2 build shipping to the beta crew today?", then
"also, what's the status on the Marlow 4.3 build?". The second ask is about another version, so it gets a
task of its own whoever picked the first task for it (routing model, the voice's mark, the focused task).
A version said before its naming word ("the 4.3 build") or alone next to the task's ("what about 4.3?")
counts, the way "release 42" already did (SPK-172). Follow-ups about the same job still join it, including
ones full of times and minutes ("anything earlier than eight thirty?" on a dinner search)."""
from __future__ import annotations

import pytest

from fakes import wait_for
from speakeasy import recap, router
from test_call_replay_spk172 import PICKS, asks, finished, model_says, open_tasks_in, asked, say, start, started

ASK_42 = "Is the Marlow 4.2 build shipping to the beta crew today?"
ASK_43 = "Also, what's the status on the Marlow 4.3 build?"

OTHER_VERSION = [
    (ASK_42, ASK_43),
    (ASK_42, "Also, what's the status on the 4.3 build?"),
    (ASK_42, "and the Marlow 4.3 release?"),
    (ASK_42, "what about 4.3?"),
    (ASK_42, "Is version 4.3 out yet?"),
    ("Did the 2.10 release go out?", "what about the 2.11 release?"),
]

SAME_JOB = [
    (ASK_42, "Also, is the Marlow 4.2 build on TestFlight yet?"),
    (ASK_42, "and is it on TestFlight yet?"),
    (ASK_42, "send it to all 30 testers"),
    (ASK_42, "does it take 4.5 hours to process?"),
    (ASK_42, "the beta costs $4.50 a seat, right?"),
    (ASK_42, "check it on iOS 18.2 too"),
    # The call this came from: a dinner search, then follow-ups full of times and minutes. Same job.
    ("Find a dinner spot halfway between us, about twenty five minutes from both, a hundred bucks a person",
     "Is there anything earlier than eight thirty? Ideally eight o'clock"),
    ("Is there anything earlier than eight thirty? (following up: Find a dinner spot halfway between us)",
     "Are you sure you have her address right? None of these are fifteen minutes from her"),
    ("upgrade the repo to Python 3.11", "use Python 3.12 instead"),
]


@pytest.mark.parametrize("how", PICKS)
@pytest.mark.parametrize("task, words", OTHER_VERSION)
def test_an_ask_about_another_version_gets_its_own_task(how, task, words):
    d = PICKS[how](words, [router.OpenTask("call_m42", task, "running", "", 40.0)])
    assert d.parts == [router.Part(router.NEW, words)], d


@pytest.mark.parametrize("how", PICKS)
@pytest.mark.parametrize("task, words", SAME_JOB)
def test_a_follow_up_about_the_same_job_still_joins_it(how, task, words):
    d = PICKS[how](words, [router.OpenTask("call_m42", task, "running", "", 40.0)])
    assert d.parts == [router.Part("follow_up", words, "call_m42")], d


def test_another_version_is_not_a_repeat_ask_about_the_first():
    """The 4.3 status is no repeat of the 4.2 ask: answering it from 4.2's result is the fold the call saw."""
    assert not recap.same_subject(ASK_43, ASK_42)
    assert recap.same_subject("what's the status on the Marlow 4.2 build?", ASK_42)


def test_a_version_before_its_naming_word_is_named():
    assert recap.keyed(ASK_42) == {"build": {"4.2"}}
    assert recap.keyed(ASK_43, task=False) == {"build": {"4.3"}}
    # A count of things before a naming word still names nothing.
    assert recap.keyed("fix the 12 release blockers") == {}


def test_the_call_replay_keeps_the_4_3_status_off_the_4_2_task(home, hermes):
    """The replay: 4.2's ask ran and finished; then the 4.3 status came back from the routing model as a
    follow-up to it. What the person saw: one task, '<4.2 ask> (following up: 4.3 status)'."""
    def route(messages):
        tasks = open_tasks_in(messages)
        if asked(messages).startswith(ASK_43) and tasks:
            return model_says(follow_up=tasks[-1][0])
        return model_says(parts=[asked(messages)])

    svc, worker = start(home, route)
    try:
        say(worker, "call_m42", ASK_42)
        wait_for(lambda: finished(worker, "call_m42"), timeout=10)
        say(worker, "call_m43", ASK_43)
        wait_for(lambda: started(worker, "call_m43"), timeout=10)
        assert (asks(svc, worker), worker.last_routed) == ({"call_m42": ASK_42, "call_m43": ASK_43}, None)
    finally:
        svc.close()


def test_the_call_replay_still_joins_a_same_version_follow_up(home, hermes):
    same = "Also, is the Marlow 4.2 build on TestFlight yet?"

    def route(messages):
        tasks = open_tasks_in(messages)
        if asked(messages).startswith(same) and tasks:
            return model_says(follow_up=tasks[-1][0])
        return model_says(parts=[asked(messages)])

    svc, worker = start(home, route)
    try:
        say(worker, "call_m42", ASK_42)
        wait_for(lambda: finished(worker, "call_m42"), timeout=10)
        say(worker, "call_more", same)
        wait_for(lambda: started(worker, "call_more"), timeout=10)
        assert asks(svc, worker)["call_more"] == f"{same} (following up: {ASK_42})"
    finally:
        svc.close()

"""SPK-697: "read it out to me" about an answer that already exists is read from the stored answer at
once, never a new task ("on it", minutes of work, then another short line). All content is invented.
"""
from __future__ import annotations

import time

import pytest

from fakes import SDP, http, wait_for
from speakeasy import readback
from speakeasy.prompt import builder as P

PLAN = """Here's the garden plan for this week.

## Monday
- Turn the compost and water the tomato beds.
- Stake the pole beans along the north fence.

## Wednesday
1. Plant the second row of carrots.
2. Thin the lettuce to one plant every six inches.

## Saturday
- Mulch the strawberry patch with straw.
- Check the drip line timer at [the hardware store page](https://example.com/timer) and set it to 6 AM.

```
gardenctl schedule --zone north --at 06:00
```
gate password: fern-maple-not-real
Notes are in ~/garden/plan.md if you want them.

DONE: Garden plan written
SCREEN: Six jobs across three days; Saturday's timer change matters most.
SPOKEN: Six jobs across three days, starting with the compost on Monday."""


def start_call(server, service, key):
    status, session = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token,
                           {"Idempotency-Key": key})
    assert status == 201, session
    return session, service.workers[-1]


def spoken(worker):
    return [c for k, _, c in worker.sent if k == "session.commentary.append"]


def say(worker, delegation_id, words, at):
    worker.feed({"type": "session.input_transcript.delta", "delta": words, "start_ms": at, "end_ms": at + 1})
    worker.feed({"type": "session.delegation.created", "offset_ms": at + 5,
                 "delegation": {"id": delegation_id, "target": "client"}})


def voice(worker, words, at):
    worker.feed({"type": "session.output_transcript.delta", "delta": words, "start_ms": at, "end_ms": at + 1})


def finished_plan(server, service, hermes, key):
    hermes.responder = lambda prompt, sid: PLAN
    _, worker = start_call(server, service, key)
    say(worker, "call_1", "Write me a garden plan for this week", 10)
    wait_for(lambda: any("compost on Monday" in s for s in spoken(worker)), timeout=15)
    voice(worker, "Six jobs across three days, starting with the compost on Monday.", 20)
    return worker


# -- recognising a read-back -----------------------------------------------------------------------

@pytest.mark.parametrize("said", [
    "read it out to me", "Can you read me that?", "read that back to me please", "Okay, read it out loud",
    "what did it say", "what does the report say", "read me the summary", "walk me through it",
    "let me hear it", "give me the whole thing",
])
def test_read_backs_are_recognised(said):
    assert readback.ask_kind(said) == readback.READ, said


@pytest.mark.parametrize("said", [
    "read my latest email", "read the news", "read the email from Dana", "tell me more about Lisbon",
    "read it out to me and then book the table for eight at the place on Fifth", "go on", "keep going",
])
def test_new_asks_are_not_read_backs(said):
    assert readback.ask_kind(said) is None, said


def test_go_on_continues_only_a_read_back_under_way():
    assert readback.ask_kind("tell me more") == readback.MORE
    assert readback.ask_kind("go on") is None
    assert readback.ask_kind("go on", reading=True) == readback.MORE
    assert readback.ask_kind("keep going", reading=True) == readback.MORE


def test_the_script_says_the_content_and_never_secrets_commands_links_or_paths():
    script = readback.speakable(PLAN)
    for said in ("Turn the compost", "pole beans", "second row of carrots", "one plant every six inches",
                 "Mulch the strawberry patch", "the hardware store page", "Monday.", "Saturday."):
        assert said in script, said
    for never in ("fern-maple", "gardenctl", "https://", "example.com", "~/garden", "plan.md", "```", "##", "**"):
        assert never not in script, never
    assert "command for you on screen" in script


def test_long_answers_are_read_in_parts_of_whole_sentences():
    script = " ".join(f"Step {i} is to water bed number {i} before nine in the morning." for i in range(1, 80))
    parts = readback.parts(script)
    assert len(parts) > 1 and all(len(p) <= readback.PART_CHARS for p in parts)
    assert " ".join(parts) == script
    note = P.read_back("Garden plan", parts[0], 1, len(parts))
    assert len(note) <= 2000 and parts[0] in note and "ask once" in note


# -- on a call -----------------------------------------------------------------------------------

def test_read_it_out_reads_the_stored_answer_without_starting_a_task(server, service, hermes):
    worker = finished_plan(server, service, hermes, "req_rb_1")
    runs_before = len(hermes.runs)
    t0 = time.monotonic()
    say(worker, "call_2", "Read it out to me", 30)
    answer = wait_for(lambda: [s for s in spoken(worker) if "Read this to them now" in s], timeout=5)[-1]
    assert time.monotonic() - t0 < 2.0
    for said in ("Turn the compost", "pole beans", "second row of carrots", "Mulch the strawberry patch"):
        assert said in answer, said
    assert "fern-maple" not in answer and "gardenctl" not in answer and "https://" not in answer
    time.sleep(0.5)
    assert len(hermes.runs) == runs_before, "a read-back started a new task"


def test_tell_me_more_after_the_short_line_reads_the_whole_answer(server, service, hermes):
    worker = finished_plan(server, service, hermes, "req_rb_2")
    runs_before = len(hermes.runs)
    say(worker, "call_2", "Tell me more", 30)
    answer = wait_for(lambda: [s for s in spoken(worker) if "Read this to them now" in s], timeout=5)[-1]
    assert "second row of carrots" in answer
    voice(worker, "Here's the whole plan. Monday, turn the compost and water the tomato beds.", 35)
    say(worker, "call_3", "what else did it say", 40)
    wait_for(lambda: [s for s in spoken(worker) if "that was all of it" in s], timeout=5)
    time.sleep(0.3)
    assert len(hermes.runs) == runs_before


def test_a_long_answer_is_read_in_parts_and_go_on_carries_on(server, service, hermes):
    steps = "\n".join(f"- Day {i}: water bed number {i} before nine and note how the seedlings look." for i in range(1, 60))
    hermes.responder = lambda prompt, sid: (f"The watering rota.\n{steps}\nDONE: Rota written\n"
                                            "SCREEN: Fifty-nine days planned.\nSPOKEN: Fifty-nine days, one bed a day.")
    _, worker = start_call(server, service, "req_rb_4")
    say(worker, "call_1", "Make me a watering rota for the beds", 10)
    wait_for(lambda: any("one bed a day" in s for s in spoken(worker)), timeout=15)
    voice(worker, "Fifty-nine days, one bed a day.", 20)
    runs_before = len(hermes.runs)
    say(worker, "call_2", "read it out to me", 30)
    first = wait_for(lambda: [s for s in spoken(worker) if "Read this to them now" in s], timeout=5)[-1]
    assert "Day 1:" in first and "parts" in first and "Day 59" not in first
    voice(worker, "Day one, water bed number one before nine. Want the rest?", 35)
    say(worker, "call_3", "go on", 40)
    wait_for(lambda: len([s for s in spoken(worker) if "Read this to them now" in s]) >= 2, timeout=5)
    second = [s for s in spoken(worker) if "Read this to them now" in s][-1]
    assert "part 2 of" in second and "Day 1:" not in second
    time.sleep(0.3)
    assert len(hermes.runs) == runs_before


def test_a_new_read_ask_still_goes_to_work(server, service, hermes):
    worker = finished_plan(server, service, hermes, "req_rb_3")
    runs_before = len(hermes.runs)
    say(worker, "call_2", "Read my latest email from the landlord", 30)
    wait_for(lambda: len(hermes.runs) > runs_before, timeout=10)
    assert not [s for s in spoken(worker) if "Read this to them now" in s]

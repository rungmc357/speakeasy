"""SPK-695: two registers for the ear, set by the ask. A lookup (or a result nobody asked to hear) keeps
SPK-647's short ear line; "read it out" / "walk me through it" gets the whole thing, untrimmed, read in
parts; "your answers are very short" keeps later results long for the rest of the call. Invented data only."""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

from speakeasy import text as T
from speakeasy.prompt import builder as P

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import spoken_eval  # noqa: E402

STEPS = ["Freeze the feature list on Monday and tell the team what made the cut.",
         "Run the beta with forty testers for a week and collect their notes in one place.",
         "Fix the top five bugs the testers find, starting with the sign-in loop.",
         "Record the demo video on Thursday with the new onboarding screens.",
         "Send the press note on Friday morning to the twelve writers on the list.",
         "Open the waitlist at noon and watch the sign-ups for the first hour."]
PLAN = ("Here's the launch plan.\n\n" + "\n".join(f"{i}. {s}" for i, s in enumerate(STEPS, 1)) +
        "\n\nRun this to start the beta:\n\n```\nbrew services start demo-beta && open ~/Projects/demo\n```\n\n"
        "The full checklist is at https://example.com/launch for reference.\n"
        "The settings live in ~/Projects/demo/launch.yaml now.\n"
        "DONE: Plan written\nSCREEN: Six steps; the launch is Friday.\n")
LEAD_IN = PLAN + "SPOKEN: Here's the plan; it has six steps.\n"
SCRIPTED = PLAN + "SPOKEN: " + " ".join(f"Step {i}: {s}" for i, s in enumerate(STEPS, 1)) + "\n"
WEATHER = "Sunny tomorrow in Lisbon, high of 72, low of 58, no rain.\nDONE: Forecast\nSPOKEN: Sunny and 72 tomorrow, no rain."
UNSAFE = re.compile(r"https?://|example\.com|~/|/Projects|brew |&&|`|sk-|launch\.yaml")


def _names_every_step(said: str) -> bool:
    return all(s.rstrip(".") in said for s in STEPS)


# -- what counts as asking ----------------------------------------------------------------------------

def test_read_out_asks_are_heard_and_lookups_are_not():
    for ask in ("Read the plan out loud", "read out the plan", "walk me through it", "talk me through the launch",
                "spell it out for me", "go into detail on the beta", "explain the plan in depth",
                "read me the plan"):
        assert T.wants_read_out(ask), ask
    for ask in ("what's the weather tomorrow", "check the build", "read my mind", "how long is the flight",
                "read out the plan, actually just the headline"):
        assert not T.wants_read_out(ask), ask


def test_the_register_for_the_call_follows_the_newest_ask():
    assert T.answer_register(["your answers are very short", "what's the forecast"]) == "long"
    assert T.answer_register(["meeting mode", "ok keep it short"]) == "short"
    assert T.answer_register("exit meeting mode") == "short"
    assert T.answer_register(["what's the forecast"]) is None
    assert T.answer_register("Your replies are way too short.") == "long"


# -- the long register ----------------------------------------------------------------------------------

def test_read_the_plan_out_loud_names_every_step_untrimmed():
    for answer in (LEAD_IN, SCRIPTED):
        r = T.split_result(answer, (), long=True)
        assert r["register"] == "long"
        assert _names_every_step(r["spoken"]), r["spoken"]
        assert len(r["spoken"].split()) > T.EAR_WORDS * 2
        assert r["headline"] == "Six steps; the launch is Friday."        # the screen line stays short
        assert r["screen"] == "Six steps; the launch is Friday."


def test_a_read_out_never_contains_a_command_path_url_or_secret():
    secret = "sk" + "-" + "abcdefgh12345678"
    answer = SCRIPTED.replace("SPOKEN: ", f"SPOKEN: Your key is {secret}. Open https://example.com/launch now. ")
    r = T.split_result(answer, (), long=True)
    assert not UNSAFE.search(r["spoken"]), r["spoken"]
    assert secret not in r["spoken"]
    assert _names_every_step(r["spoken"])
    assert T.READ_OUT_COMMAND_SPOKEN in r["spoken"]                       # the command is pointed at, not read


def test_a_twin_read_out_in_the_script_is_said_once():
    r = T.split_result(SCRIPTED, (), long=True)
    assert r["spoken"].count(STEPS[2].rstrip(".")) == 1


def test_a_read_out_comes_in_parts_of_three_or_four_sentences():
    r = T.split_result(SCRIPTED, (), long=True)
    parts = T.read_out_chunks(r["spoken"])
    assert len(parts) >= 2
    for part in parts:
        n = len(re.findall(r"[.!?](?:\s|$)", part))
        assert 1 <= n <= 5 and len(part) <= 1800, part
    assert " ".join(parts) == r["spoken"]


def test_a_quick_fact_stays_short_in_both_registers():
    assert len(T.split_result(WEATHER, ())["spoken"].split()) <= T.EAR_WORDS
    long = T.split_result(WEATHER, (), long=True)
    assert len(long["spoken"].split()) <= T.EAR_WORDS and "72" in long["spoken"]


def test_without_the_ask_a_long_answer_keeps_the_short_ear_line():
    r = T.split_result(SCRIPTED, ())
    assert "register" not in r and len(r["spoken"].split()) <= T.EAR_WORDS


def test_the_brief_lifts_the_word_cap_only_for_a_read_out():
    assert "no word limit" in P.READ_OUT_FOCUS and "30-word" in P.READ_OUT_FOCUS
    assert "URL" in P.READ_OUT_FOCUS and "secret" in P.READ_OUT_FOCUS
    rules = (Path(P.__file__).parent / "rules.md").read_text()
    assert "read something out" in rules and "go on" in rules and "rest of the call" in rules


def test_background_notes_are_spoken_from_when_they_ask_for_detail():
    notes = P.result_notes("Launch plan", PLAN, "Six steps.")
    assert notes and notes[0].startswith("Background notes: speak from these when they ask for detail.")
    assert "not to read aloud" not in notes[0]


# -- the eval: a short line is the failure for a read-out -------------------------------------------------

def test_spoken_eval_read_out_cases_fail_a_short_line():
    rows = spoken_eval.run_read_out_cases()
    assert rows and all(r["complete"] for r in rows), rows
    bad = spoken_eval.grade_read_out("Here's the plan; it has six steps.", STEPS)
    assert bad["complete"] is False


# -- on a call ------------------------------------------------------------------------------------------

def _call(server, key):
    from fakes import SDP, http
    status, _ = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token, {"Idempotency-Key": key})
    assert status == 201


def test_read_the_plan_out_loud_on_a_call(server, service, hermes):
    from fakes import wait_for
    from test_routing import spoken
    prompts: list[str] = []

    def answer(prompt, sid):
        prompts.append(prompt)
        return LEAD_IN
    hermes.responder = answer
    _call(server, "req_readout")
    worker = service.workers[-1]
    worker.delegate("call_plan", "Read the launch plan out loud")
    wait_for(lambda: any("Freeze the feature list" in c for c in spoken(worker)), timeout=60)
    assert P.READ_OUT_FOCUS.strip(" ()")[:40] in prompts[0]
    said = [c for c in spoken(worker) if "Freeze the feature list" in c][0]
    assert not _names_every_step(said)                       # the first part only; the voice stops there
    notes = [c for k, _, c in worker.sent if k == "session.thinking.append"]
    heard = " ".join([said] + notes)
    assert _names_every_step(heard)                           # every step reaches the voice, untrimmed
    assert any("in full" in n and "go on" in n for n in notes)
    assert not any(UNSAFE.search(c) for c in spoken(worker))


def test_after_your_answers_are_very_short_the_next_result_is_long(server, service, hermes):
    from fakes import wait_for
    from test_routing import spoken
    prompts: list[str] = []

    def answer(prompt, sid):
        prompts.append(prompt)
        return SCRIPTED if len(prompts) > 1 else WEATHER
    hermes.responder = answer
    _call(server, "req_sticky")
    worker = service.workers[-1]
    worker.delegate("call_a", "Your answers are very short. What's the forecast for Lisbon")
    wait_for(lambda: any("72" in c for c in spoken(worker)), timeout=60)
    worker.delegate("call_b", "And what's the launch plan")
    wait_for(lambda: len(prompts) >= 2, timeout=60)
    wait_for(lambda: any("Freeze the feature list" in c for c in spoken(worker)), timeout=60)
    assert P.READ_OUT_FOCUS.strip(" ()")[:40] in prompts[1]
    notes = " ".join(c for k, _, c in worker.sent if k in ("session.thinking.append", "session.commentary.append"))
    assert _names_every_step(notes)


def test_a_lookup_on_a_call_stays_short(server, service, hermes):
    from fakes import wait_for
    from test_routing import spoken
    prompts: list[str] = []

    def answer(prompt, sid):
        prompts.append(prompt)
        return SCRIPTED
    hermes.responder = answer
    _call(server, "req_lookup")
    worker = service.workers[-1]
    worker.delegate("call_l", "What's the launch plan")
    wait_for(lambda: any("Step 1" in c or "Freeze" in c for c in spoken(worker)), timeout=60)
    assert P.READ_OUT_FOCUS.strip(" ()")[:40] not in prompts[0]
    said = [c for c in spoken(worker) if "Step 1" in c or "Freeze" in c][0]
    assert len(said.split()) <= T.EAR_WORDS + 5


def test_no_progress_filler_while_a_read_out_is_pending(server, service, hermes):
    from fakes import wait_for
    hermes.hold = True
    _call(server, "req_filler")
    worker = service.workers[-1]
    worker.delegate("call_f", "Walk me through the launch plan")
    wait_for(lambda: any(r.long_answer for r in worker.interaction.runs.values()), timeout=30)
    assert worker._pulse_candidates(time.monotonic() + 3600, 0) == []

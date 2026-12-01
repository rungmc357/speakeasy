"""Spoken length is the agent's judgment (Geo 12-01): no word cap on what the voice says, no trigger phrase
or "meeting mode" needed for a long answer. A fact stays short because the task writes it short; an answer
that IS content (a summary, a plan, a draft) reaches the voice whole, paced in parts of about a minute with a
check-in between. Safety limits stay: no secrets, commands, paths or URLs aloud. Progress pulses stay brief.
Revises SPK-695's phrase-triggered registers. Invented data only."""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

from speakeasy import calls as C, text as T
from speakeasy.prompt import builder as P

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import spoken_eval  # noqa: E402

PLUGIN = Path(C.__file__).resolve().parent
REVIEWS = ["The first review, from a commuter, says the Oakline is the quietest purifier she has owned and that "
           "the filter light finally tells the truth about when to change it.",
           "The second review praises the build and the remote, but says the night mode still hums loud enough "
           "to notice in a small bedroom.",
           "The third review compares it with the Pinecrest and calls the Oakline better value, mainly because "
           "replacement filters cost about half as much.",
           "All three agree the setup takes under five minutes and the app is optional, which they liked.",
           "Two of the three would buy it again; the second reviewer would wait for a quieter model.",
           "None of them mention any problems with the warranty or with delivery times in their area.",
           "Taken together, the reviews say it is the better buy unless silence at night matters most to you.",
           "If night noise is the deciding factor, the reviews point at the Harbor instead, at a higher price.",
           "The first reviewer also tested it through a spring pollen season and says her allergies were "
           "noticeably better by the second week, with the sensor reacting within a minute of opening a window.",
           "The second reviewer measured the power draw and found it costs about a dollar a month to run "
           "around the clock, which he called the most pleasant surprise of the whole test.",
           "The third reviewer lives with two cats and says the pre-filter catches the fur well, but it needs a "
           "rinse every two weeks, more often than the manual suggests.",
           "On looks, all three call it plain but tidy, and two mention that the light ring can be turned off "
           "completely at night, which the Pinecrest cannot do."]
SUMMARY_SPOKEN = " ".join(REVIEWS)
SUMMARY = ("# Oakline reviews\n\n" + "\n".join(f"- {r}" for r in REVIEWS)
           + "\nDONE: Reviews summarized\nSCREEN: Mostly positive; night noise is the one complaint.\n"
           "SPOKEN: " + SUMMARY_SPOKEN + "\n")
TIME = ("Your dentist appointment is tomorrow at 9:00 AM at the Elm Street office.\nDONE: Calendar checked\n"
        "SPOKEN: At 9 tomorrow, at the Elm Street office.")
UNSAFE = re.compile(r"https?://|example\.com|~/|/Projects|brew |&&|`|sk-|launch\.yaml")


def _words(text: str) -> int:
    return len(text.split())


# -- the instruction the task gets: judgment, not a cap ----------------------------------------------

def test_the_spoken_contract_has_no_word_cap():
    rule = P.status_rule(P.Names())
    spoken = rule[rule.index("SPOKEN:"):]
    assert not re.search(r"at most \d+ words", spoken), spoken[:400]
    assert "Its length is your judgment and follows the content" in spoken
    # the answer that IS content is said, not pointed at
    assert "a summary, a draft, an explanation, a list or comparison" in spoken
    assert "at its natural length" in spoken and "never cut it short to fit" in spoken
    assert "never recite the names and numbers a card already shows" in spoken


def test_a_time_lookup_is_still_asked_to_be_brief():
    spoken = P.SPOKEN_LENGTH
    assert "a time or a status gets one or two short sentences" in spoken
    assert "What time is my dentist tomorrow -> At 9, at the Elm Street office." in spoken
    # contrasting examples: short ones and content ones side by side
    assert spoken.count(" -> ") >= 4
    assert "Summarize the three reviews" in spoken and "Draft a reply to the landlord" in spoken


def test_the_call_prompt_sets_length_by_content_not_by_a_phrase():
    rules = (PLUGIN / "prompt" / "rules.md").read_text()
    personality = rules.split("\n# ", 1)[0]
    assert "Let the content set how long you talk, without waiting to be asked" in personality
    assert "checking in briefly before going past about a minute" in personality
    assert "summarize the reviews" in personality and "6:40, gate B12." in personality
    assert personality.count('": ') >= 4                    # contrasting examples, short and long
    assert "one to three sentences" not in personality
    assert "rest of the call" not in personality and "too short" not in personality
    # the safety limits stay
    assert "Never read secrets aloud" in rules and "Never read out a terminal command, code, file path, URL" in rules


def test_no_phrase_or_mode_machinery_is_left():
    for gone in ("wants_read_out", "answer_register", "READ_OUT_ASK_RE", "ear_script", "EAR_WORDS"):
        assert not hasattr(T, gone), gone
    assert not hasattr(P, "READ_OUT_FOCUS")
    assert "long_answers" not in C.Interaction.__dataclass_fields__
    assert "long_answer" not in C.BackendRun.__dataclass_fields__
    src = (PLUGIN / "calls.py").read_text() + (PLUGIN / "text.py").read_text()
    assert "meeting mode" not in src.lower()


# -- the parser: nothing trims what the task wrote ---------------------------------------------------

def test_a_summary_jobs_spoken_text_is_not_truncated():
    r = T.split_result(SUMMARY, ())
    assert _words(r["spoken"]) > 150                         # well past the old 30-word and 500-char caps
    for review in REVIEWS:
        assert review in r["spoken"], review
    assert r["screen"] == "Mostly positive; night noise is the one complaint."


def test_a_short_answer_stays_as_short_as_the_task_wrote_it():
    assert T.split_result(TIME, ())["spoken"] == "At 9 tomorrow, at the Elm Street office."


def test_the_ear_line_never_trims_for_length():
    long = " ".join(REVIEWS)
    assert T.ear_line(long) == long
    run_on = ("The Oakline wins at $289, it's quieter than the Pinecrest at $329 and the Harbor at $310, it has the "
              "longer warranty, it ships faster, and the reviews mention fewer returns than either of the others.")
    assert T.ear_line(run_on) == run_on


def test_cap_words_only_cuts_progress_pulses():
    tree = ast.parse((PLUGIN / "calls.py").read_text())
    users = set()
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name != "cap_words":
            if any(isinstance(n, ast.Call) and getattr(n.func, "id", None) == "cap_words" for n in ast.walk(fn)):
                users.add(fn.name)
    assert users == {"spoken_card", "card_update"}, users    # the card line said as a pulse; nothing else


def test_a_long_answer_never_speaks_a_secret_url_path_or_command():
    secret = "sk" + "-" + "abcdefgh12345678"
    answer = SUMMARY.replace("SPOKEN: ", f"SPOKEN: Your key is {secret}. The notes are at https://example.com/r. "
                                         "I saved them to ~/Projects/demo/launch.yaml for you. ")
    answer += "\n```\nbrew services start demo && open ~/Projects/demo\n```\n"
    r = T.split_result(answer, ())
    assert not UNSAFE.search(r["spoken"]), r["spoken"]
    assert secret not in r["spoken"]
    for review in REVIEWS:                                    # only the unsafe sentences went
        assert review in r["spoken"], review


def test_a_command_inside_a_long_answer_costs_only_its_sentence():
    answer = SUMMARY.replace("SPOKEN: ", "SPOKEN: Run `brew services start demo` first. ")
    r = T.split_result(answer, ())
    assert all(review in r["spoken"] for review in REVIEWS)
    assert r["spoken"].endswith(T.COMMAND_ALSO_SPOKEN) and "`" not in r["spoken"]
    assert "brew services start demo" in r["full"]           # the pasteable copy is on screen


# -- pacing: natural chunks of about a minute ---------------------------------------------------------

def test_a_long_answer_comes_in_parts_of_about_a_minute():
    parts = T.spoken_parts(SUMMARY_SPOKEN)
    assert len(parts) >= 2
    assert " ".join(parts) == SUMMARY_SPOKEN                  # nothing lost or repeated
    assert all(_words(p) <= T.SPOKEN_PART_WORDS for p in parts[:-1])
    assert all(re.search(r"[.!?]$", p) for p in parts)        # at sentence breaks
    assert T.spoken_parts("At 9 tomorrow, at the Elm Street office.") == ["At 9 tomorrow, at the Elm Street office."]


def test_the_parts_note_checks_in_and_go_on_continues():
    note = P.spoken_parts_note("the Oakline reviews", 3)
    assert "check in briefly" in note and "go on" in note and "tell me more" in note
    assert "asked to hear" not in note                        # no phrase was needed to get here
    assert "part 2 of 3" in P.spoken_part("the Oakline reviews", 2, 3, "text")


# -- the eval: content answers reach the voice whole ------------------------------------------------

def test_spoken_eval_content_cases_are_complete_and_safe():
    rows = spoken_eval.run_read_out_cases()
    assert rows and all(r["complete"] and not r["unsafe"] for r in rows), rows
    assert spoken_eval.grade_read_out("Here's the plan; it has six steps.", ["Book the venue"])["complete"] is False


# -- on a call ---------------------------------------------------------------------------------------

def _call(server, key):
    from fakes import SDP, http
    status, _ = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token, {"Idempotency-Key": key})
    assert status == 201


def test_a_summary_on_a_call_reaches_the_voice_whole_with_no_trigger_phrase(server, service, hermes):
    from fakes import wait_for
    from test_routing import spoken
    prompts: list[str] = []

    def answer(prompt, sid):
        prompts.append(prompt)
        return SUMMARY
    hermes.responder = answer
    _call(server, "req_summary")
    worker = service.workers[-1]
    worker.delegate("call_sum", "What did the reviews of the Oakline say")      # no "read it out", no mode
    wait_for(lambda: any(REVIEWS[0][:40] in c for c in spoken(worker)), timeout=60)
    assert "Its length is your judgment" in prompts[0]
    said = [c for c in spoken(worker) if REVIEWS[0][:40] in c][0]
    assert not all(r in said for r in REVIEWS)               # the first part only; then it checks in
    notes = [c for k, _, c in worker.sent if k == "session.thinking.append"]
    heard = " ".join([said] + notes)
    assert all(r in heard for r in REVIEWS)                  # every point reaches the voice, untrimmed
    assert any("check in briefly" in n for n in notes)
    assert not any(UNSAFE.search(c) for c in spoken(worker))


def test_a_time_lookup_on_a_call_is_said_as_written(server, service, hermes):
    from fakes import wait_for
    from test_routing import spoken
    hermes.responder = lambda prompt, sid: TIME
    _call(server, "req_time")
    worker = service.workers[-1]
    worker.delegate("call_t", "When's my dentist appointment")
    wait_for(lambda: any("Elm Street" in c for c in spoken(worker)), timeout=60)
    notes = [c for k, _, c in worker.sent if k == "session.thinking.append"]
    assert not any("check in briefly" in n for n in notes)  # one part: nothing to pace

"""SPK-647: the line said aloud is separate from the line shown above the card. SCREEN is read beside the
card; SPOKEN is for someone who may not be looking: short, the answer itself, never "see the card".
Invented data only."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

from speakeasy import cardpick, history as H, home_chat as HC, text as T
from speakeasy.prompt import builder as P

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import spoken_eval  # noqa: E402

FLIGHT = ("Your flight UA 512 is on time, leaving at 6:40 PM from gate B12.\nDONE: Flight checked\n"
          "SCREEN: On time; leave by 5:10 to make the gate.\n"
          "SPOKEN: UA 512 is on time, leaving 6:40 from gate B12.")


def _views(*cards):
    return "\n```speakeasy-views\n" + json.dumps(list(cards)) + "\n```\n"


# -- parsing: two lines, two jobs ------------------------------------------------------------------

def test_screen_and_spoken_lines_are_split():
    r = T.split_result(FLIGHT, ())
    assert r["spoken"] == "UA 512 is on time, leaving 6:40 from gate B12."
    assert r["screen"] == "On time; leave by 5:10 to make the gate."
    assert r["headline"] == "On time; leave by 5:10 to make the gate."   # the screen line, not the ear line
    assert "SCREEN" not in r["full"] and "SPOKEN" not in r["full"] and "DONE" not in r["full"]


def test_an_answer_without_a_screen_line_works_as_before():
    r = T.split_result("Sunny tomorrow.\nDONE: Forecast\nSPOKEN: Sunny, 72 degrees tomorrow.", ())
    assert r["spoken"] == "Sunny, 72 degrees tomorrow." and "screen" not in r
    assert r["headline"] == "Sunny, 72 degrees tomorrow."


def test_only_an_uppercase_screen_label_is_the_screen_line():
    r = T.split_result("Screen: the 27-inch one is brighter.\nDONE: Compared\nSPOKEN: The 27-inch one is brighter.", ())
    assert "screen" not in r and "Screen: the 27-inch one is brighter." in r["full"]


def test_home_finish_line_and_history_show_the_screen_line():
    r = T.split_result(FLIGHT + _views({"kind": "flight", "number": "UA 512", "status": "On time",
                                        "departs": "6:40 PM", "gate": "B12"}), ())
    assert HC.finish_line("completed", r).startswith("On time; leave by 5:10")
    assert H.assistant_text(FLIGHT, brief=True) == "On time; leave by 5:10 to make the gate."
    written = H.assistant_text(FLIGHT)
    assert written.startswith("Your flight UA 512 is on time") and "SCREEN" not in written


# -- the ear line ----------------------------------------------------------------------------------

def test_see_the_card_never_stands_in_for_the_answer():
    assert T.ear_line("Sunny and 72 tomorrow. See the card for the hourly details.") == "Sunny and 72 tomorrow."
    assert T.ear_line("Sunny and 72 tomorrow; the rest is on your card.") == "Sunny and 72 tomorrow."
    # Only a pointer: the written answer's opening is said instead.
    said = T.ear_line("It's all on your screen.", "Sunny tomorrow in Lisbon, high of 72, no rain.")
    assert said == "Sunny tomorrow in Lisbon, high of 72, no rain."
    # Pointing at what they must copy or tap is the answer, not a deferral.
    assert T.ear_line("The cart is $86; tap Check out on the card to pay.") == \
        "The cart is $86; tap Check out on the card to pay."


def test_a_pointer_with_only_a_card_says_the_card_in_its_family_shape():
    answer = _views({"kind": "stats", "title": "This month", "items": [{"label": "Spent", "value": "$412"},
                                                                       {"label": "Budget left", "value": "$60"}]})
    r = T.split_result(answer + "DONE: Budget checked\nSPOKEN: Check the card.", ())
    assert r["spoken"] == "Spent $412, Budget left $60."


def test_long_lines_are_trimmed_to_whole_sentences_keeping_the_heads_up():
    said = T.ear_line("The build passed on every phone and tablet we tried, including the smallest one. "
                      "The Mac app built cleanly too, in about four minutes on the build box. "
                      "One test still fails on the folding phone's outer screen.")
    assert said == ("The build passed on every phone and tablet we tried, including the smallest one. "
                    "One test still fails on the folding phone's outer screen.")
    assert len(T.ear_line("word " * 10 + ". " + "more " * 40 + ".").split()) <= T.EAR_WORDS


def test_a_bare_opener_keeps_the_answer_after_it():
    said = T.ear_line("Yes, I checked. The login vault already types the password into the page without the "
                      "model seeing it, so the card can use it today. The last step is wiring it to the app.")
    assert said.startswith("Yes, I checked. The login vault already types")


def test_a_run_on_sentence_ends_at_a_clause_that_fits():
    said = T.ear_line("The Oakline wins at $289, it's quieter than the Pinecrest at $329 and the Harbor at $310, "
                      "it has the longer warranty, it ships faster, and the reviews mention fewer returns than "
                      "either of the others in the last year.")
    assert said.endswith("it ships faster.") and len(said.split()) <= T.EAR_WORDS


def test_the_command_line_is_left_alone():
    r = T.split_result("Done.\n\nSPOKEN: Enter `brew services start demo` on the build box.", ())
    assert r["spoken"] == T.COMMAND_ON_SCREEN_SPOKEN


# -- a spoken template for each card family ---------------------------------------------------------

def _pick(card):
    from speakeasy import router
    return router.clean_shape(json.dumps({"type": "answer", "headline": "h", "checks": [], "shipped": [], "open": [],
                                          "sections": [], "undo": False, "card": card}))["_card"]


def test_every_card_family_has_a_spoken_template_and_the_prompt_teaches_it():
    assert set(cardpick.SPOKEN_TEMPLATES) == set(cardpick.FAMILIES)
    rule = P.status_rule(P.Names())
    for fam, (what, example) in cardpick.SPOKEN_TEMPLATES.items():
        assert f"{fam}: {what}" in rule and example in rule
    assert "SCREEN:" in rule and "SPOKEN:" in rule and "at most 30 words" in rule
    assert "a count the card shows" not in rule        # the ear line must be able to say the count


def test_each_family_says_its_key_facts_from_the_card():
    cards = {
        "event": ({"family": "event", "what": "The matinee", "when": "Sun 3 PM", "where": "Lyric Theatre",
                   "facts": [{"label": "Seats", "value": "Row F"}]}, ["matinee", "3 PM", "Lyric"]),
        "flight": ({"family": "flight", "number": "UA 512", "airline": "United", "status": "On time",
                    "departs": "6:40 PM", "gate": "B12"}, ["UA 512", "On time", "6:40", "B12"]),
        "number": ({"family": "number", "title": "This month", "items": [{"label": "Spent", "value": "$412"},
                                                                         {"label": "Left", "value": "$60"}]}, ["$412"]),
        "table": ({"family": "table", "title": "Air purifiers", "columns": ["Oakline", "Pinecrest"],
                   "rows": [{"label": "Price", "values": ["$289", "$329"]}, {"label": "Noise", "values": ["24 dB", "31 dB"]}],
                   "winner": "Oakline"}, ["Oakline"]),
        "list": ({"family": "list", "title": "Needs review", "items": [
            {"text": "Login fix", "detail": "blocks the release"}, {"text": "Docs typo", "detail": "one line"}]},
            ["Two", "Login fix"]),
        "place": ({"family": "place", "title": "Dinner", "items": [
            {"name": "Lupa", "category": "Italian", "area": "West Village"},
            {"name": "Via Carota", "category": "Italian", "area": "West Village"}]}, ["Lupa", "West Village"]),
        "schedule": ({"family": "schedule", "title": "Tomorrow", "items": [
            {"day": "Tue", "when": "9 AM", "what": "Dentist"}, {"day": "Tue", "when": "1 PM", "what": "Lunch"}]},
            ["Two", "Dentist", "9 AM"]),
        "verdict": ({"family": "verdict", "answer": "No rain tomorrow", "reasons": [
            {"label": "Front", "value": "passes north"}, {"label": "Chance", "value": "5%"}]}, ["No rain"]),
    }
    for fam, (raw, must) in cards.items():
        said = cardpick.ear_from_card(_pick(raw))
        assert said and len(said.split()) <= T.EAR_WORDS, fam
        for word in must:
            assert word in said, (fam, word, said)
    assert cardpick.ear_from_card({"kind": "question", "question": "Which one?", "options": ["A", "B"]}) == ""


# -- the eval itself ---------------------------------------------------------------------------------

def test_spoken_eval_cases_meet_the_bar():
    rows = spoken_eval.run_cases()
    summary = spoken_eval.summarize(rows)
    assert summary["defers"] == 0 and summary["generic"] == 0
    assert summary["answer"] == 1.0
    assert summary["over_cap"] == 0
    assert spoken_eval.grade("See the card.", "Five need review.")["defers"] is True


# -- said quickly: the voice never waits for the card -------------------------------------------------

def test_the_ear_line_is_said_before_the_card_is_picked(server, service, hermes):
    from fakes import SDP, http, wait_for
    from test_routing import spoken
    release, asked = threading.Event(), threading.Event()

    def slow_pick(request, report):
        asked.set()
        release.wait(30)    # the side model picking the card takes its time
        return None

    service.rt.shape_call = slow_pick
    hermes.responder = lambda prompt, sid: (
        "Booked: the matinee on Sunday at 3 PM at the Lyric Theatre, two seats in row F, $180 total, "
        "confirmation 4471. Doors open at 2:30 PM; the box office holds the tickets under your name until 2:50 PM, "
        "and the seats are on the aisle.\nDONE: Tickets booked\nSCREEN: Booked; the tickets are in your email.\n"
        "SPOKEN: You're booked for the matinee Sunday at 3 at the Lyric, two seats for $180.")
    status, _ = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token, {"Idempotency-Key": "req_ear"})
    assert status == 201
    worker = service.workers[-1]
    worker.delegate("call_ear", "book the matinee")
    try:
        wait_for(lambda: asked.is_set(), timeout=60)
        started = time.monotonic()
        wait_for(lambda: any("booked for the matinee Sunday at 3" in c for c in spoken(worker)), timeout=60)
        assert not release.is_set() and time.monotonic() - started < 10   # said while the card is still being picked
        assert not any("tickets are in your email" in c and "Background" not in c for c in spoken(worker))
    finally:
        release.set()

"""SPK-243: a task's stored request names the same numbers as its title (call-replay rule R2).

Replays the shape the nightly grader flagged, with invented wording: the voice reports finished work
about one number, then offers more work about other numbers; a bare "Yes" started a task whose title
named the offered numbers while its stored request carried the whole report (the finished number)
and was cut before the offered ones.
"""
import re

from fakes import wait_for
from speakeasy import router
from test_routing import start_call, tasks


def numbers(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"(?<![\d.])(\d{2,4})(?![\d.])", text or "") if int(n) >= 10}


REPORT = ("No worries, that happens. Also, on keeping the shipping notes current, I've added a plain summary "
          "to the Zorbite 41 card and made it a standing rule so every Zorbite card gets one when it ships. "
          "Want me to go back and add summaries to the older Zorbite cards too, like 38 through 40?")


def test_offer_question_is_the_closing_question_not_the_report():
    assert router.offer_question(REPORT) == ("Want me to go back and add summaries to the older Zorbite cards "
                                             "too, like 38 through 40?")
    # a short question that leans on the sentence before keeps it
    assert router.offer_question("I found three cabins near the lake. Want me to book one?") == \
        "I found three cabins near the lake. Want me to book one?"
    # nothing asked: unchanged (the caller only folds in an offer that ends with a question)
    assert router.offer_question("  Done with that.  ") == "Done with that."


def test_yes_to_an_offer_names_the_offered_numbers_in_request_and_title(server, service, hermes):
    seen: list[str] = []
    service.rt.title_call = lambda prompt: seen.append(prompt) or "Add summaries to Zorbite cards 38-40"
    _, worker = start_call(server, service)
    worker.feed({"type": "session.output_transcript.delta", "delta": REPORT, "start_ms": 1, "end_ms": 2})
    worker.delegate("call_yes", "Yes")
    wait_for(lambda: hermes.calls)
    wait_for(lambda: tasks(server) and tasks(server)[0].get("title") == "Add summaries to Zorbite cards 38-40")
    with service.workers[-1].interaction.lock:
        keys = [r.idem_key for r in service.workers[-1].interaction.runs.values()]
    assert len(keys) == 1
    request = service.store.request_text(keys[0]) or ""
    assert request.startswith("Yes: Want me to go back"), request
    assert {38, 40} <= numbers(request) and 41 not in numbers(request), request
    title = tasks(server)[0]["title"]
    assert numbers(request) & numbers(title), (request, title)
    assert "38 through 40" in hermes.calls[0]["input"]


def test_a_long_request_keeps_its_closing_numbers(server, service):
    store = service.store
    long_ask = ("So, um, I was looking at the supplier sheet earlier and it's kind of a mess, the totals don't "
                "line up with what we talked about last week and honestly I'd rather just start clean, so can "
                "you go through the whole thing, check the shipping estimates against the quotes, and then "
                "order 500 units of Zorbite from whichever one is cheapest")
    assert len(long_ask) > 240
    key = "se_spk243_long"
    store.reserve_run(key, "int_x", "call_long", 1)
    store.progress(key, "request", long_ask)
    assert "500 units of Zorbite" in (store.request_text(key) or "")

"""SPK-772 (Geo, 12-09: "still getting 'one sec' and 'on it' too much"; "One sec is the same filler
with different words"). No path in Home or the walkie posts a reply that is only a stock beat: when
the model's own acknowledgement isn't there in time, no words go up and the Thinking capsule carries
the wait. The asks below are invented stand-ins for the shape of three days of Home traffic (remarks,
quick questions, new jobs, follow-ups on a job). Invented data only."""
from __future__ import annotations

import threading

import pytest

from fakes import wait_for
from speakeasy import home_chat as HC
from test_home_ack import messages, now_body, post, script

STOCK = ["On it.", "One sec.", "One moment.", "Sure, one sec.", "Mm, one sec.", "on it", "One second!",
         "Okay, one sec.", "Just a sec.", "Hang on."]


@pytest.mark.parametrize("line", STOCK)
def test_stock_only_knows_every_stock_beat(line):
    assert HC.stock_only(line)


@pytest.mark.parametrize("line", ["On it, back with the fence quote shortly.", "One sec while I pull up the patio quote.",
                                  "Back on the paint search.", "Ha, layovers really are the worst.", ""])
def test_stock_only_leaves_real_lines_alone(line):
    assert not HC.stock_only(line)


def test_no_fallback_path_returns_a_stock_beat():
    asks = ["why is the build failing", "thanks!", "lol", "ok send it", "any update", "", "find a dentist near me"]
    for ask in asks:
        for job in (None, "A job", "Paint search", "Opt out of the people-search sites"):
            for chat in (False, True):
                for files in (None, [{"kind": "picture"}]):
                    line = HC.fallback_ack(ask, files, job=job, chat=chat)
                    assert not HC.stock_only(line), (ask, job, chat, line)
    assert not hasattr(HC, "NEUTRAL_ACKS") and not hasattr(HC, "CHAT_ACKS")


def test_the_model_writing_a_stock_beat_is_not_used():
    for raw in ("JOB: On it.", "CHAT: One sec.", "One moment.", "JOB: Sure, one sec."):
        assert HC.clean_ack(raw, "check the fence quote") is None


# Invented equivalents of three days of Home asks: (what was typed, the coordinator's decision).
REPLAY = [
    ("honestly that layover was brutal", {"reply": "Ugh, long layovers wear you out.", "action": "none"}),
    ("what's the weather in Lisbon this weekend", {"reply": "Sunny, highs near 68\u00b0F.", "action": "none"}),
    ("find me a rain jacket under $100", {"reply": "Hunting for a rain jacket in budget.", "action": "start",
                                          "request": "Find a rain jacket under $100"}),
    ("thanks!", {"reply": "Anytime.", "action": "none"}),
    ("why is the patio quote so high", {"reply": "Let me dig into the patio quote's line items.", "action": "start",
                                        "request": "Why the patio quote is high"}),
    ("lol that's perfect", {"reply": "Glad it works.", "action": "none"}),
    ("draft a note to the landlord about the leak", {"reply": "Drafting a note about the leak.", "action": "start",
                                                     "request": "Draft a note to the landlord about the leak"}),
    ("is it going to rain tomorrow", {"reply": "Light rain after 3 PM.", "action": "none"}),
    ("compare the two blenders", {"reply": "Comparing the two blenders now.", "action": "start",
                                  "request": "Compare the two blenders"}),
    ("ugh mondays", {"reply": "Mondays are a lot.", "action": "none"}),
]


@pytest.mark.parametrize("ack", [RuntimeError("provider down"), None, "JOB: On it.", "CHAT: One sec."])
def test_replaying_home_asks_with_no_usable_model_line_posts_no_stock_reply(server, service, hermes, ack):
    for n, (ask, decided) in enumerate(REPLAY):
        gate = threading.Event()
        script(service, decided, gate=gate, ack=ack, deadline=0.25)
        _, body = post(server, {"text": ask, "client_id": f"c_rp{n}"})
        assert body["reply"] is None or not HC.stock_only(body["reply"]["text"]), (ask, body["reply"])
        gate.set()
        wait_for(lambda: not now_body(server)["stream"]["current"]["pending"])
    said = [m["text"] for m in messages(server) if m["role"] == "assistant"]
    assert said and not [s for s in said if HC.stock_only(s)], said


def test_a_coordinator_reply_that_is_only_a_stock_beat_never_goes_up(server, service, hermes):
    script(service, {"reply": "One sec.", "action": "none"}, ack=None, deadline=0)
    _, body = post(server, {"text": "what's on the calendar today", "client_id": "c_stock"})
    assert body["reply"] is None
    assert [m["role"] for m in messages(server)] == ["user"]


def test_a_job_start_reply_that_is_only_a_stock_beat_is_replaced(server, service, hermes):
    script(service, {"reply": "One sec.", "action": "start", "request": "Find a quiet cafe near the river"},
           ack=None, deadline=0)
    _, body = post(server, {"text": "find a quiet cafe near the river", "client_id": "c_stock_job"})
    wait_for(lambda: hermes.calls)
    said = [m["text"] for m in messages(server) if m["role"] == "assistant"]
    assert said and not any(HC.stock_only(s) for s in said), said

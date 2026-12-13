"""SPK-644: typed Home questions take the voice's quick lane, and every fast path follows the user's
own instructions.

- The coordinator decides the lane inside its one call: chat (plain text), ``quick_lookup`` (the quick
  lane, the same sources and writer as a call's quick answer), or a full job.
- A quick answer is labelled with how it was produced ("Quick · from the web") and offers Go deeper,
  which starts the full job for the same question.
- "Always answer in Spanish", told to Hermes (its memory or persona file) or set as Speakeasy's extra
  instructions, reaches the coordinator, its first line, the quick lane (typed and spoken) and the call.

Models, search results and answers are invented; the 20-question sets record their latencies (with the
fake models these measure the plugin's own overhead; the real-model numbers are on the issue).
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from fakes import SDP, http, wait_for
from speakeasy import home_chat as HC
from speakeasy import instructions as I
from speakeasy import quick, router
from speakeasy.prompt import builder as P
from test_home_chat import coordinator, post
from test_routing import tasks

# 20 short public questions, with the coordinator's self-contained wording and the source that answers.
QUESTIONS = [
    ("weather today?", "What's the weather in Riverton today?", "weather"),
    ("will it rain tomorrow", "Will it rain in Riverton tomorrow?", "weather"),
    ("how cold is it tonight", "How cold will it get in Riverton tonight?", "weather"),
    ("what's bitcoin at", "What is the price of bitcoin right now?", "prices"),
    ("how's the market doing", "How is the S&P 500 doing today?", "prices"),
    ("price of gold?", "What is the price of gold today?", "prices"),
    ("did the otters win", "Did the Riverton Otters win their last game?", "scores"),
    ("score of the falcons game", "What was the score of the Lakeside Falcons game?", "scores"),
    ("when do the otters play next", "When do the Riverton Otters play next?", "scores"),
    ("top headline today", "What is today's top news headline?", "web"),
    ("who won the election in Eastland", "Who won the election in Eastland?", "web"),
    ("how tall is the Harbor Tower", "How tall is the Harbor Tower?", "web"),
    ("when is the marathon", "When is the Riverton marathon this year?", "web"),
    ("what's the population of Riverton", "What is the population of Riverton?", "web"),
    ("when does daylight saving end", "When does daylight saving time end this year?", "web"),
    ("what's the exchange rate for euros", "What is the US dollar to euro exchange rate today?", "web"),
    ("how long is the bridge", "How long is the Riverton Bay Bridge?", "web"),
    ("who is the mayor of Riverton", "Who is the mayor of Riverton?", "web"),
    ("what time is sunset", "What time is sunset in Riverton today?", "web"),
    ("how much is a stamp now", "How much does a first-class stamp cost now?", "web"),
]


def _quick(question: str, reply: str = "One sec.") -> dict:
    return {"tool": "quick_lookup", "text": "", "args": {"question": question, "reply": reply}}


def _results(question: str) -> list[dict]:
    return [{"title": f"About: {question}", "text": "An invented fact for the test."},
            {"title": "Second source", "text": "The same invented fact again."}]


def wire_lane(service, answer=lambda q: f"Invented answer to: {q}", instant=lambda q: None, seen=None):
    chat = service.home_chat
    by_q = {q: src for _, q, src in QUESTIONS}
    chat._instant = instant
    chat._quick_facts = lambda q, place: (_results(q), by_q.get(q, "web"))

    def writer(messages):
        if seen is not None:
            seen.append(messages)
        q = messages[-1]["content"].split("Question: ", 1)[-1].split("\n", 1)[0]
        return answer(q)
    chat._quick_writer = writer
    return chat


def test_twenty_typed_quick_questions_take_the_quick_lane(server, service, hermes, tmp_path):
    coordinator(service, *[_quick(q) for _, q, _ in QUESTIONS])
    wire_lane(service)
    rows = []
    for n, (typed, q, src) in enumerate(QUESTIONS):
        t0 = time.monotonic()
        status, body = post(server, {"text": typed, "client_id": f"c_q{n}"})
        total_ms = int((time.monotonic() - t0) * 1000)
        assert status == 200, body
        assert body["action"] == "none" and body["run_id"] is None, (typed, body)
        reply = body["reply"]
        assert reply["text"] == f"Invented answer to: {q}"
        assert reply["lane"] == {"kind": "quick", "label": quick.label(src), "deeper": True}
        lane = service.home_chat._rows("WHERE id=?", (reply["id"][2:],), limit=1)[0]["lane"]
        rows.append({"typed": typed, "source": src, "first_words_ms": total_ms, "answer_ms": lane["answer_ms"],
                     "total_ms": total_ms})
    assert not hermes.calls and not tasks(server)        # no job, no Hermes session for any of them
    assert {quick.label(s) for _, _, s in QUESTIONS} == {
        "Quick · from the web", "Quick · live prices", "Quick · live scores", "Quick · from the weather feed"}
    (tmp_path / "typed-quick-latency.json").write_text(json.dumps(rows, indent=1))
    worst = max(r["total_ms"] for r in rows)
    print(f"typed quick lane: 20/20 answered, worst round trip {worst} ms (fake models)")
    assert worst < 5000


def test_the_quick_answer_shows_in_the_stream_with_its_label(server, service, hermes):
    coordinator(service, _quick("What's the weather in Riverton today?"))
    wire_lane(service, answer=lambda q: "Sunny and 64°F, a low of 48°F tonight.")
    post(server, {"text": "weather today?", "client_id": "c_w"})
    entries = http(server.base_url, "GET", "/voice/now?tz=America/New_York", None, server.token)[1]["stream"]["entries"]
    answer = [e for e in entries if e.get("role") == "assistant"][-1]
    assert answer["text"].startswith("Sunny") and answer["lane"]["label"] == "Quick · from the weather feed"


def test_an_unsure_quick_lookup_becomes_a_full_job_with_the_question(server, service, hermes):
    coordinator(service, _quick("Who won the election in Eastland?", "Let me check who won in Eastland."))
    wire_lane(service, answer=lambda q: quick.UNSURE)
    status, body = post(server, {"text": "who won the election in Eastland", "client_id": "c_un"})
    assert status == 200 and body["action"] == "start" and body["run_id"]
    assert "lane" not in (body["reply"] or {})
    prompt = json.dumps(wait_for(lambda: hermes.calls)[0]["input"])
    assert "Who won the election in Eastland?" in prompt


def test_a_personal_question_never_takes_the_quick_lane(server, service, hermes):
    coordinator(service, _quick("What's on my calendar Friday?"))
    seen: list = []
    wire_lane(service, seen=seen)
    body = post(server, {"text": "what's on my calendar friday", "client_id": "c_cal"})[1]
    assert body["action"] == "start" and not seen


def test_go_deeper_starts_the_full_job_for_the_same_question(server, service, hermes):
    coordinator(service, _quick("What is the price of gold today?"))
    wire_lane(service, answer=lambda q: "Gold is at an invented $2,000 an ounce.")
    quick_reply = post(server, {"text": "price of gold?", "client_id": "c_gold"})[1]["reply"]
    assert quick_reply["lane"]["deeper"] is True
    status, body = post(server, {"text": "Go deeper", "client_id": "c_deep", "deeper": quick_reply["id"]})
    assert status == 200 and body["action"] == "start" and body["run_id"], body
    prompt = json.dumps(wait_for(lambda: hermes.calls)[0]["input"])
    assert "What is the price of gold today?" in prompt and "Go deeper than that" in prompt
    assert "invented $2,000" in prompt                    # it checks what Home already said
    row = service.home_chat._rows("WHERE id=?", (quick_reply["id"][2:],), limit=1)[0]
    assert service.home_chat.entry(row)["lane"]["deeper"] is False   # offered once
    title = service.store.work(run_id=body["run_id"]) or {}
    assert "deeper" not in str(title.get("title") or "").lower()


def test_the_coordinator_no_longer_forces_weather_prices_and_news_into_jobs():
    head = HC._PROMPT.split("- start_job for new work", 1)[0]
    assert "weather, prices, news" not in head
    assert "quick_lookup for one short public fact" in head
    names = [t["function"]["name"] for t in HC.TOOLS]
    assert "quick_lookup" in names and HC.parse(_quick("x?"), {})["action"] == "quick"
    assert HC.parse(_quick(""), {}) is None


def test_fast_lanes_seam_takes_a_later_tier(server, service, hermes):
    """A later slim-agent tier slots in after the quick lookup without touching the coordinator."""
    coordinator(service, _quick("Is the Riverton Science Museum open today?"))
    wire_lane(service, answer=lambda q: quick.UNSURE)
    chat = service.home_chat
    chat.fast_lanes = lambda: [chat._quick_lookup, lambda q: {"kind": "quick", "label": "Quick · slim agent",
                                                               "text": "It's open until 5 PM.", "question": q}]
    body = post(server, {"text": "is the museum open today", "client_id": "c_slim"})[1]
    assert body["action"] == "none" and body["reply"]["text"] == "It's open until 5 PM."


# -- the user's own instructions -----------------------------------------------------------------

SPANISH = "Always answer in Spanish, whatever language I write in."


def _spanish_user(home):
    (home / "memories").mkdir(exist_ok=True)
    (home / "memories" / "USER.md").write_text("Lives in Riverton.\n§\n" + SPANISH + "\n")
    I.reset_cache()


def test_instructions_read_hermes_memory_and_a_short_persona(home):
    I.reset_cache()
    assert I.standing(home) == "" and I.prompt_block(home) == "" and not I.language(home)
    _spanish_user(home)
    (home / "SOUL.md").write_text("You are Nova, warm and brief.\n")
    I.reset_cache()
    text = I.standing(home)
    assert SPANISH in text and "Nova, warm and brief" in text and "Lives in Riverton" in text
    assert I.language(home)
    assert "Extra instructions for Speakeasy" in I.prompt_block(home, "Call me Sam.")


def test_a_long_persona_keeps_only_its_lines_about_answering(home):
    filler = "\n".join(f"Paragraph {n} about projects and priorities and workflows." for n in range(200))
    (home / "SOUL.md").write_text(filler + "\nReply in French when we talk about food.\n")
    I.reset_cache()
    text = I.standing(home)
    assert "Reply in French" in text and "Paragraph 7" not in text and len(text) < 2000
    assert I.language(home)


def test_english_only_instructions_do_not_count_as_another_language(home):
    (home / "memories").mkdir(exist_ok=True)
    (home / "memories" / "USER.md").write_text("Answer in English and keep it short.\n")
    I.reset_cache()
    assert I.standing(home) and not I.language(home)


def test_spanish_on_the_coordinator_its_first_line_and_the_typed_quick_lane(server, service, hermes, home):
    _spanish_user(home)
    seen = coordinator(service, "¡Hola! ¿Qué tal?", _quick("What's the weather in Riverton today?"))
    acks: list = []
    service.home_chat._ack_call = lambda messages: acks.append(messages) or ("CHAT: ¡Hola!", None)
    writes: list = []
    wire_lane(service, answer=lambda q: "Soleado y 64°F hoy.", seen=writes)
    body = post(server, {"text": "hi", "client_id": "c_es1"})[1]
    assert body["reply"]["text"] == "¡Hola! ¿Qué tal?"
    assert SPANISH in seen[0][0]["content"]                         # coordinator chat
    assert "language you answer in" in seen[0][0]["content"]
    body = post(server, {"text": "weather today?", "client_id": "c_es2"})[1]
    assert body["reply"]["text"] == "Soleado y 64°F hoy."
    assert SPANISH in writes[0][0]["content"]                       # typed quick lane
    if acks:
        assert SPANISH in acks[0][0]["content"]                     # the first line, when it was written


def test_an_instant_answer_is_restyled_to_the_users_language(server, service, hermes, home):
    _spanish_user(home)
    coordinator(service, _quick("What is 12 times 12?"))
    asked: list = []
    wire_lane(service, instant=lambda q: "12 times 12 is 144.",
              answer=lambda q: "12 por 12 son 144.", seen=asked)
    body = post(server, {"text": "12 times 12?", "client_id": "c_inst"})[1]
    assert body["reply"]["text"] == "12 por 12 son 144." and body["reply"]["lane"]["label"] == "Quick · worked out here"
    assert SPANISH in asked[0][0]["content"] and quick.RESTYLE in asked[0][0]["content"]


def test_no_instructions_leave_the_instant_answer_and_prompts_unchanged(server, service, hermes, home):
    I.reset_cache()
    seen = coordinator(service, _quick("What is 12 times 12?"))
    asked: list = []
    wire_lane(service, instant=lambda q: "12 times 12 is 144.", seen=asked)
    body = post(server, {"text": "12 times 12?", "client_id": "c_inst2"})[1]
    assert body["reply"]["text"] == "12 times 12 is 144." and not asked
    assert not seen  # local arithmetic skips the coordinator, not the quick answer presentation
    assert quick.answer_messages("q?", _results("q"), "today")[0]["content"] == quick.SYSTEM


def test_spanish_reaches_the_call_brief(service, home):
    _spanish_user(home)
    text = service.instructions(away=[], resume="")
    assert SPANISH in text and "own instructions to" in text


# -- the call's quick answer: 20-question regression + instructions --------------------------------

def _open_call(server, service, key):
    status, session = http(server.base_url, "POST", "/voice/sessions", {"sdp": SDP}, server.token,
                           {"Idempotency-Key": key})
    assert status == 201, session
    return service.workers[-1]


def _voice_quick(worker, n, request):
    fut = asyncio.run_coroutine_threadsafe(worker.quick_answer(f"d_q{n}", 1, request), worker.loop)
    return fut.result(15)


@pytest.fixture
def voice_lane(monkeypatch):
    writes: list = []
    monkeypatch.setattr(quick, "facts", lambda q, place="": _results(q))

    def aux(messages, timeout=router.ROUTE_TIMEOUT_S, max_tokens=300):
        writes.append(messages)
        return "Una respuesta inventada." if "Spanish" in messages[0]["content"] else "An invented answer."
    monkeypatch.setattr(router, "aux_call", aux)
    return writes


def test_twenty_voice_quick_answers_unchanged(server, service, hermes, voice_lane, tmp_path):
    I.reset_cache()
    worker = _open_call(server, service, "req_vq")
    rows = []
    for n, (_, q, _) in enumerate(QUESTIONS):
        t0 = time.monotonic()
        assert _voice_quick(worker, n, q) is True, q
        with worker.interaction.lock:
            worker.interaction.runs.clear()   # each one as a call's first question (earlier answers change routing)
        rows.append({"q": q, "ms": int((time.monotonic() - t0) * 1000)})
    assert len(voice_lane) == 20 and all(m[0]["content"] == quick.SYSTEM for m in voice_lane)   # prompt unchanged
    notes = [text for _, _, text in worker.sent if "quick web search" in text]
    assert len(notes) == 20 and all("An invented answer." in t for t in notes)
    assert not hermes.calls
    (tmp_path / "voice-quick-latency.json").write_text(json.dumps(rows, indent=1))
    print(f"voice quick lane: 20/20 answered, worst {max(r['ms'] for r in rows)} ms (fake models)")


def test_the_voice_quick_answer_follows_spanish(server, service, hermes, voice_lane, home):
    _spanish_user(home)
    worker = _open_call(server, service, "req_vq_es")
    assert _voice_quick(worker, 0, "What's the weather in Riverton today?") is True
    assert SPANISH in voice_lane[-1][0]["content"]
    assert any("Una respuesta inventada." in text for _, _, text in worker.sent)

"""SPK-689: an old progress line and a new reply were joined mid-sentence.

Codex sends each of the voice's replies whole (`thread/realtime/transcript/done`), and Grok streams
each response under its own id. The call's transcript glued consecutive replies together with no gap,
so a progress line the voice was cut off in ("Looking into the one error-message") and the next reply
("Got it, checking that publish now.") reached the call log, the task context and the nightly
call-replay grader as one spliced sentence. Each reply is now its own assistant turn; the user's own
pieces still join (with a space) so one ask said with a pause stays one turn for routing.

Invented wording only.
"""
from __future__ import annotations

import asyncio
import json
import re
import threading

import pytest

from fakes import wait_for
from speakeasy import attachments as A
from speakeasy import codex_transport as C
from speakeasy import transcript
from speakeasy.calls import Interaction

from test_grok_voice import grok_server, grok_service, start_call, worker_of, xai  # noqa: F401
from test_typed_with_pictures import RecordingTransport

ASK = "Publish the draft for the Larkspur newsletter."
CUT_OFF = "Looking into the one error-message"
REPLY = "Got it, checking that publish now."

# The grader's R4 checks (speakeasy_call_replay_grader.py): a lower-case word running into an ack,
# or two words glued with no space.
SPLICE = re.compile(r"[a-z0-9][a-z0-9'\-]*\s+(Got it|On it|Okay|OK|Sure|Right|Checking|Alright|All right|Yep)\b"
                    r"(?=[,.! ])")
GLUED = re.compile(r"\b[a-z]{2,}[A-Z][a-z]{2,}\b|[a-z][.!?][A-Z]")


def spliced(turns) -> list[str]:
    return [t["text"] for t in turns if t["role"] == "assistant" and (SPLICE.search(t["text"]) or GLUED.search(t["text"]))]


@pytest.fixture
def codex_worker(service):
    transport = RecordingTransport()
    interaction = Interaction("vi_" + "d" * 32, "thr_fake", attachments=A.CallAttachments("ready"))
    worker = C.CodexSidebandWorker(service.rt, interaction, transport)
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    worker.loop = loop
    with service.lock:
        service.interactions[interaction.interaction_id] = interaction
    yield worker, transport
    loop.call_soon_threadsafe(loop.stop)
    thread.join(2)


def said(transport, role: str, text: str) -> None:
    transport.notifications.put({"method": "thread/realtime/transcript/done",
                                 "params": {"threadId": "thr_fake", "role": role, "text": text}})


def replay(worker, transport) -> list[dict]:
    transport.notifications.put({"method": "thread/realtime/closed", "params": {"threadId": "thr_fake"}})
    asyncio.run_coroutine_threadsafe(worker.run(), worker.loop).result(10)
    return worker.turns()


def test_codex_cut_off_progress_line_and_new_reply_stay_two_lines(codex_worker):
    worker, transport = codex_worker
    said(transport, "user", ASK)
    said(transport, "assistant", CUT_OFF)
    said(transport, "assistant", REPLY)
    turns = replay(worker, transport)
    assert turns == [{"role": "user", "text": ASK},
                     {"role": "assistant", "text": CUT_OFF},
                     {"role": "assistant", "text": REPLY}]
    assert spliced(turns) == []


def test_codex_back_to_back_replies_are_never_glued(codex_worker):
    worker, transport = codex_worker
    said(transport, "user", "Clear out the old reminders.")
    said(transport, "assistant", "Yeah, those pile up.")
    said(transport, "assistant", "Reminders love to linger. Clearing them now.")
    said(transport, "assistant", "Still there. Twelve are gone, three are left for you to pick.")
    turns = replay(worker, transport)
    assert [t["text"] for t in turns if t["role"] == "assistant"] == [
        "Yeah, those pile up.", "Reminders love to linger. Clearing them now.",
        "Still there. Twelve are gone, three are left for you to pick."]
    assert spliced(turns) == []
    # The task handed this call reads them as separate lines too.
    lines = [transcript.label(t) for t in transcript.spoken_turns(worker.fragments)]
    assert lines[-2:] == ["Assistant: Reminders love to linger. Clearing them now.",
                          "Assistant: Still there. Twelve are gone, three are left for you to pick."]


def test_codex_one_ask_said_with_a_pause_stays_one_turn(codex_worker):
    worker, transport = codex_worker
    said(transport, "user", "Is the free space really ninety")
    said(transport, "user", "or ninety-five")
    said(transport, "assistant", "Checking that number.")
    turns = replay(worker, transport)
    assert turns[0] == {"role": "user", "text": "Is the free space really ninety or ninety-five"}
    assert len(turns) == 2


def test_word_by_word_pieces_still_join_into_one_line():
    log = transcript.Fragments()
    for i, piece in enumerate([("user", ASK, True), ("assistant", "Looking", True), ("assistant", " into it.", False),
                               ("assistant", "Got", True), ("assistant", " it.", False)]):
        speaker, text, line = piece
        log.append({"speaker": speaker, "text": text, "at": float(i), "end_ms": i,
                    **({"line": True} if line else {})})
    assert [t["text"] for t in transcript.spoken_turns(log)] == [ASK, "Looking into it.", "Got it."]
    # Re-joined from a plain deque (some callers keep one), the same turns come back.
    assert [t["text"] for t in transcript.spoken_turns(list(log))] == [ASK, "Looking into it.", "Got it."]
    # The live checks that read what the voice just said see the lines apart too.
    assert transcript.joined([{"text": "Clearing them now.", "line": True}, {"text": "Still there.", "line": True}]) \
        == "Clearing them now. Still there."
    # Unmarked pieces (older providers) join as before.
    plain = [{"speaker": "assistant", "text": "On", "end_ms": 1}, {"speaker": "assistant", "text": " it.", "end_ms": 2}]
    assert [t["text"] for t in transcript.spoken_turns(plain)] == ["On it."]


def test_grok_a_new_response_starts_a_new_line(grok_server, grok_service, xai):  # noqa: F811
    body = start_call(grok_server)
    worker = worker_of(grok_service, body)
    wait_for(lambda: xai.of("session.update"))
    xai.send({"type": "conversation.item.input_audio_transcription.completed", "item_id": "i1", "transcript": ASK})
    for rid, delta in [("r1", "Looking"), ("r1", " into the one"), ("r1", " error-message"),
                       ("r2", "Got it"), ("r2", ", checking that publish now.")]:
        xai.send({"type": "response.output_audio_transcript.delta", "response_id": rid, "delta": delta})
    turns = wait_for(lambda: (lambda t: t if len(t) >= 3 and t[-1]["text"].endswith("now.") else None)(worker.turns()))
    assert turns[-2:] == [{"role": "assistant", "text": CUT_OFF}, {"role": "assistant", "text": REPLY}]
    assert spliced(turns) == []
    assert json.dumps(turns).count("error-message Got") == 0

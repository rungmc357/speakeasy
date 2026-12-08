"""OpenAI Standby with wake-by-reconnect (SPK-729, follows SPK-547).

API-key calls ask for Standby: after ``voice.standby_seconds`` of quiet the voice pauses
(``session.paused``) and bills less. Only the user's speech wakes it, so a result or question that
lands while it's on Standby would sit unspoken. Instead the call is reopened the way a dropped call
is (``reconnect_required``), never counted as a drop, and the reopened voice says the line first.
All data here is invented.
"""
from __future__ import annotations

import asyncio

import pytest

from fakes import SDP, http, wait_for
from speakeasy import calls as calls_mod
from speakeasy import openai_live
from speakeasy.settings import SettingsError


@pytest.fixture
def payloads(service):
    seen: list[dict] = []

    def negotiate(key, payload):
        seen.append(payload)
        return {"session": {"id": f"sess_fake_{len(seen)}"}, "transport": {"sdp": "v=0\r\n"}}
    service._openai_negotiate = negotiate
    return seen


def open_call(server, key: str, resume_from: str | None = None) -> dict:
    body = {"sdp": SDP, **({"resume_from": resume_from} if resume_from else {})}
    status, session = http(server.base_url, "POST", "/voice/sessions", body, server.token, {"Idempotency-Key": key})
    assert status == 201, session
    return session


def events(interaction, kind: str) -> list:
    return [payload for _, k, payload in list(interaction.feed.ring) if k == kind]


def live(server, service, key="req_standby_1"):
    interaction = service.interaction(open_call(server, key)["interaction_id"])
    worker = service.workers[-1]
    worker.feed({"type": "session.input_transcript.delta", "delta": "Book the dentist for Tuesday",
                 "start_ms": 1, "end_ms": 2})
    return interaction, worker


def say(worker, text: str, delegation_id: str | None = None) -> None:
    asyncio.run_coroutine_threadsafe(worker.append("session.commentary.append", delegation_id, text),
                                     worker.loop).result(10)


def test_api_key_calls_ask_for_standby(server, service, payloads):
    live(server, service)
    session = payloads[0]["session"]
    assert session["wake_policy"] == {"type": "speech"} and session["idle_timeout_s"] == 30


def test_standby_off_leaves_the_session_as_before(server, service, payloads):
    service.settings.patch({"voice": {"standby_seconds": 0}})
    live(server, service)
    assert "wake_policy" not in payloads[0]["session"] and "idle_timeout_s" not in payloads[0]["session"]


def test_the_setting_is_off_or_5_to_60_seconds(service):
    service.settings.patch({"voice": {"standby_seconds": 45}})
    assert service.settings.get()["voice"]["standby_seconds"] == 45
    for bad in (3, 61, True, "30"):
        with pytest.raises(SettingsError):
            service.settings.patch({"voice": {"standby_seconds": bad}})


def test_payload_without_standby_is_unchanged():
    plain = openai_live.session_payload("i", "marin", "v=0", [])
    assert "wake_policy" not in plain["session"]
    on = openai_live.session_payload("i", "marin", "v=0", [], standby_s=20)
    assert on["session"]["idle_timeout_s"] == 20


def test_a_line_on_standby_reopens_the_call_and_is_said_first(server, service, payloads):
    first, worker = live(server, service)
    worker.feed({"type": "session.paused"})
    assert first.standby and first.snapshot().get("standby") is True

    say(worker, "The dentist is booked for Tuesday at 9.", "dl_invented_1")
    # Not sent into the paused voice (it would wait for the user to speak): the call reopens.
    assert not any("dentist is booked" in c for _, _, c in worker.sent)
    wait_for(lambda: first.wake_held, 5)
    [ask] = events(first, "reconnect_required")
    assert ask["reason"] == "standby_wake" and ask["standby_wake"] is True
    assert first.snapshot().get("waking") is True and first.finalization == "open"

    # A second line while it reopens joins the first instead of reopening twice.
    say(worker, "Also, the pharmacy closes at 6.")
    assert len(events(first, "reconnect_required")) == 1

    second = service.interaction(open_call(server, "req_standby_2", resume_from=first.interaction_id)["interaction_id"])
    assert first.successor is second
    instructions = payloads[-1]["session"]["instructions"]
    assert "# Back from standby" in instructions
    assert "dentist is booked for Tuesday at 9" in instructions and "pharmacy closes at 6" in instructions
    # A wake is not a drop: the call keeps both of its automatic reconnects.
    assert second.drop_count == 0 and not first.wake_held
    # GPT-Live never speaks first from instructions alone (live test): once the new session starts,
    # the lines go in as one session-wide commentary, said exactly once.
    assert second.wake_say
    new_worker = service.workers[-1]
    new_worker.feed({"type": "session.started"})
    wait_for(lambda: any(k == "session.commentary.append" and "dentist is booked" in c
                         for k, _, c in new_worker.sent), 5)
    [said] = [(d, c) for k, d, c in new_worker.sent if k == "session.commentary.append"]
    assert said[0] is None and "pharmacy closes at 6" in said[1] and not second.wake_say
    new_worker.feed({"type": "session.started"})
    assert len([1 for k, _, _ in new_worker.sent if k == "session.commentary.append"]) == 1


def test_progress_lines_never_wake_it(server, service, payloads):
    first, worker = live(server, service)
    worker.feed({"type": "session.paused"})
    assert asyncio.run_coroutine_threadsafe(worker.pulse_tick(), worker.loop).result(10) is False
    assert events(first, "reconnect_required") == []


def test_the_user_speaking_ends_standby(server, service, payloads):
    first, worker = live(server, service)
    worker.feed({"type": "session.paused"})
    worker.feed({"type": "session.resumed"})
    assert not first.standby
    say(worker, "Here's the answer.")
    assert any(c == "Here's the answer." for _, _, c in worker.sent)
    assert events(first, "reconnect_required") == []


def test_a_wake_still_works_after_both_drop_reconnects_were_used(server, service, payloads):
    first, worker = live(server, service)
    with first.lock:
        first.drop_count = calls_mod.MAX_AUTO_RESUMES
    worker.feed({"type": "session.paused"})
    say(worker, "Your order shipped.")
    wait_for(lambda: first.wake_held, 5)
    assert first.end_reason is None and first.error is None


def test_the_closed_that_answers_our_own_close_never_ends_the_call(server, service, payloads):
    first, worker = live(server, service)
    worker.feed({"type": "session.paused"})
    say(worker, "The report is ready.")
    wait_for(lambda: first.wake_held, 5)
    worker.feed({"type": "session.closed"})
    assert first.finalization == "open" and first.end_reason is None
    open_call(server, "req_standby_3", resume_from=first.interaction_id)

"""Optional voice provider: an OpenAI API key (Platform ``gpt-live-1.1``, else ``gpt-live-1``, over WebRTC).

The key is read through Hermes' secret readers as ``SPEAKEASY_OPENAI_API_KEY`` (or ``OPENAI_API_KEY``,
see ``settings.openai_api_key``); it never goes into settings, logs, or any route response.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

from .calls import ServiceError, SidebandWorker, new_event_id
from .plain_errors import VOICE_LOST, VOICE_UNREACHABLE

logger = logging.getLogger(__name__)

OPENAI_BASE = "https://api.openai.com"
# gpt-live-1.1 (better accents, fewer stalls; same $0.05/min and the same events as gpt-live-1, checked
# live 11-20). An account it isn't rolled out to yet is refused at session creation: that call, and the
# rest of this process, use gpt-live-1.
OPENAI_MODEL = "gpt-live-1.1"
OPENAI_FALLBACK_MODEL = "gpt-live-1"
MODEL_REFUSED = "openai_model_refused"
MAX_BODY = 128 * 1024
_refused: set[str] = set()


def reset_model_memory() -> None:
    _refused.clear()


def _model_refused(exc: urllib.error.HTTPError) -> bool:
    """A 4xx whose error names the model (unknown model / no access), not the key, SDP or quota."""
    if exc.code not in (400, 403, 404):
        return False
    try:
        error = (json.loads(exc.read(16 * 1024) or b"{}") or {}).get("error") or {}
    except (ValueError, OSError, AttributeError):
        return False
    if not isinstance(error, dict):
        return False
    text = " ".join(str(error.get(k) or "") for k in ("code", "param", "message")).lower()
    return "model" in text


def negotiate(key: str, payload: dict[str, Any], base: str = OPENAI_BASE,
              opener: Callable[..., Any] = urllib.request.urlopen) -> dict[str, Any]:
    """Create one GPT-Live session (SDP offer in, answer out)."""
    req = urllib.request.Request(base + "/v1/live/sessions", data=json.dumps(payload).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with opener(req, timeout=30) as response:
            raw = response.read(MAX_BODY + 1)
    except urllib.error.HTTPError as exc:
        raise ServiceError(exc.code if 400 <= exc.code < 500 else 502,
                          f"GPT-Live session creation failed ({exc.code})",
                          reason=MODEL_REFUSED if _model_refused(exc) else None) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        logger.warning("speakeasy: GPT-Live unreachable (%s)", type(exc).__name__)
        raise ServiceError(502, VOICE_UNREACHABLE) from None
    if len(raw) > MAX_BODY:
        raise ServiceError(502, "GPT-Live response too large")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ServiceError(502, "GPT-Live returned invalid JSON") from None
    return data if isinstance(data, dict) else {}


def session_payload(instructions: str, voice: str, sdp: str, seed: list[dict[str, Any]],
                    model: str = OPENAI_MODEL, standby_s: int = 0) -> dict[str, Any]:
    session: dict[str, Any] = {
        "model": model, "audio": {"output": {"voice": voice}}, "instructions": instructions,
        "delegation": {"type": "client"}, "store": False,
    }
    if standby_s:
        # Standby (SPK-547/729): after standby_s quiet seconds the session pauses (session.paused) and
        # bills less; only the user's speech wakes it, so a result reopens the call (calls.standby_wake).
        # Set at creation only: session.update refuses it. idle_timeout_s without wake_policy would
        # close the session instead.
        session["wake_policy"] = {"type": "speech"}
        session["idle_timeout_s"] = standby_s
    if seed:
        session["input"] = seed
    return {"session": session, "transport": {"type": "webrtc", "sdp": sdp}}


def start_session(negotiate_fn: Callable[[str, dict[str, Any]], dict[str, Any]], key: str, instructions: str,
                  voice: str, sdp: str, seed: list[dict[str, Any]], standby_s: int = 0) -> dict[str, Any]:
    """Create the call's session on gpt-live-1.1, or on gpt-live-1 when this account refuses 1.1 (the
    refusal is remembered, so later calls don't try again until the plugin restarts)."""
    if OPENAI_MODEL not in _refused:
        try:
            return negotiate_fn(key, session_payload(instructions, voice, sdp, seed, OPENAI_MODEL, standby_s))
        except ServiceError as exc:
            if exc.reason != MODEL_REFUSED:
                raise
            _refused.add(OPENAI_MODEL)
            logger.info("speakeasy: %s refused for this key; using %s", OPENAI_MODEL, OPENAI_FALLBACK_MODEL)
    return negotiate_fn(key, session_payload(instructions, voice, sdp, seed, OPENAI_FALLBACK_MODEL, standby_s))


class OpenAISidebandWorker(SidebandWorker):
    """Attaches to the live session's server-side event channel over a websocket."""

    def __init__(self, rt, interaction, key_fn: Callable[[], str], base: str = OPENAI_BASE):
        super().__init__(rt, interaction)
        self.key_fn, self.base = key_fn, base
        self.ws: Any = None

    def call_connected(self) -> bool:
        return self.ws is not None and not self.interaction.call_closed

    def stop_transport(self) -> None:
        ws, loop = self.ws, self.loop
        if ws is not None and loop is not None:
            asyncio.run_coroutine_threadsafe(ws.close(), loop)

    async def run(self) -> None:
        import websockets  # lazy: only the OpenAI provider needs it

        self.loop = asyncio.get_running_loop()
        ws_base = self.base.replace("https://", "wss://").replace("http://", "ws://")
        url = f"{ws_base}/v1/live/sessions/{urllib.parse.quote(self.interaction.live_session_id, safe='')}/attach"
        try:
            async with websockets.connect(url, additional_headers={"Authorization": f"Bearer {self.key_fn()}"},
                                          max_size=2 * 1024 * 1024, ping_interval=20) as ws:
                self.ws = ws
                self.connected = True
                self.connected_at = time.monotonic()
                with self.interaction.lock:
                    self.interaction.status = "listening"
                self.publish()
                if self.interaction.wake_say:
                    # Reopened from Standby (SPK-729): session.started normally says the lines; this
                    # covers a start event sent before the attach.
                    asyncio.get_running_loop().call_later(
                        1.5, lambda: asyncio.ensure_future(self.say_wake_lines()))
                async for raw in ws:
                    try:
                        event = json.loads(raw)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        await self.handle_event(event)
        except Exception as exc:
            logger.warning("speakeasy: GPT-Live connection lost (%s)", type(exc).__name__)
            with self.interaction.lock:
                if self.interaction.finalization != "confirmed" and not self.interaction.paused:
                    self.interaction.status = "error"
                    self.interaction.error = VOICE_LOST
                    self.interaction.finalization = "incomplete"
            self.publish()
        finally:
            self.ws = None
            self.connected = False
            self.call_closed()
            if self.dispatch_tasks:
                await asyncio.gather(*self.dispatch_tasks, return_exceptions=True)
            self.publish()

    async def _send(self, kind: str, delegation_id: str | None, content: str) -> None:
        if kind == "session.commentary.append":
            from .text import speech_output
            content = speech_output(content)
        if not self.ws or len(content) > 2000:
            return
        try:
            await self.ws.send(json.dumps({"type": kind, "event_id": new_event_id(),
                                           "delegation_id": delegation_id, "content": content}))
        except Exception:
            self.ws = None

    async def send_typed_note(self, kind: str, content: str) -> bool:
        """A typed turn's note: True when the socket took it. A failed send is reported for this send
        only; unlike `_send` it leaves `self.ws` alone, so one failed typed message can't make a call
        whose socket is still open look disconnected to every later send (run() clears `ws` when the
        socket really closes)."""
        ws = self.ws
        if ws is None or len(content) > 2000:
            return False
        if kind == "session.commentary.append":
            from .text import speech_output
            content = speech_output(content)
        from websockets.exceptions import ConnectionClosed  # lazy, as in run()
        try:
            await ws.send(json.dumps({"type": kind, "event_id": new_event_id(),
                                      "delegation_id": None, "content": content}))
        except ConnectionClosed:
            self.ws = None  # the socket really is gone: that's the call, not this send
            return False
        except Exception:
            return False
        return True

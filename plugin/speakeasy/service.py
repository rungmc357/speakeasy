"""The Speakeasy server core: calls, tasks, approvals, email drafts, settings, brief, status.

Transport-agnostic (the HTTP handler in ``server.py`` is a thin layer over this). Constructed once
inside the gateway with the profile's HERMES_HOME resolved up front: HTTP threads do not carry the
gateway's profile scope.
"""
from __future__ import annotations

import asyncio
import collections
import concurrent.futures
import copy
import datetime as _dt
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import __version__
from . import calls as CALLS
from . import agents as AG
from . import instructions as instructions_mod
from . import attachments as A
from . import runstate as RS
from . import questions as Q
from . import transcribe as T
from . import delivery as D
from . import duck as duck_mod
from . import vocabulary as vocabulary_mod
from . import settings as S
from . import files as F
from . import history as H
from . import places as PL
from . import usage as U
from . import context_use as CU
from . import messages as M
from . import confirms as C_
from . import models as MD
from . import skills as SK
from .brief import BriefInvalid, BriefManager
from .computer_name import computer_name
from .calls import (ACTIVE_RUN_STATES, SHARE_NOTE_KEY, APPROVED_MILESTONE, INPUT_TEXT_TYPE, MAX_BOARD, MAX_INPUT_TEXT, MAX_TASKS, TYPED_NOT_CONNECTED,
                    TYPED_SENT, BackendRun, CallState, ServiceError,
                    Interaction, Notices, Runtime, SidebandWorker, call_work_running, end_shared, interaction_tasks, publish_state,
                    is_greeting, typed_text)
from .cards import ImageRejected, _sniff, default_image_roots, fetch_image, read_local_image
from .devices import CLIENT_HEADER, DeviceStore, parse_client
from .emails import CONTEXT_KEY, DraftInvalid, apply_edit, canonical_json, extract_email_drafts
from . import agent_slot
from .backends.hermes import hermes_agent
from .hermes_api import HermesAPI, HermesError
from .host import HermesHost

RESTART_NEEDED = "Speakeasy was updated while your Hermes was running. Send /restart to your Hermes to finish the update."
# "Don't" on a task's approvable decision drawn as an approval: said to the task in its conversation.
DONT_APPROVE_TEXT = "No, don't do that."
from .prompt import builder as P
from .router import home_plan_call as router_home_plan_call, routing_model
from .threads import THREAD_PLATFORMS
from .settings import (GROK_BETA_OFF, max_call_seconds, OPENAI_KEY_NAME, Settings, SettingsError, default_voice, find_codex, hermes_api_base,
                       grok_beta_on, hermes_secret, openai_api_key, valid_delivery_target)
from .secure_service import SecureInputMixin
from .store import StateStore
from .suggest import SuggestError, suggest
from .threads import ThreadRunner, capability, sync_routes
from .plain_errors import CONFIG_LEFT_UNCHANGED, CONNECT_FAILED, TYPED_SEND_FAILED, VOICE_START_FAILED
from .text import ID_RE, MAX_CARDS, MAX_ROOM_CHARS, TERMINAL, notice_text, safe_room_text, split_result, vague_title

logger = logging.getLogger(__name__)
# A Codex call's instructions, under codex_transport.INITIAL_ITEMS_MAX_BYTES with room for the seed.
CODEX_INSTRUCTION_CHARS = 24_000

# Profile switching: which profile THIS request looks at, from ``X-Speakeasy-Profile`` (set in
# ``authenticate``). None = the app didn't say (an older app: everything, as before); (None,) = the
# own profile; ("name",) = another served profile. Per request thread, never stored.
import contextvars as _contextvars
_VIEW: _contextvars.ContextVar[tuple[str | None] | None] = _contextvars.ContextVar("speakeasy_view", default=None)
# Internal receipt lookup only. Never use a generated key as a client's send identity.
_SERVER_RECEIPT: _contextvars.ContextVar[str | None] = _contextvars.ContextVar("server_receipt", default=None)
# How long POST .../input-text waits for the call to take a typed turn before answering 504.
INPUT_TEXT_WAIT_S = 15.0

ROUTING_EXPLAINER = ("When you ask for something on a call, a quick model first decides where it goes: a new task, an addition to a task that's already running, several separate tasks, or a Hermes chat or thread you were already working in. It also decides whether you want to see something on screen. It doesn't do the work; your Hermes agent does. Every request waits on this step, so pick a fast model; a wrong call can put a task in the wrong place.")
HOME_EXPLAINER = ("Home control lets your voice run your Home Assistant devices directly, in about a second. "
                  "Say \"lights off in the kitchen\", \"set the den to 72 and turn on the fan\" or \"is the bedroom "
                  "light on?\" and it's done without starting a Hermes task. Anything with a time, a condition or real "
                  "thinking (\"close the blinds at 11\") still goes to Hermes, which keeps its own Home Assistant access. "
                  "It can only use the devices you tick here. Locks, alarms, garage doors and gates are never on the list; "
                  "those stay with Hermes. It uses the Home Assistant connection Hermes already has; nothing new is stored.")
ROUTING_HINT = ("Also: `hermes voice routing` on the machine that runs Hermes. "
                "Stored in your Hermes config under auxiliary → speakeasy_router.")

MAX_SDP = 96 * 1024
# UX contract flags in GET /voice/status ("capabilities"); clients hide what a server lacks.
# F4: an automatic reload waits this long after any call is asked for, admitted, abandoned or ended,
# so it never lands between an app's connect retries (they come a few seconds apart).
CALL_SETTLE_S = 60.0
# SPK-581: how often a call that hasn't gone live checks that the app is still attached to it.
UNATTENDED_CHECK_S = 2.0
UPDATE_LOG_EVERY_S = 30.0   # a waiting plugin update is logged when it starts waiting, then this often

CAPABILITIES = {"card_actions": True, "job_progress": True, "spoken_choices": True, "summary_points": True,
                "task_messages": True}
PAUSE_NOTICE_AFTER_S = 15 * 60
# A reload or restart carries on with open work (SPK-270/296): where each followed run's event stream
# got to is saved here by the old code and read by the new one.
RESUME_SEQ_META = "resume_run_seq"
# Stored statuses of a run Hermes took that the new code follows again when Hermes still runs it.
LOST_RESULT_HANDOFF_S = 10.0  # how long a task's own worker gets to settle a run Hermes already finished
RESUMABLE_RUN_STATES = frozenset({"running", "working", "cancel_requested"})
# Hermes' own words for a run still going (GET /v1/runs/{id}).
HERMES_LIVE_RUN = frozenset({"queued", "running", "working", "waiting_for_approval", "stopping"})
# Moments whose state lives only in memory, which a reload would lose: a run being handed to Hermes,
# a question waiting on the user (its request id), an answer on its way. Only these (and a live call,
# and chat-thread turns) hold an automatic reload back.
HANDOFF_STATES = frozenset({"admitting", "waiting_for_approval", "resolving_approval"})
IDLE_WORK_STRETCH = 4  # a quiet call with a task still running waits this many times idle_pause_minutes
LOOK_TEXT = "Take a look at what I attached."  # a typed message or job that is only attachments
IDLE_CHECK_S = 15
TITLE_SWEEP_TICKS = 40  # idle ticks between stand-in title sweeps (about ten minutes)
TITLE_SWEEP_BATCH = 5   # tasks a sweep may name (one model call each)
IMAGE_SUPPORT_EVERY_S = 3600  # re-check whether Hermes reads images (its model setup rarely changes)
EARLY_CONNECT_WAIT_S = 8  # words heard while connecting wait this long for the call's event channel
CAPABILITIES["job_subagents"] = True  # helpers a task started (delegate_task) on its work object (subagents.py)
CAPABILITIES["job_activity"] = True  # live activity / findings / touched / hero on tasks (activity.py)
CAPABILITIES["task_stop"] = True  # POST /voice/work/{run_id}/stop: stop one task by id, with or without a call
CAPABILITIES["start_jobs"] = True  # POST /voice/work: a new job from typed text, no call needed (the app's Update button)
# POST /voice/work with "chat_replies": true answers a greeting / small talk itself (delivered_as
# "chat" + reply): no job, no run.
CAPABILITIES["chat_replies"] = True
CAPABILITIES["endpoints"] = True  # GET /voice/endpoints (+ address_drop in the pair response): every address of this Hermes
# POST /voice/interactions/{id}/input-text: a turn typed to the call itself (same as the top-level
# "input_text"; listed here too so both typing features sit together). task_messages types to one job.
CAPABILITIES["input_text"] = True
# GET /voice/history (+ /{session_id}, POST /{session_id}/message): every Hermes session and task,
# readable and writable by id from the app, with or without a call (history.py).
CAPABILITIES["history"] = True
# GET /voice/files (+ /{id}, /{id}/thumb): every file Hermes handed over in a reply, across all chats,
# by opaque id; only what Hermes itself would deliver as an attachment (files.py).
CAPABILITIES["files"] = True
FILES_WARM_AFTER_S = 20.0  # after start, build the Files index in the background (first open is instant)
# POST /voice/attachments (+ DELETE /voice/attachments/{id}): pictures and files staged on a device,
# then sent with a typed message or new job by id (``attachments`` on /voice/work[/{id}/message]).
CAPABILITIES["attachments"] = True
# Videos (MP4, QuickTime) among those staged files (SPK-220 staging). The composers offer videos
# only when it's true, or to 0.3.47 (the first plugin that staged videos, released before the flag);
# older plugins refuse a staged video (SPK-230).
CAPABILITIES["video_attachments"] = True
# GET /voice/secrets + POST /voice/secrets/{id}: a key a skill needs, or the Mac password for one sudo
# command, typed into a secure card and handed to Hermes, never to the model (secure_input.py).
CAPABILITIES["secret_input"] = True
CAPABILITIES["tool_log"] = True  # activity items carry tool/started_at/ended_at; GET /voice/work/{id} adds args/result
# voice.max_call_minutes 0 = no limit (older plugins refuse 0: clients offer "No limit" only with this).
CAPABILITIES["call_no_limit"] = True
# POST /voice/transcribe: a recorded voice message's audio, transcribed by Hermes the way a Telegram
# voice note is (transcribe.py). Clients without it fall back to on-device transcription.
CAPABILITIES["transcribe"] = True
# POST /voice/history/{id}/voice-message + /voice/work/{id}/voice-message: the recording itself is the
# message, handed to Hermes like a Telegram voice note (transcribed on arrival); the reply carries the
# transcript for the bubble. Clients without it record, transcribe, then send the words as text.
CAPABILITIES["voice_notes"] = True
# POST /voice/work/voice-message: a voice note that starts a NEW job and chat (Home's composer, no call),
# the way POST /voice/work starts one from typed words.
CAPABILITIES["new_voice_notes"] = True
# SPK-523: that new-chat voice note also carries New chat's picks (X-Speakeasy-Model, -Reasoning,
# -Agent), the same fields typed words carry on POST /voice/work.
CAPABILITIES["new_voice_note_choice"] = True
# SPK-706: POST /voice/walkie + GET /voice/walkie/{turn}[/audio]: one push-to-talk clip in, a status
# and a spoken reply out, for a paired device with no screen (walkie.py).
CAPABILITIES["walkie"] = True
# POST /voice/push + GET /voice/push/events/{id}: notifications while the app is closed (push.py).
CAPABILITIES["push"] = True
# Build 86: Home answers notify (kind "home", sealed with the Home entry to open), and the app says
# when it leaves/returns (POST /voice/push/presence {"state": "away"|"here"}) so presence is exact.
CAPABILITIES["push_home"] = True
# GET /voice/models, model/reasoning on POST /voice/work + history messages, PUT /voice/history/{id}/model,
# settings jobs.*, and "model" on tasks and session pages: which model works a chat (models.py).
CAPABILITIES["model_choice"] = True
# GET /voice/agents, "agent" on POST /voice/work, settings agents.allowed, "agent" on session pages and
# history rows: which Hermes profile a chat talks to (agents.py).
CAPABILITIES["agents"] = True
# Build 75: GET /voice/profiles and the X-Speakeasy-Profile header (switch which profile the app shows).
CAPABILITIES["profiles"] = True
# GET /voice/schedules (+ /{id}, preview, create, pause/resume/run, PATCH, DELETE): the Hermes scheduled
# (cron) jobs of this profile, seen and managed from the apps through Hermes' own cron API (schedules.py).
CAPABILITIES["schedules"] = True
# GET /voice/boards (+ /{slug}): the Hermes Kanban boards, read-only, as Ready / Running / Blocked / Done
# columns whose cards open the session they ran in (kanban_board.py).
CAPABILITIES["boards"] = True
# GET /voice/skills: the user's Hermes skills, offered when "/" is typed in a message box; a typed
# "/skill words" runs as a real skill invocation (skills.py), like /skill in Telegram or Discord.
CAPABILITIES["slash_skills"] = True
# POST/GET/DELETE /voice/codex/login: sign Codex in to ChatGPT from the app with Codex's own
# device-code login (codex_login.py). The plugin first looks for a working sign-in in every Codex
# copy on the machine, and installs Codex when there is none; the app asks only when nothing works.
CAPABILITIES["codex_login"] = True
# SPK-678: POST /voice/drafts/{id} takes action "later" ("Not now": kept, sendable, no longer needs
# you), and work rows carry ``drafts_waiting`` (does a pending draft here need you right now).
CAPABILITIES["draft_later"] = True
# Decision cards: POST /voice/tasks/{run_id}/question/{dismiss|undo}, history messages may name the
# question they answer ("answers": run_id), and work carries question_closed (dismissed | moved_on).
CAPABILITIES["question_actions"] = True
# One question state (SPK-79): work carries question_state (open / answered / set_aside / dismissed /
# moved_on / expired / superseded), every close publishes decision_resolved and withdraws the Needs you
# push, and POST /voice/tasks/{run_id}/question/answer {text, client_id} answers by run id, no call needed.
CAPABILITIES["question_state"] = True
# mode "steer" | "queue" on POST /voice/work/{id}/message and /voice/history/{id}/message: a message to a
# running task goes into it now (steer, the default) or waits and is sent as the next turn once it is done
# (queue). Session pages and tasks list held messages (``queued``); DELETE cancels one, .../steer sends it now.
CAPABILITIES["message_modes"] = True
# A task can take a queued message while it is in one of these (else the message is simply sent).
QUEUE_BEHIND = RS.QUEUE_BEHIND
QUEUE_SENDS_AFTER = {"completed", "failed"}  # a stopped task keeps its queue (shown; Steer now or Cancel)
STEER_WAITING_AFTER_S = 60  # a steered message not read by then: "Waiting for the current step to finish"
STEER_UNREAD_GRACE_S = 8    # a finished task with no receipt for it this long after: it was never read
# GET /voice/setup-check (+ POST /voice/setup-check/{id}): every requirement a first call needs as
# ready / not-ready rows with one fix each, which the apps show instead of dialing into a failure.
CAPABILITIES["setup_check"] = True
# A task can end on a question for the user (question cards; the answer goes back as a follow-up).
# Like history and job_subagents, it is on only when the agent offers it (agent_slot.FEATURE_FLAGS).
CAPABILITIES["questions"] = True
# GET /voice/approvals: this profile's Hermes approval rules in plain words, read-only (approval_rules.py).
CAPABILITIES["approval_rules"] = True
# POST /voice/openai-key: add the OpenAI API key for the API-key voice from the app (Settings › Voice),
# saved to this profile through Hermes' env writer; never logged or returned (openai_key.py).
CAPABILITIES["openai_key"] = True
# /voice/status carries ``agent_model`` (ok | missing | unknown: does Hermes have an AI model to run
# turns with, agent_model.py) and the Setup check an ``agent_model`` row when it's missing.
CAPABILITIES["agent_model"] = True
# SPK-124 Home: GET /voice/now (one ordered list + header sentence), POST /voice/now/{id}/later|answer|
# approval, /voice/now/clear-seen, the ``now`` {rev} event on /voice/history/events, Earlier's
# ``?kinds=`` filter menu with counts, and one read state (a read conversation's answers are seen).
CAPABILITIES["now"] = True
CAPABILITIES["now_retry"] = True
CAPABILITIES["now_dismiss"] = True  # build 69: POST/DELETE /voice/now/{id}/dismiss, DELETE /voice/now/clear-seen (Undo)
CAPABILITIES["saved_calls"] = True  # read-only call conversations, independent of provider sessions
CAPABILITIES["home_stream"] = True  # SPK-208: `stream` on /voice/now (one thread, asks + cards) and GET /voice/now/recent
CAPABILITIES["now_focus"] = True  # SPK-124 phase 3: call.focus, on_call (asking/heard), call_summary
# SPK-208: POST /voice/home/message (+ /voice/home/voice-message): Home is a chat with a coordinator;
# ``stream`` entries of kind ``message`` (user / assistant) interleave with the job cards.
CAPABILITIES["home_chat"] = True
# SPK-644: a typed Home question can be answered by the quick lane (its reply carries `lane`, a label
# and Go deeper; `POST /voice/home/message {"deeper": message_id}` starts the full job for it).
CAPABILITIES["home_quick"] = True
# b73 (home_state.py): ``stream.current`` + ``current: true`` on the current exchange's entries (clean
# after 20 min without a message), ``stack`` {items, count, on_work} and ``recommendations`` on
# /voice/now; GET /voice/home/stack, POST /voice/home/stack/{id}/dismiss {from: home|work},
# GET /voice/home/recommendations, POST /voice/home/recommendations/{id}/dismiss.
CAPABILITIES["home_stack"] = True


_SHORTCUT_RE = re.compile(r"^[^\x00-\x1f<>{}]{1,24}$")


_CODEX_VERSIONS: dict[tuple, tuple[float, Any]] = {}
_CODEX_VERSION_TTL_S = 600.0


def _cached_codex_version(binary: Path) -> Any:
    """S.codex_version, cached per copy of Codex (its resolved path, size and change time) for 10
    min, so a tap doesn't run `codex --version` (30-170 ms). An update changes the key at once."""
    try:
        st = Path(binary).resolve().stat()
        key = (id(S.codex_version), str(binary), st.st_mtime_ns, st.st_size)
    except (OSError, RuntimeError, TypeError):
        return S.codex_version(binary)
    now = time.monotonic()
    hit = _CODEX_VERSIONS.get(key)
    if hit is not None and now - hit[0] < _CODEX_VERSION_TTL_S:
        return hit[1]
    version = S.codex_version(binary)
    if version is not None:
        if len(_CODEX_VERSIONS) > 64:
            _CODEX_VERSIONS.clear()
        _CODEX_VERSIONS[key] = (now, version)
    return version


def _install_codex_quietly() -> bool:
    """Install or update Codex the way `hermes voice setup --yes` does, with its output in the log."""
    import functools
    import subprocess as _sp
    from .setup_flow import Env, install_codex
    return install_codex(Env(run=functools.partial(_sp.run, capture_output=True, text=True),
                             out=lambda line: logger.info("speakeasy: codex install: %s", line.strip()),
                             interactive=False))


def _tour(value: Any) -> dict[str, str]:
    """``tour`` on a session request: ``{}`` or shortcut labels ``{call, mute, pause}`` shown in the app."""
    if value is True:
        return {}
    if not isinstance(value, dict) or not set(value) <= {"call", "mute", "pause"}:
        raise ServiceError(400, "tour must be an object with optional call, mute and pause shortcut labels")
    out = {}
    for key, label in value.items():
        if label in (None, ""):
            continue
        if not isinstance(label, str) or not _SHORTCUT_RE.fullmatch(label):
            raise ServiceError(400, f"tour.{key} must be a short shortcut label")
        out[key] = label
    return out


def _room(value: Any) -> str:
    """``room`` on a session request: what listening mode heard before the call, as "[HH:MM] text"
    lines. At most MAX_ROOM_CHARS code points as sent; secret-looking lines are redacted here, before
    the text reaches the voice or Hermes. An empty string means no room text."""
    if not isinstance(value, str):
        raise ServiceError(400, "room must be a string")
    if len(value) > MAX_ROOM_CHARS:
        raise ServiceError(400, f"room must be at most {MAX_ROOM_CHARS} characters")
    return safe_room_text(value)


def _merge_rooms(kept: str, heard: str) -> str:
    """A call paused for listening mode resumes with what was just heard added to any room text it
    already had (oldest lines dropped first to stay within MAX_ROOM_CHARS)."""
    lines = [line for line in (kept + "\n" + heard).split("\n") if line.strip()]
    while lines and len("\n".join(lines)) > MAX_ROOM_CHARS:
        lines.pop(0)
    return "\n".join(lines)

def _submodule(name: str) -> Any:
    """One of this plugin's modules, imported lazily. Retried briefly: while Hermes re-imports the
    plugin's files underneath the running server (reloader.py), the import machinery can raise
    KeyError for a sibling module mid-swap. Seen live 16:26-16:28 as GET /voice/status 500s, which
    the apps then showed as "can't reach your Hermes" while Tailscale was up."""
    import importlib
    for attempt in range(4):
        try:
            return importlib.import_module(f".{name}", __package__)
        except KeyError:
            if attempt == 3:
                raise
            time.sleep(0.05 * (attempt + 1))
    raise ImportError(name)


class HistoryEvents:
    """One device-wide event feed for the history: ``session_updated`` / ``session_archived`` /
    ``decision_resolved`` from the actions that cause them, and ``history_changed`` when the shared
    watcher sees anything else move (a reply landing, a task finishing, a title set in another Hermes
    app). The watcher runs only while a stream is open, and once for all of them."""

    POLL_S = 1.5
    KEEP = 200

    def __init__(self, stamp: Callable[[], Any]) -> None:
        self._stamp = stamp
        self.cond = threading.Condition()
        self.seq = 0
        self.events: collections.deque[tuple[int, str, dict[str, Any]]] = collections.deque(maxlen=self.KEEP)
        self.listeners = 0
        self._watcher: threading.Thread | None = None
        self._last: Any = None
        # Called (on the watcher thread) after anything moved: Home publishes ``now`` {rev} from it.
        self.after_change: Callable[[], None] | None = None

    def publish(self, kind: str, payload: dict[str, Any]) -> None:
        with self.cond:
            self.seq += 1
            self.events.append((self.seq, kind, {**payload, "at": round(time.time(), 3)}))
            self.cond.notify_all()

    def since(self, cursor: int) -> list[tuple[int, str, dict[str, Any]]] | None:
        """Events after *cursor*, or None when some were dropped (the client reloads)."""
        if cursor > self.seq or (self.events and cursor < self.events[0][0] - 1):
            return None
        return [e for e in self.events if e[0] > cursor]

    def opened(self) -> None:
        with self.cond:
            self.listeners += 1
            if self._watcher is None or not self._watcher.is_alive():
                # Establish the baseline before accepting the listener. If the new thread did this,
                # a change immediately after opened() could become its baseline and disappear.
                try:
                    self._last = self._stamp()
                except Exception:
                    self._last = None
                self._watcher = threading.Thread(target=self._watch, daemon=True, name="speakeasy-history-watch")
                self._watcher.start()

    def closed(self) -> None:
        with self.cond:
            self.listeners = max(0, self.listeners - 1)

    def _watch(self) -> None:
        while True:
            time.sleep(self.POLL_S)
            with self.cond:
                if self.listeners <= 0:
                    self._watcher = None
                    return
            try:
                now = self._stamp()
            except Exception:
                continue
            if now != self._last:
                self._last = now
                self.publish("history_changed", {})
                if self.after_change is not None:
                    try:
                        self.after_change()
                    except Exception:
                        logger.debug("speakeasy: Home's change check failed", exc_info=True)


class VoiceService(SecureInputMixin):
    def __init__(self, hermes_home: Path, *, agent: Any = None, host: Any = None, hermes: Any = None,
                 notifier: Any = None,
                 codex_factory: Callable[..., Any] | None = None, openai_negotiate: Callable[..., Any] | None = None,
                 openai_worker: Callable[..., Any] | None = None, codex_login: Callable[..., Any] | None = None,
                 brief_run: Callable[[str, str], tuple[str, str]] | None = None, start_threads: bool = True,
                 route_call: Callable[..., Any] | None = None, thread_runner: Any = None,
                 suggest_run: Callable[[str, str], tuple[str, str]] | None = None,
                 title_call: Callable[[str], str | None] | None = None,
                 polish_call: Callable[[str], str | None] | None = None,
                 status_call: Callable[[str], str | None] | None = None,
                 home_plan_call: Callable[..., Any] | None = None, home_client: Callable[..., Any] | None = None,
                 music_spotify: tuple[Callable[[str, dict], Any], Callable[[], bool]] | None = None,
                 tune_run: Callable[[str, str], tuple[str, str]] | None = None,
                 volume_backend: duck_mod.VolumeBackend | None = None,
                 grok_credential: Callable[[], tuple[str, str]] | None = None,
                 grok_connect: Callable[..., Any] | None = None,
                 grok_signin: Callable[[], tuple[bool, bool, str]] | None = None,
                 codex_install: Callable[[], bool] | None = None, codex_login_popen: Callable[..., Any] | None = None,
                 codex_candidates: Callable[[], list[Path]] | None = None,
                 agent_model: Callable[[], str] | None = None, codex_spare: bool | None = None):
        self.home = Path(hermes_home)
        from .agent_model import UNKNOWN, ModelCheck, resolve
        # Only the gateway's service asks Hermes' own provider resolver (its HERMES_HOME is this
        # profile's); a CLI or test service says "unknown" unless given a resolver.
        self.model_check = ModelCheck(agent_model or (resolve if start_threads else (lambda: UNKNOWN)))
        self.dir = self.home / "speakeasy"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.settings = Settings(self.home)
        self.devices = DeviceStore(self.home)
        self.store = StateStore(self.dir / "state.sqlite3", hermes_home=self.home)
        from .confirms import recover as recover_confirmations
        recover_confirmations(self.store)
        # The host this server lives in (settings, secrets, side model, chat delivery, liveness) and
        # the agent that does the work. Both are Hermes today; ``hermes=`` is the older name.
        self.host = host or HermesHost(self.home)
        self.agent = agent or hermes or hermes_agent(self.host, key_fn=self.hermes_key)
        if getattr(self.agent, "state_db", False) is None:  # bind an injected Hermes to this profile
            self.agent.state_db = self.home / "state.db"
        self.notifier = notifier if notifier is not None else self.host.notifier(self.settings.get()["hermes_profile"])
        self.notices = Notices(self.store, self.notifier, lambda: self.settings.get()["delivery"]["target"],
                               lambda: P.Names.from_settings(self.settings.get()))
        self.rt = Runtime(store=self.store, hermes=self.agent, settings=self.settings.get, hermes_home=self.home,
                          image_roots=self.image_roots, notices=self.notices, hermes_key=self.hermes_key,
                          route_call=route_call, title_call=title_call, polish_call=polish_call, status_call=status_call,
                          threads=thread_runner or ThreadRunner(self.home, self.host.threads_supported),
                          host=self.host)
        from .confirm_actions import decide as decide_confirmation
        self.rt.confirm_card = lambda run, index, digest, action, call, offer, reply: decide_confirmation(
            self, run, index, digest, action, source="voice", interaction=call, offer=offer, reply=reply)
        from .home_control import HomeAssistantClient, HomeControl, credentials
        self.home_control = HomeControl(self.settings.get, lambda: credentials(self.home),
                                        plan_call=home_plan_call or router_home_plan_call,
                                        client_factory=home_client or HomeAssistantClient)
        self.rt.home = self.home_control
        # SPK-771: music asks on the instant lane (Hermes' own Spotify tools + Home Assistant speakers).
        from .music import ROOMS_META, MusicLane, hermes_spotify
        sp_call, sp_ready = music_spotify if music_spotify is not None else hermes_spotify(self.home)

        def rooms_get() -> dict[str, Any]:
            try:
                got = json.loads(self.store.get_meta(ROOMS_META) or "{}")
            except ValueError:
                got = {}
            return got if isinstance(got, dict) else {}
        self.music = MusicLane(self.home_control, sp_call, plan_call=home_plan_call or router_home_plan_call,
                               rooms_get=rooms_get, rooms_set=lambda rooms: self.store.set_meta(ROOMS_META, json.dumps(rooms)),
                               spotify_ready=sp_ready)
        self.rt.music = self.music
        from .schedules import Schedules
        self.schedules = Schedules(self.home, self.rt.state_db)
        from .kanban_board import KanbanBoards, kanban_root
        self.boards = KanbanBoards(kanban_root(self.home), self.rt.state_db)
        from .push import PushNotifier
        # Phone notifications while the app is closed. Only the gateway's long-lived service sends them
        # from a background thread; a short-lived one (the CLI, tests) sends inline when asked.
        self.push = PushNotifier(self.devices, self.settings.get, hermes_home=self.home,
                                 claim=self.store.claim_notice, background=start_threads)
        self.rt.push = self.push
        self.rt.now_changed = self._now_changed  # a call's voice moved to another card (Home lights it up)
        self.rt.pause_call = lambda interaction_id: self.pause(interaction_id, stop_transport=True, limit=True)
        self.shared = A.SharedFolder(self.home)
        self.rt.shared = self.shared
        # Pictures and files a device uploaded for a message it hasn't sent yet (POST /voice/attachments).
        self.staged = A.StagedPool()
        self.rt.discard_files = self.discard_shared_files
        # Hermes' model catalog (GET /api/model/options), read lazily and cached; and the per-run choice.
        self.catalog = MD.Catalog(self._fetch_model_options, self._hermes_reasoning)
        self._catalog_warming = threading.Lock()
        self.rt.choose_model = self.choose_model
        # Agents (agents.py): runs and sessions on another Hermes profile go to its /p/<name> prefix,
        # and its chats are read from its own state.db.
        if hasattr(self.hermes, "agent_lookup"):
            self.hermes.own_agent = self._own_agent()
            self.hermes.agent_lookup = self.store.agent_lookup
            # Another profile is reached with ITS OWN key, read here from that profile's secrets
            # (Hermes checks the key of the profile the /p/<name> URL names). Never sent to a phone.
            self.hermes.agent_key = self._agent_key
        self.rt.session_db = self._db_for
        self.rt.dealt_with = lambda run_id: self.home_state.dealt_with(run_id=run_id)
        self.store.describe_model = self.describe_model
        # A running task's live line (live_status.py): a deterministic line from its steps, plus the
        # task's own STATUS/DETAIL. The side model words it only when the user picked their own side
        # model (never their main model), on a real open, once per phase, capped per hour.
        from . import live_status as LS
        self.store.live_summarizer = LS.Summarizer(self._live_summary_call, enabled=self._side_model_on)
        self.store.live_publish = lambda key: self.publish_all(key)
        # Messages sent to a task by id (POST /voice/work/{id}/message): replies by client_id for
        # MESSAGE_REPLAY_S, and the voiceless worker for tasks whose call is gone.
        self._message_replies: dict[str, tuple[float, threading.Event, dict[str, Any] | None]] = {}
        self._message_lock = threading.Lock()
        self._text_worker: Any = None
        # Messages sent "when it's done" (mode queue): held in the store, sent when the task they wait
        # on completes or fails (docs/API.md "Steer or queue"). One drain at a time.
        self._drain_lock = threading.Lock()
        self.store.settle_listeners.append(self._queue_settled)
        self.store.follow_up_listeners.append(self._follow_up_settled)
        self.store.unused_listeners.append(self._messages_unused)
        # Device-wide live changes to the history (GET /voice/history/events): every client's list,
        # session page, board, widgets and Live Activity refresh within ~1-2 s of a change anywhere.
        self.history_events = HistoryEvents(self._history_stamp)
        from .now import NowModel
        self.now_model = NowModel(self)
        self._retry_lock = threading.Lock()
        # snappy: a call's accepted handoff shows as a Working card before routing (calls.handoff_card).
        self.rt.now_model = self.now_model
        from .home_chat import HomeChat
        self.home_chat = HomeChat(self)
        self.rt.home_origin = self.home_chat.home_origin   # a Home job's result notifies as Home's answer
        # SPK-407: a job Home's chat started says in the thread when it's done (whichever HomeChat is current).
        self.store.settle_listeners.append(lambda key, status: self.home_chat.note_settled(key, status))
        from .walkie import Walkie
        self.walkie = Walkie(self)   # SPK-706: push-to-talk clips from a screenless paired device
        # The view fast path (view_fast.py): "show me build 75 tickets" answered by the coordinator's
        # fast model with two read-only tools, as a native list widget, never a full agent task.
        from . import view_fast
        self.rt.view_call = self.home_chat.view_turn
        self.rt.view_sources = view_fast.Sources(
            view_fast.LinearSource(kanban_root(self.home) / "scripts" / "linear.py"), self.boards)
        from .home_state import HomeState
        # b73: Home's current exchange, widget stack, dismiss rules and recommendations (home_state.py).
        self.home_state = HomeState(self, clock=lambda: self.now_model.clock())
        self.history_events.after_change = self._now_changed
        self.rt.history_events = self.history_events
        Q.wire(self.store, self.rt)  # every closed question: decision_resolved + the push withdrawn
        self._suggest_run = suggest_run or self._brief_run
        self.brief = BriefManager(self.home, brief_run or self._brief_run, self.settings.get,
                                  error_fn=lambda: getattr(self.agent, "last_error", "") or "",
                                  model_check=self.model_check)
        from .tune import CallLog, TuneManager, merge_calls
        self.call_log = CallLog(self.dir)
        self.rt.call_log = self.call_log
        # Only the gateway's long-lived service (start_threads) drives the volume: a short-lived CLI
        # service would otherwise restore, at its start, a duck the gateway is holding mid-call.
        backend = volume_backend or (duck_mod.default_backend() if start_threads else None)
        self.duck = duck_mod.Ducker(self.home, self.settings.get, backend)
        self.rt.duck = self.duck
        self.tune = TuneManager(self.dir, tune_run or brief_run or self._tune_run, self.brief,
                                lambda: merge_calls(self.call_log.recent(), self.store.calls_from_tasks()),
                                names=self._tune_names)
        self.interactions: dict[str, Interaction] = {}
        self._started_at = time.time()  # rows last touched before this are from before a restart
        self.lock = threading.Lock()
        # Typed turns sent with a client_id, per call chain: (root interaction id, client_id) ->
        # (text, the send's future). A retry of the same id waits on, or reports, the first send.
        self.typed_sends: collections.OrderedDict[tuple[str, str], tuple[str, concurrent.futures.Future]] = \
            collections.OrderedDict()
        self.typed_lock = threading.Lock()
        self._codex_factory = codex_factory
        self._openai_negotiate = openai_negotiate
        self._openai_worker = openai_worker
        self._codex_login = codex_login
        self._codex_install = codex_install or _install_codex_quietly
        self._codex_candidates = codex_candidates
        from .codex_login import CodexLogin
        import subprocess as _sp
        self.codex_signin = CodexLogin(self.dir / "codex-login", popen=codex_login_popen or _sp.Popen,
                                       on_signed_in=self._codex_signed_in)
        self._install_lock = threading.Lock()
        self._call_event_at = 0.0   # F4: wall clock of the last call asked for, admitted or abandoned
        self._install: dict[str, Any] = {"state": "", "message": "", "switch": False}
        self._grok_credential = grok_credential
        self._grok_connect = grok_connect
        self._grok_signin = grok_signin
        self._stop = threading.Event()
        # Secure input (secure_input.py): only the gateway's long-lived service answers Hermes' secret
        # and sudo prompts for Speakeasy's runs; a CLI or test service never takes them over.
        self._init_secure(wire=start_threads)
        # One pre-warmed Codex app-server so a tap pays only for the voice (codex_spare). Only the
        # gateway's long-lived service keeps one; tests opt in with codex_spare=True.
        from .codex_spare import CodexSpare, DeviceConnects
        self.connects = DeviceConnects()
        self.codex_spare = (CodexSpare(self._new_codex_transport)
                            if (start_threads if codex_spare is None else codex_spare) else None)
        if start_threads and self.codex_spare is not None:
            threading.Thread(target=self.warm_codex, daemon=True, name="speakeasy-codex-warm").start()
        if start_threads:
            # Which model ran each task and how full its context got (context_use.py): the gateway's
            # long-lived service keeps the records; a CLI or test service never takes them over.
            CU.attach(self.store.record_context, self.store.context_record)
            threading.Thread(target=self._idle_loop, daemon=True, name="speakeasy-idle").start()
            self._warm_catalog()
            self._warm_files()
            self.brief.start_scheduler(ready=self.agent.health)

    def _warm_files(self) -> None:
        """Build the Files index shortly after start, so the first open of Files answers at once
        instead of waiting on a scan of the whole history (seen live: the app gave up first)."""
        def warm() -> None:
            if not self._stop.is_set():
                try:
                    self.files._first_scan(wait=0)
                except Exception as exc:
                    logger.info("speakeasy: files warm-up skipped (%s)", type(exc).__name__)
        timer = self._files_warm = threading.Timer(FILES_WARM_AFTER_S, warm)
        timer.daemon = True
        timer.name = "speakeasy-files-warm"
        timer.start()

    # -- secrets (read per use, never stored or returned) ------------------------------------
    @property
    def hermes(self) -> Any:
        """The agent in the slot, by its older name (Hermes was the only agent)."""
        return self.agent

    @hermes.setter
    def hermes(self, value: Any) -> None:
        self.agent = value

    @property
    def sessions(self) -> Any:
        """The agent's past conversations (optional feature ``history``; agent_slot.session_catalog)."""
        return agent_slot.session_catalog(self.agent, self.rt.state_db)

    def _sessions_at(self, state_db: Path) -> Any:
        """The conversations in *state_db*: the agent's own catalog, or (a chat Speakeasy started on
        another Hermes profile, agents.py) a Hermes catalog bound to that profile's state.db."""
        if Path(state_db) == Path(self.rt.state_db):
            return self.sessions
        from .backends.hermes import HermesSessionCatalog
        return HermesSessionCatalog(state_db)

    def _sessions_for(self, session_id: str | None) -> Any:
        return self._sessions_at(self._db_for(session_id))

    @property
    def agent_name(self) -> str:
        return agent_slot.display_name(self.agent)

    def hermes_key(self) -> str:
        return self.host.agent_api_key()

    def openai_key(self) -> str:
        return openai_api_key(self.home)

    @property
    def files(self) -> "F.FileIndex":
        index = self.__dict__.get("_files")
        if index is None:
            with self.__dict__.setdefault("_files_lock", threading.Lock()):
                index = self.__dict__.get("_files")
                if index is None:
                    index = self.__dict__["_files"] = F.FileIndex(self.rt.state_db, self.home, self.dir / "files.key")
        return index

    def _thread_files(self, sid: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Pictures and files a reply handed over (``MEDIA:`` lines) ride on its entry as ``files``
        (Files rows: ids, never paths) instead of showing as the raw tag text (SPK-214)."""
        out = []
        for e in entries:
            text = e.get("text") if e.get("kind") == "assistant" else None
            if isinstance(text, str) and "MEDIA:" in text:
                try:
                    clean, files = self.files.message_files(text, session_id=sid, at=e.get("at"))
                except Exception as exc:   # a broken tag never costs the page
                    logger.warning("speakeasy: thread files failed (%s)", type(exc).__name__)
                    clean, files = text, []
                if files:
                    e = {**e, "text": clean, "files": files}
                elif clean and clean != text:
                    e = {**e, "text": clean}
            out.append(e)
        return out

    def files_list(self, query: dict[str, str]) -> dict[str, Any]:
        """``GET /voice/files?kind=&q=&session_id=&cursor=&limit=``: newest first, no paths."""
        try:
            limit = int(query.get("limit") or F.PAGE)
        except ValueError:
            raise ServiceError(400, "limit must be a number") from None
        try:
            out = self.files.listing(kind=str(query.get("kind") or ""), q=str(query.get("q") or ""),
                                     session_id=str(query.get("session_id") or ""),
                                     cursor=query.get("cursor") or None, limit=limit)
        except F.FilesError as exc:
            raise ServiceError(exc.status, exc.message) from None
        self._mark_home_files(out.get("files") or [])
        return out

    def _mark_home_files(self, rows: list[dict[str, Any]]) -> None:
        """A file from a job Home's chat started carries ``home_run``: Open chat goes to that job's card
        on Home, where the user asked for it, instead of the job's own session page."""
        chat = getattr(self, "home_chat", None)
        if chat is None or not rows:
            return
        try:
            home_runs = chat.started_runs()
            home_runs |= self.now_model._chat_children(home_runs)
        except Exception:
            logger.debug("speakeasy: Home runs for files failed", exc_info=True)
            return
        if not home_runs:
            return
        cache: dict[str, str | None] = {}
        for row in rows:
            sid = str(row.get("session_id") or "")
            if not sid:
                continue
            if sid not in cache:
                cache[sid] = next((run for _, run, _ in self.store.keys_for_session(sid) if run in home_runs), None)
            if cache[sid]:
                row["home_run"] = cache[sid]

    def file_open(self, file_id: str) -> tuple[Path, str, int]:
        try:
            return self.files.locate(file_id)
        except F.FilesError as exc:
            raise ServiceError(exc.status, exc.message) from None
        except OSError:
            raise ServiceError(404, "file not found") from None

    def file_thumb(self, file_id: str) -> tuple[bytes, str]:
        try:
            return self.files.thumbnail(file_id)
        except F.FilesError as exc:
            raise ServiceError(exc.status, exc.message) from None
        except OSError:
            raise ServiceError(404, "file not found") from None

    def save_openai_key(self, device_id: str, raw: bytearray) -> dict[str, Any]:
        """``POST /voice/openai-key``: ``raw`` is zeroed; the reply never carries the key."""
        store = getattr(self, "_openai_key_store", None)
        if store is None:
            from .openai_key import OpenAIKeyStore
            store = self._openai_key_store = OpenAIKeyStore(self.home, is_set=lambda: bool(self.openai_key()))
        return store.save(device_id, raw)

    def image_roots(self) -> tuple[Path, ...]:
        return default_image_roots(self.home, self.settings.get()["image_roots"])

    def _tune_run(self, prompt: str, idem: str) -> tuple[str, str]:
        self.agent.last_error = ""
        return self.agent.run_to_completion(prompt, idem, "speakeasy_tune")

    def _tune_names(self) -> tuple[str, str]:
        names = P.Names.from_settings(self.settings.get())
        return names.assistant_name, names.user_cap or "User"

    def _brief_run(self, prompt: str, idem: str) -> tuple[str, str]:
        self.agent.last_error = ""
        return self.agent.run_to_completion(prompt, idem, "speakeasy_brief")

    def busy(self) -> bool:
        """A call is live: an automatic reload would cut it off (SPK-270).

        Running jobs never hold an update back any more: a reload hands each run it follows to the
        new code, which picks its Hermes event stream up where it left off (``resume_open_work``),
        and a job held behind another one stays held. Only what the next code couldn't pick up
        counts (``_unresumable``): the second or two while a job is handed to Hermes, an approval
        answer on its way, or a chat-thread turn.

        Only the reloader asks, and only when new files are waiting, so this also logs each deferral
        with how long the update has waited (F4; here rather than in reloader.py, which is the shell
        that only a gateway restart replaces)."""
        reason = self.busy_reason()
        now = time.monotonic()
        since = getattr(self, "_update_waiting_since", None)
        if reason is not None:
            if since is None:
                self._update_waiting_since = since = now
                self._update_logged_at = 0.0
            if now - getattr(self, "_update_logged_at", 0.0) >= UPDATE_LOG_EVERY_S:
                self._update_logged_at = now
                logger.info("speakeasy: plugin update waiting (%s); it has waited %.0fs", reason, now - since)
        elif since is not None:
            logger.info("speakeasy: plugin update loading after waiting %.0fs", now - since)
            self._update_waiting_since = None
        return reason is not None

    def busy_reason(self, now: float | None = None) -> str | None:
        """Why an automatic reload must wait (None = it may go now). Besides a live call, any call
        admitted, abandoned or ended in the last CALL_SETTLE_S counts (F4, build 74 live: a reload
        landed in the seconds between an abandoned connect and the app's retry, and the retry hit a
        cold plugin)."""
        now = time.time() if now is None else now
        with self.lock:
            live = list(self.interactions.values())
        if now - getattr(self, "_call_event_at", 0.0) < CALL_SETTLE_S:
            return "a call is connecting"
        for interaction in live:
            # A paused call counts until its pause is bookkept as ended (PAUSE_NOTICE_AFTER_S): a call
            # paused and never resumed (or ended on the device while paused) must not hold back an
            # update forever. Resuming it after a reload starts a fresh call on the app's side.
            if not interaction.call_closed or (interaction.paused and not interaction.pause_bookkept):
                return "a call is live"
            last = max(float(interaction.started_at or 0), float(interaction.ended_at or 0))
            if now - last < CALL_SETTLE_S:
                return "a call just connected or ended"
            with interaction.lock:
                if any(self._unresumable(r) for r in interaction.runs.values()):
                    return "a job is being handed to Hermes"
        text = self._text_worker
        if text is not None:
            with text.interaction.lock:
                if any(self._unresumable(r) for r in text.interaction.runs.values()):
                    return "a job is being handed to Hermes"
        return None

    def note_call_event(self) -> None:
        """A call was asked for, admitted or abandoned: an automatic reload waits CALL_SETTLE_S."""
        self._call_event_at = time.time()

    @staticmethod
    def _unresumable(run: Any) -> bool:
        """A run the next code could not pick up: being handed to Hermes or an answer on its way
        (memory only), or a chat-thread turn (followed by a thread wait, not a run stream)."""
        if run.status in HANDOFF_STATES:
            return True
        return (run.status in ACTIVE_RUN_STATES and run.status != "waiting_on_task"
                and (not run.run_id or str(run.run_id).startswith(CALLS.LOCAL_RUN_PREFIX)))

    def _workers(self) -> list[Any]:
        with self.lock:
            live = list(self.interactions.values())
        workers = [i.worker for i in live if i.worker is not None]
        if self._text_worker is not None:
            workers.append(self._text_worker)
        return workers

    def hand_over_runs(self) -> dict[str, int]:
        """Before this code is swapped out (a reload): stop following every run here, and save where
        each run's event stream got to, so the new code picks it up after that event and nothing is
        handled twice (SPK-270). Returns {task key: last event seq}."""
        seqs: dict[str, int] = {}
        for worker in self._workers():
            worker.detached = True
            with worker.interaction.lock:
                for run in worker.interaction.runs.values():
                    if run.run_id and run.status in ACTIVE_RUN_STATES and run.last_seq >= 0:
                        seqs[run.idem_key] = max(seqs.get(run.idem_key, -1), run.last_seq)
        try:
            self.store.set_meta(RESUME_SEQ_META, json.dumps(seqs))
        except Exception:
            logger.debug("speakeasy: run handover not saved", exc_info=True)
        return seqs

    def resume_open_work(self) -> dict[str, int]:
        """At start: carry on with the work the previous code (a reload) or the previous Hermes
        process left open, instead of settling it as lost.

        - A task whose Hermes run still runs is followed again from where its stream got to (SPK-270).
        - A task held behind another task on the same project stays held, and starts on its own when
          that one ends, or now if it already has (SPK-296).

        Runs Hermes no longer knows (a Hermes restart) are left to the orphan sweep, as before.
        Returns how many of each were picked up."""
        try:
            seqs = json.loads(self.store.get_meta(RESUME_SEQ_META) or "{}")
        except ValueError:
            seqs = {}
        seqs = seqs if isinstance(seqs, dict) else {}
        self.store.set_meta(RESUME_SEQ_META, "{}")
        rows = [r for r in self.store.open_runs() if not r.get("thread")]
        followed = held = 0
        worker = None
        for row in rows:
            waiting = row["status"] == "waiting_for_approval"
            if (row["status"] not in RESUMABLE_RUN_STATES and not waiting) or not row.get("run_id"):
                continue
            try:
                reply = self.hermes.get_run(row["run_id"])
            except Exception:
                continue  # Hermes forgot it (restarted) or can't be reached: the sweep settles it
            if not isinstance(reply, dict) or reply.get("status") not in HERMES_LIVE_RUN:
                continue
            # An approval still waiting on Hermes is armed again from the request Hermes holds (its
            # id lived only in the old process), so its buttons work; one Hermes no longer offers
            # is left to the orphan sweep, which says it expired.
            approval = CALLS.approval_from_run(reply) \
                if reply.get("status") == "waiting_for_approval" else None
            if waiting and approval is None and reply.get("status") == "waiting_for_approval":
                continue
            worker = worker or self.text_worker()
            backend = self._adopt(worker, row)
            if backend is None:
                continue
            if approval is not None:
                with worker.interaction.lock:
                    backend.approval, backend.status = approval, "waiting_for_approval"
            seq = seqs.get(row["key"])
            known = isinstance(seq, int) and not isinstance(seq, bool) and seq >= 0
            CALLS.on_loop_soon(worker.follow_run(backend, seq if known else -1,
                                                 None if known else self._started_at), worker.loop)
            followed += 1
        for row in rows:
            if row["status"] != "waiting_on_task" or row.get("run_id"):
                continue
            worker = worker or self.text_worker()
            backend = self._adopt(worker, row)
            if backend is None:
                continue
            info = self.store.run_row(row["key"]) or {}
            request = self.store.request_text(row["key"]) or ""
            session = info.get("session_id")
            if session == CALLS.task_session_id(row["key"]):
                session = None  # its own new session, not one it continues
            CALLS.on_loop_soon(worker.start_task(backend.delegation_id, int(info.get("revision") or 0),
                                                 f"User: {request}", request, session_id=session,
                                                 resume=True, idem=row["key"]), worker.loop)
            held += 1
        if followed or held:
            logger.info("speakeasy: picked up %d running and %d held task(s) after a restart", followed, held)
        return {"followed": followed, "held": held}

    def _adopt(self, worker: Any, row: dict[str, Any]) -> Any:
        """Make a stored open task known to *worker* (so it counts as followed), keyed by its task id,
        or by its row key when another task already has that id."""
        info = self.store.run_row(row["key"]) or {}
        task_id = info.get("delegation_id") or row["key"]
        with worker.interaction.lock:
            existing = worker.interaction.runs.get(task_id)
            if existing is not None and existing.idem_key != row["key"]:
                task_id = row["key"]
            backend = CALLS.BackendRun(task_id, int(info.get("revision") or 0), row["key"],
                                       run_id=row.get("run_id"), status=row["status"])
            worker.interaction.runs[task_id] = backend
        return backend

    def close(self) -> None:
        self._stop.set()
        self.rt.timers.close()  # no call's drop hold, pause expiry or unattended check fires after this (SPK-596)
        warm = getattr(self, "_files_warm", None)
        if warm is not None:
            warm.cancel()  # a reload that lands before the Files warm-up must not leave its timer behind
        try:
            self.hand_over_runs()  # the next code (a reload) follows them on from here
        except Exception:
            logger.debug("speakeasy: run handover failed", exc_info=True)
        self._close_secure()
        CU.detach(self.store.record_context)
        self.brief.stop()
        with self.lock:
            live = list(self.interactions.values())
        for interaction in live:
            worker = interaction.worker
            if worker is not None:
                try:
                    worker.stop_transport()
                except Exception:
                    pass
        self.duck.close()  # put the volume back before a reload swaps this code out
        if self.codex_spare is not None:
            self.codex_spare.close()  # its app-server must not outlive this code (a reload warms a new one)
        self.codex_signin.close()  # a waiting sign-in's Codex child must not outlive the service
        if self._text_worker is not None:
            self._text_worker.stop()
        self.notices.close()  # its sender thread finishes what is queued, then ends with the service
        self.push.close()     # likewise the push sender
        # Last: the state store. A reload builds a new one on the same file, and a connection left open
        # here kept stale -wal/-shm handles that failed every later open with "disk I/O error" (SPK-443).
        try:
            from .activity import flush_all as activity_flush_all
            activity_flush_all(self.store)
        except Exception:
            logger.debug("speakeasy: activity flush on close failed", exc_info=True)
        self.store.close()

    # -- auth ---------------------------------------------------------------------------------
    def authenticate(self, headers: Any, presence: bool = True) -> str:
        """The device behind a request's bearer token. ``presence``: the request means the app is open
        on that device (push.py sends nothing then); the notification extension's own fetch doesn't."""
        supplied = headers.get("Authorization", "")
        token = supplied[7:].strip() if supplied.startswith("Bearer ") else None
        device_id = self.devices.authenticate(token, client=parse_client(headers.get(CLIENT_HEADER)))
        if device_id is None:
            raise ServiceError(401, "unauthorized")
        if presence:
            self.push.seen(device_id)
        # Profile switching: the app names the profile it looks at (a NAME, never a key). Checked
        # against the profiles this gateway serves; an unknown one is refused, never redirected.
        raw = headers.get(AG.PROFILE_HEADER)
        try:
            view = AG.check_view(self.home, self.settings.get(), raw)
        except ValueError:
            _VIEW.set(None)
            raise ServiceError(400, "That profile isn't on this Hermes any more.", reason="profile") from None
        _VIEW.set((view,) if raw is not None else None)
        return device_id

    # -- profile switching (agents.py "profile switching") ---------------------------------------------
    def view(self) -> str | None:
        """The other profile this request looks at (``X-Speakeasy-Profile``); None = Speakeasy's own
        (or an app that doesn't switch)."""
        got = _VIEW.get()
        return got[0] if got else None

    def _view_strict(self) -> bool:
        """The app said which profile it looks at (a switching app): lists hold only that profile's."""
        return _VIEW.get() is not None

    def _agent_key(self, agent: str) -> str:
        """Another served profile's own API key (Hermes' secret reader, in that profile's scope).
        Only for profiles this gateway serves; never logged or returned by a route."""
        if agent not in AG.switchable(self.home, self.settings.get()):
            return ""
        from .settings import hermes_secret
        return hermes_secret(AG.agent_home(self.home, agent), "API_SERVER_KEY")

    def profiles(self) -> dict[str, Any]:
        """``GET /voice/profiles``: the profiles the app can switch to (agents.profiles)."""
        return AG.profiles(self.home, self.settings.get(), self.view())

    def _agent_of_key(self, key: str | None) -> str:
        """Which profile a task (by idem key) ran on: Speakeasy's own unless recorded otherwise."""
        own = self._own_agent()
        if not key:
            return own
        found = self.store.agent("key:" + key)
        if not found:
            try:
                found = self.store.agent("task:" + self.store.task_id_for(key))
            except Exception:
                found = None
        if not found:
            sid = self.store.session_for(key)
            found = self.store.agent("session:" + sid) if sid else None
        if not found:
            iid = self.store.interaction_of(key)
            found = self.store.agent("interaction:" + iid) if iid else None
        return found or own

    def _agent_of_run(self, run_id: str | None) -> str:
        return self._agent_of_key(self.store.key_for_run(run_id) if run_id else None)

    def _in_view(self, *, run_id: str | None = None, session_id: str | None = None,
                 message_id: str | None = None) -> bool:
        """Whether something belongs to the profile this request looks at."""
        want = self.view() or self._own_agent()
        if message_id:
            tagged = self.store.agent("msg:" + message_id.removeprefix("m:"))
            if tagged or not run_id:
                return (tagged or self._own_agent()) == want
        if run_id:
            return self._agent_of_run(run_id) == want
        if session_id:
            return (self.store.agent("session:" + session_id) or self._own_agent()) == want
        return want == self._own_agent()

    def _filter_now(self, body: dict[str, Any]) -> dict[str, Any]:
        """Home and Work for one profile: the whole Home is built (so the widget stack's own
        bookkeeping always sees everything), then cut to what belongs to the profile looked at."""
        from .now import EARLIER_TODAY_ITEMS
        earlier = body.get("earlier") or {}
        today = earlier.get("today") or {}
        if not self._view_strict():
            if not today:
                return body
            preview = {**today, "items": today.get("items", [])[:EARLIER_TODAY_ITEMS]}
            return {**body, "earlier": {**earlier, "today": preview}}
        out = dict(body)
        keep = lambda i: self._in_view(run_id=i.get("run_id"), session_id=i.get("session_id"))  # noqa: E731
        out["items"] = [i for i in body.get("items") or [] if keep(i)]
        visible = {i["id"] for i in out["items"]}
        if isinstance(body.get("earlier"), dict):
            old = [i for i in today.get("items", []) if keep(i)]
            count = sum(1 + int(i.get("folded") or 0) for i in old)
            out["earlier"] = {"today_more": len(old), "today": {
                "items": old[:EARLIER_TODAY_ITEMS], "count": count, "label": f"Earlier today · {count}",
                "unread": sum(bool(i.get("unread")) for i in old)} if old else None}
        stack = body.get("stack")
        if isinstance(stack, dict):
            items = [i for i in stack.get("items") or [] if self._in_view(run_id=i.get("run_id"))]
            out["stack"] = {**stack, "items": items, "count": len(items),
                            "on_work": [i for i in stack.get("on_work") or [] if self._in_view(run_id=i.get("run_id"))]}
        stream = body.get("stream")
        if isinstance(stream, dict):
            entries = []
            for e in stream.get("entries") or []:
                if e.get("kind") == "group":
                    ids = [k for k in e["item_ids"] if k in visible]
                    if ids:
                        entries.append({**e, "item_ids": ids, "done": len(ids),
                                        "line": f"{e['label']} · {len(ids)} done"})
                    continue
                if e.get("item_id") and e["item_id"] not in visible:
                    continue
                if e.get("kind") == "message":
                    if not self._in_view(run_id=e.get("run_id"), message_id=e.get("id")):
                        continue
                elif not e.get("item_id") and not keep(e):
                    continue
                entries.append(e)
            out["stream"] = {**stream, "entries": entries}
            for name in ("needs_you", "folded"):
                out["stream"][name] = [k for k in stream.get(name, []) if k in visible]
            if "current" in stream:
                out["stream"].pop("current", None)
                # The current exchange is this profile's newest one, not another profile's.
                from .home_state import current_exchange
                users = [e for e in entries if e.get("kind") == "message" and e.get("role") == "user"]
                extra: set[str] = set()
                if users and getattr(self, "home_chat", None) is not None:
                    try:
                        extra = self.home_chat.runs_for(str(users[-1]["id"]))
                    except Exception:
                        extra = set()
                try:
                    out["stream"]["current"] = current_exchange(entries, float(body.get("as_of") or time.time()), extra)
                except Exception:
                    logger.debug("speakeasy: current exchange not recomputed for the profile", exc_info=True)
        out["profile"] = self.view() or self._own_agent()
        if self.view():
            # Another profile: Speakeasy's call summary, the Hermes-wide background lines and the
            # recommendations are the own profile's.
            out["call_summary"] = None
            out["background"] = {"running": 0, "items": []}
            if isinstance(body.get("recommendations"), dict):
                out["recommendations"] = {**body["recommendations"], "items": []}
        if "counts" in body:
            from .now import sentence, pill_text
            from collections import Counter
            items = out["items"]
            kinds = Counter(i["kind"] for i in items)
            bg = (out.get("background") or {}).get("running", 0)
            counts = {"needs_you": kinds["question"], "working": kinds["working"],
                      "waiting": kinds["waiting"], "stopped": kinds["stopped"],
                      "finished_unread": kinds["new_answer"], "on_its_own_running": bg}
            if "drafts_waiting" in body["counts"]:
                counts["drafts_waiting"] = sum(self._agent_of_key(k) == out["profile"]
                                               for k in self.store.keys_needing_drafts(body.get("as_of")))
            first = next((i["title"] for i in items if i["kind"] == "question"), None)
            out.update(counts=counts, tiers=dict(Counter(str(i["tier"]) for i in items)),
                       sentence=sentence(items), pill=pill_text(counts["needs_you"], counts["working"] + bg,
                                                               one_title=first))
        return out

    # -- push notifications (push.py) ----------------------------------------------------------
    def register_push(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.push.register(device_id, body)

    def push_event(self, device_id: str, event_id: str) -> dict[str, Any]:
        return self.push.event(device_id, event_id)

    def push_presence(self, device_id: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.push.presence(device_id, body)

    def pair(self, body: dict[str, Any], headers: Any = None) -> dict[str, Any]:
        code, name = body.get("code"), body.get("device_name", "Mac")
        if not isinstance(code, str) or not re.fullmatch(r"\s*\d{6}\s*", code) or not isinstance(name, str):
            raise ServiceError(400, "code (6 digits) and device_name are required")
        client = parse_client(headers.get(CLIENT_HEADER)) if headers is not None else None
        result = self.devices.redeem(code, name, client=client)
        if result is None:
            raise ServiceError(403, "pairing code is wrong or expired")
        device_id, token = result
        out: dict[str, Any] = {"device_id": device_id, "token": token, "assistant_name": self.settings.get()["assistant_name"],
                               "agent": agent_slot.agent_info(self.agent, self.host),
                               "seal_key": self.devices.seal_key(device_id)}
        out.update(self.endpoints())  # endpoints + the address-drop key: only a paired device sees them
        return out

    def prove(self, body: dict[str, Any], host: str) -> dict[str, Any]:
        device_id, nonce = body.get("device_id"), body.get("nonce")
        if not isinstance(device_id, str) or not re.fullmatch(r"[0-9a-f]{1,32}", device_id) \
                or not isinstance(nonce, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22,128}", nonce):
            raise ServiceError(400, "device_id and nonce are required")
        return {"proof": self.devices.proof(device_id, nonce, host)}

    def endpoints(self) -> dict[str, Any]:
        """``GET /voice/endpoints``: every address of this Hermes the app may keep and try, and how
        to read the encrypted address note (address_drop.py) when they all stop answering."""
        from . import address_drop
        s = self.settings.get()["server"]
        tailnet = s["advertised_url"] if ".ts.net" in s["advertised_url"] else ""
        if not tailnet and s["tailscale_name"]:
            tailnet = f"https://{s['tailscale_name']}"
        cloudflare = (f"https://{s['tunnel_hostname']}" if s["tunnel_hostname"] else s["tunnel_url"]) if s["tunnel"] else ""
        return {"endpoints": {"tailnet": tailnet or None, "cloudflare": cloudflare or None,
                              "cloudflare_permanent": bool(s["tunnel"] and s["tunnel_hostname"])},
                "address_drop": address_drop.client_info(self.home, self.settings.get())
                if s["tunnel"] and not s["tunnel_hostname"] else None}

    # -- voice sessions -------------------------------------------------------------------------
    def instructions(self, *, away: list[dict[str, Any]], resume: str,
                     tour: dict[str, str] | None = None, room: str = "", open_work: str = "",
                     max_chars: int = P.MAX_INSTRUCTION_CHARS) -> str:
        """The voice's instructions for a new or resumed call. ``room`` is listening mode's room
        text (the builder fences it and leaves recent voice out when it is there)."""
        s = self.settings.get()
        names = P.Names.from_settings(s)
        recent = ""
        label = D.target_label(s["delivery"]["target"], self.home)
        if s["brief"]["include_recent_voice"] and not resume and tour is None:
            try:
                turns = json.loads(self.store.get_meta("recent_voice") or "[]")
                recent = P.format_recent([{"role": t.get("role"), "content": t.get("text")} for t in turns
                                          if isinstance(t, dict)], names)
            except ValueError:
                recent = ""
        now = _dt.datetime.now().astimezone().strftime("%A %d %B %Y, %H:%M %Z")
        return P.build_live_instructions(names, brief=self.brief.text(), away=away, recent_voice=recent,
                                         resume=resume, extra=s["instructions_extra"], now=now,
                                         delivery_label=label, channels=s["delivery"]["channels"],
                                         tour=P.tour_block(names, tour, label, s["delivery"]["channels"])
                                         if tour is not None else "", room=room, open_work=open_work,
                                         vocabulary=vocabulary_mod.terms(self.home),
                                         standing=instructions_mod.standing(self.home), max_chars=max_chars)

    def create_session(self, body: dict[str, Any], request_id: str, device_id: str = "",
                       local: bool = False) -> dict[str, Any]:
        if self.updated_underneath():
            raise ServiceError(503, RESTART_NEEDED)
        self.note_call_event()   # F4: no automatic reload while this connect (or its retry) is settling
        from .connect_stages import ConnectStages
        stages = ConnectStages()
        resume_from = body.get("resume_from")
        relay = self.settings.get()["voice"]["provider"] == "grok"
        if relay:
            body = {"sdp": "", **body}  # Grok calls relay audio through the plugin: no SDP needed
        if (not set(body) <= {"sdp", "resume_from", "tour", "screen", "room"} or not isinstance(body.get("sdp"), str)
                or resume_from is not None and not (isinstance(resume_from, str) and ID_RE.fullmatch(resume_from))):
            raise ServiceError(400, "body must contain only an SDP offer, an optional resume_from, tour, screen and room")
        # What the app can share this call: ready (it can capture the screen) or no_permission. Apps
        # that predate screen sharing never send it, and their calls behave as before.
        screen = body.get("screen")
        if screen is not None and screen not in A.DECLARATIONS:
            raise ServiceError(400, "screen must be ready or no_permission")
        # Listening mode: what was heard rides on a new call, or on the resume of a call paused for
        # listening mode (it's added to any room text that call already had; see adopt).
        room = _room(body["room"]) if "room" in body else ""
        heard = room
        tour = _tour(body.get("tour")) if "tour" in body and not resume_from else None
        if tour is not None and self.store.get_meta("last_call_end") is not None:
            # The app asks per Mac (a new Mac, a reinstall or an update all look like a first call
            # there); the server knows whether this person has called before, and decides.
            tour = None
        if tour is not None and room:
            # A call about what was just said in the room: the first-call tour would talk over it.
            tour = None
        source = self.resumable(resume_from) if resume_from else None
        sdp = body["sdp"]
        # SDP is a wire format: its final CRLF is significant. Never strip it.
        if not relay and (not sdp.strip() or len(sdp.encode()) > MAX_SDP or not sdp.startswith("v=0")):
            raise ServiceError(400, "invalid SDP offer")
        if not ID_RE.fullmatch(request_id):
            raise ServiceError(400, "invalid Idempotency-Key")
        fingerprint = hashlib.sha256((sdp + "\0" + (resume_from or "") + ("\0tour" if tour is not None else "")
                                      + ("\0room\0" + room if room else "")).encode()).hexdigest()
        interaction_id = "vi_" + secrets.token_hex(16)
        outcome, replay = self.store.reserve_session(request_id, fingerprint, interaction_id)
        if outcome == "created" and self.view():
            # Profile switching: the call's work runs on the profile the app looks at.
            self.store.set_agent("interaction:" + interaction_id, self.view())
        if outcome == "created" and source is not None:
            # A resumed call is the same call: a model picked on it still decides its tasks (SPK-361).
            if (held := self.store.model_choice("interaction:" + source.interaction_id)) is not None:
                self.store.set_model_choice("interaction:" + interaction_id, held["model"], held["reasoning"],
                                            updated=held["updated"])
        if outcome == "conflict":
            raise ServiceError(409, "Idempotency-Key reused with a different SDP or room")
        if outcome == "pending":
            raise ServiceError(409, "identical session admission is still pending")
        if replay is not None:
            with self.lock:
                replayed = self.interactions.get(replay.get("interaction_id"))
            live = replayed is not None and replayed.end_reason != "client_gave_up"  # SPK-557: closed for good
            if not live:
                raise ServiceError(409, "session replay unavailable after server restart; create a new offer")
            return replay
        stages.mark("checks")
        s = self.settings.get()
        names = P.Names.from_settings(s)
        history: list[dict[str, str]] = []
        if source is not None:
            away: list[dict[str, Any]] = []
            history = self.pause_history(source)
            resume = P.resume_block(interaction_tasks(self.store, source, names.assistant_name), names)
            with source.lock:
                wake_lines = list(source.wake_lines) if source.wake_held else []
            if wake_lines:
                # Reopened from Standby to say something (SPK-729): say it first, not "wait for them".
                resume = P.wake_block(wake_lines, names) + "\n\n" + resume
            with source.lock:
                # A call started from listening mode keeps its room across Pause/Resume; one paused
                # for listening mode comes back with what was just heard added.
                room = _merge_rooms(source.room, heard) if heard else source.room
        else:
            away, resume = self.store.away(), ""
        stages.mark("context")
        # A new call (not a resume) picks up the workspace: earlier calls' tasks that are running,
        # waiting on the user or finished but not cleared stay on its board, and its voice knows them.
        donors = self.carry_donors() if source is None else []
        carried = self.carry_runs(donors)
        open_work = ""
        if source is None:
            earlier = self.open_work_tasks(carried, names.assistant_name)
            open_work = P.open_work_block(earlier, names)
            shown = {t.get("run_id") for t in earlier}
            away = [a for a in away if a.get("run_id") not in shown]
        stages.mark("carry")
        if room:
            logger.info("speakeasy: call has the room transcript from listening mode (%d words)", len(room.split()))
        provider = s["voice"]["provider"]
        # Codex carries the instructions as an initial item with a hard size cap (codex_transport
        # .initial_items): trim the optional blocks to fit there rather than cut the prompt's end.
        budget = CODEX_INSTRUCTION_CHARS if provider == "codex" else P.MAX_INSTRUCTION_CHARS
        instructions = self.instructions(away=away, resume=resume, tour=tour, room=room, open_work=open_work,
                                         max_chars=budget)
        seed = P.resume_input(history)
        stages.mark("instructions")
        voice = default_voice(s)
        transport = None
        try:
            if source is not None:
                with source.lock:
                    self._check_resume(source)
                    if source.resume_owner is not None:
                        raise ServiceError(409, "call resume already in progress", reason="resume_pending")
                    source.resume_owner = interaction_id
            if provider == "codex":
                transport = self._start_codex(sdp, instructions, seed, voice, s, stages=stages, device_id=device_id)
                live_id, answer = transport.thread_id, transport_answer(transport)
            elif provider == "grok":
                if not grok_beta_on(s):
                    raise ServiceError(409, GROK_BETA_OFF)
                token, base = self.grok_credential()
                if not token:
                    from .grok_live import SIGN_IN_HINT
                    raise ServiceError(409, SIGN_IN_HINT)
                from .grok_live import realtime_url
                # The voice socket opens in the worker; the app connects its relay to this call.
                transport = {"token": token, "url": realtime_url(base), "instructions": instructions,
                             "seed": seed, "voice": voice, "max_call_s": max_call_seconds(s)}
                live_id, answer = "grok_" + interaction_id[3:], "relay"
            else:
                key = self.openai_key()
                if not key:
                    raise ServiceError(409, f"voice.provider is openai but {OPENAI_KEY_NAME} is not set in this Hermes profile")
                from .openai_live import negotiate, start_session
                result = start_session(self._openai_negotiate or negotiate, key, instructions, voice, sdp, seed,
                                       standby_s=s["voice"].get("standby_seconds", 0))
                live_id = (result.get("session") or {}).get("id")
                answer = (result.get("transport") or {}).get("sdp")
        except ServiceError:
            self._release_resume(source, interaction_id, request_id, transport)
            stages.note("outcome", "failed")
            stages.log()
            raise
        except Exception as exc:
            self._release_resume(source, interaction_id, request_id, transport)
            stages.note("outcome", "failed")
            stages.log()
            from .codex_transport import CodexStartError
            if isinstance(exc, CodexStartError):
                logger.warning("speakeasy: voice start failed: %s", exc)
                raise ServiceError(502, str(exc), reason=getattr(exc, "reason", None)) from None
            logger.warning("speakeasy: voice start failed (%s)", type(exc).__name__)
            raise ServiceError(502, VOICE_START_FAILED) from None
        if not isinstance(live_id, str) or not live_id or not isinstance(answer, str) or not answer:
            self._release_resume(source, interaction_id, request_id, transport)
            raise ServiceError(502, "voice provider returned an invalid session response")
        wire: dict[str, Any] = {"type": "webrtc", "sdp": answer}
        if provider == "grok":
            from .grok_live import RELAY_FORMAT
            wire = {"type": "relay", "path": f"/voice/interactions/{interaction_id}/audio", "format": dict(RELAY_FORMAT)}
        client_result: dict[str, Any] = {
            "interaction_id": interaction_id, "session": {"id": live_id},
            "transport": wire, "voice_provider": provider,
        }
        if screen is None and source is not None:
            screen = source.attachments.declared  # a resume that doesn't say keeps the call's declaration
        interaction = Interaction(interaction_id=interaction_id, live_session_id=live_id, away=away,
                                  device_id=device_id, client=self.devices.client(device_id) if device_id else {},
                                  attachments=A.CallAttachments(screen),
                                  room=room if source is None else "", local=local)
        self.take_on(donors, carried, interaction)
        if source is not None:  # a resume: adopt moves the room text over from the paused call
            try:
                self.adopt(source, interaction, history)
            except ServiceError:
                self._release_resume(source, interaction_id, request_id, transport)
                raise
            client_result["resumed_from"] = source.interaction_id
            if heard:
                # Listening mode was just turned off mid-conversation: a new take-off, so the voice
                # may respond from the room once more if nothing is said.
                with interaction.lock:
                    interaction.room = room
                    interaction.room_nudged = False
        with self.lock:
            self.interactions[interaction_id] = interaction
        if source is not None:
            interaction.went_live = True  # SPK-581: a resume continues a live conversation
        self.note_call_event()
        self.store.complete_session(request_id, client_result)
        stages.mark("admit")
        worker = self._start_worker(interaction, provider, transport)
        worker.start()
        stages.mark("worker")
        if source is None:
            self._watch_unattended(interaction)
        # The chats a request could continue, read now instead of on the first hand-off (SPK-442).
        warm = getattr(worker, "warm_candidates", None)
        if callable(warm):
            warm()
        stages.note("provider", provider)
        stages.log()
        # Weather is the most common quick question: have the home forecast ready before it's asked.
        home = (s.get("fast_routing") or {}).get("home_place") or ""
        if home and s.get("fast_routing", {}).get("quick_answers", True):
            from . import weather
            threading.Thread(target=weather.warm, args=(home,), daemon=True, name="speakeasy-weather-warm").start()
        return client_result

    # -- Codex voice start: pre-warmed spare, one start per tap ------------------------------------
    def _new_codex_transport(self, key: Any) -> Any:
        """A new, unprepared Codex transport for *key* (the spare's key: binary path + sign-in epoch)."""
        if self._codex_factory is not None:
            return self._codex_factory()
        from .codex_transport import CodexTransport
        return CodexTransport(Path(key[0]), self.dir / "codex", max_call_seconds(self.settings.get()))

    def _codex_key(self, binary: Any) -> Any:
        if self._codex_factory is not None:
            return ("factory", 0)
        from .codex_transport import signin_epoch
        return (str(binary), signin_epoch(binary))

    def _codex_binary(self) -> Any:
        if self._codex_factory is not None:
            return None
        # The copy signed in with ChatGPT, wherever it is on the machine (codex_discovery).
        binary = self.codex_discovery()["binary"]
        if binary is None:
            raise ServiceError(409, "Codex not found: install the ChatGPT desktop app (it includes Codex) or the Codex CLI, then run `hermes voice setup`")
        return binary

    def warm_codex(self, wait: bool = False) -> None:
        """Have the Codex spare ready (at start, and after each call takes it). Codex voice only."""
        if self.codex_spare is None or self._stop.is_set():
            return
        try:
            if self.settings.get()["voice"]["provider"] != "codex":
                return
            self.codex_spare.warm(self._codex_key(self._codex_binary()), wait=wait)
        except Exception as exc:
            logger.info("speakeasy: codex warm-up skipped (%s)", type(exc).__name__)

    def _prepared_codex(self, s: dict[str, Any], stages: Any) -> tuple[Any, bool]:
        """(a transport with its thread ready, whether it was the spare)."""
        binary = self._codex_binary()
        if stages is not None:
            stages.mark("discover")
        key = self._codex_key(binary)
        transport = self.codex_spare.take(key) if self.codex_spare is not None else None
        spare = transport is not None
        if transport is None:
            transport = self._new_codex_transport(key)
        transport.max_call_s = max_call_seconds(s)
        if hasattr(transport, "prepare"):
            transport.prepare()
        if self.codex_spare is not None:
            self.codex_spare.warm(key)  # the next tap's spare, in the background
        if stages is not None:
            stages.note("spare", "hit" if spare else "miss")
            # Why a miss missed (none / warming / failed:TimeoutError / too-old …) and a hit's age:
            # a slow connect explains itself in the one line.
            for name, value in ((getattr(self.codex_spare, "last_take", None) or {}) if self.codex_spare else {}).items():
                stages.note("spare." + name, value)
            stages.mark("prepare")
            stages.add(getattr(transport, "timings", None) if not spare else None, prefix="voice.")
        return transport, spare

    def _start_codex(self, sdp: str, instructions: str, seed: list, voice: str, s: dict[str, Any],
                     stages: Any = None, device_id: str = "") -> Any:
        """Start Codex voice for this tap. A retry from the same device while an earlier start is
        still preparing takes that start over (DeviceConnects): one Codex start per tap."""
        token, earlier = self.connects.begin(device_id)
        pending = None
        if earlier is not None:
            earlier.ready.wait(60)
            if earlier.transport is not None and earlier.error is None:
                pending = earlier
                logger.info("speakeasy: a retried connect took over the start already under way")
                if stages is not None:
                    stages.note("attached", "retry")
                    stages.mark("attach")
        spare = False
        if pending is None:
            pending = self.connects.track(device_id, token)
            try:
                pending.transport, spare = self._prepared_codex(s, stages)
            except BaseException as exc:
                pending.error = exc
                raise
            finally:
                pending.ready.set()
        if not self.connects.claim_voice(device_id, pending, token):
            # A retry from this device took the prepared transport; it starts the voice, not us.
            if stages is not None:
                stages.note("superseded", "retry")
            raise ServiceError(409, "a newer connect from this device took over this one")
        transport = pending.transport
        try:
            transport._answer = transport.start(sdp, instructions, seed, voice)
        except Exception as exc:
            from .codex_transport import CodexStartError
            known = isinstance(exc, CodexStartError) and getattr(exc, "reason", None)
            if not spare or known:
                raise
            # A spare that went bad while it waited (not a sign-in or plan problem): start cold once.
            logger.info("speakeasy: the codex spare failed to start (%s); starting fresh", type(exc).__name__)
            try:
                transport.stop()
            except Exception:
                pass
            transport, _ = self._prepared_codex_cold(s)
            transport._answer = transport.start(sdp, instructions, seed, voice)
        if stages is not None:
            stages.mark("voice")
            stages.add({"realtime": (getattr(transport, "timings", None) or {}).get("realtime")}, prefix="voice.")
        if not self.connects.is_latest(device_id, token):
            # The phone retried while this voice was starting: the retry runs its own, so this one
            # (answering an offer the phone already dropped) closes instead of running beside it.
            try:
                transport.stop()
            except Exception:
                pass
            if stages is not None:
                stages.note("superseded", "retry")
            raise ServiceError(409, "a newer connect from this device took over this one")
        return transport

    def _prepared_codex_cold(self, s: dict[str, Any]) -> tuple[Any, bool]:
        transport = self._new_codex_transport(self._codex_key(self._codex_binary()))
        transport.max_call_s = max_call_seconds(s)
        if hasattr(transport, "prepare"):
            transport.prepare()
        return transport, False

    def _start_worker(self, interaction: Interaction, provider: str, transport: Any) -> SidebandWorker:
        if provider == "codex":
            from .codex_transport import CodexSidebandWorker
            return CodexSidebandWorker(self.rt, interaction, transport)
        if provider == "grok":
            from .grok_live import GrokRelayWorker
            return GrokRelayWorker(self.rt, interaction, connector=self._grok_connect, **transport)
        if self._openai_worker is not None:
            return self._openai_worker(self.rt, interaction)
        from .openai_live import OpenAISidebandWorker
        return OpenAISidebandWorker(self.rt, interaction, self.openai_key)

    def grok_credential(self) -> tuple[str, str]:
        """(token, base_url) for xAI realtime; read per call, never stored or returned."""
        if self._grok_credential is not None:
            return self._grok_credential()
        from .grok_live import resolve_credential
        return resolve_credential(self.home)

    def grok_state(self) -> tuple[bool, bool, str]:
        """(signed in to xAI, XAI_API_KEY set, message) for status and onboarding. No network."""
        if self._grok_signin is not None:
            return self._grok_signin()
        from .grok_live import signin_state
        return signin_state(self.home)

    def relay_worker(self, interaction_id: str) -> Any:
        """The call's relay-owning worker, for the app's audio relay connection."""
        interaction = self.interaction(interaction_id)
        worker = interaction.worker
        if worker is None or not hasattr(worker, "serve_client"):
            raise ServiceError(409, "this call has no audio relay")
        if interaction.call_closed:
            raise ServiceError(409, "call ended")
        return worker

    def finish_transport(self, interaction_id: str, *, hangup: bool = False) -> dict[str, Any]:
        """End: close the provider session once the client saw it close (Codex needs an explicit stop)."""
        interaction = self.interaction(interaction_id)
        worker = interaction.worker
        with interaction.lock:
            # Codex also closes its transport for Pause. Only explicit End retires a paused call.
            if hangup or not interaction.paused:
                interaction.hangup_requested = True
                interaction.resume_owner = None
                if interaction.paused:
                    interaction.paused = False
                    interaction.pause_reason = None
                    interaction.room = ""
                    interaction.end_reason = "user"
            if interaction.finalization == "confirmed":
                return {"finalization": "confirmed"}
            held = interaction.drop_held and interaction.successor is None
        if held and hasattr(worker, "finish_held"):
            # End pressed while a provider drop waits for the app to reconnect: the user ended it.
            worker.finish_held("user", "confirmed")
            return {"finalization": interaction.finalization}
        if hasattr(worker, "end_call"):  # relayed call (Grok): the plugin owns the voice socket
            worker.end_call("ended")
            for _ in range(40):
                with interaction.lock:
                    if interaction.finalization == "confirmed":
                        return {"finalization": "confirmed"}
                time.sleep(.05)
            return {"finalization": interaction.finalization}
        transport = getattr(worker, "transport", None)
        if transport is None:
            return {"finalization": interaction.finalization}
        if transport.thread_id != interaction.live_session_id:
            raise ServiceError(409, "voice session mismatch")
        try:
            transport.request("thread/realtime/stop", {"threadId": transport.thread_id}, timeout=4)
        except (RuntimeError, TimeoutError, OSError):
            raise ServiceError(502, "voice stop unconfirmed") from None
        for _ in range(20):
            with interaction.lock:
                if interaction.finalization != "open":
                    return {"finalization": interaction.finalization}
            time.sleep(.1)
        return {"finalization": "pending"}

    # -- pause / resume / idle ---------------------------------------------------------------
    def pause(self, interaction_id: str, *, stop_transport: bool = False,
              idle_minutes: int | None = None, limit: bool = False) -> dict[str, Any]:
        """Pause closes the paid voice session but keeps the call's transcript and tasks.
        ``idle_minutes``: paused for that long a quiet spell (the idle check), not by the user.
        ``limit``: paused at the call's length cap (voice.max_call_minutes), not by the user."""
        interaction = self.interaction(interaction_id)
        reason = "cap" if limit else "idle" if idle_minutes else "user"
        with interaction.lock:
            if interaction.hangup_requested:
                raise ServiceError(409, "call was ended", reason="ended")
            if interaction.successor is not None:
                raise ServiceError(409, "call was already resumed")
            # One pause per call (a CAS from not-paused): a repeat (the app retrying, the idle check
            # and the cap racing) answers the same without another expiry timer, transport stop or
            # end_shared. The first reason is the one the call keeps.
            if interaction.paused:
                return self._pause_reply(interaction)
            already_closed = interaction.call_closed
            interaction.paused = True
            interaction.pause_reason = reason
            interaction.paused_at = time.time()
            interaction.idle_paused_minutes = idle_minutes if reason == "idle" else None
            interaction.limit_paused = reason == "cap"
        worker = interaction.worker
        if already_closed and worker is not None:
            with interaction.lock:
                if not interaction.history:
                    interaction.history = worker.turns()[-400:]
        # A relayed call (Grok) has no app-side voice session to close: the plugin closes it.
        if (stop_transport or hasattr(worker, "serve_client")) and worker is not None:
            try:
                worker.stop_transport()
            except Exception:
                pass
        # Captures and uploads stop with the pause; the app re-sends its pending things on resume.
        end_shared(self.rt, interaction, "paused")
        self.rt.timers.later(PAUSE_NOTICE_AFTER_S, self.pause_expired, interaction)
        publish_state(self.store, interaction, self.settings.get()["assistant_name"])
        return self._pause_reply(interaction)

    @staticmethod
    def _pause_reply(interaction: Interaction) -> dict[str, Any]:
        return {"interaction_id": interaction.interaction_id, "paused": True,
                "pause_reason": interaction.pause_reason or "user",
                **({"idle_paused_minutes": interaction.idle_paused_minutes}
                   if interaction.idle_paused_minutes else {}),
                **({"limit_paused": True} if interaction.limit_paused else {})}

    def abandon(self, interaction_id: str) -> dict[str, Any]:
        """The app gave up on this call before it went live (its connect watchdog is retrying with a
        new session): stop the voice session the plugin holds for it, so it isn't left open (and
        billed) beside the new one. A call that already went live is not abandoned (use end)."""
        interaction = self.interaction(interaction_id)
        with interaction.lock:
            if interaction.call_state not in (CallState.CONNECTING, CallState.LIVE) or interaction.paused:
                return {"interaction_id": interaction_id, "abandoned": interaction.abandoned}
            interaction.abandoned = True
        self.note_call_event()   # F4: the app's retry is seconds away; the plugin must still be warm
        worker = interaction.worker
        try:
            if hasattr(worker, "end_call"):
                worker.end_call("abandoned")
            elif worker is not None:
                worker.stop_transport()
        except Exception as exc:
            logger.info("speakeasy: closing an abandoned call's session failed: %s", type(exc).__name__)
        logger.info("speakeasy: the app abandoned a call that never went live; its session was closed")
        return {"interaction_id": interaction_id, "abandoned": True}

    def client_gave_up(self, interaction_id: str) -> bool:
        """SPK-557: the app hung up on POST /voice/sessions before it got the reply (a slow connect
        outlasted its request timeout), so nobody will join this call. Close its voice session now
        and end it as ``client_gave_up``: never held, dropped or resumed as a provider drop, and the
        call watch doesn't count it as one. False when there was nothing to cancel."""
        with self.lock:
            interaction = self.interactions.get(interaction_id)
        if interaction is None:
            return False
        with interaction.lock:
            if (interaction.call_state not in (CallState.CONNECTING, CallState.LIVE) or interaction.paused
                    or interaction.drop_held or interaction.end_reason or interaction.runs):
                return False  # already over, or someone is clearly on it
            interaction.abandoned = True
            interaction.end_reason = "client_gave_up"
        self.note_call_event()   # the app's retry is seconds away; the plugin must still be warm
        self._close_unjoined(interaction, "gave-up")
        with interaction.lock:
            if interaction.finalization == "open":
                interaction.finalization = "incomplete"
            interaction.status = "closed"
        logger.info("speakeasy: call.client_gave_up id=%s: the app hung up before the session reply; "
                    "its voice session was closed", interaction_id)
        return True

    @staticmethod
    def _close_unjoined(interaction: Interaction, what: str) -> None:
        """Stop the voice session of a call nobody joined and log its one call.end line."""
        worker = interaction.worker
        try:
            if hasattr(worker, "end_call"):
                worker.end_call("abandoned")
            elif worker is not None:
                worker.stop_transport()
        except Exception as exc:
            logger.info("speakeasy: closing a %s call's session failed: %s", what, type(exc).__name__)
        try:
            if worker is not None:
                worker.call_closed()  # once per call: logs call.end with the call's end_reason
        except Exception as exc:
            logger.info("speakeasy: closing a %s call failed: %s", what, type(exc).__name__)

    # -- SPK-581: calls that never went live -------------------------------------------------------
    def client_seen(self, interaction_id: str) -> None:
        """The app asked something about this call (any /voice/interactions/{id} request)."""
        with self.lock:
            interaction = self.interactions.get(interaction_id)
        if interaction is not None:
            interaction.client_seen_at = time.monotonic()

    @staticmethod
    def stream_attached(interaction: Interaction, delta: int) -> None:
        """A call's event stream opened (+1) or closed (-1): the app is attached while one is open."""
        with interaction.lock:
            interaction.stream_listeners = max(0, interaction.stream_listeners + delta)
            interaction.client_seen_at = time.monotonic()

    def call_live(self, interaction_id: str) -> dict[str, Any]:
        """``POST /voice/interactions/{id}/live``: the app's audio is up (its call went live)."""
        interaction = self.interaction(interaction_id)
        worker = interaction.worker
        if worker is not None and hasattr(worker, "mark_live"):
            worker.mark_live("app")
        else:
            with interaction.lock:
                interaction.went_live = True
        return {"interaction_id": interaction_id, "live": True}

    def _watch_unattended(self, interaction: Interaction) -> None:
        """Until the call goes live, check every UNATTENDED_CHECK_S that someone is attached to it.
        A never-live call with no event stream open and no request from the app for
        calls.UNATTENDED_S (the app was killed, or went away mid-connect) is closed with its voice
        session as ``unattended``, so no realtime voice runs, and bills, for a call nobody is on."""
        from . import calls as calls_mod

        def check() -> None:
            if self._stop.is_set():
                return
            with interaction.lock:
                open_call = (not interaction.went_live and interaction.finalization == "open"
                             and not interaction.paused and not interaction.drop_held
                             and interaction.successor is None and not interaction.call_closed
                             and not interaction.abandoned and interaction.end_reason is None)
                if not open_call:
                    return
                idle = time.monotonic() - interaction.client_seen_at
                attached = interaction.stream_listeners > 0
                reap = not attached and idle >= calls_mod.UNATTENDED_S and not interaction.runs
                if reap:
                    interaction.abandoned = True
                    interaction.end_reason = "unattended"
                    interaction.error = CONNECT_FAILED  # before the transport stops: an app that comes back reads it
            if not reap:
                self.rt.timers.later(UNATTENDED_CHECK_S, check)
                return
            self.note_call_event()
            self._close_unjoined(interaction, "unattended")
            with interaction.lock:
                if interaction.finalization == "open":
                    interaction.finalization = "incomplete"
                interaction.status = "error"
            worker = interaction.worker
            if worker is not None and hasattr(worker, "publish"):
                try:
                    worker.publish()  # an app that comes back sees "Couldn't connect"
                except Exception as exc:
                    logger.info("speakeasy: publishing an unattended call's end failed: %s", type(exc).__name__)
            logger.warning("speakeasy: call.unattended id=%s: nobody was attached to a call that never went "
                           "live for %.0f s; its voice session was closed", interaction.interaction_id, idle)

        self.rt.timers.later(UNATTENDED_CHECK_S, check)

    def pause_expired(self, interaction: Interaction) -> None:
        with interaction.lock:
            if interaction.successor is not None or not interaction.paused or interaction.pause_bookkept:
                return
            interaction.pause_bookkept = True
            # Paused this long is bookkept as ended: listening mode's room text goes with it.
            interaction.room = ""
        worker = interaction.worker
        try:
            self.store.mark_call_ended()
            if worker is not None:
                with interaction.lock:
                    interaction.end_reason = interaction.end_reason or "expired"
                if hasattr(worker, "log_end"):
                    worker.log_end()
                worker.still_working_notices()
        except Exception as exc:
            logger.warning("speakeasy: pause-expiry bookkeeping failed: %s", type(exc).__name__)

    def _release_resume(self, source, owner, request_id, transport):
        ended = False
        if source is not None:
            with source.lock:
                if source.resume_owner == owner:
                    source.resume_owner = None
                ended = source.hangup_requested
        self.store.fail_session(request_id)
        if transport is not None and hasattr(transport, "stop"):
            transport.stop()
        if ended:
            raise ServiceError(409, "call was ended", reason="ended")

    @staticmethod
    def _check_resume(source: Interaction) -> None:
        # Caller holds source.lock. Check both before starting a provider and at the commit point.
        if source.hangup_requested or (not source.paused and source.end_reason == "user"):
            raise ServiceError(409, "call was ended", reason="ended")
        if source.successor is not None:
            raise ServiceError(409, "call was already resumed")
        if source.abandoned or (not source.paused and source.finalization != "open"):
            raise ServiceError(409, "call is not paused")

    def resumable(self, interaction_id: str) -> Interaction:
        """The call a resume continues: a paused one, or one whose connection dropped (the app
        reconnects with resume_from; nobody pressed pause, so the same conversation must go on)."""
        source = self.interaction(interaction_id)
        live_drop = False
        with source.lock:
            self._check_resume(source)
            if not source.paused:
                if source.abandoned or source.carried_by is not None:
                    raise ServiceError(409, "call is not paused")
                if source.call_closed:
                    # Dropped: the transport closed by itself (an End confirms finalization). Held
                    # as long as a paused call is.
                    dropped = source.finalization == "open" and (
                        source.ended_at is None or time.time() - source.ended_at < PAUSE_NOTICE_AFTER_S)
                    if not dropped:
                        raise ServiceError(409, "call is not paused")
                else:
                    # The app saw the drop before the plugin did (it reconnects after a second): the
                    # old leg is paused here first, so two voice sessions never run for one call.
                    live_drop = True
        if live_drop:
            self.pause(interaction_id, stop_transport=True)
        return source

    def pause_history(self, source: Interaction) -> list[dict[str, str]]:
        with source.lock:
            closed, history = source.call_closed, list(source.history)
        worker = source.worker
        if not closed and worker is not None:
            history = history + worker.turns()
        return history[-400:]

    def adopt(self, source: Interaction, interaction: Interaction, history: list[dict[str, str]]) -> None:
        with source.lock:
            self._check_resume(source)
            if source.resume_owner != interaction.interaction_id:
                raise ServiceError(409, "stale resume", reason="ended")
            source.resume_owner = None
            source.paused = False
            source.pause_reason = None
            # A held drop (call_drop) resumed by the app: the same call goes on in a new voice session.
            drop_held, source.drop_held = source.drop_held, False
            # A Standby wake (SPK-729) reconnects through the same hold but isn't a drop: it never
            # uses up one of the call's automatic reconnects.
            woke, source.wake_held = source.wake_held, False
            interaction.wake_say = source.wake_say
            interaction.wake_sender = source.wake_sender
            interaction.inherited_voice_ids.update(run.say_id for run in source.runs.values())
            interaction.resumed_from = source.interaction_id
            interaction.wake_say.extend(source.wake_lines)
            source.wake_lines.clear()
            dropped_at, drop_count = source.dropped_at, source.drop_count
            interaction.runs.update(source.runs)
            # Listening mode's room text moves to the resumed call; the paused one no longer holds it.
            room, source.room = source.room, ""
            room_nudged = source.room_nudged
            interaction.carried_keys |= source.carried_keys
            interaction.room = room
            interaction.room_nudged = room_nudged
            interaction.history = history
            interaction.revision = source.revision
            interaction.latest_delegation_id = source.latest_delegation_id
            interaction.drop_count = drop_count + (1 if drop_held and not woke else 0)
            # Publish only after the existing resume state is ready under the same lock.
            source.successor = interaction
        if drop_held and woke:
            logger.info("speakeasy: call.standby_wake id=%s resumed=true gap_ms=%d as=%s", source.interaction_id,
                        int((time.time() - (dropped_at or time.time())) * 1000), interaction.interaction_id)
        elif drop_held:
            gap = int((time.time() - (dropped_at or time.time())) * 1000)
            logger.info("speakeasy: call.drop id=%s reason=provider resumed=true gap_ms=%d as=%s resumes=%d",
                        source.interaction_id, gap, interaction.interaction_id, interaction.drop_count)

    # -- the workspace across calls --------------------------------------------------------------
    def carry_donors(self) -> list[Interaction]:
        """Ended or paused calls whose tasks no later call holds yet (oldest first)."""
        with self.lock:
            live = list(self.interactions.values())
        out = []
        for interaction in live:
            with interaction.lock:
                closed = interaction.call_closed or interaction.paused
                free = interaction.successor is None and interaction.carried_by is None
            if closed and free:
                out.append(interaction)
        return out

    def carry_runs(self, donors: list[Interaction]) -> dict[str, BackendRun]:
        """The donors' tasks that stay on the board: running, waiting on the user, or finished but
        not cleared (never a rejected one, nor one that settled before carrying existed)."""
        runs: dict[str, BackendRun] = {}
        for donor in donors:
            with donor.lock:
                runs.update((t, r) for t, r in donor.runs.items() if r.status != "rejected")
        keep = {key for key, _ in self.store.board_carry_keys(set(), limit=MAX_BOARD * 4)}
        picked = {t: r for t, r in runs.items() if r.idem_key in keep or r.status in ACTIVE_RUN_STATES}
        return dict(list(picked.items())[-MAX_BOARD:])

    def open_work_tasks(self, carried: dict[str, BackendRun], assistant_name: str) -> list[dict[str, Any]]:
        """Work rows (with task_id) of the earlier calls' tasks a new call starts with."""
        keys = {r.idem_key for r in carried.values()}
        rows = []
        for task_id, run in carried.items():
            work = self.store.work(idem_key=run.idem_key, assistant_name=assistant_name)
            if work is not None and not work.get("dismissed"):
                rows.append(dict(work, task_id=task_id))
        # Ones no call in memory holds (after a restart) are on the board too.
        rows += self.store.board_carry(keys | set(carried), MAX_BOARD)
        return rows[-MAX_BOARD:]

    def take_on(self, donors: list[Interaction], carried: dict[str, BackendRun], interaction: Interaction) -> None:
        """The new call holds the donors' open tasks: their results, approvals and follow-ups go to
        it (Interaction.head), and the router sees them as this call's open tasks."""
        if not carried:
            return
        for donor in donors:
            with donor.lock:
                if donor.successor is None and donor.carried_by is None:
                    donor.carried_by = interaction
        with interaction.lock:
            interaction.runs.update(carried)
            interaction.carried_keys |= {r.idem_key for r in carried.values()}
        logger.info("speakeasy: new call took on %d task(s) from earlier calls", len(carried))

    def idle_check(self, now: float | None = None) -> list[str]:
        """Auto-pause connected calls idle longer than idle_pause_minutes (0 = off)."""
        minutes = self.settings.get()["idle_pause_minutes"]
        if not minutes:
            return []
        now = time.monotonic() if now is None else now
        with self.lock:
            live = list(self.interactions.values())
        paused = []
        for interaction in live:
            worker = interaction.worker
            with interaction.lock:
                quiet = now - interaction.last_activity
                eligible = (worker is not None and interaction.call_state in (CallState.CONNECTING, CallState.LIVE)
                            and quiet > minutes * 60)
            # A task that may still be running is the call waiting on an answer, not a quiet call: it
            # stays up so the answer is spoken when it lands (up to IDLE_WORK_STRETCH x the idle
            # setting). Judged on the reconciled run state: a run whose stream dropped may still be
            # working; a stuck in-memory admission is not.
            if eligible and quiet <= minutes * 60 * IDLE_WORK_STRETCH and call_work_running(self.store, interaction):
                continue
            if not eligible or not worker.call_connected():
                continue
            try:
                self.pause(interaction.interaction_id, stop_transport=True, idle_minutes=minutes)
                paused.append(interaction.interaction_id)
            except ServiceError:
                continue
        return paused

    def _idle_loop(self) -> None:
        ticks = 0
        try:
            self.resume_open_work()  # running and held tasks from before a reload carry on (SPK-270/296)
        except Exception as exc:
            logger.warning("speakeasy: picking up open work failed: %s", type(exc).__name__)
        self.settle_stuck_tasks(startup=True)  # nothing else is followed yet: every other open row is from before
        self._drain_quietly()  # held messages from before a reload
        self._check_image_support_soon()
        self.prune_shared()
        next_image_check = time.monotonic() + IMAGE_SUPPORT_EVERY_S
        while not self._stop.wait(IDLE_CHECK_S):
            try:
                self.idle_check()
            except Exception as exc:
                logger.warning("speakeasy: idle check failed: %s", type(exc).__name__)
            ticks += 1
            self._drain_quietly()  # held messages whose task settled while nothing was listening
            self.sweep_questions(force=True)  # questions that closed by themselves (moved on, a day old)
            if ticks % 4 == 0:  # about once a minute
                self.settle_stuck_tasks()
                self.expire_staged()
            if ticks % TITLE_SWEEP_TICKS == 1:  # shortly after start, then about every ten minutes
                self._sweep_titles_soon()
            if time.monotonic() >= next_image_check:  # about once an hour
                self._check_image_support_soon()
                self.prune_shared()
                next_image_check = time.monotonic() + IMAGE_SUPPORT_EVERY_S

    def _sweep_titles_soon(self) -> None:
        """Rename finished tasks still under a stand-in label (the titler failed or never ran) on
        their own thread: each name is a model call. One sweep at a time."""
        running = getattr(self, "_title_sweep", None)
        if running is not None and running.is_alive():
            return
        self._title_sweep = threading.Thread(target=self.sweep_titles, name="speakeasy-title-sweep", daemon=True)
        self._title_sweep.start()

    def sweep_titles(self, limit: int = TITLE_SWEEP_BATCH) -> int:
        """Give stand-in-named finished tasks a real name, with the task each one really answers or
        joined as context (a "Fix and ship" is named for what it ships), by the same rule as a live
        call: never the task that merely ran before it, never a chat thread's name; with none, from
        its own words. A task the titler can't name is not retried this run. Returns how many were
        renamed."""
        from . import router
        from .text import drop_names, title_input
        settings = self.settings.get()
        user, assistant = settings.get("user_name") or "", settings.get("assistant_name") or ""
        tried = self.__dict__.setdefault("_title_tried", set())
        titler = getattr(self.rt, "title_call", None) or router.smart_title
        renamed = attempts = 0
        for task in self.store.stand_in_titles(limit=200):
            if attempts >= limit or self._stop.is_set():
                break  # a bounded batch per sweep; the rest wait for the next one
            key = self.store.key_for_task(task["task_id"])
            if not key or key in tried:
                continue
            tried.add(key)
            attempts += 1
            parent, parent_request = self.store.title_context(key)
            try:
                title = drop_names(titler(title_input(task["request"], parent=parent, parent_request=parent_request,
                                                      names=(user, assistant), asked=self.store.asked_text(key))),
                                   user, assistant)
            except Exception as exc:
                logger.info("speakeasy: title sweep skipped a task (%s)", type(exc).__name__)
                title = None
            if title and self.store.rename_stand_in(key, title):
                renamed += 1
        if renamed:
            logger.info("speakeasy: renamed %d stand-in task titles", renamed)
        return renamed

    def _check_image_support_soon(self) -> None:
        """Run the image support check on its own thread: it can wait tens of seconds on the network
        (offline models.dev lookups), which must not hold up auto-pause. One check at a time."""
        running = getattr(self, "_image_check", None)
        if running is not None and running.is_alive():
            return
        self._image_check = threading.Thread(target=self.refresh_image_support, name="speakeasy-image-check",
                                             daemon=True)
        self._image_check.start()

    def refresh_image_support(self) -> None:
        """Check again whether Hermes reads images; status reports the cached answer. Runs on the
        idle loop (at startup, then hourly), never on a request: the check can wait on the network."""
        refresh = getattr(self.agent, "refresh_image_support", None)
        if refresh is None:
            return
        before = dict(getattr(self.agent, "image_support", None) or {})
        try:
            support = refresh()
        except Exception as exc:
            logger.warning("speakeasy: image support check failed: %s", type(exc).__name__)
            return
        if support != before:
            logger.info("speakeasy: Hermes images: %s, vision: %s", support.get("images"), support.get("vision"))

    def settle_stuck_tasks(self, startup: bool = False) -> list[tuple[str, str]]:
        from .calls import LIVE_THREAD_WAITS
        from .recovery import sweep, sweep_orphans
        settled: list[tuple[str, str]] = []
        try:
            settled += sweep_orphans(self.store, self.hermes, self.followed_run_keys() | set(LIVE_THREAD_WAITS),
                                     self.image_roots, started_at=self._started_at if startup else None)
        except Exception as exc:
            logger.warning("speakeasy: open-task sweep failed: %s", type(exc).__name__)
        try:
            settled += self.settle_lost_results()
        except Exception as exc:
            logger.warning("speakeasy: finished-run check failed: %s", type(exc).__name__)
        try:
            settled += sweep(self.store, self.home / "state.db", self.image_roots, LIVE_THREAD_WAITS,
                             hermes=self.hermes)
        except Exception as exc:
            logger.warning("speakeasy: stuck-task sweep failed: %s", type(exc).__name__)
        if settled:
            self.publish_all()
        return settled

    def _followed_runs(self) -> dict[str, tuple[Any, Any]]:
        """Every open run this process follows: task key -> (its worker or None, its in-memory run)."""
        with self.lock:
            live = list(self.interactions.values())
        pairs = [(i.worker, i) for i in live]
        text = self._text_worker
        if text is not None:
            pairs.append((text, text.interaction))
        out: dict[str, tuple[Any, Any]] = {}
        for worker, interaction in pairs:
            with interaction.lock:
                for run in interaction.runs.values():
                    if run.status in RS.OPEN and run.idem_key not in out:
                        out[run.idem_key] = (worker, run)
        return out

    def settle_lost_results(self) -> list[tuple[str, str]]:
        """Runs this process follows whose answer Hermes has had for a while but whose follower never
        recorded it (SPK-308: the event handling backed up or stalled, and the job read "working"
        long after it was done). Each one is handed to its worker's normal settle path (the answer,
        its push, notices and the voice's note, exactly as its own final event would have), and
        settled straight from Hermes' record when that worker can't do it promptly. Logged with the
        run id, so a follower that loses a result is visible in errors.log."""
        from . import recovery
        followed = self._followed_runs()
        seen = self.__dict__.setdefault("_lost_result_seen", {})
        done, forgotten = recovery.finished_followed(
            self.store, self.hermes, {k: str(b.run_id or "") for k, (_, b) in followed.items()}, seen)
        settled: list[tuple[str, str]] = []
        for key, final, reply in done:
            worker, backend = followed[key]
            stored = self.store.run_status(key)
            if stored not in RS.OPEN:
                continue
            logger.warning("speakeasy: Hermes run %s ended (%s) but its result was never recorded; settling it now",
                           backend.run_id, final)
            event: dict[str, Any] = {"event": f"run.{final}"}
            for field in ("output", "error", "pending_steer", "interrupted"):
                if field in reply:
                    event[field] = reply[field]
            future = None
            if worker is not None:
                try:
                    future = CALLS.on_loop_soon(worker.handle_hermes_event(backend, event), getattr(worker, "loop", None))
                except Exception:
                    future = None
            deadline = time.monotonic() + LOST_RESULT_HANDOFF_S
            while future is not None and time.monotonic() < deadline and self.store.run_status(key) in RS.OPEN:
                time.sleep(0.05)
            if self.store.run_status(key) in RS.OPEN:
                if future is not None:
                    future.cancel()
                    logger.warning("speakeasy: the task's own worker could not settle run %s; settled from Hermes' record",
                                   backend.run_id)
                with_status = self.store.run_status(key)
                if with_status in RS.OPEN:
                    recovery.settle_from_hermes(self.store, key, with_status, final, reply, self.image_roots,
                                                mirror=backend)
            if self.store.run_status(key) == final:
                seen.pop(key, None)
                settled.append((key, final))
        for key in forgotten:
            worker, backend = followed[key]
            stored = self.store.run_status(key)
            if stored in RS.OPEN and stored != "ambiguous" and self.store.transition(
                    key, "ambiguous", expect={stored}, mirror=backend):
                logger.warning("speakeasy: Hermes no longer knows run %s, which was still being followed; "
                               "it will be settled from its session", backend.run_id)
                settled.append((key, "ambiguous"))
        return settled

    def followed_run_keys(self) -> set[str]:
        """Tasks this process is following right now (their in-memory run is still open)."""
        with self.lock:
            live = list(self.interactions.values())
        text = self._text_worker
        if text is not None:
            live.append(text.interaction)
        keys: set[str] = set()
        for interaction in live:
            with interaction.lock:
                keys |= {r.idem_key for r in interaction.runs.values() if r.status in RS.OPEN}
        return keys

    # -- lookups -------------------------------------------------------------------------------
    def interaction(self, interaction_id: str) -> Interaction:
        if not ID_RE.fullmatch(interaction_id or ""):
            raise ServiceError(404, "interaction not found")
        with self.lock:
            value = self.interactions.get(interaction_id)
        if not value:
            raise ServiceError(404, "interaction not found")
        return value

    @staticmethod
    def _run(interaction: Interaction, run_id: str) -> Any:
        for backend in interaction.runs.values():
            if backend.run_id == run_id:
                return backend
        backend = interaction.runs.get(run_id)
        if backend is not None and backend.run_id:
            return backend
        raise ServiceError(409, "run does not belong to this interaction")

    @staticmethod
    def _live_summary_call(messages: list[dict[str, str]]) -> str | None:
        from .router import aux_call
        return aux_call(messages, 8.0, 120)

    _side_model_seen: tuple[float, bool] = (0.0, False)

    def _side_model_on(self) -> bool:
        """router.side_model_picked, read from the user's config at most once a minute."""
        at, on = self._side_model_seen
        now = time.monotonic()
        if now - at >= 60.0 or not at:
            from .router import side_model_picked
            on = side_model_picked()
            self._side_model_seen = (now, on)
        return on

    def publish_all(self, key: str | None = None) -> None:
        events = getattr(self, "history_events", None)
        if events is not None and key:
            events.publish("session_updated", {"session_id": self.store.session_for(key)})
        with self.lock:
            live = list(self.interactions.values())
        name = self.settings.get()["assistant_name"]
        for interaction in live:
            with interaction.lock:
                touched = key is None or any(r.idem_key == key for r in interaction.runs.values())
            if touched:
                publish_state(self.store, interaction, name)

    def interaction_for_key(self, key: str) -> Interaction | None:
        with self.lock:
            live = list(self.interactions.values())
        for interaction in live:
            with interaction.lock:
                if any(r.idem_key == key for r in interaction.runs.values()):
                    return interaction.head()
        return None

    # -- task controls -------------------------------------------------------------------------
    def early_request(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Words the app heard (and transcribed on the device) while the call was connecting.
        Waits briefly for the call's event channel, then hands them over as the first request."""
        text = body.get("text") if isinstance(body, dict) else None
        if set(body or {}) != {"text"} or not isinstance(text, str) or len(text) > 4000:
            raise ServiceError(400, "body must contain only text")
        interaction = self.interaction(interaction_id)
        deadline = time.monotonic() + EARLY_CONNECT_WAIT_S
        worker = interaction.worker
        while time.monotonic() < deadline:
            worker = interaction.worker
            if worker is not None and worker.loop is not None and worker.call_connected():
                break
            time.sleep(0.1)
        else:
            raise ServiceError(409, "the call isn't connected")
        future = asyncio.run_coroutine_threadsafe(worker.early_request(text), worker.loop)
        task_id = future.result(10)
        return {"interaction_id": interaction_id, "task_id": task_id}

    def answer(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """A tap on a question card's option (or a typed answer): back to that task as a follow-up."""
        if not isinstance(body, dict) or set(body) != {"task_id", "text"}:
            raise ServiceError(400, "body must contain only task_id and text")
        task_id, text = body["task_id"], body["text"]
        if not isinstance(task_id, str) or not isinstance(text, str) or not text.strip() or len(text) > 400:
            raise ServiceError(400, "task_id and text must be short strings")
        worker = self.interaction(interaction_id).worker
        if worker is None or worker.loop is None or worker.loop.is_closed():
            raise ServiceError(409, "this call has ended; answer in the task's chat thread")
        future = asyncio.run_coroutine_threadsafe(worker.answer(task_id, text), worker.loop)
        sent = future.result(15)
        if not sent:
            raise ServiceError(404, "that task isn't in this call")
        return {"interaction_id": interaction_id, "task_id": task_id, "sent": True}

    def input_text(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """A turn typed on the call screen instead of spoken (``session.input_text``): into the live
        call as the user's turn. After Pause/Resume the newest call in the chain takes it.

        An optional ``client_id`` makes a retry safe: the same id again on this call (a resend after
        a 504 or a dropped connection) never reaches the voice twice; it waits on, or reports, the
        first send. Without one the route behaves as it always has."""
        text = body.get("text") if isinstance(body, dict) else None
        client_id = body.get("client_id") if isinstance(body, dict) else None
        if (not isinstance(body, dict) or set(body) - {"client_id"} != {"type", "text"}
                or body.get("type") != INPUT_TEXT_TYPE or not isinstance(text, str)
                or ("client_id" in body and (not isinstance(client_id, str) or not ID_RE.fullmatch(client_id)))):
            raise ServiceError(400, f"body must be exactly type={INPUT_TEXT_TYPE} and text, plus an optional "
                                    "client_id", reason="invalid_body")
        text = typed_text(text)
        if not text:
            raise ServiceError(400, "text is empty", reason="empty_text")
        if len(text) > MAX_INPUT_TEXT:
            raise ServiceError(400, f"text is longer than {MAX_INPUT_TEXT} characters", reason="text_too_long")
        try:
            asked = self.interaction(interaction_id)
        except ServiceError:
            raise ServiceError(404, "interaction not found", reason="unknown_interaction") from None
        interaction = asked.head()
        key = (self._chain_root(asked), client_id) if client_id else None
        with self.typed_lock:
            prior = self.typed_sends.get(key) if key else None
            if prior is not None:
                if prior[0] != text:
                    raise ServiceError(409, "client_id was already used for a different message",
                                       reason="client_id_reused")
                if self._typed_failed(prior[1]):
                    del self.typed_sends[key]  # the first try didn't get through: this one is a new send
                    prior = None
            if prior is None:
                future = self._typed_send(interaction, text, client_id)
                if key:
                    self.typed_sends[key] = (text, future)
                    while len(self.typed_sends) > 256:
                        self.typed_sends.popitem(last=False)
            else:
                future = prior[1]
        outcome, took = self._typed_wait(future, retry_safe=key is not None)
        if outcome == TYPED_NOT_CONNECTED:
            raise ServiceError(409, "the call isn't connected", reason="not_connected")
        if outcome != TYPED_SENT:
            # The call is up; only this send failed. Nothing was recorded, so sending it again is safe.
            raise ServiceError(502, "the call didn't take the message; nothing was recorded", reason="not_delivered")
        reply: dict[str, Any] = {"interaction_id": took or interaction.interaction_id, "type": INPUT_TEXT_TYPE,
                                 "sent": True}
        if client_id:
            reply["client_id"] = client_id
            if prior is not None:
                reply["duplicate"] = True  # an earlier send with this id already took it
        return reply

    def _chain_root(self, interaction: Interaction) -> str:
        """The first call of a Pause/Resume chain: a typed turn's client_id is one turn per chain."""
        current, seen = interaction, set()
        while current.resumed_from and current.resumed_from not in seen:
            seen.add(current.interaction_id)
            with self.lock:
                earlier = self.interactions.get(current.resumed_from)
            if earlier is None:
                break
            current = earlier
        return current.interaction_id

    def _typed_send(self, interaction: Interaction, text: str, client_id: str | None) -> concurrent.futures.Future:
        """Start one typed turn on the call's worker loop (409 when there's no live call to take it)."""
        with interaction.lock:
            closed, paused = interaction.call_closed, interaction.paused
        if closed or paused:
            raise ServiceError(409, "the call isn't connected",
                               reason="call_paused" if paused else "call_ended")
        worker = interaction.worker
        loop = getattr(worker, "loop", None)
        if worker is None or loop is None or loop.is_closed() or not worker.call_connected():
            raise ServiceError(409, "the call isn't connected", reason="not_connected")

        async def send() -> tuple[str, str]:
            return await worker.input_text(text, client_id), interaction.interaction_id
        try:
            return asyncio.run_coroutine_threadsafe(send(), loop)
        except RuntimeError:  # the loop closed in between
            raise ServiceError(409, "the call isn't connected", reason="not_connected") from None

    @staticmethod
    def _typed_failed(future: concurrent.futures.Future) -> bool:
        """A finished send that didn't take the turn (a retry with its id may send it afresh)."""
        if not future.done():
            return False
        if future.cancelled() or future.exception() is not None:
            return True
        return future.result()[0] != TYPED_SENT

    @staticmethod
    def _typed_wait(future: concurrent.futures.Future, retry_safe: bool) -> tuple[str, str | None]:
        """Wait for a typed send. A 504 says what is true: the outcome isn't known, and the voice may
        already have the words. With a client_id the send carries on, so a retry with the same id
        learns how it ended without sending twice; without one it is cancelled, as before, and its
        echo guard goes with it (CodexSidebandWorker.forward_typed)."""
        try:
            return future.result(INPUT_TEXT_WAIT_S)
        except concurrent.futures.CancelledError:
            raise ServiceError(504, "the call didn't confirm the message in time; the voice may already "
                                    "have it", reason="timeout") from None
        except TimeoutError:  # concurrent.futures.TimeoutError is TimeoutError on 3.11+
            if not future.done():
                if retry_safe:
                    raise ServiceError(504, "the call hasn't confirmed the message yet and it may still go "
                                            "through; send it again with the same client_id to learn how it "
                                            "ended (it won't reach the call twice)", reason="timeout") from None
                future.cancel()
                raise ServiceError(504, "the call didn't confirm the message in time; the voice may already "
                                        "have it, so check before sending it again", reason="timeout") from None
            # It finished between the timeout and this check: report what the send actually did. A send
            # that went through is `sent`, never a 502 (which tells the app nothing was recorded).
            try:
                return future.result()
            except Exception as caught:
                exc = caught
        except Exception as caught:
            exc = caught
        logger.warning("speakeasy: typed turn failed (%s)", type(exc).__name__)
        raise ServiceError(502, TYPED_SEND_FAILED, reason="transport_error") from None

    def focus(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Vision Pro: the task the user is facing or holding (or none). Unnamed requests go there."""
        if not isinstance(body, dict) or not set(body) <= {"task_id", "detail"} or "task_id" not in body:
            raise ServiceError(400, "body must contain task_id and optionally detail")
        task_id, detail = body["task_id"], body.get("detail") or ""
        if task_id is not None and (not isinstance(task_id, str) or not ID_RE.fullmatch(task_id)):
            raise ServiceError(400, "task_id must be a task id or null")
        if not isinstance(detail, str) or len(detail) > 200:
            raise ServiceError(400, "detail must be a short string")
        interaction = self.interaction(interaction_id)
        detail = re.sub(r"[\x00-\x1f\x7f]", " ", detail).strip()
        with interaction.lock:
            changed = (interaction.focus_task_id, interaction.focus_detail) != (task_id, detail)
            interaction.focus_task_id, interaction.focus_detail = task_id, detail
        worker = interaction.worker
        if changed and worker is not None and worker.loop is not None and not worker.loop.is_closed():
            asyncio.run_coroutine_threadsafe(worker.focus_changed(), worker.loop)
        if changed:
            self._now_changed()
        return {"interaction_id": interaction_id, "task_id": task_id}

    def set_mic(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The app's mic went on or off: exactly ``{muted}``. Only the call pulse reads it (no
        "still working" lines while muted); results, questions and approvals are spoken either way."""
        muted = body.get("muted") if isinstance(body, dict) else None
        if set(body or {}) != {"muted"} or not isinstance(muted, bool):
            raise ServiceError(400, "body must be exactly {\"muted\": true|false}")
        interaction = self.interaction(interaction_id)
        with interaction.lock:
            interaction.mic_muted = muted
        return {"interaction_id": interaction_id, "muted": muted}

    def mic_check(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The app found the call's mic wasn't getting through and reopened the connection.
        Logged (no audio, no words) so dead-mic calls show up in the logs with a reason."""
        note = body.get("note") if isinstance(body, dict) else None
        if set(body or {}) != {"note"} or not isinstance(note, str) or len(note) > 400:
            raise ServiceError(400, "body must contain only note")
        self.interaction(interaction_id)
        logger.warning("speakeasy: mic check on %s: %s", interaction_id[:10], re.sub(r"[^\w :.,()/;+-]", "", note))
        return {"interaction_id": interaction_id, "logged": True}

    def call_energy(self, body: Any) -> dict[str, Any]:
        """One call's energy record from the app when the call ends: one ``call.energy`` line in
        agent.log (numbers and short names only; see call_energy.py). The call may already be gone."""
        from . import call_energy as CE
        try:
            return CE.record(body)
        except CE.CallEnergyError as exc:
            raise ServiceError(400, str(exc)) from None

    def skip_tour(self, interaction_id: str) -> dict[str, Any]:
        """Skip button in the panel: tell the live call to drop the first-call tour."""
        interaction = self.interaction(interaction_id)
        if interaction.worker is not None:
            interaction.worker.speak_from_thread("session.thinking.append", P.TOUR_SKIPPED_NOTE)
        return {"interaction_id": interaction_id, "tour": "skipped"}

    def cancel_backend(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        interaction = self.interaction(interaction_id)
        run_id = body.get("run_id")
        if set(body) != {"run_id"} or not isinstance(run_id, str) or not ID_RE.fullmatch(run_id):
            raise ServiceError(400, "exact run_id is required")
        with interaction.lock:
            backend = self._run(interaction, run_id)
        return self._cancel(interaction, backend, interaction_id)

    def stop_task(self, run_id: str) -> dict[str, Any]:
        """``POST /voice/work/{run_id}/stop``: stop one running task by id, with or without a call (a
        panel row's Stop). Finds the call or voiceless worker holding it and stops it as a call's Stop does."""
        if not ID_RE.fullmatch(run_id or ""):
            raise ServiceError(404, "I couldn't find that task.")
        key = self.store.key_for_run(run_id) or self.store.key_for_task(run_id)
        with self.lock:
            holders = list(self.interactions.values())
        text = self._text_worker
        if text is not None and getattr(text, "interaction", None) is not None:
            holders.append(text.interaction)
        for interaction in holders:
            with interaction.lock:
                found = next((r for r in interaction.runs.values()
                              if r.run_id and (r.run_id == run_id or (key is not None and r.idem_key == key))), None)
            if found is not None:
                return self._cancel(interaction, found, interaction.interaction_id)
        raise ServiceError(409, "That task isn't running here, so there's nothing to stop.")

    def start_now(self, run_id: str) -> dict[str, Any]:
        """``POST /voice/work/{run_id}/start-now``: a job held behind another job on the same project
        (calls.wait_for_fence) starts right away, beside it ("Start now anyway" on its waiting card;
        the same as saying "start it anyway" on a call). 404 unknown; 409 when it isn't waiting."""
        if not ID_RE.fullmatch(run_id or ""):
            raise ServiceError(404, "I couldn't find that task.")
        key = self.store.key_for_run(run_id) or self.store.key_for_task(run_id)
        if key is None:
            raise ServiceError(404, "I couldn't find that task.")
        with self.lock:
            holders = list(self.interactions.values())
        text = self._text_worker
        if text is not None and getattr(text, "interaction", None) is not None:
            holders.append(text.interaction)
        for interaction in holders:
            with interaction.lock:
                found = next((r for r in interaction.runs.values()
                              if r.idem_key == key and r.status == "waiting_on_task" and not r.released), None)
                if found is not None:
                    found.released = True   # wait_for_fence sees it on its next poll and starts the run
            if found is not None:
                self.store.progress(key, "milestone", "Starting now")
                publish_state(self.store, interaction, self.settings.get()["assistant_name"])
                self._now_changed()
                logger.info("speakeasy: a held task was started now anyway")
                return {"ok": True, "run_id": run_id, "started": True}
        raise ServiceError(409, "That job isn't waiting, so there's nothing to start.")

    def _cancel(self, interaction: Interaction, backend: Any, interaction_id: str | None) -> dict[str, Any]:
        with interaction.lock:
            if backend.status in TERMINAL or backend.status in {"ambiguous", "cancel_requested"}:
                raise ServiceError(409, "no active backend run")
        # Checked against the stored status too: a task that just finished is not reopened.
        if not self.store.transition(backend.idem_key, "cancel_requested", mirror=backend):
            if self.store.run_status(backend.idem_key) is not None:
                raise ServiceError(409, "no active backend run")
            with interaction.lock:
                backend.status = "cancel_requested"
        self.store.progress(backend.idem_key, "milestone", "Stop requested")
        name = self.settings.get()["assistant_name"]
        publish_state(self.store, interaction, name)
        try:
            result = self.agent.stop(backend.run_id)
        except Exception:
            with interaction.lock:
                lost = backend.status == "cancel_requested"
                if lost:
                    backend.error = "Backend stop outcome is ambiguous"
            if lost:
                self.store.transition(backend.idem_key, "ambiguous", mirror=backend)
            publish_state(self.store, interaction, name)
            raise ServiceError(502, f"{self.agent_name} stop failed") from None
        return {"interaction_id": interaction_id, "backend_cancel": result.get("status", "unknown"),
                "run_id": backend.run_id, "voice_session": "open"}

    def approve(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        interaction = self.interaction(interaction_id)
        request_id, run_id, choice = body.get("request_id"), body.get("run_id"), body.get("choice")
        if (set(body) != {"request_id", "run_id", "choice"}
                or not isinstance(request_id, str) or not ID_RE.fullmatch(request_id)
                or not isinstance(run_id, str) or not ID_RE.fullmatch(run_id) or choice not in {"once", "session", "deny"}):
            # Never "always": Speakeasy grants at most the rest of one task (hermes_api.approve).
            raise ServiceError(400, "exact run_id, request_id, and once|session|deny are required")
        with interaction.lock:
            backend = self._run(interaction, run_id)
            approval = backend.approval
            if backend.status != "waiting_for_approval" or not approval or request_id != approval.get("request_id"):
                raise ServiceError(409, "approval is stale or not pending for that run")
            offered = list(approval.get("choices") or ["once", "deny"])
            if choice not in offered:
                raise ServiceError(400, "that approval can't be answered that way")
            backend.approval, backend.status = None, "resolving_approval"
        name = self.settings.get()["assistant_name"]
        try:
            result = self.agent.approve(backend.run_id, request_id, choice, offered)
        except Exception:
            with interaction.lock:
                lost = backend.status == "resolving_approval"
                if lost:
                    backend.error = "Backend approval outcome is ambiguous"
            if lost:
                self.store.transition(backend.idem_key, "ambiguous", mirror=backend)
            publish_state(self.store, interaction, name)
            raise ServiceError(502, f"{self.agent_name} approval failed") from None
        with interaction.lock:
            resolving = backend.status == "resolving_approval"
        if resolving and not self.store.transition(backend.idem_key, "working", mirror=backend):
            with interaction.lock:  # it was stopped or ended meanwhile: memory follows the row
                if backend.status == "resolving_approval":
                    backend.status = self.store.run_status(backend.idem_key) or "working"
        self.store.progress(backend.idem_key, "milestone", APPROVED_MILESTONE[choice])
        self.rt.approval_dealt_with(backend.run_id, request_id)   # Home: done, never "skipped"
        publish_state(self.store, interaction, name)
        return {"interaction_id": interaction_id, "choice": choice, "run_id": backend.run_id,
                "resolved": result.get("resolved", 0)}

    def dismiss_tasks(self, body: dict[str, Any]) -> dict[str, Any]:
        run_ids = body.get("run_ids")
        if set(body) != {"run_ids"} or not isinstance(run_ids, list) or not run_ids or len(run_ids) > 50 \
                or not all(isinstance(r, str) and ID_RE.fullmatch(r) for r in run_ids):
            raise ServiceError(400, "run_ids must be a list of run ids")
        dismissed = self.store.dismiss(run_ids)
        # Clearing a task deletes Speakeasy's copies of what was shared with it.
        self.forget_task_files([k for k in (self.store.key_for_run(r) for r in dismissed) if k])
        with self.lock:
            live = list(self.interactions.values())
        name = self.settings.get()["assistant_name"]
        for interaction in live:
            with interaction.lock:
                touched = any(r.run_id in dismissed for r in interaction.runs.values())
            if touched:
                publish_state(self.store, interaction, name)
        return {"dismissed": dismissed}

    def answer_seen(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/tasks/{run_id}/seen``: the user opened (or dismissed) this answer in an app. It
        leaves New answers on every device, and the voice never reads it out afterwards (a late result,
        or a resumed call's results that arrived while it was paused)."""
        if not ID_RE.fullmatch(run_id) or not isinstance(body, dict) or body:
            raise ServiceError(400, "body must be empty")
        key = self.store.key_for_run(run_id) or (run_id if self.store.run_row(run_id) else None)
        if key is None:
            raise ServiceError(404, "task not found")
        self.store.mark_seen(key)
        # Opened in an app (not just heard on a call): Home lets a call's answer leave now.
        self.store.set_meta(f"now_opened:{key}", repr(time.time()))
        # One read state: opening an answer reads its conversation (the list's unread dot) too.
        row = self.store.run_row(key) or {}
        place = self.store.linked_source(key) or row.get("session_id")
        if place:
            self.store.set_read(place)
            self.forget_history_cache()
            self.history_events.publish("session_updated", {"session_id": place, "unread": False})
        self._republish_all()
        self._now_changed()
        return {"run_id": run_id, "seen": True}

    def set_aside(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """"Not needed": set aside a question, decision or approval waiting on the user without
        answering it (already handled, or not needed). The task settles as set aside (not failed),
        a run still waiting on the answer is told to wrap up, and a live call hears it quietly so
        the voice never asks again. A finished task's question starts no new work."""
        if not ID_RE.fullmatch(run_id) or not isinstance(body, dict) or body:
            raise ServiceError(400, "body must be empty")
        key = self.store.key_for_run(run_id)
        if key is None:
            raise ServiceError(404, "task not found")
        with self.lock:
            live = list(self.interactions.values())
        for interaction in live:
            with interaction.lock:
                task_id = next((t for t, r in interaction.runs.items() if r.idem_key == key), None)
            worker = interaction.worker
            if task_id is None or worker is None or worker.loop is None or worker.loop.is_closed():
                continue
            future = asyncio.run_coroutine_threadsafe(worker.set_aside(task_id), worker.loop)
            if not future.result(20):
                raise ServiceError(409, "nothing is waiting on you there")
            return {"run_id": run_id, "set_aside": True}
        # No live call holds it: record it; the next call and every app see it closed.
        if not self.store.set_aside(key):
            raise ServiceError(409, "nothing is waiting on you there")
        for interaction in live:  # an approval left waiting after its call ended: decline it
            with interaction.lock:
                backend = next((r for r in interaction.runs.values() if r.idem_key == key), None)
                approval = backend.approval if backend and backend.status == "waiting_for_approval" else None
                if approval and backend.run_id:
                    backend.approval = None
            if approval and backend.run_id:
                self.store.transition(key, "working", mirror=backend)
                try:
                    self.agent.approve(backend.run_id, approval.get("request_id", ""), "deny")
                except Exception:
                    logger.warning("speakeasy: set-aside could not decline the approval")
        self.store.progress(key, "milestone", "Set aside")
        self._republish_all()
        return {"run_id": run_id, "set_aside": True}

    def dismiss_review(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Dismiss a finished task's image review card (all its images, or the listed card numbers).
        Stored per run and card, so it stays dismissed across calls; the images stay in the task."""
        cards = body.get("cards")
        if not ID_RE.fullmatch(run_id) or not set(body) <= {"cards"} or (cards is not None and (
                not isinstance(cards, list) or not cards or len(cards) > MAX_CARDS
                or not all(isinstance(c, int) and not isinstance(c, bool) and 1 <= c <= MAX_CARDS for c in cards))):
            raise ServiceError(400, "cards must be a list of card numbers")
        if self.store.key_for_run(run_id) is None:
            raise ServiceError(404, "task not found")
        dismissed = self.store.dismiss_review(run_id, cards)
        self._republish_all()
        return {"run_id": run_id, "dismissed": dismissed}

    def _republish_all(self) -> None:
        with self.lock:
            live = list(self.interactions.values())
        name = self.settings.get()["assistant_name"]
        for interaction in live:
            publish_state(self.store, interaction, name)

    def work_latest(self) -> dict[str, Any]:
        self.sweep_questions()
        name = self.settings.get()["assistant_name"]
        tasks = self.store.latest_tasks(MAX_TASKS)
        if any(t.get("status") in TERMINAL and vague_title(t.get("title")) for t in tasks):
            # A finished task on the list still has a name that says nothing ("Check work status"):
            # rename it now (in the background), not at the next ten-minute sweep.
            self._sweep_titles_soon()
        return {"work": self.store.work(assistant_name=name), "away": self.store.away(), "tasks": tasks}

    # -- card actions (docs/API.md "Card actions") -------------------------------------------------
    def card_action(self, run_id: str | None, body: dict[str, Any], interaction_id: str | None = None) -> dict[str, Any]:
        """A button on a task's card: ``{"view": i, "action": id, "value": optional}`` (plus ``run_id``
        on the call route). The server decides what an action id does; unknown ones are refused."""
        if not isinstance(body, dict):
            raise ServiceError(400, "body must be an object")
        allowed = {"view", "action", "value"} | ({"run_id"} if interaction_id is not None else set())
        if not set(body) <= allowed or "view" not in body or "action" not in body:
            raise ServiceError(400, "body must contain view and action" + (" and run_id" if interaction_id else ""))
        if interaction_id is not None:
            self.interaction(interaction_id)  # 404 for an unknown call
            run_id = body.get("run_id")
        index, action, value = body["view"], body["action"], body.get("value")
        if not isinstance(run_id, str) or not ID_RE.fullmatch(run_id):
            raise ServiceError(400, "run_id must be a run id")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ServiceError(400, "view must be a card index")
        if not isinstance(action, str) or not action:
            raise ServiceError(400, "action must be an action id")
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float, str, dict))):
            raise ServiceError(400, "invalid card value")
        if isinstance(value, dict) and action != "edit":
            raise ServiceError(400, "only a draft edit accepts an object")
        found = self.store.run_result(run_id)
        if found is None:
            raise ServiceError(404, "not found")
        key, result = found
        stored_views = result.get("views") if isinstance(result.get("views"), list) else []
        drafts = self.store.drafts_for(key)
        views = stored_views
        if drafts:
            # The same cards the app was shown (store.work adds the email card without moving any).
            from .emails import with_email_views
            views = with_email_views(stored_views, drafts)
        if index >= len(views) or not isinstance(views[index], dict):
            raise ServiceError(404, "that card isn't on this task")
        view = views[index]
        if view.get("kind") == "draft" and view.get("draft_id"):
            return self._email_card_action(view, action, value)
        if view.get("kind") != "confirm" and action not in {a.get("id") for a in view.get("actions") or [] if isinstance(a, dict)}:
            raise ServiceError(400, "that card has no such button")
        if view.get("kind") == "home" and action == "toggle":
            devices = view.get("devices") or []
            entity_id = devices[0].get("entity_id") if devices and isinstance(devices[0], dict) else None
            if not isinstance(entity_id, str):
                raise ServiceError(400, "that card has no device")
            if value is not None and not isinstance(value, (int, float)):
                raise ServiceError(400, "value must be a brightness from 0 to 100")
            # The button does what its label said ("Turn off" on a card showing it on), not a blind flip.
            shown = devices[0].get("on")
            reply, card = self.home_control.toggle(entity_id, value,
                                                   want_on=(not shown) if isinstance(shown, bool) else None)
            if not reply.ok:
                raise ServiceError(409, reply.spoken)
            if card is not None:
                # Only the stored list is saved: the email card is drawn from its draft on every read.
                stored_views[index] = card
                result["views"] = stored_views
                self.store.set_result(key, result)
                self.store.progress(key, "milestone", reply.spoken)
            self.publish_all(key)
            return {"ok": True, "message": reply.spoken}
        if view.get("kind") == "confirm":
            from .confirm_actions import decide
            from .confirms import Conflict
            try:
                return decide(self, run_id, index, value, action)
            except Conflict as exc:
                raise ServiceError(409, str(exc)) from None
        from .views import follow_up
        words = follow_up(view, action)
        if words and (action.startswith("do_") or (view.get("kind") == "pr" and action == "fix")):
            # The agent's next step (Start the fix): the button follows its own work (SPK-686).
            return self._press(run_id, key, index, action, words)
        if words:
            # The agent does the sending (a draft) or carries on (a pick); nothing goes out from here.
            self.task_message(run_id, {"text": words, "source": "typed"})
            return {"ok": True, "message": "Sent to the task."}
        raise ServiceError(400, "this server doesn't do that action yet")

    _press_lock = threading.Lock()

    def _press(self, run_id: str, key: str, index: int, action: str, words: str) -> dict[str, Any]:
        """A card button the agent offered, pressed: sent to its task once and remembered on the
        result, so every device draws the same Sent / Working / Done on the button (card_press).
        A press that hasn't failed is never sent again (a second tap, another device)."""
        from . import card_press as CP
        with self._press_lock:
            found = self.store.run_result(run_id)
            result = found[1] if found else {}
            earlier = (result.get(CP.PRESSES) or {}).get(CP.press_key(index, action))
            if isinstance(earlier, dict):
                progress = self._press_progress(earlier)
                if progress["state"] != "failed":
                    return {"ok": True, "message": progress["label"], "progress": progress}
            attempt = int(earlier.get("attempt") or 0) + 1 if isinstance(earlier, dict) else 0
            cid = CP.client_id(run_id, index, action, attempt)
            press: dict[str, Any] = {"client_id": cid, "at": time.time(), "attempt": attempt}
            try:
                got = self.task_message(run_id, {"text": words, "source": "typed", "client_id": cid})
            except ServiceError as exc:
                press["error"] = str(exc) or "That didn't go through"
                self._save_press(key, index, action, press)
                raise
            press["delivered_as"] = got.get("delivered_as")
            if got.get("run_id"):
                press["run_id"] = got["run_id"]
            self._save_press(key, index, action, press)
        progress = self._press_progress(press)
        return {"ok": True, "message": progress["label"], "progress": progress}

    def _press_progress(self, press: dict[str, Any]) -> dict[str, Any]:
        from .card_press import resolve
        return resolve(press, queued=self.store.queued_message, steered=self.store.steered_message,
                       run_status=self.store.status_of_run, run_line=self.store.line_of_run)

    def _save_press(self, key: str, index: int, action: str, press: dict[str, Any]) -> None:
        from .card_press import record
        found = self.store.run_result_by_key(key)
        if found is None:
            return
        self.store.set_result(key, record(found, index, action, press))
        self.publish_all(key)

    def _email_card_action(self, view: dict[str, Any], action: str, value: Any) -> dict[str, Any]:
        """The email card's own buttons, on the stored draft it was drawn from. Each carries the
        hash the card showed (an older app's Send carries none: the card's own), so a draft that
        changed since is refused, never sent unseen. ``edit`` holds the changed fields and may
        go on to ``send`` or ``save`` the edited draft in the same tap."""
        draft_id, shown = view["draft_id"], view.get("sha256") or ""
        if isinstance(value, dict):
            value = dict(value)
            digest = value.pop("sha256", shown)
            after = value.pop("after", None)
        else:
            digest, after = (value if isinstance(value, str) else shown), None
        if not isinstance(digest, str):
            raise ServiceError(400, "sha256 must be the draft's hash")
        decide = {"send": "approve", "discard": "deny", "save": "save", "later": "later"}
        if action == "discard":
            # Discarding never sends: a card a step behind the user's own edit still discards it.
            draft_id, digest = self._edit_base(draft_id, digest)
        if action in decide:
            out = self.decide_draft(draft_id, {"action": decide[action], "sha256": digest})
            return {"ok": True, "message": {"send": "Sending.", "discard": "Discarded.",
                                            "save": "Saving it to your Drafts.",
                                            "later": "It'll wait on its job."}[action], **out}
        if action == "edit":
            if not isinstance(value, dict) or after not in (None, "send", "save"):
                raise ServiceError(400, "edit takes the changed fields (and after: send or save)")
            draft_id, digest = self._edit_base(draft_id, digest)
            out = self.decide_draft(draft_id, {"action": "edit", "sha256": digest, "edit": value})
            if after:
                fresh = out["draft"]
                out = self.decide_draft(fresh["draft_id"], {"action": decide[after], "sha256": fresh["sha256"]})
            return {"ok": True, "message": {"send": "Sending.", "save": "Saving it to your Drafts."}.get(
                after or "", "Changes saved."), **out}
        raise ServiceError(400, "that card has no such button")

    def _edit_base(self, draft_id: str, digest: str) -> tuple[str, str]:
        """The draft an edit applies to. The card only knows the hash it was drawn with; after the
        user's own edit (or Save) the current draft has a new one. An edit based on an earlier draft
        is accepted when only the user's own edits came after it (it carries every field it shows,
        so what goes out is what's on screen); a revision by the task since then is a 409."""
        current = self.store.draft(draft_id) if re.fullmatch(r"ed_[0-9a-f]{24}", draft_id or "") else None
        if current is None or secrets.compare_digest(current["sha256"], digest):
            return draft_id, digest
        chain = self.store.draft_chain(current["_key"])
        base = next((i for i, d in enumerate(chain) if secrets.compare_digest(d["sha256"], digest)), None)
        if base is None or not all((d.get(CONTEXT_KEY) or {}).get("edited") for d in chain[base + 1:]):
            raise ServiceError(409, "draft changed; review the current draft")
        newest = chain[-1]
        return newest["draft_id"], newest["sha256"]

    def work(self, run_id: str) -> dict[str, Any]:
        if not ID_RE.fullmatch(run_id):
            raise ServiceError(404, "not found")
        # One task by id: its whole tool-call log (args and result previews), not the stream's summary.
        work = self.store.work(run_id, assistant_name=self.settings.get()["assistant_name"], activity_detail=True)
        key = self.store.key_for_run(run_id) or self.store.key_for_task(run_id)
        if work is not None and key:
            work["queued"] = self.queued_for([key, *([work["idem_key"]] if work.get("idem_key") else [])])
            work["steered"] = self.steered_for([key])
        return {"work": work}

    # -- messages sent to one task on purpose (docs/API.md "Messages to a task") -------------------
    MESSAGE_REPLAY_S = 600

    def task_message(self, run_id: str, body: dict[str, Any], device_id: str | None = None) -> dict[str, Any]:
        """``POST /voice/work/{run_id}/message``: text typed to one task. Goes to that task by id, never
        through routing: a steer while it runs, the answer while it waits on the user, a follow-up job
        once it has finished. Idempotent on client_id. ``attachments``: ids this device staged
        (POST /voice/attachments), carried the way the Mac's panel attachments are."""
        if not isinstance(body, dict) or "text" not in body or not set(body) <= {
                "text", "source", "client_id", "interaction_id", "choice_task_id", "attachments", "mode"}:
            raise ServiceError(400, "Send the message as text.")
        mode = self._message_mode(body)
        text, source = body.get("text"), body.get("source") or "typed"
        client_id, interaction_id = body.get("client_id"), body.get("interaction_id")
        choice_task_id = body.get("choice_task_id")
        ids = self._attachment_ids(body)
        if isinstance(text, str) and not text.strip() and ids:
            text = LOOK_TEXT
        if not isinstance(text, str) or not text.strip():
            raise ServiceError(400, "The message is empty.")
        text = text.strip()
        if len(text) > M.MAX_TEXT:
            raise ServiceError(400, f"The message is too long (at most {M.MAX_TEXT} characters).")
        if source not in {"typed", "voice_message"}:
            raise ServiceError(400, "source must be typed or voice_message.")
        for name, value in (("client_id", client_id), ("interaction_id", interaction_id),
                            ("choice_task_id", choice_task_id)):
            if value is not None and (not isinstance(value, str) or not ID_RE.fullmatch(value)):
                raise ServiceError(400, f"{name} must be an id.")
        if not ID_RE.fullmatch(run_id or ""):
            raise ServiceError(404, "I couldn't find that task.")
        if mode == "queue" and not choice_task_id:
            held = self._queued_reply(client_id) if client_id else None
            if held is not None:
                return held  # the same message again (a retry, or after a reload): never held twice
            key, row = self._message_target(run_id)
            if row["status"] in QUEUE_BEHIND:
                if ids:
                    raise ServiceError(409, "Pictures and files can't wait for the task to finish. Send them "
                                            "now, or add them when it's done.", reason="not_now")
                return self._queue(client_id, "task", run_id, self.store.session_for(key), key, text)
        got = self._once(client_id, lambda: self._with_staged(
            device_id, ids, lambda staged: self._task_message(run_id, text, interaction_id, choice_task_id, staged,
                                                              client_id=client_id)),
                         route="task", text=text)
        self._note_steered(client_id, got, None, text)
        return got

    # -- steer or queue (docs/API.md "Steer or queue") ----------------------------------------------

    @staticmethod
    def _message_mode(body: dict[str, Any]) -> str:
        mode = body.get("mode") or "steer"
        if mode not in {"steer", "queue"}:
            raise ServiceError(400, "mode must be steer or queue.")
        return mode

    def _queue(self, client_id: str | None, kind: str, target: str, page_session: str | None,
               watch_key: str, text: str) -> dict[str, Any]:
        cid = client_id or ("q_" + secrets.token_hex(8))
        self.store.queue_message(cid, kind, target, page_session, watch_key, text)
        self.store.begin_receipt(cid, "queued", page_session, H.said_key(text), state="queued")
        logger.info("speakeasy: a typed message waits for its task to finish")
        self.publish_all(watch_key)
        reply = self._queued_reply(cid)
        assert reply is not None
        return reply

    def _queued_reply(self, client_id: str) -> dict[str, Any] | None:
        """The reply for a held message (the first send's reply, again, on a retry)."""
        row = self.store.queued_message(client_id)
        if row is None:
            return None
        run_row = self.store.run_row(row["watch_key"]) or {}
        run_id = self.store.openable_run_id(row["watch_key"]) or run_row.get("run_id")
        out: dict[str, Any] = {"ok": True, "run_id": run_id, "delivered_as": "queued", "client_id": client_id,
                               "queue_position": self.store.queue_position(client_id), "queue_state": row["state"]}
        receipt = self.store.receipt(client_id)
        if receipt is not None:
            out["receipt_id"] = receipt["receipt_id"]
        if row["kind"] == "session":
            out["session_id"] = row["target"]
            out["via"] = self._send_via(row["target"])
        if row["state"] == "sent" and row["reply"]:
            out["sent_as"] = row["reply"].get("delivered_as")
            out["sent_run_id"] = row["reply"].get("run_id")
        return out

    @staticmethod
    def _queued_public(row: dict[str, Any], position: int | None) -> dict[str, Any]:
        if row["state"] == "unused":
            # Its task was stopped or cut off before it went: never sent on its own (Steer now or Cancel).
            return {"client_id": row["client_id"], "text": row["text"], "at": row["created"], "position": None,
                    "state": "unused", "label": "The task stopped before this was sent"}
        return {"client_id": row["client_id"], "text": row["text"], "at": row["created"], "position": position,
                "state": "queued",
                **({"error": "That didn't go through yet; it will be tried again."} if row.get("error") else {})}

    def queued_for(self, keys: list[str], page_session: str | None = None) -> list[dict[str, Any]]:
        """Held messages for a page: waiting on any of *keys* or sent from *page_session*, oldest first
        (those a stopped task never sent too, as state unused, with no position)."""
        rows = self.store.queued_messages(keys, page_session, states=("queued", "unused"))
        counts: dict[str, int] = {}
        out = []
        for row in rows:
            if row["state"] == "queued":
                counts[row["watch_key"]] = counts.get(row["watch_key"], 0) + 1
            out.append(self._queued_public(row, counts.get(row["watch_key"]) if row["state"] == "queued" else None))
        return out

    def cancel_queued(self, client_id: str) -> dict[str, Any]:
        """``DELETE /voice/{work/{run_id}|history/{session_id}}/queued/{client_id}``."""
        if not ID_RE.fullmatch(client_id or ""):
            raise ServiceError(404, "That message isn't waiting any more.")
        row = self.store.queued_message(client_id)
        state = self.store.cancel_queued(client_id)
        if state is None:
            raise ServiceError(404, "That message isn't waiting any more.")
        if state != "cancelled":
            raise ServiceError(409, "That message was already sent.", reason="sent")
        if row:
            self.publish_all(row["watch_key"])
        return {"ok": True, "client_id": client_id, "cancelled": True}

    def steer_queued(self, client_id: str) -> dict[str, Any]:
        """``POST /voice/{work/{run_id}|history/{session_id}}/queued/{client_id}/steer``: send a held
        message now, the way a steer is sent (into the running task, or as the next turn if it's done)."""
        if not ID_RE.fullmatch(client_id or ""):
            raise ServiceError(404, "That message isn't waiting any more.")
        row = self.store.queued_message(client_id)
        if row is None or row["state"] == "cancelled":
            raise ServiceError(404, "That message isn't waiting any more.")
        if row["state"] == "sent" and row["reply"]:
            return {**row["reply"], "client_id": client_id}  # already sent (a retry)
        if not self.store.claim_queued(client_id, unused=True):
            raise ServiceError(409, "That message is being sent now.", reason="sending")
        return self._send_held(row, steered=True)

    def _send_held(self, row: dict[str, Any], steered: bool = False) -> dict[str, Any]:
        return M.identify_send(row["client_id"], lambda: self._send_held_identified(row, steered))()

    def _send_held_identified(self, row: dict[str, Any], steered: bool = False) -> dict[str, Any]:
        """Send one claimed held message (state sending) through the normal path; sent or back in the queue."""
        cid = row["client_id"]
        receipt, mine = self.store.begin_receipt(cid, "queued", row["page_session"], H.said_key(row["text"]))
        if not mine and receipt["stale"] and steered:
            # Cut off mid-send by a restart (shown unused): Steer now is the user saying send it again.
            self.store.drop_receipt(cid, back_to="queued")
            receipt, mine = self.store.begin_receipt(cid, "queued", row["page_session"], H.said_key(row["text"]))
        if not mine and receipt["state"] == "done" and receipt["reply"]:
            # Sent already (a reload between sending it and noting it): never again.
            self.store.finish_queued(cid, receipt["reply"])
            self.publish_all(row["watch_key"])
            return {**receipt["reply"], "client_id": cid}
        if not mine:
            self.store.release_queued(cid, "sending")
            raise ServiceError(409, "That message is being sent now.", reason="sending")
        try:
            if row["kind"] == "session":
                meta = H.session_meta(self.rt.state_db, row["target"])
                if meta is None:
                    raise ServiceError(404, "I couldn't find that conversation.")
                got = self._history_message(meta, row["text"], client_id=cid)
            else:
                got = self._task_message(row["target"], row["text"], None, None, client_id=cid)
        except Exception as exc:
            self.store.drop_receipt(cid, back_to="queued")
            self.store.release_queued(cid, type(exc).__name__)
            self.publish_all(row["watch_key"])
            raise
        reply = {k: v for k, v in got.items() if k != "task"}
        reply["client_id"] = cid
        reply["receipt_id"] = receipt["receipt_id"]
        self.store.finish_receipt(cid, reply, self._receipt_page(reply, row["page_session"]))
        if steered:
            self._note_steered(cid, got, row["page_session"], row["text"])
        self.store.finish_queued(cid, reply)
        new_key = self.store.key_for_run(got["run_id"]) if got.get("run_id") else None
        if new_key and new_key != row["watch_key"]:
            # The rest of the queue waits for the turn this one started, then goes next.
            self.store.rewatch_queued(row["watch_key"], new_key)
        self.publish_all(row["watch_key"])
        if new_key:
            self.publish_all(new_key)
        logger.info("speakeasy: a queued message was sent (%s, %s)", "steer now" if steered else "after its task",
                    got.get("delivered_as"))
        return {**got, "client_id": cid}

    def _queue_settled(self, key: str, status: str) -> None:
        """store.update_run listener: a task with held messages finished; send the next one shortly
        (off the worker's loop: sending waits on it)."""
        if status in QUEUE_SENDS_AFTER and self.store.queued_messages([key]):
            timer = threading.Timer(0.3, self._drain_quietly)
            timer.daemon = True
            timer.start()
        elif self.store.queued_messages([key]):
            self.publish_all(key)  # stopped: the queue stays, shown on the page

    def _drain_quietly(self) -> None:
        try:
            self.drain_queued()
        except Exception as exc:
            logger.warning("speakeasy: sending a queued message failed (%s)", type(exc).__name__)
        try:
            self.sweep_steered()
        except Exception as exc:
            logger.warning("speakeasy: checking steered messages failed (%s)", type(exc).__name__)

    def _messages_unused(self, key: str, queued: list[str], steered: list[str]) -> None:
        """store.unused_listeners: a stopped or interrupted task settled its held messages and unread
        steers unused in the same write as its status; every page that lists them hears it."""
        events = getattr(self, "history_events", None)
        session = self.store.session_for(key)
        for cid in [*queued, *steered]:
            if events is not None:
                events.publish("message_updated", {"session_id": session, "client_id": cid, "state": "unused"})
        logger.info("speakeasy: a stopped task left %d held and %d steered message(s) unused",
                    len(queued), len(steered))
        self.publish_all(key)

    # -- what became of a steered message (docs/API.md "Steer or queue": receipts) --------------------

    def _note_steered(self, client_id: str | None, got: dict[str, Any], page_session: str | None, text: Any) -> None:
        """A typed message went into a running task: follow it (sent -> seen | follow_up | unused)."""
        if not client_id or not isinstance(got, dict) or got.get("delivered_as") != "steer" or not isinstance(text, str):
            return
        key = self.store.key_for_run(got["run_id"]) if got.get("run_id") else None
        if key is None:
            return
        self.store.add_steered(client_id, key, page_session or got.get("session_id"), text.strip())

    @staticmethod
    def _paraphrase(text: str, words: int = 6) -> str:
        parts = " ".join(str(text or "").split()).split(" ")
        short = " ".join(parts[:words]).rstrip(".,;:!?")
        return short + ("…" if len(parts) > words else "")

    def _follow_up_settled(self, key: str, follow_up_id: str, state: str) -> None:
        """store.settle_follow_up listener: a steered message's receipt settled."""
        for row in self.store.steered_messages([key], states=("sent",)):
            receipt = self.store.follow_up_receipt(key, row["text"], row["sent_at"], client_id=row["client_id"])
            if receipt is None or receipt["id"] != follow_up_id:
                continue
            if state == "landed":
                self._steer_seen(row, receipt.get("settled"))
            else:
                timer = threading.Timer(0.2, self._sweep_quietly)
                timer.daemon = True
                timer.start()

    def _sweep_quietly(self) -> None:
        try:
            self.sweep_steered()
        except Exception as exc:
            logger.warning("speakeasy: checking steered messages failed (%s)", type(exc).__name__)

    def _steer_seen(self, row: dict[str, Any], at: float | None) -> None:
        if not self.store.settle_steered(row["client_id"], "seen", seen_at=at or time.time()):
            return
        self.store.adjusting(row["idem_key"], "Adjusting: " + self._paraphrase(row["text"]))
        self._steer_changed(row, "seen")

    def _steer_changed(self, row: dict[str, Any], state: str) -> None:
        events = getattr(self, "history_events", None)
        if events is not None:
            events.publish("message_updated", {"session_id": row.get("page_session") or self.store.session_for(row["idem_key"]),
                                               "client_id": row["client_id"], "state": state})
        self.publish_all(row["idem_key"])

    def sweep_steered(self) -> int:
        """Settle steered messages whose task read them, or ended without reading them (then sent again
        as the next turn, or kept as unused when the task was stopped). Returns how many changed."""
        changed = 0
        now = time.time()
        for row in self.store.steered_messages(states=("sent",), limit=200):
            key = row["idem_key"]
            receipt = self.store.follow_up_receipt(key, row["text"], row["sent_at"], client_id=row["client_id"])
            if receipt and receipt["state"] == "landed":
                self._steer_seen(row, receipt.get("settled"))
                changed += 1
                continue
            run = self.store.run_row(key) or {}
            ended = run.get("status") in TERMINAL
            unread = (receipt and receipt["state"] == "not_read") or (
                ended and receipt is None and now - row["sent_at"] > STEER_UNREAD_GRACE_S)
            if not unread or not ended:
                continue
            if run.get("status") not in QUEUE_SENDS_AFTER:
                if self.store.settle_steered(row["client_id"], "unused"):
                    self._steer_changed(row, "unused")
                    changed += 1
                continue
            target = self.store.openable_run_id(key) or run.get("run_id")
            try:
                # Keyed by the steer's own id: a restart between sending it and noting it never sends twice.
                got = self._once("fu-" + row["client_id"], lambda: self._task_message(
                    target, row["text"], None, None, client_id="fu-" + row["client_id"]), route="steer_follow_up",
                    page=row["page_session"], text=row["text"])
                if got.get("delivered_as") == "pending" and not got.get("run_id"):
                    if self.store.settle_steered(row["client_id"], "unused"):
                        self._steer_changed(row, "unused")
                        changed += 1
                    continue
            except Exception as exc:
                logger.warning("speakeasy: a steered message the task never read could not be resent (%s)",
                               type(exc).__name__)
                continue
            if self.store.settle_steered(row["client_id"], "follow_up", follow_up_run=got.get("run_id")):
                logger.info("speakeasy: a steered message the task never read went as a follow-up")
                self._steer_changed(row, "follow_up")
                changed += 1
        return changed

    def steered_for(self, keys: list[str], page_session: str | None = None) -> list[dict[str, Any]]:
        """What became of messages steered into this page's tasks, oldest first."""
        name = self.settings.get()["assistant_name"]
        now = time.time()
        out = []
        for row in self.store.steered_messages(keys, page_session):
            state = row["state"]
            if state == "sent":
                run = self.store.run_row(row["idem_key"]) or {}
                if run.get("status") in QUEUE_BEHIND and now - row["sent_at"] >= STEER_WAITING_AFTER_S:
                    state = "waiting"
            label = {"sent": "Sent to the running task",
                     "waiting": "Waiting for the current step to finish",
                     "seen": f"Seen by {name}",
                     "follow_up": "It finished first · sent as a follow-up",
                     "unused": "The task stopped before reading this"}[state]
            item: dict[str, Any] = {"client_id": row["client_id"], "text": row["text"], "at": row["sent_at"],
                                    "state": state, "label": label}
            if row["seen_at"]:
                item["seen_at"] = row["seen_at"]
            if row["follow_up_run"]:
                item["run_id"] = row["follow_up_run"]
            out.append(item)
        return out

    def drain_queued(self) -> int:
        """Send the next held message of every task that has completed or failed (one per task; the
        rest wait for the turn it starts). Run on each settle and on the idle check. Returns how many went."""
        if not self._drain_lock.acquire(blocking=False):
            return 0
        sent = 0
        try:
            done: set[str] = set()
            for row in self.store.queued_messages():
                watch = row["watch_key"]
                if watch in done:
                    continue
                done.add(watch)
                run = self.store.run_row(watch)
                if run is None:
                    continue
                if run["status"] not in QUEUE_SENDS_AFTER or not run.get("settled_at"):
                    continue  # still running, or stopped (kept, shown)
                if not self.store.claim_queued(row["client_id"]):
                    continue
                try:
                    self._send_held(row)
                    sent += 1
                except Exception as exc:
                    logger.warning("speakeasy: a queued message could not be sent yet (%s)", type(exc).__name__)
        finally:
            self._drain_lock.release()
        return sent

    def _once(self, client_id: str | None, send: Callable[[], dict[str, Any]], route: str = "message",
              page: str | None = None, text: str | None = None) -> dict[str, Any]:
        """Run ``send`` once per client_id, across restarts (store.message_receipts): a retry gets the
        first reply, with the same receipt_id. A send a restart cut off is never sent again (it may
        have gone): its retry is answered as pending. Every reply carries client_id and receipt_id
        (a send with no client_id gets a fresh receipt_id, kept only for its history row).
        *page*: the history page its user row shows on (else the session of the task it reached)."""
        send = M.identify_send(client_id, send)
        if client_id is None:
            cid = "srv_" + secrets.token_hex(8)
            receipt, _ = self.store.begin_receipt(cid, route, page, H.said_key(text) if text else None)
            token = _SERVER_RECEIPT.set(cid)
            try:
                reply = send()
            except Exception:
                self.store.drop_receipt(cid)
                raise
            finally:
                _SERVER_RECEIPT.reset(token)
            reply["receipt_id"] = receipt["receipt_id"]
            self.store.finish_receipt(cid, self._receipt_reply(reply), self._receipt_page(reply, page))
            return reply
        mine, event = self._claim_message(client_id)
        if not mine:
            event.wait(M.START_WAIT_S + 15)
            with self._message_lock:
                done = self._message_replies.get(client_id)
            if done is None or done[2] is None:
                raise ServiceError(409, "That message is still being sent. Try again in a moment.")
            return done[2]
        try:
            reply = self._once_durable(client_id, send, route, page, text)
        except Exception:
            with self._message_lock:
                self._message_replies.pop(client_id, None)  # a failed send may be retried with the same id
            event.set()
            raise
        with self._message_lock:
            self._message_replies[client_id] = (time.monotonic(), event, reply)
        event.set()
        return reply

    def _once_durable(self, client_id: str, send: Callable[[], dict[str, Any]], route: str,
                      page: str | None, text: str | None) -> dict[str, Any]:
        receipt, mine = self.store.begin_receipt(client_id, route, page, H.said_key(text) if text else None)
        if not mine:
            if receipt["state"] == "done" and receipt["reply"] is not None:
                return self._replayed(receipt)
            if receipt["state"] == "queued":
                held = self._queued_reply(client_id)
                if held is not None:
                    return held
            if receipt["stale"]:
                # Being sent when the service restarted: it may already have reached the task.
                raise ServiceError(409, "Hermes restarted before confirming this message. It won't send it twice. Check the conversation before sending it again.")
            raise ServiceError(409, "That message is still being sent. Try again in a moment.")
        try:
            reply = send()
        except Exception:
            self.store.drop_receipt(client_id)
            raise
        reply["client_id"] = client_id
        reply["receipt_id"] = receipt["receipt_id"]
        self.store.finish_receipt(client_id, self._receipt_reply(reply), self._receipt_page(reply, page))
        return reply

    @staticmethod
    def _receipt_reply(reply: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in reply.items() if k not in {"task", "attachments"}}

    def _receipt_page(self, reply: dict[str, Any], page: str | None) -> str | None:
        """The history page a sent message's user row shows on: the page it was sent from, else the
        session of the task that took it."""
        if page:
            return page
        if reply.get("session_id"):
            return reply["session_id"]
        key = self.store.key_for_run(reply["run_id"]) if reply.get("run_id") else None
        return self.store.session_for(key) if key else None

    def _replayed(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """The first reply again, for a retry (after a restart too), with the task as it is now."""
        reply = dict(receipt["reply"])
        reply["client_id"], reply["receipt_id"] = receipt["client_id"], receipt["receipt_id"]
        if receipt.get("delivered_as"):
            reply["delivered_as"] = receipt["delivered_as"]
        if reply.get("run_id") and "task" not in reply:
            task = self.store.work(reply["run_id"], assistant_name=self.settings.get()["assistant_name"])
            if task is not None:
                reply["task"] = task
        reply["replayed"] = True
        return reply

    def _resolver(self, client_id: str | None, text: str = "") -> Any:
        """For messages.deliver: a pending receipt learns where its message went."""
        if not client_id:
            return None

        def resolved(delivered_as: str) -> None:
            for _ in range(50):  # the reply may still be being written
                if (self.store.fail_thread_receipt(client_id, text, pending=True) if delivered_as == "failed"
                        else self.store.resolve_receipt(client_id, delivered_as)):
                    break
                receipt = self.store.receipt(client_id)
                if receipt is None or (receipt["state"] == "done" and receipt["delivered_as"] != "pending"):
                    break
                time.sleep(0.1)
        def run(delivered_as: str) -> None:
            threading.Thread(target=resolved, args=(delivered_as,), daemon=True).start()
        return run

    def start_job(self, body: dict[str, Any], device_id: str | None = None,
                  never_wait: bool = False, asked: str | None = None, earlier: str | None = None) -> dict[str, Any]:
        """``POST /voice/work``: a new job from text typed in the app, with no call (the plugin-update
        notice's Update button). It runs like a job started on a call, on the voiceless worker, never
        through routing, and shows on the board. Idempotent on client_id. *never_wait* (Home, in
        process only): not an edit, so it never waits behind another job on the same project.
        *asked* (Home, in process only): what the user typed, when *text* is the brief Home wrote;
        the job is named from it until the titler names it. *earlier* (Home, in process only): what Home
        already replied before the job started; the job says so plainly when its answer differs (SPK-563)."""
        if not isinstance(body, dict) or "text" not in body or not set(body) <= {
                "text", "source", "client_id", "attachments", "model", "reasoning", "agent", "project_id",
                "chat_replies"}:
            raise ServiceError(400, "Send the job as text.")
        chats = body.get("chat_replies", False)
        if not isinstance(chats, bool):
            raise ServiceError(400, "chat_replies must be true or false.")
        agent = self._body_agent(body)
        # ``project_id`` (old apps, SPK-254 Projects, removed in SPK-650) is accepted and ignored.
        choice = self._body_choice({k: v for k, v in body.items() if k not in {"agent", "project_id", "chat_replies"}})
        if agent:
            choice = {"agent": agent}  # another agent runs on its own model and level
        text, source, client_id = body.get("text"), body.get("source") or "typed", body.get("client_id")
        ids = self._attachment_ids(body)
        if isinstance(text, str) and not text.strip() and ids:
            text = LOOK_TEXT
        if not isinstance(text, str) or not text.strip():
            raise ServiceError(400, "The job is empty.")
        text = text.strip()
        if len(text) > M.MAX_TEXT:
            raise ServiceError(400, f"The job is too long (at most {M.MAX_TEXT} characters).")
        if source not in {"typed", "voice_message"}:
            raise ServiceError(400, "source must be typed or voice_message.")
        if client_id is not None and (not isinstance(client_id, str) or not ID_RE.fullmatch(client_id)):
            raise ServiceError(400, "client_id must be an id.")
        if chats and not ids and is_greeting(text):
            # "hi" from Home / New chat is plain chat, like a hello on a call (calls.py): no job, no run,
            # nothing on the board or Home. Only for apps that show the reply (`chat_replies` in the
            # body); the Mac, older phones and the Share extension still get the job they expect.
            logger.info("speakeasy: a typed greeting, no job started")
            return self._once(client_id, lambda: {"ok": True, "delivered_as": "chat", "reply": P.GREETING_TYPED,
                                                  "run_id": None, "task_id": None, "task": None, "session_id": None},
                              route="work", text=text)

        def start(staged: list[A.Attachment]) -> dict[str, Any]:
            return self._start_job(text, staged, choice=choice, new_chat=True, never_wait=never_wait, asked=asked,
                                   **({"earlier": earlier} if earlier else {}))

        return self._once(client_id, lambda: self._with_staged(device_id, ids, start), route="work", text=text)

    @staticmethod
    def _attachment_ids(body: dict[str, Any]) -> list[str]:
        ids = body.get("attachments")
        if ids is None:
            return []
        if (not isinstance(ids, list) or not all(isinstance(i, str) and ID_RE.fullmatch(i) for i in ids)
                or len(ids) > A.MAX_ATTACHMENTS):
            raise ServiceError(400, f"attachments must be up to {A.MAX_ATTACHMENTS} attachment ids.")
        return ids

    def _with_staged(self, device_id: str | None, ids: list[str],
                     send: Callable[[list[A.Attachment]], dict[str, Any]]) -> dict[str, Any]:
        """Claim this device's staged attachments for one message, all or nothing, and give them
        back if the message never went (a retry with the same ids may send them)."""
        if not ids:
            return send([])
        if device_id is None:
            raise ServiceError(404, "an attachment is gone; add it again", reason="unknown")
        try:
            staged = self.staged.claim(device_id, ids)
        except A.Refused as exc:
            raise self._refused(exc) from None
        try:
            reply = send(staged)
        except Exception:
            self.staged.restore(device_id, staged)
            raise
        reply["attachments"] = [{"id": a.id, "kind": a.kind, "name": a.name} for a in staged]
        logger.info("speakeasy: a typed message carried %d attachment(s)", len(staged))
        return reply

    def _start_job(self, text: str, staged: list[A.Attachment] | None = None, session_id: str | None = None,
                   context: str | None = None, link_to: str | None = None, choice: dict[str, Any] | None = None,
                   new_chat: bool = False, never_wait: bool = False, asked: str | None = None,
                   earlier: str | None = None) -> dict[str, Any]:
        """*link_to*: the chat session this job continues from a history page (store.history_links).
        *staged*: attachments claimed for this job (carried with its handoff). *choice*: the model /
        reasoning picked for it (models.parse_choice); a new chat (*new_chat*) keeps it as its own."""
        linked_agent = self.store.agent("session:" + link_to) if link_to and choice is None else None
        if linked_agent and linked_agent != self._own_agent():
            # A chat that lives on another profile (profile switching): its linked task runs there too.
            choice = {"agent": linked_agent}
        if choice is None and link_to:
            resolved, _ = self._next_choice(link_to)
            if resolved and (resolved.get("unavailable") or (resolved.get("model") and "/" not in resolved["model"])):
                raise ServiceError(409, "This conversation's model is unavailable or unknown. Choose a model before sending.", reason="model")
            choice = {k: resolved.get(k) for k in ("model", "reasoning")} if resolved else None
        worker = self.text_worker()
        future = asyncio.run_coroutine_threadsafe(
            M.start_job(worker, text, session_id=session_id, context=context, staged=staged or None,
                        choice=choice, never_wait=never_wait, asked=asked, earlier=earlier), worker.loop)
        try:
            got = future.result(M.START_WAIT_S + 10)
        except Exception as exc:
            logger.warning("speakeasy: a typed job could not start (%s)", type(exc).__name__)
            raise ServiceError(502, "I couldn't start that job. Try again.") from None
        with worker.interaction.lock:
            run = worker.interaction.runs.get(got["task_id"])
            key, run_id = (run.idem_key, run.run_id) if run else (None, None)
        run_id = (self.store.openable_run_id(key) if key else None) or run_id
        if key and link_to:
            self.store.link_history(key, link_to)
        if key and new_chat and choice and choice.get("agent"):
            own = self.store.session_for(key)
            if own:  # the chat this became lives on that agent: its later messages go there too
                self.store.set_agent("session:" + own, choice["agent"])
        if key and new_chat and choice and (choice.get("model") or choice.get("reasoning")):
            own = self.store.session_for(key)
            if own:  # "Use for this chat" on New chat: the chat it became keeps it
                self.store.set_model_choice("session:" + own, choice.get("model"), choice.get("reasoning"))
        task = self.store.work(idem_key=key, assistant_name=self.settings.get()["assistant_name"]) if key else None
        if task is not None:
            task["task_id"] = got["task_id"]
        if key:
            self.publish_all(key)
        logger.info("speakeasy: a typed job started with no call")
        # Its Hermes session id, known the moment it started (the history page it continues on): a New
        # chat page becomes that session at once, so its next message continues it instead of starting another.
        session = self.store.session_for(key) if key else None
        out = {"ok": True, "run_id": run_id, "task_id": got["task_id"], "task": task, "session_id": session,
               "delivered_as": "new_run"}
        if task is not None and task.get("status") == "waiting_on_task" and (task.get("waiting") or {}).get("name"):
            # Held behind another job on the same project (calls.wait_for_fence): Home says so.
            out["held"] = {"after": task["waiting"]["name"]}
        return out

    def _claim_message(self, client_id: str) -> tuple[bool, threading.Event]:
        now = time.monotonic()
        with self._message_lock:
            for cid, (at, _, reply) in list(self._message_replies.items()):
                if reply is not None and now - at > self.MESSAGE_REPLAY_S:
                    del self._message_replies[cid]
            found = self._message_replies.get(client_id)
            if found and found[2] and found[2].get("delivered_as") == "pending":
                # Re-read the durable outcome, which can change after the HTTP response.
                found = None
            if found is not None:
                return False, found[1]
            event = threading.Event()
            self._message_replies[client_id] = (now, event, None)
            return True, event

    def _message_target(self, run_id: str) -> tuple[str, dict[str, Any]]:
        """The task a message by run id goes to: (idem key, its row). A follow-up replaces its parent's
        row, so a message to the parent goes to the newest task of the same job."""
        key = self.store.key_for_run(run_id) or self.store.key_for_task(run_id)
        row = self.store.run_row(key) if key else None
        if row is None:
            raise ServiceError(404, "I couldn't find that task.")
        if row["dismissed"]:
            newer = self.store.newest_in_job(key)
            row = self.store.run_row(newer) if newer and newer != key else None
            if row is None:
                raise ServiceError(409, "That task was deleted, so it can't take messages.")
            key = row["idem_key"]
        if row["status"] in {"cancelled", "cancel_requested"}:
            raise ServiceError(409, "That task was cancelled, so it can't take messages. Start a new one instead.")
        if row["status"] == "rejected":
            raise ServiceError(409, "That task never started, so it can't take messages.")
        return key, row

    def _live_worker(self, key: str | None = None, interaction_id: str | None = None) -> Any:
        """The open call's worker: the one holding this task (key), else the call named, else any open
        call. None when no call is open."""
        with self.lock:
            live = list(self.interactions.values())
        def usable(i: Interaction) -> bool:
            w = i.worker
            return (w is not None and w.loop is not None and not w.loop.is_closed() and not i.call_closed
                    and not i.paused and i.successor is None)
        if key is not None:
            for interaction in live:
                with interaction.lock:
                    has = any(r.idem_key == key for r in interaction.runs.values())
                if has and usable(interaction):
                    return interaction.worker
            return None
        if interaction_id:
            found = self.interactions.get(interaction_id)
            if found is not None and usable(found.head()):
                return found.head().worker
        open_calls = [i for i in live if usable(i)]
        return open_calls[-1].worker if open_calls else None

    def text_worker(self) -> Any:
        """The voiceless worker for tasks whose call is gone (made on first use)."""
        with self._message_lock:
            if self._text_worker is None:
                self._text_worker = M.make_text_worker(self.rt)
            return self._text_worker

    def _task_message(self, run_id: str, text: str, interaction_id: str | None,
                      choice_task_id: str | None, staged: list[A.Attachment] | None = None,
                      client_id: str | None = None) -> dict[str, Any]:
        if interaction_id:
            self.interaction(interaction_id)  # 404 for an unknown call
        if staged and choice_task_id and choice_task_id.startswith("choice_"):
            raise ServiceError(409, "Pictures and files can't go with a spoken choice. Pick, then send them.",
                               reason="not_now")
        if choice_task_id and choice_task_id.startswith("choice_"):
            # A spoken choice's card ("Something else..."): only the voice that asked it can take it.
            worker = self._live_worker(interaction_id=interaction_id)
            if worker is None or choice_task_id not in worker.choice_tasks:
                raise ServiceError(409, "That question has closed. Say your answer instead.")
            asyncio.run_coroutine_threadsafe(M.deliver(worker, choice_task_id, text, choice_task_id),
                                             worker.loop).result(M.START_WAIT_S + 5)
            return {"ok": True, "run_id": None, "delivered_as": "answer", "task": None}
        key, row = self._message_target(run_id)
        worker = self._live_worker(key)
        if worker is None:
            worker = self.text_worker()
        with worker.interaction.lock:
            task_id = next((t for t, r in worker.interaction.runs.items() if r.idem_key == key), None)
        if task_id is None or worker is self._text_worker:
            task_id = M.adopt_row(worker, row)
        # Both task and history sends land here. Capture the key before a late delivery
        # outlives the request; client_id stays unchanged on the call and wire.
        receipt_key = client_id or _SERVER_RECEIPT.get()
        future = asyncio.run_coroutine_threadsafe(
            M.deliver(worker, task_id, text, staged=staged or None, resolved=self._resolver(receipt_key, text)), worker.loop)
        try:
            got = future.result(M.START_WAIT_S + 10)
        except LookupError:
            raise ServiceError(404, "I couldn't find that task.") from None
        except M.AttachmentsNotTaken:
            raise ServiceError(409, "That task is waiting on an approval. Answer it first, then send the "
                                    "pictures or files.", reason="not_now") from None
        except Exception as exc:
            logger.warning("speakeasy: a message to a task could not be delivered (%s)", type(exc).__name__)
            raise ServiceError(502, "I couldn't get that to the task. Try again.") from None
        if got["delivered_as"] == "failed":
            if receipt_key:
                self.store.fail_thread_receipt(receipt_key, text)
            raise ServiceError(502, "I couldn't get that to the task. Try again.", reason="thread_rejected")
        with worker.interaction.lock:
            run = worker.interaction.runs.get(got["task_id"])
            new_key, new_run = (run.idem_key, run.run_id) if run else (key, row["run_id"])
        # The id the apps open it by (GET /voice/work/{id}, the task feed): a run id Hermes refuses a
        # moment later (the task then runs in a chat thread) or no run id yet stays openable (aliases).
        new_run = self.store.openable_run_id(new_key) or new_run
        name = self.settings.get()["assistant_name"]
        task = self.store.work(idem_key=new_key, assistant_name=name)
        if task is not None:
            task["task_id"] = got["task_id"]
        name_for = M.name_for_key(self.store, key)
        call = self._live_worker(interaction_id=interaction_id)
        if call is not None:
            call.interaction.feed.publish("transcript", {"kind": "text", "role": "user", "source": "typed",
                                                      "text": text, "task_id": got["task_id"],
                                                      "run_id": new_run, "at": time.time(),
                                                      **({"client_id": client_id} if client_id else {})})
            asyncio.run_coroutine_threadsafe(self._note_message(call, name_for, text), call.loop)
        self.publish_all(new_key)
        logger.info("speakeasy: a typed message went to a task as a %s", got["delivered_as"])
        return {"ok": True, "run_id": new_run, "delivered_as": got["delivered_as"], "task": task}

    # -- models: which model works a chat, how hard it thinks (models.py, docs/API.md "Models") ------

    def _fetch_model_options(self) -> dict[str, Any]:
        fetch = getattr(self.agent, "model_options", None)
        if fetch is None:
            raise RuntimeError("this Hermes client can't list models")
        return fetch()

    def _hermes_reasoning(self) -> str | None:
        """The effort Hermes' own config runs at (agent.reasoning_effort), for "Default" labels."""
        # Hermes' own config reader: Hermes 0.23+ installs no longer ship PyYAML.
        data = S.hermes_config(self.home)
        value = (data.get("agent") or {}).get("reasoning_effort") if isinstance(data, dict) else None
        if value is False:
            return "none"
        value = str(value).strip().lower() if value not in (None, "") else None
        return value if value in MD.LEVELS else None

    def _warm_catalog(self) -> None:
        """Read the catalog in the background (never on a task's start path)."""
        if not self._catalog_warming.acquire(blocking=False):
            return

        def warm() -> None:
            try:
                self.catalog.raw()
            finally:
                self._catalog_warming.release()
        threading.Thread(target=warm, daemon=True, name="speakeasy-models").start()

    def _entries(self) -> dict[str, dict[str, Any]] | None:
        raw = self.catalog.peek()
        return self.catalog.entries(raw) if raw is not None else None

    def skills(self) -> dict[str, Any]:
        """``GET /voice/skills``: every skill a typed ``/command`` can invoke here (skills.catalog)."""
        return {"skills": SK.catalog()}

    def models(self, query: dict[str, str] | None = None) -> dict[str, Any]:
        """``GET /voice/models[?refresh=1]``: what the model chip offers (models.public)."""
        refresh = (query or {}).get("refresh") in {"1", "true"}
        try:
            served = self.store.last_default_served()
        except Exception:
            served = None
        return MD.public(self.catalog, self.settings.get(), refresh=refresh, served_default=served)

    def _body_choice(self, body: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return MD.parse_choice(body, lambda: self.catalog.entries(self.catalog.raw()))
        except MD.ChoiceError as exc:
            raise ServiceError(400, str(exc), reason="model") from None

    def _check_job_models(self, jobs: dict[str, Any]) -> None:
        picked = [jobs.get(k) for k in ("model", "fast_model", "smart_model") if isinstance(jobs.get(k), str) and jobs.get(k)]
        if not picked:
            return
        entries = self.catalog.entries(self.catalog.raw())
        if entries and any(m not in entries for m in picked):
            raise ServiceError(400, f"That model isn't one {self.agent_name} offers. Pick one from the list.", reason="model")

    def _save_chat_choice(self, session_id: str, choice: dict[str, Any]) -> None:
        canonical, _ = self._model_context(session_id)
        session_id = canonical or session_id
        old = self._chat_choice(session_id) or {}
        model = choice["model"] if "model" in choice else old.get("model")
        reasoning = choice["reasoning"] if "reasoning" in choice else old.get("reasoning")
        if "model" in choice and "reasoning" not in choice and model and reasoning:
            entries = self._entries()
            if entries and model in entries:  # a new model keeps the chat's level only if it takes it
                reasoning = MD.clamp(reasoning, entries[model]["reasoning_levels"])
        # Explicitly following the default differs from an imported session with no Speakeasy pick.
        self.store.set_model_choice("session:" + session_id, model or ("default" if reasoning is None else None), reasoning)

    def set_session_model(self, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``PUT /voice/history/{session_id}/model {model?, reasoning?}``: Use for this chat ("default" or
        null clears that half). The next message to the chat, its follow-ups and its linked tasks use it."""
        if not isinstance(body, dict) or not body or not set(body) <= {"model", "reasoning"}:
            raise ServiceError(400, "Send model and/or reasoning.")
        if not H.valid_session_id(session_id):
            raise ServiceError(404, "I couldn't find that conversation.")
        meta = self._sessions_for(session_id).session_meta(session_id)
        if meta is None:
            raise ServiceError(404, "I couldn't find that conversation.")
        choice = self._body_choice(body) or {}
        self._save_chat_choice(meta["id"], choice)
        name = self.settings.get()["assistant_name"]
        jobs = [w for w in (self.store.work(idem_key=k, assistant_name=name)
                            for k, _, _ in self.store.keys_for_session(meta["id"])[:3]) if w]
        logger.info("speakeasy: a chat's model choice changed")
        return {"ok": True, "session_id": meta["id"], **self._session_models(meta["id"], meta, jobs)}

    def _resolved(self, layers: list[tuple[str, dict[str, Any] | None]]) -> tuple[dict[str, Any] | None,
                                                                                    dict[str, dict[str, Any]] | None]:
        entries = self._entries()
        if entries is None:
            self._warm_catalog()
        return MD.resolve(layers, entries), entries

    def _default_layer(self) -> dict[str, Any]:
        """Speakeasy's saved job default (settings ``jobs.model`` / ``jobs.reasoning``). Home's chip
        reads this same function (``HomeChat.work_route``). A missing ``jobs`` section or key, or an
        empty value, is "no default": the run falls through to Hermes' own model."""
        try:
            jobs = self.settings.get().get("jobs")
        except Exception:
            jobs = None
        jobs = jobs if isinstance(jobs, dict) else {}
        model, reasoning = jobs.get("model"), jobs.get("reasoning")
        return {"model": model if isinstance(model, str) and model else None,
                "reasoning": reasoning if isinstance(reasoning, str) and reasoning else None}

    def _model_context(self, sid: str | None, idem: str | None = None) -> tuple[str | None, list[str]]:
        """Linked task pages are the same conversation; unrelated sessions stay independent."""
        keys = [idem] if idem else [k for k, _, _ in self.store.keys_for_session(sid)] if sid else []
        meta = H.session_meta(self.rt.state_db, sid) if sid else None
        if not keys and sid and meta and meta["source"] != "api_server":
            keys = list(reversed(self._continuations(sid)))
        chain = list(keys)
        for key in list(keys):
            for _ in range(6):
                key = self.store.parent_of(key)
                if not key or key in chain:
                    break
                chain.append(key)
        source = next((s for k in chain if (s := self.store.linked_source(k))), None)
        canonical = source or sid
        if canonical:
            meta = H.session_meta(self.rt.state_db, canonical)
            canonical = (meta.get("model_session_ids") or [meta["id"]])[0] if meta else canonical
        return canonical, chain

    def _chat_choice(self, canonical: str | None) -> dict[str, Any] | None:
        if not canonical:
            return None
        # Older builds saved picks on a linked child's id. Preserve the newest deliberate choice
        # from that conversation family; new writes use only its canonical identity.
        sessions = {canonical}
        meta = H.session_meta(self.rt.state_db, canonical)
        sessions.update((meta or {}).get("model_session_ids") or [])
        for source in list(sessions):
            for key in self.store.history_links(source):
                if sid := self.store.session_for(key):
                    sessions.add(sid)
        choices = [c for sid in sessions if (c := self.store.model_choice("session:" + sid))]
        return max(choices, key=lambda c: c["updated"]) if choices else None

    def _existing_route(self, model: str, provider: str | None, entries: dict[str, dict[str, Any]] | None,
                        raw: dict[str, Any] | None) -> str:
        """The catalog id an existing Hermes session ran on, from its recorded model and provider.

        Real Hermes records the serving provider as ``billing_provider`` ("custom" for every
        user-defined endpoint, whose catalog slugs are ``custom:<name>``), and one model name is often
        offered by several providers. Narrow by the recorded provider, then by Hermes' configured
        default provider; only a single remaining match qualifies. Anything else stays unresolved, so
        the send asks for a model instead of silently switching it."""
        if provider and model.startswith(provider + "/"):
            return model
        qualified = MD.make_id(provider, model) if provider else None
        if entries is None:
            return qualified or model
        if qualified and qualified in entries:
            return qualified
        if not provider and model in entries:
            return model
        matches = [mid for mid, e in entries.items() if e["model"] == model]
        if provider == "custom":
            matches = [mid for mid in matches if entries[mid]["provider"].startswith("custom:")]
        elif provider:
            matches = []  # the recorded provider doesn't offer it now: unavailable, never another route
        if len(matches) > 1:
            default = self.catalog.hermes_default(raw) if raw else None
            matches = [mid for mid in matches if mid == default] or matches
        if len(matches) == 1:
            return matches[0]
        return qualified or model

    def _next_choice(self, sid: str | None, *, idem: str | None = None, task_id: str | None = None,
                     request: str | None = None, call: dict[str, Any] | None = None
                     ) -> tuple[dict[str, Any] | None, str | None]:
        """One prediction/dispatch resolver. Explicit preferences are never replaced by served fallback.

        A chat pick newer than a task pick supersedes it; a newer task pick is local to that task.
        Existing Hermes sessions retain their known route before new-chat defaults. A bare model is
        qualified only by an unambiguous catalog match; unknown routes fail rather than silently switch.
        *call*: the New work model picked during the call that runs this task (``interaction:`` scope).
        Newer than the chat's and the task's own picks, it decides the task, a continued conversation
        too, in place of the conversation's own route (SPK-361).
        """
        canonical, chain = self._model_context(sid, idem)
        chat = self._chat_choice(canonical)
        raw = self.catalog.peek()
        entries = self.catalog.entries(raw) if raw is not None else None
        layers = []
        kind, _ = MD.voice_preset(request)
        if kind:
            preset = MD.presets(self.settings.get(), entries, self.catalog.hermes_default(raw) if raw else None)[kind]
            layers.append(("voice", {**preset, "preset": kind}))
        task_ids = [task_id] if task_id else []
        task_ids += [(self.store.run_row(k) or {}).get("delegation_id") for k in chain]
        tasks = [t for tid in task_ids if tid and (t := self.store.model_choice("task:" + tid))]
        task = max(tasks, key=lambda t: t["updated"]) if tasks else None
        picked = MD.call_pick(call, chat, task)
        if picked:
            layers.append(("call", {"model": None if picked["model"] == "default" else picked["model"],
                                    "reasoning": picked["reasoning"]}))
            # The call's pick stands in for the task's, the chat's and the conversation's own route.
            task, chat = None, None
        if task and (not chat or task["updated"] > chat["updated"]):
            layers.append(("task", task))
        follows_default = bool(picked) or bool(chat and chat.get("model") == "default")
        layers.append(("chat", None if follows_default else chat))
        for key in chain:
            earlier = self.store.run_model(key)
            if earlier and earlier.get("source") in {"voice", "task"} and not chat and not picked:
                layers.append((earlier["source"], earlier))
        meta = H.session_meta(self.rt.state_db, canonical) if canonical else None
        if not follows_default and not (chat or {}).get("model") and meta and meta.get("model"):
            model, provider = meta["model"], meta.get("model_provider")
            mid = self._existing_route(model, provider, entries, raw)
            layers.append(("existing", {"model": mid, "reasoning": meta.get("model_reasoning")}))
        # Persisted requested route is preferable to a fallback. Served evidence is the last resort.
        if not follows_default and (not meta or not meta.get("model")):
            for key in chain:
                record = self.store.run_model(key) or {}
                if record.get("model"):
                    layers.append(("existing", {"model": record["model"], "reasoning": record.get("reasoning")}))
                    break
                served = record.get("served") or {}
                if served.get("provider") and served.get("model"):
                    layers.append(("historical", {"model": MD.make_id(served["provider"], served["model"])}))
                    break
        # A conversation with no recorded model at all (older chats, many Discord/Telegram threads,
        # sessions from before Hermes recorded one) runs on the default with its effort, exactly as
        # build 69 did (SPK-228). Only a recorded route that is now unavailable or ambiguous asks.
        # An existing route with unknown effort must not borrow the new-chat effort.
        has_existing = any(layer and layer.get("model") for _, layer in layers)
        default = self._default_layer()
        if has_existing:
            default = {**default, "reasoning": None}
        layers.append(("default", default))
        choice = MD.resolve(layers, None)  # retain unknown/unavailable ids instead of falling through
        if choice and choice.get("model"):
            mid = choice["model"]
            if entries is not None and mid not in entries:
                choice["unavailable"] = True
            elif entries and choice.get("reasoning"):
                level = choice["reasoning"]
                if level not in entries[mid]["reasoning_levels"]:
                    choice["unavailable"] = True
        return choice, canonical

    def choose_model(self, task_id: str, idem: str, session_id: str | None, request: str | None
                     ) -> dict[str, Any] | None:
        """The overrides a run starts with (Runtime.choose_model): the voice phrase, the task's own pick,
        its chat's (or the chat a linked task continues), what its earlier turn ran on, the default.
        Records what was asked on the task; never reads the catalog on this path (it may be cold)."""
        canonical, chain = self._model_context(session_id, idem)
        sessions = list(dict.fromkeys(s for s in [session_id, canonical,
            *(self.store.linked_source(k) for k in [idem, *chain])] if s))
        agent = self._run_agent(task_id, idem, chain, sessions)
        if agent:
            # Other agents own their model routing; never validate against this profile's catalog.
            if session_id:
                self.store.set_agent("session:" + session_id, agent)
            return {"agent": agent}
        # A pick made during the call that runs this task (not text typed on a task's page, which
        # follows that page's chip). The typed text worker's interaction never gets one (SPK-361).
        interaction_id = (self.store.run_row(idem) or {}).get("interaction_id")
        call = (self.store.model_choice("interaction:" + interaction_id)
                if interaction_id and not M.is_message_id(task_id) else None)
        choice, _ = self._next_choice(session_id, idem=idem, task_id=task_id, request=request, call=call)
        if choice and (choice.get("unavailable") or (choice.get("model") and "/" not in choice["model"])):
            raise ServiceError(409, "This conversation's model is unavailable or unknown. Choose a model before sending.", reason="model")
        record: dict[str, Any] = {"model": (choice or {}).get("model"), "reasoning": (choice or {}).get("reasoning"),
                                  "source": (choice or {}).get("source") or "hermes"}
        if choice and choice.get("preset"):
            record["preset"] = choice["preset"]
        try:
            self.store.set_run_model(idem, record)
        except Exception:
            logger.debug("speakeasy: run model not recorded", exc_info=True)
        if choice:
            logger.info("speakeasy: a task runs on a chosen model (%s)", record["source"])
        return MD.run_fields(choice) or None

    # -- agents: which Hermes profile a chat talks to (agents.py) -------------------------------------

    def _own_agent(self) -> str:
        return AG.own_agent(self.home, self.settings.get().get("hermes_profile", ""))

    def _run_agent(self, task_id: str, idem: str, chain: list[str], sessions: list[str]) -> str | None:
        """The agent a run goes to: the one picked for its new chat, else its chat's, else its parent
        task's chat's. None = Speakeasy's own profile."""
        found = self.store.agent("task:" + task_id)
        for sid in sessions:
            found = found or self.store.agent("session:" + sid)
        for key in chain:
            parent = self.store.session_for(key)
            found = found or (self.store.agent("session:" + parent) if parent else None)
        if not found:
            # Profile switching: work a call started runs on the profile the call was started on.
            iid = self.store.interaction_of(idem) if hasattr(self.store, "interaction_of") else None
            found = self.store.agent("interaction:" + iid) if iid else None
        return found if found and found != self._own_agent() else None

    def _db_for(self, session_id: str | None) -> Path:
        """The state.db *session_id* lives in: its agent's for a chat on another profile."""
        agent = self.store.agent("session:" + session_id) if session_id else None
        if agent and agent != self._own_agent():
            return AG.state_db(self.home, agent)
        return self.rt.state_db

    def _adopt_view_session(self, session_id: str) -> None:
        """Profile switching: a conversation opened (or written to) while the app looks at another
        profile is that profile's when it lives in that profile's state.db and not in Speakeasy's own:
        recorded once, so its page reads from there and its next message runs there (with that
        profile's key). A session Speakeasy already knows keeps its recorded profile."""
        view = self.view()
        if not view or not H.valid_session_id(session_id) or self.store.agent("session:" + session_id):
            return
        if self._sessions_at(self.rt.state_db).session_meta(session_id):
            return
        if self._sessions_at(AG.state_db(self.home, view)).session_meta(session_id):
            self.store.set_agent("session:" + session_id, view)

    def agents(self) -> dict[str, Any]:
        """``GET /voice/agents``: the agent picker's list (agents.roster)."""
        return AG.roster(self.home, self.settings.get())

    def _body_agent(self, body: dict[str, Any]) -> str | None:
        agent = body.get("agent")
        if agent is None or agent == "":
            # Nothing picked: new work goes to the profile the app is looking at (profile switching).
            return self.view()
        if isinstance(agent, str) and agent == self.view():
            return agent   # the profile the app switched to (a served one, checked on the request)
        if not isinstance(agent, str) or agent not in AG.offered(self.home, self.settings.get()):
            raise ServiceError(400, "That agent isn't one you allowed on the Mac.", reason="agent")
        return None if agent == self._own_agent() else agent

    def _agent_info(self, sid: str) -> dict[str, Any] | None:
        agent = self.store.agent("session:" + sid)
        if not agent or agent == self._own_agent():
            return None
        return AG.describe(self.home, agent, self._own_agent())

    def describe_model(self, record: dict[str, Any] | None) -> dict[str, Any] | None:
        raw = self.catalog.peek()
        entries = self.catalog.entries(raw) if raw is not None else {}
        return MD.describe(record, entries, self.catalog.hermes_default(raw) if raw else None,
                           self.catalog.hermes_reasoning)

    def _session_models(self, sid: str, meta: dict[str, Any], jobs: list[dict[str, Any]]) -> dict[str, Any]:
        """``model`` (what did the chat's latest work), ``model_choice`` (its Use-for-this-chat pick, or
        null) and ``next_model`` (what the next message runs on) for a session page."""
        canonical, _ = self._model_context(sid)
        chat = self._chat_choice(canonical)
        did = next((j["model"] for j in jobs if isinstance(j.get("model"), dict)), None)
        if did is None and isinstance(meta.get("model"), str) and meta["model"]:
            # No Speakeasy task ran here: the model Hermes recorded for the session (no provider, no level).
            entries = self._entries() or {}
            found = next((mid for mid, e in entries.items() if e["model"] == meta["model"]), None)
            did = {"id": found or meta["model"], "name": entries[found]["name"] if found else MD.friendly_name(meta["model"]),
                   "provider": entries[found]["provider"] if found else "",
                   "provider_name": entries[found]["provider_name"] if found else "",
                   "reasoning": None, "reasoning_label": None, "source": "hermes", "served": True}
        choice, canonical = self._next_choice(sid)
        raw = self.catalog.peek()
        entries = self.catalog.entries(raw) if raw is not None else {}
        upcoming = MD.describe(choice, entries) if choice else MD.describe(
            {"source": "hermes"}, entries, self.catalog.hermes_default(raw) if raw else None,
            self.catalog.hermes_reasoning)
        if upcoming and choice:
            upcoming["unavailable"] = bool(choice.get("unavailable") or "/" not in upcoming["id"])
        return {"model": did, "next_model": upcoming, "model_session_id": canonical,
                "model_choice": {"model": chat.get("model"), "reasoning": chat.get("reasoning")} if chat and chat.get("model") != "default" else None}

    # -- history: every Hermes session, readable and writable by id (docs/API.md "History") ---------

    def _linked(self, session_id: str) -> H.Linked | None:
        keys = self.store.keys_for_session(session_id)
        if not keys:
            return None
        statuses = [status for _, _, status in keys[:8]]
        running = any(st in ACTIVE_RUN_STATES for st in statuses)
        needs_you = any(st in RS.ASKING for st in statuses)
        work = self.store.work(idem_key=keys[0][0], assistant_name=self.settings.get()["assistant_name"]) or {}
        title = (work.get("job") or {}).get("name") or work.get("title")
        needs_you = needs_you or self._open_question([k for k, _, _ in keys] + self._continuations(session_id)) is not None
        run_ids = [rid for rid in (r or self.store.openable_run_id(k) for k, r, _ in keys[:5]) if rid]
        current, ours = self._session_names(session_id)
        return H.Linked(keys=[k for k, _, _ in keys], name=title, running=running, needs_you=needs_you, run_ids=run_ids,
                        current=current, ours=ours, user_title=self.store.user_title(session_id))

    def _session_names(self, session_id: str) -> tuple[str | None, frozenset[str]]:
        """(the newest task's own name, every name Speakeasy may have given the session) (SPK-320).
        The newest name skips ones that name nothing ("Check the earlier task", "New chat"); a chat
        thread's name on a task that continued it is never Speakeasy's."""
        from .store import weak_job_name
        from .text import drop_names
        settings = self.settings.get()
        user, assistant = settings.get("user_name") or "", settings.get("assistant_name") or ""
        current, ours = None, set()
        for title, own, continued in self.store.task_names(session_id):
            for name in (own, None if continued else title):
                if not name:
                    continue
                for variant in (name, drop_names(name, user, assistant)):
                    if variant:
                        ours.add(H.title_key(variant))
            name = own or (None if continued else title)
            if current is None and name and name != CALLS.NEW_CHAT_TITLE and not weak_job_name(name):
                current = drop_names(name, user, assistant) or name
        return current, frozenset(ours)

    def _continuations(self, session_id: str) -> list[str]:
        """Linked tasks that continued this chat from a history page (idem keys, oldest first), with every
        later task in their sessions (a 2nd+ message's follow-up runs in the linked task's session)."""
        keys = self.store.history_links(session_id)
        out: list[str] = []
        for key in keys:
            out.append(key)
            linked = self.store.session_for(key)
            if linked:
                out += [k for k, _, _ in reversed(self.store.keys_for_session(linked)) if k not in keys]
        return list(dict.fromkeys(out))

    def _linked_with_continuations(self, session_id: str) -> H.Linked | None:
        """For the list: a chat continued from Speakeasy shows its linked tasks' state (running,
        needs you) without becoming a Speakeasy row."""
        own = self._linked(session_id)
        if own is not None:
            return own
        keys = self._continuations(session_id)
        if not keys:
            return None
        statuses = [(self.store.run_row(k) or {}).get("status") for k in keys[-4:]]
        return H.Linked(keys=[], name=None, running=any(st in ACTIVE_RUN_STATES for st in statuses),
                        needs_you=any(st in RS.ASKING for st in statuses)
                        or self._open_question(keys) is not None,
                        run_ids=[])

    # -- schedules: Hermes cron jobs (docs/API.md "Schedules") --------------------------------------
    def schedule_call(self, action: str, job_id: str | None = None, body: Any = None) -> dict[str, Any]:
        """One schedules action; Hermes' refusals come back as plain sentences with their status."""
        from .schedules import ScheduleError
        S = self.schedules
        calls = {
            "list": lambda: S.list(),
            "detail": lambda: S.detail(job_id or ""),
            "preview": lambda: S.preview(body or {}),
            "create": lambda: S.create(body or {}),
            "pause": lambda: S.pause(job_id or ""),
            "resume": lambda: S.resume(job_id or ""),
            "run": lambda: S.run_now(job_id or ""),
            "update": lambda: S.update(job_id or "", body or {}),
            "delete": lambda: S.delete(job_id or ""),
        }
        try:
            return calls[action]()
        except ScheduleError as exc:
            raise ServiceError(exc.status, exc.message) from None

    def board_call(self, slug: str | None = None) -> dict[str, Any]:
        """The Kanban boards (``slug`` None) or one board's columns; refusals as plain sentences."""
        from .kanban_board import BoardError
        try:
            return self.boards.list() if slug is None else self.boards.board(slug)
        except BoardError as exc:
            raise ServiceError(exc.status, exc.message) from None

    QUESTION_KEPT_S = 24 * 3600  # as long as the board keeps an unanswered decision (JobBoard.decisionKeptFor)
    QUESTION_GRACE_S = 5.0       # a message landing with the question itself isn't "moving on"
    QUESTION_SWEEP_S = 15.0

    def _open_question(self, keys: list[str], now: float | None = None) -> str | None:
        """The newest question a conversation still waits on (its idem key), else None."""
        open_keys = self._open_questions(keys, now)
        return open_keys[0] if open_keys else None

    def _open_questions(self, keys: list[str], now: float | None = None) -> list[str]:
        """The tasks whose question a conversation still waits on (idem keys, newest first). The single
        rule every surface uses (the list's Needs you, the session page's cards, the board): a question
        is open only while its recorded state is ``open`` (Store.close_question is the one way out),
        and each thread of work (a Hermes session) waits on its newest task's question only; two
        threads' questions are independent. A read never writes: the sweep (``sweep_questions``, on
        the idle loop) records what this hides (superseded, expired, moved on) and tells every client."""
        return [r["key"] for r in self._question_scan(keys, now)[0]]

    def _question_scan(self, keys: list[str], now: float | None = None
                       ) -> tuple[list[dict[str, Any]], list[tuple[str, str]]]:
        """(open rows newest first, [(key, close reason)] the sweep should record). Moved-on checks
        read the Hermes state DB, so only the sweep asks for them (``moved_on`` closes)."""
        rows = self.store.question_rows(list(dict.fromkeys(keys)))
        if not rows:
            return [], []
        now = time.time() if now is None else now
        answered = {r["question"] for r in rows if r["set_aside"] and r["question"]}
        groups: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            groups.setdefault(r["session_id"] or r["key"], []).append(r)
        out: list[dict[str, Any]] = []
        closes: list[tuple[str, str]] = []
        for group in groups.values():
            newest = max(group, key=lambda r: (r["created"], r["rowid"]))
            for r in group:
                if r.get("state", "open") != "open" or r["dismissed"]:
                    if r.get("state") == "open" and r["dismissed"]:
                        closes.append((r["key"], "superseded"))  # its row was replaced by a follow-up
                    continue
                if r is not newest:
                    closes.append((r["key"], "superseded"))  # a newer task of the same thread went on
                    continue
                if r["question"] in answered:
                    closes.append((r["key"], "answered"))  # the same question, answered on a twin
                    continue
                if now - r["created"] >= self.QUESTION_KEPT_S:
                    closes.append((r["key"], "expired"))
                    continue
                if r["status"] not in {"completed", "running", "working"}:
                    closes.append((r["key"], "expired"))  # its task failed or stopped: nothing to answer
                    continue
                out.append(r)
        out.sort(key=lambda r: (r["created"], r["rowid"]), reverse=True)
        return out, closes

    def _question_moved_on(self, row: dict[str, Any]) -> bool:
        """The conversation went on after this task asked: the user wrote in its own session again,
        or the chat it continued (a Discord/Telegram thread) has newer turns from either side."""
        after = row["settled"] + self.QUESTION_GRACE_S
        sid = row["session_id"]
        if sid and H.moved_on_after(self.rt.state_db, sid, after, replies=False):
            return True
        peers = [k for k, _, _ in self.store.keys_for_session(sid)] if sid else [row["key"]]
        sources = {s for s in (self.store.linked_source(k) for k in [row["key"], *peers]) if s}
        return any(H.moved_on_after(self.rt.state_db, s, after, replies=True) for s in sources)

    def _close_question(self, key: str, reason: str) -> bool:
        """Close a question (Store.close_question: the hook tells every client and withdraws the
        push) and refresh the boards of live calls."""
        if not self.store.close_question(key, reason):
            return False
        try:
            self._republish_all()
        except Exception:
            logger.debug("speakeasy: republish after a closed question failed", exc_info=True)
        return True

    def _settle_questions(self, keys: list[str]) -> int:
        """Record, through the one close path, every question among *keys* that is no longer open.
        The sweep runs it for each thread; a session page runs it for the thread it is about to show,
        so the page and every other device agree the moment the page loads."""
        still_open, closes = self._question_scan(keys)
        closes += [(r["key"], "moved_on") for r in still_open if self._question_moved_on(r)]
        return sum(bool(self.store.close_question(k, reason)) for k, reason in closes)

    def sweep_questions(self, force: bool = False) -> int:
        """Record every open question that is no longer open: replaced by a newer task of its thread
        (superseded), a day old or on a failed task (expired), or its conversation went on (moved on).
        Runs on the idle loop every IDLE_CHECK_S, so a card, the push and the Live Activity clear
        with no page open; read paths kick it too (throttled). Returns how many closed."""
        now = time.monotonic()
        last = self.__dict__.get("_question_sweep_at")
        if not force and last is not None and now - last < self.QUESTION_SWEEP_S:
            return 0
        self.__dict__["_question_sweep_at"] = now
        closed = 0
        try:
            seen: set[str] = set()
            for key in self.store.open_question_candidates(0.0):
                if key in seen:
                    continue
                sid = self.store.session_for(key)
                group = [k for k, _, _ in self.store.keys_for_session(sid)] if sid else [key]
                group = group or [key]
                seen.update(group)
                closed += self._settle_questions(group)
        except Exception:
            logger.warning("speakeasy: question sweep failed", exc_info=True)
        if closed:
            try:
                self._republish_all()
            except Exception:
                logger.debug("speakeasy: republish after the question sweep failed", exc_info=True)
        return closed

    def question_action(self, run_id: str, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/tasks/{run_id}/question/{dismiss|undo|answer}``: the ✕ on a decision card closes it
        on every device without telling the agent anything; ``undo`` (the toast's Undo) puts it back;
        ``answer`` ``{text, client_id?}`` is a tapped option or a typed answer, addressed by the run id
        alone, so it reaches the task from the board with no call open (``question_answer``)."""
        if action == "answer":
            return self.question_answer(run_id, body)
        if not ID_RE.fullmatch(run_id) or not isinstance(body, dict) or body:
            raise ServiceError(400, "body must be empty")
        key = self.store.key_for_run(run_id)
        if key is None:
            raise ServiceError(404, "task not found")
        if action == "dismiss":
            if not self._close_question(key, "dismissed"):
                raise ServiceError(409, "nothing is waiting on you there")
            return {"run_id": run_id, "question": "dismissed"}
        if not self.store.reopen_question(key):
            raise ServiceError(409, "that question can't come back")
        row = self.store.run_row(key) or {}
        events = getattr(self.rt, "history_events", None)
        if events is not None:
            events.publish("history_changed", {"run_id": run_id, "session_id": row.get("session_id")})
        self._republish_all()
        return {"run_id": run_id, "question": "open"}

    def question_answer(self, run_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The answer to one task's question, by run id. It goes to the task the same way a message
        typed on its page does (the follow-up that carries the answer, idempotent on client_id), and
        the question closes as answered on every device even when the task had already settled some
        other way (a tap on a card that just moved on is still the user's answer). 409 when the
        question was already answered; 404 for an unknown run."""
        if not ID_RE.fullmatch(run_id or "") or not isinstance(body, dict) or not set(body) <= {"text", "client_id"}:
            raise ServiceError(400, "Send the answer as text.")
        key = self.store.key_for_run(run_id)
        if key is None:
            raise ServiceError(404, "task not found")
        state = self.store.question_state(key)
        if state is None:
            raise ServiceError(409, "That task isn't asking anything.", reason="no_question")
        client_id = body.get("client_id")
        if client_id is not None and (not isinstance(client_id, str) or not ID_RE.fullmatch(client_id)):
            raise ServiceError(400, "client_id must be an id.")
        if state == "answered" and not self._sent_before(client_id):
            raise ServiceError(409, "That question was already answered.", reason="answered")
        got = self.task_message(run_id, {"text": body.get("text"), "source": "typed",
                                         **({"client_id": client_id} if client_id else {})})
        self.store.close_question(key, "answered", answer=body.get("text"))
        self._republish_all()
        return {**got, "question": "answered"}

    def _sent_before(self, client_id: str | None) -> bool:
        """A retry of a message already taken (same client_id): it gets the first reply again."""
        if not client_id:
            return False
        with self._message_lock:
            if client_id in self._message_replies:
                return True
        return self.store.receipt(client_id) is not None

    # Cached history replies: the apps poll an open page every few seconds and the list every ~12 s,
    # and state.db can be many GB. A reply is reused while nothing it depends on changed (H.fingerprint
    # of state.db + this store's revision), and the list at most LIST_CACHE_S (titles/archive set in
    # other Hermes apps don't add message rows).
    LIST_CACHE_S = 20.0
    SESSION_CACHE_S = 120.0
    _HISTORY_CACHE_MAX = 64

    # SPK-681: how long a request waits for an identical read already in flight before giving up
    # (the apps stop waiting well before this).
    HISTORY_FLIGHT_WAIT_S = 60.0

    def _cached(self, key: tuple[Any, ...], stamp: Any, ttl: float, build: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """A cached reply, or a fresh one. Single flight (SPK-681): while a read for the same key is
        running, an identical request waits for it and gets its reply instead of starting a second
        copy. On a busy gateway every copy competes for the same Python lock, so overlapping copies
        made each one slower (the apps poll, and a slow read was asked for again before it finished).
        A waiter's reply comes from a read that started at most one read's time before it asked."""
        cache = self.__dict__.setdefault("_history_cache", {})
        lock = self.__dict__.setdefault("_history_cache_lock", threading.Lock())
        flights = self.__dict__.setdefault("_history_flights", {})
        now = time.monotonic()
        if stamp is not None:
            with lock:
                hit = cache.get(key)
            if hit is not None and hit[0] == stamp and now - hit[1] < ttl:
                return copy.deepcopy(hit[2])
        with lock:
            flight = flights.get(key)
            leader = flight is None
            if leader:
                flight = flights[key] = {"done": threading.Event(), "reply": None, "error": None}
        if not leader:
            if not flight["done"].wait(self.HISTORY_FLIGHT_WAIT_S):
                raise ServiceError(503, "Your history is taking a while to read. Try again in a moment.")
            if flight["error"] is not None:
                raise flight["error"]
            return copy.deepcopy(flight["reply"])
        try:
            reply = build()
            flight["reply"] = copy.deepcopy(reply)
        except BaseException as exc:
            flight["error"] = exc
            raise
        finally:
            with lock:
                if flights.get(key) is flight:
                    del flights[key]
            flight["done"].set()
        if stamp is not None:
            with lock:
                cache[key] = (stamp, now, flight["reply"])   # never handed out: readers get copies
                while len(cache) > self._HISTORY_CACHE_MAX:
                    cache.pop(next(iter(cache)))
        return reply

    def _history_stamp(self) -> tuple[Any, ...]:
        """What the history watcher compares (one shared poll for every open stream, every
        HistoryEvents.POLL_S): Speakeasy's own store revision and state.db's newest message/session."""
        return (self.store.revision, self.sessions.fingerprint())

    def forget_history_cache(self) -> None:
        with self.__dict__.setdefault("_history_cache_lock", threading.Lock()):
            self.__dict__.setdefault("_history_cache", {}).clear()

    # -- Home (SPK-124, now.py) ---------------------------------------------------------------------
    def saved_call(self, interaction_id: str) -> dict[str, Any]:
        """Authenticated, read-only conversation from the private call log, not a chat session."""
        from .saved_calls import conversation
        logged = self.call_log.get(interaction_id)
        if logged is None:
            raise ServiceError(404, "This call is no longer saved on your Hermes.")
        return conversation(logged, self.store.call_written_answers(interaction_id))

    def now(self, query: dict[str, str], *, delivered: bool = True) -> dict[str, Any]:
        """``GET /voice/now?tz=<IANA zone>``: Home's one ordered list (now.py)."""
        from .store import SlowStatement
        tz = (query or {}).get("tz") or None
        try:
            # Bounded (SPK-465): a query that runs away is stopped and named in the log, and the app
            # gets an answer it can retry instead of a request that never returns.
            with self.store.statement_budget("Home's build"):
                self.sweep_questions()
                body = self.now_model.build(tz)
        except SlowStatement:
            raise ServiceError(503, "Home took too long to put together. Try again in a moment.") from None
        self._now_rev_sent = body["rev"]
        if delivered and getattr(self, "home_state", None) is not None:
            try:  # delivery timing: when a phone first gets a result after it lands on the stack
                self.home_state.note_fetched(((body.get("stack") or {}).get("items") or []))
            except Exception:  # noqa: BLE001 - a log line never breaks Home
                logger.debug("speakeasy: delivery timing failed", exc_info=True)
        return self._filter_now(body)

    def now_recent(self, query: dict[str, str]) -> dict[str, Any]:
        """``GET /voice/now/recent?tz=``: previous tasks for Home's Recent button."""
        return self.now_model.recent((query or {}).get("tz") or None)

    def _now_changed(self) -> None:
        """Publish ``now`` {rev} on the history feed when what Home shows changed."""
        try:
            with self.store.statement_budget("Home's change check"):
                rev = self.now_model.build(peek=True)["rev"]
        except Exception:
            logger.debug("speakeasy: Home's build failed", exc_info=True)
            return
        if rev != getattr(self, "_now_rev_published", None):
            self._now_rev_published = rev
            self.history_events.publish("now", {"rev": rev})
            logger.info("speakeasy: now.published rev=%s t=%.3f", str(rev)[:12], time.monotonic())

    def now_later(self, item_id: str, body: dict[str, Any], undo: bool = False) -> dict[str, Any]:
        """``POST /voice/now/{id}/later {until?: epoch, on_change?: true}``: off Home until then (or until
        it changes); ``DELETE`` brings it back now."""
        if undo:
            self.store.clear_later(item_id)
            self._now_changed()
            return {"ok": True, "id": item_id, "later": None}
        if not isinstance(body, dict) or not set(body) <= {"until", "on_change", "tz"}:
            raise ServiceError(400, "later takes until (a time) and/or on_change.")
        until, on_change = body.get("until"), body.get("on_change", False)
        if until is not None and (not isinstance(until, (int, float)) or isinstance(until, bool)
                                  or not time.time() < float(until) < time.time() + 30 * 86400):
            raise ServiceError(400, "until is a time in the next 30 days.")
        if not isinstance(on_change, bool) or (until is None and not on_change):
            raise ServiceError(400, "Say when: until, on_change, or both.")
        item = self.now_model.find(item_id, body.get("tz"))
        if item is None:
            raise ServiceError(404, "That isn't on Home any more.")
        self.store.set_later(item_id, None if until is None else float(until), on_change,
                             self.now_model.signature(item))
        self._now_changed()
        return {"ok": True, "id": item_id, "later": {"until": until, "on_change": on_change}}

    def now_clear_seen(self, body: dict[str, Any], undo: bool = False) -> dict[str, Any]:
        """``POST /voice/now/clear-seen``: every finished answer, seen or not, moves to Earlier now
        (Home's Clear). ``DELETE`` undoes the last Clear. Shared by every device."""
        if body:
            raise ServiceError(400, "body must be empty")
        if undo:
            prev = self.store.get_meta("now_cleared_prev")
            if prev is not None:
                self.store.set_meta("now_cleared_at", prev)
            self._now_changed()
            return {"ok": True, "undone": prev is not None}
        before = self.now_model.build(peek=True)
        self.store.set_meta("now_cleared_prev", self.store.get_meta("now_cleared_at") or "0")
        self.store.set_meta("now_cleared_at", repr(time.time()))
        moved = sum(1 + int(i.get("folded") or 0) for i in before["items"] if i["kind"] in {"seen_answer", "new_answer"})
        moved += int(((before.get("earlier") or {}).get("today") or {}).get("count") or 0)
        self._now_changed()
        return {"ok": True, "moved": moved, "undo": True}

    def now_dismiss(self, item_id: str, body: dict[str, Any], undo: bool = False) -> dict[str, Any]:
        """``POST /voice/now/{id}/dismiss``: the card moves to Earlier on every device (nothing is
        deleted; it comes back if it changes: a new answer or a new question). ``DELETE`` undoes."""
        if body:
            raise ServiceError(400, "body must be empty")
        model = self.now_model
        marks = model.dismissed()
        if undo:
            marks.pop(item_id, None)
            model.set_dismissed(marks)
            self._now_changed()
            return {"ok": True, "id": item_id, "dismissed": False}
        item = model.find(item_id)
        if item is None:
            raise ServiceError(404, "That card isn't on Home.")
        marks[item_id] = {"sig": model.dismiss_signature(item), "at": time.time()}
        model.set_dismissed(marks)
        self.home_state.dismiss_for_item(item_id)   # b73: an older app's swipe is a Home dismiss of its stack item
        self._now_changed()
        return {"ok": True, "id": item_id, "dismissed": True}

    def now_retry(self, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """Restart a currently visible stopped card. Never send into the old conversation."""
        if body:
            raise ServiceError(400, 'Expected an empty request.')
        with self._retry_lock:
            item = self.now_model.find(item_id)
            if not item or not item.get('now_retry'):
                raise ServiceError(409, 'That stopped job is no longer available.')
            jobs = []
            for member in item.get('group') or [item]:
                run = member.get('run_id')
                key = self.store.key_for_run(run) if run else None
                request = self.store.request_text(key) if key else None
                if not request or not request.strip() or self.store.run_status(key) not in ('failed', 'interrupted'):
                    raise ServiceError(409, 'This job no longer has a request I can retry.')
                jobs.append((key, request))
            started = []
            for key, request in jobs:
                if self.store.run_status(key) not in ('failed', 'interrupted'):
                    raise ServiceError(409, 'The job changed. Check Work before retrying.')
                result = self._start_job(request)
                child = self.store.key_for_run(result['run_id']) if result.get('run_id') else None
                if not child or child == key:
                    raise ServiceError(502, 'Could not confirm the new job. Check Work before retrying.')
                self.store.set_parent(child, key)
                self.store.mark_seen(key)
                self._now_changed()
                started.append({'run_id': result['run_id'], 'session_id': result.get('session_id')})
            return {'ok': True, 'id': item_id, 'started': started}

    def now_answer(self, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/now/{id}/answer {option_id} | {text}``: one way to answer a question card,
        on a call or not. A live call that holds the task takes it as the call's answer (the voice
        hears it); otherwise it goes to the task that asked, in its own conversation."""
        from . import now as N
        if not isinstance(body, dict) or len(body) != 1 or not ({"option_id"} == set(body) or {"text"} == set(body)):
            raise ServiceError(400, "Send option_id or text.")
        item = self.now_model.find(item_id)
        # Guard the card's shape before reading it: a call recap has no kind (SPK-221 used to turn
        # that into a 500). Anything that isn't an open question card is the same clean 404, with no
        # task submitted and no answer recorded.
        if item is None:
            raise ServiceError(404, "That question has closed.")
        raw_q = item.get("question")
        question: dict[str, Any] = raw_q if isinstance(raw_q, dict) else {}
        # A Hermes approval (a command waiting on your OK) is answered by /approval; a task's own
        # approvable decision (now.public_question) is drawn as one and answered either way.
        if item.get("kind") != "question" or (question.get("shape") == "approval" and not question.get("approvable")):
            raise ServiceError(404, "That question has closed.")
        text = N.option_text(item, body["option_id"]) if "option_id" in body else body.get("text")
        if not isinstance(text, str) or not text.strip() or len(text) > M.MAX_TEXT:
            raise ServiceError(400, "That isn't one of its answers.")
        run_id = item["run_id"]
        key = self.store.key_for_run(run_id)
        with self.lock:
            live = list(self.interactions.values())
        for interaction in live:
            with interaction.lock:
                task_id = next((t for t, r in interaction.runs.items() if r.idem_key == key), None)
            worker = interaction.worker
            if task_id is None or interaction.call_closed or worker is None or worker.loop is None \
                    or worker.loop.is_closed():
                continue
            sent = asyncio.run_coroutine_threadsafe(worker.answer(task_id, text.strip()[:400]), worker.loop).result(15)
            if sent:
                self.home_state.dealt_with(item_id=item_id)   # b73: answered, so it leaves the stack
                self._now_changed()
                return {"ok": True, "id": item_id, "via": "call", "interaction_id": interaction.interaction_id}
        got = self.history_message(item["session_id"], {"text": text.strip(), "answers": run_id})
        self.home_state.dealt_with(item_id=item_id, started_run=got.get("run_id"))
        self._now_changed()
        return {"ok": True, "id": item_id, "via": "conversation", **{k: got[k] for k in ("run_id", "delivered_as") if k in got}}

    def now_approval(self, item_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/now/{id}/approval {choice: once|session|deny}``: the approval a card waits on."""
        if not isinstance(body, dict) or set(body) != {"choice"}:
            raise ServiceError(400, "Send a choice of once, session or deny.")
        item = self.now_model.find(item_id)
        if item is None or (item.get("question") or {}).get("shape") != "approval":
            raise ServiceError(409, "That approval has closed.")
        question = item["question"]
        if question.get("approvable"):
            # A task's approvable decision drawn as an approval: allow = its recommended answer,
            # don't = "no" in the task's own conversation (one answer path: now_answer).
            if body["choice"] not in {"once", "session", "deny"}:
                raise ServiceError(400, "Send a choice of once, session or deny.")
            approve = question.get("approve") or {}
            if body["choice"] == "deny":
                got = self.now_answer(item_id, {"text": DONT_APPROVE_TEXT})
            elif approve.get("option_id"):
                got = self.now_answer(item_id, {"option_id": approve["option_id"]})
            else:
                raise ServiceError(409, "That approval has closed.")
            return {**got, "choice": "deny" if body["choice"] == "deny" else "once"}
        key = self.store.key_for_run(item["run_id"])
        session = (self.store.run_row(key) or {}).get("session_id") if key else None
        if not session:
            raise ServiceError(409, "That approval has closed.")
        got = self.history_approval(session, {"run_id": item["run_id"], "choice": body["choice"]})
        self._now_changed()
        self.home_state.dealt_with(item_id=item_id)   # b73: decided, so it leaves the stack
        return {**got, "id": item_id}

    def history(self, query: dict[str, str], for_now: bool = False) -> dict[str, Any]:
        """``GET /voice/history?cursor=&q=&source=&limit=`` (and Earlier's ``kinds=``, ``exclude_now=``).
        *for_now*: Home's own read of the list (no ``on_now`` marks: those come from Home)."""
        self.sweep_questions()
        args = tuple(sorted((k, str(v)) for k, v in (query or {}).items())) + (("\x00view", repr(_VIEW.get())),)
        stamp = self.sessions.fingerprint()
        view = self.view()
        if stamp is not None and view:
            stamp = (stamp, view, H.fingerprint(AG.state_db(self.home, view)))
        if stamp is not None:
            for agent, ids in sorted(self._other_agent_sessions().items()):
                stamp = (stamp, agent, H.fingerprint(AG.state_db(self.home, agent), sorted(ids)))
        return self._cached(("list", args, for_now), None if stamp is None else (stamp, self.store.revision),
                            self.LIST_CACHE_S, lambda: self._history(query, for_now))

    def _other_agent_sessions(self) -> dict[str, set[str]]:
        """{agent: its chat session ids} for chats Speakeasy started on other Hermes profiles."""
        own, out = self._own_agent(), {}
        for sid, agent in self.store.agent_sessions().items():
            if agent != own:
                out.setdefault(agent, set()).add(sid)
        return out

    def _history(self, query: dict[str, str], for_now: bool = False) -> dict[str, Any]:
        return self._history_raw(query, for_now)

    def _history_raw(self, query: dict[str, str], for_now: bool = False) -> dict[str, Any]:
        if self._view_strict() and not for_now:
            # Profile switching: Chats holds the conversations of the profile the app looks at.
            view = self.view()
            if view is None:
                return self._history_one(query, self.rt.state_db, None, for_now)
            page = self._history_one(query, AG.state_db(self.home, view), None, for_now)
            info = AG.describe(self.home, view, self._own_agent())
            page["sessions"] = [{**r, "agent": info} for r in page["sessions"]]
            return page
        page = self._history_one(query, self.rt.state_db, None, for_now)
        others = self._other_agent_sessions()
        if not others:
            return page
        # Chats on other agents live in those profiles' state.db: list them in the same feed, by time.
        limit = max(1, min(int(query.get("limit") or H.PAGE), H.MAX_PAGE))
        rows, more = list(page["sessions"]), page["next_cursor"] is not None
        for agent, ids in sorted(others.items()):
            got = self._history_one(query, AG.state_db(self.home, agent), ids, for_now)
            info = AG.describe(self.home, agent, self._own_agent())
            rows += [{**r, "agent": info} for r in got["sessions"]]
            more = more or got["next_cursor"] is not None
        first = not query.get("cursor")
        pins = first and query.get("kinds") is None  # Earlier (kinds) has no pins
        rows.sort(key=lambda r: (not (pins and r.get("pinned")), -float(r.get("last_activity") or 0), r["id"]),
                  reverse=False)
        kept = rows[:limit]
        tail = next((r for r in reversed(kept) if not (pins and r.get("pinned"))), None)
        more = more or len(rows) > limit
        page["sessions"] = kept
        page["next_cursor"] = f"{float(tail['last_activity'] or 0)!r}|{tail['id']}" if more and tail else page["next_cursor"]
        return page

    def _history_one(self, query: dict[str, str], state_db: Path, only: set[str] | None,
                     for_now: bool = False) -> dict[str, Any]:
        try:
            limit = int(query.get("limit") or H.PAGE)
        except ValueError:
            raise ServiceError(400, "limit must be a number") from None
        q = (query.get("q") or "").strip()[:200]
        try:
            kinds = H.parse_kinds(query.get("kinds"))
            return self._sessions_at(state_db).list_sessions(cursor=query.get("cursor") or None, q=q, source=query.get("source") or "",
                                   limit=limit, linked=self._linked_with_continuations,
                                   speakeasy_ids=self.store.speakeasy_sessions, folded=self.store.folded_sessions,
                                   marks=self.store.session_marks, only=only,
                                   archived=str(query.get("archived") or "") in {"1", "true"},
                                   automated=str(query.get("automated") or "") not in {"0", "false", "hide"},
                                   hide=[k.strip() for k in str(query.get("hide") or "").split(",") if k.strip()],
                                   helpers=str(query.get("helpers") or "") in {"1", "true", "show"},
                                   include_archived=(None if query.get("include_archived") in (None, "")
                                                     else str(query.get("include_archived")) in {"1", "true"}),
                                   kinds=kinds, on_now=None if for_now or kinds is None else self.now_model.sessions_on_now,
                                   exclude_now=not for_now and str(query.get("exclude_now") or "") in {"1", "true"})
        except H.HistoryError as exc:
            raise ServiceError(exc.status, exc.message) from None

    def history_session(self, session_id: str, query: dict[str, str]) -> dict[str, Any]:
        """``GET /voice/history/{session_id}?before=``: the conversation, its Speakeasy tasks (with their
        approval/question cards and helpers) and messages sent from the app that are still on their way."""
        if not H.valid_session_id(session_id):
            raise ServiceError(404, "I couldn't find that conversation.")
        self._adopt_view_session(session_id)
        linked = [s for s in (self.store.session_for(k) for k in self._continuations(session_id)) if s]
        stamp = self._sessions_for(session_id).fingerprint([session_id, *linked])
        return self._cached(("session", session_id, str((query or {}).get("before") or "")),
                            None if stamp is None else (stamp, self.store.revision, self._approvals_stamp(),
                                                        CU.stamp([session_id, self.store._compression_tip(session_id), *linked])),
                            self.SESSION_CACHE_S, lambda: self._history_session(session_id, query))

    def _approvals_stamp(self) -> tuple[Any, ...]:
        """Approvals live in the workers (an open call's or the voiceless one): which are waiting now."""
        with self.lock:
            workers = [i.worker for i in self.interactions.values() if i.worker is not None]
        if self._text_worker is not None:
            workers.append(self._text_worker)
        out = []
        for worker in workers:
            try:
                out += [(task_id, run.run_id) for task_id, run in worker.pending_approvals()]
            except Exception:
                return (time.monotonic(),)  # can't tell: never reuse
        return tuple(sorted(out))

    def _history_session(self, session_id: str, query: dict[str, str]) -> dict[str, Any]:
        meta = self._sessions_for(session_id).session_meta(session_id)
        if meta is None:
            raise ServiceError(404, "I couldn't find that conversation.")
        sid = meta["id"]
        try:
            before = int(query["before"]) if query.get("before") else None
        except ValueError:
            raise ServiceError(400, "before must be a number") from None
        try:
            page = self._sessions_for(sid).session_messages(sid, before=before, run_lookup=self.store.reply_model_runs)
        except H.HistoryError as exc:
            raise ServiceError(exc.status, exc.message) from None
        link = self._linked(sid)
        own = self._speakeasy_owned(meta, link)
        name = self.settings.get()["assistant_name"]
        keys = list(link.keys) if link else []
        entries = page["entries"]
        continued = [] if own else self._continuations(sid)
        if continued:
            # The chat's own messages and what was said to it from Speakeasy (its linked tasks'
            # sessions), merged by time so the page reads as one conversation and ends with the newest
            # message. Each linked entry shows on the one page whose span holds it. Never posted to the chat.
            more: list[dict[str, Any]] = []
            seen: set[str] = set()
            for key in continued:
                linked_sid = self.store.session_for(key)
                if linked_sid and linked_sid not in seen:
                    seen.add(linked_sid)
                    try:
                        got = self._sessions_for(linked_sid).session_messages(linked_sid, run_lookup=self.store.reply_model_runs)["entries"]
                    except H.HistoryError:
                        got = []
                    more += [{**e, "id": f"{linked_sid[-6:]}-{e['id']}"} for e in got]
            lower = self._sessions_for(sid).message_time(page["before"]) if page["has_more"] else None
            upper = self._sessions_for(sid).message_time(before) if before is not None else None
            if before is not None and upper is None:
                more = []  # can't place this page's span: linked entries stay on the newest page
            entries = H.merge_linked(entries, more, lower=lower, upper=upper)
        if continued and before is None:
            keys = list(reversed(continued)) + keys
        said = self._voice_said(sid)
        if said:
            voiced = [e for e in entries if e.get("kind") == "user" and H.said_key(e.get("text") or "") in said]
            pairs = self._pair_voice_clips(sid, voiced)
            ids = {id(e) for e in voiced}
            entries = [self._voice_entry(e, pairs.get(str(e.get("id")))) if id(e) in ids else e for e in entries]
        entries = self._bind_sent_rows(sid, entries)
        entries = self._thread_files(sid, entries)
        typed = self._typed_requests(list(dict.fromkeys(continued + keys)))
        if typed:
            # A message typed in the app with no call is never "From a call" (its task's brief may still
            # carry the call header: tasks started before 0.3.38 did).
            entries = [{k: v for k, v in e.items() if k != "call"}
                       if e.get("call") and H.said_key(e.get("text") or "") in typed else e for e in entries]
        if self._settle_questions(keys):
            self._republish_all()
        open_keys = set(self._open_questions(keys))
        jobs = []
        for key in keys[:8]:
            work = self.store.work(idem_key=key, assistant_name=name, activity_detail=True)
            if work is not None:
                if (work.get("result") or {}).get("question"):
                    # One source of truth for which question still waits (_open_question): every other
                    # task's question reads as handled, so an answered card never shows again and the
                    # same question asked by two tasks shows once. (set_aside: what older apps read.)
                    work["question_open"] = key in open_keys
                    if key not in open_keys:
                        work["set_aside"] = True
                jobs.append(work)
        running = any(j.get("status") in ACTIVE_RUN_STATES for j in jobs)
        # No Speakeasy task carrying the live line (a Kanban worker, a chat mid-turn): its own steps do.
        live = H.session_live(self.rt.state_db, sid, entries) if not running and before is None else None
        if not running and not live and before is None and H.background_waiting(
                [sid, self.store._compression_tip(sid), *(self.store.session_for(k) for k in keys)]):
            # SPK-698: the turn ended but a background job it started will report back; the chat's work
            # stays live (the app never shows it as done) until it does.
            live = {"now": H.BACKGROUND_WAIT_LINE}
        title = H.shown_title(sid, meta.get("title"), link) or (meta.get("title") or "").strip() or (link.name if link else None)
        first_user = next((e["text"] for e in page["entries"] if e["kind"] == "user"), None)
        needs_you = (any(j.get("status") in RS.ASKING for j in jobs)
                     or bool(open_keys)
                     # SPK-522: an approval card waiting on its Post / Send / Buy button.
                     or any(isinstance(v, dict) and v.get("kind") == "confirm" and v.get("state", "pending") == "pending"
                            for j in jobs for v in (j.get("result") or {}).get("views") or []))
        return {"session": H.with_place({
            "id": sid, "title": H.tidy_title(title) if title else (
                H.tidy_title(H.preview_text(first_user, 60)) if first_user else "Untitled conversation"),
            "source": "speakeasy" if own else meta["source"],
            "source_label": H.source_label(meta["source"], meta.get("display_name"), meta.get("chat_type"), own),
            "state": "needs_you" if needs_you else ("running" if running or live else "idle"),
            **({"live": live} if live else {}),
            **({"automated": True} if meta["source"] in (*H.AUTOMATED_SOURCES, H.HELPER_SOURCE) and not own else {}),
            "send_via": "task" if own and link else ("session_job" if meta["source"] == "api_server" else "linked"),
            **({"archived": True} if meta.get("archived") else {}),
            **({"pinned": True} if (self.store.session_marks().get(sid) or {}).get("pinned") else {}),
            "entries": entries, "has_more": page["has_more"], "before": page["before"],
            "jobs": jobs, "approvals": self._session_approvals(keys), **self._session_models(sid, meta, jobs),
            "queued": self.queued_for(keys, sid), "steered": self.steered_for(keys, sid),
            **({"agent": agent} if (agent := self._agent_info(sid)) else {}),
            **self._session_usage(sid, continued), **self._session_context(sid, continued)}, None if own else meta.get("place"))}

    def _session_context(self, sid: str, continued: list[str]) -> dict[str, Any]:
        """``context``: which model answered this conversation's latest call and how full its context
        was (context_use.py; the chat's newest compression segment or a linked Speakeasy follow-up,
        whichever ran last). Absent until a model call was seen after this plugin version loaded."""
        try:
            ids = [sid, self.store._compression_tip(sid)]
            ids += [s for s in (self.store.session_for(k) for k in continued) if s]
            rec = CU.newest(ids) or next(
                (r for r in sorted((self.store.context_record(i) or {} for i in dict.fromkeys(ids)),
                                   key=lambda r: -(r.get("at") or 0)) if r), None)
            got = CU.describe(rec, name_for=MD.friendly_name)
        except Exception:
            logger.debug("speakeasy: context read failed", exc_info=True)
            got = None
        return {"context": got} if got else {}

    def _session_usage(self, sid: str, continued: list[str]) -> dict[str, Any]:
        """``usage``: what this conversation used (tokens, an estimated cost), its helpers and a
        continued chat's Speakeasy follow-ups included (usage.py). Absent when nothing was recorded."""
        linked = [s for s in (self.store.session_for(k) for k in continued) if s]
        try:
            got = U.session_usage(self._db_for(sid), sid, linked, name_for=MD.friendly_name)
        except Exception:  # never fail a page over its usage line
            logger.warning("speakeasy: usage read failed", exc_info=True)
            got = None
        return {"usage": got} if got else {}

    @staticmethod
    def _speakeasy_owned(meta: dict[str, Any], link: H.Linked | None) -> bool:
        """Speakeasy's own session: an API-server session one of its tasks ran in. A chat thread a task
        continued stays the platform's (a message to it must never be posted back there)."""
        return meta["source"] == "api_server" and (link is not None or meta["id"].startswith(H.SPEAKEASY_PREFIX))

    def history_message(self, session_id: str, body: dict[str, Any], device_id: str | None = None) -> dict[str, Any]:
        """``POST /voice/history/{session_id}/message {text, client_id?, attachments?}``: to that session by
        id, never routed. A Speakeasy task's session: task_messages (steer, answer or follow-up run).
        Another API-server session: a new job in it. Anything else (a chat): a Speakeasy task linked to it,
        seeded with its recent messages; the reply shows in Speakeasy and nothing is posted to the chat.
        ``attachments``: ids this device staged, claimed all or nothing and given back if the send fails
        (exactly as on /voice/work[/{id}/message])."""
        if not isinstance(body, dict) or "text" not in body or not set(body) <= {
                "text", "client_id", "source", "attachments", "model", "reasoning", "answers", "mode"}:
            raise ServiceError(400, "Send the message as text.")
        mode = self._message_mode(body)
        self._adopt_view_session(session_id)
        choice = self._body_choice(body)
        text, client_id = body.get("text"), body.get("client_id")
        if (body.get("source") or "typed") not in {"typed", "voice_message"}:
            raise ServiceError(400, "source must be typed or voice_message.")
        ids = self._attachment_ids(body)
        if isinstance(text, str) and not text.strip() and ids:
            text = LOOK_TEXT
        if not isinstance(text, str) or not text.strip():
            raise ServiceError(400, "The message is empty.")
        text = text.strip()
        if len(text) > M.MAX_TEXT:
            raise ServiceError(400, f"The message is too long (at most {M.MAX_TEXT} characters).")
        if client_id is not None and (not isinstance(client_id, str) or not ID_RE.fullmatch(client_id)):
            raise ServiceError(400, "client_id must be an id.")
        if not H.valid_session_id(session_id):
            raise ServiceError(404, "I couldn't find that conversation.")
        meta = self._sessions_for(session_id).session_meta(session_id)
        if meta is None:
            raise ServiceError(404, "I couldn't find that conversation.")
        if choice is not None and self._agent_info(meta["id"]) is None:
            self._save_chat_choice(meta["id"], choice)  # a message carrying a choice: Use for this chat
        voice = body.get("source") == "voice_message"
        answers = body.get("answers")
        if answers is not None and (not isinstance(answers, str) or not ID_RE.fullmatch(answers)):
            raise ServiceError(400, "answers must be a task's run id.")

        if not answers and not ids and C_.typed_approval(text):
            label = self._pending_confirm_label(meta["id"])
            if label is not None:
                # SPK-522: a typed "Approve" can't stand in for the card's exact-preview approval.
                # Say so here, at once, instead of sending the task a word it must refuse.
                raise ServiceError(409, f"A typed approval doesn't count for this. Tap {label} on the "
                                        "approval card in this chat.", reason="approve_on_card")
        if mode == "queue" and not answers:
            held = self._queued_reply(client_id) if client_id else None
            if held is not None:
                return held
            busy = self._session_running_key(meta)
            if busy is not None:
                if ids:
                    raise ServiceError(409, "Pictures and files can't wait for the task to finish. Send them "
                                            "now, or add them when it's done.", reason="not_now")
                held = self._queue(client_id, "session", meta["id"], meta["id"], busy, text)
                if voice:
                    self._note_voice_message(meta["id"], text)
                return held

        def deliver(staged: list[A.Attachment] | None) -> dict[str, Any]:
            got = (self._answer_question(meta, answers, text, staged, client_id=client_id) if answers
                   else self._history_message(meta, text, staged, client_id=client_id))
            if voice:
                self._note_voice_message(meta["id"], text)
            return got
        got = self._once(client_id, lambda: self._with_staged(device_id, ids, deliver), route="history",
                         page=meta["id"], text=text)
        self._note_steered(client_id, got, meta["id"], text)
        return got

    _VOICE_SAID_KEEP = 60

    def _pending_confirm_label(self, session_id: str) -> str | None:
        """The Approve words of an approval card still waiting in this conversation (its own tasks and
        a chat's linked ones), or None."""
        keys = [k for k, _, _ in self.store.keys_for_session(session_id)[:8]] + self._continuations(session_id)[-8:]
        for key in dict.fromkeys(keys):
            work = self.store.work(idem_key=key) or {}
            for view in (work.get("result") or {}).get("views") or []:
                if isinstance(view, dict) and view.get("kind") == "confirm" and view.get("state", "pending") == "pending":
                    return C_.approve_label(view)
        return None

    def _typed_requests(self, keys: list[str]) -> set[str]:
        """said_key of what each of these tasks was asked, for the ones started from text in the app
        with no call (the voiceless worker's)."""
        out: set[str] = set()
        for key in keys[:60]:
            row = self.store.run_row(key)
            if row and str(row.get("interaction_id") or "").startswith(M.TYPED_INTERACTION):
                text = self.store.request_text(key)
                if text:
                    out.add(H.said_key(text))
        return out

    def _note_voice_message(self, session_id: str, text: str) -> None:
        """Remember that these words went to this session as a voice message, so its page shows them
        as one (waveform + transcript) after a reload. Only a short hash is kept, never the words."""
        key = "voice_said:" + session_id
        try:
            said = json.loads(self.store.get_meta(key) or "[]")
        except ValueError:
            said = []
        said = [h for h in said if isinstance(h, str)][-(self._VOICE_SAID_KEEP - 1):] + [H.said_key(text)]
        try:
            self.store.set_meta(key, json.dumps(said))
        except Exception:  # noqa: BLE001 - a missing mark only shows the message as typed
            logger.debug("speakeasy: couldn't note a voice message", exc_info=True)

    @staticmethod
    def _voice_entry(entry: dict[str, Any], clip: dict[str, Any] | None) -> dict[str, Any]:
        """A user row that was a voice message: ``voice`` plus its words as the person said them (a
        voice note reaches the agent as one quoted line, or the gateway's note when its words aren't
        known: then no text), and — when this row has its own clip record — the sending device's
        client id (``client_id``, and ``voice_clip`` for the bubble's player) and the clip's length."""
        text = entry.get("text") or ""
        clip = clip or {}
        out = {**entry, "voice": True, "text": T.note_words(text)}
        if isinstance(clip.get("clip"), str) and ID_RE.fullmatch(clip["clip"]):
            out["voice_clip"] = clip["clip"]
            out.setdefault("client_id", clip["clip"])
        if isinstance(clip.get("duration"), (int, float)) and clip["duration"] > 0:
            out["voice_duration"] = float(clip["duration"])
        return out

    def _bind_sent_rows(self, session_id: str, entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The transport marker supplies the exact client_id, even if the words were rewritten.
        Add its durable receipt by id only, never by matching words or timestamps."""
        out = []
        for entry in entries:
            cid = entry.get("client_id") if entry.get("kind") == "user" else None
            receipt = self.store.receipt(cid) if cid else None
            out.append({**entry, "receipt_id": receipt["receipt_id"]} if receipt else entry)
        return out

    def _voice_said(self, session_id: str) -> set[str]:
        try:
            said = json.loads(self.store.get_meta("voice_said:" + session_id) or "[]")
        except (ValueError, TypeError):
            return set()
        return {h for h in said if isinstance(h, str)} if isinstance(said, list) else set()

    def _history_message(self, meta: dict[str, Any], text: str,
                         staged: list[A.Attachment] | None = None, client_id: str | None = None) -> dict[str, Any]:
        sid = meta["id"]
        resolved, _ = self._next_choice(sid)
        if resolved and (resolved.get("unavailable") or (resolved.get("model") and "/" not in resolved["model"])):
            raise ServiceError(409, "This conversation's model is unavailable or unknown. Choose a model before sending.", reason="model")
        link = self._linked(sid)
        if self._speakeasy_owned(meta, link) and link is not None:
            for run_id in link.run_ids:
                try:
                    got = self._task_message(run_id, text, None, None, staged, client_id=client_id)
                except ServiceError as exc:
                    if exc.status in {404, 409} and exc.reason != "not_now":
                        continue  # a deleted/cancelled task: the next one in this session takes it
                    raise
                return {"ok": True, "session_id": sid, "via": "task", "run_id": got.get("run_id"),
                        "delivered_as": got.get("delivered_as"), "task": got.get("task")}
        if meta["source"] == "api_server":
            got = self._start_job(text, staged, session_id=sid)
            return {"ok": True, "session_id": sid, "via": "session_job", "run_id": got.get("run_id"),
                    "delivered_as": "follow_up", "task": got.get("task")}
        return self._continue_linked(meta, text, staged, client_id=client_id)

    def _answer_question(self, meta: dict[str, Any], run_id: str, text: str,
                         staged: list[A.Attachment] | None, client_id: str | None = None) -> dict[str, Any]:
        """A reply written for one decision card ("Reply…"): delivered to the task that asked, as its
        answer (a follow-up in that task's session, or a steer when its run still waits), even when
        another task of the conversation is newer. A task this conversation doesn't hold: refused."""
        sid = meta["id"]
        key = self.store.key_for_run(run_id)
        mine = set(self.store.history_links(sid)) | set(self._continuations(sid)) | {
            k for k, _, _ in self.store.keys_for_session(sid)}
        if key is None or key not in mine:
            raise ServiceError(404, "I couldn't find that question in this conversation.")
        got = self._task_message(run_id, text, None, None, staged, client_id=client_id)
        return {"ok": True, "session_id": sid, "via": "answer", "run_id": got.get("run_id"),
                "delivered_as": got.get("delivered_as") or "answer", "task": got.get("task")}

    def _send_via(self, session_id: str) -> str:
        """How a message to this session is sent (the session page's ``send_via``)."""
        meta = H.session_meta(self.rt.state_db, session_id)
        if meta is None:
            return "linked"
        link = self._linked(meta["id"])
        if self._speakeasy_owned(meta, link) and link is not None:
            return "task"
        return "session_job" if meta["source"] == "api_server" else "linked"

    def _session_running_key(self, meta: dict[str, Any]) -> str | None:
        """The task a message to this session would wait on: its newest Speakeasy task still running."""
        sid = meta["id"]
        link = self._linked(sid)
        conts = self._continuations(sid) if self._speakeasy_owned(meta, link) else self._live_continuations(sid)
        keys = list(reversed(conts)) + (list(link.keys) if link else [])
        for key in keys:
            row = self.store.run_row(key)
            if row is not None and not row["dismissed"] and row["status"] in QUEUE_BEHIND:
                return key
        return None

    def _live_continuations(self, session_id: str) -> list[str]:
        """The linked tasks a message on this chat's page may continue (oldest first): all of them
        while what was said to it from Speakeasy is the newest thing in the conversation, none once
        the chat itself went on (newer messages in Discord, Telegram…). A message then belongs to the
        chat as it is now, not to an old linked task with its own stale thread (SPK-104)."""
        keys = self._continuations(session_id)
        if not keys:
            return []
        linked = [s for s in dict.fromkeys(self.store.session_for(k) for k in keys) if s]
        since = H.last_words_at(self.rt.state_db, linked)
        started = self.store.newest_created(keys)   # a task just started: no messages yet
        since = max((t for t in (since, started) if t is not None), default=None)
        if since is None:
            return keys
        chat = H.last_words_at(self.rt.state_db, [session_id])
        return [] if chat is not None and chat > since else keys

    def _continue_linked(self, meta: dict[str, Any], text: str,
                         staged: list[A.Attachment] | None = None, client_id: str | None = None) -> dict[str, Any]:
        """A chat Speakeasy can't write into (its reply would go back to the chat): the newest linked
        task for it takes the message (steer, answer or follow-up in its own session) while that task's
        thread is the newest part of the conversation. Otherwise (the first message, or the chat went
        on since) a new linked task starts, seeded with the chat's recent messages, so the reply
        answers the chat as it is now."""
        sid = meta["id"]
        live = self._live_continuations(sid)
        if not live and self._continuations(sid):
            logger.info("speakeasy: a %s chat went on since its linked task; the message starts a fresh one",
                        meta["source"])
        for key in reversed(live):
            run_id = self.store.openable_run_id(key) or (self.store.run_row(key) or {}).get("run_id")
            if not run_id:
                continue
            try:
                got = self._task_message(run_id, text, None, None, staged, client_id=client_id)
            except ServiceError as exc:
                if exc.status in {404, 409} and exc.reason != "not_now":
                    continue
                raise
            return {"ok": True, "session_id": sid, "via": "linked", "run_id": got.get("run_id"),
                    "delivered_as": got.get("delivered_as"), "task": got.get("task")}
        # No linked task can take it any more (cleared from the board, cancelled, never got a run id):
        # it still continues the SAME linked session, never a new one (that was a second row per reply).
        linked_sid = next((s for s in (self.store.session_for(k) for k in reversed(live)) if s), None)
        if linked_sid:
            got = self._start_job(text, staged, session_id=linked_sid, link_to=sid)
            logger.info("speakeasy: a message to a %s session continued its linked session", meta["source"])
            return {"ok": True, "session_id": sid, "via": "linked", "run_id": got.get("run_id"),
                    "delivered_as": "follow_up", "task": got.get("task")}
        label = H.source_label(meta["source"], meta.get("display_name"), meta.get("chat_type"), False)
        label = PL.place_line(meta.get("place") or {}) or label   # SPK-642: "Telegram · Life admin"
        title = (meta.get("title") or "").strip() or "this conversation"
        context = self._sessions_for(sid).linked_context(sid, title, label, text)
        got = self._start_job(text, staged, context=context, link_to=sid)
        logger.info("speakeasy: a message to a %s session started a linked task", meta["source"])
        return {"ok": True, "session_id": sid, "via": "linked", "run_id": got.get("run_id"),
                "delivered_as": "linked", "task": got.get("task")}

    # -- session actions from the panel's context menu (rename, pin, archive, read) -------------------
    def history_action(self, session_id: str, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/history/{id}/{rename|pin|archive|read}``. Rename and archive go through Hermes' own
        ``PATCH /api/sessions/{id}`` (so Hermes' other apps show the same title and hide the same
        conversations); pin and read are Speakeasy's marks, shared by every device. Every change is
        published on ``/voice/history/events`` at once."""
        if not isinstance(body, dict):
            raise ServiceError(400, "Send a JSON object.")
        if not H.valid_session_id(session_id) or self._sessions_for(session_id).session_meta(session_id) is None:
            raise ServiceError(404, "I couldn't find that conversation.")
        allowed = {"rename": {"title"}, "pin": {"pinned"}, "archive": {"archived"}, "read": {"at"}}[action]
        if not set(body) <= allowed:
            raise ServiceError(400, f"{action} takes only: {', '.join(sorted(allowed))}")
        event: dict[str, Any] = {"session_id": session_id}
        if action == "rename":
            title = body.get("title")
            if not isinstance(title, str) or not title.strip() or len(title) > 100:
                raise ServiceError(400, "A title is 1 to 100 characters.")
            title = " ".join(title.split())
            self._hermes_patch(session_id, {"title": title})
            self.store.set_user_title(session_id, title)
            event.update(title=title)
            kind = "session_updated"
        elif action == "archive":
            archived = body.get("archived", True)
            if not isinstance(archived, bool):
                raise ServiceError(400, "archived is true or false.")
            self._hermes_patch(session_id, {"archived": archived})
            event.update(archived=archived)
            kind = "session_archived"
        elif action == "pin":
            pinned = body.get("pinned", True)
            if not isinstance(pinned, bool):
                raise ServiceError(400, "pinned is true or false.")
            self.store.set_pinned(session_id, pinned)
            event.update(pinned=pinned)
            kind = "session_updated"
        else:
            at = body.get("at")
            if at is not None and not isinstance(at, (int, float)):
                raise ServiceError(400, "at is a time in seconds.")
            at = None if at is None else min(float(at), time.time())
            self.store.set_read(session_id, at)
            # One read state: reading a conversation marks its answers seen on Home too.
            self.store.mark_session_runs_seen(session_id, at)
            event.update(unread=False)
            kind = "session_updated"
        self.forget_history_cache()
        self.history_events.publish(kind, event)
        return {"ok": True, **event}

    def _hermes_patch(self, session_id: str, fields: dict[str, Any]) -> None:
        patch = getattr(self.rt.agent, "patch_session", None)
        if patch is None:
            raise ServiceError(501, f"This {self.agent_name} can't rename or archive conversations.")
        try:
            patch(session_id, fields)
        except HermesError as exc:
            if exc.status == 400 and "title" in fields:
                raise ServiceError(400, "Another conversation already has that title.") from None
            if exc.status == 404:
                raise ServiceError(404, f"{self.agent_name} doesn't have that conversation.") from None
            raise ServiceError(502, f"{self.agent_name} didn't take that change. Try again.") from None

    def _session_approvals(self, keys: list[str]) -> list[dict[str, Any]]:
        """Approvals the session's Speakeasy tasks wait on, from whichever worker holds them (an open
        call's, or the voiceless one): {run_id, task_id, description, choices}."""
        with self.lock:
            workers = [i.worker for i in self.interactions.values() if i.worker is not None]
        if self._text_worker is not None:
            workers.append(self._text_worker)
        wanted, out = set(keys), []
        for worker in workers:
            for task_id, run in worker.pending_approvals():
                if run.idem_key in wanted:
                    approval = run.approval or {}
                    out.append({"run_id": run.run_id, "task_id": task_id,
                                "description": H.A.clip(H.A.redact(approval.get("description") or ""), 400),
                                "choices": [c for c in (approval.get("choices") or ["once", "deny"])
                                            if c in {"once", "session", "deny"}]})
        return out

    def history_approval(self, session_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/history/{session_id}/approval {run_id, choice}``: answer the approval one of the
        session's Speakeasy tasks waits on, with or without a call. Never "always"."""
        run_id = body.get("run_id") if isinstance(body, dict) else None
        choice = body.get("choice") if isinstance(body, dict) else None
        if not isinstance(run_id, str) or not ID_RE.fullmatch(run_id) or choice not in {"once", "session", "deny"}:
            raise ServiceError(400, "run_id and a choice of once, session or deny are required")
        key = self.store.key_for_run(run_id)
        if key is None or key not in {k for k, _, _ in self.store.keys_for_session(session_id)}:
            raise ServiceError(404, "I couldn't find that approval.")
        with self.lock:
            workers = [i.worker for i in self.interactions.values() if i.worker is not None and i.worker.loop]
        if self._text_worker is not None:
            workers.append(self._text_worker)
        for worker in workers:
            for task_id, run in worker.pending_approvals():
                if run.idem_key == key:
                    if choice not in ((run.approval or {}).get("choices") or ["once", "deny"]):
                        raise ServiceError(400, "That choice wasn't offered.")
                    done = asyncio.run_coroutine_threadsafe(worker.resolve_approval(task_id, choice),
                                                            worker.loop).result(30)
                    if done is None:
                        raise ServiceError(502, f"{self.agent_name} didn't take that answer. Try again.")
                    self.publish_all(key)
                    return {"ok": True, "choice": done}
        raise ServiceError(409, "That approval has closed.")

    @staticmethod
    async def _note_message(worker: Any, task_name: str, text: str) -> None:
        M.note_message(worker, task_name, text)

    # -- AI thread titles ------------------------------------------------------------------------

    def pending_thread_titles(self) -> dict[str, Any]:
        """Past tasks still under their stand-in label, for the app's on-device titler."""
        return {"tasks": self.store.stand_in_titles()}

    def rename_thread(self, body: dict[str, Any]) -> dict[str, Any]:
        """Set one task's title from the app's on-device Apple Intelligence titler. Same store
        path as the cloud titler's answer: the title also refines the name of the job it named."""
        task_id, title = body.get("task_id"), body.get("title")
        if (not set(body) <= {"task_id", "title"} or not isinstance(task_id, str)
                or not 1 <= len(task_id) <= 128 or not isinstance(title, str)):
            raise ServiceError(400, "task_id and title are required")
        title = " ".join(title.split())
        if not 2 <= len(title) <= 90:
            raise ServiceError(400, "title needs 2-90 characters")
        key = self.store.key_for_task(task_id)
        if key is None:
            raise ServiceError(404, "task not found")
        if not self.store.rename_stand_in(key, title):
            # The cloud titler (or a chat thread) named it after the app asked: that name wins.
            raise ServiceError(409, "task already has a title")
        return {"task_id": task_id, "title": title, "renamed": True}

    # -- look at this: screen sharing, pictures and files ------------------------------------------
    @staticmethod
    def _refused(exc: A.Refused) -> ServiceError:
        return ServiceError(exc.status, exc.message, reason=exc.reason)

    def _call_open(self, interaction: Interaction) -> None:
        """409 once the call has ended or paused: things go to the call that resumes it."""
        with interaction.lock:
            over = interaction.call_closed or interaction.paused or interaction.successor is not None
        if over or interaction.attachments.ended:
            raise ServiceError(409, "the call has ended", reason="ended")

    def check_upload(self, interaction_id: str, headers: Any, length: int) -> dict[str, Any]:
        """``POST /voice/interactions/{id}/attachments``, before its body is read: headers, size cap,
        the call, and whether it still takes this upload. The upload itself is ``accept_upload``."""
        kind = (headers.get("X-Speakeasy-Kind") or "").strip().lower()
        if kind not in A.KINDS:
            raise ServiceError(400, "X-Speakeasy-Kind must be screen, picture or file")
        mime = A.media_type(headers.get("Content-Type"))
        if kind in A.IMAGE_KINDS and mime not in A.IMAGE_TYPES:
            raise ServiceError(415, "images must be image/jpeg or image/png", reason="unsupported")
        capture_id = (headers.get("X-Speakeasy-Capture-Id") or "").strip() or None
        if (kind == "screen") != (capture_id is not None) or capture_id and not ID_RE.fullmatch(capture_id):
            raise ServiceError(400, "a screen capture needs its X-Speakeasy-Capture-Id; pictures and files take none")
        raw_name = headers.get("X-Speakeasy-Filename")
        if kind == "file" and not (raw_name or "").strip():
            raise ServiceError(400, "files need X-Speakeasy-Filename")
        if length <= 0:
            raise ServiceError(400, "empty upload")
        if length > A.max_upload_bytes(kind, mime):
            raise ServiceError(413, "too large to share", reason="too_large")
        interaction = self.interaction(interaction_id)
        try:
            if kind == "screen":
                interaction.attachments.check_capture(capture_id or "")  # 410 when closed, the call's end included
            else:
                self._call_open(interaction)
                interaction.attachments.check_room(kind, length)
        except A.Refused as exc:
            raise self._refused(exc) from None
        return {"interaction": interaction, "kind": kind, "mime": mime, "size": length, "capture_id": capture_id,
                "name": A.safe_filename(raw_name) if (raw_name or "").strip() else None,
                "app": A.safe_app(headers.get("X-Speakeasy-App"))}

    def accept_upload(self, upload: dict[str, Any], data: bytes) -> dict[str, Any]:
        """Keep a checked upload: images must be what they say (415); a picture waits in memory, a
        file is saved under the shared folder now, a screen capture goes to its open request (410
        once closed; the same request again returns the same attachment). Never logs bytes or names."""
        interaction, kind, mime = upload["interaction"], upload["kind"], upload["mime"]
        if len(data) != upload["size"]:
            raise ServiceError(400, "upload ended early")
        if kind in A.IMAGE_KINDS and _sniff(data[:16]) != mime:
            raise ServiceError(415, f"the bytes aren't {mime}", reason="unsupported")
        if kind == "file" and mime in {"video/mp4", "video/quicktime"} and not A.staged_file_ok(mime, data):
            raise ServiceError(415, "not a playable MP4 or MOV", reason="unsupported")
        if kind == "picture":
            data = A.strip_metadata(data, mime)  # a picture from a phone may carry where it was taken
        shared = interaction.attachments
        try:
            if kind == "screen":
                attachment = shared.deliver_capture(upload["capture_id"], data=data, mime=mime, app=upload["app"])
            elif kind == "picture":
                self._call_open(interaction)
                attachment = shared.add("picture", mime=mime, size=len(data), data=data, name=upload["name"],
                                        app=upload["app"])
            else:
                self._call_open(interaction)
                with self.shared.lock:  # saved and held in one step: never deleted in between
                    path = self.shared.save(data, upload["name"] or "file")
                    media = self._prepare_video(path, mime)
                    try:
                        attachment = shared.add("file", mime=mime, size=len(data), path=str(path), name=path.name)
                        attachment.media = media
                    except A.Refused:
                        self.discard_shared_files([str(path)])
                        raise
        except A.Refused as exc:
            raise self._refused(exc) from None
        except OSError as exc:
            logger.warning("speakeasy: could not save a shared file (%s)", type(exc).__name__)
            raise ServiceError(500, "could not save the file") from None
        self._transcribe_video(attachment)
        logger.info("speakeasy: %s shared on %s (%d KB)", kind, interaction.interaction_id[:10],
                    max(1, len(data) // 1024))
        publish_state(self.store, interaction, self.settings.get()["assistant_name"])
        if kind != "screen":
            self._sync_notes(interaction)
        return {"id": attachment.id, "kind": attachment.kind}

    def remove_attachment(self, interaction_id: str, attachment_id: str) -> dict[str, Any]:
        """The ✕ on a pending thumbnail or file chip. 409 once it went with a request."""
        interaction = self.interaction(interaction_id)
        try:
            removed = interaction.attachments.remove(attachment_id)
        except A.Refused as exc:
            raise self._refused(exc) from None
        if removed.file_paths():
            self.discard_shared_files(removed.file_paths())
        publish_state(self.store, interaction, self.settings.get()["assistant_name"])
        self._sync_notes(interaction)
        return {"id": attachment_id, "removed": True}

    # -- pictures and files staged on a device (iPhone/iPad composer) ------------------------------
    # Hermes' transcription (resolved on first use; tests set their own).
    transcriber: Any = None

    def transcribe_voice(self, suffix: str, data: bytes) -> dict[str, Any]:
        """``POST /voice/transcribe`` after its checked body arrived: the clip's text, never logged."""
        if self.transcriber is None:
            self.transcriber = T.hermes_transcriber(lambda: vocabulary_mod.terms(self.home))
        return T.transcribe(data, suffix, self.transcriber, self.dir / "voice-memos")

    # -- voice notes: the recording is the message --------------------------------------------------
    VOICE_NOTE_MAX_S = 600.0

    def check_voice_message(self, headers: Any, length: int) -> dict[str, Any]:
        """``POST /voice/{history/{id}|work/{id}}/voice-message``, before its body is read: audio of a
        known type within the cap, plus the message's own fields as headers (``X-Speakeasy-Client-Id``,
        ``-Mode``, ``-Duration`` seconds, ``-Answers`` a task's run id, ``-Attachments`` staged ids)."""
        suffix = T.check(headers.get("Content-Type"), length)
        client_id = (headers.get("X-Speakeasy-Client-Id") or "").strip() or None
        if client_id is not None and not ID_RE.fullmatch(client_id):
            raise ServiceError(400, "X-Speakeasy-Client-Id must be an id.")
        try:
            duration = float(headers.get("X-Speakeasy-Duration") or 0)
        except ValueError:
            raise ServiceError(400, "X-Speakeasy-Duration must be seconds.") from None
        if not 0 <= duration <= self.VOICE_NOTE_MAX_S:
            raise ServiceError(400, "X-Speakeasy-Duration must be seconds.")
        fields: dict[str, Any] = {"source": "voice_message"}
        if client_id:
            fields["client_id"] = client_id
        for header, name in (("X-Speakeasy-Mode", "mode"), ("X-Speakeasy-Answers", "answers"),
                             ("X-Speakeasy-Reply-To", "reply_to"), ("X-Speakeasy-Model", "model"),
                             ("X-Speakeasy-Reasoning", "reasoning"), ("X-Speakeasy-Agent", "agent")):
            value = (headers.get(header) or "").strip()
            if value:
                fields[name] = value
        ids = [i.strip() for i in (headers.get("X-Speakeasy-Attachments") or "").split(",") if i.strip()]
        if ids:
            fields["attachments"] = ids
        return {"suffix": suffix, "size": length, "duration": round(duration, 1), "fields": fields}

    def voice_message(self, target: str, target_id: str, upload: dict[str, Any], data: bytes,
                      device_id: str | None = None) -> dict[str, Any]:
        """The recording itself as the message (``target`` "session" or "task"): kept in Hermes' audio
        cache, transcribed by Hermes on arrival and delivered as the text the gateway gives the agent
        for a Telegram voice note, then sent exactly as a typed message would be (steer, answer,
        queue, follow-up). Idempotent on the client id: a retry is never transcribed or sent twice.
        The reply adds ``voice {transcript, duration}`` (transcript null when it couldn't be read)."""
        if len(data) != upload["size"]:
            raise ServiceError(400, "upload ended early")
        fields = dict(upload["fields"])
        if target == "new":
            return self._voice_message_new(fields, upload, data, device_id)
        # A new chat's picks (SPK-523) mean nothing to an existing chat or task: that chat keeps its own.
        if target != "home":
            for key in ("model", "reasoning", "agent"):
                fields.pop(key, None)
        if target == "home":
            return self._voice_message_home(fields, upload, data, device_id)
        if target == "session":
            if not H.valid_session_id(target_id) or H.session_meta(self.rt.state_db, target_id) is None:
                raise ServiceError(404, "I couldn't find that conversation.")
        elif not ID_RE.fullmatch(target_id or ""):
            raise ServiceError(404, "I couldn't find that task.")
        if target == "task":
            fields.pop("answers", None)  # a task's own message route has no "answers"
        note, transcript = self._voice_note(fields.get("client_id"), upload["suffix"], data)
        body = {**fields, "text": note}
        sent_at = time.time()   # before delivery: Hermes writes the message row after this
        got = (self.history_message(target_id, body, device_id) if target == "session"
               else self.task_message(target_id, body, device_id))
        if target == "session":
            self._note_voice_clip(target_id, note, fields.get("client_id"), upload["duration"], sent_at)
        return {**got, "voice": {"transcript": transcript, "duration": upload["duration"]}}

    def _voice_message_new(self, fields: dict[str, Any], upload: dict[str, Any], data: bytes,
                           device_id: str | None) -> dict[str, Any]:
        """``POST /voice/work/voice-message``: the recording starts a new job and chat, exactly as
        typed words do on ``POST /voice/work`` (Home's composer, no call). The agent gets the
        gateway's voice-note text; the new chat's page shows it as a voice message."""
        fields.pop("answers", None)
        fields.pop("mode", None)   # nothing is running in a chat that doesn't exist yet
        note, transcript = self._voice_note(fields.get("client_id"), upload["suffix"], data)
        # An untranscribed Home reply still carries its quoted context to the audio job.
        reply_to = fields.pop("reply_to", None)
        if reply_to is not None:
            note = self.home_chat._with_quote(note, self.home_chat._quote(reply_to))
        sent_at = time.time()
        got = self.start_job({**fields, "text": note}, device_id)
        session = got.get("session_id")
        if isinstance(session, str) and session:
            self._note_voice_message(session, note)
            self._note_voice_clip(session, note, fields.get("client_id"), upload["duration"], sent_at)
        return {**got, "voice": {"transcript": transcript, "duration": upload["duration"]}}

    def home_message(self, body: dict[str, Any], device_id: str | None = None) -> dict[str, Any]:
        """``POST /voice/home/message``: Home's composer talks to the coordinator (home_chat.py)."""
        return self._home_replied(body, self.home_chat.message(body, device_id))

    def _home_replied(self, body: Any, got: dict[str, Any]) -> dict[str, Any]:
        """b73: a reply to a stack item or a job card (swipe right) deals with it: it leaves the stack;
        any job the reply starts is a normal job whose result comes back as a new stack item."""
        reply_to = body.get("reply_to") if isinstance(body, dict) else None
        if isinstance(reply_to, str) and got.get("ok"):
            started = got.get("run_id") if isinstance(got.get("run_id"), str) else None
            try:
                if reply_to.startswith("w:"):
                    self.home_state.dealt_with(sid=reply_to, started_run=started)
                elif reply_to[:2] in {"r:", "d:"}:
                    self.home_state.dealt_with(run_id=reply_to[2:], started_run=started)
            except Exception:  # noqa: BLE001
                logger.debug("speakeasy: couldn't close a replied stack item", exc_info=True)
        return got

    def home_stack(self, query: dict[str, str]) -> dict[str, Any]:
        """``GET /voice/home/stack?tz=``: Home's widget stack and Work's list of items dismissed on Home."""
        stack = self.now(query).get("stack")
        if stack is None:  # SPK-526: never a 500 and never an empty stack; the app keeps what it has
            raise ServiceError(503, "Home took too long to put together. Try again in a moment.")
        return stack

    def home_stack_dismiss(self, stack_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/home/stack/{id}/dismiss {from?: home|work}``: Home (default) takes it off the
        stack and leaves it on Work; Work removes it for good. Idempotent."""
        if not isinstance(body, dict) or not set(body) <= {"from"}:
            raise ServiceError(400, "body may contain only: from")
        where = body.get("from", "home")
        if where not in {"home", "work"}:
            raise ServiceError(400, "from must be home or work")
        try:
            got = self.home_state.dismiss(stack_id, where)
        except KeyError:
            raise ServiceError(404, "That item isn't in the stack.") from None
        self._now_changed()
        return got

    def home_recommendations(self, query: dict[str, str]) -> dict[str, Any]:
        """``GET /voice/home/recommendations?tz=``: the saved list (recomputed only when it must be)."""
        recs = self.now(query, delivered=False).get("recommendations")
        if recs is None:
            raise ServiceError(503, "Home took too long to put together. Try again in a moment.")
        return recs

    def home_recommendation_dismiss(self, rec_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/home/recommendations/{id}/dismiss``: it never comes back. Idempotent."""
        if body:
            raise ServiceError(400, "body must be empty")
        got = self.home_state.dismiss_rec(rec_id)
        self._now_changed()
        return got

    def _voice_message_home(self, fields: dict[str, Any], upload: dict[str, Any], data: bytes,
                            device_id: str | None) -> dict[str, Any]:
        """``POST /voice/home/voice-message``: a voice note to Home's coordinator. Hermes writes it
        down; the coordinator reads the words, and a job it starts gets the gateway's voice-note text."""
        fields.pop("answers", None)
        fields.pop("mode", None)
        note, transcript = self._voice_note(fields.get("client_id"), upload["suffix"], data)
        if not transcript:  # nothing to read: the recording goes to a job, as Home's mic always did
            return self._voice_message_new(fields, upload, data, device_id)
        body = {k: v for k, v in fields.items() if k in {"client_id", "attachments", "model", "reasoning", "agent", "reply_to"}}
        got = self.home_chat.message({**body, "text": transcript}, device_id,
                                     voice={"duration": upload["duration"]}, job_text=note)
        self._home_replied(body, got)
        session = got.get("session_id")
        if isinstance(session, str) and session and got.get("action") == "start":
            self._note_voice_message(session, note)
            self._note_voice_clip(session, note, fields.get("client_id"), upload["duration"], time.time())
        return {**got, "voice": {"transcript": transcript, "duration": upload["duration"]}}

    def _voice_note(self, client_id: str | None, suffix: str, data: bytes) -> tuple[str, str | None]:
        """The agent's text for one clip, made once per client id (a retry reuses it, so the message
        it sends is the same one and ``_once`` hands back the first reply)."""
        cache = self.__dict__.setdefault("_voice_notes", {})
        now = time.monotonic()
        for key in [k for k, (at, *_rest) in cache.items() if now - at > self.MESSAGE_REPLAY_S]:
            cache.pop(key, None)
        if client_id and client_id in cache:
            return cache[client_id][1], cache[client_id][2]
        if self.transcriber is None:
            self.transcriber = T.hermes_transcriber()
        path = T.keep_clip(data, suffix, self.dir / "voice-notes")
        note, transcript = T.voice_note(path, self.transcriber)
        if client_id:
            cache[client_id] = (now, note, transcript)
        return note, transcript

    _VOICE_CLIPS_KEEP = 60
    _voice_clips_lock = threading.Lock()   # noting a clip and binding clips to rows: read-modify-write

    # A voice row is paired with a clip sent at most this long after the row's own time (clock slack).
    _VOICE_CLIP_SLACK_S = 30.0

    def _note_voice_clip(self, session_id: str, note: str, client_id: str | None, duration: float,
                         sent_at: float) -> None:
        """One record per clip sent to this page: the sending device's client id (the message's id,
        SPK-80's convention), its length, when it was sent and its words' short hash (the words are
        never kept), so after a reload each voice row gets its OWN clip — two recordings whose words
        came out the same stay two recordings. A retry under the same client id keeps one record."""
        if not client_id:
            return
        with self._voice_clips_lock:
            clips = self._voice_clips(session_id)
            if any(c.get("clip") == client_id for c in clips):
                return   # a retry: the first record (and any row it is bound to) stays
            clips.append({"clip": client_id, "duration": duration, "at": sent_at, "said": H.said_key(note)})
            self._save_voice_clips(session_id, clips)

    def _save_voice_clips(self, session_id: str, clips: list[dict[str, Any]]) -> None:
        try:
            self.store.set_meta("voice_clips:" + session_id, json.dumps(clips[-self._VOICE_CLIPS_KEEP:]))
        except Exception:  # noqa: BLE001 - a missing mark only loses the clip's length on reload
            logger.debug("speakeasy: couldn't note a voice clip", exc_info=True)

    def _voice_clips(self, session_id: str) -> list[dict[str, Any]]:
        """This page's clip records, oldest first. (An earlier build kept ``{said hash: clip}``; those
        read as records with no send time.)"""
        try:
            raw = json.loads(self.store.get_meta("voice_clips:" + session_id) or "[]")
        except (ValueError, TypeError):
            return []
        if isinstance(raw, dict):
            raw = [{**v, "said": k, "at": 0.0} for k, v in raw.items() if isinstance(v, dict)]
        if not isinstance(raw, list):
            return []
        return [c for c in raw if isinstance(c, dict) and isinstance(c.get("said"), str)]

    def _pair_voice_clips(self, session_id: str, entries: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
        """Entry id -> its clip record, one to one. A clip is bound to its message row the first time
        that row shows up (oldest unbound row with the same words takes the oldest unbound clip sent
        before it was written, clock slack allowed — Hermes writes the row after the send) and keeps
        that row id for good, so every reload and every page shows the same recording on the same
        message, two recordings with equal words stay two, and a row never takes a clip sent after
        it. No fitting clip: no clip (never a guess that could be another recording)."""
        out: dict[str, dict[str, Any]] = {}
        with self._voice_clips_lock:
            clips = self._voice_clips(session_id)
            by_row = {c["row"]: c for c in clips if isinstance(c.get("row"), str)}
            fresh = False
            for e in entries:
                eid = str(e.get("id"))
                if eid in by_row:
                    out[eid] = by_row[eid]
                    continue
                said = H.said_key(e.get("text") or "")
                at = float(e["at"]) if isinstance(e.get("at"), (int, float)) else float("inf")
                for c in clips:
                    if (not isinstance(c.get("row"), str) and c["said"] == said
                            and float(c.get("at") or 0) <= at + self._VOICE_CLIP_SLACK_S):
                        c["row"] = eid
                        out[eid] = c
                        fresh = True
                        break
            if fresh:
                self._save_voice_clips(session_id, clips)
        return out

    def _prepare_video(self, path: Path, mime: str) -> dict | None:
        if mime not in {"video/mp4", "video/quicktime"}:
            return None
        from . import video
        try:
            return video.prepare(path, self.shared, on_failure=self.discard_shared_files)
        except A.Refused as exc:
            self.discard_shared_files([str(path)])
            raise self._refused(exc) from None

    def _transcribe_video(self, attachment: A.Attachment) -> None:
        media = attachment.media
        if media and media.get("audio_path"):
            # Same configured STT and fallback as voice messages, never a new service.
            _, transcript = T.voice_note(media["audio_path"], self.transcriber or T.hermes_transcriber())
            if transcript is not None:
                media["transcript"] = transcript[:16000]
                media["audio_status"] = "transcribed"

    def check_stage(self, device_id: str, headers: Any, length: int) -> dict[str, Any]:
        """``POST /voice/attachments``, before its body is read: a picture (JPEG or PNG, the phone
        re-encodes) or a file (PDF or text), within its cap and this device's room."""
        self.expire_staged()
        kind = (headers.get("X-Speakeasy-Kind") or "").strip().lower()
        if kind not in {"picture", "file"}:
            raise ServiceError(400, "X-Speakeasy-Kind must be picture or file")
        mime = A.media_type(headers.get("Content-Type"))
        if kind == "picture" and mime not in A.IMAGE_TYPES:
            raise ServiceError(415, "pictures must be image/jpeg or image/png", reason="unsupported")
        if kind == "file" and mime not in A.STAGED_FILE_TYPES:
            raise ServiceError(415, "choose MP4, MOV, PDF or a text file", reason="unsupported")
        raw_name = headers.get("X-Speakeasy-Filename")
        if kind == "file" and not (raw_name or "").strip():
            raise ServiceError(400, "files need X-Speakeasy-Filename")
        if length <= 0:
            raise ServiceError(400, "empty upload")
        if length > A.max_upload_bytes(kind, mime):
            raise ServiceError(413, "too large to send", reason="too_large")
        try:
            self.staged.check_room(device_id, kind, length)
        except A.Refused as exc:
            raise self._refused(exc) from None
        return {"device_id": device_id, "kind": kind, "mime": mime, "size": length,
                "name": A.safe_filename(raw_name) if (raw_name or "").strip() else None}

    def accept_stage(self, upload: dict[str, Any], data: bytes) -> dict[str, Any]:
        """Keep a checked staged upload: the bytes must be what they say (415). A picture loses its
        metadata (location included) and waits in memory; a file is saved under the shared folder.
        Never logs bytes or names."""
        device_id, kind, mime = upload["device_id"], upload["kind"], upload["mime"]
        if len(data) != upload["size"]:
            raise ServiceError(400, "upload ended early")
        if kind == "picture":
            if _sniff(data[:16]) != mime:
                raise ServiceError(415, f"the bytes aren't {mime}", reason="unsupported")
            data = A.strip_metadata(data, mime)
        elif not A.staged_file_ok(mime, data):
            raise ServiceError(415, "that file doesn't match its media type", reason="unsupported")
        try:
            if kind == "picture":
                attachment = self.staged.add(device_id, "picture", mime=mime, size=len(data), data=data,
                                             name=upload["name"])
            else:
                with self.shared.lock:  # saved and held in one step: never deleted in between
                    path = self.shared.save(data, upload["name"] or "file")
                    media = self._prepare_video(path, mime)
                    try:
                        attachment = self.staged.add(device_id, "file", mime=mime, size=len(data),
                                                     path=str(path), name=path.name)
                        attachment.media = media
                    except A.Refused:
                        self.discard_shared_files([str(path)])
                        raise
        except A.Refused as exc:
            raise self._refused(exc) from None
        except OSError as exc:
            logger.warning("speakeasy: could not save a staged file (%s)", type(exc).__name__)
            raise ServiceError(500, "could not save the file") from None
        self._transcribe_video(attachment)
        logger.info("speakeasy: %s staged from a device (%d KB)", kind, max(1, len(data) // 1024))
        return {"id": attachment.id, "kind": attachment.kind, "name": attachment.name, "size": attachment.size,
                "expires_in": A.STAGED_TTL_S}

    def staged_preview(self, device_id: str, attachment_id: str) -> tuple[bytes, str]:
        try:
            with self.shared.lock:
                return self.staged.preview(device_id, attachment_id)
        except A.Refused as exc:
            raise self._refused(exc) from None

    def remove_staged(self, device_id: str, attachment_id: str) -> dict[str, Any]:
        """The x on a composer chip: forget it (404 once sent, removed or expired)."""
        try:
            removed = self.staged.remove(device_id, attachment_id)
        except A.Refused as exc:
            raise self._refused(exc) from None
        if removed.file_paths():
            self.discard_shared_files(removed.file_paths())
        return {"id": attachment_id, "removed": True}

    def expire_staged(self, now: float | None = None) -> int:
        """Drop what a device staged and never sent (STAGED_TTL_S), saved copies included."""
        gone = self.staged.expire(now)
        paths = [path for a in gone for path in a.file_paths()]
        if paths:
            self.discard_shared_files(paths)
        return len(gone)

    def set_screen(self, interaction_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The panel's screen button: exactly ``{on, seq}``. An older seq than the last one applied is
        ignored (the reply carries the state in force). Turning it off closes capture requests."""
        on, seq = (body.get("on"), body.get("seq")) if isinstance(body, dict) else (None, None)
        if (set(body or {}) != {"on", "seq"} or not isinstance(on, bool) or not isinstance(seq, int)
                or isinstance(seq, bool) or not 0 <= seq < 2 ** 53):
            raise ServiceError(400, "body must be exactly {\"on\": true|false, \"seq\": <count>}")
        interaction = self.interaction(interaction_id)
        self._call_open(interaction)
        try:
            changed = interaction.attachments.set_screen(on, seq)
        except A.Refused as exc:
            raise self._refused(exc) from None
        if changed:
            logger.info("speakeasy: screen sharing %s on %s", "on" if on else "off", interaction_id[:10])
            publish_state(self.store, interaction, self.settings.get()["assistant_name"])
            self._sync_notes(interaction)
            if on and interaction.worker is not None:
                interaction.worker.sharing_turned_on()  # a request waiting for the screen goes now
        return interaction.attachments.screen_state()

    def capture_status(self, interaction_id: str, capture_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """The app on one capture request: ``capturing`` (200 only while it is open, else 410: don't
        capture), ``uploading`` (the wait is extended) or ``failed`` with its reason (closes it)."""
        status, reason = (body.get("status"), body.get("reason")) if isinstance(body, dict) else (None, None)
        if (not isinstance(body, dict) or not set(body) <= {"status", "reason"}
                or status not in {"capturing", "uploading", "failed"}):
            raise ServiceError(400, "body must be {\"status\": \"capturing\"|\"uploading\"|\"failed\", \"reason\"?}")
        if status == "failed" and reason not in A.FAILURE_REASONS:
            raise ServiceError(400, "failed needs a reason: " + ", ".join(sorted(A.FAILURE_REASONS)))
        if status != "failed" and "reason" in body:
            raise ServiceError(400, "reason is only for failed")
        interaction = self.interaction(interaction_id)
        if not interaction.attachments.capture_status(capture_id, status, reason):
            raise ServiceError(410, "that capture request is closed", reason="closed")
        if status == "failed":
            logger.info("speakeasy: screen capture failed on %s (%s)", interaction_id[:10], reason)
            publish_state(self.store, interaction, self.settings.get()["assistant_name"])
        return {"capture_id": capture_id, "status": status}

    def _sync_notes(self, interaction: Interaction) -> None:
        """Tell the voice, silently, when sharing or what's waiting on the panel changed. A call still
        connecting gets the notes once it connects (one waiting thread per call, bounded)."""
        worker = interaction.worker
        if worker is not None and worker.loop is not None and worker.call_connected():
            self._speak_notes(interaction, worker)
        elif interaction.attachments.claim_note_waiter():
            threading.Thread(target=self._notes_when_connected, args=(interaction,), daemon=True,
                             name="speakeasy-share-notes").start()

    def _notes_when_connected(self, interaction: Interaction) -> None:
        deadline = time.monotonic() + EARLY_CONNECT_WAIT_S
        try:
            while time.monotonic() < deadline and not interaction.attachments.ended:
                worker = interaction.worker
                if worker is not None and worker.loop is not None and worker.call_connected():
                    break
                time.sleep(0.1)
        finally:
            interaction.attachments.release_note_waiter()
        worker = interaction.worker
        if worker is not None and worker.loop is not None and worker.call_connected():
            self._speak_notes(interaction, worker)

    @staticmethod
    def _speak_notes(interaction: Interaction, worker: Any) -> None:
        # Background only: on voices that answer every note out loud (Codex) they're held for the next
        # message, so dropping a picture in the tray never makes the voice say anything before Send.
        for kind, value in interaction.attachments.take_notes():
            worker.quiet_from_thread(SHARE_NOTE_KEY + kind, P.sharing_note(kind, value))

    def _live_shared_paths(self) -> set[str]:
        with self.lock:
            live = list(self.interactions.values())
        paths: set[str] = set()
        for interaction in live:
            paths |= interaction.attachments.file_paths()
        return paths | self.staged.file_paths()

    def discard_shared_files(self, paths: list[str]) -> int:
        """Delete Speakeasy's copies nothing uses any more: no task records them and no call holds them."""
        wanted = {str(p) for p in paths if p}
        if not wanted:
            return 0
        with self.shared.lock:
            busy = self.store.shared_paths_in_use(wanted) | self._live_shared_paths()
            return self.shared.delete(sorted(wanted - busy))

    def forget_task_files(self, keys: list[str]) -> int:
        """Cleared tasks: delete the copies of what was shared with them (unless still used elsewhere)."""
        try:
            removed = self.discard_shared_files(self.store.forget_shared_files(keys))
        except Exception as exc:
            logger.warning("speakeasy: could not delete a cleared task's shared files: %s", type(exc).__name__)
            return 0
        if removed:
            logger.info("speakeasy: deleted %d shared file(s) of cleared tasks", removed)
        return removed

    def prune_shared(self, now: float | None = None) -> int:
        """Speakeasy's copies of shared files last saved over a week ago go (idle loop: at startup,
        then hourly), with their task records."""
        before = (time.time() if now is None else now) - A.SHARED_KEEP_S
        try:
            removed = self.shared.prune(before)
            self.store.prune_shared_files(before)
        except Exception as exc:
            logger.warning("speakeasy: shared folder prune failed: %s", type(exc).__name__)
            return 0
        if removed:
            logger.info("speakeasy: pruned %d shared file(s) older than a week", removed)
        return removed

    # -- card images ---------------------------------------------------------------------------
    def _card(self, run_id: str, index: int) -> dict[str, Any]:
        if not ID_RE.fullmatch(run_id) or not 1 <= index <= MAX_CARDS:
            raise ServiceError(404, "card not found")
        cards = self.store.result_cards(run_id)
        if index > len(cards) or not isinstance(cards[index - 1], dict):
            raise ServiceError(404, "card not found")
        return cards[index - 1]

    def card_image(self, run_id: str, index: int, hero: bool = False) -> tuple[bytes, str]:
        """A result card's picture; *hero*: for a wide contact sheet, its readable portrait crop
        (home_words.hero_crop), else the picture itself."""
        if hero:
            data, mime = self.card_image(run_id, index)
            from .home_words import hero_crop
            return hero_crop(data) or (data, mime)
        card = self._card(run_id, index)
        path = card.get("path") if card.get("kind") == "image" else None
        try:
            if isinstance(path, str):
                return read_local_image(path, self.image_roots())
            url = card.get("image_url")
            if not isinstance(url, str):
                raise ServiceError(404, "image not found")
            return fetch_image(url)
        except (ImageRejected, OSError, TimeoutError):
            raise ServiceError(404, "image unavailable") from None

    def shared_image(self, run_id: str, number: int) -> tuple[bytes, str]:
        """An image the user shared with a task (its card's ``shared[number - 1]``): only Speakeasy's
        own copy in the shared folder, re-vetted on every read like any local image."""
        path = self.store.shared_image(run_id, number) if ID_RE.fullmatch(run_id) else None
        if path is None or not self.shared.owns(path):
            raise ServiceError(404, "image not found")
        try:
            return read_local_image(path, self.image_roots())
        except (ImageRejected, OSError):
            raise ServiceError(404, "image unavailable") from None

    def live_image(self, run_id: str) -> tuple[bytes, str]:
        """The latest image a task produced or is looking at, re-vetted on every read."""
        key = self.store.key_for_run(run_id) if ID_RE.fullmatch(run_id) else None
        live = self.store.live_image(key) if key else None
        if live is None:
            raise ServiceError(404, "no image yet")
        try:
            if live["kind"] == "path":
                return read_local_image(live["ref"], self.image_roots())
            return fetch_image(live["ref"])
        except (ImageRejected, OSError, TimeoutError):
            raise ServiceError(404, "image unavailable") from None

    # -- email drafts ------------------------------------------------------------------------
    def decide_draft(self, draft_id: str, body: dict[str, Any]) -> dict[str, Any]:
        """approve | deny | revise one draft, bound to the exact hash the user saw."""
        action, digest, instructions = body.get("action"), body.get("sha256"), body.get("instructions")
        if (not set(body) <= {"action", "sha256", "instructions", "edit"}
                or action not in {"approve", "deny", "revise", "edit", "save", "later"}
                or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
            raise ServiceError(400, "action (approve|deny|revise|edit|save|later) and sha256 are required")
        if ("edit" in body) != (action == "edit"):
            raise ServiceError(400, "edit carries the changed fields, and only for action edit")
        if action == "revise":
            if not isinstance(instructions, str) or not instructions.strip() or len(instructions) > 2000:
                raise ServiceError(400, "revise needs instructions (up to 2000 characters)")
        elif instructions is not None:
            raise ServiceError(400, "instructions are only for revise")
        if not re.fullmatch(r"ed_[0-9a-f]{24}", draft_id or ""):
            raise ServiceError(404, "draft not found")
        draft = self.store.draft(draft_id)
        if draft is None:
            raise ServiceError(404, "draft not found")
        if not secrets.compare_digest(draft["sha256"], digest):
            raise ServiceError(409, "draft changed; review the current draft")
        if action == "edit":
            return self._edit_draft(draft, body["edit"])
        if action == "save":
            return self._save_draft(draft)
        if action == "later":
            return self._later_draft(draft)
        target = {"approve": "approved", "deny": "denied", "revise": "revising"}[action]
        # Idempotent: repeating a decision already taken returns the current state, never re-sends.
        already = {"approve": {"approved", "sent", "failed"}, "deny": {"denied"}, "revise": {"revising"}}[action]
        if draft["status"] in already:
            return self._draft_view(draft)
        if not self.store.transition_draft(draft_id, {"pending"}, target):
            current = self.store.draft(draft_id) or draft
            if current["status"] in already:
                return self._draft_view(current)
            raise ServiceError(409, f"draft is {current['status']}")
        names = P.Names.from_settings(self.settings.get())
        public = {k: v for k, v in draft.items() if not k.startswith("_") and k not in
                  {"draft_id", "sha256", "status", "created_at", "updated_at", "error"}}
        edited = bool((draft.get(CONTEXT_KEY) or {}).get("edited"))
        message = {"approve": lambda: P.draft_approved_message(names, canonical_json(public), edited=edited),
                   "deny": lambda: P.draft_denied_message(names),
                   "revise": lambda: P.draft_revise_message(names, instructions or "")}[action]()
        key, session_id = draft["_key"], draft["_session_id"]
        self.store.progress(key, "milestone", {"approve": "Email approved; sending", "deny": "Email draft denied",
                                               "revise": "Revising the email draft"}[action])
        idem = f"speakeasy_draft_{draft_id}_{action}"
        try:
            run_id = self.agent.start_run(message, idem, session_id)
        except HermesError as exc:
            if action == "approve":
                # Nothing reached Hermes: mark failed rather than pretend it was sent.
                self.store.transition_draft(draft_id, {"approved"}, "failed", error=exc.message[:200])
            elif action == "revise":
                self.store.transition_draft(draft_id, {"revising"}, "pending", error=exc.message[:200])
            self.publish_all(key)
            raise ServiceError(502, f"{self.agent_name} did not accept the decision") from None
        self.store.transition_draft(draft_id, {target}, target, action_run_id=run_id)
        self.publish_all(key)
        interaction = self.interaction_for_key(key)
        if interaction is not None and interaction.worker is not None:
            interaction.worker.speak_from_thread("session.thinking.append", P.draft_outcome_note(action))
        threading.Thread(target=self._follow_draft_run, args=(draft_id, action, run_id, key), daemon=True,
                         name="speakeasy-draft").start()
        return self._draft_view(self.store.draft(draft_id) or draft)

    def _edit_draft(self, draft: dict[str, Any], edit: Any) -> dict[str, Any]:
        """The user changed recipients, subject or body on the card: a new pending draft (new hash)
        replaces this one. Nothing reaches the task until Send or Save; Send then tells it the
        email was edited, so a copy it saved in the mail account is updated, never sent stale."""
        if draft["status"] != "pending":
            raise ServiceError(409, f"draft is {draft['status']}")
        try:
            edited = apply_edit(draft, edit)
        except DraftInvalid as exc:
            raise ServiceError(400, str(exc)) from None
        if canonical_json(edited) == canonical_json(draft):
            return self._draft_view(draft)  # nothing changed: same draft, same hash
        fresh = self.store.add_draft(draft["_key"], draft["_session_id"], edited)
        self.store.progress(draft["_key"], "milestone", "You edited the email draft")
        self.publish_all(draft["_key"])
        return self._draft_view(fresh)

    def _later_draft(self, draft: dict[str, Any]) -> dict[str, Any]:
        """"Not now" (SPK-678): the draft stays pending and sendable from its job page and Work, but
        stops needing you: no amber orb, no Lock Screen or widget row, no call-board carry, no Home
        recommendation. Nothing runs in Hermes. Idempotent; only a pending draft can be put off."""
        if draft["status"] != "pending":
            raise ServiceError(409, f"draft is {draft['status']}")
        self.store.later_draft(draft["draft_id"])
        home = getattr(self, "home_state", None)
        if home is not None:
            home.invalidate()
        self.publish_all(draft["_key"])
        view = self._draft_view(self.store.draft(draft["draft_id"]) or draft)
        view["draft"]["later"] = True
        return view

    def _save_draft(self, draft: dict[str, Any]) -> dict[str, Any]:
        """Save draft: the task puts exactly this email in the mail account's Drafts (or updates the
        copy it saved). Nothing is sent; the card stays pending."""
        if draft["status"] != "pending":
            raise ServiceError(409, f"draft is {draft['status']}")
        names = P.Names.from_settings(self.settings.get())
        key, session_id = draft["_key"], draft["_session_id"]
        try:
            run_id = self.agent.start_run(P.draft_save_message(names, canonical_json(draft)),
                                          f"speakeasy_draft_{draft['draft_id']}_save_{draft['sha256'][:12]}", session_id)
        except HermesError as exc:
            raise ServiceError(502, f"{self.agent_name} did not accept the decision") from exc
        self.store.progress(key, "milestone", "Saving the email to your Drafts")
        threading.Thread(target=self._follow_draft_run, args=(draft["draft_id"], "save", run_id, key), daemon=True,
                         name="speakeasy-draft").start()
        return self._draft_view(draft)

    def _follow_draft_run(self, draft_id: str, action: str, run_id: str, key: str) -> None:
        final: dict[str, Any] = {}

        def on_event(event: dict[str, Any]) -> None:
            kind = event.get("event") or ""
            if kind.startswith("run.") and kind[4:] in TERMINAL:
                final["status"] = kind[4:]
                if isinstance(event.get("output"), str):
                    final["output"] = event["output"]
        try:
            if not self.agent.events(run_id, on_event) or "output" not in final:
                result = self.agent.get_run(run_id)
                final.setdefault("status", result.get("status"))
                if isinstance(result.get("output"), str):
                    final.setdefault("output", result["output"])
        except Exception as exc:
            final.setdefault("status", "unknown")
            final.setdefault("error", type(exc).__name__)
        self.draft_run_finished(draft_id, action, final.get("status") or "unknown", final.get("output") or "")

    def draft_run_finished(self, draft_id: str, action: str, status: str, output: str) -> None:
        draft = self.store.draft(draft_id)
        if draft is None:
            return
        key = draft["_key"]
        result = split_result(output, self.image_roots()) if output else None
        spoken = (result or {}).get("spoken") or ""
        if action == "approve":
            failed = status != "completed" or bool(re.search(
                r"(?i)\b(?:failed to send|couldn't send|could not send|not sent|unable to send|send failed)\b", spoken))
            self.store.transition_draft(draft_id, {"approved"}, "failed" if failed else "sent",
                                        error=(notice_text(spoken, 200) or f"status {status}") if failed else None)
            self.store.progress(key, "milestone", "Email failed to send" if failed else "Email sent")
        elif action == "revise":
            _, drafts = extract_email_drafts(output or "")
            if status == "completed" and drafts:
                self.store.add_draft(key, draft["_session_id"], drafts[-1])  # supersedes the revising one
                self.store.progress(key, "milestone", "Revised email draft ready")
            else:
                self.store.transition_draft(draft_id, {"revising"}, "pending", error="No revised draft came back")
        elif action == "save":
            self.store.progress(key, "milestone", "Email saved in your Drafts" if status == "completed"
                                else "Couldn't save the email to your Drafts")
        self.publish_all(key)
        interaction = self.interaction_for_key(key)
        if interaction is not None and interaction.worker is not None and spoken:
            interaction.worker.speak_from_thread("session.commentary.append", spoken)

    @staticmethod
    def _draft_view(draft: dict[str, Any]) -> dict[str, Any]:
        return {"draft": {k: v for k, v in draft.items() if not k.startswith("_")}}

    # -- settings / brief / status / onboarding ---------------------------------------------------
    def get_settings(self) -> dict[str, Any]:
        return {"settings": self.settings.get()}

    def approval_rules(self) -> dict[str, Any]:
        """``GET /voice/approvals``: how this Hermes handles risky commands, read-only."""
        from . import approval_rules
        return approval_rules.rules(self.home)

    def routing_choices(self) -> dict[str, Any]:
        from . import routing_choice
        return routing_choice.choices(self.home)

    def routing_models(self, provider: str) -> dict[str, Any]:
        from . import routing_choice
        return {"provider": provider, "models": routing_choice.provider_models(provider)}

    def choose_routing(self, body: dict[str, Any]) -> dict[str, Any]:
        from . import hermes_config, routing_choice
        body = body if isinstance(body, dict) else {}
        provider, model, thinking = body.get("provider"), body.get("model", ""), body.get("thinking")
        if not isinstance(provider, str) or not isinstance(model, str) or \
                not (thinking is None or isinstance(thinking, bool)):
            raise ServiceError(400, "provider (string), model (string) and thinking (true/false) expected")
        try:
            return routing_choice.choose(self.home, provider, model, thinking)
        except routing_choice.RoutingChoiceError as exc:
            raise ServiceError(400, str(exc)) from None
        except hermes_config.ConfigWriteRefused as exc:
            logger.warning("speakeasy: routing choice left config.yaml unchanged: %s", exc)
            raise ServiceError(409, CONFIG_LEFT_UNCHANGED) from None

    def patch_settings(self, body: dict[str, Any]) -> dict[str, Any]:
        jobs = isinstance(body, dict) and isinstance(body.get("jobs"), dict)
        if jobs:
            self._check_job_models(body["jobs"])
        if isinstance(body, dict) and ("server" in body or "address_drop" in body):
            # Where the server is published is decided on the computer, never from a paired device.
            raise ServiceError(403, "server addresses are set on the computer that runs Hermes "
                                    "(hermes voice setup / hermes voice config)")
        before = self.settings.get()["jobs"] if jobs else None
        try:
            saved = self.settings.patch(body)
        except SettingsError as exc:
            raise ServiceError(400, str(exc)) from None
        if before is not None:
            self._note_call_pick(before, saved["jobs"])
        if isinstance(body, dict) and "delivery" in body:
            self.sync_thread_routes(saved)
        return {"settings": saved}

    def _note_call_pick(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """New work changed. Picked while a call is on (a paused one counts, as for ``busy``), every task
        that call runs from now on uses it, conversations it continues too. The pick belongs to that
        call only: a later call's continued conversations keep their own model (SPK-210, SPK-361)."""
        if (before.get("model"), before.get("reasoning")) == (after.get("model"), after.get("reasoning")):
            return
        with self.lock:
            live = [i.interaction_id for i in self.interactions.values()
                    if not i.call_closed or (i.paused and not i.pause_bookkept)]
        for iid in live:
            self.store.set_model_choice("interaction:" + iid, after.get("model") or "default",
                                        after.get("reasoning") or None)
        if live:
            logger.info("speakeasy: New work changed during a call; that call's tasks use it")

    def thread_channels(self, s: dict[str, Any]) -> list[dict[str, Any]]:
        """Every destination that wants a thread per task: opted-in channels, plus the default."""
        wanted = [c for c in s["delivery"]["channels"] if c.get("new_thread")]
        target = s["delivery"]["target"]
        if s["delivery"]["new_thread"] and target != "none" and not any(c["target"] == target for c in wanted):
            wanted.append({"target": target, "label": D.target_label(target), "new_thread": True})
        return wanted

    def sync_thread_routes(self, s: dict[str, Any]) -> None:
        """Keep Hermes' webhook routes in step with the channels that open threads (hot-reloaded)."""
        try:
            sync_routes(self.home, self.thread_channels(s),
                        supported=capability(self.home, self.host.threads_supported())["supported"])
        except OSError as exc:
            logger.warning("speakeasy: could not update thread routes (%s)", type(exc).__name__)

    def get_brief(self) -> dict[str, Any]:
        return self.brief.get()

    def put_brief(self, body: dict[str, Any]) -> dict[str, Any]:
        if set(body) != {"brief"}:
            raise ServiceError(400, "body must be {\"brief\": \"...\"}")
        try:
            return self.brief.put(body["brief"])
        except BriefInvalid as exc:
            raise ServiceError(422, str(exc)) from None

    def get_tune(self) -> dict[str, Any]:
        return self.tune.get()

    def start_tune(self) -> dict[str, Any]:
        try:
            return self.tune.start()
        except BriefInvalid as exc:
            raise ServiceError(409, str(exc)) from None

    def apply_tune(self, body: dict[str, Any]) -> dict[str, Any]:
        accept = body.get("accept") if isinstance(body, dict) else None
        if not isinstance(accept, list) or not all(isinstance(a, str) for a in accept):
            raise ServiceError(400, "accept must be a list of edit ids")
        try:
            return self.tune.apply(accept)
        except BriefInvalid as exc:
            raise ServiceError(409, str(exc)) from None

    def dismiss_tune(self) -> dict[str, Any]:
        return self.tune.dismiss()

    def rewrite_brief(self) -> dict[str, Any]:
        try:
            return {**self.brief.rewrite(force=True), "brief": self.brief.text()}
        except BriefInvalid as exc:
            raise ServiceError(409, str(exc)) from None

    def _codex_status_fn(self) -> Callable[[Path | None], tuple[bool, str]]:
        if self._codex_login is not None:
            return self._codex_login
        from .codex_transport import login_status
        return login_status

    def codex_discovery(self) -> dict[str, Any]:
        """The Codex copy voice should use and how it is signed in (``kind``: chatgpt, api_key or
        none). The configured/newest copy is checked first; only when it has no ChatGPT sign-in is
        every other copy on the machine checked, and the first one signed in with ChatGPT is saved
        as ``voice.codex_path`` so calls use it. The user is asked to sign in only when none is."""
        from .codex_login import discover, sign_in_kind
        configured = self.settings.get()["voice"]["codex_path"]
        status_fn = self._codex_status_fn()
        # Cached across taps (it was a fresh cache per call: `codex --version` ran on every tap,
        # 30-170 ms of the connect on the mini).
        version_fn = _cached_codex_version
        candidates = self._codex_candidates() if self._codex_candidates else S.codex_candidates()
        default = find_codex(configured) if configured else find_codex("", version_fn=version_fn,
                                                                         candidates=candidates)
        too_old = lambda b: S.codex_too_old(b, version_fn=version_fn)  # noqa: E731
        if default is not None and not too_old(default):  # the usual case: one status check
            first = discover(default, status_fn, [], too_old)
            if first["kind"] == "chatgpt":
                return {**first, "message": status_fn(default)[1]}
        found = discover(default, status_fn, candidates, too_old)
        binary = found["binary"]
        if binary is not None:
            found["message"] = status_fn(binary)[1]
        elif found["too_old"]:
            found["message"] = ("This Codex is too old for voice. Tap Sign in to ChatGPT to update it, "
                                "or run hermes voice setup on the Hermes computer.")
        else:
            ok, found["message"] = status_fn(None)
            if ok:  # only an injected status check (tests) says a missing Codex is signed in
                found["kind"] = sign_in_kind(ok, found["message"])
        if found["kind"] == "chatgpt" and found["changed"]:
            self._remember_codex(binary)
        return found

    def _remember_codex(self, binary: Path) -> None:
        """Save a signed-in Codex copy as voice.codex_path (only when the default pick differs)."""
        s = self.settings.get()
        if s["voice"]["codex_path"] == str(binary):
            return
        if not s["voice"]["codex_path"] and find_codex("") == binary:
            return
        logger.info("speakeasy: using the Codex copy that is signed in to ChatGPT: %s", binary)
        self.settings.patch({"voice": {"codex_path": str(binary)}})

    def _codex_signed_in(self, binary: Path) -> None:
        from .codex_transport import _LOGIN_CACHE, mark_signed_in
        _LOGIN_CACHE.pop(str(binary), None)
        mark_signed_in(binary)
        self._remember_codex(binary)
        if self.codex_spare is not None:
            # A spare started before this sign-in holds the old (or no) account: warm a new one.
            self.codex_spare.discard("signed in")
            threading.Thread(target=self.warm_codex, daemon=True, name="speakeasy-codex-warm").start()

    def codex_state(self) -> tuple[bool, bool, str]:
        found = self.codex_discovery()
        return found["binary"] is not None, found["kind"] != "none", found["message"]

    # -- Sign in to ChatGPT from the app (codex_login.py) --------------------------------------------
    def codex_login_status(self) -> dict[str, Any]:
        with self._install_lock:
            install = dict(self._install)
        if install["state"] == "installing":
            return {"state": "installing", "message": install["message"], "sign_in": "none", "codex_found": False}
        out = self.codex_signin.status()
        if install["state"] == "failed" and out["state"] in {"idle", "cancelled"}:
            out = {"state": "failed", "message": install["message"]}
        if out["state"] == "pending":
            return {**out, "sign_in": "none", "codex_found": True}
        found = self.codex_discovery()
        if out["state"] in {"idle", "cancelled"} and found["kind"] == "chatgpt":
            out = {"state": "signed_in", "message": "Signed in to ChatGPT."}
        return {**out, "sign_in": found["kind"], "codex_found": found["installed"],
                **({"codex_message": found["message"]} if out["state"] == "idle" else {})}

    def codex_login_start(self, body: dict[str, Any]) -> dict[str, Any]:
        """Start Codex's device-code sign-in, unless a working sign-in already exists anywhere."""
        if not isinstance(body, dict) or not set(body) <= {"switch_from_api_key"}:
            raise ServiceError(400, "body may contain only: switch_from_api_key")
        switch = body.get("switch_from_api_key", False)
        if not isinstance(switch, bool):
            raise ServiceError(400, "switch_from_api_key must be true or false")
        with self._install_lock:
            if self._install["state"] == "installing":
                return self.codex_login_status()
            self._install = {"state": "", "message": "", "switch": switch}
        pending = self.codex_signin.status()
        if pending["state"] == "pending":
            return {**pending, "sign_in": "none", "codex_found": True}
        found = self.codex_discovery()
        if found["kind"] == "chatgpt":
            return {"state": "signed_in", "message": "Signed in to ChatGPT.", "sign_in": "chatgpt", "codex_found": True}
        if found["kind"] == "api_key" and not switch:
            raise ServiceError(409, "Codex is signed in with an OpenAI API key, not a ChatGPT account. "
                                    "Switch to ChatGPT to use your plan.", reason="api_key_signed_in")
        if found["binary"] is None:
            self._start_codex_install(switch)
            return self.codex_login_status()
        return self._begin_device_login(found["binary"])

    def _begin_device_login(self, binary: Path) -> dict[str, Any]:
        from .codex_login import CodexLoginError
        try:
            out = self.codex_signin.start(binary)
        except CodexLoginError as exc:
            raise ServiceError(502, str(exc), reason="codex_login_failed") from None
        return {**out, "sign_in": "none", "codex_found": True}

    def _start_codex_install(self, switch: bool) -> None:
        with self._install_lock:
            self._install = {"state": "installing", "message": "Installing Codex on the Hermes computer…",
                             "switch": switch}

        def run() -> None:
            try:
                ok = bool(self._codex_install())
            except Exception:  # noqa: BLE001
                logger.exception("speakeasy: installing Codex failed")
                ok = False
            from .codex_transport import _LOGIN_CACHE
            _LOGIN_CACHE.clear()
            if ok:
                found = self.codex_discovery()
                with self._install_lock:
                    cancelled = self._install["state"] != "installing"
                    self._install = {"state": "", "message": "", "switch": switch}
                if found["binary"] is not None and found["kind"] == "none" and not cancelled:
                    try:
                        self._begin_device_login(found["binary"])
                    except ServiceError as exc:
                        with self._install_lock:
                            self._install = {"state": "failed", "message": exc.message, "switch": switch}
                    return
                if found["binary"] is not None:
                    return
            with self._install_lock:
                self._install = {"state": "failed", "switch": switch, "message":
                                 "Couldn't install Codex on the Hermes computer. Run hermes voice setup there, "
                                 "or use Grok or an API key instead."}

        threading.Thread(target=run, daemon=True, name="speakeasy-codex-install").start()

    def codex_login_cancel(self) -> dict[str, Any]:
        with self._install_lock:
            if self._install["state"] in {"installing", "failed"}:
                self._install = {"state": "", "message": "", "switch": False}
        return self.codex_signin.cancel()

    @staticmethod
    def updated_underneath() -> bool:
        """True when the plugin was reinstalled into a running gateway: Hermes re-imports the new
        files but this running server keeps the old ones, and mixing them breaks every handoff
        (seen live: new call code calling the old Runtime.route). Only a restart fixes it."""
        import sys
        live = sys.modules.get(SidebandWorker.__module__)
        return live is not None and getattr(live, "SidebandWorker", SidebandWorker) is not SidebandWorker

    def status(self) -> dict[str, Any]:
        s = self.settings.get()
        discovery = self.codex_discovery()
        found, codex_kind, codex_message = discovery["binary"] is not None, discovery["kind"], discovery["message"]
        signed_in = codex_kind != "none"
        api_key_set = bool(self.openai_key())
        provider = s["voice"]["provider"]
        voice_ready = signed_in if provider == "codex" else api_key_set
        grok_signed_in, grok_key_set, grok_message = self.grok_state()
        grok_ready = grok_beta_on(s) and (grok_signed_in or grok_key_set)
        if provider == "grok":
            voice_ready = grok_ready
        return {
            "assistant_name": s["assistant_name"], "user_name": s["user_name"], "provider": provider,
            "voice": default_voice(s), "voice_ready": voice_ready and not self.updated_underneath(),
            "restart_needed": self.updated_underneath(),
            "codex_found": found, "codex_signed_in": signed_in, "codex_message": codex_message,
            # chatgpt | api_key | none: the app offers "Sign in to ChatGPT" only for none (and a
            # switch for api_key), never while a working ChatGPT sign-in exists (codex_login).
            "codex_sign_in": codex_kind,
            "api_key_set": api_key_set, "brief_state": self.brief.status()["state"],
            # Hermes can run a turn (has an AI provider): ok | missing | unknown (agent_model.py).
            "agent_model": self.model_check.state(),
            "hermes_api_ok": self.agent.health(), "hermes_api_key_set": bool(self.hermes_key()),
            "delivery_target": s["delivery"]["target"], **self.thread_status(),
            "continuity_enabled": s["continuity"]["enabled"], "devices": len(self.devices.devices()),
            "home_control_enabled": s["home_control"]["enabled"],
            "routing_model": routing_model(), "routing_hint": ROUTING_HINT, "routing_explainer": agent_slot.named(ROUTING_EXPLAINER, self.agent_name),
            "routing_choice": self.routing_choices(),
            "advertised_url": s["server"]["advertised_url"], "tailscale_name": s["server"]["tailscale_name"],
            "tunnel": s["server"]["tunnel"] or None,
            # What the owner calls this computer ("Studio Mac"); "" when it has no such name. The apps
            # say "paired with Hermes on <name>" and never show an address (computer_name.py).
            "computer_name": computer_name(),
            "attachments": self.attachment_status(),
            # Grok voice (beta): calls relay audio through the plugin (transport type "relay").
            "grok_beta": grok_beta_on(s), "grok_signed_in": grok_signed_in, "grok_api_key_set": grok_key_set,
            "grok_ready": grok_ready, "grok_message": grok_message,
            # Listening mode: POST /voice/sessions takes "room" (the app sends it only when this is true),
            # also with resume_from (listening mode during a call pauses it, then resumes it with "room").
            "room_listening": True,
            "room_on_resume": True,
            "focus": True,
            # POST /voice/interactions/{id}/input-text takes a typed turn on a live call (the app shows
            # its composer only when this is true; older plugins 404 the route).
            "input_text": True,
            "version": __version__,
            # What this server supports from the UX contract; a missing flag means an older server.
            # Features the agent doesn't offer are off (agent_slot.capabilities).
            "capabilities": agent_slot.capabilities(CAPABILITIES, self.agent),
            # Which agent this server talks to (older apps ignore it; no field = Hermes).
            "agent": agent_slot.agent_info(self.agent, self.host),
        }

    def setup_check(self) -> dict[str, Any]:
        """The Setup check screen's rows (setup_check.py), from the same facts as status()."""
        from . import setup_check
        return setup_check.check(self.status())

    def setup_check_fix(self, row_id: str) -> dict[str, Any]:
        """Do one row's plugin-side fix (e.g. turn Grok voice on), then answer the fresh rows."""
        from . import setup_check
        if not setup_check.run_fix(row_id, self.status(),
                                   turn_on_grok=lambda: self.settings.patch({"beta": {"grok_voice": True}})):
            raise ServiceError(409, "That item has nothing Speakeasy can fix by itself right now.")
        return setup_check.check(self.status())

    def attachment_status(self) -> dict[str, Any]:
        """Whether Hermes reads images (``images``: the input path exists; ``vision``: native,
        described, none or unknown) and the attachment limits. Reads the cached check only."""
        support = getattr(self.agent, "image_support", None) or {}
        return {"images": bool(support.get("images")), "vision": support.get("vision") or "unknown",
                "max_attachments": A.MAX_ATTACHMENTS, "max_image_bytes": A.MAX_IMAGE_BYTES,
                "max_request_image_bytes": A.MAX_REQUEST_IMAGE_BYTES, "max_file_bytes": A.MAX_FILE_BYTES, "max_video_bytes": A.MAX_VIDEO_BYTES,
                "file_types": sorted(A.STAGED_FILE_TYPES)}

    # -- home control ---------------------------------------------------------------------------------
    def get_home(self) -> dict[str, Any]:
        """Settings › Home: on/off, whether Home Assistant is found, and every device it could use."""
        return {**self.home_control.overview(), "explainer": HOME_EXPLAINER}

    def put_home(self, body: dict[str, Any]) -> dict[str, Any]:
        """Turn it on/off and/or set exactly which devices it may use. Turning it on needs Home
        Assistant to answer; the first time, the default picks (lights, thermostats, fans) are saved."""
        if not isinstance(body, dict) or not body or not set(body) <= {"enabled", "entities"}:
            raise ServiceError(400, "body may contain only: enabled, entities")
        patch: dict[str, Any] = {}
        if "entities" in body:
            patch["entities"] = body["entities"]
        if "enabled" in body:
            if not isinstance(body["enabled"], bool):
                raise ServiceError(400, "enabled must be true or false")
            if body["enabled"]:
                found = self.home_control.detect()
                if not found["available"]:
                    raise ServiceError(409, found["reason"])
                if "entities" not in body and self.settings.get()["home_control"]["entities"] is None:
                    from .home_control import default_selection
                    patch["entities"] = default_selection(self.home_control.snapshot().states)
            patch["enabled"] = body["enabled"]
        self.patch_settings({"home_control": patch})
        return self.get_home()

    def thread_status(self) -> dict[str, Any]:
        cap = capability(self.home, D.threads_supported())
        return {"threads_supported": cap["supported"], "threads_reason": cap["reason"],
                "thread_platforms": sorted(THREAD_PLATFORMS)}

    def destinations(self) -> dict[str, Any]:
        return {**D.destinations(self.home), "current": self.settings.get()["delivery"]["target"],
                **self.thread_status()}

    def suggest_channels(self) -> dict[str, Any]:
        """One read-only Hermes run proposes channels; validated, never saved (the app asks)."""
        entries = D.flat_chats(D.destinations(self.home))
        threads_ok = self.thread_status()["threads_supported"]
        try:
            picked = suggest(self._suggest_run, entries, threads_ok)
        except SuggestError as exc:
            raise ServiceError(502, str(exc)) from None
        return {"suggestions": [dict(c, new_thread=c["new_thread"] and c["target"].split(":", 1)[0] in THREAD_PLATFORMS)
                                for c in picked]}

    def onboarding(self) -> dict[str, Any]:
        s = self.settings.get()
        _, signed_in, message = self.codex_state()
        voice_ready = signed_in if s["voice"]["provider"] == "codex" else bool(self.openai_key())
        if s["voice"]["provider"] == "grok":
            grok_signed_in, grok_key_set, message = self.grok_state()
            voice_ready = grok_beta_on(s) and (grok_signed_in or grok_key_set)
        brief_state = self.brief.status()["state"]
        steps = {
            "paired": bool(self.devices.devices()),
            "codex_signed_in": signed_in,
            "voice_ready": voice_ready,
            "names_set": s["onboarding"]["names_set"],
            "delivery_set": s["onboarding"]["delivery_set"],
            "brief_ready": brief_state in {"ready", "edited"},
            "home_offered": s["onboarding"].get("home_offered", False),
        }
        required = ("paired", "voice_ready", "names_set", "delivery_set")
        return {"steps": steps, "complete": all(steps[k] for k in required), "brief_state": brief_state,
                "codex_message": message, "assistant_name": s["assistant_name"], "user_name": s["user_name"],
                "delivery_target": s["delivery"]["target"], "continuity_enabled": s["continuity"]["enabled"],
                "home_control_enabled": s["home_control"]["enabled"],
                "advertised_url": s["server"]["advertised_url"], "tailscale_name": s["server"]["tailscale_name"]}

    def save_onboarding(self, body: dict[str, Any]) -> dict[str, Any]:
        allowed = {"assistant_name", "user_name", "delivery_target", "write_brief", "continuity_enabled", "home_enabled"}
        if not isinstance(body, dict) or not set(body) <= allowed or not body:
            raise ServiceError(400, f"body may contain only: {', '.join(sorted(allowed))}")
        patch: dict[str, Any] = {}
        onboarding: dict[str, bool] = {}
        if "assistant_name" in body or "user_name" in body:
            for key in ("assistant_name", "user_name"):
                if key in body:
                    patch[key] = body[key]
            onboarding["names_set"] = True
        if "delivery_target" in body:
            if not valid_delivery_target(body["delivery_target"]):
                raise ServiceError(400, "delivery_target must be none or a Hermes send target like telegram or discord:<chat_id>")
            patch["delivery"] = {"target": body["delivery_target"]}
            onboarding["delivery_set"] = True
        if "continuity_enabled" in body:
            if not isinstance(body["continuity_enabled"], bool):
                raise ServiceError(400, "continuity_enabled must be true or false")
            patch["continuity"] = {"enabled": body["continuity_enabled"]}
        if "home_enabled" in body:
            # The setup step's answer: yes turns it on with the default device picks, no leaves it off.
            if not isinstance(body["home_enabled"], bool):
                raise ServiceError(400, "home_enabled must be true or false")
            onboarding["home_offered"] = True
        if onboarding:
            patch["onboarding"] = onboarding
        if patch:
            self.patch_settings(patch)
        if body.get("home_enabled") is not None:
            self.put_home({"enabled": body["home_enabled"]})
        if body.get("write_brief") is True:
            try:
                self.brief.rewrite(force=False)
            except BriefInvalid:
                pass
        return {**self.onboarding(), "settings": self.settings.get()}


def transport_answer(transport: Any) -> str:
    return getattr(transport, "_answer", "") or ""

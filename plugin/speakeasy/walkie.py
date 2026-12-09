"""The walkie route: one push-to-talk clip in, a spoken reply out (a pocket device with no screen).

``POST /voice/walkie`` takes one recorded utterance from a paired device (raw audio body, the same
types and caps as ``POST /voice/transcribe``). Hermes writes it down, Home's coordinator answers it
exactly as it answers a voice note typed into Home (so a walkie turn lands in the same Home thread
and starts the same jobs), and the reply says what happened in one ``status``:

- ``heard``: the words arrived and the answer is still being worked out (an acknowledgement may
  already be there to say); poll for the rest.
- ``started``: a job is running; ``task_id`` names it. Poll for its spoken result.
- ``needs_confirmation``: something risky waits for a yes. When ``confirm.by_voice`` is true the
  ``say`` text is the whole exact preview, and the device's next clip answering "yes" or "no"
  decides it (within ``OFFER_S``, for that exact preview only, once). Otherwise it must be approved
  in the Speakeasy app (a step Hermes asked about, an email draft, a preview too long to read out).
- ``done``: the answer, or the job's spoken result.
- ``error``: nothing could be done (no words in the clip, the job stopped); ``say`` says so.

``GET /voice/walkie/{turn_id}`` polls a turn; ``GET /voice/walkie/{turn_id}/audio`` is ``say`` as
speech, made by Hermes' own text-to-speech (whatever ``tts`` provider the user set up) on first ask
and kept briefly. ``say_id`` changes only when ``say`` does, so a device plays each line once.

Nothing here logs the audio or the words. Turns belong to the device that sent them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .calls import ServiceError

logger = logging.getLogger(__name__)

TURN_ID = r"wk_[0-9a-f]{20}"
OFFER_S = 120.0          # a spoken yes counts only this long after the preview was read out
FOCUS_S = 600.0          # "change it to 8" follows the job this device's last turn was about
AUDIO_KEEP_S = 3600.0
POLL_AFTER_S = 3
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}

STATUSES = ("heard", "started", "needs_confirmation", "done", "error")
_NO_LEAD = re.compile(r"(?i)^\W*(?:no|nope|nah|cancel|don't|do\s+not|stop)\b")


def _fallback_spoken() -> str:
    import inspect
    from .text import split_result
    return str(inspect.signature(split_result).parameters["fallback_spoken"].default)


# split_result's stand-in when a task wrote no SPOKEN line ("…details are in the app"): useless on a
# device with no screen, so the walkie says the task's own answer instead.
_NO_SPOKEN_LINE = _fallback_spoken()

NO_WORDS = "I didn't catch that. Hold the button and try again."
SAY_YES_OR_NO = "That approves only this one preview, one time. Say yes or no."
APPROVE_IN_APP = "That needs your OK in the Speakeasy app before it goes ahead."
TOO_LONG_TO_READ = ("That preview is too long to approve safely by voice. "
                    "Review it in the Speakeasy app and approve it there.")

Speaker = Callable[[str, Path], tuple[Path, str]]

MIME_BY_SUFFIX = {".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav",
                  ".m4a": "audio/mp4", ".aac": "audio/aac", ".flac": "audio/flac", ".webm": "audio/webm"}


def hermes_speaker(text: str, base: Path) -> tuple[Path, str]:
    """Hermes' own text-to-speech for ``text``, written next to ``base`` (the provider picks the
    format). Raises ServiceError 503 when this Hermes can't speak."""
    try:
        from tools.tts_tool import text_to_speech_tool  # type: ignore
    except Exception:  # noqa: BLE001 - an older Hermes or a broken install
        raise ServiceError(503, "Text to speech isn't available on this Hermes.", reason="no_tts") from None
    got = json.loads(text_to_speech_tool(text, output_path=str(base.with_suffix(".mp3"))))
    path = Path(str(got.get("file_path") or "")) if got.get("success") else None
    if path is None or not path.is_file():
        raise ServiceError(503, "Couldn't turn the reply into speech. Check the text to speech setup in Hermes.",
                           reason="tts_failed")
    return path, MIME_BY_SUFFIX.get(path.suffix.lower(), "application/octet-stream")


class Walkie:
    def __init__(self, svc: Any, speaker: Speaker | None = None, clock: Callable[[], float] = time.time):
        self.svc = svc
        self.store = svc.store
        self.speaker = speaker or hermes_speaker
        self.clock = clock
        self.dir = Path(svc.dir) / "walkie"
        self._audio_lock = threading.Lock()
        with self.store._lock, self.store._db:
            # One row per clip. kind: home (the coordinator's turn ``message_id``), confirm (a spoken
            # answer to ``offer``), said (a fixed line, e.g. no words). ``offer``: the exact preview
            # this turn read out ({run_id, index, sha256, at}), which the device's next clip may answer.
            self.store._db.execute("""CREATE TABLE IF NOT EXISTS walkie_turns (
                turn_id TEXT PRIMARY KEY, device_id TEXT NOT NULL, client_id TEXT, created REAL NOT NULL,
                kind TEXT NOT NULL, message_id TEXT, run_id TEXT, status TEXT, said TEXT,
                transcript TEXT, answer TEXT, offer TEXT)""")
            self.store._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS walkie_client ON walkie_turns(device_id, client_id) "
                                   "WHERE client_id IS NOT NULL")

    # -- rows ------------------------------------------------------------------------------------
    _COLS = ("turn_id", "device_id", "client_id", "created", "kind", "message_id", "run_id", "status", "said",
             "transcript", "answer", "offer")

    def _row(self, where: str, args: tuple) -> dict[str, Any] | None:
        with self.store._lock:
            got = self.store._db.execute(f"SELECT {', '.join(self._COLS)} FROM walkie_turns {where} "
                                         "ORDER BY created DESC, rowid DESC LIMIT 1", args).fetchone()
        if got is None:
            return None
        row: dict[str, Any] = dict(zip(self._COLS, got))
        try:
            row["offer"] = json.loads(row["offer"]) if row["offer"] else None
        except ValueError:
            row["offer"] = None
        return row

    def _insert(self, device_id: str, client_id: str | None, kind: str, **fields: Any) -> str:
        turn_id = "wk_" + secrets.token_hex(10)
        values = {"turn_id": turn_id, "device_id": device_id, "client_id": client_id, "created": self.clock(),
                  "kind": kind, **fields}
        with self.store._lock, self.store._db:
            self.store._db.execute(f"INSERT INTO walkie_turns ({', '.join(values)}) VALUES "
                                   f"({', '.join('?' * len(values))})", tuple(values.values()))
        return turn_id

    def _set_offer(self, turn_id: str, offer: dict[str, Any] | None) -> None:
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE walkie_turns SET offer=? WHERE turn_id=?",
                                   (json.dumps(offer) if offer else None, turn_id))

    def _owned(self, turn_id: str, device_id: str) -> dict[str, Any]:
        row = self._row("WHERE turn_id=? AND device_id=?", (turn_id, device_id))
        if row is None:
            raise ServiceError(404, "not found")
        return row

    # -- a clip arrives --------------------------------------------------------------------------
    def clip(self, upload: dict[str, Any], data: bytes, device_id: str) -> dict[str, Any]:
        """``POST /voice/walkie`` after its checked body arrived. Idempotent on the client id: a
        retry is never transcribed, answered or approved twice."""
        if len(data) != upload["size"]:
            raise ServiceError(400, "upload ended early")
        fields = upload["fields"]
        client_id = fields.get("client_id")
        if client_id:
            again = self._row("WHERE device_id=? AND client_id=?", (device_id, client_id))
            if again is not None:
                return self.view(again, transcript=True)
        note, transcript = self.svc._voice_note(client_id, upload["suffix"], data)
        words = " ".join((transcript or "").split())
        if not words:
            turn = self._insert(device_id, client_id, "said", status="error", said=NO_WORDS)
            return self.view(self._owned(turn, device_id), transcript=True)
        answered = self._answer_offer(device_id, client_id, words)
        if answered is not None:
            return self.view(self._owned(answered, device_id), transcript=True)
        body: dict[str, Any] = {"text": words}
        if client_id:
            body["client_id"] = "wk-" + client_id[:60]
        focus = self._focus(device_id)
        if focus:
            body["focus"] = focus
        turn = self._insert(device_id, client_id, "home", transcript=words)
        try:
            got = self.svc.home_chat.message(body, device_id, voice={"duration": upload["duration"]}, job_text=note)
        except ServiceError as exc:
            with self.store._lock, self.store._db:
                self.store._db.execute("UPDATE walkie_turns SET kind='said', status='error', said=? WHERE turn_id=?",
                                       (exc.message or "That didn't go through. Try again.", turn))
            return self.view(self._owned(turn, device_id), transcript=True)
        message_id = str((got.get("message") or {}).get("id") or "")
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE walkie_turns SET message_id=?, run_id=? WHERE turn_id=?",
                                   (message_id[2:] if message_id.startswith("m:") else message_id or None,
                                    got.get("run_id") if isinstance(got.get("run_id"), str) else None, turn))
        return self.view(self._owned(turn, device_id), transcript=True)

    def _focus(self, device_id: str) -> str | None:
        last = self._row("WHERE device_id=? AND run_id IS NOT NULL", (device_id,))
        if last and self.clock() - float(last["created"]) < FOCUS_S:
            return str(last["run_id"])
        return None

    def _answer_offer(self, device_id: str, client_id: str | None, words: str) -> str | None:
        """The device's next clip after a preview was read out: a yes or a no decides that exact
        preview (once); a vague yes ("always", "for the session") is asked again; anything else is a
        new message and leaves the preview waiting."""
        from . import router
        from .confirms import Conflict
        holder = self._latest_offer(device_id)
        offer = holder["offer"] if holder else None
        if holder is None or not offer or self.clock() - float(offer.get("at") or 0) > OFFER_S:
            return None
        choice = router.approval_answer(words)
        if choice is None and _NO_LEAD.match(words):
            choice = "deny"   # "no, don't buy it": cancelling is the safe reading of a leading no
        if choice is None:
            return None
        if choice not in {"yes", "once", "deny"}:
            return self._insert(device_id, client_id, "said", status="needs_confirmation", said=SAY_YES_OR_NO,
                                transcript=words, run_id=offer["run_id"])
        self._set_offer(holder["turn_id"], None)   # one answer per reading, whatever it decides
        view = self._pending_view(offer["run_id"], int(offer["index"]))
        if view is None or view.get("sha256") != offer["sha256"]:
            # The card changed or was decided elsewhere since it was read out: never spend a yes on it.
            return self._insert(device_id, client_id, "said", status="error", transcript=words,
                                run_id=offer["run_id"],
                                said="That preview changed or was already decided. Nothing was approved.")
        from .confirm_actions import decide
        action = "cancel" if choice == "deny" else "approve"
        try:
            got = decide(self.svc, offer["run_id"], int(offer["index"]), offer["sha256"], action, source="walkie")
            said, ok = str(got.get("message") or "The decision was recorded."), bool(got.get("ok", True))
        except Conflict as exc:
            said, ok = str(exc), False
        return self._insert(device_id, client_id, "confirm", status=None if ok else "error", said=said,
                            transcript=words, run_id=offer["run_id"], answer=action,
                            offer=json.dumps({"run_id": offer["run_id"], "index": int(offer["index"]),
                                              "sha256": offer["sha256"], "at": 0}))

    def _latest_offer(self, device_id: str) -> dict[str, Any] | None:
        """The preview this device heard last (newest reading, whichever turn read it)."""
        with self.store._lock:
            got = self.store._db.execute(
                "SELECT turn_id FROM walkie_turns WHERE device_id=? AND offer IS NOT NULL "
                "ORDER BY CAST(json_extract(offer, '$.at') AS REAL) DESC LIMIT 1", (device_id,)).fetchone()
        return self._row("WHERE turn_id=?", (got[0],)) if got else None

    def _pending_view(self, run_id: str, index: int) -> dict[str, Any] | None:
        found = self.store.run_result(run_id)
        views = (found[1].get("views") if found else None) or []
        if not 0 <= index < len(views):
            return None
        view = views[index]
        return view if isinstance(view, dict) and view.get("kind") == "confirm" and view.get("state") == "pending" else None

    # -- what a turn says now ----------------------------------------------------------------------
    def poll(self, turn_id: str, device_id: str) -> dict[str, Any]:
        return self.view(self._owned(turn_id, device_id))

    def view(self, row: dict[str, Any], transcript: bool = False) -> dict[str, Any]:
        status, say, extra = self._state(row)
        out: dict[str, Any] = {"turn_id": row["turn_id"], "status": status, "say": say,
                               "say_id": hashlib.sha256(say.encode()).hexdigest()[:16] if say else None,
                               "audio_url": f"/voice/walkie/{row['turn_id']}/audio" if say else None,
                               "task_id": row.get("run_id") or None,
                               "poll": status in {"heard", "started"} or bool(extra.get("poll"))}
        if out["poll"]:
            out["poll_after_s"] = POLL_AFTER_S
        if "confirm" in extra:
            out["confirm"] = extra["confirm"]
        if "progress" in extra:
            out["progress"] = extra["progress"]
        if transcript:
            out["transcript"] = row.get("transcript") or ""
        return out

    def _state(self, row: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        kind = row["kind"]
        if kind == "said":
            return row["status"] or "done", row["said"] or "", {}
        if kind == "confirm":
            return self._confirm_state(row)
        return self._home_state(row)

    def _confirm_state(self, row: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        """After a spoken yes: "Approved. Waiting for confirmation." until the service's receipt
        (or a failure) lands on the card, then what actually happened."""
        if row["status"] == "error":
            return "error", row["said"] or "", {}
        if row["answer"] == "cancel":
            return "done", row["said"] or "Cancelled.", {}
        offer = row["offer"] or {}
        found = self.store.run_result(row["run_id"])
        views = (found[1].get("views") if found else None) or []
        index = int(offer.get("index", -1))
        view = views[index] if 0 <= index < len(views) and isinstance(views[index], dict) else {}
        state = view.get("state")
        if state == "approved":
            return "started", row["said"] or "Approved. Waiting for confirmation.", {}
        from .confirms import line
        said = line({"views": [view]}) or row["said"] or ""
        said = said.replace(" · #", ". Reference ")   # the screen's "summary · #ref", for the ear
        if state == "pending" and view.get("sha256") != offer.get("sha256"):
            # The service asked again with different terms: a fresh preview, read out as a new offer.
            return self._offer(row, row["run_id"], index, view, lead="The preview changed. ")
        if state in {"unverified", "failed"}:
            return "error", said, {}
        return "done", said, {}

    def _home_state(self, row: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
        chat = self.svc.home_chat
        mid = row["message_id"]
        if not mid:
            return "heard", "", {}
        user = chat._rows("WHERE id=?", (mid,), limit=1)
        user = user[0] if user else {}
        replies = chat._rows("WHERE reply_to=? AND role='assistant'", (mid,), limit=10)
        from .home_chat import PART_DONE, PART_ACK
        said_rows = [r for r in replies if r.get("part") != PART_DONE]
        answer = next((r["text"] for r in reversed(said_rows) if r.get("part") != PART_ACK and r.get("text")), "")
        ack = next((r["text"] for r in said_rows if r.get("part") == PART_ACK and r.get("text")), "")
        run_id = row.get("run_id") or user.get("run_id")
        if run_id and run_id != row.get("run_id"):
            with self.store._lock, self.store._db:
                self.store._db.execute("UPDATE walkie_turns SET run_id=? WHERE turn_id=?", (run_id, row["turn_id"]))
            row = {**row, "run_id": run_id}
        if chat.pending("m:" + mid):
            return "heard", ack, {}
        reply = answer or ack
        if not run_id:
            if user.get("action") == "interrupted" or not reply:
                return "error", reply or "That didn't go through. Try again.", {}
            return "done", reply, {}
        return self._job_state(row, run_id, reply)

    def _job_state(self, row: dict[str, Any], run_id: str, reply: str) -> tuple[str, str, dict[str, Any]]:
        work = self.store.work(run_id) or {}
        status = work.get("status")
        if status == "waiting_for_approval":
            return "needs_confirmation", APPROVE_IN_APP, {"confirm": {"by_voice": False}, "poll": True}
        if status not in TERMINAL:
            progress = work.get("short_status")
            # SPK-772: never a bare stock "On it."; with no reply of Home's own the job's name says it.
            if not reply:
                from .home_chat import job_name
                name = job_name(work.get("title"))
                reply = f"Working on {name}." if name else ""
            return "started", reply, {"progress": progress} if progress else {}
        result = work.get("result") or {}
        for index, view in enumerate(result.get("views") or []):
            if isinstance(view, dict) and view.get("kind") == "confirm" and view.get("state") == "pending":
                return self._offer(row, run_id, index, view)
        if any(isinstance(d, dict) and d.get("status") in {"pending", "revising"} for d in work.get("email_drafts") or []):
            return ("needs_confirmation", "The email is drafted. " + APPROVE_IN_APP,
                    {"confirm": {"by_voice": False}})
        key = self.store.key_for_run(run_id) or ""
        words = None
        if status == "completed" and not (result.get("question") and self.store.question_state(key) == "open"):
            words = " ".join(str(result.get("spoken") or "").split()) or None
            if words == _NO_SPOKEN_LINE:
                words = None   # the task wrote no line for the ear: its own answer instead (below)
        if not words:
            try:
                words = self.svc.home_chat._finish_words(run_id, key, status)
            except Exception:  # noqa: BLE001 - a plain line below
                logger.debug("speakeasy: walkie finish line unavailable", exc_info=True)
        if status == "completed":
            return "done", words or "Done.", {}
        if status == "cancelled":
            return "done", words or "That job was stopped.", {}
        return "error", words or "That job stopped before finishing.", {}

    def _offer(self, row: dict[str, Any], run_id: str, index: int, view: dict[str, Any],
               lead: str = "Before I do that: ") -> tuple[str, str, dict[str, Any]]:
        """Read out the whole exact preview and remember that this device heard this digest now, so
        its next clip can answer it. A preview too long to read safely goes to the app instead."""
        from .confirm_voice import SPOKEN_PREVIEW_MAX, spoken_preview
        try:
            preview = spoken_preview(view)
        except (KeyError, TypeError, IndexError):
            preview = ""
        if not preview or len(preview) > SPOKEN_PREVIEW_MAX:
            return "needs_confirmation", TOO_LONG_TO_READ, {"confirm": {"by_voice": False}}
        offer = row.get("offer") or {}
        if offer.get("sha256") != view.get("sha256") or self.clock() - float(offer.get("at") or 0) > OFFER_S / 2:
            # A new preview, or one read out a while ago: its clock restarts as the device hears it again.
            self._set_offer(row["turn_id"], {"run_id": run_id, "index": index, "sha256": view["sha256"],
                                             "at": self.clock()})
        return ("needs_confirmation", lead + preview + ". Approve this preview? Say yes or no.",
                {"confirm": {"by_voice": True, "expires_in_s": int(OFFER_S)}})

    # -- speech ----------------------------------------------------------------------------------
    def audio(self, turn_id: str, device_id: str) -> tuple[bytes, str]:
        """``GET /voice/walkie/{turn_id}/audio``: the turn's current ``say`` as speech."""
        row = self._owned(turn_id, device_id)
        say = self.view(row)["say"]
        if not say:
            raise ServiceError(404, "Nothing to say yet.")
        digest = hashlib.sha256(say.encode()).hexdigest()[:16]
        with self._audio_lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            try:
                self.dir.chmod(0o700)
            except OSError:
                pass
            now = time.time()
            for old in self.dir.iterdir():
                try:
                    if now - old.stat().st_mtime > AUDIO_KEEP_S:
                        old.unlink()
                except OSError:
                    pass
            cached = sorted(self.dir.glob(f"{turn_id}-{digest}.*"))
            if cached:
                path = cached[0]
                mime = MIME_BY_SUFFIX.get(path.suffix.lower(), "application/octet-stream")
            else:
                path, mime = self.speaker(say, self.dir / f"{turn_id}-{digest}")
                want = self.dir / f"{turn_id}-{digest}{path.suffix}"
                if path != want:
                    path = Path(path).replace(want)
        return path.read_bytes(), mime

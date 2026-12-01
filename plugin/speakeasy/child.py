"""The Speakeasy server process (SPK-682): the app port, Home, history, calls, push, the brief.

Started and watched by the gateway connector (connector.py) as
``python -c <boot> <package> <plugin dir> <home> <host> <port> --speakeasy-server-child``. The first
line on stdin is a JSON hello ``{"token", "bridge_url", "wired", "connector_version"}``; the child
answers ``READY <bridge port>`` on stdout once the app port is serving. It exits when the gateway
closes stdin (a gateway that stops or dies never leaves this process behind) or on SIGTERM, handing
open runs over to the next start the same way a live reload does.

What only the gateway has is asked over the bridge (bridge.py): whether an agent turn is still
running (liveness) and the secure-input prompts an agent turn waits on (the gateway's prompt hooks
call this process's ``secure_*`` methods).
"""
from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BIND_WAIT_S = 30.0       # the previous process may still be letting go of the port
STOP_GRACE_S = 20.0      # a stop that hangs longer than this exits anyway
CHILD_ENV = "SPEAKEASY_SERVER_CHILD"
PARENT_ENV = "SPEAKEASY_SERVER_PARENT"   # set by connector.py: the pid that started this process
PARENT_POLL_S = 0.5      # parent-death check; a gateway killed with -9 takes this process with it in < 5 s


def in_child() -> bool:
    return os.environ.get(CHILD_ENV) == "1"


_ON_PARENT_DEATH: dict[str, threading.Event] = {}


def _expected_parent() -> int:
    try:
        return int(os.environ.get(PARENT_ENV) or 0)
    except ValueError:
        return 0


def _watch_parent_from_birth(parent: int) -> None:
    """Exit at once if the process that started this one is gone, from the first line of main().

    The parent pid comes from the environment, not from ``getppid()`` once start-up is done: a
    parent that died during the up-to-30 s start-up has already handed this process to launchd
    (ppid 1), and comparing against *that* would never notice (SPK-688). Still starting: exit at
    once. Serving: main() handed in its stop event, so open runs are handed over first; a stop
    that hangs still exits."""
    def run() -> None:
        while os.getppid() == parent:
            time.sleep(PARENT_POLL_S)
        stop = _ON_PARENT_DEATH.get("stop")
        if stop is None:
            os._exit(3)  # still starting: nothing to hand over
        stop.set()
        time.sleep(STOP_GRACE_S + 2)
        os._exit(3)

    threading.Thread(target=run, daemon=True, name="speakeasy-parent-death").start()


class _LineFormatter(logging.Formatter):
    """One record per line, ``LEVEL|logger|message``; the connector logs it again in the gateway so
    agent.log reads as before. Newlines inside a message (tracebacks) are folded."""

    def format(self, record: logging.LogRecord) -> str:
        text = record.getMessage()
        if record.exc_info:
            text += " | " + self.formatException(record.exc_info)
        return f"{record.levelno}|{record.name}|" + text.replace("\r", " ").replace("\n", " ⏎ ")


def _setup_logging() -> None:
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_LineFormatter())
    root = logging.getLogger()
    for old in list(root.handlers):
        root.removeHandler(old)
    root.addHandler(handler)
    root.setLevel(logging.INFO)


def _quiet_plugin_discovery(home: Path) -> None:
    """Hermes discovers and loads every user plugin the first time something fires a hook (an
    auxiliary model call does). This process must not: other plugins would start their own threads
    and servers a second time, and the loader would re-import Speakeasy underneath the running
    server. Mark discovery done, then register only Speakeasy's own transcription hook (the hint it
    adds to a voice message's transcription is set and read here)."""
    try:
        from hermes_cli import plugins as P  # type: ignore
        manager = P.get_plugin_manager()
        manager._discovered = True
        from . import transcribe
        manager._hooks.setdefault("pre_transcription", []).append(transcribe.pre_transcription)
        # Routing's auxiliary task (its timeout default and the user's model pick for it)
        from hermes_cli.plugins_aux_tasks import build_auxiliary_task_entry  # type: ignore
        from .router import AUX_DESCRIPTION, AUX_DISPLAY_NAME, AUX_TASK
        manager._aux_tasks[AUX_TASK] = build_auxiliary_task_entry(
            "speakeasy", "speakeasy", AUX_TASK, display_name=AUX_DISPLAY_NAME, description=AUX_DESCRIPTION,
            defaults={"timeout": 3}, inherit_from=None, registered=manager._aux_tasks)
    except Exception as exc:
        logger.info("speakeasy: plugin discovery not suppressed in the server process (%s)", type(exc).__name__)


class _ChildHost:
    """HermesHost, except liveness: the running-agent table lives in the gateway process."""

    def __init__(self, base: Any, gateway: Any):
        self._base, self._gateway = base, gateway
        self.kind, self.home = base.kind, base.home

    def __getattr__(self, name: str) -> Any:
        return getattr(self._base, name)

    def session_activity(self, session_id: str | None) -> dict[str, Any] | None:
        if not session_id:
            return None
        try:
            got = self._gateway.call("activity", timeout=3.0, session_id=session_id)
        except Exception:
            return None
        return got if isinstance(got, dict) else None


def _handlers(service: Any) -> dict[str, Any]:
    from . import secure_input as S
    from . import context_use as CU

    def target(session_key: str = "", session_id: str = "") -> dict[str, Any] | None:
        found = service._secure_target(session_key or "", session_id or "")
        if found is None:
            return None
        return {"key": found.key, "run_id": found.run_id, "session_id": found.session_id,
                "title": found.title, "device_id": found.device_id}

    def ask(kind: str, target: dict[str, Any], session_key: str = "", session_id: str = "",
            kwargs: dict[str, Any] | None = None) -> dict[str, Any]:
        t = S.Target(key=str(target.get("key") or ""), run_id=target.get("run_id"),
                     session_id=target.get("session_id"), title=str(target.get("title") or ""),
                     device_id=str(target.get("device_id") or ""))

        def cancelled() -> bool:
            if service._stop.is_set():
                return True
            try:
                return service._secure_target(session_key, session_id) is None
            except Exception:
                return False

        report: dict[str, Any] = {}
        allowed = {"env_var", "prompt", "metadata", "command", "origin", "site", "hint", "timeout"}
        extra = {k: v for k, v in (kwargs or {}).items() if k in allowed}
        buf = service.secure.ask(kind, t, cancelled=cancelled, report=report, **extra)
        if buf is None:
            return {"value": None, "outcome": report.get("outcome") or ""}
        try:
            # Output scrubbing happens here too (run events are read in this process).
            text = bytes(buf).decode("utf-8", "replace")
            if kind == "login":
                with contextlib.suppress(ValueError, AttributeError):
                    service.secure.remember(str(json.loads(text).get("password") or ""))
            elif kind in ("secret", "sudo"):
                service.secure.remember(text.strip() if kind == "secret" else text)
            del text
            return {"value": base64.b64encode(bytes(buf)).decode("ascii"), "outcome": report.get("outcome") or ""}
        finally:
            S._wipe(buf)

    def inputs(method: str, args: list[Any] | None = None) -> Any:
        if method not in {"key_state", "set_key_state", "add_note", "take_notes", "hold_code", "take_code"}:
            raise ValueError("unknown method")
        return getattr(service.secure, method)(*(args or []))

    def context(session_id: str, rec: dict[str, Any]) -> bool:
        CU.adopt(session_id, rec)
        return True

    return {
        "ping": lambda: {"pid": os.getpid()},
        "busy": lambda: bool(service.busy()),
        "secure_target": target,
        "secure_ask": ask,
        "secure_inputs": inputs,
        "context": context,
    }


def _bind(home: Path, host: str, port: int, service: Any) -> Any:
    from .server import SpeakeasyServer
    deadline = time.monotonic() + BIND_WAIT_S
    while True:
        try:
            return SpeakeasyServer(service, host, port)
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.5)


def main(argv: list[str]) -> int:
    home, host, port = Path(argv[0]), argv[1], int(argv[2])
    parent = _expected_parent() or os.getppid()
    _watch_parent_from_birth(parent)
    os.environ[CHILD_ENV] = "1"  # before anything can start another server process from here
    hello = json.loads(sys.stdin.buffer.readline() or b"{}")
    _setup_logging()
    os.environ["HERMES_HOME"] = str(home)
    _quiet_plugin_discovery(home)

    from . import bridge, router
    from . import host as host_mod
    from . import secure_input as S
    router.bind_home(home)
    gateway = bridge.RpcClient(hello["bridge_url"], hello["token"])
    child_host = _ChildHost(host_mod.HermesHost(home), gateway)
    host_mod.bind(child_host)  # type: ignore[arg-type]

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    from .service import VoiceService
    service = VoiceService(home, host=child_host)  # type: ignore[arg-type]
    # The prompts themselves are hooked in the gateway (where agent turns run); here the requests
    # wait for the app's answer, and run output is scrubbed of anything typed into a secure box.
    S._ACTIVE["inputs"], S._ACTIVE["resolve"] = service.secure, service._secure_target
    if isinstance(hello.get("wired"), dict):
        service.secure_wired = {k: bool(v) for k, v in hello["wired"].items()}
    setattr(service, "run_mode", {"mode": "child", "pid": os.getpid(),
                                  "connector_version": str(hello.get("connector_version") or "")})
    server = _bind(home, host, port, service)
    server.start()
    rpc = bridge.RpcServer(hello["token"], _handlers(service), name="speakeasy-bridge-child").start()

    out = sys.stdout
    out.write(f"READY {rpc.port}\n")
    out.flush()
    _ON_PARENT_DEATH["stop"] = stop  # serving now: a dead parent gets the clean stop below
    sys.stdout = sys.stderr  # a stray print() must never block on a pipe nobody reads

    def watch_parent() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except Exception:
            pass
        stop.set()  # stdin closed: the gateway stopped (or died)

    threading.Thread(target=watch_parent, daemon=True, name="speakeasy-parent-watch").start()
    while not stop.wait(PARENT_POLL_S):
        if os.getppid() != parent:
            stop.set()

    def bail() -> None:
        time.sleep(STOP_GRACE_S)
        os._exit(1)

    threading.Thread(target=bail, daemon=True).start()
    logger.info("speakeasy: server process %d stopping", os.getpid())
    try:
        rpc.stop()
        server.stop()
    except Exception as exc:
        logger.warning("speakeasy: server process stop failed: %s", type(exc).__name__)
    logging.shutdown()
    os._exit(0)

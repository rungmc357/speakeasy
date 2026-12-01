"""The gateway side of the Speakeasy server process (SPK-682).

The Hermes gateway runs Discord, Telegram, cron and every agent turn in one Python process that
shares one interpreter lock. When it gets busy, requests served from the same process wait behind
all of it (Nov 30: Home requests waited 10-120 s for 0.2 s of database work). So the Speakeasy server
runs as its own process (child.py) on the same port, and the gateway keeps only a thin connector:

* it starts the server process and restarts it with backoff if it dies;
* it answers the server's "is this agent turn still running?" (liveness);
* it hooks Hermes' secret, sudo and website-login prompts for Speakeasy's runs (they block an agent
  thread here) and forwards each to the server process, where the app answers it;
* it forwards each model call's token count (context use) to the server's store.

``ChildServer`` keeps the reloader's small server contract (``start``, ``stop``, ``service.busy()``,
``base_url``), so a plugin update restarts the server process when no call is live, as before.

``speakeasy.server_mode`` in config.yaml (``child`` by default, or ``inprocess``) or the
``SPEAKEASY_SERVER_MODE`` environment variable picks the mode. If the server process can't start,
the reloader falls back to the in-process server on its own, and ``/health`` says so.
"""
from __future__ import annotations

import atexit
import base64
import contextlib
import json
import logging
import os
import queue
import secrets
import signal
import subprocess
import sys
import threading
import time
import weakref
from pathlib import Path
from typing import Any

from . import bridge

logger = logging.getLogger(__name__)

MODES = ("child", "inprocess")
DEFAULT_MODE = "child"
START_TIMEOUT_S = 90.0
STOP_TIMEOUT_S = 25.0
RESTART_MIN_S = 1.0
RESTART_MAX_S = 30.0
HEALTHY_S = 60.0          # a process that ran this long resets the restart backoff
MAX_FAST_RESTARTS = 5     # this many short-lived processes in a row: stop restarting (SPK-688)
PID_FILE = "server-process.json"
MARKER = "--speakeasy-server-child"
ENV_MODE = "SPEAKEASY_SERVER_MODE"
ENV_PARENT = "SPEAKEASY_SERVER_PARENT"   # the pid that started the server process (its parent-death check)

# Runs in the new process: import the plugin under the same package name the gateway uses, so its
# modules and log names match, then hand over to child.main.
_BOOT = (
    "import importlib, importlib.util, sys, types\n"
    "pkg, plugin_dir = sys.argv[1], sys.argv[2]\n"
    "parent = pkg.rpartition('.')[0]\n"
    "if parent and parent not in sys.modules:\n"
    "    ns = types.ModuleType(parent); ns.__path__ = []; ns.__package__ = parent; sys.modules[parent] = ns\n"
    "spec = importlib.util.spec_from_file_location(pkg, plugin_dir + '/__init__.py',\n"
    "                                              submodule_search_locations=[plugin_dir])\n"
    "mod = importlib.util.module_from_spec(spec); mod.__package__ = pkg; mod.__path__ = [plugin_dir]\n"
    "sys.modules[pkg] = mod; spec.loader.exec_module(mod)\n"
    "sys.exit(importlib.import_module(pkg + '.child').main(sys.argv[3:]))\n"
)


def choose_mode(home: Path) -> str:
    """``child`` or ``inprocess``: the environment override, else config.yaml's
    ``speakeasy.server_mode``, else the default."""
    raw = os.environ.get(ENV_MODE, "").strip().lower()
    if not raw:
        try:
            from .settings import hermes_config
            block = hermes_config(home).get("speakeasy")
            raw = str((block or {}).get("server_mode") or "").strip().lower() if isinstance(block, dict) else ""
        except Exception:
            raw = ""
    return raw if raw in MODES else DEFAULT_MODE


class StartFailed(RuntimeError):
    pass


# Every live server process this interpreter started. A gateway (or a test run) that exits without
# stopping one still takes it down on the way out; one killed with -9 can't, so the server process
# also watches for its parent's death itself (child.py).
_LIVE: "weakref.WeakSet[ChildServer]" = weakref.WeakSet()


def _child_path() -> list[str]:
    """The import path for the server process: this one's, minus the directory of the script this
    process was started as, unless something already imported came from there.

    That directory is on ``sys.path`` only because it holds the script, and a file in it can shadow
    a Hermes package in the server process: a stand-in gateway named ``gateway.py`` made every
    server process re-run that script on ``import gateway`` and start another server process, one
    inside the other, until two test machines ran out of processes (SPK-688)."""
    paths = [p for p in sys.path if p and os.path.isdir(p)]
    main_file = getattr(sys.modules.get("__main__"), "__file__", None)
    if not main_file:
        return paths
    script_dir = os.path.realpath(os.path.dirname(os.path.abspath(main_file)))
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None)
        if name != "__main__" and f and os.path.realpath(f).startswith(script_dir + os.sep):
            return paths  # the parent imports from there too: keep it
    return [p for p in paths if os.path.realpath(p) != script_dir]


def _kill_group(proc: subprocess.Popen, sig: int) -> None:
    """Signal the server process and everything it started: it leads its own process group."""
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass
    except OSError:
        with contextlib.suppress(OSError):
            proc.send_signal(sig)


@atexit.register
def _stop_all_at_exit() -> None:
    for srv in list(_LIVE):
        with contextlib.suppress(Exception):
            srv._stopping.set()
            if srv.proc is not None:
                _kill_group(srv.proc, signal.SIGKILL)


# -- secure input, gateway side -------------------------------------------------------------------
class RemoteInputs:
    """Stands in for ``secure_input.SecureInputs`` in the gateway: the prompt callbacks
    (secure_input.secret_callback and friends) run unchanged on the agent thread, and every request
    goes to the server process, where the app sees and answers it."""

    def __init__(self, rpc: bridge.RpcClient):
        from . import secure_input as S
        self._rpc = rpc
        self._lock = threading.Lock()
        self._sudo_granted: set[str] = set()   # read by secure_input.after_tool_call on this side
        self.prints = S._Fingerprints()        # scrub_text/scrub_bytes on this side

    def _call(self, method: str, *args: Any, default: Any = None) -> Any:
        try:
            return self._rpc.call("secure_inputs", timeout=5.0, method=method, args=list(args))
        except bridge.BridgeError as exc:
            logger.warning("speakeasy: secure input %s did not reach the server: %s", method, exc)
            return default

    def key_state(self, key: str, env_var: str) -> str:
        return str(self._call("key_state", key, env_var, default="") or "")

    def set_key_state(self, key: str, env_var: str, state: str) -> None:
        self._call("set_key_state", key, env_var, state)

    def add_note(self, key: str, note: str) -> None:
        self._call("add_note", key, note)

    def take_notes(self, key: str) -> list[str]:
        got = self._call("take_notes", key, default=[])
        return [str(n) for n in got] if isinstance(got, list) else []

    def hold_code(self, key: str, site: str, code: str) -> None:
        self._call("hold_code", key, site, code)

    def take_code(self, key: str, site: str) -> str:
        return str(self._call("take_code", key, site, default="") or "")

    def remember(self, value: str) -> None:
        """Fingerprinted here only: the server process remembered the value when it handed it over."""
        from . import secure_input as S
        S.SecureInputs.remember(self, value)  # type: ignore[arg-type]

    def scrub(self, text: str) -> str:
        return self.prints.scrub(text)

    def ask(self, kind: str, target: Any, *, cancelled: Any = None, report: dict | None = None,
            **kwargs: Any) -> bytearray | None:
        from . import secure_input as S
        session_key, session_id, _ = S._current_turn()   # this agent thread's turn
        wait = min(S.TIMEOUT_S, float(kwargs.get("timeout") or S.TIMEOUT_S))
        if kind in ("login", "code"):
            wait = min(S.LOGIN_TIMEOUT_S, float(kwargs.get("timeout") or S.LOGIN_TIMEOUT_S))
        t = {"key": target.key, "run_id": target.run_id, "session_id": target.session_id,
             "title": target.title, "device_id": target.device_id}
        try:
            got = self._rpc.call("secure_ask", timeout=wait + 15.0, kind=kind, target=t, session_key=session_key,
                                 session_id=session_id, kwargs=kwargs)
        except bridge.BridgeError as exc:
            logger.warning("speakeasy: secure %s request did not reach the server: %s", kind, exc)
            got = {"value": None, "outcome": "cancelled"}
        if report is not None:
            report["outcome"] = (got or {}).get("outcome") or ""
        value = (got or {}).get("value")
        if not value:
            return None
        try:
            return bytearray(base64.b64decode(value))
        except ValueError:
            return None


def _remote_resolve(rpc: bridge.RpcClient):
    def resolve(session_key: str, session_id: str) -> Any:
        from . import secure_input as S
        try:
            got = rpc.call("secure_target", timeout=5.0, session_key=session_key or "", session_id=session_id or "")
        except bridge.BridgeError:
            return None
        if not isinstance(got, dict):
            return None
        return S.Target(key=str(got.get("key") or ""), run_id=got.get("run_id"), session_id=got.get("session_id"),
                        title=str(got.get("title") or ""), device_id=str(got.get("device_id") or ""))
    return resolve


# -- context use, gateway side --------------------------------------------------------------------
class _ContextForwarder:
    """Model-call records from the gateway's hook, sent to the server process off the agent's thread."""

    def __init__(self, rpc: bridge.RpcClient):
        self._rpc = rpc
        self._q: queue.Queue = queue.Queue(maxsize=1000)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="speakeasy-context-forward")
        self._thread.start()

    def record(self, session_id: str, rec: dict[str, Any]) -> None:
        with contextlib.suppress(queue.Full):
            self._q.put_nowait((session_id, rec))

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                sid, rec = self._q.get(timeout=0.5)
            except queue.Empty:
                continue
            with contextlib.suppress(bridge.BridgeError):
                self._rpc.call("context", timeout=3.0, session_id=sid, rec=rec)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(2)


# -- the service, as the reloader sees it ---------------------------------------------------------
class _ServiceProxy:
    def __init__(self, owner: "ChildServer"):
        self._owner = owner
        self.home = owner.home

    def busy(self) -> bool:
        rpc = self._owner.child_rpc
        if rpc is None:
            return False   # no server process running: nothing to cut off
        try:
            return bool(rpc.call("busy", timeout=5.0))
        except bridge.BridgeError:
            return True    # can't tell: don't cut a call off (`hermes voice reload` still works)


class ChildServer:
    """The server process plus the gateway-side connector, behind the reloader's server contract."""

    def __init__(self, home: Path, host: str, port: int, package: str, plugin_dir: Path, version: str = "",
                 python: str | None = None):
        self.home, self.host, self.port = Path(home), host, int(port)
        self.package, self.plugin_dir, self.version = package, Path(plugin_dir), version
        self.python = python or sys.executable
        self.token = secrets.token_urlsafe(32)
        self.service = _ServiceProxy(self)
        self.proc: subprocess.Popen | None = None
        self.child_rpc: bridge.RpcClient | None = None
        self.restarts = 0
        self.fast_exits = 0          # short-lived processes in a row (each ran less than HEALTHY_S)
        self.gave_up = ""            # why the watcher stopped restarting; empty while it still does
        self.started_at = 0.0
        self._rpc_server: bridge.RpcServer | None = None
        self._forwarder: _ContextForwarder | None = None
        self._inputs: RemoteInputs | None = None
        self._wired: dict[str, bool] = {}
        self._lock = threading.RLock()
        self._stopping = threading.Event()
        self._watcher: threading.Thread | None = None
        self._client: _ForwardingClient | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def state_dir(self) -> Path:
        return self.home / "speakeasy"

    # -- gateway-side connector ---------------------------------------------------------------
    def _activity(self, session_id: str = "") -> dict[str, Any] | None:
        from . import liveness
        summary = liveness.session_activity(session_id or None)
        if summary is None:
            return None
        return json.loads(json.dumps(summary, default=str))

    def _start_connector(self) -> None:
        self._rpc_server = bridge.RpcServer(self.token, {"activity": self._activity},
                                            name="speakeasy-bridge-gateway").start()

    def _wire(self, rpc: bridge.RpcClient) -> None:
        from . import secure_input as S
        from . import context_use as CU
        self._inputs = RemoteInputs(rpc)
        self._wired = S.install(self._inputs, _remote_resolve(rpc))  # type: ignore[arg-type]
        self._forwarder = _ContextForwarder(rpc)
        CU.attach(self._forwarder.record, None)

    def _unwire(self) -> None:
        from . import secure_input as S
        from . import context_use as CU
        if self._inputs is not None:
            S.uninstall(self._inputs)  # type: ignore[arg-type]
            self._inputs = None
        if self._forwarder is not None:
            CU.detach(self._forwarder.record)
            self._forwarder.stop()
            self._forwarder = None

    # -- the server process -------------------------------------------------------------------
    def _pid_path(self) -> Path:
        return self.state_dir / PID_FILE

    def _reap_leftover(self) -> None:
        """A server process a crashed gateway left behind still holds the port: stop it."""
        try:
            info = json.loads(self._pid_path().read_text())
            pid = int(info.get("pid") or 0)
        except (OSError, ValueError, TypeError):
            return
        if pid <= 1 or pid == os.getpid():
            return
        try:
            cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True,
                                 timeout=5).stdout
        except (OSError, subprocess.SubprocessError):
            return
        if MARKER not in cmd or str(self.home) not in cmd:
            return
        logger.warning("speakeasy: stopping a server process (%d) left behind by an earlier gateway", pid)
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        deadline = time.monotonic() + STOP_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.2)
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["HERMES_HOME"] = str(self.home)
        env["PYTHONPATH"] = os.pathsep.join(_child_path())
        env.pop(ENV_MODE, None)
        env["PYTHONUNBUFFERED"] = "1"
        env[ENV_PARENT] = str(os.getpid())
        env.pop("PYTEST_CURRENT_TEST", None)
        return env

    def _spawn(self) -> None:
        """Start one server process and wait for it to serve. Raises StartFailed."""
        from .child import in_child
        if in_child():
            # A server process never starts another one: the reloader runs in-process there (SPK-688).
            raise StartFailed("a server process can't start another server process")
        cmd = [self.python, "-c", _BOOT, self.package, str(self.plugin_dir), str(self.home), self.host,
               str(self.port), MARKER]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self._env(), cwd=os.getcwd(), close_fds=True, start_new_session=True)
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        threading.Thread(target=_relay_log, args=(proc.stderr, proc.pid), daemon=True,
                         name="speakeasy-server-log").start()
        assert self._rpc_server is not None
        hello = {"token": self.token, "bridge_url": self._rpc_server.url, "wired": self._wired,
                 "connector_version": self.version}
        try:
            proc.stdin.write((json.dumps(hello) + "\n").encode())
            proc.stdin.flush()
        except OSError as exc:
            _kill_group(proc, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(10)
            raise StartFailed(f"the server process didn't take its start-up details ({type(exc).__name__})")
        ready: dict[str, Any] = {}

        def read_ready() -> None:
            line = proc.stdout.readline().decode("utf-8", "replace").strip()  # type: ignore[union-attr]
            ready["line"] = line

        reader = threading.Thread(target=read_ready, daemon=True)
        reader.start()
        reader.join(START_TIMEOUT_S)
        line = ready.get("line", "")
        if not line.startswith("READY "):
            _kill_group(proc, signal.SIGKILL)
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(10)
            raise StartFailed(f"the server process didn't start (exit {proc.returncode})")
        port = int(line.split()[1])
        self.child_rpc = bridge.RpcClient(f"http://127.0.0.1:{port}{bridge.PATH}", self.token)
        self.proc, self.started_at = proc, time.monotonic()
        _LIVE.add(self)
        with contextlib.suppress(OSError):
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self._pid_path().write_text(json.dumps({"pid": proc.pid, "started": time.time()}))
        logger.info("speakeasy: server process %d serving %s", proc.pid, self.base_url)

    def start(self) -> None:
        with self._lock:
            self._reap_leftover()
            self._start_connector()
            assert self._rpc_server is not None
            # The child's side of the link comes up with the process; the hooks reach it through a
            # client that follows the current process (see _ForwardingClient).
            self._client = _ForwardingClient(self)
            self._wire(self._client)  # type: ignore[arg-type]
            try:
                self._spawn()
            except Exception:
                self._unwire()
                self._rpc_server.stop()
                raise
        self._watcher = threading.Thread(target=self._watch, daemon=True, name="speakeasy-server-watch")
        self._watcher.start()

    def _watch(self) -> None:
        """Restart the server process if it exits on its own: 1 s doubling to 30 s, reset only by a
        process that stayed up HEALTHY_S. After MAX_FAST_RESTARTS short-lived processes (or failed
        starts) in a row it stops and says why (``gave_up``, /health down) instead of looping (SPK-688)."""
        backoff = RESTART_MIN_S
        while not self._stopping.is_set():
            proc = self.proc
            if proc is None:
                if self._stopping.wait(backoff):
                    return
            else:
                code = proc.wait()
                _kill_group(proc, signal.SIGKILL)  # anything it started goes with it
                if self._stopping.is_set():
                    return
                ran = time.monotonic() - self.started_at
                if ran >= HEALTHY_S:
                    backoff, self.fast_exits = RESTART_MIN_S, 0
                else:
                    self.fast_exits += 1
                with self._lock:
                    self.proc, self.child_rpc = None, None
                if self.fast_exits >= MAX_FAST_RESTARTS:
                    self.gave_up = (f"the server process exited {self.fast_exits} times in a row, each within "
                                    f"{HEALTHY_S:.0f}s (last exit code {code})")
                    logger.error("speakeasy: %s; not restarting it again", self.gave_up)
                    return
                logger.error("speakeasy: server process %d exited (code %s) after %.0fs; restarting in %.0fs",
                             proc.pid, code, ran, backoff)
                if self._stopping.wait(backoff):
                    return
                if ran < HEALTHY_S:
                    backoff = min(backoff * 2, RESTART_MAX_S)
            with self._lock:
                if self._stopping.is_set():
                    return
                try:
                    self._spawn()
                    self.restarts += 1
                except Exception as exc:
                    logger.error("speakeasy: server process restart failed: %s", exc)
                    self.fast_exits += 1
                    backoff = min(backoff * 2, RESTART_MAX_S)
                    if self.fast_exits >= MAX_FAST_RESTARTS:
                        self.gave_up = f"the server process failed to start {self.fast_exits} times in a row ({exc})"
                        logger.error("speakeasy: %s; not restarting it again", self.gave_up)
                        return

    def stop(self) -> None:
        self._stopping.set()
        with self._lock:
            proc = self.proc
            self.proc, self.child_rpc = None, None
            if proc is not None:
                with contextlib.suppress(OSError):
                    proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(STOP_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    logger.warning("speakeasy: server process %d didn't stop in time; killing it", proc.pid)
                    _kill_group(proc, signal.SIGKILL)
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        proc.wait(10)
                _kill_group(proc, signal.SIGKILL)  # whatever it started and left behind
                _LIVE.discard(self)
                with contextlib.suppress(OSError):
                    if proc.stdin is not None:
                        proc.stdin.close()
                with contextlib.suppress(OSError):
                    self._pid_path().unlink()
            self._unwire()
            if self._rpc_server is not None:
                self._rpc_server.stop()
                self._rpc_server = None
        watcher = self._watcher
        if watcher is not None and watcher is not threading.current_thread():
            watcher.join(5)


class _ForwardingClient:
    """The connector's hooks call whichever server process is current (a restart replaces it)."""

    def __init__(self, owner: ChildServer):
        self._owner = owner

    def call(self, name: str, timeout: float = 5.0, **args: Any) -> Any:
        rpc = self._owner.child_rpc
        if rpc is None:
            raise bridge.BridgeError(f"{name}: the server process isn't running")
        return rpc.call(name, timeout=timeout, **args)


def _relay_log(stream: Any, pid: int) -> None:
    """The server process logs ``LEVEL|logger|message`` lines on stderr; log each one here so
    agent.log keeps every Speakeasy line where it always was."""
    for raw in iter(stream.readline, b""):
        line = raw.decode("utf-8", "replace").rstrip("\n")
        level, name, text = logging.WARNING, "speakeasy.server", line
        parts = line.split("|", 2)
        if len(parts) == 3 and parts[0].isdigit():
            level, name, text = int(parts[0]), parts[1] or name, parts[2]
        logging.getLogger(name).log(level, "%s", text)
    with contextlib.suppress(OSError):
        stream.close()

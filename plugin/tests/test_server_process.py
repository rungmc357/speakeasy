"""SPK-682: the Speakeasy server in its own process, started and watched from the gateway.

These start real server processes (the same boot the gateway uses) against a temp Hermes home and
the fake Hermes API. ``child_site/sitecustomize.py`` carries the run's no-real-Hermes and no-real-model
guards into each server process.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from fakes import http
from speakeasy import bridge, connector
from speakeasy import secure_input as S
from speakeasy.devices import DeviceStore
from speakeasy.settings import Settings

SRC = Path(__file__).resolve().parents[1] / "speakeasy"
CHILD_SITE = Path(__file__).resolve().parent / "child_site"
TESTS = Path(__file__).resolve().parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _health(port: int, timeout: float = 5) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
        return json.loads(r.read())


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    # a zombie still answers kill(0); ask ps for its state
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait(pred, timeout: float = 30.0, every: float = 0.2):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            got = pred()
        except Exception:
            got = None
        if got:
            return got
        time.sleep(every)
    raise AssertionError("timed out waiting")


@pytest.fixture(autouse=True)
def guarded_children(monkeypatch):
    """Every server process a test starts gets the run's guards (child_site/sitecustomize.py)."""
    real_env = connector.ChildServer._env

    def env(self):
        out = real_env(self)
        out["PYTHONPATH"] = os.pathsep.join([str(CHILD_SITE), str(TESTS), out.get("PYTHONPATH", "")])
        out["SPEAKEASY_TEST_CHILD"] = "1"
        return out

    monkeypatch.setattr(connector.ChildServer, "_env", env)
    monkeypatch.setattr(connector, "START_TIMEOUT_S", 300)  # a loaded test host can take a while
    yield
    for srv in list(connector._LIVE):  # SPK-688: a failed or interrupted test still leaves nothing running
        srv.stop()


@pytest.fixture
def openai_home(home):
    # The OpenAI voice, not Codex: Codex would warm a spare app-server from whatever is installed.
    Settings(home).patch({"voice": {"provider": "openai"}})
    return home


@pytest.fixture
def child(openai_home):
    port = _free_port()
    srv = connector.ChildServer(openai_home, "127.0.0.1", port, "speakeasy", SRC, "9.9.9")
    srv.start()
    yield srv
    srv.stop()


def _pair(base: str, home: Path) -> str:
    code = DeviceStore(home).new_pairing_code()
    status, paired = http(base, "POST", "/voice/pair", {"code": code, "device_name": "Test Mac"})
    assert status == 201, paired
    return paired["token"]


# -- the server process ---------------------------------------------------------------------------

def test_the_server_runs_in_its_own_process_and_health_says_so(child):
    info = _health(child.port)
    assert info["ok"] is True and info["platform"] == "voice"
    server = info["server"]
    assert server["mode"] == "child"
    assert server["pid"] == child.proc.pid != os.getpid()
    assert server["connector_version"] == "9.9.9"
    assert info["version"]  # the server process's own plugin version


def test_pairing_home_and_history_work_through_the_server_process(child):
    token = _pair(child.base_url, child.home)
    status, now = http(child.base_url, "GET", "/voice/now", token=token)
    assert status == 200, now
    status, _ = http(child.base_url, "GET", "/voice/history", token=token)
    assert status == 200


def test_a_killed_server_process_comes_back_and_the_paired_device_still_works(child):
    token = _pair(child.base_url, child.home)
    first = child.proc.pid
    os.kill(first, signal.SIGKILL)
    _wait(lambda: child.proc is not None and child.proc.pid != first and _health(child.port)["server"]["pid"]
          == child.proc.pid, timeout=60)
    assert child.restarts == 1
    status, _ = http(child.base_url, "GET", "/voice/now", token=token)
    assert status == 200, "no re-pair after a restart"
    assert not _alive(first)


def test_stopping_leaves_no_server_process_behind(openai_home):
    srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9")
    srv.start()
    pid = srv.proc.pid
    pid_file = openai_home / "speakeasy" / connector.PID_FILE
    assert json.loads(pid_file.read_text())["pid"] == pid
    srv.stop()
    assert not _alive(pid)
    assert not pid_file.exists()
    with pytest.raises(OSError):
        _health(srv.port, timeout=1)


def test_a_gateway_that_dies_leaves_no_server_process(openai_home, tmp_path):
    """Kill -9 the process that started the server (as a crashed gateway): the server process sees
    its stdin close and exits on its own."""
    port = _free_port()
    # Not gateway.py: where Hermes is installed as a plain path entry (some test machines) that file
    # shadows Hermes' gateway package here and in every server process (SPK-688).
    script = tmp_path / "standin_gateway.py"
    script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path[:0] = {[str(SRC.parent), str(TESTS)]!r}
        from speakeasy import connector
        connector.START_TIMEOUT_S = 300  # a loaded test host can take a while to start one
        real_env = connector.ChildServer._env
        def env(self):
            out = real_env(self)
            out["PYTHONPATH"] = {str(CHILD_SITE)!r} + ":" + {str(TESTS)!r} + ":" + out.get("PYTHONPATH", "")
            out["SPEAKEASY_TEST_CHILD"] = "1"
            return out
        connector.ChildServer._env = env
        srv = connector.ChildServer({str(openai_home)!r}, "127.0.0.1", {port}, "speakeasy", {str(SRC)!r}, "9.9.9")
        srv.start()
        print(srv.proc.pid, flush=True)
        time.sleep(600)
    """))
    env = {**os.environ, "SPEAKEASY_TEST_CHILD": "1",
           "PYTHONPATH": os.pathsep.join([str(CHILD_SITE), str(TESTS)])}
    errlog = tmp_path / "gateway.err"
    with open(errlog, "wb") as err:
        gw = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=err, env=env)
    try:
        line = gw.stdout.readline().decode().strip()  # type: ignore[union-attr]
        assert line.isdigit(), "the stand-in gateway didn't start its server: " + errlog.read_text()[-3000:]
        child_pid = int(line)
        assert _health(port)["server"]["pid"] == child_pid
        gw.kill()
        gw.wait(10)
        _wait(lambda: not _alive(child_pid), timeout=40)
    finally:
        if gw.poll() is None:
            gw.kill()
        if gw.stdout:
            gw.stdout.close()


def test_a_server_process_left_by_a_crashed_gateway_is_stopped_before_starting(openai_home):
    leftover = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(openai_home),
                                 connector.MARKER], stdin=subprocess.DEVNULL)
    try:
        (openai_home / "speakeasy").mkdir(parents=True, exist_ok=True)
        (openai_home / "speakeasy" / connector.PID_FILE).write_text(json.dumps({"pid": leftover.pid}))
        srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9")
        srv.start()
        try:
            assert leftover.wait(10) is not None
        finally:
            srv.stop()
    finally:
        if leftover.poll() is None:
            leftover.kill()
            leftover.wait(5)


def test_an_unrelated_process_named_in_the_pid_file_is_left_alone(openai_home):
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], stdin=subprocess.DEVNULL)
    try:
        (openai_home / "speakeasy").mkdir(parents=True, exist_ok=True)
        (openai_home / "speakeasy" / connector.PID_FILE).write_text(json.dumps({"pid": other.pid}))
        srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9")
        srv.start()
        srv.stop()
        assert other.poll() is None
    finally:
        other.kill()
        other.wait(5)


def test_busy_is_asked_of_the_server_process(child):
    assert child.service.busy() is False


# -- choosing the mode and falling back -----------------------------------------------------------

def _reloader(home, port):
    from speakeasy.reloader import LiveReloader
    return LiveReloader("speakeasy", SRC, home, "127.0.0.1", port, check_s=3600)


def test_child_is_the_default_and_the_reloader_runs_it(openai_home, monkeypatch):
    monkeypatch.delenv(connector.ENV_MODE, raising=False)
    assert connector.choose_mode(openai_home) == "child"
    port = _free_port()
    r = _reloader(openai_home, port)
    r.start()
    try:
        assert r.mode == "child"
        assert _health(port)["server"]["mode"] == "child"
    finally:
        r.stop()


def test_server_mode_inprocess_in_config_keeps_the_server_in_the_gateway(openai_home, monkeypatch):
    monkeypatch.delenv(connector.ENV_MODE, raising=False)
    (openai_home / "config.yaml").write_text("speakeasy:\n  server_mode: inprocess\n")
    assert connector.choose_mode(openai_home) == "inprocess"
    port = _free_port()
    r = _reloader(openai_home, port)
    r.start()
    try:
        assert r.mode == "inprocess" and r.fallback == ""
        server = _health(port)["server"]
        assert server["mode"] == "inprocess" and server["configured"] == "inprocess" and not server["fallback"]
        assert r.server.service.__class__.__name__ == "VoiceService"
    finally:
        r.stop()


def test_an_unknown_mode_means_the_default(openai_home, monkeypatch):
    monkeypatch.setenv(connector.ENV_MODE, "sideways")
    assert connector.choose_mode(openai_home) == "child"


def test_a_server_process_that_cannot_start_falls_back_to_the_gateway(openai_home, monkeypatch):
    monkeypatch.delenv(connector.ENV_MODE, raising=False)

    def broken(self):
        raise connector.StartFailed("the server process didn't start (exit 1)")

    monkeypatch.setattr(connector.ChildServer, "_spawn", broken)
    port = _free_port()
    r = _reloader(openai_home, port)
    r.start()
    try:
        assert r.mode == "inprocess"
        server = _health(port)["server"]
        assert server["mode"] == "inprocess" and server["configured"] == "child"
        assert "couldn't start" in server["fallback"]
        assert S._ACTIVE["inputs"] is r.server.service.secure, "the in-process service owns secure input again"
    finally:
        r.stop()


def test_a_plugin_update_restarts_the_server_process_with_the_new_code(openai_home, tmp_path, monkeypatch):
    monkeypatch.delenv(connector.ENV_MODE, raising=False)
    name = f"sp_child_{int(time.time() * 1000) % 10**8}"
    pkg = tmp_path / name
    shutil.copytree(SRC, pkg, ignore=shutil.ignore_patterns("__pycache__"))

    def set_version(v):
        text = (pkg / "plugin.yaml").read_text()
        (pkg / "plugin.yaml").write_text("\n".join(f"version: {v}" if ln.startswith("version:") else ln
                                                    for ln in text.splitlines()) + "\n")

    set_version("1.0.0")
    sys.path.insert(0, str(tmp_path))
    import importlib
    mod = importlib.import_module(f"{name}.reloader")
    child_mod = importlib.import_module(f"{name}.connector")
    real_env = child_mod.ChildServer._env

    def env(self):
        out = real_env(self)
        out["PYTHONPATH"] = os.pathsep.join([str(CHILD_SITE), str(TESTS), out.get("PYTHONPATH", "")])
        out["SPEAKEASY_TEST_CHILD"] = "1"
        return out

    port = _free_port()
    r = None
    try:
        # the reloader evicts and re-imports its package, so the test env hook goes on every copy it loads
        orig_build = mod.LiveReloader._build

        def build(self):
            importlib.import_module(f"{name}.connector").ChildServer._env = env
            return orig_build(self)

        monkeypatch.setattr(mod.LiveReloader, "_build", build)
        r = mod.LiveReloader(name, pkg, openai_home, "127.0.0.1", port, check_s=3600)
        r.start()
        first = _health(port)
        assert first["version"] == "1.0.0" and first["server"]["mode"] == "child"
        set_version("1.0.1")
        assert [r.tick(), r.tick()][-1] == "reloaded"
        second = _health(port)
        assert second["version"] == "1.0.1" and second["server"]["mode"] == "child"
        assert second["server"]["pid"] != first["server"]["pid"]
        assert not _alive(first["server"]["pid"])
    finally:
        if r is not None:
            r.stop()
        sys.path.remove(str(tmp_path))
        for m in [m for m in sys.modules if m == name or m.startswith(name + ".")]:
            sys.modules.pop(m, None)
        _ = child_mod


# -- the link between the two processes -----------------------------------------------------------

def test_the_link_refuses_a_call_without_its_token():
    rpc = bridge.RpcServer("right-token", {"ping": lambda: "pong"}).start()
    try:
        assert bridge.RpcClient(rpc.url, "right-token").call("ping") == "pong"
        with pytest.raises(bridge.BridgeError, match="403"):
            bridge.RpcClient(rpc.url, "wrong-token").call("ping")
        with pytest.raises(bridge.BridgeError, match="400"):
            bridge.RpcClient(rpc.url, "right-token").call("no_such_method")
    finally:
        rpc.stop()


def test_a_secure_box_asked_in_the_gateway_is_answered_in_the_server_process(service, monkeypatch):
    """The prompt callback runs on the agent's thread in the gateway; the request waits in the server
    process, where the app answers it; the value comes back once and is scrubbed on both sides."""
    from speakeasy import child as child_mod
    target = S.Target(key="k1", run_id="run_abc", session_id="sess_1", title="Weather for the trip",
                      device_id="dev1")
    monkeypatch.setattr(service, "_secure_target", lambda session_key, session_id: target)
    rpc = bridge.RpcServer("tok", child_mod._handlers(service)).start()
    try:
        client = bridge.RpcClient(rpc.url, "tok")
        remote = connector.RemoteInputs(client)
        resolve = connector._remote_resolve(client)
        got = resolve("run_abc", "sess_1")
        assert got == target
        out: dict = {}

        def ask():
            buf = remote.ask("secret", got, env_var="OPENWEATHER_API_KEY", prompt="OpenWeather API key",
                             metadata={"skill_name": "weather"}, report=out)
            out["value"] = bytes(buf).decode() if buf is not None else None

        t = threading.Thread(target=ask, daemon=True)
        t.start()
        [view] = _wait(lambda: service.secure.visible("dev1"), timeout=10)
        assert view["kind"] == "secret" and view["env_var"] == "OPENWEATHER_API_KEY"
        value = "ow" + "-" + "k3y-for-tests-only-0042"
        reply = service.secure.answer(view["id"], "dev1", bytearray(json.dumps({"value": value}).encode()))
        assert value not in json.dumps(reply)
        t.join(10)
        assert out["value"] == value and out["outcome"] == "provided"
        remote.remember(value)
        assert value not in remote.scrub(f"the key is {value}")
        assert value not in service.secure.scrub(f"echoed {value} back"), "the server process scrubs it too"
        # key states and notes live with the request registry in the server process
        remote.set_key_state("k1", "OPENWEATHER_API_KEY", "stored")
        assert service.secure.key_state("k1", "OPENWEATHER_API_KEY") == "stored"
        assert remote.key_state("k1", "OPENWEATHER_API_KEY") == "stored"
        remote.add_note("k1", "a note")
        assert remote.take_notes("k1") == ["a note"]
    finally:
        rpc.stop()


def test_a_secure_box_with_no_server_process_is_skipped_not_hung(service):
    remote = connector.RemoteInputs(bridge.RpcClient(f"http://127.0.0.1:{_free_port()}/rpc", "tok"))
    target = S.Target(key="k1", run_id="r", session_id="s", title="t", device_id="dev1")
    report: dict = {}
    started = time.monotonic()
    assert remote.ask("sudo", target, command="ls", report=report) is None
    assert report["outcome"] == "cancelled" and time.monotonic() - started < 10


def test_liveness_in_the_server_process_is_asked_of_the_gateway(openai_home, monkeypatch):
    """The running-agent table lives in the gateway: the server process's host asks over the link."""
    import types
    from speakeasy import adapter, child as child_mod
    from speakeasy import host as host_mod
    agent = types.SimpleNamespace(session_id="sess_live",
                                  get_activity_summary=lambda: {"current_tool": "terminal",
                                                                "seconds_since_activity": 4.0})
    runner = types.SimpleNamespace(_snapshot_running_agents=lambda: {"a": agent})
    monkeypatch.setattr(adapter, "GATEWAY_RUNNER", runner)
    srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9")
    rpc = bridge.RpcServer("tok", {"activity": srv._activity}).start()
    try:
        h = child_mod._ChildHost(host_mod.HermesHost(openai_home), bridge.RpcClient(rpc.url, "tok"))
        assert h.session_activity("sess_live") == {"current_tool": "terminal", "seconds_since_activity": 4.0}
        assert h.session_activity("sess_other") is None
        assert h.home == openai_home and h.kind == "hermes"
    finally:
        rpc.stop()


def test_context_use_recorded_in_the_gateway_reaches_the_server_process_store(service):
    from speakeasy import child as child_mod
    from speakeasy import context_use as CU
    handlers = child_mod._handlers(service)
    rec = {"model": "test-model", "asked": "test-model", "provider": "test", "tokens": 1200, "window": 100000,
           "at": time.time(), "peak": 1200, "calls": 1}
    assert handlers["context"]("sess_ctx_1", rec) is True
    assert CU.latest("sess_ctx_1")["tokens"] == 1200

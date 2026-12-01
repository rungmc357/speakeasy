"""SPK-688: a Speakeasy server process can never outlive its gateway, restart forever, or be left
behind by a test run.

On 2026-12-01, plugin-test runs of the SPK-682 branch left thousands of ``--speakeasy-server-child``
processes on two test machines. These pin each way out: a gateway killed with -9 (also mid start-up),
a server process that keeps crashing, a server process asked to start another one, and a test run
that leaves (or piles up) server processes.
"""
from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import server_process_guard
from speakeasy import connector
from speakeasy.settings import Settings

SRC = Path(__file__).resolve().parents[1] / "speakeasy"
CHILD_SITE = Path(__file__).resolve().parent / "child_site"
TESTS = Path(__file__).resolve().parent
PLUGIN = TESTS.parent


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _gone_within(pid: int, seconds: float) -> float | None:
    """Seconds until *pid* exited, or None if it was still alive after *seconds*."""
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        if not _alive(pid):
            return time.monotonic() - began
        time.sleep(0.1)
    return None


@pytest.fixture
def openai_home(home):
    Settings(home).patch({"voice": {"provider": "openai"}})
    return home


@pytest.fixture(autouse=True)
def guarded_children(monkeypatch):
    real_env = connector.ChildServer._env

    def env(self):
        out = real_env(self)
        out["PYTHONPATH"] = os.pathsep.join([str(CHILD_SITE), str(TESTS), out.get("PYTHONPATH", "")])
        out["SPEAKEASY_TEST_CHILD"] = "1"
        return out

    monkeypatch.setattr(connector.ChildServer, "_env", env)
    yield
    for srv in list(connector._LIVE):  # a failed test still leaves nothing running
        srv.stop()


_GATEWAY = """
import os, sys, time
sys.path[:0] = {paths!r}
from speakeasy import connector
connector.START_TIMEOUT_S = 300
real_env = connector.ChildServer._env
def env(self):
    out = real_env(self)
    out["PYTHONPATH"] = {site!r} + ":" + {tests!r} + ":" + out.get("PYTHONPATH", "")
    out["SPEAKEASY_TEST_CHILD"] = "1"
    {extra_env}
    return out
connector.ChildServer._env = env
srv = connector.ChildServer({home!r}, "127.0.0.1", {port}, "speakeasy", {src!r}, "9.9.9")
{start}
time.sleep(600)
"""


def _gateway(tmp_path: Path, home: Path, start: str, extra_env: str = "pass") -> subprocess.Popen:
    """A stand-in gateway process that starts a server process, then sleeps."""
    # Not gateway.py: where Hermes is installed as a plain path entry (some test machines) that file
    # shadows Hermes' gateway package here and in every server process (SPK-688).
    script = tmp_path / "standin_gateway.py"
    script.write_text(_GATEWAY.format(paths=[str(SRC.parent), str(TESTS)], site=str(CHILD_SITE),
                                      tests=str(TESTS), home=str(home), port=_free_port(), src=str(SRC),
                                      start=textwrap.dedent(start).strip(), extra_env=extra_env))
    env = {**os.environ, "SPEAKEASY_TEST_CHILD": "1", "PYTHONPATH": os.pathsep.join([str(CHILD_SITE), str(TESTS)])}
    return subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE,
                            stderr=open(tmp_path / "gateway.err", "wb"), env=env)


def _first_line(gw: subprocess.Popen, timeout: float = 120.0) -> str:
    """The stand-in gateway's first line, or '' if it says nothing in time (never hangs the run)."""
    import select
    ready, _, _ = select.select([gw.stdout], [], [], timeout)
    return gw.stdout.readline().decode().strip() if ready else ""  # type: ignore[union-attr]


def _server_pids_of(parent: int) -> list[int]:
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,command="], capture_output=True, text=True).stdout
    return [int(ln.split()[0]) for ln in out.splitlines()
            if connector.MARKER in ln and ln.split()[1] == str(parent)]


def _refused_within(port: int, seconds: float) -> float | None:
    """Seconds until nothing answers on *port* any more, or None if something still did after *seconds*."""
    began = time.monotonic()
    while time.monotonic() - began < seconds:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
        except OSError:
            return time.monotonic() - began
        time.sleep(0.1)
    return None


def test_a_gateway_killed_with_9_takes_its_server_process_with_it(openai_home, tmp_path):
    """Judged in the server process's own two stages (SPK-702): it notices the gateway is gone and
    stops serving within 5 s (its port refuses), then exits after handing over open runs, bounded by
    its own stop grace. A fixed 5 s for the whole clean stop failed on a Studio at load 40-75, where
    the hand-over alone ran past it; a server process that outlives its gateway still fails here."""
    from speakeasy import child as child_mod
    gw = _gateway(tmp_path, openai_home, 'srv.start(); print(srv.proc.pid, srv.port, flush=True)')
    try:
        line = _first_line(gw).split()
        assert len(line) == 2 and all(p.isdigit() for p in line), (tmp_path / "gateway.err").read_text()[-3000:]
        child, port = int(line[0]), int(line[1])
        assert _alive(child)
        gw.send_signal(signal.SIGKILL)
        gw.wait(10)
        assert _refused_within(port, 5.0) is not None, "the server process still served 5 s after its gateway died"
        took = _gone_within(child, child_mod.STOP_GRACE_S + 5.0)
        assert took is not None, "the server process outlived its killed gateway"
    finally:
        if gw.poll() is None:
            gw.kill()
        gw.stdout.close()  # type: ignore[union-attr]


def test_a_gateway_killed_while_its_server_process_starts_leaves_nothing(openai_home, tmp_path):
    """Killed before the server process says READY: it must not finish starting and then live on
    under launchd (the parent-death check used to begin only once it served)."""
    # The server process waits in its start-up (a port another process holds) while the gateway dies.
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    script_start = f"""
        import threading
        real_popen = connector.subprocess.Popen
        def popen(cmd, *a, **k):
            proc = real_popen(cmd, *a, **k)
            if connector.MARKER in cmd:
                print(proc.pid, flush=True)
            return proc
        connector.subprocess.Popen = popen
        srv.port = {port}
        def go():
            try:
                srv.start()
            except BaseException as exc:
                print("ERR", repr(exc), flush=True)
        threading.Thread(target=go, daemon=True).start()
    """
    gw = _gateway(tmp_path, openai_home, script_start)
    try:
        line = _first_line(gw)
        assert line.isdigit(), (tmp_path / "gateway.err").read_text()[-3000:]
        child = int(line)
        time.sleep(1.0)  # well into its start-up wait for the port
        assert _alive(child)
        gw.send_signal(signal.SIGKILL)
        gw.wait(10)
        assert _gone_within(child, 5.0) is not None, "a server process orphaned mid start-up lived on"
    finally:
        blocker.close()
        if gw.poll() is None:
            gw.kill()
        gw.stdout.close()  # type: ignore[union-attr]


@pytest.fixture
def crashing_python(tmp_path):
    """A 'python' whose server process says READY and dies at once, every time."""
    fake = tmp_path / "crashing-python"
    fake.write_text("#!/bin/sh\nread hello\necho 'READY 9'\nexit 7\n")
    fake.chmod(0o755)
    return str(fake)


def test_a_crash_looping_server_process_is_restarted_a_bounded_number_of_times(openai_home, crashing_python,
                                                                                 monkeypatch):
    monkeypatch.setattr(connector, "RESTART_MIN_S", 0.05)
    monkeypatch.setattr(connector, "RESTART_MAX_S", 0.2)
    spawned: list[int] = []
    real_spawn = connector.ChildServer._spawn

    def spawn(self):
        real_spawn(self)
        spawned.append(self.proc.pid)

    monkeypatch.setattr(connector.ChildServer, "_spawn", spawn)
    srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9",
                                python=crashing_python)
    srv.start()
    try:
        srv._watcher.join(20)
        assert not srv._watcher.is_alive(), "the watcher is still restarting a server process that keeps dying"
        assert len(spawned) == connector.MAX_FAST_RESTARTS  # the first start + restarts, then it stops
        assert "exited 5 times in a row" in srv.gave_up
        time.sleep(1.0)
        assert len(spawned) == connector.MAX_FAST_RESTARTS  # and it stays stopped
        assert not any(_alive(pid) for pid in spawned)
    finally:
        srv.stop()


def test_restarts_back_off_between_short_lived_server_processes(openai_home, crashing_python, monkeypatch):
    monkeypatch.setattr(connector, "RESTART_MIN_S", 0.2)
    monkeypatch.setattr(connector, "RESTART_MAX_S", 10.0)
    starts: list[float] = []
    real_spawn = connector.ChildServer._spawn

    def spawn(self):
        starts.append(time.monotonic())
        real_spawn(self)

    monkeypatch.setattr(connector.ChildServer, "_spawn", spawn)
    srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9",
                                python=crashing_python)
    srv.start()
    try:
        srv._watcher.join(30)
        gaps = [b - a for a, b in zip(starts, starts[1:])]
        assert len(gaps) == connector.MAX_FAST_RESTARTS - 1
        # the wait doubles after every short-lived process: 0.2, 0.4, 0.8, 1.6 s (plus start-up time)
        assert all(gap >= 0.2 * 2 ** i * 0.9 for i, gap in enumerate(gaps)), gaps
    finally:
        srv.stop()


def test_a_server_process_never_starts_another(openai_home, monkeypatch):
    monkeypatch.setenv("SPEAKEASY_SERVER_CHILD", "1")
    srv = connector.ChildServer(openai_home, "127.0.0.1", _free_port(), "speakeasy", SRC, "9.9.9")
    with pytest.raises(connector.StartFailed, match="can't start another"):
        srv.start()
    assert srv.proc is None


def test_a_gateway_that_exits_without_stopping_still_takes_its_server_process_down(openai_home, tmp_path):
    gw = _gateway(tmp_path, openai_home, 'srv.start(); print(srv.proc.pid, flush=True); sys.exit(0)')
    line = _first_line(gw)
    assert line.isdigit(), (tmp_path / "gateway.err").read_text()[-3000:]
    gw.wait(30)
    gw.stdout.close()  # type: ignore[union-attr]
    assert _gone_within(int(line), 5.0) is not None


# -- the test-run guard -------------------------------------------------------------------------

_INNER_CONFTEST = """
import sys
sys.path[:0] = {paths!r}
import server_process_guard
server_process_guard.MAX_ALIVE = {max_alive}
def pytest_sessionstart(session):
    server_process_guard.start()
def pytest_sessionfinish(session, exitstatus):
    problems = server_process_guard.finish()
    for line in problems:
        print("SERVER PROCESS LEAK: " + line, flush=True)
    if problems:
        session.exitstatus = 1
"""

_INNER_TEST = """
import os, subprocess, sys, time
import server_process_guard
MARKER = "--speakeasy-server-child"
def _sleeper():
    # stands in for a server process: same marker, own session, inherits this run's id
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", MARKER],
                            start_new_session=True)
def test_it():
    procs = [_sleeper() for _ in range({count})]
    open({pidfile!r}, "w").write(" ".join(str(p.pid) for p in procs))
    # Alive until the guard's sampler has looked at least twice (SPK-702: a fixed 2.5 s window was
    # shorter than one sample on a Studio at load 40-75, so a pile-up went unseen). A guard that
    # never samples still fails the outer test: nothing is reported.
    seen, deadline = server_process_guard.samples, time.monotonic() + 60
    while server_process_guard.samples < seen + 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    if {clean}:
        for p in procs:
            p.kill(); p.wait()
"""


def _inner_run(tmp_path: Path, count: int, clean: bool, max_alive: int = 12) -> tuple[subprocess.CompletedProcess, list[int]]:
    suite = tmp_path / "suite"
    suite.mkdir()
    pidfile = tmp_path / "pids"
    (suite / "conftest.py").write_text(_INNER_CONFTEST.format(paths=[str(TESTS)], max_alive=max_alive))
    (suite / "test_inner.py").write_text(_INNER_TEST.format(count=count, pidfile=str(pidfile), clean=clean))
    env = {k: v for k, v in os.environ.items() if k != server_process_guard.RUN_ENV}
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:randomly",
                           str(suite)], cwd=suite, env=env, capture_output=True, text=True, timeout=120)
    pids = [int(p) for p in pidfile.read_text().split()] if pidfile.exists() else []
    return done, pids


def test_a_run_that_leaves_a_server_process_fails_and_leaves_none(tmp_path):
    done, pids = _inner_run(tmp_path, count=2, clean=False)
    assert done.returncode != 0, done.stdout
    assert "still alive after the run" in done.stdout
    assert pids and not any(_alive(p) for p in pids), "the guard left them running"


def test_a_run_that_piles_up_server_processes_fails_and_they_are_killed(tmp_path):
    done, pids = _inner_run(tmp_path, count=6, clean=True, max_alive=4)
    assert done.returncode != 0, done.stdout
    assert "alive at once (limit 4)" in done.stdout
    assert not any(_alive(p) for p in pids)


def test_a_clean_run_passes_the_guard(tmp_path):
    done, pids = _inner_run(tmp_path, count=2, clean=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "SERVER PROCESS LEAK" not in done.stdout


def test_the_starting_scripts_own_folder_is_not_on_the_server_processes_path(tmp_path):
    """The 2026-12-01 storm: a stand-in gateway script named gateway.py sat first on the server
    process's PYTHONPATH, so (where Hermes is installed as a plain path entry, as on some test machines)
    the server process's ``import gateway`` re-ran the script, which started another server process,
    and so on."""
    script = tmp_path / "standin_gateway.py"
    script.write_text(f"import sys\nsys.path[:0] = {[str(SRC.parent)]!r}\n"
                      "from speakeasy import connector\nprint('\\n'.join(connector._child_path()))\n")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": ""})
    assert out.returncode == 0, out.stderr
    paths = [os.path.realpath(p) for p in out.stdout.split()]
    assert os.path.realpath(tmp_path) not in paths
    assert os.path.realpath(SRC.parent) in paths


def test_a_folder_the_gateway_imports_from_stays_on_the_path(tmp_path):
    (tmp_path / "helper_mod.py").write_text("X = 1\n")
    script = tmp_path / "run.py"
    script.write_text(f"import sys\nsys.path[:0] = {[str(SRC.parent)]!r}\nimport helper_mod\n"
                      "from speakeasy import connector\nprint('\\n'.join(connector._child_path()))\n")
    out = subprocess.run([sys.executable, str(script)], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "PYTHONPATH": ""})
    assert os.path.realpath(tmp_path) in [os.path.realpath(p) for p in out.stdout.split()], out.stderr

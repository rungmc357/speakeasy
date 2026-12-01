"""Test-run guard for Speakeasy server processes (SPK-688).

A test run must never be able to leave ``--speakeasy-server-child`` processes behind, or grow them
without bound: on 2026-12-01 runs of the SPK-682 branch left thousands on two test machines (one
hardware-watchdog reset, one inference pair down). This guard makes that a test failure instead.

- Every server process started from this run carries ``SPEAKEASY_TEST_RUN=<run id>`` in its
  environment (set here at import; ``connector.ChildServer._env`` copies ``os.environ``, and so does
  every stand-in gateway a test starts).
- A sampler thread counts this run's server processes every ``SAMPLE_S``. More than ``MAX_ALIVE`` at
  once is a storm: it kills them all on the spot and the run fails.
- At the end of the session, any still alive after ``GRACE_S`` are killed and the run fails, naming
  them.

Found by the environment, not by parentage: a server process leads its own session (and outlives a
killed parent), so neither the process tree nor the process group finds it. Stdlib only.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
import uuid

MARKER = "--speakeasy-server-child"
RUN_ENV = "SPEAKEASY_TEST_RUN"
MAX_ALIVE = int(os.environ.get("SPEAKEASY_TEST_MAX_SERVER_PROCESSES", "12"))
SAMPLE_S = 1.0
GRACE_S = 10.0

# Always a fresh id: a pytest run started from a test must not count (or kill) its outer run's.
RUN_ID = os.environ[RUN_ENV] = uuid.uuid4().hex[:16]

peak = 0
samples = 0  # completed samples (a test can wait for the guard to have looked)
storms: list[str] = []
_stop = threading.Event()
_thread: threading.Thread | None = None


def _environ_of(pid: int) -> str:
    """The environment of *pid* as one string (Linux), '' when unreadable."""
    try:
        with open(f"/proc/{pid}/environ", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return ""


def run_processes(run_id: str | None = None) -> list[tuple[int, str]]:
    """(pid, command) of every live server process this run (or *run_id*) started."""
    tag = f"{RUN_ENV}={run_id or RUN_ID}"
    out: list[tuple[int, str]] = []
    if sys.platform == "darwin":
        # ps -E appends each own-user process's environment to its command line.
        try:
            text = subprocess.run(["ps", "-axwwE", "-o", "pid=,stat=,command="], capture_output=True,
                                  text=True, errors="replace", timeout=20).stdout
        except (OSError, subprocess.SubprocessError):
            return out
        for line in text.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3 or MARKER not in parts[2] or parts[1].startswith("Z"):
                continue
            if tag + " " in parts[2] + " ":
                out.append((int(parts[0]), parts[2].split(MARKER)[0][-160:] + MARKER))
        return out
    try:
        pids = [int(p) for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return out
    for pid in pids:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if MARKER in cmd and tag + " " in _environ_of(pid) + " ":
            out.append((pid, cmd[-200:]))
    return out


def kill_all(procs: list[tuple[int, str]]) -> None:
    """Stop first (a supervisor can't restart what it can't see exit), then kill."""
    for sig in (signal.SIGSTOP, signal.SIGKILL):
        for pid, _ in procs:
            for target in (lambda: os.killpg(pid, sig), lambda: os.kill(pid, sig)):
                try:
                    target()
                except OSError:
                    pass


def _sample() -> None:
    global peak, samples
    while not _stop.wait(SAMPLE_S):
        procs = run_processes()
        peak = max(peak, len(procs))
        if len(procs) > MAX_ALIVE:
            test = os.environ.get("PYTEST_CURRENT_TEST", "?")
            storms.append(f"{len(procs)} server processes alive at once (limit {MAX_ALIVE}) during {test}")
            kill_all(procs)
        samples += 1


def start() -> None:
    global _thread
    if _thread is None:
        _thread = threading.Thread(target=_sample, daemon=True, name="speakeasy-server-process-guard")
        _thread.start()


def finish() -> list[str]:
    """Stop sampling; kill and report anything this run left. Returns failure lines (empty = clean)."""
    _stop.set()
    deadline = time.monotonic() + GRACE_S
    left = run_processes()
    while left and time.monotonic() < deadline:
        time.sleep(0.25)
        left = run_processes()
    problems = list(storms)
    if left:
        problems.append(f"{len(left)} server process(es) still alive after the run: "
                        + "; ".join(f"pid {pid}: {cmd}" for pid, cmd in left[:5]))
        kill_all(left)
    return problems

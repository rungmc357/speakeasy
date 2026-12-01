"""SPK-682 bench (not part of the suite): /voice/now and /voice/history while the gateway is busy,
with the server inside the gateway (``inprocess``) and in its own process (``child``).

This process plays the gateway: six threads stand in for six running tasks holding Python's lock, and
a writer adds a message to state.db every half second. The server is started through the production
reloader in the mode under test. The app-like clients run in a SEPARATE process, so their own timing
isn't slowed by the busy gateway. Invented data only.

Run: BENCH_MODE=inprocess|child pytest -q -s -p no:cacheprovider tests/bench_server_process.py
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from bench_history_load import SESSIONS, _fill
from fakes import http
from speakeasy.devices import DeviceStore
from speakeasy.settings import Settings

MODE = os.environ.get("BENCH_MODE", "child")
SECONDS = float(os.environ.get("BENCH_SECONDS", "30"))
BUSY_THREADS = int(os.environ.get("BENCH_BUSY", "6"))
SRC = Path(__file__).resolve().parents[1] / "speakeasy"
TESTS = Path(__file__).resolve().parent

CLIENTS = r"""
import json, sys, threading, time, urllib.request
base, token, seconds = sys.argv[1], sys.argv[2], float(sys.argv[3])
routes = [("/voice/history", 0.3)] * 4 + [("/voice/history?kinds=conversations,scheduled,kanban&limit=40", 0.5)] * 2 \
    + [("/voice/now?tz=America/New_York", 0.5)] * 2 + [("/voice/history/bench00001", 0.5)] * 2
out, lock, stop = {}, threading.Lock(), threading.Event()
def get(path):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + token})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            r.read(); ok = r.status == 200
    except Exception:
        ok = False
    return time.monotonic() - t0, ok
def client(path, pause):
    while not stop.is_set():
        took, ok = get(path)
        with lock:
            out.setdefault(path, []).append((took, ok))
        stop.wait(pause)
ts = [threading.Thread(target=client, args=r, daemon=True) for r in routes]
for t in ts: t.start()
time.sleep(seconds); stop.set()
for t in ts: t.join(15)
print(json.dumps(out))
"""


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else float("nan")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_bench_server_process(home, monkeypatch):
    from speakeasy import connector
    from speakeasy.reloader import LiveReloader
    Settings(home).patch({"voice": {"provider": "openai"}})
    path = home / "state.db"
    _fill(path)
    monkeypatch.setenv(connector.ENV_MODE, MODE)
    child_site = TESTS / "child_site"
    real_env = connector.ChildServer._env

    def env(self):
        out = real_env(self)
        out["PYTHONPATH"] = os.pathsep.join([str(child_site), str(TESTS), out.get("PYTHONPATH", "")])
        out["SPEAKEASY_TEST_CHILD"] = "1"
        return out

    monkeypatch.setattr(connector.ChildServer, "_env", env)
    port = _free_port()
    r = LiveReloader("speakeasy", SRC, home, "127.0.0.1", port, check_s=3600)
    r.start()
    try:
        assert r.mode == MODE
        base = f"http://127.0.0.1:{port}"
        code = DeviceStore(home).new_pairing_code()
        status, paired = http(base, "POST", "/voice/pair", {"code": code, "device_name": "Bench"})
        assert status == 201
        stop = threading.Event()

        def busy():
            while not stop.is_set():
                sum(i * i for i in range(20000))
                time.sleep(0.002)

        def writer():
            n = 0
            while not stop.is_set():
                db = sqlite3.connect(path, timeout=5)
                db.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)",
                           (f"bench{n % 50:05d}", "assistant", f"Invented progress line {n}", time.time()))
                db.commit()
                db.close()
                n += 1
                stop.wait(0.5)

        threads = [threading.Thread(target=busy, daemon=True) for _ in range(BUSY_THREADS)]
        threads.append(threading.Thread(target=writer, daemon=True))
        for t in threads:
            t.start()
        done = subprocess.run([sys.executable, "-c", CLIENTS, base, paired["token"], str(SECONDS)],
                              capture_output=True, text=True, timeout=SECONDS + 120,
                              env={"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")})
        stop.set()
        for t in threads:
            t.join(10)
        results = json.loads(done.stdout)
        report = {}
        for route, got in results.items():
            times = [t for t, _ in got]
            report[route] = {"n": len(got), "failed": sum(1 for _, ok in got if not ok),
                             "p50_s": round(_pct(times, 50), 3), "p95_s": round(_pct(times, 95), 3),
                             "max_s": round(max(times), 3)}
        print("\nBENCH " + json.dumps({"mode": MODE, "sessions": SESSIONS, "busy_threads": BUSY_THREADS,
                                       "seconds": SECONDS, "routes": report}, indent=1))
    finally:
        r.stop()

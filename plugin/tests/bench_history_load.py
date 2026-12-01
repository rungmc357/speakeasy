"""SPK-681 bench (not part of the suite): /voice/history and /voice/now latency while the gateway's
Python is busy. Six threads stand in for six running tasks holding the GIL, a writer adds a message
every half second (so cached replies keep going stale, as they do while tasks run), and app-like
clients poll the list, Home and one conversation. Invented data only.

Run: pytest -q -s -p no:cacheprovider tests/bench_history_load.py
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.request

from test_history import NOW, make_db

SESSIONS = int(os.environ.get("BENCH_SESSIONS", "3000"))
SECONDS = float(os.environ.get("BENCH_SECONDS", "25"))
BUSY_THREADS = int(os.environ.get("BENCH_BUSY", "4"))
CLIENT_TIMEOUT_S = 10.0
SOURCES = ["discord", "telegram", "cli", "api_server", "cron", "kanban", "subagent"]


def _fill(path):
    make_db(path, routed=True)
    db = sqlite3.connect(path)
    rows, msgs = [], []
    for i in range(SESSIONS):
        sid = f"bench{i:05d}"
        at = NOW - i * 37
        rows.append((sid, SOURCES[i % len(SOURCES)], f"Invented thread {i}", None, None, None, at))
        for j in range(4):
            role = "user" if j % 2 == 0 else "assistant"
            msgs.append((sid, role, f"Invented message {j} about the garden shed plan {i}", at - 10 + j))
    db.executemany("INSERT INTO sessions (id, source, title, display_name, chat_type, parent_session_id, started_at) "
                   "VALUES (?,?,?,?,?,?,?)", rows)
    db.executemany("INSERT INTO messages (session_id, role, content, timestamp) VALUES (?,?,?,?)", msgs)
    db.execute("PRAGMA journal_mode=WAL")
    db.commit()
    db.close()


def _get(base, path, token):
    req = urllib.request.Request(base + path, headers={"Authorization": f"Bearer {token}"})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=CLIENT_TIMEOUT_S) as r:
            r.read()
            ok = r.status == 200
    except Exception:  # noqa: BLE001 - a timeout or an error both count against the route
        ok = False
    return time.monotonic() - t0, ok


def _pct(xs, p):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(p / 100 * (len(xs) - 1))))] if xs else float("nan")


def test_bench_history_under_load(server, service):
    path = service.rt.state_db
    _fill(path)
    stop = threading.Event()

    def busy():
        # A running task: mostly Python work, with short waits on I/O (the model's stream).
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

    results: dict[str, list[tuple[float, bool]]] = {}
    lock = threading.Lock()

    def client(route, pause):
        while not stop.is_set():
            took, ok = _get(server.base_url, route, server.token)
            with lock:
                results.setdefault(route, []).append((took, ok))
            stop.wait(pause)

    routes = [("/voice/history", 0.3)] * 4 + [("/voice/history?kinds=conversations,scheduled,kanban&limit=40", 0.5)] * 2 \
        + [("/voice/now?tz=America/New_York", 0.5)] * 2 + [("/voice/history/bench00001", 0.5)] * 2
    threads = [threading.Thread(target=busy, daemon=True) for _ in range(BUSY_THREADS)]
    threads += [threading.Thread(target=writer, daemon=True)]
    threads += [threading.Thread(target=client, args=r, daemon=True) for r in routes]
    for t in threads:
        t.start()
    time.sleep(SECONDS)
    stop.set()
    for t in threads:
        t.join(CLIENT_TIMEOUT_S + 5)
    report = {}
    for route, got in results.items():
        times = [t for t, _ in got]
        report[route] = {"n": len(got), "failed": sum(1 for _, ok in got if not ok),
                         "p50_s": round(_pct(times, 50), 3), "p95_s": round(_pct(times, 95), 3),
                         "max_s": round(max(times), 3)}
    print("\nBENCH " + json.dumps({"sessions": SESSIONS, "busy_threads": BUSY_THREADS, "seconds": SECONDS,
                                   "routes": report}, indent=1))

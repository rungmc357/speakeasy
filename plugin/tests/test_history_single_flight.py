"""SPK-681: on a busy gateway, overlapping history reads share one read instead of stacking up, the
filter counts aren't recounted while nothing they depend on changed, and a request the app already
gave up on doesn't start a read. Invented data only."""
from __future__ import annotations

import socket
import sqlite3
import threading
import time

import pytest

from fakes import http
from speakeasy import history as H
from test_history import NOW, add_msg, add_session, state  # noqa: F401


@pytest.fixture(autouse=True)
def fresh_counts():
    H.forget_counts()
    yield
    H.forget_counts()


def _get(server, path):
    return http(server.base_url, "GET", path, token=server.token)


def _slow_counted(monkeypatch, gate: threading.Event):
    calls = {"n": 0}
    real = H.list_sessions

    def slow(*a, **k):
        calls["n"] += 1
        gate.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(H, "list_sessions", slow)
    return calls


def test_concurrent_identical_list_requests_run_one_read(server, service, state, monkeypatch):  # noqa: F811
    gate = threading.Event()
    calls = _slow_counted(monkeypatch, gate)
    replies: list[tuple[int, dict]] = []
    threads = [threading.Thread(target=lambda: replies.append(_get(server, "/voice/history"))) for _ in range(6)]
    for t in threads:
        t.start()
    deadline = time.monotonic() + 5
    while calls["n"] < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    time.sleep(0.3)               # the other five have arrived and are waiting on the first
    gate.set()
    for t in threads:
        t.join(10)
    assert calls["n"] == 1, "identical overlapping requests each ran their own read"
    assert len(replies) == 6 and all(status == 200 for status, _ in replies)
    ids = [[s["id"] for s in body["sessions"]] for _, body in replies]
    assert all(i == ids[0] for i in ids) and ids[0] == ["d1", "c2tip", "t1", "c1"]
    assert all(body["sources"] == replies[0][1]["sources"] for _, body in replies)


def test_a_waiter_gets_its_own_copy(service, state, monkeypatch):  # noqa: F811
    gate = threading.Event()
    _slow_counted(monkeypatch, gate)
    got: list[dict] = []
    threads = [threading.Thread(target=lambda: got.append(service.history({}))) for _ in range(2)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    gate.set()
    for t in threads:
        t.join(10)
    assert got[0] == got[1] and got[0] is not got[1] and got[0]["sessions"] is not got[1]["sessions"]


def test_a_failed_shared_read_fails_every_waiter_and_the_next_request_reads_again(service, state, monkeypatch):  # noqa: F811
    gate = threading.Event()
    calls = {"n": 0}
    real = H.list_sessions

    def broken_once(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            gate.wait(5)
            raise H.HistoryError(502, "I couldn't read the Hermes history.")
        return real(*a, **k)

    monkeypatch.setattr(H, "list_sessions", broken_once)
    errors: list[int] = []

    def ask():
        try:
            service.history({})
        except Exception as exc:  # noqa: BLE001
            errors.append(getattr(exc, "status", 0))

    threads = [threading.Thread(target=ask) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    gate.set()
    for t in threads:
        t.join(10)
    assert calls["n"] == 1 and errors == [502, 502, 502]
    assert [s["id"] for s in service.history({})["sessions"]] == ["d1", "c2tip", "t1", "c1"]
    assert calls["n"] == 2


def test_different_lists_are_not_shared(service, state, monkeypatch):  # noqa: F811
    gate = threading.Event()
    calls = _slow_counted(monkeypatch, gate)
    threads = [threading.Thread(target=service.history, args=(q,)) for q in ({}, {"source": "discord"})]
    for t in threads:
        t.start()
    time.sleep(0.3)
    gate.set()
    for t in threads:
        t.join(10)
    assert calls["n"] == 2


def test_concurrent_conversation_reads_share_one_read(service, state, monkeypatch):  # noqa: F811
    gate, calls = threading.Event(), {"n": 0}
    real = H.session_messages

    def slow(*a, **k):
        calls["n"] += 1
        gate.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(H, "session_messages", slow)
    got: list[dict] = []
    threads = [threading.Thread(target=lambda: got.append(service.history_session("d1", {}))) for _ in range(4)]
    for t in threads:
        t.start()
    time.sleep(0.3)
    gate.set()
    for t in threads:
        t.join(10)
    assert calls["n"] == 1 and len(got) == 4
    assert all(g["session"]["entries"] == got[0]["session"]["entries"] for g in got)


# -- the filter counts -----------------------------------------------------------------------------

def _count_scans(monkeypatch):
    calls = {"n": 0}
    real = H._source_counts

    def counted(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(H, "_source_counts", counted)
    return calls


def test_filter_counts_are_reused_until_the_sessions_change(state, monkeypatch):  # noqa: F811
    calls = _count_scans(monkeypatch)
    first = H.list_sessions(state)
    add_msg(state, "d1", "assistant", "More words about the brackets", at=time.time())   # not a count change
    again = H.list_sessions(state)
    assert calls["n"] == 1 and again["sources"] == first["sources"]
    assert again["sessions"][0]["preview"].startswith("More words")   # the list itself is fresh
    add_session(state, "t2", "telegram", title="Seed order", at=time.time())
    add_msg(state, "t2", "user", "Order the pepper seeds", at=time.time())
    newer = H.list_sessions(state)
    assert calls["n"] == 2
    tg = {c["source"]: c["count"] for c in newer["sources"]}
    assert tg["telegram"] == {c["source"]: c["count"] for c in first["sources"]}["telegram"] + 1


def test_filter_counts_follow_an_archive_and_a_time_limit(state, monkeypatch):  # noqa: F811
    calls = _count_scans(monkeypatch)
    before = {c["source"]: c["count"] for c in H.list_sessions(state)["sources"]}
    db = sqlite3.connect(state)
    db.execute("UPDATE sessions SET archived = 1 WHERE id = 't1'")
    db.commit()
    db.close()
    after = {c["source"]: c["count"] for c in H.list_sessions(state)["sources"]}
    assert calls["n"] == 2 and after.get("telegram", 0) == before["telegram"] - 1
    monkeypatch.setattr(H, "COUNTS_CACHE_S", 0.0)
    H.list_sessions(state)
    assert calls["n"] == 3


def test_kind_counts_match_an_uncached_count(state):  # noqa: F811
    kinds = H.parse_kinds("conversations,scheduled,kanban")
    first = H.list_sessions(state, kinds=kinds)["kinds"]
    again = H.list_sessions(state, kinds=kinds)["kinds"]
    H.forget_counts()
    assert first == again == H.list_sessions(state, kinds=kinds)["kinds"]
    found = H.list_sessions(state, kinds=kinds, q="walnut")["kinds"]   # a search counts its own way
    assert sum(k["count"] for k in found) < sum(k["count"] for k in first)


# -- a request the app gave up on --------------------------------------------------------------------

def test_a_request_the_app_already_left_starts_no_read(server, state, monkeypatch):  # noqa: F811
    from speakeasy import server as S
    calls = {"n": 0}
    real = H.list_sessions

    def counted(*a, **k):
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(H, "list_sessions", counted)
    hold = threading.Event()
    handler = S.Handler
    real_read_reply = handler._read_reply

    def late(self, make):
        hold.wait(5)                 # the request sat in line on a busy gateway
        return real_read_reply(self, make)

    monkeypatch.setattr(handler, "_read_reply", late)
    s = socket.create_connection(("127.0.0.1", int(server.base_url.rsplit(":", 1)[1])))
    s.sendall(f"GET /voice/history HTTP/1.1\r\nHost: 127.0.0.1\r\nAuthorization: Bearer {server.token}\r\n\r\n".encode())
    time.sleep(0.3)
    s.close()                        # the app gave up
    time.sleep(0.2)
    hold.set()
    time.sleep(0.5)
    assert calls["n"] == 0
    monkeypatch.setattr(handler, "_read_reply", real_read_reply)
    assert _get(server, "/voice/history")[0] == 200 and calls["n"] == 1

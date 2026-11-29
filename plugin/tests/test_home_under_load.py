"""SPK-526: Home keeps answering while the Mac that serves it is busy. A read that fails under load
(SQLite busy/locked, a query Home's time budget stopped) serves the last good stack and history page
instead of none, a busy read is retried once, and the reads a person waits on carry their server
time. Invented data only."""
from __future__ import annotations

import logging
import sqlite3
import time
import urllib.request

import pytest

from fakes import http
from speakeasy import history as H
from speakeasy import now as N
from speakeasy import timing as TM
from test_history import state  # noqa: F401
from test_now import task

TZ = {"tz": "America/New_York"}


def _with_result(service):
    now = time.time()
    task(service.store, "patio", "completed", session="s_patio", request="Quote the patio",
         result={"headline": "Quote is $4,200", "spoken": "The patio quote is $4,200."},
         settled=now - 60, created=now - 400)


def _stack_ids(body):
    return [i["id"] for i in (body.get("stack") or {}).get("items") or []]


# -- 1. the last good stack -----------------------------------------------------------------------

def test_a_failed_stack_read_serves_the_last_good_stack_not_none(service, monkeypatch, caplog):
    _with_result(service)
    first = service.now(TZ)
    assert _stack_ids(first), "the invented result should be on the stack"
    good_recs = first["recommendations"]

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.home_state, "stack", locked)
    caplog.set_level(logging.WARNING)
    again = service.now(TZ)
    assert _stack_ids(again) == _stack_ids(first)
    assert again["recommendations"] == good_recs
    assert again["rev"] == first["rev"]   # nothing changed for the app: no jump, no republish
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "serving the last good one" in said and "database is locked" in said


def test_a_stopped_query_also_serves_the_last_good_stack(service, monkeypatch):
    _with_result(service)
    first = service.now(TZ)

    def stopped(*_a, **_k):
        raise sqlite3.OperationalError("interrupted")   # Home's time budget stopped it

    monkeypatch.setattr(service.home_state, "feed", stopped)
    assert _stack_ids(service.now(TZ)) == _stack_ids(first)


def test_a_busy_moment_is_retried_once_and_serves_the_fresh_stack(service, monkeypatch, caplog):
    _with_result(service)
    real = service.home_state.stack
    calls = {"n": 0}

    def once_busy(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*a, **k)

    monkeypatch.setattr(service.home_state, "stack", once_busy)
    monkeypatch.setattr(N, "RETRY_PAUSE_S", 0.0)
    caplog.set_level(logging.WARNING)
    body = service.now(TZ)
    assert calls["n"] == 2 and _stack_ids(body)
    assert not [r for r in caplog.records if "stack failed" in r.getMessage()]


def test_a_stopped_query_is_not_retried(service, monkeypatch):
    calls = {"n": 0}

    def stopped(*_a, **_k):
        calls["n"] += 1
        raise sqlite3.OperationalError("interrupted")

    monkeypatch.setattr(service.home_state, "stack", stopped)
    service.now(TZ)
    assert calls["n"] == 1


def test_a_last_good_stack_too_old_is_not_served(service, monkeypatch):
    _with_result(service)
    service.now(TZ)
    at, got = service.now_model._last_home_state
    service.now_model._last_home_state = (at - N.LAST_GOOD_STACK_S - 1, got)

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.home_state, "stack", locked)
    monkeypatch.setattr(N, "RETRY_PAUSE_S", 0.0)
    assert "stack" not in service.now(TZ)


def test_home_stack_endpoint_answers_503_not_500_when_no_stack_could_be_read(service, server, monkeypatch):
    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.home_state, "stack", locked)
    monkeypatch.setattr(N, "RETRY_PAUSE_S", 0.0)
    for path in ("/voice/home/stack", "/voice/home/recommendations"):
        status, body = http(server.base_url, "GET", path, token=server.token)
        assert status == 503, (path, status, body)
        assert "Try again" in body.get("error", "") or "Try again" in str(body)


def test_home_stack_endpoint_serves_the_last_good_stack_when_the_read_fails(service, server, monkeypatch):
    _with_result(service)
    status, good = http(server.base_url, "GET", "/voice/home/stack?tz=America/New_York", token=server.token)
    assert status == 200 and good["items"]

    def locked(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(service.home_state, "stack", locked)
    monkeypatch.setattr(N, "RETRY_PAUSE_S", 0.0)
    status, again = http(server.base_url, "GET", "/voice/home/stack?tz=America/New_York", token=server.token)
    assert status == 200 and [i["id"] for i in again["items"]] == [i["id"] for i in good["items"]]


# -- 2. the last good history page ----------------------------------------------------------------

def test_a_failed_history_read_keeps_running_conversations_on_home(service, monkeypatch, caplog):
    from speakeasy.calls import ServiceError
    now = time.time()
    page = {"sessions": [{"id": "sess_garden", "title": "Plan the tomato beds", "source": "discord",
                          "source_label": "Discord", "state": "running", "last_activity": now - 5}]}
    monkeypatch.setattr(service, "history", lambda *a, **k: page)
    first = service.now(TZ)
    assert any(i.get("session_id") == "sess_garden" for i in first["items"])

    def failing(*_a, **_k):
        raise ServiceError(502, "I couldn't read the Hermes history.")

    monkeypatch.setattr(service, "history", failing)
    caplog.set_level(logging.WARNING)
    again = service.now(TZ)
    assert any(i.get("session_id") == "sess_garden" for i in again["items"])
    assert any("using the last good one" in r.getMessage() for r in caplog.records)
    # Too old: it isn't served forever.
    at, kept = service.now_model._last_history_page
    service.now_model._last_history_page = (at - N.LAST_GOOD_HISTORY_S - 1, kept)
    assert not any(i.get("session_id") == "sess_garden" for i in service.now(TZ)["items"])


# -- 3. history's own read retries a busy moment ----------------------------------------------------

class _LockedDB:
    row_factory = None

    def execute(self, *_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    def close(self):
        pass


def test_history_list_retries_once_when_state_db_is_busy(state, monkeypatch, caplog):  # noqa: F811
    real = H._open
    opened = {"n": 0}

    def flaky(path):
        opened["n"] += 1
        return _LockedDB() if opened["n"] == 1 else real(path)

    monkeypatch.setattr(H, "_open", flaky)
    monkeypatch.setattr(H, "LIST_RETRY_PAUSE_S", 0.0)
    caplog.set_level(logging.WARNING)
    page = H.list_sessions(state)
    assert opened["n"] == 2 and page["sessions"]
    assert not [r for r in caplog.records if "history list failed" in r.getMessage()]


def test_history_list_names_sqlites_words_when_it_fails(state, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(H, "_open", lambda path: _LockedDB())
    monkeypatch.setattr(H, "LIST_RETRY_PAUSE_S", 0.0)
    caplog.set_level(logging.WARNING)
    with pytest.raises(H.HistoryError):
        H.list_sessions(state)
    said = [r.getMessage() for r in caplog.records if "history list failed" in r.getMessage()]
    assert said == ["speakeasy: history list failed (OperationalError: database is locked)"]


# -- 4. server time on the reads a person waits on ------------------------------------------------

def test_route_shapes_never_carry_ids_and_streams_are_not_timed():
    assert TM.route_key("GET", "/voice/now") == "/voice/now"
    assert TM.route_key("GET", "/voice/history/20261101_abc") == "/voice/history/:id"
    assert TM.route_key("GET", "/voice/history") == "/voice/history"
    assert TM.route_key("GET", "/voice/history/events") is None
    assert TM.route_key("GET", "/voice/work/latest") is None
    assert TM.route_key("GET", "/voice/work/t0001") == "/voice/work/:id"
    assert TM.route_key("GET", "/voice/interactions/vi_1/events") is None
    assert TM.route_key("POST", "/voice/now") is None


def test_summary_logs_count_median_p90_and_max_per_route(caplog):
    clock = {"t": 0.0}
    times = TM.RouteTimes(clock=lambda: clock["t"], summary_s=60, slow_ms=1000)
    caplog.set_level(logging.INFO, logger="speakeasy.timing")
    for ms in range(1, 101):   # 1..100 ms
        times.record("/voice/now", float(ms), 200)
    assert times.snapshot()["/voice/now"] == {"n": 100, "p50_ms": 51.0, "p90_ms": 90.0, "max_ms": 100.0}
    clock["t"] = 61
    times.record("/voice/now", 5.0, 200)   # closes the window
    lines = [r.getMessage() for r in caplog.records if "timing.summary" in r.getMessage()]
    assert lines == ["speakeasy: timing.summary route=/voice/now n=101 p50_ms=50 p90_ms=90 max_ms=100"]
    assert times.snapshot() == {}


def test_a_slow_reply_gets_its_own_line(caplog):
    times = TM.RouteTimes(slow_ms=300)
    caplog.set_level(logging.INFO, logger="speakeasy.timing")
    times.record("/voice/history/:id", 120.0, 200)
    times.record("/voice/history/:id", 812.4, 200)
    lines = [r.getMessage() for r in caplog.records if "timing.slow" in r.getMessage()]
    assert lines == ["speakeasy: timing.slow route=/voice/history/:id status=200 server_ms=812"]


def test_home_and_item_replies_carry_server_timing(service, server, monkeypatch):
    times = TM.RouteTimes()
    monkeypatch.setattr(TM, "ROUTE_TIMES", times)
    req = urllib.request.Request(server.base_url + "/voice/now?tz=America/New_York")
    req.add_header("Authorization", f"Bearer {server.token}")
    with urllib.request.urlopen(req, timeout=10) as r:
        header = r.headers.get("Server-Timing") or ""
    assert header.startswith("app;dur=") and float(header.split("=", 1)[1]) >= 0
    req = urllib.request.Request(server.base_url + "/voice/settings")
    req.add_header("Authorization", f"Bearer {server.token}")
    with urllib.request.urlopen(req, timeout=10) as r:
        assert r.headers.get("Server-Timing") is None   # only the reads a person waits on
    got = times.snapshot()
    assert set(got) == {"/voice/now"} and got["/voice/now"]["n"] == 1


# -- 5. an unchanged Home build writes nothing, so its history read stays cached -------------------

def test_an_unchanged_home_build_writes_nothing_and_reuses_the_history_read(service, state, monkeypatch):  # noqa: F811
    _with_result(service)
    task(service.store, "deck", "completed", session="s_deck", request="Price the deck boards",
         result={"headline": "Boards are $1,150"}, settled=time.time() - 30, created=time.time() - 300)
    service.now(TZ)
    service.now(TZ)   # settles Home's own once-a-minute bookkeeping
    reads = {"n": 0}
    real = H.list_sessions

    def counted(*a, **k):
        reads["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(H, "list_sessions", counted)
    before = service.store.revision
    for _ in range(3):
        assert _stack_ids(service.now(TZ))
    assert service.store.revision == before, "an unchanged Home build rewrote the stack"
    assert reads["n"] == 0, "Home re-read Hermes' history although nothing changed"


# -- 6. a slow history read never holds Home's first content ---------------------------------------

def test_a_slow_history_read_answers_with_the_last_good_list_and_finishes_for_the_next_build(service, monkeypatch):
    import threading
    now = time.time()
    first_page = {"sessions": [{"id": "sess_garden", "title": "Plan the tomato beds", "source": "discord",
                                "source_label": "Discord", "state": "running", "last_activity": now - 5}]}
    newer_page = {"sessions": [{"id": "sess_fence", "title": "Price the fence posts", "source": "telegram",
                                "source_label": "Telegram", "state": "running", "last_activity": now - 2}]}
    monkeypatch.setattr(service, "history", lambda *a, **k: first_page)
    assert any(i.get("session_id") == "sess_garden" for i in service.now(TZ)["items"])
    gate, calls = threading.Event(), {"n": 0}

    def slow(*_a, **_k):
        calls["n"] += 1
        gate.wait(10)
        return newer_page

    monkeypatch.setattr(service, "history", slow)
    started = time.monotonic()
    body = service.now(TZ)
    assert time.monotonic() - started < 2.0
    assert any(i.get("session_id") == "sess_garden" for i in body["items"])   # last good, not empty
    service.now(TZ)                       # a second build while the read is still out shares it
    assert calls["n"] == 1
    gate.set()
    service.now_model._history_inflight["done"].wait(5)
    assert any(i.get("session_id") == "sess_fence" for i in service.now(TZ)["items"])

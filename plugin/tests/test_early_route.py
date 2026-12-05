"""SPK-751: the routing call starts alongside the settle wait on the words known at the handoff, and
its decision is used when nothing it read changed while settling. When the user keeps talking, the
early decision is dropped and routing runs again on the whole request. Invented data only."""
from __future__ import annotations

import logging
import re
import threading
import time

import pytest

from fakes import wait_for
from speakeasy import calls, router
from test_routing import start_call

REQUEST = "Find a quiet table for four near the harbour on Friday"
MORE = "somewhere with outdoor seating"


@pytest.fixture(autouse=True)
def settle_window(monkeypatch):
    monkeypatch.setattr(calls, "SETTLE_S", 0.5)


def handoff(worker, delegation_id, words):
    worker.feed({"type": "session.output_transcript.delta", "delta": "Okay.", "start_ms": 1, "end_ms": 2})
    worker.delegate(delegation_id, words)


def stage_line(caplog):
    return next(r.getMessage() for r in caplog.records if "handoff stages" in r.getMessage())


def test_routing_starts_with_the_settle_and_its_decision_is_used(server, service, hermes, caplog, monkeypatch):
    hermes.hold = True
    _, worker = start_call(server, service)
    calls_seen: list[tuple[float, str]] = []
    settle_done: list[float] = []

    def route(request, tasks, marked, chats=None, call_so_far="", replied_task_id=None, focus=None):
        calls_seen.append((time.monotonic(), request))
        time.sleep(0.5)
        return router.fallback_decision(request)

    real_settle = calls.SidebandWorker.settle

    async def settle(self, request):
        try:
            return await real_settle(self, request)
        finally:
            settle_done.append(time.monotonic())

    worker.rt.route = route
    monkeypatch.setattr(calls.SidebandWorker, "settle", settle)
    caplog.set_level(logging.INFO)
    handoff(worker, "call_table", REQUEST)
    wait_for(lambda: hermes.calls)
    assert len(calls_seen) == 1, calls_seen            # one routing call, not a second after the settle
    assert calls_seen[0][0] < settle_done[0]          # it began while the settle was still waiting
    assert calls_seen[0][1] == REQUEST
    line = stage_line(caplog)
    assert "early_route=used" in line, line
    assert re.search(r"handoff stages .*total=(\d+)ms", line), line   # the call watch still reads it
    ms = {k: int(v) for k, v in re.findall(r"(\w+)=(\d+)ms", line)}
    # Overlapped: the total is not the settle plus the routing call.
    assert ms["total"] < ms["settle"] + ms["route"] - 250, line


def test_more_words_while_settling_route_the_whole_request_again(server, service, hermes, caplog):
    hermes.hold = True
    _, worker = start_call(server, service)
    calls_seen: list[str] = []
    said_more = threading.Event()

    def route(request, tasks, marked, chats=None, call_so_far="", replied_task_id=None, focus=None):
        calls_seen.append(request)
        if not said_more.is_set():
            said_more.set()   # the user keeps talking while the first (early) decision is being made
            worker.fragments.append({"speaker": "user", "text": MORE, "at": time.monotonic(),
                                     "start_ms": 0, "end_ms": 0})
        return router.fallback_decision(request)

    worker.rt.route = route
    caplog.set_level(logging.INFO)
    handoff(worker, "call_table", REQUEST)
    wait_for(lambda: hermes.calls)
    assert len(calls_seen) == 2, calls_seen
    assert calls_seen[0] == REQUEST
    assert MORE in calls_seen[1] and "harbour" in calls_seen[1]   # routed on the whole request
    assert "early_route=redone" in stage_line(caplog)
    sent = str(hermes.calls[-1])
    assert MORE in sent                                          # the task got the whole request


def test_route_key_ignores_task_age_but_not_status():
    task = router.OpenTask("t1", "Book the boat", "running", "", 3.0)
    older = router.OpenTask("t1", "Book the boat", "running", "", 4.2)
    done = router.OpenTask("t1", "Book the boat", "completed", "Booked for Friday", 4.2)
    base = calls._route_key(("Book it", [task], None, "", None, None))
    assert calls._route_key(("Book it", [older], None, "", None, None)) == base
    assert calls._route_key(("Book it", [done], None, "", None, None)) != base
    assert calls._route_key(("Book it and lunch", [task], None, "", None, None)) != base

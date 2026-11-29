"""Per-request server time for the reads a person waits on (SPK-526).

Home (``/voice/now``, ``/voice/home/stack``) and an opened item (a conversation, a job, a file) are
what feel slow when the Mac serving Speakeasy is busy. The app sees only the total wait; this records
how much of it was the server, so a slow open can be split into server time and network time:

* every timed reply carries ``Server-Timing: app;dur=<ms>`` (the app can subtract it from its own
  measure);
* a reply slower than ``SLOW_MS`` is logged on its own line;
* every ``SUMMARY_S`` the log gets one line per route: count, median, p90 and max server time.

Routes are logged by their shape (``/voice/history/:id``), never with ids, queries or bodies.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable

logger = logging.getLogger("speakeasy.timing")

SLOW_MS = 300.0        # one reply slower than this gets its own log line
SUMMARY_S = 600.0      # how often the per-route summary is logged
MAX_SAMPLES = 5000     # per route per summary window (bounded memory under a flood)

# The reads a person waits on, by route shape. Streams (``/events``) and uploads are never timed.
_ROUTES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("/voice/now", re.compile(r"/voice/now")),
    ("/voice/home/stack", re.compile(r"/voice/home/stack")),
    ("/voice/home/recommendations", re.compile(r"/voice/home/recommendations")),
    ("/voice/history", re.compile(r"/voice/history")),
    ("/voice/history/:id", re.compile(r"/voice/history/(?!events$)[^/]+")),
    ("/voice/work/:id", re.compile(r"/voice/work/(?!latest$)[^/]+")),
    ("/voice/files/:id", re.compile(r"/voice/files/[a-z2-7]{26}(?:/thumb)?")),
    ("/voice/card-image/:id", re.compile(r"/voice/card-image/[^/]+/[1-8]")),
    ("/voice/shared-image/:id", re.compile(r"/voice/shared-image/[^/]+/[0-9]+")),
    ("/voice/calls/:id", re.compile(r"/voice/calls/[^/]+")),
)


def route_key(method: str, path: str) -> str | None:
    """The timed shape of a GET path, or None when this request isn't one we time."""
    if method != "GET":
        return None
    for key, pattern in _ROUTES:
        if pattern.fullmatch(path or ""):
            return key
    return None


def _pct(sorted_ms: list[float], q: float) -> float:
    if not sorted_ms:
        return 0.0
    i = min(len(sorted_ms) - 1, max(0, int(round(q * (len(sorted_ms) - 1)))))
    return sorted_ms[i]


class RouteTimes:
    """Thread-safe per-route samples, summarized into the log every ``summary_s``."""

    def __init__(self, clock: Callable[[], float] = time.monotonic, summary_s: float = SUMMARY_S,
                 slow_ms: float = SLOW_MS):
        self.clock, self.summary_s, self.slow_ms = clock, summary_s, slow_ms
        self._lock = threading.Lock()
        self._samples: dict[str, list[float]] = {}
        self._window_start = clock()

    def record(self, key: str, ms: float, status: int | None = None) -> None:
        ms = max(0.0, float(ms))
        if ms >= self.slow_ms:
            logger.info("speakeasy: timing.slow route=%s status=%s server_ms=%d", key, status or "-", int(ms))
        due: dict[str, list[float]] | None = None
        with self._lock:
            bucket = self._samples.setdefault(key, [])
            if len(bucket) < MAX_SAMPLES:
                bucket.append(ms)
            now = self.clock()
            if now - self._window_start >= self.summary_s:
                due, self._samples, self._window_start = self._samples, {}, now
        if due:
            self._log(due)

    def snapshot(self) -> dict[str, dict[str, float]]:
        """{route: {n, p50_ms, p90_ms, max_ms}} for the current window (tests, diagnostics)."""
        with self._lock:
            samples = {k: list(v) for k, v in self._samples.items()}
        return {k: self._stats(v) for k, v in samples.items() if v}

    def flush(self) -> None:
        with self._lock:
            due, self._samples, self._window_start = self._samples, {}, self.clock()
        if due:
            self._log(due)

    @staticmethod
    def _stats(ms: list[float]) -> dict[str, float]:
        s = sorted(ms)
        return {"n": len(s), "p50_ms": round(_pct(s, 0.5), 1), "p90_ms": round(_pct(s, 0.9), 1),
                "max_ms": round(s[-1], 1)}

    def _log(self, due: dict[str, list[float]]) -> None:
        for key in sorted(due):
            if not due[key]:
                continue
            st = self._stats(due[key])
            logger.info("speakeasy: timing.summary route=%s n=%d p50_ms=%d p90_ms=%d max_ms=%d",
                        key, st["n"], st["p50_ms"], st["p90_ms"], st["max_ms"])


ROUTE_TIMES = RouteTimes()   # the running server's (server.Handler records into it)

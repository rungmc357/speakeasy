"""A card button the user pressed, followed until its work is done (SPK-686: the card is the receipt).

A button the agent offered (Start the fix, Rebase on main, Fix the checks) reaches its task as a typed
message (views.follow_up). The press is remembered in the stored result (``_presses``, never shown
as is), keyed by card and button, and every read of the task turns it into a state the button draws
in place of a pop-up or a toast:

    sent      the task has it (into a running task, or held until its current step ends: ``queued``)
    queued    held behind the task's current step
    started   the task read it, or the follow-up it started is running
    done      that work finished
    failed    it didn't go through, or the task stopped before reading it

A pressed button that hasn't failed is never sent again (a second tap, another device, a relaunch):
that is what keeps a fix from starting twice. One that failed can be pressed again (a new attempt).
"""
from __future__ import annotations

import hashlib
import time
from typing import Any, Callable

from .runstate import TERMINAL

PRESSES = "_presses"

LABELS = {
    "sent": "Sent",
    "queued": "Queued · starts when the current step ends",
    "started": "Working on it",
    "done": "Done",
    "failed": "Didn't go through",
}


def press_key(index: int, action: str) -> str:
    return f"{index}|{action}"


def client_id(run_id: str, index: int, action: str, attempt: int) -> str:
    """The same press always has the same id, so a retried request never sends twice."""
    digest = hashlib.sha256(f"{run_id}|{index}|{action}|{attempt}".encode()).hexdigest()[:24]
    return f"ca_{digest}"


def record(result: dict[str, Any], index: int, action: str, press: dict[str, Any]) -> dict[str, Any]:
    presses = dict(result.get(PRESSES) or {})
    presses[press_key(index, action)] = press
    return {**result, PRESSES: presses}


def _run_state(status: Any, reason: str | None = None, line: str | None = None) -> dict[str, Any]:
    if status == "completed":
        return {"state": "done", "label": LABELS["done"]}
    if status in TERMINAL:
        return {"state": "failed", "label": reason or "It stopped before finishing"}
    # Started: the task's own live line ("Rebasing on main") when it has one.
    live = " ".join(str(line).split())[:80] if isinstance(line, str) and line.strip() else ""
    return {"state": "started", "label": live or LABELS["started"]}


def resolve(press: dict[str, Any], *, queued: Callable[[str], dict[str, Any] | None],
            steered: Callable[[str], dict[str, Any] | None],
            run_status: Callable[[str], Any],
            run_line: Callable[[str], str | None] | None = None) -> dict[str, Any]:
    """What became of one press, from the message records it left (store lookups passed in).
    *run_line*: the running task's live status line, shown under a Started button."""
    def run_state(run: str | None) -> dict[str, Any]:
        status = run_status(run) if run else None
        line = None
        if run and run_line is not None and status not in TERMINAL:
            try:
                line = run_line(run)
            except Exception:
                line = None
        return _run_state(status, line=line)

    if press.get("error"):
        return {"state": "failed", "label": press["error"], "at": press.get("at")}
    cid = press.get("client_id") or ""
    delivered, run = press.get("delivered_as"), press.get("run_id")
    out: dict[str, Any] = {"at": press.get("at")}
    if delivered == "queued":
        row = queued(cid)
        state = (row or {}).get("state")
        if state in ("queued", "sending"):
            return {**out, "state": "queued", "label": LABELS["queued"], **({"run_id": run} if run else {})}
        if state in ("unused", "cancelled"):
            return {**out, "state": "failed", "label": "The task stopped before this was sent"}
        reply = (row or {}).get("reply") or {}
        delivered, run = reply.get("delivered_as") or "sent", reply.get("run_id") or run
    if delivered == "steer":
        row = steered(cid) or {}
        state = row.get("state")
        if state == "unused":
            return {**out, "state": "failed", "label": "The task stopped before reading this"}
        if state == "follow_up" and row.get("follow_up_run"):
            return {**out, **run_state(row["follow_up_run"]), "run_id": row["follow_up_run"]}
        if state == "seen":
            return {**out, **run_state(run), **({"run_id": run} if run else {})}
        return {**out, "state": "sent", "label": LABELS["sent"], **({"run_id": run} if run else {})}
    if delivered == "pending":
        return {**out, "state": "sent", "label": LABELS["sent"]}
    if run:
        status = run_status(run)
        if status is None:
            return {**out, "state": "sent", "label": LABELS["sent"], "run_id": run}
        return {**out, **run_state(run), "run_id": run}
    return {**out, "state": "sent", "label": LABELS["sent"]}


def with_progress(result: Any, resolve_one: Callable[[dict[str, Any]], dict[str, Any]]) -> Any:
    """A stored result's views with each pressed button's ``progress`` (read time, never stored)."""
    if not isinstance(result, dict):
        return result
    presses = result.get(PRESSES)
    views = result.get("views")
    if not isinstance(presses, dict) or not presses or not isinstance(views, list):
        return result
    out_views = []
    for index, view in enumerate(views):
        if not isinstance(view, dict) or not isinstance(view.get("actions"), list):
            out_views.append(view)
            continue
        actions = []
        for action in view["actions"]:
            press = presses.get(press_key(index, str(action.get("id")))) if isinstance(action, dict) else None
            if isinstance(press, dict):
                try:
                    action = {**action, "progress": resolve_one(press)}
                except Exception:  # a lookup that failed leaves the button as it was, never the read
                    pass
            actions.append(action)
        out_views.append({**view, "actions": actions})
    return {**result, "views": out_views}


def now() -> float:
    return time.time()

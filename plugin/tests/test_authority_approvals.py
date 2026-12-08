"""Approvals from a Hermes with session authority (the shape Hermes uses since /v1/runs moved onto
it): the request is named ``prompt_id`` on the ``approval.request`` event and in the run's
``pending_controls`` (never ``approval``), and an answer must carry the run's
``execution_generation`` (exactly request_id + execution_generation + choice, else 400).
Before this, Speakeasy dropped every such approval: no card, no push, and the run timed out."""
from __future__ import annotations

import pytest

from fakes import http, wait_for
from speakeasy import calls
from speakeasy.hermes_api import HermesAPI
from test_history import add_msg, add_session, get, post, NOW, state  # noqa: F401  (state is a fixture)


@pytest.fixture(autouse=True)
def authority(hermes, monkeypatch):
    monkeypatch.setattr(calls, "SETTLE_S", 0.2)
    hermes.authority_approvals = True


def test_the_event_shape_is_read():
    event = {"event": "approval.request", "run_id": "run_1", "kind": "approval", "prompt_id": "9fbf6ab81ac44f63",
             "execution_generation": 4, "command": "osascript -e x", "description": "osascript program cannot be reviewed",
             "choices": ["once", "deny"]}
    assert calls.approval_from_event(event) == {"request_id": "9fbf6ab81ac44f63",
                                                "description": "osascript program cannot be reviewed",
                                                "choices": ["once", "deny"]}
    assert calls.approval_from_event({**event, "kind": "clarify"}) is None   # a question isn't an approval


def test_a_waiting_run_status_is_read_from_pending_controls():
    reply = {"status": "waiting_for_approval", "execution_generation": 4, "pending_controls": [
        {"kind": "clarify", "prompt_id": "q1"},
        {"kind": "approval", "prompt_id": "p2", "description": "Delete an old file", "choices": ["once", "session", "deny"]}]}
    assert calls.approval_from_run(reply) == {"request_id": "p2", "description": "Delete an old file",
                                              "choices": ["once", "session", "deny"]}
    assert calls.approval_from_run({"status": "running", "pending_controls": []}) is None
    # older Hermes still works
    assert calls.approval_from_run({"approval": {"request_id": "apr_1", "description": "x"}})["request_id"] == "apr_1"


def test_the_answer_carries_the_generation(hermes):
    client = HermesAPI.__new__(HermesAPI)
    sent = []
    client.get_run = lambda run_id: {"status": "waiting_for_approval", "execution_generation": 7,
                                     "pending_controls": [{"kind": "approval", "prompt_id": "p9", "execution_generation": 7}]}
    client._run_base = lambda run_id: None
    client._json = lambda method, path, body=None, *a, **k: sent.append((method, path, body)) or {"ok": True}
    client.approve("run_1", "p9", "once", ["once", "deny"])
    assert sent == [("POST", "/v1/runs/run_1/approval", {"request_id": "p9", "choice": "once", "execution_generation": 7})]
    # older Hermes (no pending_controls): the old body, unchanged
    sent.clear()
    client.get_run = lambda run_id: {"status": "waiting_for_approval", "approval": {"request_id": "apr_1"}}
    client.approve("run_1", "apr_1", "deny")
    assert sent == [("POST", "/v1/runs/run_1/approval", {"request_id": "apr_1", "choice": "deny"})]


def test_a_typed_job_waiting_on_approval_shows_and_is_answered(server, service, hermes, state):
    hermes.approval_first = True
    status, started = post(server, "/voice/work", {"text": "Tidy the old garden photos"})
    assert status == 202, started
    run_id = started["run_id"]
    sid = wait_for(lambda: service.store.session_for(service.store.key_for_run(run_id)))
    add_session(state, sid, "api_server", at=NOW - 5)
    add_msg(state, sid, "user", "User: Tidy the old garden photos", at=NOW - 6)
    page = wait_for(lambda: (lambda b: b if b["session"]["approvals"] else None)(get(server, f"/voice/history/{sid}")[1]))
    approval = page["session"]["approvals"][0]
    assert approval["run_id"] == run_id and approval["description"] == "Delete an old file"
    status, body = post(server, f"/voice/history/{sid}/approval", {"run_id": run_id, "choice": "once"})
    assert status == 200 and body["choice"] == "once", body
    sent = hermes.approvals[-1]
    assert set(sent) == {"request_id", "execution_generation", "choice"} and sent["execution_generation"] == 4


def test_a_call_approval_is_heard_and_answered(server, service, hermes):
    from test_routing import start_call
    hermes.approval_first = True
    _, worker = start_call(server, service)
    worker.feed({"type": "session.output_transcript.delta", "delta": "Should I allow it?", "start_ms": 1, "end_ms": 2})
    worker.delegate("call_risky0", "Clean up my downloads folder")
    wait_for(lambda: len(worker.pending_approvals()) == 1)
    worker.feed({"type": "session.output_transcript.delta", "delta": "Should I allow it?", "start_ms": 3, "end_ms": 4})
    worker.delegate("call_ok", "approved")
    wait_for(lambda: hermes.approvals)
    assert hermes.approvals[-1]["choice"] == "once" and hermes.approvals[-1]["execution_generation"] == 4
    wait_for(lambda: any("Approved." in c for k, _, c in worker.sent if k == "session.commentary.append"))

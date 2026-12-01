"""SPK-678: an email draft needs you only while it is fresh and unopened. The call board's carry, the
work row's ``drafts_waiting`` flag and Home's ``counts.drafts_waiting`` share one test
(``home_state.waiting_drafts(needs_you=True)``); "Not now" puts a draft off without discarding it.
Invented data only."""
from __future__ import annotations

import time

from conftest import http
from speakeasy import home_state as HS
from speakeasy.emails import normalize_draft


def _job(store, key, *, age=60.0, subject="Patio quote"):
    """A finished task ``key`` (task id ``item_<key>``, run ``run_<key>``) holding one pending draft
    written ``age`` seconds ago, plus a newer running task so it is an earlier call's job."""
    store.reserve_run(key, "vi_" + key, "item_" + key, 1)
    store.update_run(key, "run_" + key, "completed")
    raw = {"from": "me@example.com", "to": ["pat@example.org"], "cc": [], "bcc": [], "subject": subject,
           "body": "Hi Pat"}
    draft_id = store.add_draft(key, "sess_" + key, normalize_draft(raw))["draft_id"]
    with store._lock, store._db:
        store._db.execute("UPDATE email_drafts SET created=?, updated=? WHERE draft_id=?",
                          (time.time() - age, time.time() - age, draft_id))
        store._db.execute("UPDATE work_events SET created=created-? WHERE idem_key=?", (age + 1, key))
    if not store.run_row("now_job"):
        store.reserve_run("now_job", "vi_now", "item_now", 1)
        store.update_run("now_job", "run_now", "running")
    return draft_id


def _carried(store, key):
    return [t for t in store.latest_tasks() if t["task_id"] == "item_" + key]


def _flagged(store, key):
    """On the board with a draft that needs you (a job can still sit there through the separate
    workspace carry until it is cleared; it just doesn't flag)."""
    return any(t.get("drafts_waiting") for t in _carried(store, key))


def _stack(store, run_id, *, state="open", dismissed=False):
    with store._lock, store._db:
        store._db.execute(
            "INSERT INTO home_stack (id, kind, run_id, added_at, state, home_dismissed_at) VALUES (?,?,?,?,?,?)",
            ("w:r:" + run_id, HS.RESULT, run_id, time.time() - 30, state, time.time() if dismissed else None))


def test_a_fresh_unopened_draft_needs_you_everywhere(service):
    store = service.store
    _job(store, "patio")
    (row,) = _carried(store, "patio")
    assert row["drafts_waiting"] is True
    assert store.keys_needing_drafts() == ["patio"]


def test_an_opened_draft_stops_needing_you_but_stays_on_its_job(service):
    """The live case: finished days ago, opened, one unsent draft, nothing to decide."""
    store = service.store
    draft_id = _job(store, "irs", age=4 * 3600)
    store.mark_seen("irs")  # opened in an app (POST /voice/tasks/{run}/seen)
    assert not _flagged(store, "irs")
    assert store.keys_needing_drafts() == []
    work = store.work(idem_key="irs")
    assert work["drafts_waiting"] is False
    assert [d["draft_id"] for d in work["email_drafts"] if d["status"] == "pending"] == [draft_id]


def test_reading_its_conversation_counts_as_opening_it(service):
    store = service.store
    _job(store, "read")
    with store._lock, store._db:
        store._db.execute("UPDATE runs SET session_id='sess_read', settled_at=? WHERE idem_key='read'",
                          (time.time() - 30,))
    store.mark_session_runs_seen("sess_read")
    assert store.keys_needing_drafts() == []


def test_hearing_it_on_a_call_is_not_opening_it(service):
    store = service.store
    _job(store, "heard")
    store.mark_seen("heard", opened=False)
    assert store.keys_needing_drafts() == ["heard"]
    assert _carried(store, "heard")[0]["drafts_waiting"] is True


def test_a_draft_written_after_the_job_was_opened_needs_you_again(service):
    store = service.store
    _job(store, "again", age=600)
    store.mark_seen("again")
    with store._lock, store._db:
        store._db.execute("UPDATE runs SET seen_at=? WHERE idem_key='again'", (time.time() - 3600,))
    assert store.keys_needing_drafts() == ["again"]


def test_a_draft_older_than_two_days_never_needs_you(service):
    store = service.store
    _job(store, "old", age=HS.DRAFT_FRESH_S + 60)
    assert store.keys_needing_drafts() == []
    assert not _flagged(store, "old")


def test_a_draft_dismissed_or_expired_on_home_does_not_need_you(service):
    store = service.store
    _job(store, "swiped")
    _job(store, "expired", subject="Gutter estimate")
    _job(store, "kept", subject="Fence estimate")
    _stack(store, "run_swiped", dismissed=True)
    _stack(store, "run_expired", state=HS.EXPIRED)
    _stack(store, "run_kept")
    assert store.keys_needing_drafts() == ["kept"]
    assert not _flagged(store, "swiped") and not _flagged(store, "expired") and _flagged(store, "kept")


def test_an_older_plugins_seen_without_a_time_counts_as_opened(service):
    store = service.store
    _job(store, "legacy")
    with store._lock, store._db:
        store._db.execute("UPDATE runs SET seen=1, seen_at=NULL WHERE idem_key='legacy'")
    assert store.keys_needing_drafts() == []


def test_not_now_keeps_the_draft_but_it_no_longer_needs_you(server, service):
    store = service.store
    draft_id = _job(store, "later")
    digest = store.draft(draft_id)["sha256"]
    code, body = http(server.base_url, "POST", f"/voice/drafts/{draft_id}",
                      {"action": "later", "sha256": digest}, server.token)
    assert code == 200 and body["draft"]["status"] == "pending" and body["draft"]["later"] is True
    assert store.keys_needing_drafts() == []
    assert store.draft(draft_id)["status"] == "pending"           # still sendable from its job
    # Home's recommendation honours it too.
    assert [d for d in HS.waiting_drafts(store, time.time()) if d["draft_id"] == draft_id] == []
    # Idempotent, and only a pending draft can be put off.
    assert http(server.base_url, "POST", f"/voice/drafts/{draft_id}",
                {"action": "later", "sha256": digest}, server.token)[0] == 200
    store.transition_draft(draft_id, {"pending"}, "denied")
    assert http(server.base_url, "POST", f"/voice/drafts/{draft_id}",
                {"action": "later", "sha256": digest}, server.token)[0] == 409


def test_status_advertises_draft_later(server, service):
    code, body = http(server.base_url, "GET", "/voice/status", None, server.token)
    assert code == 200 and body["capabilities"].get("draft_later") is True


def test_home_counts_drafts_that_need_you(service):
    store = service.store
    _job(store, "count")
    _job(store, "opened", subject="Roof estimate")
    store.mark_seen("opened")
    assert service.now({"tz": "America/New_York"})["counts"]["drafts_waiting"] == 1


def test_recommendations_still_offer_an_opened_draft(service):
    """Home's recommendation is a quiet nudge, not "needs you": opening the job doesn't drop it."""
    store = service.store
    draft_id = _job(store, "nudge")
    store.mark_seen("nudge")
    assert [d["draft_id"] for d in HS.waiting_drafts(store, time.time())] == [draft_id]
    assert HS.waiting_drafts(store, time.time(), needs_you=True) == []

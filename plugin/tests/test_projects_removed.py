"""SPK-650: Projects (SPK-254) is gone. Older apps may still send what it used (``project_id`` on
POST /voice/work, the ``X-Speakeasy-Project(s)`` headers): the server accepts and ignores them."""

from __future__ import annotations

from fakes import http, wait_for

OLD_APP = {"X-Speakeasy-Projects": "off", "X-Speakeasy-Project": "p_old"}


def test_no_projects_capability_and_no_projects_routes(server):
    status, body = http(server.base_url, "GET", "/voice/status", token=server.token, headers=OLD_APP)
    assert status == 200 and "projects" not in body["capabilities"]
    assert http(server.base_url, "GET", "/voice/projects", token=server.token)[0] == 404


def test_an_old_apps_project_id_is_ignored(server, service):
    status, job = http(server.base_url, "POST", "/voice/work",
                       {"text": "Find a quiet cafe near the river", "project_id": "p_old"},
                       server.token, headers=OLD_APP)
    assert status == 202, job
    assert "project" not in job
    wait_for(lambda: service.store.work(job["run_id"])["status"] == "completed")

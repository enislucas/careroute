"""Tests for the async job runner (careroute.jobs) and its Flask endpoints
(GET /jobs/<id>, GET /jobs/<id>/status) -- the polling loading-screen
pattern used by every slow action (solve, replan, extract-all, setup).

The heavy real routes (POST /patients/.../extract, /disruptions/apply,
/setup, /reset, ...) run synchronously under Flask's TESTING config (see
app.py's ``_run_job`` helper) so the rest of the smoke-test suite keeps
its simple request/response/redirect shape -- see test_app_smoke.py.
These tests instead exercise the job mechanics directly: a fast fake job
(start -> poll -> done) and an erroring job (surfaces a friendly error,
never a raw traceback).
"""
from __future__ import annotations

import time

from careroute import jobs


def _wait_until(predicate, timeout_s=2.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_start_job_runs_in_background_and_reaches_done():
    stages_seen = []

    def work(set_stage):
        set_stage("Doing the thing...")
        stages_seen.append("ran")

    job_id = jobs.start_job(work, "/somewhere", initial_stage="Starting...")
    job = jobs.get_job(job_id)
    assert job["state"] in ("running", "done")  # thread may finish immediately
    assert job["redirect_to"] == "/somewhere"

    assert _wait_until(lambda: jobs.get_job(job_id)["state"] == "done")
    job = jobs.get_job(job_id)
    assert job["state"] == "done"
    assert job["error"] is None
    assert stages_seen == ["ran"]


def test_start_job_surfaces_error_without_a_raw_traceback():
    def work(set_stage):
        set_stage("About to fail...")
        raise ValueError("boom: something specific broke")

    job_id = jobs.start_job(work, "/somewhere")
    assert _wait_until(lambda: jobs.get_job(job_id)["state"] == "error")
    job = jobs.get_job(job_id)
    assert job["state"] == "error"
    assert "boom: something specific broke" in job["error"]
    assert "ValueError" in job["error"]
    # Never a raw stack trace surfaced to callers -- just the exception's
    # type + message (traceback.print_exc() only goes to the server console).
    assert "Traceback (most recent call last)" not in job["error"]


def test_get_job_returns_none_for_unknown_id():
    assert jobs.get_job("does-not-exist") is None


def test_run_sync_runs_on_the_calling_thread_immediately():
    called = []
    jobs.run_sync(lambda set_stage: called.append(set_stage))
    assert len(called) == 1
    called[0]("ignored")  # set_stage is a no-op callable and must not raise


def test_job_status_endpoint_reflects_running_then_done(client):
    """GET /jobs/<id>/status is what the loading page polls every ~700ms;
    it must expose state/stage while running and redirect_to once done."""
    from careroute import app as app_module

    gate = {"go": False}

    def work(set_stage):
        set_stage("Working...")
        while not gate["go"]:
            time.sleep(0.01)

    job_id = app_module.jobs.start_job(work, "/plan", initial_stage="Working...")
    try:
        resp = client.get(f"/jobs/{job_id}/status")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["state"] == "running"
        assert body["stage"]

        resp = client.get(f"/jobs/{job_id}")
        assert resp.status_code == 200
        assert b"job-stage" in resp.data
    finally:
        gate["go"] = True  # release the background thread even if an assert fails

    assert _wait_until(lambda: app_module.jobs.get_job(job_id)["state"] == "done")
    resp = client.get(f"/jobs/{job_id}/status")
    body = resp.get_json()
    assert body["state"] == "done"
    assert body["redirect_to"] == "/plan"


def test_job_status_for_unknown_id_is_a_clean_404_not_a_crash(client):
    resp = client.get("/jobs/does-not-exist/status")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["state"] == "error"

    resp = client.get("/jobs/does-not-exist")
    assert resp.status_code == 404

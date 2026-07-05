"""Smoke tests for the CareRoute Flask UI (src/careroute/app.py).

These exercise every page and the main POST actions end to end through a
Flask test client, against the stub contract modules in conftest.py (see
its module docstring for why: the real synth/notes/ai.extract/solver/
baseline/replan/kpi implementations are developed independently and in
parallel with this UI).
"""

from __future__ import annotations

import sys


def test_healthz(client):
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.get_json()
    # {"app": "careroute"} is the contract the launcher's port/health probe
    # depends on to confirm "the thing on this port is really CareRoute"
    # before it opens a browser -- see careroute.__main__.healthz_app_id().
    assert body["app"] == "careroute"
    assert body["status"] == "ok"


def test_healthz_works_before_any_demo_data_exists(fresh_client):
    # /healthz must answer even on a totally fresh install (no
    # data/scenario.json, STATE never populated) -- the launch contract
    # polls it immediately after starting the server, before anyone has
    # clicked "Set up demo data".
    resp = fresh_client.get("/healthz")
    assert resp.status_code == 200
    assert resp.get_json()["app"] == "careroute"


def test_first_run_shows_setup_button_instead_of_plan(fresh_client):
    resp = fresh_client.get("/plan")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Set up demo data" in body
    assert "Today's plan" not in body  # the real plan page didn't render


def test_setup_demo_data_then_plan_renders(fresh_client):
    resp = fresh_client.post("/setup", follow_redirects=True)
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Today's plan" in body

    # Once set up, revisiting doesn't show the first-run screen again.
    resp = fresh_client.get("/patients")
    assert "Set up demo data" not in resp.data.decode("utf-8")


def test_index_redirects_to_plan(client):
    resp = client.get("/")
    assert resp.status_code == 302
    assert "/plan" in resp.headers["Location"]


def test_plan_page_renders_map_and_gantt(client):
    resp = client.get("/plan")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Today's plan" in body
    assert "<svg" in body  # map + gantt are inline SVG
    assert "Drive time" in body  # KPI stat tile label
    # Nothing confirmed yet -> both AI-on/off plans behave the same and the
    # stub solver drops the first patient -> the unserved-visit alert should
    # show (note: "Unserved visits" is also a KPI tile *label* that's always
    # present, so assert on the alert banner's specific wording instead).
    assert "visit(s) unserved" in body


def test_patients_page_lists_notes_and_extract_button(client):
    resp = client.get("/patients")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Jean Dupont" in body
    assert "Insulin MUST be 8:00am" in body
    assert "Extract constraints" in body


def test_extract_confirm_and_ai_toggle_changes_outcome(client):
    # Before extraction: both AI-on and AI-off plans drop patient p1 (stub
    # solver behavior), so the Plan page shows an unserved-visit alert.
    resp = client.get("/plan")
    assert "visit(s) unserved" in resp.data.decode("utf-8")

    # Extract constraints for p1 -> the stub extractor returns a high
    # confidence time_window constraint, auto-confirmed (>= 0.6).
    resp = client.post("/patients/p1/extract", follow_redirects=True)
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "Time window" in body  # kind label
    assert "92%" in body  # confidence badge
    assert "Insulin MUST be 8:00am" in body  # quote

    # AI ON (default): the confirmed constraint means the stub solver now
    # serves everyone.
    resp = client.get("/plan")
    body = resp.data.decode("utf-8")
    assert "visit(s) unserved" not in body

    # Toggle AI OFF -> re-solve with no constraints -> the drop reappears.
    resp = client.post("/toggle-ai", data={"next": "/plan"}, follow_redirects=True)
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "AI OFF" in body
    assert "visit(s) unserved" in body

    # Toggle back ON.
    resp = client.post("/toggle-ai", data={"next": "/plan"}, follow_redirects=True)
    body = resp.data.decode("utf-8")
    assert "AI ON" in body
    assert "visit(s) unserved" not in body


def test_confirm_form_can_unconfirm_a_constraint(client):
    client.post("/patients/p1/extract")
    # Uncheck the only constraint (omit confirm_0 from the POST body).
    resp = client.post("/patients/p1/confirm", data={}, follow_redirects=True)
    assert resp.status_code == 200
    # With nothing confirmed, AI ON is back to behaving like AI OFF.
    resp = client.get("/plan")
    assert "visit(s) unserved" in resp.data.decode("utf-8")


def test_disruptions_nurse_sick_flow(client):
    resp = client.post(
        "/disruptions/apply",
        data={"type": "nurse_sick", "nurse_id": "n1", "at_hhmm": "07:30"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "nurse sick" in body.lower()
    assert "diff" in body.lower()
    assert "reassigned" in body.lower() or "applied" in body.lower()


def test_disruptions_traffic_flow(client):
    resp = client.post(
        "/disruptions/apply",
        data={"type": "traffic", "factor": "1.6", "at_hhmm": "15:00"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert "traffic" in resp.data.decode("utf-8").lower()


def test_compare_page_shows_three_planners(client):
    resp = client.get("/compare")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "CareRoute (AI ON)" in body
    assert "CareRoute (AI OFF)" in body
    assert "Dispatcher baseline" in body
    assert "Drive time" in body


def test_reset_regenerates_scenario(client):
    resp = client.post("/reset", data={"seed": "7"}, follow_redirects=True)
    assert resp.status_code == 200
    assert "Today's plan" in resp.data.decode("utf-8")


def test_not_ready_page_when_a_contract_module_is_missing(client, monkeypatch):
    """If a sibling contract module isn't ready yet, the app should show a
    friendly 'still assembling' page instead of a 500 stack trace.

    ``sys.modules[name] = None`` is the standard way to force Python's
    import system to raise ImportError for that name regardless of whether
    a real module happens to exist on disk by the time this test runs
    (other agents are landing careroute/kpi.py concurrently) — see
    CPython's importlib._bootstrap._find_and_load.
    """
    from careroute import app as app_module

    monkeypatch.setitem(sys.modules, "careroute.kpi", None)
    # The shared `client` fixture already completed first-run setup (see its
    # docstring), so guard() would otherwise short-circuit on the cached
    # state and never touch the now-broken kpi import. Clear BOTH the
    # in-memory scenario and the cached plans (guard()'s fast/slow split
    # only recomputes plans when they're missing) so the request redoes the
    # full load -> recompute_plans() path and actually hits the missing
    # module.
    app_module.STATE["scenario"] = None
    app_module.STATE["plans"] = {}
    resp = client.get("/plan")
    assert resp.status_code == 200
    body = resp.data.decode("utf-8")
    assert "still assembling" in body.lower()
    assert "careroute.kpi" in body or "kpi" in body.lower()

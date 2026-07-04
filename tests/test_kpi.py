"""KPI tests: reproducibility (seed 42) and solver-beats-baseline on drive."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from careroute import synth, solver, baseline, kpi  # noqa: E402


def test_scenario_is_reproducible_with_seed():
    assert synth.scenario(42, 5, 40) == synth.scenario(42, 5, 40)
    assert synth.scenario(42, 5, 40) != synth.scenario(7, 5, 40)


def test_baseline_is_deterministic():
    scen = synth.scenario(42, 4, 20)
    p1 = baseline.solve(scen, [])
    p2 = baseline.solve(scen, [])
    assert kpi.compare({"a": p1}, scen) == kpi.compare({"a": p2}, scen)
    assert p1["routes"] == p2["routes"]


def test_kpis_are_reproducible():
    # a small model converges well within the limit, so the plan (and thus the
    # KPI vector) is identical across runs.
    scen = synth.scenario(42, 3, 6)
    k1 = kpi.compare({"s": solver.solve(scen, [], time_limit_s=2)}, scen)["s"]
    k2 = kpi.compare({"s": solver.solve(scen, [], time_limit_s=2)}, scen)["s"]
    assert k1 == k2


def test_compare_reports_all_kpis():
    scen = synth.scenario(42, 3, 8)
    plan = baseline.solve(scen, [])
    out = kpi.compare({"Baseline": plan}, scen)
    assert set(out) == {"Baseline"}
    assert set(out["Baseline"]) == {
        "drive_min", "window_violations", "continuity", "overtime_min", "unserved",
    }


def test_solver_beats_baseline_on_drive():
    scen = synth.scenario(seed=42, n_nurses=5, n_patients=40)
    sp = solver.solve(scen, [], time_limit_s=10)
    bp = baseline.solve(scen, [])
    cmp = kpi.compare({"CareRoute": sp, "Baseline": bp}, scen)
    # honest comparison: serve at least as many, yet drive strictly less
    assert cmp["CareRoute"]["unserved"] <= cmp["Baseline"]["unserved"]
    assert cmp["CareRoute"]["drive_min"] < cmp["Baseline"]["drive_min"]

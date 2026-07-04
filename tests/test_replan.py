"""Replanning tests: past visits stay locked, disruptions re-solve cleanly."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from careroute import synth, solver, replan  # noqa: E402

AT = 600  # 10:00 — several visits have already started by now


def _base():
    scen = synth.scenario(seed=42, n_nurses=4, n_patients=16)
    plan = solver.solve(scen, [], time_limit_s=3)
    return scen, plan


def _completed(plan, at):
    """{(nurse_id, patient_id): start_min} for visits started by ``at``."""
    out = {}
    for nid, visits in plan["routes"].items():
        for v in visits:
            if v["start_min"] <= at:
                out[(nid, v["patient_id"])] = v["start_min"]
    return out


def _find(plan, nid, pid):
    for v in plan["routes"].get(nid, []):
        if v["patient_id"] == pid:
            return v
    return None


def test_replan_locks_past_visits_on_nurse_sick():
    scen, plan = _base()
    # a nurse who still has future work, so the re-solve actually moves things
    future = {nid: sum(1 for v in vs if v["start_min"] > AT)
              for nid, vs in plan["routes"].items()}
    sick = max(future, key=future.get)

    new_plan, diff = replan.apply(
        scen, plan,
        {"type": "nurse_sick", "params": {"nurse_id": sick}, "at_min": AT,
         "time_limit_s": 3},
    )

    # every visit already started stays with the same nurse at the same time
    for (nid, pid), start in _completed(plan, AT).items():
        v = _find(new_plan, nid, pid)
        assert v is not None, f"lost locked visit {pid} of {nid}"
        assert v["start_min"] == start

    # the sick nurse takes no NEW visit after the disruption time
    assert all(v["start_min"] <= AT for v in new_plan["routes"].get(sick, []))

    assert isinstance(diff, list) and diff and all(isinstance(x, str) for x in diff)


def test_replan_urgent_visit_is_inserted():
    scen, plan = _base()
    ev = {"type": "urgent_visit", "at_min": 540, "time_limit_s": 3,
          "params": {"patient": {"x_km": 3.0, "y_km": 9.0, "care_type": "medication"}}}
    new_plan, diff = replan.apply(scen, plan, ev)

    served = {v["patient_id"] for vs in new_plan["routes"].values() for v in vs}
    urgent = [pid for pid in served if pid.startswith("URG")]
    assert urgent, "urgent visit was not routed"
    assert any("URG" in line for line in diff)

    # past visits still locked
    for (nid, pid), start in _completed(plan, 540).items():
        v = _find(new_plan, nid, pid)
        assert v is not None and v["start_min"] == start


def test_replan_traffic_resolves_without_loss():
    scen, plan = _base()
    ev = {"type": "traffic", "params": {"factor": 1.6}, "at_min": AT, "time_limit_s": 3}
    new_plan, diff = replan.apply(scen, plan, ev)

    served = {v["patient_id"] for vs in new_plan["routes"].values() for v in vs}
    # every patient is accounted for: served or explicitly dropped
    assert len(served) + len(new_plan["dropped"]) == len(scen["patients"])
    assert isinstance(new_plan["routes"], dict)
    assert isinstance(diff, list) and diff

    # locked past visits preserved under traffic too
    for (nid, pid), start in _completed(plan, AT).items():
        v = _find(new_plan, nid, pid)
        assert v is not None and v["start_min"] == start

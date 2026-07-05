"""Replanning tests: past visits stay locked, disruptions re-solve cleanly."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from careroute import synth, solver, replan, kpi  # noqa: E402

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


def _depot_return(scen, plan, nid, at):
    """Return (last_completed_visit, depot_return_min) for nurse ``nid``.

    ``last_completed_visit`` is that nurse's latest visit started by ``at``;
    ``depot_return_min`` is when they'd get back to the depot after finishing it.
    """
    tm = scen["travel_min"]
    idx = {p["id"]: i + 1 for i, p in enumerate(scen["patients"])}
    done = sorted((v for v in plan["routes"].get(nid, []) if v["start_min"] <= at),
                  key=lambda v: v["start_min"])
    if not done:
        return None, None
    last = done[-1]
    return last, last["end_min"] + tm[idx[last["patient_id"]]][0]


def test_replan_nurse_sick_keeps_completed_visit_whose_depot_return_exceeds_cutoff():
    """Audit MAJOR regression, seed-42 scenario.

    A visit fully serviced BEFORE the sick cutoff, but whose return-to-depot arc
    lands AFTER it, must stay served under the same nurse — it is finished work,
    not a route the solver may still cancel. The old code clamped the sick
    nurse's route-END cumul to the cutoff, which made that depot-return arc
    infeasible and dropped the completed visit (counting it 'unserved').
    """
    scen, plan = _base()

    # Find nurses whose LAST completed visit ends by AT yet whose depot-return
    # lands after AT — the exact shape the audit flagged.
    victims = []
    for nid in plan["routes"]:
        last, dret = _depot_return(scen, plan, nid, AT)
        if last is not None and last["end_min"] <= AT < dret:
            victims.append((nid, last))
    assert victims, "seed-42 should have a depot-return-past-cutoff completed visit"

    for sick, last in victims:
        new_plan, diff = replan.apply(
            scen, plan,
            {"type": "nurse_sick", "params": {"nurse_id": sick}, "at_min": AT,
             "time_limit_s": 3},
        )
        pid = last["patient_id"]
        v = _find(new_plan, sick, pid)
        assert v is not None, f"completed visit {pid} of sick {sick} was dropped"
        assert (v["start_min"], v["end_min"]) == (last["start_min"], last["end_min"])
        assert pid not in new_plan["dropped"], f"{pid} wrongly reported dropped"
        served = {vv["patient_id"] for vs in new_plan["routes"].values() for vv in vs}
        assert pid in served
        # the completed visit is never counted among the unserved
        assert kpi.unserved(scen, new_plan) < len(scen["patients"])
        # the sick nurse starts no NEW visit after the cutoff
        assert all(vv["start_min"] <= AT for vv in new_plan["routes"].get(sick, []))


def _handbuilt_world():
    """A deterministic 2-nurse world reproducing the audit's exact failure shape
    without depending on where the solver happens to place visits.

    NA's completed visit P_done is serviced 09:17-09:57 (start 557, end 597); the
    depot arc back from P_done is 30 min, so the return lands at 10:27 — past the
    10:00 sick cutoff. P_move is NA's still-future visit that must move to NB.
    """
    scen = {
        "nurses": [
            {"id": "NA", "name": "Ana",
             "skills": ["wound_care", "insulin", "lift_certified", "palliative"],
             "shift_start_min": 480, "shift_end_min": 1020},
            {"id": "NB", "name": "Ben",
             "skills": ["wound_care", "insulin", "lift_certified", "palliative"],
             "shift_start_min": 480, "shift_end_min": 1020},
        ],
        "patients": [
            {"id": "P_done", "name": "Done", "x_km": 6.0, "y_km": 9.0,
             "care_type": "personal_care", "duration_min": 40,
             "base_window": [480, 1020], "history_nurse_id": "NA",
             "required_skills": [], "flags": []},
            {"id": "P_move", "name": "Move", "x_km": 3.0, "y_km": 6.0,
             "care_type": "personal_care", "duration_min": 30,
             "base_window": [480, 1020], "history_nurse_id": "NB",
             "required_skills": [], "flags": []},
        ],
        # depot=0, P_done=1, P_move=2; depot<->P_done = 30 -> return 597+30 = 627.
        "travel_min": [[0, 30, 20], [30, 0, 40], [20, 40, 0]],
        "meta": {"depot": [6.0, 6.0],
                 "lunch": {"window": [720, 840], "duration": 30},
                 "overtime": {"max_min": 120}},
    }
    plan = {
        "routes": {
            "NA": [
                {"patient_id": "P_done", "arrival_min": 557, "start_min": 557, "end_min": 597},
                {"patient_id": "P_move", "arrival_min": 700, "start_min": 700, "end_min": 730},
            ],
            "NB": [],
        },
        "dropped": [], "objective": 0.0, "stats": {},
    }
    return scen, plan


def test_replan_nurse_sick_completed_visit_pinned_handbuilt():
    """Solver-placement-independent version of the audit regression."""
    scen, plan = _handbuilt_world()
    new_plan, diff = replan.apply(
        scen, plan,
        {"type": "nurse_sick", "params": {"nurse_id": "NA"}, "at_min": 600, "time_limit_s": 3},
    )
    done = _find(new_plan, "NA", "P_done")
    assert done is not None, "completed P_done was dropped from the sick nurse"
    assert (done["start_min"], done["end_min"]) == (557, 597)
    assert "P_done" not in new_plan["dropped"]
    assert kpi.unserved(scen, new_plan) == 0, "completed work must never be unserved"
    # NA (sick) keeps only the finished visit — no new service after 10:00
    assert all(v["start_min"] <= 600 for v in new_plan["routes"]["NA"])
    # P_move re-homed to NB rather than lost
    assert _find(new_plan, "NB", "P_move") is not None
    assert not any("P_done dropped" in line for line in diff)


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

"""Solver constraint tests on hand-built micro-scenarios (3-6 patients).

Each constraint kind is asserted in isolation, plus the "never crash on
infeasible" guarantee and the two-person synchronisation trick.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from careroute import synth, solver  # noqa: E402

TL = 1  # seconds per micro solve — tiny models converge instantly


# --- builders ---------------------------------------------------------------
def mini(nurses, patients):
    locs = [tuple(synth.DEPOT)] + [(p["x_km"], p["y_km"]) for p in patients]
    travel = synth.build_travel_matrix(locs)
    ns = []
    for i, nu in enumerate(nurses):
        ns.append({
            "id": nu.get("id", f"N{i + 1}"),
            "name": nu.get("name", synth.NAMES[i % len(synth.NAMES)]),
            "skills": list(nu.get("skills", [])),
            "shift_start_min": nu.get("shift_start_min", 480),
            "shift_end_min": nu.get("shift_end_min", 720),
        })
    ps = []
    for i, p in enumerate(patients):
        care = p.get("care_type", "personal_care")
        info = synth.CARE_TYPES[care]
        ps.append({
            "id": p.get("id", f"P{i + 1}"),
            "name": p.get("name", f"Patient {i + 1}"),
            "x_km": p["x_km"], "y_km": p["y_km"],
            "care_type": care,
            "duration_min": p.get("duration_min", info["duration"]),
            "base_window": p.get("base_window", [480, 700]),
            "history_nurse_id": p.get("history_nurse_id"),
            "required_skills": p.get("required_skills", list(info["skills"])),
            "flags": p.get("flags", []),
        })
    return {
        "nurses": ns, "patients": ps, "travel_min": travel,
        "meta": {
            "depot": list(synth.DEPOT),
            "overtime": {"max_min": 120},
            "lunch": {"window": [720, 840], "duration": 30},
        },
    }


def nurse_of(plan, pid):
    """Return the set of nurse ids serving ``pid`` in ``plan``."""
    out = set()
    for nid, visits in plan["routes"].items():
        for v in visits:
            if v["patient_id"] == pid:
                out.add(nid)
    return out


def visit_of(plan, pid):
    for visits in plan["routes"].values():
        for v in visits:
            if v["patient_id"] == pid:
                return v
    return None


# --- tests ------------------------------------------------------------------
def test_skill_match_routes_to_skilled_nurse():
    scen = mini(
        nurses=[{"skills": ["wound_care"]}, {"skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.4, "care_type": "wound_care"}],
    )
    plan = solver.solve(scen, [], time_limit_s=TL)
    assert nurse_of(plan, "P1") == {"N1"}
    assert "P1" not in plan["dropped"]


def test_soft_time_window_is_respected_when_feasible():
    scen = mini(
        nurses=[{"skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.3, "care_type": "personal_care",
                   "base_window": [480, 700]}],
    )
    c = [{"kind": "time_window",
          "params": {"patient_id": "P1", "start_min": 600, "end_min": 620},
          "confidence": 0.9, "quote": "insulin 10:00", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    v = visit_of(plan, "P1")
    assert v is not None
    assert 600 <= v["start_min"] <= 620


def test_soft_window_conflict_reported_not_crashed():
    # Hard base window makes the soft AI window impossible; visit is still
    # served inside the hard window (violation absorbed as soft penalty).
    scen = mini(
        nurses=[{"skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.2, "care_type": "personal_care",
                   "base_window": [480, 500]}],
    )
    c = [{"kind": "time_window",
          "params": {"patient_id": "P1", "start_min": 600, "end_min": 620},
          "confidence": 0.9, "quote": "prefers late", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    v = visit_of(plan, "P1")
    assert v is not None                      # served, did not crash
    assert 480 <= v["start_min"] <= 500       # hard window wins


def test_two_person_synchronised_same_start_two_nurses():
    scen = mini(
        nurses=[{"skills": ["lift_certified"]}, {"skills": ["lift_certified"]}],
        patients=[{"x_km": 6.0, "y_km": 6.5, "care_type": "lift_assist"}],
    )
    c = [{"kind": "two_person", "params": {"patient_id": "P1"},
          "confidence": 0.95, "quote": "two-person transfer", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    nurses = nurse_of(plan, "P1")
    assert nurses == {"N1", "N2"}             # exactly two distinct nurses
    starts = [v["start_min"] for visits in plan["routes"].values()
              for v in visits if v["patient_id"] == "P1"]
    assert len(starts) == 2 and starts[0] == starts[1]  # synchronised


def test_two_person_dropped_when_only_one_eligible_nurse():
    scen = mini(
        nurses=[{"skills": ["lift_certified"]}, {"skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.5, "care_type": "lift_assist"}],
    )
    c = [{"kind": "two_person", "params": {"patient_id": "P1"},
          "confidence": 0.95, "quote": "two-person transfer", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    assert "P1" in plan["dropped"]            # infeasible -> dropped, no crash
    assert nurse_of(plan, "P1") == set()


def test_same_nurse_binding_honored():
    scen = mini(
        nurses=[{"name": "Maria", "skills": []}, {"name": "Elena", "skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.3, "care_type": "personal_care"}],
    )
    c = [{"kind": "same_nurse", "params": {"patient_id": "P1", "nurse": "Elena"},
          "confidence": 0.93, "quote": "only Elena handles", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    assert nurse_of(plan, "P1") == {"N2"}


def test_nurse_preference_soft_pull():
    scen = mini(
        nurses=[{"name": "Maria", "skills": []}, {"name": "Elena", "skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.3, "care_type": "personal_care"}],
    )
    c = [{"kind": "nurse_pref", "params": {"patient_id": "P1", "nurse": "Elena"},
          "confidence": 0.8, "quote": "prefers Elena", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    assert nurse_of(plan, "P1") == {"N2"}


def test_continuity_soft_pull_to_history_nurse():
    scen = mini(
        nurses=[{"skills": []}, {"skills": []}],
        patients=[{"x_km": 6.0, "y_km": 6.3, "care_type": "personal_care",
                   "history_nurse_id": "N2"}],
    )
    plan = solver.solve(scen, [], time_limit_s=TL)
    assert nurse_of(plan, "P1") == {"N2"}


def test_priority_keeps_high_priority_when_capacity_short():
    # Two visits share one tight window; only one fits. Priority decides.
    scen = mini(
        nurses=[{"skills": []}],
        patients=[
            {"id": "HI", "x_km": 6.0, "y_km": 6.5, "care_type": "personal_care",
             "base_window": [480, 500]},
            {"id": "LO", "x_km": 6.0, "y_km": 5.5, "care_type": "personal_care",
             "base_window": [480, 500]},
        ],
    )
    c = [{"kind": "priority", "params": {"patient_id": "HI", "level": 5},
          "confidence": 1.0, "quote": "critical", "source": "ai"}]
    plan = solver.solve(scen, c, time_limit_s=TL)
    assert nurse_of(plan, "HI") == {"N1"}
    assert "LO" in plan["dropped"]


def test_infeasible_never_crashes_reports_dropped():
    scen = mini(
        nurses=[{"skills": []}],
        patients=[
            {"id": "OK", "x_km": 6.0, "y_km": 6.2, "care_type": "personal_care"},
            {"id": "NOPE", "x_km": 6.0, "y_km": 6.6, "care_type": "palliative"},
        ],
    )  # nobody has 'palliative' -> NOPE unservable
    plan = solver.solve(scen, [], time_limit_s=TL)
    assert nurse_of(plan, "OK") == {"N1"}
    assert "NOPE" in plan["dropped"]
    assert isinstance(plan["objective"], float)

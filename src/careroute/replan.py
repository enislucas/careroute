"""Disruption / re-planning.

At clock time ``at_min`` the day is already partly executed, so we *lock* the
past — every visit already started (``start_min <= at_min``) plus the single
next visit each nurse is currently driving to (they cannot be teleported
mid-leg).  We then apply the disruption, re-solve the *whole* remaining day
(warm re-optimisation, not a local patch — a full re-solve of the suffix finds
globally better recoveries than nudging one route), and diff the result.

Events
------
* ``nurse_sick``   params ``{'nurse_id'}``  -> that nurse takes no new visits
  after ``at_min`` (their completed work stays); the rest is re-assigned.
* ``urgent_visit`` params ``{'patient': {...}}`` -> inject a new high-priority
  patient and route it in.
* ``traffic``      params ``{'factor': 1.5[, 'center', 'radius']}`` -> scale the
  travel matrix (whole city, or a disc around ``center``) and re-solve.
"""
from __future__ import annotations

import copy
from typing import List, Tuple

from . import kpi, solver, synth


def _fmt(minute) -> str:
    if minute is None:
        return "--:--"
    minute = int(minute)
    return f"{minute // 60:02d}:{minute % 60:02d}"


def _nurse_name(scenario: dict, nid: str) -> str:
    for nu in scenario["nurses"]:
        if nu["id"] == nid:
            return nu["name"]
    return nid


def _locked_from_plan(plan: dict, at_min: int) -> dict:
    """Lock visits started before ``at_min`` plus each nurse's en-route visit."""
    locked = {}
    for nid, visits in plan.get("routes", {}).items():
        entries = []
        ordered = sorted(visits, key=lambda v: v["start_min"])
        en_route_taken = False
        for v in ordered:
            if v["start_min"] <= at_min:
                entries.append({
                    "patient_id": v["patient_id"],
                    "start_min": v["start_min"],
                    "end_min": v["end_min"],
                    "fix_time": True,
                })
            elif not en_route_taken:
                # the visit the nurse is currently driving to: pin the nurse,
                # let the time float (traffic may delay it).
                entries.append({
                    "patient_id": v["patient_id"],
                    "start_min": v["start_min"],
                    "end_min": v["end_min"],
                    "fix_time": False,
                })
                en_route_taken = True
        if entries:
            locked[nid] = entries
    return locked


def _assignment(plan: dict) -> dict:
    """patient_id -> set of nurse_ids serving it in ``plan``."""
    out = {}
    for nid, visits in plan.get("routes", {}).items():
        for v in visits:
            out.setdefault(v["patient_id"], set()).add(nid)
    return out


def apply(scenario: dict, plan: dict, event: dict, on_stage=None) -> Tuple[dict, List[str]]:
    """``on_stage`` (optional) is forwarded to ``solver.solve()`` -- see its
    docstring. Purely additive: existing callers that don't pass it are
    unaffected."""
    at_min = int(event.get("at_min", 0))
    etype = event.get("type")
    params = event.get("params", {}) or {}

    new_scen = copy.deepcopy(scenario)
    locked = _locked_from_plan(plan, at_min)
    constraints = event.get("constraints")  # optional carry-through
    diff: List[str] = []

    if etype == "nurse_sick":
        nid = params.get("nurse_id")
        # the sick nurse keeps only visits already completed by at_min
        if nid in locked:
            locked[nid] = [e for e in locked[nid] if e.get("fix_time")]
            if not locked[nid]:
                del locked[nid]
        new_scen.setdefault("meta", {}).setdefault("unavailable_after", {})[nid] = at_min
        diff.append(
            f"{_nurse_name(scenario, nid)} ({nid}) called in sick at {_fmt(at_min)}; "
            f"re-solving the rest of the day."
        )

    elif etype == "urgent_visit":
        p = dict(params.get("patient") or {})
        pid = p.get("id") or f"URG{len(new_scen['patients']) + 1}"
        p.setdefault("id", pid)
        p.setdefault("name", f"Urgent {pid}")
        p.setdefault("care_type", "personal_care")
        p.setdefault("duration_min", synth.CARE_TYPES.get(p["care_type"], {"duration": 30})["duration"])
        p.setdefault("required_skills", list(synth.CARE_TYPES.get(p["care_type"], {"skills": []})["skills"]))
        p.setdefault("base_window", [max(at_min, synth.DAY_START), synth.DAY_END])
        p.setdefault("history_nurse_id", None)
        p.setdefault("flags", ["urgent"])
        x = float(p.get("x_km", synth.DEPOT[0]))
        y = float(p.get("y_km", synth.DEPOT[1]))
        p["x_km"], p["y_km"] = x, y

        # extend the travel matrix with the new location (append row + column)
        row = synth.travel_row(new_scen, x, y)  # to depot + existing patients
        m = new_scen["travel_min"]
        for i, r in enumerate(m):
            r.append(row[i])
        new_row = row + [0]
        m.append(new_row)
        new_scen["patients"].append(p)

        # make the urgent visit high priority so it is served
        constraints = list(constraints or []) + [{
            "kind": "priority",
            "params": {"patient_id": pid, "level": 5},
            "confidence": 1.0, "quote": "urgent visit", "source": "rules",
        }]
        diff.append(
            f"Urgent visit {pid} added at {_fmt(at_min)} "
            f"(window {_fmt(p['base_window'][0])}-{_fmt(p['base_window'][1])})."
        )

    elif etype == "traffic":
        factor = float(params.get("factor", 1.5))
        center = params.get("center")
        radius = params.get("radius")
        m = new_scen["travel_min"]
        locs = [tuple(new_scen["meta"].get("depot", [6.0, 6.0]))] + \
            [(p["x_km"], p["y_km"]) for p in new_scen["patients"]]
        for i in range(len(m)):
            for j in range(len(m)):
                if i == j:
                    continue
                hit = True
                if center is not None and radius is not None:
                    hit = (synth.distance(locs[i], center) <= radius or
                           synth.distance(locs[j], center) <= radius)
                if hit:
                    m[i][j] = int(round(m[i][j] * factor))
        scope = "citywide" if center is None else f"around {tuple(center)}"
        diff.append(f"Traffic x{factor:g} ({scope}) from {_fmt(at_min)}; re-routing.")
    else:
        diff.append(f"Unknown event '{etype}'; re-solving unchanged.")

    time_limit = int(event.get("time_limit_s", 12))
    new_plan = solver.solve(new_scen, constraints, time_limit_s=time_limit, locked=locked, on_stage=on_stage)

    # Work already performed before the disruption is ground truth, not a solver
    # decision: guarantee every completed visit stays served under the same
    # nurse and is never reported unserved/dropped (belt-and-suspenders on top
    # of the solver's locking — see solver ``sick_vehicles``).
    _pin_completed(new_plan, plan, at_min)

    diff.extend(_diff_plans(scenario, new_scen, plan, new_plan, constraints))
    return new_plan, diff


def _pin_completed(new_plan: dict, old_plan: dict, at_min: int) -> None:
    """Re-assert completed work in ``new_plan``.

    Every visit that had already started (``start_min <= at_min``) in the
    pre-disruption plan is a fact on the ground; it must appear in the re-solved
    plan under the same nurse at the same time and must not sit in ``dropped``.
    In the normal case the solver already reproduces these (they are locked), so
    this is a no-op; it only heals a degenerate re-solve that failed to place a
    completed visit, keeping KPIs/diff honest ('unserved' never counts finished
    work).
    """
    routes = new_plan.setdefault("routes", {})
    for nid, visits in old_plan.get("routes", {}).items():
        route = routes.setdefault(nid, [])
        present = {v["patient_id"] for v in route}
        for v in visits:
            if v["start_min"] <= at_min and v["patient_id"] not in present:
                route.append(dict(v))
        route.sort(key=lambda v: v["start_min"])
    served = {v["patient_id"] for vs in routes.values() for v in vs}
    new_plan["dropped"] = [pid for pid in new_plan.get("dropped", []) if pid not in served]


def _diff_plans(old_scen, new_scen, old_plan, new_plan, constraints) -> List[str]:
    lines: List[str] = []
    old_a = _assignment(old_plan)
    new_a = _assignment(new_plan)
    old_ids = {p["id"] for p in old_scen["patients"]}

    all_pids = set(old_a) | set(new_a) | {p["id"] for p in new_scen["patients"]}
    for pid in sorted(all_pids):
        old_n = old_a.get(pid)
        new_n = new_a.get(pid)
        if pid not in old_ids and new_n:
            lines.append(f"  + {pid} served by {_names(new_scen, new_n)} (new visit).")
        elif old_n and not new_n:
            lines.append(f"  - {pid} dropped (was {_names(old_scen, old_n)}).")
        elif not old_n and new_n and pid in old_ids:
            lines.append(f"  + {pid} now served by {_names(new_scen, new_n)} (was dropped).")
        elif old_n and new_n and old_n != new_n:
            lines.append(
                f"  ~ {pid} moved {_names(old_scen, old_n)} -> {_names(new_scen, new_n)}."
            )

    kold = kpi.compare({"x": old_plan}, old_scen)["x"]
    knew = kpi.compare({"x": new_plan}, new_scen)["x"]
    lines.append(
        "  drive {:+d} min, overtime {:+d} min, dropped {:+d}, unserved {} -> {}".format(
            knew["drive_min"] - kold["drive_min"],
            knew["overtime_min"] - kold["overtime_min"],
            knew["unserved"] - kold["unserved"],
            kold["unserved"], knew["unserved"],
        )
    )
    return lines


def _names(scenario: dict, nurse_ids) -> str:
    return ", ".join(sorted(_nurse_name(scenario, n) for n in nurse_ids))

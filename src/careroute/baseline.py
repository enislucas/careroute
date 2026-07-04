"""Greedy "human dispatcher" benchmark.

Each nurse, in turn, starts at the depot and repeatedly drives to the nearest
still-unserved patient they can feasibly reach and serve within its hard base
window and their shift.  This mirrors how a dispatcher fills a route by hand:
locally sensible, globally suboptimal.  Two-person visits (which need two nurses
at once) are beyond a sequential greedy pass and are left unserved, exactly the
kind of visit a manual planner defers.
"""
from __future__ import annotations

import time
from typing import List, Optional

from . import kpi


def solve(scenario: dict, constraints: Optional[List[dict]] = None) -> dict:
    start_wall = time.time()
    patients = scenario["patients"]
    nurses = scenario["nurses"]
    travel = scenario["travel_min"]
    meta = scenario.get("meta", {})
    max_ot = meta.get("overtime", {}).get("max_min", 120)

    norm = kpi.normalize_constraints(scenario, constraints)
    pm = {p["id"]: p for p in patients}
    pidx = {p["id"]: i + 1 for i, p in enumerate(patients)}

    unserved = set(pm.keys())
    routes = {nu["id"]: [] for nu in nurses}

    for nu in nurses:
        nid = nu["id"]
        skills = set(nu["skills"])
        hard_end = nu["shift_end_min"] + max_ot
        t = nu["shift_start_min"]      # time free at current location
        loc = 0                        # depot

        while True:
            best = None
            best_travel = None
            for pid in unserved:
                if pid in norm.two_person:
                    continue
                p = pm[pid]
                req = set(p.get("required_skills", [])) | norm.extra_skills.get(pid, set())
                if not req.issubset(skills):
                    continue
                bind = norm.bind_nurse.get(pid)
                if bind is not None and bind != nid:
                    continue
                tt = travel[loc][pidx[pid]]
                arrival = t + tt
                lo, hi = p["base_window"]
                svc_start = max(arrival, lo)
                if svc_start > hi:
                    continue
                if svc_start + p["duration_min"] > hard_end:
                    continue
                # nearest-feasible; break ties by earliest window then priority
                key = (tt, hi, -norm.priority.get(pid, 0))
                if best_travel is None or key < best_travel:
                    best_travel = key
                    best = (pid, tt, arrival, svc_start)
            if best is None:
                break
            pid, tt, arrival, svc_start = best
            p = pm[pid]
            end = svc_start + p["duration_min"]
            routes[nid].append({
                "patient_id": pid,
                "arrival_min": int(arrival),
                "start_min": int(svc_start),
                "end_min": int(end),
            })
            unserved.discard(pid)
            t = end
            loc = pidx[pid]

    dropped = [p["id"] for p in patients if p["id"] in unserved]
    plan = {
        "routes": routes,
        "dropped": dropped,
        "objective": 0.0,
        "stats": {
            "status": "GREEDY",
            "wall_time_s": round(time.time() - start_wall, 3),
            "served": len(patients) - len(dropped),
            "dropped": len(dropped),
        },
    }
    plan["objective"] = kpi.score_plan(scenario, plan, constraints)
    return plan

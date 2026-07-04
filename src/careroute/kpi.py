"""KPIs plus shared constraint-normalisation and plan-scoring helpers.

This module deliberately holds the constraint parser and the objective scorer
so that :mod:`careroute.solver` and :mod:`careroute.baseline` share a single
source of truth (and so ``baseline``/``kpi`` stay free of the OR-Tools import).

A *Plan* is::

    {'routes': {nurse_id: [{'patient_id','arrival_min','start_min','end_min'}]},
     'dropped': [...], 'objective': float, 'stats': {...}}
"""
from __future__ import annotations

from typing import Dict, List

# --- objective coefficients (shared by solver model + scorers) --------------
ALPHA = 1        # per minute of drive time
BETA = 8         # per minute of soft (AI) window violation
GAMMA = 8        # per visit assigned to a non-history nurse (~ worth an 8-min detour)
NPREF = 8        # per visit assigned against an AI nurse preference
DELTA = 4        # per minute of overtime beyond the regular shift end
DROP = 100_000   # per dropped visit (scaled up by priority level)


class Norm:
    """Parsed constraints keyed by patient id."""

    __slots__ = (
        "soft_windows", "extra_skills", "two_person",
        "bind_nurse", "pref_nurse", "priority",
    )

    def __init__(self):
        self.soft_windows: Dict[str, tuple] = {}   # pid -> (lo, hi, penalty)
        self.extra_skills: Dict[str, set] = {}     # pid -> {skill,...}
        self.two_person: set = set()               # {pid,...}
        self.bind_nurse: Dict[str, str] = {}       # pid -> nurse_id (hard)
        self.pref_nurse: Dict[str, str] = {}       # pid -> nurse_id (soft)
        self.priority: Dict[str, int] = {}         # pid -> level (>=1)


def _resolve_nurse(params: dict, name_to_id: Dict[str, str], ids: set):
    for key in ("nurse_id", "nurse", "nurse_name"):
        v = params.get(key)
        if v is None:
            continue
        if v in ids:
            return v
        got = name_to_id.get(str(v).strip().lower())
        if got:
            return got
    return None


def normalize_constraints(scenario: dict, constraints: List[dict] | None) -> Norm:
    """Turn the extractor's constraint list into per-patient lookup tables."""
    n = Norm()
    if not constraints:
        return n
    name_to_id = {nu["name"].strip().lower(): nu["id"] for nu in scenario["nurses"]}
    ids = {nu["id"] for nu in scenario["nurses"]}
    for c in constraints:
        kind = c.get("kind")
        params = c.get("params", {}) or {}
        pid = params.get("patient_id") or c.get("patient_id")
        if pid is None and kind != "same_nurse":
            continue
        if kind == "time_window":
            lo = params.get("start_min", params.get("lo"))
            hi = params.get("end_min", params.get("hi"))
            if lo is None and hi is None and "window" in params:
                lo, hi = params["window"]
            if lo is None:
                lo = 0
            if hi is None:
                hi = 1440
            pen = int(params.get("penalty", BETA))
            n.soft_windows[pid] = (int(lo), int(hi), pen)
        elif kind == "skill":
            sk = params.get("skill") or params.get("skills")
            if sk:
                s = {sk} if isinstance(sk, str) else set(sk)
                n.extra_skills.setdefault(pid, set()).update(s)
        elif kind == "two_person":
            if pid is not None:
                n.two_person.add(pid)
        elif kind == "same_nurse":
            nid = _resolve_nurse(params, name_to_id, ids)
            if pid is not None and nid is not None:
                n.bind_nurse[pid] = nid
        elif kind == "nurse_pref":
            nid = _resolve_nurse(params, name_to_id, ids)
            if pid is not None and nid is not None:
                n.pref_nurse[pid] = nid
        elif kind == "priority":
            level = params.get("level", params.get("weight", 1))
            try:
                n.priority[pid] = max(1, int(level))
            except (TypeError, ValueError):
                n.priority[pid] = 1
    return n


# --- indexing helpers -------------------------------------------------------
def _pidx(scenario: dict) -> Dict[str, int]:
    """patient id -> travel-matrix index (depot is 0, patients start at 1)."""
    return {p["id"]: i + 1 for i, p in enumerate(scenario["patients"])}


def _patient_map(scenario: dict) -> Dict[str, dict]:
    return {p["id"]: p for p in scenario["patients"]}


def _nurse_map(scenario: dict) -> Dict[str, dict]:
    return {nu["id"]: nu for nu in scenario["nurses"]}


def drive_min(scenario: dict, plan: dict) -> int:
    """Total windshield time (minutes), depot -> visits -> depot, all nurses."""
    travel = scenario["travel_min"]
    idx = _pidx(scenario)
    total = 0
    for visits in plan.get("routes", {}).values():
        prev = 0  # depot
        for v in visits:
            cur = idx.get(v["patient_id"], 0)
            total += travel[prev][cur]
            prev = cur
        if visits:
            total += travel[prev][0]  # return to depot
    return int(total)


def _served_pairs(plan: dict):
    """Yield (nurse_id, visit) for every served visit in the plan."""
    for nid, visits in plan.get("routes", {}).items():
        for v in visits:
            yield nid, v


def window_violations(scenario: dict, plan: dict) -> int:
    """Number of served visits whose start falls outside the hard base window."""
    pm = _patient_map(scenario)
    count = 0
    for _, v in _served_pairs(plan):
        p = pm.get(v["patient_id"])
        if not p:
            continue
        lo, hi = p["base_window"]
        if v["start_min"] < lo or v["start_min"] > hi:
            count += 1
    return count


def continuity(scenario: dict, plan: dict) -> float:
    """Fraction of served patients (that have a history nurse) seen by them."""
    pm = _patient_map(scenario)
    server: Dict[str, set] = {}
    for nid, v in _served_pairs(plan):
        server.setdefault(v["patient_id"], set()).add(nid)
    eligible = 0
    kept = 0
    for pid, nurses in server.items():
        p = pm.get(pid)
        if not p or not p.get("history_nurse_id"):
            continue
        eligible += 1
        if p["history_nurse_id"] in nurses:
            kept += 1
    return 1.0 if eligible == 0 else round(kept / eligible, 4)


def overtime_min(scenario: dict, plan: dict) -> int:
    """Sum over nurses of minutes worked past the regular shift end."""
    travel = scenario["travel_min"]
    idx = _pidx(scenario)
    nm = _nurse_map(scenario)
    total = 0
    for nid, visits in plan.get("routes", {}).items():
        if not visits:
            continue
        last = visits[-1]
        end = last["end_min"] + travel[idx.get(last["patient_id"], 0)][0]
        se = nm.get(nid, {}).get("shift_end_min", 1020)
        total += max(0, end - se)
    return int(total)


def unserved(scenario: dict, plan: dict) -> int:
    served = {v["patient_id"] for _, v in _served_pairs(plan)}
    return sum(1 for p in scenario["patients"] if p["id"] not in served)


def score_plan(scenario: dict, plan: dict, constraints: List[dict] | None = None) -> float:
    """Weighted objective for a plan (comparable across solver & baseline)."""
    norm = normalize_constraints(scenario, constraints)
    pm = _patient_map(scenario)
    nm = _nurse_map(scenario)

    cost = ALPHA * drive_min(scenario, plan)

    # soft AI windows
    for _, v in _served_pairs(plan):
        sw = norm.soft_windows.get(v["patient_id"])
        if sw:
            lo, hi, pen = sw
            viol = max(0, lo - v["start_min"]) + max(0, v["start_min"] - hi)
            cost += pen * viol

    # discontinuity: served by a non-history nurse
    server: Dict[str, set] = {}
    for nid, v in _served_pairs(plan):
        server.setdefault(v["patient_id"], set()).add(nid)
    for pid, nurses in server.items():
        p = pm.get(pid)
        if p and p.get("history_nurse_id") and p["history_nurse_id"] not in nurses:
            cost += GAMMA
        pref = norm.pref_nurse.get(pid)
        if pref and pref not in nurses:
            cost += NPREF

    cost += DELTA * overtime_min(scenario, plan)

    served = set(server.keys())
    for p in scenario["patients"]:
        if p["id"] not in served:
            level = norm.priority.get(p["id"], 0)
            cost += DROP * (1 + level)

    return float(cost)


# --- public KPI comparison --------------------------------------------------
def compare(plans: Dict[str, dict], scenario: dict) -> Dict[str, dict]:
    """Return per-plan KPIs: drive, window violations, continuity, overtime, unserved."""
    out = {}
    for name, plan in plans.items():
        out[name] = {
            "drive_min": drive_min(scenario, plan),
            "window_violations": window_violations(scenario, plan),
            "continuity": continuity(scenario, plan),
            "overtime_min": overtime_min(scenario, plan),
            "unserved": unserved(scenario, plan),
        }
    return out

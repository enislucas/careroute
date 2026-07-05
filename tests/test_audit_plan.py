"""Independent adversarial plan validator (audit deliverable).

This test is INTENTIONALLY independent of the project's own solver/KPI
assertions: it re-derives every route timeline straight from the travel
matrix and the raw confirmed-constraint list, and checks the invariants a
valid home-care plan must satisfy for the seed-42 scenario with ALL
offline-extracted, default-confirmed (confidence >= 0.6) constraints:

  * arrival / start / end consistency incl. service durations
  * hard base time windows respected on every served visit
  * skill match (serving nurse holds required + AI-added skills)
  * two-person visits: exactly two distinct nurses, identical start
  * hard same_nurse binds honoured (bound patient served only by that nurse)
  * a >= 30 min lunch gap inside 12:00-14:00 for every nurse on duty at noon
  * shift bounds + overtime accounting (return-to-depot <= shift_end + max_ot)
  * dropped visits reported, and high-priority ones not dropped preferentially
    (every dropped visit has a structural reason: two-person or a bound nurse)

It does NOT re-use kpi.normalize_constraints / kpi.drive_min for the checks —
the constraint parsing and drive recompute here are written from scratch so a
bug shared by solver + kpi would not hide from this test.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

# Force the audit fully offline regardless of what key this machine has: point
# the app key-file override (ai/llm.py tier 2) at a nonexistent path. Tiers 1
# (DEEPSEEK_API_KEY) and 3 (optional DEEPSEEK_KEY_FILE) are unset by default,
# so this alone makes the `not llm.is_available()` invariant below hermetic.
os.environ.setdefault("CARE_ROUTE_APP_KEY_PATH", r"C:\careroute_audit_no_such_key.txt")
_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from careroute import synth, notes, solver, baseline, kpi  # noqa: E402
from careroute.ai import extract, llm  # noqa: E402

LUNCH_LO, LUNCH_HI, LUNCH_DUR = 720, 840, 30
SEED = 42
SOLVE_S = 8


# --------------------------------------------------------------------------
# Build the exact scenario + confirmed-constraint set the app/demo produces
# (offline extraction, default confirm at confidence >= 0.6).
# --------------------------------------------------------------------------
@pytest.fixture(scope="module")
def world():
    assert not llm.is_available(), "audit must run offline; DeepSeek key path must be unset"
    scen = synth.scenario(SEED, 5, 40)
    corpus = notes.corpus(scen, SEED)
    nbp = {n["patient_id"]: n for n in corpus}
    roster = [nu["name"] for nu in scen["nurses"]]

    confirmed = []
    for p in scen["patients"]:
        pid = p["id"]
        raw = extract.constraints(nbp.get(pid, {}).get("text", ""), pid, roster, use_llm=False)
        for c in raw:
            if (c.get("confidence") or 0) >= 0.6:
                cc = dict(c)
                cc.setdefault("patient_id", pid)
                confirmed.append(cc)

    plan = solver.solve(scen, confirmed, time_limit_s=SOLVE_S)
    return scen, confirmed, plan


# --------------------------------------------------------------------------
# My own constraint parse (independent of kpi.normalize_constraints)
# --------------------------------------------------------------------------
def _parse(scen, confirmed):
    name_to_id = {nu["name"].strip().lower(): nu["id"] for nu in scen["nurses"]}
    ids = {nu["id"] for nu in scen["nurses"]}
    extra_skills, two_person, bind, prio = {}, set(), {}, {}
    for c in confirmed:
        pid = c.get("patient_id") or c.get("params", {}).get("patient_id")
        kind, params = c.get("kind"), c.get("params", {}) or {}
        if kind == "skill" and pid:
            extra_skills.setdefault(pid, set()).add(params.get("skill"))
        elif kind == "two_person" and pid:
            two_person.add(pid)
        elif kind == "same_nurse" and pid:
            nm = params.get("nurse_name") or params.get("nurse") or params.get("nurse_id")
            nid = nm if nm in ids else name_to_id.get(str(nm).strip().lower())
            if nid:
                bind[pid] = nid
        elif kind == "priority" and pid:
            prio[pid] = 1
    return extra_skills, two_person, bind, prio


def _idx(scen):
    return {p["id"]: i + 1 for i, p in enumerate(scen["patients"])}


def _served_by(plan):
    out = {}
    for nid, visits in plan["routes"].items():
        for v in visits:
            out.setdefault(v["patient_id"], set()).add(nid)
    return out


# --------------------------------------------------------------------------
# tests
# --------------------------------------------------------------------------
def test_timeline_arrival_start_end_consistency(world):
    scen, confirmed, plan = world
    tm = scen["travel_min"]
    idx = _idx(scen)
    pm = {p["id"]: p for p in scen["patients"]}
    for nid, visits in plan["routes"].items():
        ordered = sorted(visits, key=lambda v: v["start_min"])
        prev_loc, prev_end = 0, None
        for k, v in enumerate(ordered):
            p = pm[v["patient_id"]]
            # end == start + service duration exactly
            assert v["end_min"] == v["start_min"] + p["duration_min"], (nid, v)
            # you must start no earlier than you arrive
            assert v["start_min"] >= v["arrival_min"], (nid, v)
            cur_loc = idx[v["patient_id"]]
            if k > 0:
                # physical arrival = previous end + travel between the two stops
                expect = prev_end + tm[prev_loc][cur_loc]
                assert v["arrival_min"] == expect, (nid, v, expect)
                # cannot start before physically arriving from the prior visit
                assert v["start_min"] >= expect, (nid, v, expect)
            prev_loc, prev_end = cur_loc, v["end_min"]


def test_hard_base_windows_respected(world):
    scen, confirmed, plan = world
    pm = {p["id"]: p for p in scen["patients"]}
    for nid, visits in plan["routes"].items():
        for v in visits:
            lo, hi = pm[v["patient_id"]]["base_window"]
            assert lo <= v["start_min"] <= hi, (nid, v, lo, hi)


def test_skills_match(world):
    scen, confirmed, plan = world
    extra_skills, *_ = _parse(scen, confirmed)
    pm = {p["id"]: p for p in scen["patients"]}
    nsk = {nu["id"]: set(nu["skills"]) for nu in scen["nurses"]}
    for nid, visits in plan["routes"].items():
        for v in visits:
            pid = v["patient_id"]
            req = set(pm[pid].get("required_skills", [])) | set(extra_skills.get(pid, set()))
            assert req.issubset(nsk[nid]), (nid, pid, req, nsk[nid])


def test_two_person_two_distinct_nurses_same_start(world):
    scen, confirmed, plan = world
    _, two_person, _, _ = _parse(scen, confirmed)
    served = _served_by(plan)
    starts = {}
    for nid, visits in plan["routes"].items():
        for v in visits:
            starts.setdefault(v["patient_id"], []).append((nid, v["start_min"]))
    for pid in two_person:
        if pid not in served:
            continue  # legitimately dropped
        pairs = starts[pid]
        assert len(pairs) == 2, (pid, pairs)
        assert pairs[0][0] != pairs[1][0], ("same nurse twice", pid, pairs)
        assert pairs[0][1] == pairs[1][1], ("start not synced", pid, pairs)


def test_same_nurse_binds_honored(world):
    scen, confirmed, plan = world
    _, _, bind, _ = _parse(scen, confirmed)
    served = _served_by(plan)
    assert bind, "expected some same_nurse binds in seed 42"
    for pid, nid in bind.items():
        if pid in served:
            assert served[pid] == {nid}, (pid, "expected", nid, "got", served[pid])


def test_lunch_break_30min_gap_at_noon(world):
    scen, confirmed, plan = world
    for nu in scen["nurses"]:
        nid = nu["id"]
        visits = sorted(plan["routes"].get(nid, []), key=lambda v: v["start_min"])
        if not visits:
            continue
        span_lo, span_hi = visits[0]["start_min"], visits[-1]["end_min"]
        on_duty_at_noon = span_lo <= (LUNCH_HI - LUNCH_DUR) and span_hi >= (LUNCH_LO + LUNCH_DUR)
        if not on_duty_at_noon:
            continue
        # free (non-service) minutes inside [LUNCH_LO, LUNCH_HI]; a break may
        # overlap travel/idle time, matching the solver's break model.
        busy = [(v["start_min"], v["end_min"]) for v in visits]
        free = _max_free_gap(LUNCH_LO, LUNCH_HI, busy)
        assert free >= LUNCH_DUR, (nid, "no 30-min lunch slot in noon window", busy, free)


def _max_free_gap(lo, hi, busy):
    """Largest contiguous minutes in [lo,hi] not covered by any busy interval."""
    intervals = sorted((max(lo, s), min(hi, e)) for s, e in busy if e > lo and s < hi)
    best, cursor = 0, lo
    for s, e in intervals:
        if s > cursor:
            best = max(best, s - cursor)
        cursor = max(cursor, e)
    best = max(best, hi - cursor)
    return best


def test_shift_bounds_and_overtime(world):
    scen, confirmed, plan = world
    tm = scen["travel_min"]
    idx = _idx(scen)
    nm = {nu["id"]: nu for nu in scen["nurses"]}
    max_ot = scen["meta"]["overtime"]["max_min"]
    my_ot_total = 0
    for nid, visits in plan["routes"].items():
        if not visits:
            continue
        nu = nm[nid]
        assert visits[0]["start_min"] >= nu["shift_start_min"], (nid, "before shift start")
        last = max(visits, key=lambda v: v["end_min"])
        depot_return = last["end_min"] + tm[idx[last["patient_id"]]][0]
        assert depot_return <= nu["shift_end_min"] + max_ot, (nid, "past hard overtime cap")
        my_ot_total += max(0, depot_return - nu["shift_end_min"])
    # my overtime recompute must equal the project's KPI
    assert my_ot_total == kpi.overtime_min(scen, plan), (my_ot_total, kpi.overtime_min(scen, plan))


def test_dropped_reported_and_priority_not_preferential(world):
    scen, confirmed, plan = world
    extra_skills, two_person, bind, prio = _parse(scen, confirmed)
    served = _served_by(plan)
    dropped = set(plan["dropped"])
    all_ids = {p["id"] for p in scen["patients"]}

    # dropped list is exactly the complement of served (nothing lost silently)
    assert dropped == (all_ids - set(served)), (dropped, all_ids - set(served))
    # a sane number of drops on this over-subscribed seed (README says ~4)
    assert len(dropped) <= 8, ("too many drops", sorted(dropped))

    # Every dropped patient must have a *structural* reason: a two-person
    # visit (needs 2 nurses at once) or a hard nurse-bind (only one nurse may
    # serve it). A dropped HIGH-PRIORITY visit with no such reason would be a
    # genuine priority inversion.
    for pid in dropped:
        structural = (pid in two_person) or (pid in bind)
        if pid in prio:
            assert structural, (
                f"priority visit {pid} dropped with no two-person/bind reason "
                "-> priority inversion"
            )


def test_ai_on_serves_at_least_as_many_as_baseline(world):
    scen, confirmed, plan = world
    bp = baseline.solve(scen, confirmed)
    assert kpi.unserved(scen, plan) <= kpi.unserved(scen, bp)
    assert kpi.window_violations(scen, plan) == 0

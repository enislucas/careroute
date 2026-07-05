"""VRPTW core built on OR-Tools ``RoutingModel``.

Models a day of home-care visits with:

* hard base time windows + soft AI-derived windows (penalised),
* skill matching (a visit is only allowed on nurses holding the required skills),
* two-person visits via node synchronisation (see the block comment below),
* continuity-of-care as a soft per-(visit, nurse) penalty vs ``history_nurse_id``,
* a 30-minute lunch break inside 12:00-14:00 per working nurse,
* a maximum shift with a soft overtime cost,
* drop-visit disjunctions so an over-constrained day never dies infeasible —
  it reports the dropped visits instead.

First solution: PATH_CHEAPEST_ARC.  Metaheuristic: GUIDED_LOCAL_SEARCH.

# ---------------------------------------------------------------------------
# TWO-PERSON SYNCHRONISATION TRICK
# ---------------------------------------------------------------------------
# A "two-person transfer" needs two nurses at the same address at the same time.
# OR-Tools routes a node with exactly one vehicle, so a single node cannot model
# "served by two nurses".  We therefore DUPLICATE the visit into two twin task
# nodes A and B that share the patient's location, duration and time window.
# Three constraints turn the twins into one synchronised two-person visit:
#   (1) ActiveVar(A) == ActiveVar(B)          -> both performed, or both dropped
#   (2) CumulVar_time(A) == CumulVar_time(B)  -> identical service start
#   (3) VehicleVar(A) != VehicleVar(B) when active -> two *different* nurses
# Constraint (3) is posted as  IsEqual(vehA, vehB) <= 1 - ActiveVar(A)  so that
# it relaxes cleanly when the pair is dropped (both vehicle vars become -1).
# ---------------------------------------------------------------------------
"""
from __future__ import annotations

import time
from typing import Dict, List, Optional

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from . import kpi

HORIZON = 1440       # minutes in a day (upper bound for the time dimension)
SLACK_MAX = 600      # max waiting inserted at a node (minutes)


def _build_tasks(scenario: dict, norm: kpi.Norm):
    """Return task list and per-node arrays.

    Each task is one routing node (node 0 is the depot).  Two-person patients
    expand into two twin tasks.
    """
    patients = scenario["patients"]
    tasks = []               # tasks[k-1] describes node k (k >= 1)
    twin_pairs = []          # (node_a, node_b)
    pid_to_nodes: Dict[str, List[int]] = {}

    def add_task(p, matrix_idx):
        node = len(tasks) + 1
        tasks.append({"pid": p["id"], "matrix_idx": matrix_idx, "patient": p})
        pid_to_nodes.setdefault(p["id"], []).append(node)
        return node

    for i, p in enumerate(patients):
        matrix_idx = i + 1
        if p["id"] in norm.two_person:
            a = add_task(p, matrix_idx)
            b = add_task(p, matrix_idx)
            twin_pairs.append((a, b))
        else:
            add_task(p, matrix_idx)

    n_nodes = len(tasks) + 1
    loc_of_node = [0] * n_nodes
    service_of_node = [0] * n_nodes
    for k, t in enumerate(tasks, start=1):
        loc_of_node[k] = t["matrix_idx"]
        service_of_node[k] = t["patient"]["duration_min"]
    return tasks, twin_pairs, pid_to_nodes, loc_of_node, service_of_node


def solve(scenario: dict, constraints: Optional[List[dict]] = None,
          time_limit_s: float = 15, locked: Optional[dict] = None,
          on_stage: Optional[callable] = None) -> dict:
    """Solve the day and return a Plan (never raises on infeasibility).

    ``locked`` (used by replan) maps ``nurse_id -> [entry, ...]`` where each
    entry is ``{'patient_id', 'start_min', 'end_min', 'fix_time'}``; a simple
    list of patient ids per nurse is also accepted.  Locked visits are pinned to
    that nurse (and, when ``fix_time``, to their original start time).

    ``on_stage`` (optional) is called with a short human-readable string at
    the two real milestones inside a solve attempt -- model construction
    done ("Building routing model...") and the OR-Tools search starting
    ("Searching routes (up to Ns)..."). It exists so a caller running this
    on a background thread (see ``app.py``'s async job runner) can surface
    genuine progress on a loading screen instead of a guessed/fake timer.
    Purely additive: ``None`` (the default) skips all of it, so every
    existing caller/signature is unaffected.

    Primary search: PATH_CHEAPEST_ARC + GUIDED_LOCAL_SEARCH (see module
    docstring). PATH_CHEAPEST_ARC's construction heuristic doesn't reason
    about the raw ``solver.Add`` side-constraints used for two-person
    synchronisation (it only understands dimensions/disjunctions/vehicle
    vars natively) — on some instances it can bail out to the trivial
    "drop everything" solution instead of the two-person pair alone, even
    though a solution serving nearly everyone exists. When that happens
    (every patient dropped, despite there being patients to serve) we
    retry once with PARALLEL_CHEAPEST_INSERTION, whose insertion-based
    construction does handle synchronised pairs, and keep whichever
    attempt actually served more visits. This costs nothing in the common
    case (only the pathological all-dropped outcome triggers the retry).
    """
    patients = scenario.get("patients", [])
    plan = _solve_once(
        scenario, constraints, time_limit_s, locked,
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC,
        on_stage,
    )
    if patients and len(plan.get("dropped") or []) == len(patients):
        fallback = _solve_once(
            scenario, constraints, time_limit_s, locked,
            routing_enums_pb2.FirstSolutionStrategy.PARALLEL_CHEAPEST_INSERTION,
            on_stage,
        )
        if len(fallback.get("dropped") or []) < len(plan.get("dropped") or []):
            plan = fallback
    return plan


def _solve_once(scenario: dict, constraints: Optional[List[dict]], time_limit_s: float,
                 locked: Optional[dict], first_solution_strategy,
                 on_stage: Optional[callable] = None) -> dict:
    """One solve attempt with a given first-solution strategy. See ``solve()``."""
    start_wall = time.time()
    patients = scenario["patients"]
    nurses = scenario["nurses"]
    travel = scenario["travel_min"]
    meta = scenario.get("meta", {})
    max_ot = meta.get("overtime", {}).get("max_min", 120)
    lunch = meta.get("lunch", {"window": [720, 840], "duration": 30})
    unavailable = meta.get("unavailable_after", {}) or {}

    norm = kpi.normalize_constraints(scenario, constraints)
    nurse_ids = [nu["id"] for nu in nurses]
    nid_to_v = {nid: v for v, nid in enumerate(nurse_ids)}
    V = len(nurses)

    # Nurses marked unavailable_after (e.g. called in sick during a replan):
    # "sick at T" means they start NO NEW visit after T. We enforce that by
    # forbidding these vehicles for every *unlocked* node below; their already
    # completed visits stay pinned via ``locked``. We deliberately do NOT clamp
    # the route-end cumul to the cutoff, because the end cumul is the
    # depot-RETURN time after the last completed visit, and clamping it would
    # make finished work infeasible and silently drop it (audit MAJOR).
    sick_vehicles = {nid_to_v[nid] for nid in unavailable if nid in nid_to_v}

    tasks, twin_pairs, pid_to_nodes, loc_of_node, service_of_node = _build_tasks(scenario, norm)
    n_nodes = len(tasks) + 1

    # ---- locked bookkeeping ------------------------------------------------
    locked_map: Dict[str, dict] = {}   # pid -> {'v', 'start_min', 'fix_time'}
    if locked:
        for nid, entries in locked.items():
            v = nid_to_v.get(nid)
            if v is None:
                continue
            for e in entries:
                if isinstance(e, str):
                    e = {"patient_id": e, "fix_time": False}
                pid = e.get("patient_id")
                if pid is None:
                    continue
                locked_map[pid] = {
                    "v": v,
                    "start_min": e.get("start_min"),
                    "fix_time": bool(e.get("fix_time", True)) and e.get("start_min") is not None,
                }

    if n_nodes == 1:  # no patients
        return _empty_plan(scenario, constraints, nurse_ids, start_wall)

    if on_stage:
        on_stage("Building routing model...")

    manager = pywrapcp.RoutingIndexManager(n_nodes, V, 0)
    routing = pywrapcp.RoutingModel(manager)
    solver = routing.solver()

    # ---- per-(node, vehicle) soft preference penalties ---------------------
    # continuity (history nurse) + AI nurse preference, folded into arc cost.
    pen_node_vehicle: Dict[int, Dict[int, int]] = {}
    for k, t in enumerate(tasks, start=1):
        p = t["patient"]
        pid = p["id"]
        hist_v = nid_to_v.get(p.get("history_nurse_id"))
        pref_v = nid_to_v.get(norm.pref_nurse.get(pid))
        pv = {}
        for v in range(V):
            pen = 0
            if hist_v is not None and v != hist_v:
                pen += kpi.GAMMA
            if pref_v is not None and v != pref_v:
                pen += kpi.NPREF
            if pen:
                pv[v] = pen
        if pv:
            pen_node_vehicle[k] = pv

    # ---- arc cost (travel + soft preference), one evaluator per vehicle -----
    def make_cost_cb(v):
        def cb(from_index, to_index):
            a = manager.IndexToNode(from_index)
            b = manager.IndexToNode(to_index)
            base = travel[loc_of_node[a]][loc_of_node[b]]
            return base + pen_node_vehicle.get(b, {}).get(v, 0)
        return cb

    for v in range(V):
        cb_idx = routing.RegisterTransitCallback(make_cost_cb(v))
        routing.SetArcCostEvaluatorOfVehicle(cb_idx, v)

    # ---- time dimension: transit = service(from) + travel(from, to) --------
    def time_cb(from_index, to_index):
        a = manager.IndexToNode(from_index)
        b = manager.IndexToNode(to_index)
        return service_of_node[a] + travel[loc_of_node[a]][loc_of_node[b]]

    time_idx = routing.RegisterTransitCallback(time_cb)
    routing.AddDimension(time_idx, SLACK_MAX, HORIZON, False, "Time")
    time_dim = routing.GetDimensionOrDie("Time")

    # ---- vehicle shifts + overtime -----------------------------------------
    for v, nu in enumerate(nurses):
        ss, se = nu["shift_start_min"], nu["shift_end_min"]
        start = routing.Start(v)
        end = routing.End(v)
        time_dim.CumulVar(start).SetRange(ss, se)
        # NB: no cutoff clamp for sick nurses here — see ``sick_vehicles`` above.
        # A sick nurse takes no new visits (enforced per-node), so their route
        # ends naturally right after their last completed visit + depot return,
        # well within ``se + max_ot``; clamping the END to the cutoff would drop
        # a completed visit whose return-to-depot arc lands past the cutoff.
        hard_end = se + max_ot
        time_dim.CumulVar(end).SetMax(hard_end)
        if se < hard_end:
            time_dim.SetCumulVarSoftUpperBound(end, se, kpi.DELTA)

    # ---- node windows, skills, soft windows, disjunctions ------------------
    for k, t in enumerate(tasks, start=1):
        p = t["patient"]
        pid = p["id"]
        index = manager.NodeToIndex(k)
        lo, hi = p["base_window"]
        time_dim.CumulVar(index).SetRange(int(lo), int(hi))

        sw = norm.soft_windows.get(pid)
        if sw:
            slo, shi, pen = sw
            if slo > lo:
                time_dim.SetCumulVarSoftLowerBound(index, slo, pen)
            if shi < hi:
                time_dim.SetCumulVarSoftUpperBound(index, shi, pen)

        # allowed vehicles: skill match, then hard same-nurse bind, then lock
        req = set(p.get("required_skills", [])) | norm.extra_skills.get(pid, set())
        allowed = [v for v, nu in enumerate(nurses) if req.issubset(set(nu["skills"]))]
        bind = norm.bind_nurse.get(pid)
        if bind is not None:
            bv = nid_to_v.get(bind)
            allowed = [v for v in allowed if v == bv]
        if pid in locked_map:
            allowed = [locked_map[pid]["v"]]
        elif sick_vehicles:
            # "sick at T" = no NEW service starts on that nurse after T. Every
            # unlocked node is a not-yet-started visit, so forbid the sick
            # vehicle(s) for all of them (completed visits are locked above).
            allowed = [v for v in allowed if v not in sick_vehicles]

        # Restrict the serving vehicle to ``allowed`` (or -1 = unperformed).
        # Member([-1]) forces a drop when nothing is eligible -> never crashes.
        # (SetAllowedVehiclesForIndex has a broken absl::Span binding in 9.15.)
        solver.Add(routing.VehicleVar(index).Member([-1] + allowed))

        if pid in locked_map:
            lk = locked_map[pid]
            if lk["fix_time"]:
                time_dim.CumulVar(index).SetRange(int(lk["start_min"]), int(lk["start_min"]))
            drop_pen = kpi.DROP * 200  # effectively mandatory
        else:
            level = norm.priority.get(pid, 0)
            drop_pen = kpi.DROP * (1 + level)
        routing.AddDisjunction([index], int(drop_pen))

    # ---- two-person synchronisation (see block comment at top) -------------
    for a, b in twin_pairs:
        ia = manager.NodeToIndex(a)
        ib = manager.NodeToIndex(b)
        active_a = routing.ActiveVar(ia)
        solver.Add(active_a == routing.ActiveVar(ib))
        solver.Add(time_dim.CumulVar(ia) == time_dim.CumulVar(ib))
        same_v = solver.IsEqualVar(routing.VehicleVar(ia), routing.VehicleVar(ib))
        solver.Add(same_v <= 1 - active_a)

    # ---- lunch breaks ------------------------------------------------------
    lw = lunch.get("window", [720, 840])
    ldur = int(lunch.get("duration", 30))
    node_visit_transit = [0] * routing.Size()
    for idx in range(routing.Size()):
        node_visit_transit[idx] = service_of_node[manager.IndexToNode(idx)]
    latest_start = lw[1] - ldur
    for v, nu in enumerate(nurses):
        if nu["id"] in unavailable:
            continue
        if nu["shift_start_min"] <= lw[0] and nu["shift_end_min"] >= lw[1]:
            brk = solver.FixedDurationIntervalVar(
                int(lw[0]), int(latest_start), ldur, False, f"lunch_{v}"
            )
            time_dim.SetBreakIntervalsOfVehicle([brk], v, node_visit_transit)

    # ---- search parameters -------------------------------------------------
    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = first_solution_strategy
    params.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    secs = max(1, int(round(time_limit_s)))
    params.time_limit.FromSeconds(secs)
    params.log_search = False

    if on_stage:
        on_stage(f"Searching routes (up to {secs}s)...")

    solution = routing.SolveWithParameters(params)

    if solution is None:
        return _empty_plan(scenario, constraints, nurse_ids, start_wall,
                           status=routing.status())

    # ---- extract plan ------------------------------------------------------
    routes: Dict[str, list] = {nid: [] for nid in nurse_ids}
    served_pids = set()
    for v in range(V):
        nid = nurse_ids[v]
        index = routing.Start(v)
        prev_node = manager.IndexToNode(index)
        prev_cumul = solution.Value(time_dim.CumulVar(index))
        index = solution.Value(routing.NextVar(index))
        while not routing.IsEnd(index):
            node = manager.IndexToNode(index)
            t = tasks[node - 1]
            start_min = solution.Value(time_dim.CumulVar(index))
            arrival = prev_cumul + service_of_node[prev_node] + \
                travel[loc_of_node[prev_node]][loc_of_node[node]]
            end_min = start_min + service_of_node[node]
            routes[nid].append({
                "patient_id": t["pid"],
                "arrival_min": int(min(arrival, start_min)),
                "start_min": int(start_min),
                "end_min": int(end_min),
            })
            served_pids.add(t["pid"])
            prev_node = node
            prev_cumul = start_min
            index = solution.Value(routing.NextVar(index))

    dropped = [p["id"] for p in patients if p["id"] not in served_pids]

    plan = {
        "routes": routes,
        "dropped": dropped,
        "objective": 0.0,
        "stats": {
            "status": _status_name(routing.status()),
            "solver_objective": int(solution.ObjectiveValue()),
            "wall_time_s": round(time.time() - start_wall, 3),
            "num_vehicles": V,
            "num_tasks": len(tasks),
            "served": len(served_pids),
            "dropped": len(dropped),
        },
    }
    plan["objective"] = kpi.score_plan(scenario, plan, constraints)
    return plan


def _empty_plan(scenario, constraints, nurse_ids, start_wall, status=None):
    plan = {
        "routes": {nid: [] for nid in nurse_ids},
        "dropped": [p["id"] for p in scenario["patients"]],
        "objective": 0.0,
        "stats": {
            "status": _status_name(status) if status is not None else "EMPTY",
            "solver_objective": None,
            "wall_time_s": round(time.time() - start_wall, 3),
            "num_vehicles": len(nurse_ids),
            "num_tasks": 0,
            "served": 0,
            "dropped": len(scenario["patients"]),
        },
    }
    plan["objective"] = kpi.score_plan(scenario, plan, constraints)
    return plan


def _status_name(status) -> str:
    names = {
        0: "NOT_SOLVED", 1: "SUCCESS", 2: "FAIL",
        3: "TIMEOUT", 4: "INVALID",
    }
    return names.get(status, str(status))

"""Synthetic mid-size city + home-care agency generator.

Everything here is deterministic given ``seed`` (Python's Mersenne Twister is
stable across platforms), so scenarios and KPIs reproduce exactly.

Travel-time model
-----------------
Patients live on a 12x12 km plane; the depot (agency office) sits at the
centre (6, 6).  Straight-line (Euclidean) distance is inflated by a road
factor of 1.35 to approximate street routing, then converted to minutes at a
nominal city speed.  The resulting ``travel_min`` matrix is *static* and
off-peak: index 0 is the depot, indices 1..n are the patients (patient i-1).

Rush hour (07-09h and 16-18h, x1.30) is a genuine, tested feature exposed via
:func:`rush_multiplier` / :func:`leg_travel`.  It is applied by the replan
``traffic`` disruption (which re-scales the matrix) and is available to the UI;
the core VRPTW optimises on the off-peak matrix to keep the time dimension a
single static transit (a documented modelling simplification).
"""
from __future__ import annotations

import json
import math
import os
import random
from typing import Dict, List

# --- fixed vocabulary -------------------------------------------------------
SKILLS = ["wound_care", "insulin", "lift_certified", "palliative"]
NAMES = ["Maria", "Elena", "Sofia", "Noah", "Ava", "Liam", "Mia", "Lucas"]

# care_type -> (duration_min, required_skills)
CARE_TYPES: Dict[str, Dict] = {
    "personal_care": {"duration": 30, "skills": []},
    "medication": {"duration": 15, "skills": []},
    "wound_care": {"duration": 40, "skills": ["wound_care"]},
    "insulin": {"duration": 20, "skills": ["insulin"]},
    "palliative": {"duration": 50, "skills": ["palliative"]},
    "lift_assist": {"duration": 35, "skills": ["lift_certified"]},
}
_CARE_WEIGHTS = [
    ("personal_care", 0.30),
    ("medication", 0.15),
    ("wound_care", 0.20),
    ("insulin", 0.15),
    ("palliative", 0.10),
    ("lift_assist", 0.10),
]

PLANE_KM = 12.0
DEPOT = (6.0, 6.0)
ROAD_FACTOR = 1.35
SPEED_KMH = 40.0
DAY_START = 480     # 08:00
DAY_END = 1020      # 17:00 (regular shift end)
RUSH_WINDOWS = [[420, 540], [960, 1080]]  # 07-09h, 16-18h
RUSH_FACTOR = 1.30
LUNCH_WINDOW = [720, 840]  # 12:00-14:00
LUNCH_DURATION = 30
MAX_OVERTIME = 120


# --- geometry / travel ------------------------------------------------------
def distance(a, b) -> float:
    """Euclidean distance in km between two (x, y) points."""
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _minutes(dist_km: float) -> int:
    return int(round(dist_km * ROAD_FACTOR / SPEED_KMH * 60.0))


def build_travel_matrix(locations: List) -> List[List[int]]:
    """Static off-peak travel matrix (minutes) for a list of (x, y) points.

    ``locations[0]`` is the depot; the matrix is symmetric with a zero diagonal.
    """
    n = len(locations)
    m = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1, n):
            t = _minutes(distance(locations[i], locations[j]))
            m[i][j] = t
            m[j][i] = t
    return m


def rush_multiplier(minute: int, scenario: dict | None = None) -> float:
    """Congestion multiplier for a departure at ``minute`` (minutes past 00:00)."""
    windows = RUSH_WINDOWS
    factor = RUSH_FACTOR
    if scenario is not None:
        rush = scenario.get("meta", {}).get("rush")
        if rush:
            windows = rush.get("windows", windows)
            factor = rush.get("factor", factor)
    for lo, hi in windows:
        if lo <= minute < hi:
            return factor
    return 1.0


def leg_travel(scenario: dict, i: int, j: int, depart_min: int) -> int:
    """Rush-hour-aware travel minutes between matrix nodes ``i`` and ``j``."""
    base = scenario["travel_min"][i][j]
    return int(round(base * rush_multiplier(depart_min, scenario)))


def travel_row(scenario: dict, x_km: float, y_km: float) -> List[int]:
    """Off-peak travel minutes from a new (x, y) point to every existing node.

    Order matches ``travel_min`` rows: depot first, then each patient.  Used by
    :mod:`careroute.replan` when an urgent visit is injected.
    """
    locs = [DEPOT] + [(p["x_km"], p["y_km"]) for p in scenario["patients"]]
    return [_minutes(distance((x_km, y_km), loc)) for loc in locs]


# --- scenario construction --------------------------------------------------
def _make_nurses(n: int) -> List[dict]:
    nurses = []
    for i in range(n):
        # 3 skills each (multi-skilled agency): keeps every skill well-covered
        # so even a greedy dispatcher can staff every visit.
        skills = sorted({SKILLS[i % 4], SKILLS[(i + 1) % 4], SKILLS[(i + 2) % 4]})
        nurses.append(
            {
                "id": f"N{i + 1}",
                "name": NAMES[i % len(NAMES)],
                "skills": skills,
                "shift_start_min": DAY_START,
                "shift_end_min": DAY_END,
            }
        )
    return nurses


def _weighted_care(rng: random.Random) -> str:
    r = rng.random()
    acc = 0.0
    for name, w in _CARE_WEIGHTS:
        acc += w
        if r <= acc:
            return name
    return _CARE_WEIGHTS[-1][0]


def scenario(seed: int = 42, n_nurses: int = 5, n_patients: int = 40) -> dict:
    """Build a deterministic city + agency scenario (see module docstring)."""
    rng = random.Random(seed)
    nurses = _make_nurses(n_nurses)

    # who can cover each skill (for feasible history assignment)
    skill_holders = {s: [nu["id"] for nu in nurses if s in nu["skills"]] for s in SKILLS}
    all_ids = [nu["id"] for nu in nurses]

    patients = []
    locations = [DEPOT]
    for i in range(n_patients):
        care = _weighted_care(rng)
        info = CARE_TYPES[care]
        duration = info["duration"]
        req = list(info["skills"])

        x = round(rng.uniform(0.0, PLANE_KM), 3)
        y = round(rng.uniform(0.0, PLANE_KM), 3)
        locations.append((x, y))

        # base time window: wide enough that a competent plan serves everyone.
        width = rng.randint(180, 360)
        latest_start = DAY_END - width
        if latest_start < DAY_START:
            latest_start = DAY_START
        s = rng.randint(DAY_START, latest_start)
        e = min(DAY_END, s + width)
        base_window = [s, e]

        # continuity: give ~75% a previously-seen nurse who has the needed skill
        if req:
            holders = skill_holders.get(req[0], [])
        else:
            holders = all_ids
        history = None
        if holders and rng.random() < 0.75:
            history = rng.choice(holders)

        flags = []
        rf = rng.random()
        if rf < 0.10:
            flags.append("two_person_candidate")
        elif rf < 0.20:
            flags.append("nurse_lock_candidate")
        if base_window[1] <= 720:
            flags.append("am_only")
        if rng.random() < 0.12:
            flags.append("female_pref_candidate")

        patients.append(
            {
                "id": f"P{i + 1:02d}",
                "name": f"Patient {i + 1:02d}",
                "x_km": x,
                "y_km": y,
                "care_type": care,
                "duration_min": duration,
                "base_window": base_window,
                "history_nurse_id": history,
                "required_skills": req,
                "flags": flags,
            }
        )

    travel = build_travel_matrix(locations)

    return {
        "nurses": nurses,
        "patients": patients,
        "travel_min": travel,
        "meta": {
            "seed": seed,
            "n_nurses": n_nurses,
            "n_patients": n_patients,
            "depot": list(DEPOT),
            "plane_km": PLANE_KM,
            "road_factor": ROAD_FACTOR,
            "speed_kmh": SPEED_KMH,
            "rush": {"windows": [list(w) for w in RUSH_WINDOWS], "factor": RUSH_FACTOR},
            "lunch": {"window": list(LUNCH_WINDOW), "duration": LUNCH_DURATION},
            "overtime": {"max_min": MAX_OVERTIME},
        },
    }


# --- persistence ------------------------------------------------------------
def save(scenario: dict, path: str = "data/scenario.json") -> str:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(scenario, fh, indent=2, sort_keys=True)
    return path


def load(path: str = "data/scenario.json") -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)

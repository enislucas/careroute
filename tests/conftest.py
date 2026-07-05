"""Shared pytest fixtures for the CareRoute UI smoke tests.

This project uses a ``src/`` layout with no installed package yet (other
agents are landing the packaging + contract modules concurrently), so we
put ``src`` on ``sys.path`` here rather than depending on an editable
install existing at test time.

The UI smoke tests are written against **stub** contract modules
(``synth``, ``notes``, ``ai.extract``, ``solver``, ``baseline``, ``replan``,
``kpi``) rather than the real, independently-developed implementations —
see ``build_stub_modules()`` below. That keeps this test suite green
regardless of the state of those modules, per the project's parallel-build
setup; the real modules get their own test suites elsewhere.
"""

from __future__ import annotations

import copy
import sys
import types
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# ---------------------------------------------------------------------------
# Stub contract modules.
#
# Deliberately kept in this file (rather than a separate tests/_stub_x.py)
# so this test suite needs no `tests/__init__.py` / package conventions that
# could interact with how other agents' test files in this same directory
# get collected.
# ---------------------------------------------------------------------------

_FIXTURE_NURSES = [
    {"id": "n1", "name": "Nurse Alice", "skills": ["wound_care", "insulin"], "shift_start_min": 420, "shift_end_min": 960},
    {"id": "n2", "name": "Nurse Bob", "skills": ["lift_certified"], "shift_start_min": 480, "shift_end_min": 1020},
]

_FIXTURE_PATIENTS = [
    {
        "id": "p1", "name": "Jean Dupont", "x_km": 2.0, "y_km": 3.0, "care_type": "insulin",
        "duration_min": 20, "base_window": [480, 510], "history_nurse_id": "n1",
        "required_skills": ["insulin"], "flags": [],
    },
    {
        "id": "p2", "name": "Marie Curie", "x_km": 5.0, "y_km": 1.0, "care_type": "wound_care",
        "duration_min": 30, "base_window": [540, 720], "history_nurse_id": "n1",
        "required_skills": ["wound_care"], "flags": ["dog_aggressive"],
    },
    {
        "id": "p3", "name": "Ana Silva", "x_km": 8.0, "y_km": 6.0, "care_type": "lift_transfer",
        "duration_min": 40, "base_window": [600, 780], "history_nurse_id": "n2",
        "required_skills": ["lift_certified"], "flags": [],
    },
]

_FIXTURE_NOTES = {
    "p1": "Insulin MUST be 8:00am +/-30min, groggy before noon.",
    "p2": "Dog aggressive, only Maria handles. Two-person transfer needed.",
    "p3": "Prefers a lift-certified nurse, key at neighbor after 17h.",
}


def _fixture_scenario(seed=42, n_nurses=5, n_patients=40):
    nurses = _FIXTURE_NURSES[: max(1, min(n_nurses, len(_FIXTURE_NURSES)))]
    patients = _FIXTURE_PATIENTS[: max(1, min(n_patients, len(_FIXTURE_PATIENTS)))]
    size = 1 + len(patients)
    travel_min = [[float(abs(i - j) * 7 + 3) for j in range(size)] for i in range(size)]
    return {"nurses": nurses, "patients": patients, "travel_min": travel_min}


def build_stub_modules() -> dict:
    """Fresh stub module objects for synth/notes/ai.extract/solver/baseline/
    replan/kpi, matching the fixed contract signatures in SPEC.md."""

    synth_mod = types.ModuleType("careroute.synth")

    def synth_scenario(seed=42, n_nurses=5, n_patients=40):
        return _fixture_scenario(seed, n_nurses, n_patients)

    def synth_save(scenario, path="data/scenario.json"):
        import json

        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(scenario))

    def synth_load(path="data/scenario.json"):
        import json

        return json.loads(Path(path).read_text())

    synth_mod.scenario = synth_scenario
    synth_mod.save = synth_save
    synth_mod.load = synth_load

    notes_mod = types.ModuleType("careroute.notes")

    def notes_corpus(scenario, seed=42):
        return [
            {"patient_id": p["id"], "text": _FIXTURE_NOTES.get(p["id"], "Routine visit."), "truth": []}
            for p in scenario["patients"]
        ]

    notes_mod.corpus = notes_corpus

    ai_pkg = types.ModuleType("careroute.ai")
    extract_mod = types.ModuleType("careroute.ai.extract")

    def extract_constraints(note_text, patient_id, roster):
        if patient_id == "p1":
            return [
                {
                    "kind": "time_window",
                    "params": {"patient_id": "p1", "window": [480, 510]},
                    "confidence": 0.92,
                    "quote": "Insulin MUST be 8:00am +/-30min",
                    "source": "ai",
                }
            ]
        if patient_id == "p2":
            return [
                {
                    "kind": "same_nurse",
                    "params": {"patient_id": "p2", "nurse_id": "n1"},
                    "confidence": 0.88,
                    "quote": "only Maria handles",
                    "source": "ai",
                },
                {
                    "kind": "two_person",
                    "params": {"patient_id": "p2"},
                    "confidence": 0.81,
                    "quote": "Two-person transfer needed",
                    "source": "rules",
                },
            ]
        return []

    extract_mod.constraints = extract_constraints

    solver_mod = types.ModuleType("careroute.solver")

    def solver_solve(scenario, constraints, time_limit_s=15, locked=None, on_stage=None):
        if on_stage:
            on_stage("Building routing model...")
            on_stage(f"Searching routes (up to {int(time_limit_s)}s)...")
        patients = scenario["patients"]
        nurses = scenario["nurses"]
        routes = {n["id"]: [] for n in nurses}
        dropped = []
        cursor = {n["id"]: n["shift_start_min"] for n in nurses}
        # AI ON (constraints present) serves everyone; AI OFF drops the
        # first patient, standing in for "insulin visit lands at 10:40".
        serve_all = bool(constraints)
        for i, p in enumerate(patients):
            if not serve_all and i == 0:
                dropped.append({"patient_id": p["id"], "reason": "window_missed"})
                continue
            nid = nurses[i % len(nurses)]["id"]
            start = cursor[nid]
            end = start + p["duration_min"]
            routes[nid].append({"patient_id": p["id"], "arrival_min": start, "start_min": start, "end_min": end})
            cursor[nid] = end + 5
        return {
            "routes": routes,
            "dropped": dropped,
            "objective": 100.0 - 5 * len(constraints),
            "stats": {"solver": "fake"},
        }

    solver_mod.solve = solver_solve

    baseline_mod = types.ModuleType("careroute.baseline")

    def baseline_solve(scenario, constraints):
        patients = scenario["patients"]
        nurses = scenario["nurses"]
        routes = {n["id"]: [] for n in nurses}
        nid = nurses[0]["id"]
        t = nurses[0]["shift_start_min"]
        for p in patients:
            start = t
            end = start + p["duration_min"]
            routes[nid].append({"patient_id": p["id"], "arrival_min": start, "start_min": start, "end_min": end})
            t = end + 15
        return {"routes": routes, "dropped": [], "objective": 150.0, "stats": {"solver": "greedy"}}

    baseline_mod.solve = baseline_solve

    replan_mod = types.ModuleType("careroute.replan")

    def replan_apply(scenario, plan, event, on_stage=None):
        if on_stage:
            on_stage("Re-solving the rest of the day...")
        new_plan = copy.deepcopy(plan)
        diff = [f"Applied {event['type']} at minute {event['at_min']} (stub replan)."]
        if event["type"] == "nurse_sick":
            nid = event["params"].get("nurse_id")
            moved = new_plan["routes"].pop(nid, [])
            if moved and new_plan["routes"]:
                other = next(iter(new_plan["routes"]))
                new_plan["routes"][other].extend(moved)
                diff.append(f"Reassigned {len(moved)} visit(s) from {nid} to {other}.")
            new_plan["routes"].setdefault(nid, [])
        elif event["type"] == "urgent_visit":
            diff.append(f"Inserted urgent visit {event['params'].get('name')!r}.")
        elif event["type"] == "traffic":
            diff.append(f"Applied traffic factor {event['params'].get('factor')}.")
        return new_plan, diff

    replan_mod.apply = replan_apply

    kpi_mod = types.ModuleType("careroute.kpi")

    def kpi_compare(plans, scenario):
        out = {}
        for name, plan in plans.items():
            routes = plan.get("routes", {}) or {}
            n_stops = sum(len(v) for v in routes.values())
            dropped_n = len(plan.get("dropped") or [])
            out[name] = {
                "drive_min": float(n_stops * 12),
                "window_violations": dropped_n,
                "continuity": 1.0 if dropped_n == 0 else 0.5,
                "overtime_min": 0.0,
                "unserved": dropped_n,
            }
        return out

    kpi_mod.compare = kpi_compare

    return {
        "careroute.synth": synth_mod,
        "careroute.notes": notes_mod,
        "careroute.ai": ai_pkg,
        "careroute.ai.extract": extract_mod,
        "careroute.solver": solver_mod,
        "careroute.baseline": baseline_mod,
        "careroute.replan": replan_mod,
        "careroute.kpi": kpi_mod,
    }


_PRISTINE_STATE = {
    "scenario": None,
    "notes": None,
    "notes_by_patient": {},
    "roster": [],
    "extracted": {},
    "ai_enabled": True,
    "plans": {},
    "kpis": {},
    "disruption": None,
    "_error": None,
}


@pytest.fixture(autouse=True)
def install_stub_contract_modules(monkeypatch):
    """Register fake synth/notes/ai.extract/solver/baseline/replan/kpi
    modules for the duration of one test. ``importlib.import_module``
    (used by careroute.app's lazy loaders) resolves a dotted name straight
    out of ``sys.modules`` if it is already present there, so this works
    without the real packages/files existing on disk."""
    for name, module in build_stub_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    yield


@pytest.fixture(autouse=True)
def reset_app_state():
    """careroute.app.STATE is a module-level dict (this is a single-process
    local demo app, not a multi-user service) — reset it before every test
    so tests don't leak scenario/toggle state into each other."""
    from careroute import app as app_module

    app_module.STATE.clear()
    app_module.STATE.update(copy.deepcopy(_PRISTINE_STATE))
    yield
    app_module.STATE.clear()
    app_module.STATE.update(copy.deepcopy(_PRISTINE_STATE))


@pytest.fixture
def fresh_client(tmp_path, monkeypatch):
    """A Flask test client wired to a scratch data/ dir, with NO demo data
    pre-seeded -- i.e. exactly what a genuinely first-ever visit sees. Use
    this (instead of ``client``) for anything that needs to exercise the
    first-run "Set up demo data" gate itself."""
    from careroute import app as app_module

    monkeypatch.setattr(app_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(app_module, "SCENARIO_PATH", tmp_path / "scenario.json")

    flask_app = app_module.create_app()
    flask_app.config.update(TESTING=True)
    with flask_app.test_client() as c:
        yield c


@pytest.fixture
def client(fresh_client):
    """A Flask test client wired to a scratch data/ dir, with demo data
    already set up -- i.e. what every visit after the very first one sees.
    This is what nearly every UI smoke test wants: the app's first-run gate
    (see ``app.guard()``) would otherwise intercept every page with the
    "Set up demo data" screen before any of them get to assert on real
    content, exactly like a fresh install would until someone clicks that
    button once."""
    from careroute import app as app_module

    app_module.ensure_state()
    yield fresh_client

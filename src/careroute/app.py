"""CareRoute Flask UI.

Wires together the contract modules (``synth``, ``notes``, ``ai.extract``,
``solver``, ``baseline``, ``replan``, ``kpi``) behind a small in-memory
demo state. Every contract module is imported *lazily* (inside a function,
by dotted name via :mod:`importlib`) so that:

* ``import careroute.app`` never fails just because a sibling module isn't
  written yet (other agents are landing those concurrently), and
* tests can swap in stub modules via ``sys.modules`` without the real
  implementations existing at all.

State model (single-process, in-memory — this is a local demo app, not a
multi-user service):

* ``STATE['scenario']``        — the synth.scenario() dict (persisted to
  ``data/scenario.json`` so a restart doesn't reshuffle the city).
* ``STATE['notes']``           — notes.corpus() output, keyed by patient id.
* ``STATE['extracted']``       — patient_id -> list of constraint dicts as
  returned by ai.extract.constraints(), each augmented with a local-only
  ``confirmed`` flag (the human-confirm step from the spec). When flattened
  for the solver (see ``flatten_confirmed_constraints()``), a top-level
  ``patient_id`` key is added (from the dict key it's stored under) since
  ``kpi.normalize_constraints()`` needs it and ``extract.constraints()``'s
  contract doesn't include it (each call is already scoped to one patient).
  The app never invents or rewrites anything *inside* ``params`` itself.
* ``STATE['ai_enabled']``      — the "AI constraints ON/OFF" toggle.
* ``STATE['plans']``           — cache of the three plans compared
  throughout the UI: ``careroute_ai``, ``careroute_no_ai``, ``baseline``.
* ``STATE['kpis']``            — kpi.compare() over those three plans.
* ``STATE['disruption']``      — the most recent replan.apply() result, if
  any, for the Disruptions page.
"""

from __future__ import annotations

import importlib
import threading
import traceback
from pathlib import Path
from typing import Callable, Optional

from flask import Flask, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import HTTPException

from careroute import jobs, svgmap

APP_ID = "careroute"

# --------------------------------------------------------------------------
# paths & constants
# --------------------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"
SCENARIO_PATH = DATA_DIR / "scenario.json"

DEFAULT_SEED = 42
DEFAULT_N_NURSES = 5
DEFAULT_N_PATIENTS = 40
SOLVE_TIME_LIMIT_S = 8  # snappy interactive re-solves; CLI/tests may pass more
REPLAN_TIME_LIMIT_S = 12  # matches replan.apply()'s own default time_limit_s;
                          # passed explicitly so the loading screen's "up to
                          # Ns" reassurance text can never drift from reality

KIND_LABELS = {
    "time_window": "Time window",
    "skill": "Required skill",
    "two_person": "Two-person visit",
    "same_nurse": "Same nurse required",
    "nurse_pref": "Nurse preference",
    "priority": "Priority",
}

# (state key, display label, unit, higher-is-better)
KPI_METRICS = [
    ("drive_min", "Drive time", "min", False),
    ("window_violations", "Window violations", "", False),
    ("continuity", "Continuity score", "", True),
    ("overtime_min", "Overtime", "min", False),
    ("unserved", "Unserved visits", "", False),
]

PLAN_LABELS = {
    "careroute_ai": "CareRoute (AI ON)",
    "careroute_no_ai": "CareRoute (AI OFF)",
    "baseline": "Dispatcher baseline",
}

_state_lock = threading.RLock()

STATE = {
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


# --------------------------------------------------------------------------
# lazy contract-module access
# --------------------------------------------------------------------------

def _lazy(modname: str):
    return importlib.import_module(modname)


def _synth():
    return _lazy("careroute.synth")


def _notes_mod():
    return _lazy("careroute.notes")


def _extract_mod():
    return _lazy("careroute.ai.extract")


def _solver_mod():
    return _lazy("careroute.solver")


def _baseline_mod():
    return _lazy("careroute.baseline")


def _replan_mod():
    return _lazy("careroute.replan")


def _kpi_mod():
    return _lazy("careroute.kpi")


# --------------------------------------------------------------------------
# state helpers
# --------------------------------------------------------------------------

def flatten_confirmed_constraints() -> list:
    """All confirmed constraints across all patients, as dicts shaped like
    ai.extract.constraints() returned them, with one addition: a top-level
    ``patient_id`` key.

    The fixed contract for ``ai.extract.constraints()`` returns constraints
    with no ``patient_id`` field (each call is already scoped to one
    patient) — but ``solver.solve()``/``kpi.normalize_constraints()`` need
    to know which patient a constraint in the merged, whole-scenario list
    belongs to, and look it up via ``params.get("patient_id") or
    c.get("patient_id")``. The app is the thing that called
    ``extract.constraints(text, patient_id, roster)`` per patient in the
    first place, so it is the one place that knows the association; we
    attach it here rather than inventing/rewriting anything inside
    ``params``. The app-local ``confirmed`` bookkeeping flag is stripped
    back out."""
    out = []
    for patient_id, entries in STATE["extracted"].items():
        for entry in entries:
            if entry.get("confirmed"):
                clean = {k: v for k, v in entry.items() if k != "confirmed"}
                clean.setdefault("patient_id", patient_id)
                out.append(clean)
    return out


def recompute_plans(time_limit_s: int = SOLVE_TIME_LIMIT_S, on_stage: Optional[Callable[[str], None]] = None) -> None:
    """Re-solve all three cached plans (AI-on / AI-off / baseline) and the
    KPI comparison over them.

    ``on_stage`` (optional) is forwarded into ``solver.solve()`` (see its
    docstring) so a background job (see ``jobs.py`` / ``_run_job`` below)
    can surface real solve milestones on a loading screen. The solves
    themselves run *without* holding ``_state_lock`` -- only the final
    STATE writes are locked -- so a concurrent page view can keep reading
    the previous (still-consistent) cached plans while a new solve is in
    flight, instead of blocking on this whole potentially 15s+ operation."""
    scenario = STATE["scenario"]
    if scenario is None:
        return
    solver = _solver_mod()
    baseline = _baseline_mod()
    kpi = _kpi_mod()
    confirmed = flatten_confirmed_constraints()

    plan_ai = solver.solve(scenario, confirmed, time_limit_s=time_limit_s, on_stage=on_stage)
    plan_no_ai = solver.solve(scenario, [], time_limit_s=time_limit_s, on_stage=on_stage)
    plan_baseline = baseline.solve(scenario, confirmed)

    if on_stage:
        on_stage("Computing KPIs vs baseline...")

    plans = {
        "careroute_ai": plan_ai,
        "careroute_no_ai": plan_no_ai,
        "baseline": plan_baseline,
    }
    kpis = kpi.compare(plans, scenario)
    with _state_lock:
        STATE["plans"] = plans
        STATE["kpis"] = kpis


def _load_scenario_state(force_regenerate: bool = False, seed: int = DEFAULT_SEED,
                          on_stage: Optional[Callable[[str], None]] = None) -> None:
    """The FAST half of :func:`ensure_state`: load (or generate) the scenario
    + notes into STATE without solving any plans. Sub-second; safe to call
    inline at the top of a request. Plan solving is the slow half and must go
    through :func:`recompute_plans` (jobbed by ``guard()`` outside TESTING)."""
    with _state_lock:
        if STATE["scenario"] is not None and not force_regenerate:
            return

        synth = _synth()
        notes_mod = _notes_mod()

        if on_stage:
            on_stage("Generating the seeded city and patients...")
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if force_regenerate or not SCENARIO_PATH.exists():
            scenario = synth.scenario(seed=seed, n_nurses=DEFAULT_N_NURSES, n_patients=DEFAULT_N_PATIENTS)
            synth.save(scenario, path=str(SCENARIO_PATH))
        else:
            scenario = synth.load(path=str(SCENARIO_PATH))

        if on_stage:
            on_stage("Writing synthetic care notes...")
        corpus = notes_mod.corpus(scenario, seed=seed)

        STATE["scenario"] = scenario
        STATE["notes"] = corpus
        STATE["notes_by_patient"] = {n["patient_id"]: n for n in corpus}
        # ai.extract.constraints()'s fixed contract takes nurse *names* (not
        # ids) so it can resolve mentions like "only Maria handles" back to
        # a roster entry (see ai/extract.py's docstring / notes.py, which
        # builds its own name-roster the same way when writing the notes).
        STATE["roster"] = [n["name"] for n in scenario.get("nurses", [])]
        STATE["extracted"] = {p["id"]: [] for p in scenario.get("patients", [])}
        STATE["ai_enabled"] = True
        STATE["disruption"] = None
        if force_regenerate:
            STATE["plans"] = {}
            STATE["kpis"] = {}


def ensure_state(force_regenerate: bool = False, seed: int = DEFAULT_SEED,
                  on_stage: Optional[Callable[[str], None]] = None) -> None:
    """Load (or generate) the scenario + notes and make sure plans exist.
    Idempotent and cheap once populated.

    NOTE: when plans are missing this call is EXPENSIVE (three route solves).
    Request handlers must not call it inline for a first paint — ``guard()``
    runs the slow half through the async job system instead. Job bodies and
    the demo/reset routes (already jobbed) keep calling this directly."""
    _load_scenario_state(force_regenerate=force_regenerate, seed=seed, on_stage=on_stage)
    if force_regenerate or not STATE["plans"]:
        recompute_plans(on_stage=on_stage)


def current_main_plan() -> dict:
    key = "careroute_ai" if STATE["ai_enabled"] else "careroute_no_ai"
    return STATE["plans"].get(key, {})


def current_main_key() -> str:
    return "careroute_ai" if STATE["ai_enabled"] else "careroute_no_ai"


# --------------------------------------------------------------------------
# KPI formatting
# --------------------------------------------------------------------------

def _fmt_num(v):
    if v is None:
        return "—"
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return f"{int(round(v))}"
        return f"{v:.1f}"
    return str(v)


def build_kpi_rows(kpis: dict, main_key: str, base_key: str = "baseline") -> list:
    main = (kpis or {}).get(main_key, {}) or {}
    base = (kpis or {}).get(base_key, {}) or {}
    rows = []
    for key, label, unit, higher_better in KPI_METRICS:
        mv, bv = main.get(key), base.get(key)
        delta = None
        good = None
        if isinstance(mv, (int, float)) and not isinstance(mv, bool) and isinstance(bv, (int, float)) and not isinstance(bv, bool):
            delta = mv - bv
            if delta != 0:
                good = (delta > 0) if higher_better else (delta < 0)
        delta_fmt = None
        if isinstance(delta, (int, float)):
            delta_fmt = f"{delta:+.1f}" if abs(delta - round(delta)) > 1e-9 else f"{int(round(delta)):+d}"
        rows.append(
            {
                "key": key,
                "label": label,
                "unit": unit,
                "main": _fmt_num(mv),
                "base": _fmt_num(bv),
                "delta_fmt": delta_fmt,
                "good": good,
            }
        )
    return rows


# --------------------------------------------------------------------------
# app factory
# --------------------------------------------------------------------------

def create_app() -> Flask:
    app = Flask(__name__)
    app.config["JSON_SORT_KEYS"] = False

    def guard():
        """Populate state before any page renders; show a friendly
        'still building' screen instead of a stack trace if a sibling
        contract module isn't ready yet, or a friendly first-run screen if
        no demo data exists at all yet.

        The scenario/notes load is fast and happens inline. The FIRST plan
        solve after a boot is slow (three route solves) — outside TESTING it
        runs as a background job with the standard loading screen instead of
        blocking this request for 20-60s (a first page view used to hang)."""
        if STATE["scenario"] is None and not SCENARIO_PATH.exists():
            return render_template("first_run.html")
        try:
            _load_scenario_state()
        except Exception as exc:  # contract modules land concurrently
            return render_template(
                "not_ready.html",
                error=f"{type(exc).__name__}: {exc}",
                trace=traceback.format_exc(),
            )
        if STATE["plans"]:
            return None

        if app.config.get("TESTING"):
            try:
                recompute_plans()
            except Exception as exc:
                return render_template(
                    "not_ready.html",
                    error=f"{type(exc).__name__}: {exc}",
                    trace=traceback.format_exc(),
                )
            return None

        # Plans missing outside TESTING: reuse a live warm-up job if one is
        # already running (second tab / impatient reload), else start one.
        with _state_lock:
            live_id = STATE.get("plans_job_id")
            live = jobs.get_job(live_id) if live_id else None
            if live is not None and live["state"] == "running":
                return redirect(url_for("job_loading_page", job_id=live_id))

        def work(set_stage):
            try:
                recompute_plans(on_stage=set_stage)
            finally:
                with _state_lock:
                    STATE["plans_job_id"] = None

        job_id = jobs.start_job(
            work, request.path,
            initial_stage="Solving today's routes for the first time...",
            reassurance=("First load computes three plans (CareRoute AI, AI-off, "
                         "dispatcher baseline) — up to a minute. After this, pages are instant."),
        )
        with _state_lock:
            STATE["plans_job_id"] = job_id
        return redirect(url_for("job_loading_page", job_id=job_id))

    def _run_job(work, redirect_to: str, *, initial_stage: str = "Starting...",
                 reassurance: Optional[str] = None):
        """Kick off a slow operation (solve / replan / extract-all / setup)
        via ``jobs.py`` and send the browser to a polling loading screen --
        or, under ``app.config["TESTING"]``, run it synchronously and
        redirect straight to the result, so the existing request/response
        smoke-test suite (written before this async pattern existed) keeps
        passing unchanged. See ``jobs.py``'s module docstring for the
        request-context caveat on ``work``."""
        if app.config.get("TESTING"):
            jobs.run_sync(work)
            return redirect(redirect_to)
        job_id = jobs.start_job(
            work, redirect_to, initial_stage=initial_stage,
            reassurance=reassurance or "This can take a little while -- feel free to wait here.",
        )
        return redirect(url_for("job_loading_page", job_id=job_id))

    @app.get("/jobs/<job_id>")
    def job_loading_page(job_id):
        job = jobs.get_job(job_id)
        if job is None:
            return render_template("error.html"), 404
        return render_template("job_loading.html", job=job)

    @app.get("/jobs/<job_id>/status")
    def job_status(job_id):
        job = jobs.get_job(job_id)
        if job is None:
            return jsonify({"state": "error", "stage": "", "error": "Job not found.", "redirect_to": None}), 404
        return jsonify({
            "state": job["state"],
            "stage": job["stage"],
            "error": job.get("error"),
            "redirect_to": job.get("redirect_to"),
        })

    @app.get("/healthz")
    def healthz():
        # Used by the port/launch contract to confirm "the thing on this
        # port is really CareRoute" before a launcher opens a browser to it
        # -- must work with no request state and before ensure_state() has
        # ever run, so it deliberately does not call guard().
        return {"app": APP_ID, "status": "ok"}

    @app.get("/")
    def index():
        return redirect(url_for("plan_page"))

    @app.get("/plan")
    def plan_page():
        err = guard()
        if err:
            return err
        scenario = STATE["scenario"]
        main_key = current_main_key()
        plan = STATE["plans"].get(main_key, {})
        return render_template(
            "plan.html",
            scenario=scenario,
            plan=plan,
            dropped=plan.get("dropped") or [],
            map_svg=svgmap.render_map(scenario, plan),
            gantt_svg=svgmap.render_gantt(scenario, plan),
            legend_html=svgmap.legend_html(scenario, plan),
            kpi_rows=build_kpi_rows(STATE["kpis"], main_key),
            ai_enabled=STATE["ai_enabled"],
            plan_label=PLAN_LABELS[main_key],
        )

    @app.get("/patients")
    def patients_page():
        err = guard()
        if err:
            return err
        scenario = STATE["scenario"]
        patients = scenario.get("patients", [])
        cards = []
        for p in patients:
            pid = p["id"]
            note = STATE["notes_by_patient"].get(pid, {}).get("text", "")
            entries = STATE["extracted"].get(pid, [])
            badges = []
            for i, entry in enumerate(entries):
                badges.append(
                    {
                        "idx": i,
                        "kind": entry.get("kind"),
                        "kind_label": KIND_LABELS.get(entry.get("kind"), entry.get("kind", "constraint")),
                        "params": entry.get("params", {}),
                        "confidence": entry.get("confidence"),
                        "confidence_pct": round(float(entry.get("confidence") or 0) * 100),
                        "quote": entry.get("quote", ""),
                        "source": entry.get("source", "rules"),
                        "confirmed": entry.get("confirmed", False),
                    }
                )
            cards.append({"patient": p, "note": note, "badges": badges, "has_badges": bool(entries)})
        main_key = current_main_key()
        return render_template(
            "patients.html",
            scenario=scenario,
            cards=cards,
            ai_enabled=STATE["ai_enabled"],
            kpi_rows=build_kpi_rows(STATE["kpis"], main_key),
            plan_label=PLAN_LABELS[main_key],
        )

    @app.post("/patients/<patient_id>/extract")
    def extract_constraints(patient_id):
        err = guard()
        if err:
            return err
        note = STATE["notes_by_patient"].get(patient_id, {})
        text = note.get("text", "")
        roster = STATE["roster"]
        redirect_to = url_for("patients_page", _anchor=f"patient-{patient_id}")

        def work(set_stage):
            set_stage("Reading the care note...")
            extract = _extract_mod()
            raw = extract.constraints(text, patient_id, roster)
            entries = []
            for c in raw:
                entry = dict(c)
                entry["confirmed"] = bool((c.get("confidence") or 0) >= 0.6)
                entries.append(entry)
            with _state_lock:
                STATE["extracted"][patient_id] = entries
            recompute_plans(on_stage=set_stage)

        return _run_job(
            work, redirect_to, initial_stage="Reading the care note...",
            reassurance=(
                "Reading one care note usually takes a few seconds, then re-solving "
                f"routes usually takes up to {2 * SOLVE_TIME_LIMIT_S} seconds more."
            ),
        )

    @app.post("/patients/extract-all")
    def extract_all():
        err = guard()
        if err:
            return err
        patients = list(STATE["scenario"].get("patients", []))
        roster = STATE["roster"]
        notes_by_patient = STATE["notes_by_patient"]
        redirect_to = url_for("patients_page")

        def work(set_stage):
            extract = _extract_mod()
            total = len(patients)
            for i, p in enumerate(patients, start=1):
                pid = p["id"]
                if STATE["extracted"].get(pid):
                    continue  # don't clobber existing confirm choices
                set_stage(f"Reading care notes for everyone... ({i}/{total})")
                note = notes_by_patient.get(pid, {})
                raw = extract.constraints(note.get("text", ""), pid, roster)
                entries = []
                for c in raw:
                    entry = dict(c)
                    entry["confirmed"] = bool((c.get("confidence") or 0) >= 0.6)
                    entries.append(entry)
                with _state_lock:
                    STATE["extracted"][pid] = entries
            recompute_plans(on_stage=set_stage)

        return _run_job(
            work, redirect_to, initial_stage="Reading care notes for everyone...",
            reassurance=(
                "Reading every patient's care note usually takes about 15 seconds, "
                f"then re-solving routes usually takes up to {2 * SOLVE_TIME_LIMIT_S} seconds more."
            ),
        )

    @app.post("/patients/<patient_id>/confirm")
    def confirm_constraints(patient_id):
        err = guard()
        if err:
            return err
        entries = STATE["extracted"].get(patient_id, [])
        for i, entry in enumerate(entries):
            entry["confirmed"] = f"confirm_{i}" in request.form
        redirect_to = url_for("patients_page", _anchor=f"patient-{patient_id}")

        def work(set_stage):
            recompute_plans(on_stage=set_stage)

        return _run_job(
            work, redirect_to, initial_stage="Building routing model...",
            reassurance=f"Solving routes usually takes up to {2 * SOLVE_TIME_LIMIT_S} seconds.",
        )

    @app.post("/toggle-ai")
    def toggle_ai():
        err = guard()
        if err:
            return err
        STATE["ai_enabled"] = not STATE["ai_enabled"]
        dest = request.form.get("next") or request.referrer or url_for("patients_page")
        return redirect(dest)

    @app.get("/disruptions")
    def disruptions_page():
        err = guard()
        if err:
            return err
        scenario = STATE["scenario"]
        disruption = STATE["disruption"]
        map_svg = gantt_svg = legend = None
        diff_kpi_rows = None
        if disruption:
            new_plan = disruption["new_plan"]
            map_svg = svgmap.render_map(scenario, new_plan)
            gantt_svg = svgmap.render_gantt(scenario, new_plan)
            legend = svgmap.legend_html(scenario, new_plan)
            diff_kpi_rows = build_kpi_rows(disruption["kpis"], "after", "before")
        return render_template(
            "disruptions.html",
            scenario=scenario,
            nurses=scenario.get("nurses", []),
            disruption=disruption,
            map_svg=map_svg,
            gantt_svg=gantt_svg,
            legend_html=legend,
            diff_kpi_rows=diff_kpi_rows,
            ai_enabled=STATE["ai_enabled"],
        )

    @app.post("/disruptions/apply")
    def apply_disruption():
        err = guard()
        if err:
            return err
        scenario = STATE["scenario"]
        event_type = request.form.get("type", "traffic")
        at_min = _hhmm_to_min(request.form.get("at_hhmm", "07:30"))

        if event_type == "nurse_sick":
            params = {"nurse_id": request.form.get("nurse_id")}
        elif event_type == "urgent_visit":
            skills = [s.strip() for s in (request.form.get("required_skills") or "").split(",") if s.strip()]
            params = {
                "id": f"urgent-{abs(hash(request.form.get('name', 'urgent'))) % 10000}",
                "name": request.form.get("name") or "Urgent add-on",
                "x_km": float(request.form.get("x_km") or 6.0),
                "y_km": float(request.form.get("y_km") or 6.0),
                "care_type": request.form.get("care_type") or "general",
                "duration_min": int(request.form.get("duration_min") or 20),
                "required_skills": skills,
                "base_window": [at_min, at_min + int(request.form.get("window_span_min") or 120)],
            }
        else:  # traffic
            params = {"factor": float(request.form.get("factor") or 1.5)}

        event = {"type": event_type, "params": params, "at_min": at_min, "time_limit_s": REPLAN_TIME_LIMIT_S}
        base_plan = current_main_plan()
        redirect_to = url_for("disruptions_page")

        def work(set_stage):
            replan = _replan_mod()
            kpi = _kpi_mod()
            new_plan, diff = replan.apply(scenario, base_plan, event, on_stage=set_stage)
            set_stage("Computing KPIs vs before...")
            kpis = kpi.compare({"before": base_plan, "after": new_plan}, scenario)
            with _state_lock:
                STATE["disruption"] = {
                    "event": event,
                    "new_plan": new_plan,
                    "diff": diff,
                    "kpis": kpis,
                }

        return _run_job(
            work, redirect_to, initial_stage="Re-solving the rest of the day...",
            reassurance=f"Re-planning the rest of the day usually takes up to {REPLAN_TIME_LIMIT_S} seconds.",
        )

    @app.get("/compare")
    def compare_page():
        err = guard()
        if err:
            return err
        scenario = STATE["scenario"]
        plans = STATE["plans"]
        columns = []
        for key in ("careroute_ai", "careroute_no_ai", "baseline"):
            plan = plans.get(key, {})
            columns.append(
                {
                    "key": key,
                    "label": PLAN_LABELS[key],
                    "map_svg": svgmap.render_map(scenario, plan, width=360, height=300),
                    "dropped_n": len(plan.get("dropped") or []),
                }
            )
        # Per-metric deltas vs. baseline for the two CareRoute columns, so the
        # table can color them green/red instead of showing bare numbers
        # side by side (build_kpi_rows already knows which direction is
        # "better" per metric via KPI_METRICS' higher_better flag).
        delta_rows = {
            key: {row["key"]: row for row in build_kpi_rows(STATE["kpis"], key)}
            for key in ("careroute_ai", "careroute_no_ai")
        }
        return render_template(
            "compare.html",
            scenario=scenario,
            columns=columns,
            metrics=KPI_METRICS,
            kpis=STATE["kpis"],
            delta_rows=delta_rows,
            plan_labels=PLAN_LABELS,
            fmt=_fmt_num,
        )

    @app.post("/setup")
    def setup_demo():
        """First-run only: the 'Set up demo data' button on first_run.html.
        Generates the seeded scenario + notes and solves the first day's
        plans, then lands on the Plan page like any returning visit would."""
        seed = int(request.form.get("seed") or DEFAULT_SEED)
        redirect_to = url_for("plan_page")

        def work(set_stage):
            ensure_state(force_regenerate=True, seed=seed, on_stage=set_stage)

        return _run_job(
            work, redirect_to, initial_stage="Generating the seeded city and patients...",
            reassurance="Setting up the demo usually takes about 10 seconds.",
        )

    @app.post("/reset")
    def reset_demo():
        seed = int(request.form.get("seed") or DEFAULT_SEED)
        redirect_to = url_for("plan_page")

        def work(set_stage):
            ensure_state(force_regenerate=True, seed=seed, on_stage=set_stage)

        return _run_job(
            work, redirect_to, initial_stage="Generating the seeded city and patients...",
            reassurance="Resetting the demo usually takes about 10 seconds.",
        )

    @app.errorhandler(Exception)
    def handle_unexpected_error(exc):
        """Friendly error page for anything that slips past guard() and the
        per-route try/excepts above -- no traceback ever reaches the
        browser (unlike not_ready.html, which deliberately shows one, but
        only for the known/expected "a contract module isn't ready yet"
        condition during parallel development)."""
        if isinstance(exc, HTTPException):
            return exc
        traceback.print_exc()  # server console only
        return render_template("error.html"), 500

    return app


def _hhmm_to_min(s: str) -> int:
    try:
        h, m = s.split(":")
        return int(h) * 60 + int(m)
    except Exception:
        return 450


# Convenience module-level app for `flask run` / WSGI servers. Does NOT
# eagerly touch the contract modules — ensure_state() only runs on first
# request, inside guard().
app = create_app()

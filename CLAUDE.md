# CLAUDE.md — CareRoute maintenance map

This file orients an agent (or a human) picking the project back up. For the
product pitch and math notes, read `SPEC.md` first; this file is about *how
the code is wired together* and *what to touch where*.

## What this project is

CareRoute is a portfolio demo: a VRPTW (vehicle routing with time windows)
solver for home-care nurse scheduling, plus an AI layer that reads free-text
care notes and turns them into routing constraints, with a human-confirm
step before anything reaches the solver. Everything runs offline on
synthetic, seeded data.

## Module map (fixed contracts)

The codebase is split into independently-developed modules that all code
against the exact signatures below (see `SPEC.md` for the authoritative
copy — this is a convenience mirror, keep both in sync if a contract
changes):

| Module | Responsibility | Signature |
|---|---|---|
| `synth.py` | Synthetic city + agency | `scenario(seed=42, n_nurses=5, n_patients=40) -> dict`, `save(scenario, path='data/scenario.json')`, `load(path='data/scenario.json') -> dict` |
| `notes.py` | Synthetic care-note corpus | `corpus(scenario, seed=42) -> list[{'patient_id','text','truth'}]` |
| `ai/llm.py` | DeepSeek JSON-mode + regex fallback | internal to `ai/extract.py` |
| `ai/extract.py` | Note → constraints | `constraints(note_text, patient_id, roster) -> list[{'kind','params','confidence','quote','source'}]` |
| `solver.py` | OR-Tools VRPTW | `solve(scenario, constraints, time_limit_s=15, locked=None, on_stage=None) -> Plan` |
| `baseline.py` | Greedy dispatcher benchmark | `solve(scenario, constraints) -> Plan` (same shape as `solver.solve`) |
| `replan.py` | Disruption re-solve | `apply(scenario, plan, event, on_stage=None) -> (new_plan, diff: list[str])` |
| `kpi.py` | Cross-plan metrics | `compare(plans: dict[name->Plan], scenario) -> dict[name -> {'drive_min','window_violations','continuity','overtime_min','unserved'}]` |

**Plan shape** (returned by both `solver.solve` and `baseline.solve`, and the
first element of `replan.apply`'s return tuple):

```python
{
  "routes": {nurse_id: [{"patient_id", "arrival_min", "start_min", "end_min"}, ...]},
  "dropped": [...],       # unassigned visits — solver never dies infeasible
  "objective": float,
  "stats": {...},
}
```

**`on_stage`** (optional, both `solver.solve` and `replan.apply`): a
`Callable[[str], None]` invoked at real milestones inside the solve
("Building routing model...", then "Searching routes (up to Ns)...").
Purely additive — `None` (the default) is a no-op, so this is
backward-compatible with every existing caller/test. It exists so
`app.py`'s async job runner (see below) can show genuine progress on a
loading screen instead of a guessed timer; nothing about it is
network/Flask-specific, so it's safe to call from a plain background
thread.

## This agent's files (the Flask UI)

```
src/careroute/
  app.py           # Flask routes + in-memory demo state (STATE dict)
  jobs.py          # tiny in-process async job runner backing the loading-screen pattern
  __main__.py      # `python -m careroute demo|reset`
  svgmap.py        # inline SVG: city map + per-nurse Gantt timeline
  templates/       # Jinja2: base, not_ready, plan, patients, disruptions, compare, job_loading, _macros
  static/style.css # hand-CSS; light/dark/high-contrast themes (see below)
scripts/demo_reset.py   # standalone: regenerate data/scenario.json
tests/test_app_smoke.py + tests/conftest.py   # UI tests against stub contract modules
tests/test_jobs.py      # careroute.jobs mechanics + the /jobs/<id> and /jobs/<id>/status endpoints
tests/test_ai_llm.py    # ai/llm.py's key lookup order (env var -> app file -> legacy file)
```

### Async jobs + loading screens

Every slow, blocking action (a re-solve, a replan, extracting constraints
for every patient, first-run setup) follows the same pattern instead of
blocking the request thread for up to 15s+:

1. The route handler does any `request.form`/`url_for()` reads it needs
   (these require a request/app context, so they **must** happen before
   spawning a background thread — see `jobs.py`'s docstring), then defines
   a small `work(set_stage)` closure that does the actual heavy lifting,
   calling `set_stage("...")` at real milestones.
2. `app.py`'s `_run_job(work, redirect_to, ...)` helper either:
   * runs `work` synchronously via `jobs.run_sync()` and redirects
     straight to the result — this is the path taken whenever
     `app.config["TESTING"]` is set, which is exactly what
     `tests/conftest.py`'s fixtures do, so the existing
     request/response-shaped smoke-test suite needed **no** rewrites; or
   * spawns `work` on a daemon thread via `jobs.start_job()` and redirects
     to `GET /jobs/<id>` (`templates/job_loading.html`) — a spinner + a
     live elapsed timer + the current stage text, polling
     `GET /jobs/<id>/status` every ~700ms, auto-redirecting to
     `redirect_to` on `"done"`, or showing a friendly message (+ the real
     error in a `<details>` block, never a raw traceback) on `"error"`.
3. Flask runs with `threaded=True` (see `__main__.py`'s `cmd_demo`) so
   polling stays responsive while a solve is in flight on another thread.

Routes wired this way: `POST /patients/<id>/extract`,
`POST /patients/extract-all`, `POST /patients/<id>/confirm`,
`POST /disruptions/apply`, `POST /setup`, `POST /reset`. `POST /toggle-ai`
deliberately stays synchronous — both plan variants are already cached
(see `STATE['plans']` below), so there's no solve to wait on.

### Themes: light / dark / high-contrast

All colors are CSS custom properties on `:root`, with three explicit
overrides — `:root[data-theme="light"]`, `="dark"`, `="hc"` — that win
over the plain `:root`/`@media (prefers-color-scheme: dark)` defaults
regardless of the OS setting. `base.html`'s `<head>` stamps `data-theme`
via an inline script *before* `style.css` loads (saved `localStorage`
preference, else OS `prefers-color-scheme`, else light) so there's no
flash of the wrong theme; the header's three-way switcher writes the
saved preference from then on. `hc` is near-black/near-white with a single
vivid accent (`#ffd60a`), 2px borders (`--border-width`), and a wider
focus ring (`--focus-width`) — see `static/style.css`'s header comment for
the full cascade order and the WCAG contrast math behind every `hc` value.

The nurse route palette (`--nurse-0..7`, one set per theme) lives
**only** in `static/style.css`'s `:root` now — `svgmap.py` reads the same
global custom properties instead of re-declaring its own copy scoped to
`.cr-viz`. That used to be both a duplication risk and an actual bug:
`legend_html()`'s `<ul class="map-legend">` sits as a *sibling* of the
`<svg class="cr-viz">` in every template, never a descendant of it, so it
never inherited the old scoped `--nurse-*` values and its swatches
rendered colorless. `svgmap.py`'s `nurse_color()` helper keeps its own
`_NURSE_COLORS_*` python lists (for non-CSS callers) — keep those equal to
`style.css`'s per-theme `--nurse-0..7` by hand; see the comments in both
files.

### Why every contract-module import is lazy

`app.py` never does `import careroute.solver` at module scope — only inside
functions, via `importlib.import_module("careroute.solver")`. This means:

* `import careroute.app` (and Flask route registration) succeeds even if a
  sibling module isn't written yet.
* If a route *is* hit before its dependency lands, the user sees a friendly
  "CareRoute is still assembling" page (`templates/not_ready.html`) with the
  exception instead of a 500 — see `create_app().guard()` in `app.py`. No
  restart needed once the module shows up; the next request just retries.
* Tests substitute fake modules by pre-populating `sys.modules['careroute.X']`
  before the route is hit (`tests/conftest.py`); `importlib.import_module`
  returns whatever is already cached there without touching disk.

### In-memory demo state (`careroute.app.STATE`)

Single-process, single-user, by design (a local demo, not a service):

* `scenario`, `notes`, `notes_by_patient`, `roster` — loaded once via
  `ensure_state()`, persisted to `data/scenario.json` (notes are *not*
  persisted — `notes.corpus(scenario, seed)` is deterministic and cheap, so
  it's regenerated from the scenario + seed on every load).
* `extracted[patient_id]` — list of constraint dicts exactly as
  `ai.extract.constraints()` returned them, each with one extra app-local
  key: `confirmed: bool` (defaults to `confidence >= 0.6`). The human-confirm
  checkboxes on the Patients page flip this flag. `flatten_confirmed_constraints()`
  strips `confirmed` back out before anything reaches the solver — **but
  adds a top-level `patient_id` key** (from the `STATE['extracted']` dict
  key the entry lives under). This is required, not cosmetic:
  `ai.extract.constraints()`'s fixed contract has no `patient_id` field
  (each call is already scoped to one patient), but the real
  `kpi.normalize_constraints()` resolves each constraint's patient via
  `params.get("patient_id") or c.get("patient_id")` — without this, every
  confirmed constraint is silently dropped and the AI toggle becomes a
  no-op. The app never invents or rewrites keys inside a constraint's
  `params` itself, only adds this one sibling key.
* `ai_enabled` — the ON/OFF toggle. Flipping it costs nothing (no re-solve):
  both variants are already cached (see next point).
* `plans` — always holds three cached plans, recomputed together whenever
  the confirmed-constraint set changes (extract / confirm / re-extract):
  - `careroute_ai` — `solver.solve(scenario, confirmed_constraints)`
  - `careroute_no_ai` — `solver.solve(scenario, [])`
  - `baseline` — `baseline.solve(scenario, confirmed_constraints)`
  The Plan/Patients pages just pick `careroute_ai` or `careroute_no_ai`
  depending on the toggle — no solver call on toggle. The Compare page
  always shows all three, independent of the toggle.
* `kpis` — `kpi.compare(plans, scenario)` over those three, recomputed
  alongside `plans`.
* `disruption` — the most recent `replan.apply()` result (event, new plan,
  diff, before/after KPIs), shown on the Disruptions page.

### Integration seam to double-check once `replan.py` lands

The `event` dict's `params` field is only loosely specified by `SPEC.md`
(`{'type', 'params', 'at_min'}`, no fixed schema for `params`). The
Disruptions form (`templates/disruptions.html` → `app.apply_disruption()`)
sends its best-effort guess:

* `nurse_sick` → `params = {"nurse_id": <selected nurse id>}`
* `urgent_visit` → `params` shaped like a patient record: `id, name, x_km,
  y_km, care_type, duration_min, required_skills (list), base_window
  [start_min, end_min]`
* `traffic` → `params = {"factor": <float>}`

If `replan.py` expects different keys, adjust `apply_disruption()` in
`app.py` (only that one function needs to change — the form fields already
capture all the raw inputs).

### svgmap.py

Two pure functions, no Flask dependency, easy to unit-test standalone:

* `render_map(scenario, plan=None, width=760, height=620) -> str` — patient
  dots (radius ~ `duration_min`), depot star, one polyline per nurse route
  (colored, dashed return-leg), dropped visits drawn in the status-critical
  color. Every mark carries a native `<title>` (hover tooltip, no JS).
* `render_gantt(scenario, plan, width=920, row_h=34) -> str` — one row per
  nurse: a light shift-window band, a bar per visit (`start_min`→`end_min`),
  a dashed lead-in for `arrival_min`→`start_min` wait time, hourly
  gridlines.
* Palette: 8 categorical colors, validated with the dataviz-skill six-checks
  validator (CVD-safe adjacent pairing, ≥3:1 contrast on both light/dark
  chart surfaces); slot 1 is the project accent (`#2f6db4` / `#4a8fd1`
  dark). Identity never rides on color alone — `legend_html()` always lists
  nurse names next to their swatch.
* Depot location: scenario contract has no explicit depot coordinate.
  `_depot_xy()` checks `scenario['depot']['x_km']`/`y_km`, then
  `scenario['depot_x_km']`/`depot_y_km`, then falls back to the patient
  centroid. If `synth.py` starts emitting an explicit depot coordinate,
  wiring it through one of the first two keys needs no svgmap change.

## Running things

```powershell
# from D:\Projects\CareRoute, with the venv active
.\.venv\Scripts\python.exe -m pytest tests/test_app_smoke.py    # UI smoke tests (stubbed contracts)
.\.venv\Scripts\python.exe scripts\demo_reset.py                # regenerate data/scenario.json
.\.venv\Scripts\python.exe -m careroute demo                    # serve + open browser
.\.venv\Scripts\python.exe -m careroute demo --reset --no-browser --port 5058
.\.venv\Scripts\python.exe -m careroute reset --seed 7
```

**Packaging:** `pyproject.toml` (root, src-layout, `careroute = "careroute.__main__:main"`
console script) is in place and the project venv has it `pip install -e .`'d, so
`python -m careroute --help` / `careroute --help` resolve from any cwd without
`src/` on `PYTHONPATH`. The test suite still doesn't rely on the install —
`tests/conftest.py` inserts `src/` onto `sys.path` itself (so tests keep working even
mid-refactor, before a `pip install -e .` has been re-run), and `scripts/demo_reset.py`
does the same for direct execution.

## Adding a new page

1. Add a route + view function in `app.py` (call `guard()` first, same as
   every existing route).
2. Add a template extending `base.html`, using the `_macros.html`
   `kpi_banner()` / `constraint_badge()` macros where relevant.
3. Add a nav link in `base.html`'s `<nav class="site-nav">`.
4. If it needs a new visualization, add a function to `svgmap.py` rather
   than inlining SVG in the template.

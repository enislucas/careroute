# CareRoute

Home-care nurse routing that reads the care notes.

Home-care agencies pay nurses for windshield time — 20–30% of paid hours are driving, missed
visit windows mean fines and churn, and every planner ends up encoding patient quirks by hand in
a spreadsheet. CareRoute is classic vehicle-routing optimization done properly, plus an AI layer
nobody expects: it reads the free-text care notes and turns them into routing constraints
automatically, with a human confirming each one before it ever reaches the solver.

> **Status:** working portfolio build. Every screenshot below is a real capture of
> `python -m careroute demo` (seed 42, extraction forced through the offline regex engine with no
> DeepSeek key configured — see the *Online vs offline* note under Quickstart), and every
> number in this README comes from `kpi.py` on that same 8-second solve — nothing here is hand-typed
> or aspirational.

## The unexpected-AI demo (3 minutes)

1. **Patients** — care notes shown as raw text. Click *Extract constraints* (or *Extract
   constraints for all patients*) → cards appear with confidence + the exact source quote (e.g.
   "Elena only" → `same_nurse: Elena`, confidence 0.9). Confirm the ones that look right — nothing
   reaches the solver until you do.
2. **Plan** — SVG city map + per-nurse Gantt timeline. KPI banner compares the current plan
   against a greedy dispatcher baseline on the same seeded day.
3. **Disruptions** — "Nurse calls in sick at 07:30" → re-plan → diff view of what moved and what
   it cost.
4. Toggle **AI constraints OFF** on the Patients page → re-solve → the plan gets *faster* to drive
   but stops respecting the constraints that were actually in the notes (two-person transfers,
   "only Elena", required skills). This toggle is the headline demo: it makes the trade-off the
   AI layer is protecting against visible in the KPI deltas, not just asserted in prose.

## Screenshots

Captured from a real, unmodified run of `python -m careroute demo --reset` (seed 42, 5 nurses, 40
patients), with `CARE_ROUTE_APP_KEY_PATH` pointed at a nonexistent path so extraction goes
through the offline regex engine — the same fallback path the app uses whenever no DeepSeek key is
configured.

**Plan** — city map + Gantt, AI constraints ON:

![Plan page: SVG city map with per-nurse routes and a Gantt timeline, KPI banner showing drive time, window violations, continuity, overtime and unserved visits vs. baseline](docs/screenshots/plan.png)

**Patients** — care notes with extracted constraint badges (confidence + source quote), after
running *Extract constraints for all patients*:

![Patients page: raw care notes on the left, extracted constraint badges with confidence percentages and source quotes on the right, confirm checkboxes](docs/screenshots/patients.png)

**Compare** — CareRoute (AI ON) vs. CareRoute (AI OFF) vs. the dispatcher baseline, same seeded
day, all three metrics tables and route maps side by side:

![Compare page: a metrics table (drive time, window violations, continuity, overtime, unserved) and three small route maps for CareRoute AI ON, CareRoute AI OFF, and the dispatcher baseline](docs/screenshots/compare.png)

## Real numbers from this run

Seed 42, 5 nurses, 40 patients, all 40 notes run through *Extract constraints for all patients*
and confirmed at their default (confidence ≥ 0.6 → pre-checked) state — exactly what's in the
screenshots above, nothing cherry-picked:

| Metric | CareRoute (AI ON) | CareRoute (AI OFF) | Dispatcher baseline |
|---|---:|---:|---:|
| Drive time (min) | 281 | 245 | 306 |
| Window violations (hard) | 0 | 0 | 0 |
| Continuity score | 0.5 | 0.8 | 0.3 |
| Overtime (min) | 0 | 0 | 0 |
| Unserved visits | 4 | 0 | 8 |

> **Reproducibility / nondeterminism.** These are the numbers the app itself
> shows at its default **8-second** solve budget, and they reproduce run-to-run
> on reference hardware (measured identical across five consecutive offline
> runs). The one honest caveat: the metaheuristic (`GUIDED_LOCAL_SEARCH`) stops
> on a **wall-clock** budget, so it is only deterministic once it has *converged*.
> On this scenario it converges by roughly the 4-second mark; below that (a 2-second
> budget, or a much slower machine that can't finish converging inside 8 s) the
> AI-ON plan is still improving and both varies run-to-run and reports a higher
> drive time (~385–410 min observed at 2 s, continuity ~0.6). If you need a
> guaranteed-stable figure on unknown hardware, give the solver more time
> (`solve(..., time_limit_s=15)`), which lands on the converged values above.
> Continuity is shown to one decimal as in the UI (`kpi.py` returns AI-ON 0.48,
> AI-OFF 0.79, baseline 0.27 before rounding).

Read honestly, not as a highlight reel: **AI ON drives more than AI OFF, not less.** That's not a
bug — the 40 synthetic notes for this seed hide four two-person transfers, a dozen hard
"only-this-nurse" bindings, and skill requirements that a solver blind to them (AI OFF) is free to
route around cheaply. AI OFF's lower drive time and better continuity score come from *ignoring*
constraints that are actually in the notes — it looks better on paper while quietly failing to
honor a same-nurse binding or serving a two-person transfer with one nurse (impossible in
reality). The dispatcher baseline drops 8 visits outright (it can't reason about two-person visits
at all — see `baseline.py`) and posts a poor 0.3 continuity score because its nearest-feasible
greedy pass has no concept of "this patient's usual nurse." CareRoute (AI ON) drops only 4 — the
genuinely hard cases where, e.g., two overlapping two-person transfers compete for the same three
palliative-certified nurses — and reports them instead of silently violating a constraint or
crashing. That drop-and-report behavior, not a lower drive-time number, is the actual value
proposition on a constrained day.

## Quickstart

```powershell
cd D:\Projects\CareRoute
.\.venv\Scripts\python.exe -m pip install -e .          # editable install (src-layout, see pyproject.toml)
.\.venv\Scripts\python.exe -m careroute demo
```

or, without installing the package, straight from `requirements.txt`:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m careroute demo
```

Double-click **`Run CareRoute.bat`** in the project root for the same thing without a terminal.

This seeds a synthetic mid-size agency (deterministic, seed 42), serves the UI locally, and opens
a browser to the Plan page. Fully offline-capable — the AI extraction step falls back to a
deterministic regex extractor if no DeepSeek API key is configured, so nothing here requires a
network call to demo.

### Online (DeepSeek) vs offline (regex) — which one runs

The AI extractor is **online-first**: on startup `ai/llm.py` looks for a DeepSeek API key, checked
in this order (first one found wins) — see `docs/SETUP-AI.md` for the user-facing setup steps:

1. the `DEEPSEEK_API_KEY` environment variable,
2. `data\deepseek_key.txt` next to the app root (create it; never commit it — overridable for
   tests/tooling via `CARE_ROUTE_APP_KEY_PATH`), then
3. an optional key file whose path is given by the `DEEPSEEK_KEY_FILE` environment variable
   (read only if that variable is set and the file exists; unset by default).

**If any of these resolves to a key, `python -m careroute demo` automatically uses DeepSeek** —
extraction becomes a live API call (it sends each care note to DeepSeek) and its results are no
longer deterministic. If none resolve (or the key is empty/unreadable, or the call fails for any
reason) it silently falls back to the offline regex engine. Either way a human confirms every
extracted constraint before it reaches the solver.

**To force the fully-offline, deterministic path** (what the test suite, the screenshots, and the
numbers above all use), make sure none of the three resolves — e.g. point every override at
somewhere that does not exist:

```powershell
$env:DEEPSEEK_API_KEY = ''
$env:CARE_ROUTE_APP_KEY_PATH = 'C:\no-such-deepseek-key.txt'
$env:DEEPSEEK_KEY_FILE = ''
.\.venv\Scripts\python.exe -m careroute demo
```

The automated tests are always offline regardless of any key file — they call
the extractor with `use_llm=False`.

Other entry points:

```powershell
.\.venv\Scripts\python.exe scripts\demo_reset.py             # regenerate data/scenario.json
.\.venv\Scripts\python.exe -m careroute reset --seed 7        # regenerate with a different seed
.\.venv\Scripts\python.exe -m careroute demo --no-browser --port 5058
.\.venv\Scripts\python.exe -m pytest                          # run the test suite (118 tests)
```

`python -m careroute --help` works from any working directory once the package is installed
(editable or otherwise) — it no longer depends on `src/` being on `PYTHONPATH`.

## Architecture

```
synth.py     synthetic agency: nurses, patients, travel-time matrix, care windows
notes.py     synthetic messy care notes, 0-3 hidden constraints per note
ai/llm.py    DeepSeek JSON-mode + deterministic regex fallback
ai/extract.py   note text -> constraint candidates (confidence, quote, source)
solver.py    OR-Tools VRPTW: time windows, skills, two-person sync, continuity, overtime
baseline.py  greedy nearest-feasible dispatcher (the "human planner" benchmark)
replan.py    disruption handling: lock the past, re-solve the rest of the day
kpi.py       CareRoute vs baseline vs no-AI, on the same seeded scenario
app.py       Flask UI: map, timelines, patient cards, disruption simulator, compare table
```

See `CLAUDE.md` for the exact module contracts and how the Flask app is wired to them, and
`SPEC.md` for the full product spec.

## Math / modeling notes

The objective solver.py's `RoutingModel` actually minimizes (see `kpi.py`'s shared coefficients,
used by both the solver and the KPI/baseline scorer so all three planners are judged the same
way):

```
cost = α·drive_min + β·soft_window_violation_min + γ·discontinuous_visits
     + δ·overtime_min + M·(1 + priority_level)·dropped_visits
```

with `α=1`, `β=8`/min, `γ=8`/visit (an assignment to a non-history nurse "costs" about as much as
an 8-minute detour), `δ=4`/min overtime, and `M=100,000` per dropped visit — large enough that
dropping is always the CP solver's last resort, never its first idea. Search strategy:
`PATH_CHEAPEST_ARC` first-solution + `GUIDED_LOCAL_SEARCH` metaheuristic, 8s time budget for
interactive re-solves from the UI (`solve(..., time_limit_s=15)` by default for direct/CLI use).

**Two-person visits** are modeled via node synchronization — the actual comment from `solver.py`:

```python
# A "two-person transfer" needs two nurses at the same address at the same time.
# OR-Tools routes a node with exactly one vehicle, so a single node cannot model
# "served by two nurses". We therefore DUPLICATE the visit into two twin task
# nodes A and B that share the patient's location, duration and time window.
# Three constraints turn the twins into one synchronised two-person visit:
#   (1) ActiveVar(A) == ActiveVar(B)          -> both performed, or both dropped
#   (2) CumulVar_time(A) == CumulVar_time(B)  -> identical service start
#   (3) VehicleVar(A) != VehicleVar(B) when active -> two *different* nurses
# Constraint (3) is posted as  IsEqual(vehA, vehB) <= 1 - ActiveVar(A)  so that
# it relaxes cleanly when the pair is dropped (both vehicle vars become -1).
```

Worked example from the seeded scenario: patient P17 needs palliative care (only 3 of the 5
nurses — Elena, Sofia, Noah — are palliative-certified) *and* a two-person transfer. The twin
nodes both land at the patient's location with an identical `base_window`; the solver has to pick
two of those three nurses, at the same instant, without double-booking either of them against the
rest of the day. There's a real robustness lesson buried in this case, worth stating plainly:
`PATH_CHEAPEST_ARC`'s constructive first-solution heuristic only understands built-in
dimensions/disjunctions/vehicle-vars — it doesn't reason about the raw `solver.Add()` constraints
above, and on this scenario it was observed to bail out to "drop every visit in the whole
scenario" rather than just the synchronized pair, even though a 38-40/40-served solution clearly
exists. `solve()` now detects that pathological all-dropped outcome and retries once with
`PARALLEL_CHEAPEST_INSERTION` (an insertion-based construction heuristic that does handle
synchronized pairs), keeping whichever attempt served more visits. It's a small, targeted
retry — the documented default strategy is untouched for every normal solve — but it's the
difference between a demo that silently drops all 40 visits and one that drops the 2-4 that are
genuinely contested.

**Continuity of care** is a soft per-(visit, nurse) penalty against each patient's
`history_nurse_id` (provided by `synth.py`), applied inside the arc-cost callback — it pulls the
solver toward the patient's usual nurse without ever making a hard requirement of it, which is why
AI-derived `same_nurse` bindings (hard) and `nurse_pref` (soft, on top of the built-in continuity
pull) are separate constraint kinds.

**Replan** is a warm-started re-solve of the day's suffix, not a local patch: `replan.py` locks
every visit that already started plus the one visit each nurse is currently driving to (they can't
teleport mid-leg), applies the disruption (`nurse_sick` marks a nurse unavailable after the event
time, `urgent_visit` appends a new high-priority node — including extending the travel matrix by
one row/column, `traffic` rescales travel times city-wide or in a radius), and re-solves the entire
remaining day from scratch. A single upstream swap can unlock a much better downstream chain than
nudging one route in place, which is why this is a full re-optimization of the suffix rather than
a local repair.

## Honesty about the data

Every nurse, patient, care note, and travel time in this project is **synthetic and seeded**
(`synth.py` / `notes.py`, seed 42 by default). Travel time is Euclidean distance on a 12×12 km
plane with a 1.35× road-network factor, converted to minutes at a nominal 40 km/h — a stand-in for
a real routing API, not a claim about real streets. Rush-hour multipliers (07–09h and 16–18h,
×1.30) exist and are exercised by the `traffic` disruption in `replan.py`, but the core VRPTW
solve itself optimizes on the static off-peak matrix, a documented simplification so the OR-Tools
time dimension stays a single static transit rather than a time-dependent one. No real patient
data, real agency, or real dataset is used anywhere in this repository.

## Known gaps

- The offline regex extractor (`ai/extract.py`) is deliberately conservative — it's scored for
  precision over recall against `notes.py`'s planted ground truth, so some softer phrasings (e.g.
  hedged nurse mentions) legitimately extract nothing. That's by design, not a bug: the human
  confirm step exists precisely so a missed or over-eager extraction doesn't reach the solver
  unreviewed.
- `ai/llm.py` resolves a DeepSeek key in order: the `DEEPSEEK_API_KEY` env var, then
  `data/deepseek_key.txt` next to the app root, then an optional key file whose path is given by
  the `DEEPSEEK_KEY_FILE` env var (read only if it's set and the file exists; unset by default) — see
  `docs/SETUP-AI.md`. Nothing in this project *requires* any of them to exist — but if one
  **does** resolve, `python -m careroute demo` silently uses DeepSeek (online) for extraction rather
  than the regex engine (see *Online vs offline* under Quickstart for how to force the offline
  path). The screenshots/numbers above were captured with every override deliberately pointed at a
  nonexistent file to force the offline, deterministic path and avoid any live API billing.
- With all 40 notes' constraints confirmed, the AI-ON plan drops 4 of 40 visits (see the numbers
  above) — genuine resource contention among this seed's four two-person visits, its skill-restricted
  and hard-bound patients, and a 5-nurse roster, not a solver defect. A larger roster or a longer
  `time_limit_s` narrows this further but doesn't eliminate it; that's realistic for an
  over-subscribed day.
- No PDF write-up yet — the math notes above are the source material for one.

## License

MIT — see `LICENSE`.

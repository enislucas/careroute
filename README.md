# CareRoute

Home-care nurse routing that reads the care notes.

Home-care agencies pay nurses for windshield time — 20–30% of paid hours are driving, missed
visit windows mean fines and churn, and every planner ends up encoding patient quirks by hand in
a spreadsheet. CareRoute is classic vehicle-routing optimization done properly, plus an AI layer
nobody expects: it reads the free-text care notes and turns them into routing constraints
automatically, with a human confirming each one before it ever reaches the solver.

> **Status:** work in progress / portfolio build. This README is a skeleton — sections marked
> `_(placeholder)_` get filled in once the corresponding module lands and the demo has been run
> end to end for real screenshots and numbers.

## The unexpected-AI demo (3 minutes)

1. **Patients** — care notes shown as raw text. Click *Extract constraints* → cards appear with
   confidence + the exact source quote (e.g. "dog aggressive, only Maria" → `same_nurse: Maria`,
   confidence 0.93). Confirm the ones that look right.
2. **Plan** — SVG city map + per-nurse Gantt timeline. KPI banner: `_(placeholder — real numbers
   from kpi.py on the seeded scenario, e.g. "-47 min driving vs dispatcher baseline, 0 missed
   windows")_`.
3. **Disruptions** — "Nurse calls in sick at 07:30" → re-plan → diff view of what moved and what
   it cost.
4. Toggle **AI constraints OFF** on the Patients page → re-solve → watch violations appear (e.g.
   an insulin visit lands outside its window). This toggle is the interview moment: it quantifies
   the value of the AI layer directly in KPI deltas.

## Screenshots

`_(placeholder — Plan / Patients / Disruptions / Compare, captured from a real run of `python -m
careroute demo`)_`

| Plan | Patients |
|---|---|
| `_(placeholder)_` | `_(placeholder)_` |

| Disruptions | Compare |
|---|---|
| `_(placeholder)_` | `_(placeholder)_` |

## Quickstart

```powershell
cd D:\Projects\CareRoute
.\.venv\Scripts\python.exe -m pip install -r requirements.txt   # (placeholder — see Known gaps)
.\.venv\Scripts\python.exe -m careroute demo
```

This seeds a synthetic mid-size agency (deterministic, seed 42), serves the UI locally, and opens
a browser to the Plan page. Fully offline-capable — the AI extraction step falls back to a
deterministic regex extractor if no DeepSeek API key is configured, so nothing here requires a
network call to demo.

Other entry points:

```powershell
.\.venv\Scripts\python.exe scripts\demo_reset.py             # regenerate data/scenario.json
.\.venv\Scripts\python.exe -m careroute reset --seed 7        # regenerate with a different seed
.\.venv\Scripts\python.exe -m pytest                          # run the test suite
```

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

`_(placeholder — expand into the PDF/writeup material)_`

- VRPTW with side constraints. Objective: `α·travel + β·soft-window-violations +
  γ·discontinuity + δ·overtime + M·dropped`. Search strategy: `PATH_CHEAPEST_ARC` +
  `GUIDED_LOCAL_SEARCH`, time limit 10–30s.
- **Two-person visits** are modeled via node synchronization: the same physical visit becomes two
  scheduled nodes at the same location and time window, with a count constraint ensuring both are
  staffed. `_(placeholder — worked example once solver.py lands)_`
- **Continuity of care** is a soft assignment preference derived from each patient's visit
  history (provided by `synth.py`), penalized rather than hard-constrained.
- **Replan** is a warm-started re-solve of the day's suffix, not a local patch — a single upstream
  swap can unlock a much better downstream chain, which local patching can't find.

## Honesty about the data

Every nurse, patient, care note, and travel time in this project is **synthetic and seeded**
(`synth.py` / `notes.py`, seed 42 by default). Travel time is Euclidean distance on a 12×12 km
plane with a road-network factor and a rush-hour multiplier — it is a stand-in for a real routing
API, not a claim about real streets. No real patient data, real agency, or real dataset is used
anywhere in this repository.

## Known gaps

- `_(placeholder — track outstanding work here as modules land: solver constraint coverage,
  DeepSeek key wiring, real screenshots, PDF writeup)_`
- No `pyproject.toml`/editable install yet — `python -m careroute` requires `src/` on
  `PYTHONPATH` until packaging is wired up (see `CLAUDE.md`).

## License

MIT — see `LICENSE`.

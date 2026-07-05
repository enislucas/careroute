# CareRoute — home-care nurse routing that reads the care notes (portfolio project)
Pain: home-care agencies pay nurses for windshield time — 20-30% of paid hours are driving, missed
visit windows mean fines and churn, and every planner encodes patient quirks by hand in Excel.
Agencies PAY to stop bleeding hours (painkiller, not vitamin). CareRoute: classic OR routing done
properly, plus an AI layer nobody expects — it reads the free-text care notes and turns them into
routing constraints automatically.

Signature move (portfolio-consistent): natural language → constraints → optimizer → human confirm.

## Stack rules
Python 3.12, venv in project root. Flask UI (English, hand-CSS, no CDN — the map is a local SVG
renderer, not Leaflet; optional real-map mode may be stubbed with a note). OR-Tools RoutingModel.
DeepSeek key resolved by `ai/llm.py` in order: `DEEPSEEK_API_KEY` env var -> `data/deepseek_key.txt`
next to the app root -> optional `DEEPSEEK_KEY_FILE` path (read only if set and the file exists;
unset by default) -- see `docs/SETUP-AI.md`. Deterministic regex fallback if no key resolves anywhere;
app fully functional offline. Seeded randomness. Local git repo prepared; NEVER push without approval.

## Layout
```
CareRoute/
  .venv/  requirements.txt  README.md  SPEC.md  LICENSE(MIT)  CLAUDE.md(maintenance map)
  src/careroute/
    synth.py       # synthetic mid-size city + agency: 3-8 nurses (skills: wound care, insulin, lift-certified, palliative), 25-60 patients on a 12x12km plane, Euclidean-ish travel time matrix with road factor 1.35 + rush-hour multiplier, visit durations by care type, base time windows
    notes.py       # synthetic care-note corpus: ~50 realistic messy notes per scenario, each hiding 0-3 constraints ("dialysis Mon/Wed — groggy before noon", "two-person transfer", "dog aggressive, only Maria handles", "insulin MUST be 8:00±30min", "prefers female nurse", "key at neighbor after 17h")
    ai/llm.py      # DeepSeek JSON-mode + regex fallback, source badges
    ai/extract.py  # note -> constraints: {patient, kind: time_window|skill|two_person|same_nurse|nurse_pref|priority, params, confidence, quote}; human-confirm before entering the model
    solver.py      # OR core: VRPTW via OR-Tools RoutingModel — time windows (hard+soft w/ penalties), skill matching, two-person visits (synchronized pair — model as two synced nodes; document the trick), continuity-of-care (penalty per non-preferred nurse), lunch breaks, max shift + overtime cost, unassigned-visit penalties (drop-visit disjunctions so it never dies infeasible — report dropped visits instead)
    replan.py      # disruption mode: at time t, lock completed/en-route visits, apply event (nurse sick / urgent visit added / traffic x1.5), re-solve rest of day, diff view of changes
    baseline.py    # greedy nearest-neighbor-with-windows planner = the "human dispatcher" benchmark
    kpi.py         # drive minutes, window violations, continuity score, overtime, unserved; CareRoute vs baseline
    app.py templates/ static/svgmap.py   # Flask: SVG city map w/ colored routes per nurse, timeline Gantt per nurse, patient cards w/ AI-constraint badges + confirm screen, disruption simulator, KPI compare page
  data/  tests/  scripts/demo_reset.py
```

## Math/modeling notes (README + PDF material)
- VRPTW with side constraints; objective: α·travel + β·soft-window-violations + γ·discontinuity +
  δ·overtime + M·dropped. Search: PATH_CHEAPEST_ARC + GUIDED_LOCAL_SEARCH, time limit 10-30s.
- Two-person visits via node synchronization (same location twice + same-time-window + count
  constraint) — a known modeling trick worth explaining in the PDF.
- Replan = warm-started re-solve on the suffix; explain why full re-opt beats local patching.
- Continuity-of-care encoded as soft assignment preference from visit history (synth provides it).

## The unexpected-AI demo flow (rehearsable in 3 minutes)
1. Open Patients: care notes visible as raw text. Click "Extract constraints" → cards appear with
   confidence + source quote ("dog aggressive, only Maria" → same_nurse:Maria, conf .93). Confirm.
2. Solve day → SVG map + Gantt. KPI banner: "-47 min driving vs dispatcher baseline, 0 missed
   windows" (real numbers from kpi.py on the seeded scenario).
3. Click "Nurse Elena calls in sick 07:30" → replan → diff view: which patients moved, what it cost.
4. Toggle OFF the AI constraints → re-solve → watch violations appear (insulin visit lands 10:40).
   This toggle is the headline demo: it quantifies the value of the AI layer in KPI deltas.

## Definition of done
pytest green (solver respects each constraint kind on micro-scenarios; two-person sync verified;
replan locks past; extractor fixtures incl. tricky negations "no longer needs two-person"; KPIs
reproducible with seed); `python -m careroute demo` works offline end-to-end; README honest about
synthetic data + travel-time model; screenshots real.

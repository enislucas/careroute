#!/usr/bin/env python
"""Regenerate the CareRoute demo scenario (and print a summary of the notes
corpus). Run directly:

    D:\\Projects\\CareRoute\\.venv\\Scripts\\python.exe scripts\\demo_reset.py
    D:\\Projects\\CareRoute\\.venv\\Scripts\\python.exe scripts\\demo_reset.py --seed 7 --n-nurses 6 --n-patients 55

Writes ``data/scenario.json`` via ``synth.save`` (the notes corpus is
derived on the fly from the scenario + seed each time the app starts, so it
is not persisted separately). This is a thin, standalone convenience around
the same contract modules the Flask app uses — it does not import
``careroute.app`` so it stays usable even before the web layer is wired up.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

DEFAULT_SEED = 42
DEFAULT_N_NURSES = 5
DEFAULT_N_PATIENTS = 40
DEFAULT_SCENARIO_PATH = PROJECT_ROOT / "data" / "scenario.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Regenerate the seeded CareRoute demo scenario.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--n-nurses", type=int, default=DEFAULT_N_NURSES)
    parser.add_argument("--n-patients", type=int, default=DEFAULT_N_PATIENTS)
    parser.add_argument("--out", type=Path, default=DEFAULT_SCENARIO_PATH, help="Where to write scenario.json")
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)

    from careroute import notes, synth  # noqa: PLC0415 (deliberately lazy — see module docstring)

    scenario = synth.scenario(seed=args.seed, n_nurses=args.n_nurses, n_patients=args.n_patients)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    synth.save(scenario, path=str(args.out))

    corpus = notes.corpus(scenario, seed=args.seed)

    n_with_constraints = sum(1 for n in corpus if n.get("truth"))
    print(f"Wrote {args.out}")
    print(f"  seed            = {args.seed}")
    print(f"  nurses          = {len(scenario.get('nurses', []))}")
    print(f"  patients        = {len(scenario.get('patients', []))}")
    print(f"  notes           = {len(corpus)} ({n_with_constraints} hide >=1 constraint)")
    print("Run `python -m careroute demo` to serve the UI against this scenario.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

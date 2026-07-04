"""CareRoute — home-care nurse routing that reads the care notes.

Portfolio project: classic VRPTW optimization (OR-Tools) plus an AI layer
that turns free-text care notes into routing constraints, with a
human-confirm step before anything reaches the solver.

This package is assembled by several independently-developed modules that
all code against the fixed contracts documented in ``SPEC.md`` /
``CLAUDE.md``:

    synth, notes, ai.llm, ai.extract, solver, baseline, replan, kpi

``careroute.app`` (the Flask UI) only ever imports those lazily, so the web
layer, the CLI and the test suite can all be exercised before every module
has landed.
"""

__version__ = "0.1.0"

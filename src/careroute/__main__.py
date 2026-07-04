"""CLI entry point: ``python -m careroute <command>``.

    python -m careroute demo     # seed data if needed, serve the UI, open a browser
    python -m careroute reset    # regenerate the seeded scenario + notes, exit

Running this file at all means Python already resolved the ``careroute``
package, so no sys.path surgery happens here (contrast with
``scripts/demo_reset.py``, a standalone script meant to be run directly).
"""

from __future__ import annotations

import argparse
import threading
import webbrowser


def cmd_demo(args: argparse.Namespace) -> None:
    from careroute.app import DEFAULT_SEED, SCENARIO_PATH, create_app, ensure_state

    if args.reset or not SCENARIO_PATH.exists():
        ensure_state(force_regenerate=True, seed=args.seed)
    else:
        ensure_state(seed=args.seed)

    app = create_app()
    url = f"http://{args.host}:{args.port}/plan"

    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    print(f"CareRoute demo running at {url}")
    print("Press Ctrl+C to stop.")
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=False)


def cmd_reset(args: argparse.Namespace) -> None:
    from careroute.app import ensure_state

    ensure_state(force_regenerate=True, seed=args.seed)
    print(f"Scenario + notes regenerated (seed={args.seed}).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="careroute", description="CareRoute - home-care nurse routing demo")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Seed data (if needed) and serve the UI, opening a browser")
    demo.add_argument("--host", default="127.0.0.1")
    demo.add_argument("--port", type=int, default=5057)
    demo.add_argument("--seed", type=int, default=42)
    demo.add_argument("--reset", action="store_true", help="Force-regenerate the scenario/notes before serving")
    demo.add_argument("--no-browser", action="store_true", help="Do not open a browser window")
    demo.add_argument("--debug", action="store_true", help="Run Flask in debug mode")
    demo.set_defaults(func=cmd_demo)

    reset = sub.add_parser("reset", help="Regenerate the seeded scenario + notes and exit")
    reset.add_argument("--seed", type=int, default=42)
    reset.set_defaults(func=cmd_reset)

    return parser


def main(argv=None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main()

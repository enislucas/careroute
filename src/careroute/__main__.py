"""CLI entry point: ``python -m careroute <command>``.

    python -m careroute demo     # seed data if needed, serve the UI, open a browser
    python -m careroute reset    # regenerate the seeded scenario + notes, exit

Running this file at all means Python already resolved the ``careroute``
package, so no sys.path surgery happens here (contrast with
``scripts/demo_reset.py``, a standalone script meant to be run directly).

THE PORT/LAUNCH CONTRACT
-------------------------
CareRoute owns the port range 5200-5299. ``demo``'s launch sequence:

  1. Probe the range's first port (5200). If something there answers
     ``GET /healthz`` with ``{"app": "careroute"}``, that instance IS this
     app already running -- print "Already running", open the browser to
     it, and exit without starting a second server.
  2. Otherwise scan the range for a port nobody is listening on, using
     ``socket.connect_ex`` (an actual connection attempt). We NEVER probe
     with ``bind()`` + ``SO_REUSEADDR`` -- on Windows that can succeed
     *over* an already-LISTENING socket, falsely reporting a busy port as
     free and sending the user to the wrong app.
  3. Start the Flask server on that port.
  4. Poll ``/healthz`` (no fixed sleep timers) for up to 15s until it
     answers with our app-id.
  5. Only then open the browser. If it never becomes healthy in time, print
     a clear error and do not open a browser.

``--no-browser`` (or the ``CAREROUTE_NO_BROWSER=1`` env var) skips step 5's
browser-open, so tests/CI never pop a visible window.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import threading
import time
import webbrowser
from urllib.request import urlopen

APP_ID = "careroute"
HOST_DEFAULT = "127.0.0.1"
PORT_RANGE_START = 5200
PORT_RANGE_END = 5299
HEALTH_TIMEOUT_S = 15.0


# --------------------------------------------------------------------------
# port/launch contract primitives
# --------------------------------------------------------------------------

def port_is_free(port: int, host: str = HOST_DEFAULT) -> bool:
    """True only when nothing is LISTENING on ``host:port``.

    Uses ``socket.connect_ex`` -- an actual connection attempt: it returns 0
    when a listener accepts the connection, non-zero (ECONNREFUSED etc.)
    when the port is free. This is the only sound probe on Windows: binding
    with ``SO_REUSEADDR`` can succeed *over* a live listener and falsely
    report a busy port as free, which is exactly what would send a user to
    the wrong app.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((host, port)) != 0


def healthz_app_id(port: int, host: str = HOST_DEFAULT, timeout: float = 1.0):
    """GET ``http://host:port/healthz`` and return its JSON ``app`` field, or
    ``None`` if the port doesn't answer with a well-formed ``/healthz``
    payload (including: nothing listening there, a non-200, or invalid
    JSON)."""
    url = f"http://{host}:{port}/healthz"
    try:
        with urlopen(url, timeout=timeout) as resp:
            if getattr(resp, "status", 200) != 200:
                return None
            data = json.loads(resp.read().decode("utf-8"))
        if isinstance(data, dict):
            return data.get("app")
    except Exception:
        return None
    return None


def find_free_port(range_start: int = PORT_RANGE_START, range_end: int = PORT_RANGE_END,
                    host: str = HOST_DEFAULT):
    """Lowest ``connect_ex``-free port in ``[range_start, range_end]``, or
    ``None`` if the whole range is occupied."""
    for port in range(range_start, range_end + 1):
        if port_is_free(port, host):
            return port
    return None


def running_instance_url(range_start: int = PORT_RANGE_START, host: str = HOST_DEFAULT):
    """If the range's FIRST port is occupied AND answers ``/healthz`` with
    our app-id, return that already-running instance's URL; else ``None``.

    Only the first (canonical) port is checked, so a *different* app parked
    on some later port in our range never masquerades as an already-running
    CareRoute.
    """
    first = range_start
    if port_is_free(first, host):
        return None
    if healthz_app_id(first, host) == APP_ID:
        return f"http://{host}:{first}/plan"
    return None


def wait_until_healthy(port: int, timeout_s: float = HEALTH_TIMEOUT_S, host: str = HOST_DEFAULT) -> bool:
    """Poll ``/healthz`` until it answers with our app-id (``True``) or
    ``timeout_s`` elapses (``False``). No fixed sleep before the first
    probe, so a fast startup opens the browser promptly."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if healthz_app_id(port, host) == APP_ID:
            return True
        time.sleep(0.2)
    return False


def open_browser_when_healthy(port: int, *, no_browser: bool, host: str = HOST_DEFAULT,
                               timeout_s: float = HEALTH_TIMEOUT_S) -> threading.Thread:
    """Spawn a daemon thread that waits for ``/healthz`` to confirm this is
    really CareRoute, then opens the browser (unless ``no_browser``). If the
    server never becomes healthy in time, logs a clear error and never opens
    a browser. Returns the thread (mostly so tests/callers can join it)."""
    url = f"http://{host}:{port}/plan"

    def _worker() -> None:
        if wait_until_healthy(port, timeout_s, host):
            print(f"CareRoute demo running at {url}")
            print("Press Ctrl+C to stop.")
            if not no_browser:
                try:
                    webbrowser.open(url)
                except Exception:
                    pass
        else:
            print(
                f"error: CareRoute did not answer /healthz within {timeout_s:.0f}s "
                f"on {host}:{port}; not opening a browser. Check the console output "
                "above for a startup error."
            )

    t = threading.Thread(target=_worker, name="careroute-health-open", daemon=True)
    t.start()
    return t


def _no_browser_env() -> bool:
    return os.environ.get("CAREROUTE_NO_BROWSER") == "1"


# --------------------------------------------------------------------------
# commands
# --------------------------------------------------------------------------

def cmd_demo(args: argparse.Namespace) -> None:
    from careroute.app import SCENARIO_PATH, create_app, ensure_state

    no_browser = args.no_browser or _no_browser_env()
    # A user-supplied --port overrides the auto-picked range with that exact
    # port (still going through the same reuse-check / health-poll steps);
    # otherwise we own the whole 5200-5299 range.
    range_start = args.port if args.port is not None else PORT_RANGE_START
    range_end = args.port if args.port is not None else PORT_RANGE_END

    already = running_instance_url(range_start, args.host)
    if already:
        print(f"Already running -- CareRoute is serving at {already}")
        if not no_browser:
            try:
                webbrowser.open(already)
            except Exception:
                pass
        return

    port = find_free_port(range_start, range_end, args.host)
    if port is None:
        print(
            f"error: no free port available in {range_start}-{range_end}; "
            "close whatever else is using this range and try again."
        )
        return

    if args.reset:
        ensure_state(force_regenerate=True, seed=args.seed)
    elif SCENARIO_PATH.exists():
        ensure_state(seed=args.seed)
    # else: a genuine first run (no data/scenario.json at all) -- don't
    # eagerly generate + solve here. /healthz still answers immediately, so
    # the browser opens right away, and the first page load shows the
    # friendly "Set up demo data" screen (careroute.app's guard()) instead
    # of a silent multi-second solve before the server even starts
    # listening. --seed only applies automatically once data already
    # exists; a from-scratch first run always seeds with DEFAULT_SEED
    # (clicking the button), which is a fine trade for a friendlier start.

    app = create_app()
    print(f"Starting CareRoute on {args.host}:{port} ...")
    open_browser_when_healthy(port, no_browser=no_browser, host=args.host)
    # threaded=True: async jobs (see careroute.jobs / app.py's _run_job) run
    # the actual slow work (solve/replan/extract) on their own background
    # thread regardless, but the loading page's ~700ms polling loop still
    # needs the dev server itself able to accept a new request while an
    # earlier one (or the job's own thread) is in flight -- verified with a
    # real solve while polling, not just a stub.
    app.run(host=args.host, port=port, debug=args.debug, use_reloader=False, threaded=True)


def cmd_reset(args: argparse.Namespace) -> None:
    from careroute.app import ensure_state

    ensure_state(force_regenerate=True, seed=args.seed)
    print(f"Scenario + notes regenerated (seed={args.seed}).")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="careroute", description="CareRoute - home-care nurse routing demo")
    sub = parser.add_subparsers(dest="command", required=True)

    demo = sub.add_parser("demo", help="Seed data (if needed) and serve the UI, opening a browser")
    demo.add_argument("--host", default=HOST_DEFAULT)
    demo.add_argument("--port", type=int, default=None,
                       help="Override port (default: auto-pick within 5200-5299)")
    demo.add_argument("--seed", type=int, default=42)
    demo.add_argument("--reset", action="store_true", help="Force-regenerate the scenario/notes before serving")
    demo.add_argument("--no-browser", action="store_true",
                       help="Do not open a browser window (also: CAREROUTE_NO_BROWSER=1)")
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

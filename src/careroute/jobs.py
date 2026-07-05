"""Tiny in-process background-job runner backing CareRoute's async
loading-screen pattern (see ``app.py``'s ``/jobs/<id>`` routes and
``templates/job_loading.html``).

Single-process, in-memory -- consistent with the rest of CareRoute's
"local demo, not a service" design (see ``app.py``'s module docstring on
``STATE``). Not meant to survive a restart or scale past one worker.

Usage
-----
``start_job(work, redirect_to, ...)`` spawns a daemon thread running
``work(set_stage)``; the route handler that started it returns
immediately with a redirect to the loading page, which polls
``get_job(job_id)`` (exposed over HTTP as ``GET /jobs/<id>/status``) every
~700ms for the current ``stage`` text, until ``state`` becomes ``"done"``
(then the loading page navigates to ``redirect_to``) or ``"error"`` (then
it shows ``error`` in a friendly, collapsible block -- never a raw
traceback; the real traceback still goes to the server console via
``traceback.print_exc()``, same as ``app.py``'s top-level error handler).

IMPORTANT: ``work`` runs on a plain background thread with no Flask
request/application context. Anything that needs ``request.form``,
``url_for()``, or similar must be read on the calling (request) thread
*before* calling ``start_job`` and closed over as plain values -- never
touched from inside ``work`` itself.

``run_sync`` is the synchronous fallback used under Flask's ``TESTING``
config (see ``app.py``'s ``_run_job`` helper) so the existing
request/response-shaped test suite keeps working without polling a
background job at all.
"""
from __future__ import annotations

import threading
import time
import traceback
import uuid
from typing import Callable, Optional

_lock = threading.Lock()
_JOBS: dict = {}

SetStage = Callable[[str], None]
Work = Callable[[SetStage], None]


def start_job(work: Work, redirect_to: str, *, initial_stage: str = "Starting...",
              reassurance: str = "This can take a little while -- feel free to wait here.") -> str:
    """Spawn ``work`` on a background thread and return a job id immediately."""
    job_id = uuid.uuid4().hex
    job = {
        "id": job_id,
        "state": "running",  # running | done | error
        "stage": initial_stage,
        "redirect_to": redirect_to,
        "reassurance": reassurance,
        "error": None,
        "started_ts": time.time(),
    }
    with _lock:
        _JOBS[job_id] = job

    def set_stage(text: str) -> None:
        with _lock:
            if job_id in _JOBS:
                _JOBS[job_id]["stage"] = text

    def runner() -> None:
        try:
            work(set_stage)
        except Exception as exc:
            traceback.print_exc()  # server console only -- never sent to the browser
            with _lock:
                if job_id in _JOBS:
                    _JOBS[job_id]["state"] = "error"
                    _JOBS[job_id]["error"] = f"{type(exc).__name__}: {exc}"
        else:
            with _lock:
                if job_id in _JOBS:
                    _JOBS[job_id]["state"] = "done"

    threading.Thread(target=runner, name=f"careroute-job-{job_id[:8]}", daemon=True).start()
    return job_id


def get_job(job_id: str) -> Optional[dict]:
    """A shallow copy of the job's current state, safe to hand to a template
    or ``jsonify`` without further synchronization."""
    with _lock:
        job = _JOBS.get(job_id)
        return dict(job) if job is not None else None


def run_sync(work: Work) -> None:
    """Run ``work`` synchronously on the calling thread -- no job, no
    thread, no polling. Used under ``app.config["TESTING"]`` so the
    existing smoke-test suite (written against immediate
    request/response/redirect semantics) keeps working unchanged."""
    work(lambda *_args, **_kwargs: None)


__all__ = ["start_job", "get_job", "run_sync"]

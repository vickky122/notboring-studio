"""Per-film event bus, the pipeline switch and the stub pipeline.

The live chain is studio/pipeline.py (run_film). pipeline_mode() picks it:
AUTEUR_PIPELINE=live|stub; unset = live, except stub when AUTEUR_STEP_SECONDS (the stub's
delay knob) is set (kept for old callers; tests/test_api.py sets AUTEUR_PIPELINE=stub itself).

Every event has the shape {film_id, step, status, seconds, cost_inr, data}.
The bus keeps each film's history so a late subscriber replays everything,
then follows live events until the film reaches a terminal event. Nothing is published for a film
after its terminal event: a late event (e.g. from a worker thread that outlived a cancel) is dropped
and logged.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, AsyncIterator

STEPS = ("writer", "voice", "director", "scenes", "critic", "editor")
TERMINAL_STEP = "film"  # final event: step="film", status="done" | "failed"

log = logging.getLogger("studio.events")


def pipeline_mode() -> str:
    mode = os.environ.get("AUTEUR_PIPELINE", "").strip().lower()
    if mode in ("live", "stub"):
        return mode
    return "stub" if os.environ.get("AUTEUR_STEP_SECONDS") else "live"


def step_seconds() -> float:
    """Stub delay per step. $AUTEUR_STEP_SECONDS, default 0.05."""
    return float(os.environ.get("AUTEUR_STEP_SECONDS", "0.05"))


def make_event(film_id: str, step: str, status: str, seconds: float = 0.0,
               cost_inr: float = 0.0, data: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "film_id": film_id,
        "step": step,
        "status": status,
        "seconds": round(seconds, 3),
        "cost_inr": round(cost_inr, 2),
        "data": data or {},
    }


def is_terminal(event: dict[str, Any]) -> bool:
    return event["step"] == TERMINAL_STEP


class EventBus:
    """In-process pub/sub, one asyncio loop. Not thread-safe by design (one process).

    publish() must run on the event loop's thread: it calls asyncio.Queue.put_nowait,
    which is not thread-safe. Code running in a worker thread (asyncio.to_thread,
    run_in_executor, a render subprocess watcher) must hand the event to the loop:

        loop = asyncio.get_running_loop()          # captured on the loop thread
        ...
        loop.call_soon_threadsafe(bus.publish, event)   # from the worker thread
    """

    def __init__(self) -> None:
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._subs: dict[str, list[asyncio.Queue]] = {}
        self._closed: set[str] = set()   # films whose terminal event is out

    def is_closed(self, film_id: str) -> bool:
        return film_id in self._closed

    def publish(self, event: dict[str, Any]) -> bool:
        """Append + fan out. Returns False (event dropped) if the film's terminal event is already out."""
        fid = event["film_id"]
        if fid in self._closed:
            log.warning("film %s: dropped %s/%s published after the terminal event", fid,
                        event.get("step"), event.get("status"))
            return False
        if is_terminal(event):
            self._closed.add(fid)
        self._history.setdefault(fid, []).append(event)
        for q in self._subs.get(fid, []):
            q.put_nowait(event)
        return True

    def history(self, film_id: str) -> list[dict[str, Any]]:
        return list(self._history.get(film_id, []))

    async def subscribe(self, film_id: str) -> AsyncIterator[dict[str, Any]]:
        q: asyncio.Queue = asyncio.Queue()
        past = self.history(film_id)  # copy + register with no await between: no gap, no dupes
        self._subs.setdefault(film_id, []).append(q)
        try:
            for ev in past:
                yield ev
                if is_terminal(ev):
                    return
            while True:
                ev = await q.get()
                yield ev
                if is_terminal(ev):
                    return
        finally:
            self._subs[film_id].remove(q)


async def run_step(film_id: str, step: str, delay: float) -> dict[str, Any]:
    """Run one stub step and return its result data. Tests monkeypatch this to fail."""
    await asyncio.sleep(delay)
    return {"stub": True}


async def run_stub_pipeline(film_id: str, bus: EventBus, delay: float | None = None,
                            on_finish=None, first_data: dict[str, Any] | None = None) -> None:
    """Emit running/done for each of the six steps, then a terminal 'film' event.
    No network, no keys. Replaced step by step by the real agents in later tasks.

    Any exception in a step publishes that step as `failed` with data.error, then the
    terminal `film` event with status `failed`. The terminal event is always published,
    even if on_finish (the DB write) raises; that error goes in data.db_error.
    first_data is merged into the first event's data (e.g. a tier downgrade notice).
    """
    delay = step_seconds() if delay is None else delay
    t_film = time.monotonic()
    total_cost = 0.0
    status = "failed"
    error: str | None = None
    current: str | None = None
    try:
        for step in STEPS:
            current = step
            bus.publish(make_event(film_id, step, "running", data=dict(first_data or {}) if step == STEPS[0] else None))
            t0 = time.monotonic()
            try:
                data = await run_step(film_id, step, delay)
            except BaseException as exc:  # incl. CancelledError on shutdown
                if isinstance(exc, asyncio.CancelledError):
                    error = "cancelled"   # same word as the live pipeline
                else:
                    error = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                bus.publish(make_event(film_id, step, "failed", time.monotonic() - t0, 0.0,
                                       {"error": error}))
                raise
            bus.publish(make_event(film_id, step, "done", time.monotonic() - t0, 0.0, data))
        current = None
        status = "done"
    except Exception as exc:  # the film fails, the server keeps running
        error = error or f"{type(exc).__name__}: {exc}"
    finally:
        elapsed = time.monotonic() - t_film
        final: dict[str, Any] = ({"steps": list(STEPS)} if status == "done"
                                 else {"error": error or "cancelled", "step": current})
        if on_finish:
            try:
                on_finish(film_id, status, total_cost)
            except Exception as exc:
                final["db_error"] = f"{type(exc).__name__}: {exc}"
        bus.publish(make_event(film_id, TERMINAL_STEP, status, elapsed, total_cost, final))

"""Auteur orchestrator: one FastAPI process.

POST /films              {prompt, tier, approval?} -> creates jobs/<id>/ and a films row, starts the
                         pipeline (one asyncio task per film: studio/pipeline.py run_film, or the stub,
                         see studio.events.pipeline_mode). The prompt is stripped (blank -> 422).
                         tier hero needs the human's approval: a non-empty `approval` text is written
                         to jobs/<id>/approval.txt; without it the film is downgraded to standard and
                         the response + first event say so (data.tier {requested, used, reason}).
                         Optional voice "default" | "myvoice" and emotion "flat" | "natural" | "lively"
                         (T-055): "myvoice" narrates this film in the enrolled own voice; it is answered
                         only on this machine (403 otherwise) and needs a valid enrolment (409 otherwise).
                         "default" is never the cloned voice, even with VOICE_PROVIDER=myvoice. Without
                         the fields nothing changes (VOICE_PROVIDER decides, as before).
/myvoice...              own-voice enrolment from this machine's microphone, preview, revoke:
                         studio/myvoice_api.py (localhost only)
POST /films/{id}/cancel  cancels a running film (409 if it is not running); its terminal event is
                         the last one, and no render process outlives it
POST /films/{id}/fallback the demo cut: cancels a running film like /cancel, then its terminal event is the
                         pre-rendered film (data.fallback true, fallback_label "Pre-rendered earlier today");
                         404 unknown, 409 not running / no pre-rendered film
GET  /films/{id}         film row
GET  /films/{id}/events  SSE: one `step` event per pipeline update, JSON
                         {film_id, step, status, seconds, cost_inr, data};
                         the last event has step="film" (status done | failed).
                         A finished film with no in-memory history (server
                         restarted) gets one synthetic `film` event: jobs/<id>/terminal.json if the
                         pipeline wrote it, else built from the DB row + job folder (video_url,
                         poster_url, title, error; seconds from cost.json, not the restart time).
/jobs/<id>/...           files of a film (frames, contact sheets, audio, final.mp4, cost.json);
                         names starting with _ or . (jobs/_cache, jobs/_myvoice) are not served;
                         jobs/previews/ (own-voice previews) is served to this machine only
/                        web/ as static files, if the folder exists
"""
from __future__ import annotations

import asyncio
import threading
import json
import math
import os
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import BaseModel, Field, field_validator
from sse_starlette.sse import EventSourceResponse

from studio import cut_api, db, myvoice_api, pipeline, providers, reframe_api
from studio.events import TERMINAL_STEP, EventBus, make_event, pipeline_mode, run_stub_pipeline
from studio.providers.tiers import load_tiers

REPO_ROOT = Path(__file__).resolve().parent.parent
FINAL_STATUSES = ("done", "failed")
_TIERS: dict[str, dict[str, Any]] | None = None  # set once by the lifespan startup hook


def tier_names() -> list[str]:
    """Valid tiers are the keys of studio/tiers.json, loaded once at startup
    (falls back to reading the file if no app has started, e.g. a bare model)."""
    return list(_TIERS if _TIERS is not None else load_tiers())


def jobs_dir() -> Path:
    return Path(os.environ.get("AUTEUR_JOBS_DIR") or REPO_ROOT / "jobs")


def web_dir() -> Path:
    return Path(os.environ.get("AUTEUR_WEB_DIR") or REPO_ROOT / "web")


def _finite(obj: Any) -> Any:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def sse_json(ev: Any) -> str:
    """Strict JSON for an SSE frame: NaN/Infinity (e.g. a LUFS probe on silence) become null; the browser's
    JSON.parse rejects NaN and would drop the event (T-043)."""
    try:
        return json.dumps(ev, allow_nan=False)
    except ValueError:
        return json.dumps(_finite(ev), allow_nan=False)


class FilmRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    tier: str = "draft"
    approval: str | None = Field(default=None, max_length=500)   # Hero only: the human's approval text
    voice: Literal["default", "myvoice"] | None = None           # T-055; absent = VOICE_PROVIDER decides
    emotion: myvoice_api.Emotion | None = None                   # T-055; own voice only, this film only

    @field_validator("prompt")
    @classmethod
    def stripped_prompt(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("prompt is blank")
        try:   # a lone surrogate (JSON "\ud83d") cannot be stored or sent to the model: 422, not a 500 (T-043)
            v.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("prompt is not valid Unicode text") from None
        return v

    @field_validator("tier")
    @classmethod
    def known_tier(cls, v: str) -> str:
        names = tier_names()
        if v not in names:
            raise ValueError(f"unknown tier {v!r}; expected one of {names}")
        return v


HERO_DOWNGRADE_TO = "standard"
ORPHAN_ERROR = "interrupted: the server stopped while this film was running"


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def terminal_from_row(film: dict[str, Any], job: Path | None = None) -> dict[str, Any]:
    """Synthetic terminal event for a finished film whose history is not in memory (server restarted).
    jobs/<id>/terminal.json (written by the live pipeline) wins; else the event is built from the row
    and the job folder: video_url / poster_url if the files exist, title from script.json, error for a
    failed film, seconds from cost.json wall_seconds, else the job folder's last write (fail_orphans
    stamps `finished` at restart time, which would count the downtime). data.from_db is always true."""
    job = Path(job) if job is not None else jobs_dir() / film["id"]
    saved = _read_json(job / "terminal.json")
    if isinstance(saved, dict) and saved.get("film_id") == film["id"] and saved.get("step") == TERMINAL_STEP:
        ev = make_event(film["id"], TERMINAL_STEP, saved.get("status") or film["status"],
                        float(saved.get("seconds") or 0.0), float(saved.get("cost_inr") or 0.0),
                        dict(saved.get("data") or {}))
        ev["data"]["from_db"] = True
        return ev
    base = f"/jobs/{film['id']}"
    vid = "fallback.mp4" if (job / "fallback.mp4").is_file() else "final.mp4"   # T-047: the served film wins
    pst = "fallback_poster.jpg" if (job / "fallback_poster.jpg").is_file() else "poster.jpg"
    data: dict[str, Any] = {"from_db": True,
                            "video_url": f"{base}/{vid}" if (job / vid).is_file() else None,
                            "poster_url": f"{base}/{pst}" if (job / pst).is_file() else None,
                            "title": None, "error": None}
    script = _read_json(job / "script.json")
    if isinstance(script, dict):
        data["title"] = script.get("title")
    cost = _read_json(job / "cost.json")
    if film["status"] == "failed":
        data["error"] = (cost or {}).get("error") if isinstance(cost, dict) else None
        data["error"] = data["error"] or ORPHAN_ERROR
    seconds = 0.0
    if isinstance(cost, dict) and isinstance(cost.get("wall_seconds"), (int, float)):
        seconds = float(cost["wall_seconds"])
    elif film["started"]:
        try:
            last = max((p.stat().st_mtime for p in job.rglob("*") if p.is_file()), default=None)
        except OSError:
            last = None
        if last is not None:
            seconds = max(0.0, last - film["started"])
    return make_event(film["id"], TERMINAL_STEP, film["status"], seconds, film["cost_inr"] or 0.0, data)


def _plain_file(path: Path, root: Path) -> bool:
    """A regular file that really lives under root (no symlink out of jobs/)."""
    try:
        return path.is_file() and not path.is_symlink() and path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def list_library(jobs: Path) -> list[dict[str, Any]]:
    """T-062: the playable videos under jobs/, newest first. Read-only; anything unreadable is skipped.
    film = a job dir whose final.mp4 exists and whose terminal status is done (terminal.json, else the DB row);
    story = story_* / sb_* (hidden only if their terminal.json says failed); cut = cut_*/final.mp4.
    Hidden: names starting with _ or ., the previews folder, symlinks, anything without final.mp4."""
    items: list[tuple[float, dict[str, Any]]] = []
    try:
        dirs = sorted(jobs.iterdir())
    except OSError:
        return []
    for d in dirs:
        try:
            name = d.name
            if name.startswith(("_", ".")) or name.lower() == myvoice_api.PREVIEW_DIR.lower():
                continue
            if d.is_symlink() or not d.is_dir():
                continue
            video = d / "final.mp4"
            if not _plain_file(video, jobs):
                continue
            kind = "cut" if name.startswith("cut_") else "story" if name.startswith(("story_", "sb_")) else "film"
            read = lambda f: (_read_json(d / f) if _plain_file(d / f, jobs) else None)  # noqa: E731
            as_dict = lambda x: x if isinstance(x, dict) else {}  # noqa: E731
            terminal = as_dict(read("terminal.json"))
            status = terminal.get("status")
            if kind == "film" and status is None:
                row = db.get_film(name)
                status = row["status"] if row else None
            if status == "failed" or (kind == "film" and status != "done"):
                continue
            qc = as_dict(read("qc.json"))
            title = None
            for src in (as_dict(read("script.json")), as_dict(read("storyboard.json")), as_dict(read("story.json"))):
                if isinstance(src.get("title"), str) and src["title"].strip():
                    title = src["title"].strip()
                    break
            if not title and kind == "cut":   # T-064: a cut's own name, readable ("coldopen_voice_quick" -> "Coldopen Voice Quick")
                cut_name = qc.get("name") or as_dict(read("edl.json")).get("name")
                if isinstance(cut_name, str) and cut_name.strip():
                    title = cut_name.replace("_", " ").replace("-", " ").strip().title()
            if not title:
                title = name.replace("_", " ")
            seconds = None
            for key in ("film_seconds", "seconds", "duration"):
                v = qc.get(key)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0:
                    seconds = round(float(v), 2)
                    break
            poster = f"/jobs/{quote(name)}/poster.jpg" if _plain_file(d / "poster.jpg", jobs) else None
            items.append((video.stat().st_mtime, {
                "id": name, "title": title[:200], "kind": kind, "seconds": seconds,
                "video_url": f"/jobs/{quote(name)}/final.mp4", "poster_url": poster}))
        except Exception:  # noqa: BLE001  one broken folder never hides the rest
            continue
    items.sort(key=lambda it: (-it[0], it[1]["id"]))
    return [it[1] for it in items]


class JobFiles(StaticFiles):
    """jobs/ served read-only; top-level names starting with _ or . (cache, spend ledger) are hidden."""

    async def get_response(self, path: str, scope):
        top = path.replace("\\", "/").lstrip("/")
        if top.startswith(("_", ".")):
            raise StarletteHTTPException(404)
        if top.split("/")[0].lower() == myvoice_api.PREVIEW_DIR.lower() and not myvoice_api.is_local(Request(scope)):
            raise StarletteHTTPException(403, myvoice_api.LOCAL_ONLY)   # the cloned voice stays on this machine
        return await super().get_response(path, scope)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup: load + validate tiers.json (a bad file fails startup), hand them to the provider
    registry, create the table, fail orphans, and (live pipeline) pick + warm the voice engine in a
    worker thread (the kokoro import loads torch; it must not block the event loop). Shutdown:
    cancel running films (each publishes its terminal event). Nothing touches the DB at import or
    create_app() time."""
    global _TIERS
    _TIERS = app.state.tiers = load_tiers()
    providers.set_tiers(app.state.tiers)
    db.init_db()
    db.fail_orphans()  # one process: nothing can still be running after a restart
    app.state.voice_name = None
    if pipeline_mode() == "live":
        app.state.voice_name = asyncio.ensure_future(asyncio.to_thread(pipeline.startup_voice))
        # third-party models the kits list (kits/*/assets.json): best effort, in the background; a kit whose model
        # is missing uses its procedural stand-in, so a network failure never stops a film
        # a daemon thread, so a slow network can never hold up shutdown; any failure is logged, never raised
        def _prefetch() -> None:
            try:
                from studio.assets.__main__ import prefetch
                for line in prefetch():
                    print(f"[assets] {line}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[assets] prefetch skipped: {e}", flush=True)
        threading.Thread(target=_prefetch, name="asset-prefetch", daemon=True).start()
    yield
    running = [t for t in app.state.tasks if not t.done()]
    for t in running:
        t.cancel()
    if running:
        await asyncio.wait(running, timeout=10)


FILM_BUSY = "A film is already being made. Wait for it or cancel it."   # T-065: POST /films 409 detail


def create_app() -> FastAPI:
    app = FastAPI(title="Auteur", lifespan=lifespan)

    @app.exception_handler(RequestValidationError)
    async def validation_422(request, exc: RequestValidationError) -> Response:
        """FastAPI's default 422 echoes the input; a lone surrogate in it made that response a 500.
        ensure_ascii escapes it, so the client gets the 422 (T-043)."""
        body = json.dumps({"detail": jsonable_encoder(exc.errors())}, ensure_ascii=True, default=str)
        return Response(body, status_code=422, media_type="application/json")
    bus = EventBus()
    tasks: set[asyncio.Task] = set()
    by_film: dict[str, asyncio.Task] = {}
    app.state.bus = bus
    app.state.tasks = tasks
    app.state.film_tasks = by_film
    app.state.voice_name = None

    def on_finish(film_id: str, status: str, cost_inr: float) -> None:
        db.update_film(film_id, status=status, cost_inr=cost_inr, finished=time.time())

    @app.post("/films", status_code=201)
    async def create_film(req: FilmRequest, request: Request) -> dict:
        # T-065: one film at a time. The slot is the film's task: it frees when the task ends, however it ends
        # (done, failed, cancelled, cut to the pre-rendered film). Nothing awaits between this check and
        # create_task below, so two requests cannot both pass it. Live pipeline only: the stub pipeline is a
        # canned event replay (no Claude, no render), and its tests start films back to back.
        if pipeline_mode() == "live" and any(not t.done() for t in by_film.values()):
            raise HTTPException(409, FILM_BUSY)
        if req.voice == "myvoice":   # T-055: before anything is created
            myvoice_api.require_local(request)
            myvoice_api.require_enrolment()
        film_id = uuid.uuid4().hex[:12]
        job = jobs_dir() / film_id
        job.mkdir(parents=True, exist_ok=True)
        tier, notice = req.tier, None
        if tier == "hero":
            approval = (req.approval or "").strip()
            if approval:
                (job / "approval.txt").write_text(
                    f"{approval}\napproved via POST /films at {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
            if not (job / "approval.txt").is_file():
                tier = HERO_DOWNGRADE_TO
                notice = {"requested": "hero", "used": tier, "downgraded": True,
                          "reason": "Hero needs the human's approval (jobs/<id>/approval.txt; send "
                                    "`approval` with POST /films); this film renders at Standard"}
        db.create_film(film_id, req.prompt, tier)
        db.update_film(film_id, status="running")
        first = {"tier": notice} if notice else None
        if pipeline_mode() == "live":
            coro = pipeline.run_film(film_id, req.prompt, tier, bus, job=job,
                                     tiers=_TIERS if _TIERS is not None else load_tiers(),
                                     voice_name=app.state.voice_name, on_finish=on_finish, first_data=first,
                                     **({"voice": req.voice, "emotion": req.emotion}
                                        if req.voice or req.emotion else {}))
        else:
            coro = run_stub_pipeline(film_id, bus, on_finish=on_finish, first_data=first)
        task = asyncio.create_task(coro)
        tasks.add(task)
        by_film[film_id] = task
        task.add_done_callback(tasks.discard)
        task.add_done_callback(lambda t, fid=film_id: by_film.pop(fid, None))
        out = {"id": film_id, "events": f"/films/{film_id}/events", "tier": tier}
        if notice:
            out["tier_notice"] = notice
        if req.voice == "myvoice":
            out["voice"] = "myvoice"
            out["emotion"] = req.emotion or myvoice_api.myvoice.emotion_mode()
        return out

    @app.post("/films/{film_id}/cancel")
    async def cancel_film(film_id: str) -> dict:
        if not db.get_film(film_id):
            raise HTTPException(404, "film not found")
        task = by_film.get(film_id)
        if task is None or task.done():
            raise HTTPException(409, "film is not running")
        task.cancel()
        try:   # the pipeline publishes its terminal event and kills its render processes
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        return {"id": film_id, "cancelled": True}

    @app.post("/films/{film_id}/fallback")
    async def cut_to_fallback(film_id: str) -> dict:
        """The demo cut: stop the running film and serve the pre-rendered one, labelled as such (terminal
        event data.fallback true, data.fallback_label). 404 unknown film, 409 if the film is not running
        (already finished, or the stub pipeline), or there is no pre-rendered film to show."""
        if not db.get_film(film_id):
            raise HTTPException(404, "film not found")
        task = by_film.get(film_id)
        if task is None or task.done():
            raise HTTPException(409, "film is not running (already finished)")
        if pipeline_mode() != "live":
            raise HTTPException(409, "the manual cut needs the live pipeline")
        if pipeline.fallback_film(jobs_dir()) is None:
            raise HTTPException(409, "no pre-rendered film (run: python -m studio.fallback build)")
        if not pipeline.request_cut(film_id):
            raise HTTPException(409, "already cutting to the pre-rendered film")
        task.cancel()   # run_film sees the cut mark: kills its render processes, serves the film, one terminal event
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=10)
        except (asyncio.CancelledError, asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        pipeline.consume_cut(film_id)
        hist = bus.history(film_id)
        data = (hist[-1].get("data") or {}) if hist and hist[-1]["step"] == TERMINAL_STEP else {}
        return {"id": film_id, "cut": True, "fallback": data.get("fallback") is True,
                "fallback_label": data.get("fallback_label")}

    @app.get("/library")
    def library() -> dict:
        """Read-only list of finished films, story films and cuts under jobs/ (T-062)."""
        return {"items": list_library(jobs_dir())}

    @app.get("/films/{film_id}")
    async def get_film(film_id: str) -> dict:
        film = db.get_film(film_id)
        if not film:
            raise HTTPException(404, "film not found")
        return film

    @app.get("/films/{film_id}/events")
    async def film_events(film_id: str):
        film = db.get_film(film_id)
        if not film:
            raise HTTPException(404, "film not found")

        if not bus.history(film_id) and film["status"] in FINAL_STATUSES:
            async def stream():
                yield {"event": "step", "data": sse_json(terminal_from_row(film, jobs_dir() / film_id))}
        else:
            async def stream():
                async for ev in bus.subscribe(film_id):
                    yield {"event": "step", "data": sse_json(ev)}

        return EventSourceResponse(stream())

    app.include_router(myvoice_api.router)
    app.include_router(cut_api.router)   # T-064: /footage, /cuts (this machine only)
    app.include_router(reframe_api.router)   # POST /films/{id}/export: other screen shapes (this machine only)
    app.mount("/jobs", JobFiles(directory=jobs_dir(), check_dir=False), name="jobs")
    web = web_dir()
    if web.is_dir():
        app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


app = create_app()

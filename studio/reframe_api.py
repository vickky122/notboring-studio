"""POST /films/{id}/export: the finished film in another screen shape (this machine only).

The page's "Shape" dropdown calls this when a film finishes. Films are made 9:16; this puts the
finished film on a wider canvas with a blurred copy behind it (studio.reframe). Additive: it never
touches the live pipeline, runs only after a film exists, and never overwrites the source video.
"""
from __future__ import annotations

import asyncio
import re
import threading
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request

from studio import myvoice_api, reframe

FILM_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
SOURCES = ("final.mp4", "fallback.mp4")     # a finished film, else the pre-rendered one cut in with F
_locks: dict[str, threading.Lock] = {}
_guard = threading.Lock()


def require_local(request: Request) -> None:
    if not myvoice_api.is_local(request):
        raise HTTPException(403, "this runs on this machine only")


router = APIRouter(dependencies=[Depends(require_local)])


def _plain_file(p: Path, root: Path) -> bool:
    try:
        return p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


@router.post("/films/{film_id}/export")
async def export_film(film_id: str, request: Request) -> dict[str, Any]:
    from studio import main            # lazy: main imports this module
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(422, "the body must be JSON") from None
    fmt = body.get("format") if isinstance(body, dict) else None
    if fmt not in reframe.FORMATS:
        raise HTTPException(400, f"format: one of {', '.join(reframe.FORMATS)} (9:16 is the native shape)")
    if not FILM_ID_RE.match(film_id) or ".." in film_id:
        raise HTTPException(404, "no such film")
    root = main.jobs_dir()
    src = next((root / film_id / n for n in SOURCES if _plain_file(root / film_id / n, root)), None)
    if src is None:
        raise HTTPException(404, "this film has no finished video yet")
    out = reframe.default_out(src, fmt)
    with _guard:
        lock = _locks.setdefault(str(out), threading.Lock())

    def work() -> Path:
        with lock:                                           # two clicks never run two ffmpegs on one file
            if out.is_file() and out.stat().st_mtime >= src.stat().st_mtime:
                return out
            return reframe.reframe(src, fmt, out)

    try:
        done = await asyncio.to_thread(work)
    except reframe.ReframeError as e:
        raise HTTPException(500, str(e)) from None
    w, h = reframe.FORMATS[fmt]
    return {"format": fmt, "width": w, "height": h, "source": src.name,
            "video_url": f"/jobs/{quote(film_id)}/{quote(done.name)}"}

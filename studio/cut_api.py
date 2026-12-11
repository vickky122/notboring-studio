"""The video editor on the page (T-064): footage in, a cut out. Thin HTTP layer over studio.cut.

  GET  /footage                 the presenter's own clips in jobs/_footage: {items: [{name, source, seconds, size, poster_url}]}
  GET  /footage/{name}/poster   one frame of that clip (jpeg, made once, kept in jobs/_footage/.posters/)
  POST /footage                 multipart, ONE video file (.mov .mp4 .m4v .webm, 300 MB cap) -> saved in jobs/_footage
  POST /cuts                    {name, segments: [{source, in?, out?, fit?, caption?, mute?}], dip_to_black?}
                                or {name, ask: "plain instruction", films: [library ids]}  (+ plan_only: true = no render)
                                -> {id, status, plan}; the render runs in a worker thread, one at a time
  GET  /cuts/{id}               {id, status: running | done | failed, video_url, seconds, lufs, plan, error}

`source` on the wire is always relative to the jobs folder: "_footage/<file>" (real footage) or a job
folder name such as "sb_hackfilm_p1_en" or "cut_cold_open" (its final.mp4). Anything else is a 400; studio.cut
then resolves every path again and refuses whatever leaves jobs/.

Every route answers only requests made on this machine (myvoice_api.is_local): the footage is the
presenter's own camera files and never leaves the Mac. This is camera footage, not a voice sample:
nothing here touches jobs/_myvoice or the My voice rules. The multipart body is parsed here (one file
part, streamed to disk) so the server needs no extra package.
"""
from __future__ import annotations

import asyncio
import json
import mmap
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from studio import cut, myvoice_api

LOCAL_ONLY = "the editor routes answer only requests made on this machine (http://127.0.0.1 or http://localhost)"
VIDEO_EXTS = (".mov", ".mp4", ".m4v", ".webm")
MAX_UPLOAD_BYTES = 300 * 1024 * 1024
POSTER_DIR = ".posters"
POSTER_AT = 0.3                                  # a frame at about 30 % of the duration
FOOTAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
MAX_ASK_CHARS = 1000
MAX_FILMS = 24

_lock = threading.Lock()
_cuts: dict[str, dict[str, Any]] = {}            # id -> state, this process only


def require_local(request: Request) -> None:
    if not myvoice_api.is_local(request):
        raise HTTPException(403, LOCAL_ONLY)


router = APIRouter(dependencies=[Depends(require_local)])


# ---------------------------------------------------------------- paths

def footage_dir() -> Path:
    return cut.jobs_root() / cut.FOOTAGE_DIR


def footage_file(name: str) -> Path:
    """jobs/_footage/<name> for a plain file name with a video extension that really lives there."""
    if not FOOTAGE_NAME_RE.match(name or "") or ".." in name or Path(name).suffix.lower() not in VIDEO_EXTS:
        raise HTTPException(404, "no such clip")
    root = footage_dir()
    p = root / name
    try:
        ok = p.is_file() and not p.is_symlink() and p.resolve().parent == root.resolve()
    except OSError:
        ok = False
    if not ok:
        raise HTTPException(404, "no such clip")
    return p


def wire_source(raw: Any, what: str) -> Path:
    """A `source` from the page -> an absolute path under jobs/. Only "_footage/<file>" or a job folder name."""
    if not isinstance(raw, str):
        raise HTTPException(400, f"{what}: source must be text")
    parts = raw.strip().strip("/").split("/")
    root = cut.jobs_root()
    if len(parts) == 2 and parts[0] == cut.FOOTAGE_DIR and FOOTAGE_NAME_RE.match(parts[1]) and ".." not in parts[1]:
        return root / cut.FOOTAGE_DIR / parts[1]
    if len(parts) == 1 and JOB_ID_RE.match(parts[0]) and ".." not in parts[0]:
        return root / parts[0]
    raise HTTPException(400, f"{what}: source {raw!r} must be \"_footage/<file>\" or a film or cut id from the Library")


def to_wire(path: str | Path) -> str:
    """An absolute source path -> the wire form (relative to jobs/)."""
    try:
        return Path(path).resolve().relative_to(cut.jobs_root()).as_posix()
    except (ValueError, OSError):
        return Path(path).name


def wire_plan(edl: dict[str, Any]) -> dict[str, Any]:
    root = cut.jobs_root()
    segs = []
    for s in edl.get("segments") or []:
        seg = {k: v for k, v in s.items() if v is not None}
        seg["source"] = to_wire(s["source"])
        seg["kind"] = "real" if seg["source"].startswith(cut.FOOTAGE_DIR + "/") else "ai"
        segs.append(seg)
    return {"name": edl.get("name"), "dip_to_black": bool(edl.get("dip_to_black")), "segments": segs}


# ---------------------------------------------------------------- frames

def grab_frame(video: Path, out: Path, seconds: float | None = None) -> bool:
    """One jpeg frame at about 30 % of the clip. False (and no file) if ffmpeg cannot do it."""
    try:
        if seconds is None:
            seconds = cut.probe_source(video)["seconds"]
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp.jpg")
        p = subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{max(0.0, seconds * POSTER_AT):.3f}", "-i", str(video),
                            "-frames:v", "1", "-vf", "scale=-2:640", "-q:v", "4", str(tmp)],
                           capture_output=True, timeout=60)
        if p.returncode != 0 or not tmp.is_file() or tmp.stat().st_size == 0:
            tmp.unlink(missing_ok=True)
            return False
        os.replace(tmp, out)
        return True
    except Exception:  # noqa: BLE001  a poster is a nicety, never a failure
        return False


# ---------------------------------------------------------------- footage

def list_footage() -> list[dict[str, Any]]:
    root = footage_dir()
    items = []
    try:
        files = sorted(root.iterdir())
    except OSError:
        return []
    for f in files:
        try:
            if f.name.startswith(".") or f.is_symlink() or not f.is_file() or f.suffix.lower() not in VIDEO_EXTS:
                continue
            if not FOOTAGE_NAME_RE.match(f.name):
                continue
            info = cut.probe_source(f)
            st = f.stat()
            items.append((st.st_mtime, {
                "name": f.name, "source": f"{cut.FOOTAGE_DIR}/{f.name}", "kind": "real",
                "seconds": round(info["seconds"], 2), "size": st.st_size,
                "orientation": cut.orientation(info), "has_audio": info["has_audio"],
                "poster_url": f"/footage/{quote(f.name)}/poster"}))
        except Exception:  # noqa: BLE001  an unreadable file is skipped
            continue
    items.sort(key=lambda it: (-it[0], it[1]["name"]))
    return [it[1] for it in items]


@router.get("/footage")
def get_footage() -> dict:
    return {"items": list_footage(), "max_bytes": MAX_UPLOAD_BYTES, "extensions": list(VIDEO_EXTS)}


@router.get("/footage/{name}/poster")
def footage_poster(name: str):
    video = footage_file(name)
    poster = footage_dir() / POSTER_DIR / (name + ".jpg")
    try:
        fresh = poster.is_file() and poster.stat().st_mtime >= video.stat().st_mtime
    except OSError:
        fresh = False
    if not fresh and not grab_frame(video, poster):
        raise HTTPException(404, "no frame for this clip")
    return FileResponse(poster, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


def safe_name(filename: str) -> str:
    """A file name the page sent -> a safe one for jobs/_footage (extension checked, folders dropped)."""
    base = (filename or "").replace("\\", "/").split("/")[-1].strip()
    ext = Path(base).suffix.lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(415, f"only {' '.join(VIDEO_EXTS)} files are accepted")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", Path(base).stem).strip("_")[:60] or "clip"
    if not stem[0].isalnum():
        stem = "clip_" + stem.lstrip("_-")
    return stem + ext


def free_name(root: Path, name: str) -> Path:
    p = root / name
    n = 2
    while p.exists() or os.path.lexists(p):
        p = root / f"{Path(name).stem}_{n}{Path(name).suffix}"
        n += 1
    return p


def split_single_part(raw: Path, boundary: bytes) -> tuple[str, int, int]:
    """(filename, start, end) of the one file part in a multipart/form-data body saved at `raw`."""
    size = raw.stat().st_size
    if size == 0:
        raise HTTPException(400, "empty upload")
    with open(raw, "rb") as fh, mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ) as m:
        delim = b"--" + boundary
        first = m.find(delim)
        head_end = m.find(b"\r\n\r\n", first) if first >= 0 else -1
        if first < 0 or head_end < 0 or head_end - first > 8192:
            raise HTTPException(400, "not a multipart upload with one file")
        headers = m[first:head_end].decode("utf-8", "replace")
        fn = re.search(r'filename\*?="?([^";\r\n]*)"?', headers, flags=re.I)
        if not fn or not fn.group(1).strip():
            raise HTTPException(400, "the upload has no file (field with a filename)")
        start = head_end + 4
        end = m.find(b"\r\n" + delim, start)
        if end < 0:
            raise HTTPException(400, "the upload was cut short")
        rest = m.find(b'filename', end)
        if rest >= 0:
            raise HTTPException(400, "send one file per upload")
        return fn.group(1).strip(), start, end


@router.post("/footage", status_code=201)
async def post_footage(request: Request) -> dict:
    ctype = request.headers.get("content-type", "")
    m = re.match(r'multipart/form-data;.*boundary="?([^";]+)"?', ctype, flags=re.I)
    if not m:
        raise HTTPException(415, "send the clip as multipart/form-data with one video file")
    declared = request.headers.get("content-length")
    limit = MAX_UPLOAD_BYTES
    if declared and declared.isdigit() and int(declared) > limit + 65536:
        raise HTTPException(413, f"the clip is larger than {limit // (1024 * 1024)} MB")
    root = footage_dir()
    if root.is_symlink():
        raise HTTPException(500, "jobs/_footage is a symlink; refusing")
    root.mkdir(parents=True, exist_ok=True)
    raw = root / f".upload_{os.getpid()}_{time.monotonic_ns()}.part"
    try:
        total = 0
        with open(raw, "wb") as fh:
            async for chunk in request.stream():
                total += len(chunk)
                if total > limit + 65536:
                    raise HTTPException(413, f"the clip is larger than {limit // (1024 * 1024)} MB")
                fh.write(chunk)
        filename, start, end = split_single_part(raw, m.group(1).encode())
        name = safe_name(filename)
        if end - start > limit:
            raise HTTPException(413, f"the clip is larger than {limit // (1024 * 1024)} MB")
        if end - start <= 0:
            raise HTTPException(400, "the file is empty")
        dest = free_name(root, name)
        with open(raw, "rb") as src, open(dest, "wb") as out:
            src.seek(start)
            left = end - start
            while left > 0:
                buf = src.read(min(1 << 20, left))
                if not buf:
                    break
                out.write(buf)
                left -= len(buf)
        try:
            info = await asyncio.to_thread(cut.probe_source, dest)
        except cut.CutError as e:
            dest.unlink(missing_ok=True)
            raise HTTPException(400, f"not a video this studio can read ({dest.name} could not be opened). Try an .mp4 or .mov.") from None
    finally:
        raw.unlink(missing_ok=True)
    return {"name": dest.name, "source": f"{cut.FOOTAGE_DIR}/{dest.name}", "kind": "real",
            "seconds": round(info["seconds"], 2), "size": dest.stat().st_size,
            "orientation": cut.orientation(info), "has_audio": info["has_audio"],
            "poster_url": f"/footage/{quote(dest.name)}/poster"}


# ---------------------------------------------------------------- cuts

def cut_dir(cut_id: str) -> Path:
    return cut.jobs_root() / cut_id


def build_edl(body: dict[str, Any]) -> dict[str, Any]:
    """The page's segments -> an edit list with absolute sources (validated by studio.cut later)."""
    segs = body.get("segments")
    if not isinstance(segs, list) or not segs:
        raise HTTPException(400, "segments: give at least one")
    out = []
    for i, s in enumerate(segs):
        if not isinstance(s, dict):
            raise HTTPException(400, f"segment {i + 1}: must be an object")
        seg: dict[str, Any] = {"source": str(wire_source(s.get("source"), f"segment {i + 1}"))}
        for key in ("in", "out", "fit", "caption", "mute"):
            if s.get(key) is not None and s.get(key) != "":
                seg[key] = s[key]
        out.append(seg)
    edl: dict[str, Any] = {"segments": out}
    if body.get("dip_to_black"):
        edl["dip_to_black"] = True
    return edl


def ask_for_edl(body: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    ask = body.get("ask")
    if not isinstance(ask, str) or not ask.strip():
        raise HTTPException(400, "ask: say what the cut should be")
    if len(ask) > MAX_ASK_CHARS:
        raise HTTPException(400, f"ask: {MAX_ASK_CHARS} characters at most")
    films = body.get("films") or []
    if not isinstance(films, list) or len(films) > MAX_FILMS:
        raise HTTPException(400, f"films: a list of at most {MAX_FILMS} Library ids")
    paths = []
    for f in films:
        p = wire_source(f, "films")
        if p.parent != cut.jobs_root():
            raise HTTPException(400, "films: Library ids only")
        paths.append(p)
    foot = footage_dir()
    return cut.ask_edl(ask.strip(), foot if foot.is_dir() else None, paths, meta=meta)


def _render(cut_id: str, edl: dict[str, Any]) -> None:
    state = _cuts[cut_id]
    try:
        qc = cut.render_cut(edl, log=lambda *_: None)
        final = Path(qc["final"])
        grab_frame(final, final.parent / "poster.jpg", qc.get("seconds"))
        state.update(status="done" if qc.get("ok") else "failed", seconds=qc.get("seconds"), lufs=qc.get("lufs"),
                     video_url=f"/jobs/{quote(cut_id)}/final.mp4",
                     real_seconds=qc.get("real_seconds"), ai_seconds=qc.get("ai_seconds"),
                     error=None if qc.get("ok") else "the cut rendered but failed its checks (see qc.json)")
    except Exception as e:  # noqa: BLE001  the page shows the reason
        state.update(status="failed", error=str(e) or type(e).__name__)
    finally:
        state["finished"] = time.time()


@router.post("/cuts", status_code=201)
async def post_cut(request: Request) -> dict:
    try:
        body = json.loads(await request.body() or b"{}")
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "the body must be JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(422, "the body must be a JSON object")
    name = body.get("name")
    if not isinstance(name, str) or not cut.NAME_RE.match(name) or ".." in name:
        raise HTTPException(400, "name: letters, digits, _ . - only (61 characters at most)")
    cut_id = f"cut_{name}"
    meta: dict[str, Any] = {}
    try:
        if "segments" in body:
            edl = build_edl(body)
        else:
            edl = await asyncio.to_thread(ask_for_edl, body, meta)
        edl["name"] = name
        edl = cut.validate_edl(edl)
        await asyncio.to_thread(cut.plan_segments, edl)        # every source exists, inside jobs/, times in range
    except cut.CutError as e:
        raise HTTPException(400, str(e)) from None
    plan = wire_plan(edl)
    if meta.get("provider"):
        plan["planned_by"] = meta["provider"]
    if body.get("plan_only"):
        return {"id": cut_id, "status": "planned", "plan": plan}
    with _lock:
        if any(c["status"] == "running" for c in _cuts.values()):
            raise HTTPException(409, "the editor is already making a cut; wait for it")
        # never overwrite a finished cut (the pre-made demo cuts live here too); a failed one may be retried
        if cut_dir(cut_id).exists() and _cuts.get(cut_id, {}).get("status") != "failed":
            raise HTTPException(409, "a cut with this name already exists; pick another name")
        _cuts[cut_id] = {"id": cut_id, "status": "running", "plan": plan, "video_url": None, "seconds": None,
                         "lufs": None, "error": None, "started": time.time()}
    threading.Thread(target=_render, args=(cut_id, edl), name=f"cut-{name}", daemon=True).start()
    return {"id": cut_id, "status": "running", "plan": plan}


@router.get("/cuts/{cut_id}")
def get_cut(cut_id: str) -> dict:
    if not JOB_ID_RE.match(cut_id) or not cut_id.startswith("cut_") or ".." in cut_id:
        raise HTTPException(404, "no such cut")
    state = _cuts.get(cut_id)
    if state:
        return {k: state.get(k) for k in ("id", "status", "video_url", "seconds", "lufs", "plan", "error",
                                          "real_seconds", "ai_seconds")}
    d = cut_dir(cut_id)
    final = d / "final.mp4"
    try:
        on_disk = final.is_file() and not final.is_symlink() and not d.is_symlink()
    except OSError:
        on_disk = False
    if not on_disk:
        raise HTTPException(404, "no such cut")

    def read(name: str) -> dict:
        try:
            j = json.loads((d / name).read_text())
            return j if isinstance(j, dict) else {}
        except (OSError, ValueError):
            return {}
    qc, edl = read("qc.json"), read("edl.json")
    ok = qc.get("ok") is True          # after a restart only a cut that passed its checks counts as done
    return {"id": cut_id, "status": "done" if ok else "failed",
            "video_url": f"/jobs/{quote(cut_id)}/final.mp4" if ok else None,
            "seconds": qc.get("seconds"), "lufs": qc.get("lufs"), "plan": wire_plan(edl) if edl.get("segments") else None,
            "error": None if ok else "the cut did not pass its checks (see qc.json), or never finished",
            "real_seconds": qc.get("real_seconds"), "ai_seconds": qc.get("ai_seconds")}

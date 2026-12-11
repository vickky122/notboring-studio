"""Sample films + the pre-rendered fallback film (T-023).

The demo must never blank: if the live film fails (or is not done at the cut), the dashboard plays a
labelled film made earlier ("Pre-rendered earlier today"), never passed off as live.

Regenerate the films (jobs/ is gitignored, film files are NOT committed):

    python -m studio.fallback build                    # samples 01, 02, 03, offline (STUB_AGENTS=1, no model calls)
    python -m studio.fallback build --sample 02        # one sample
    python -m studio.fallback build --live             # LLM_PROVIDER=auto (claude_cli here): real Writer/Director/Critic
    python -m studio.fallback build --choose 03        # which sample becomes jobs/_fallback/final.mp4 (default 02)
    python -m studio.fallback check                    # exit 1 unless every film plays, is labelled, LUFS -15.3 +/- 0.5

Sample 04 (presenter) is NOT built: it is kept out of the demo.

Each sample is rendered by the real chain, studio.pipeline.run_film (the coroutine POST /films starts),
in-process, as a Draft film (the live demo tier, 30-40 s), with FALLBACK_FILM pointed at nothing so a
failed render can never "succeed" by copying an older fallback. Every external call goes through the
cache in jobs/_cache (AUTEUR_CACHE_DIR): Kokoro per-line audio and the Claude agents' JSON; a second
build reuses them (build prints the new cache files, 0 on a repeat, and the wall time of both runs;
jobs/_cache/fallback/<sample>.json keeps the numbers).

Output (all under jobs/_fallback/, gitignored):
    final.mp4, poster.jpg, meta.json      the chosen fallback; pipeline.fallback_film() finds it with no env var
    <sample>/final.mp4, poster.jpg, meta.json, + the film's work files (script, shots, cost, qc)
meta.json = {sample, built_at, stub, seconds, lufs, rejects, title, label: "Pre-rendered earlier today", ...}

Serving it: pipeline.run_film already copies the fallback film into jobs/<id>/final.mp4 when Voice or the
Editor cannot finish. use_fallback(job) is the same copy plus poster, title and the banner label
(data.fallback_label); POST /films/{id}/fallback (the manual cut) goes through the same path (T-038).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent

LABEL = "Pre-rendered earlier today"
SAMPLE_FILES = {"01": "samples/01-charging.md", "02": "samples/02-upi.md", "03": "samples/03-chai-brand.md"}
FORBIDDEN = {"04": "sample 04 (presenter) is a presenter-only sample kept out of the demo; it is never built"}
DEFAULT_CHOSEN = "02"            # docs/DEMO.md: the safest sample
TIER = "draft"                   # the live demo tier; the fallback must look like the live film
LUFS_TARGET = -15.3
LUFS_TOL = 0.5
PLAY_MIN_SECONDS = 5.0
FRAME_RATIO = (9, 16)
LABEL_BOX = (0.044, 0.035, 0.33, 0.069)    # AI-generated pill (studio/render/captions.py render_branding), x0 y0 x1 y1


# ---------------------------------------------------------------- paths

def jobs_dir() -> Path:
    return Path(os.environ.get("AUTEUR_JOBS_DIR") or REPO_ROOT / "jobs")


def fallback_dir(jobs: Path | None = None) -> Path:
    return (jobs or jobs_dir()) / "_fallback"


def cache_dir(jobs: Path | None = None) -> Path:
    return Path(os.environ.get("AUTEUR_CACHE_DIR") or (jobs or jobs_dir()) / "_cache")


def sample_ids(which: str) -> list[str]:
    """'all' or '01'|'02'|'03' (comma separated) -> ids. Sample 04 is refused."""
    ids = list(SAMPLE_FILES) if which == "all" else [s.strip() for s in which.split(",") if s.strip()]
    for s in ids:
        if s in FORBIDDEN:
            raise ValueError(FORBIDDEN[s])
        if s not in SAMPLE_FILES:
            raise ValueError(f"unknown sample {s!r}; expected one of {sorted(SAMPLE_FILES)} or 'all'")
    return ids


def sample_brief(sample: str) -> dict[str, Any]:
    """Prompt + title line of samples/<file>.md (the same prompt a presenter would type)."""
    from studio.agents.writer import parse_sample
    path = REPO_ROOT / SAMPLE_FILES[sample]
    brief = parse_sample(path)
    brief["heading"] = path.read_text().splitlines()[0].lstrip("# ").strip()
    return brief


# ---------------------------------------------------------------- building

@contextlib.contextmanager
def build_env(live: bool) -> Iterator[None]:
    """Env for a build run, restored afterwards. Offline: STUB_AGENTS=1 + HF hub offline (Kokoro uses its
    cached weights). Live: STUB_AGENTS unset, LLM_PROVIDER=auto (claude_cli here). Either way
    FALLBACK_FILM points at nothing so a broken render fails the build instead of copying an old film."""
    old = dict(os.environ)
    try:
        os.environ["FALLBACK_FILM"] = str(Path(os.devnull).parent / "no-fallback-while-building.mp4")
        if live:
            os.environ.pop("STUB_AGENTS", None)
            os.environ.setdefault("LLM_PROVIDER", "auto")
        else:
            os.environ["STUB_AGENTS"] = "1"
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        yield
    finally:
        os.environ.clear()
        os.environ.update(old)


def cache_files(cache: Path) -> set[str]:
    """Cache entries (relative paths); the build manifests and the spend ledger are not cache."""
    if not cache.is_dir():
        return set()
    return {str(p.relative_to(cache)) for p in cache.rglob("*")
            if p.is_file() and p.relative_to(cache).parts[0] != "fallback" and p.name != "spend.json"}


async def _run(film_id: str, prompt: str, job: Path) -> list[dict[str, Any]]:
    from studio import pipeline, providers
    from studio.events import EventBus
    from studio.providers.tiers import load_tiers
    tiers = load_tiers()
    providers.set_tiers(tiers)
    bus = EventBus()
    await pipeline.run_film(film_id, prompt, TIER, bus, job=job, tiers=tiers, voice_name=None)
    return bus.history(film_id)


def build_sample(sample: str, *, live: bool = False, jobs: Path | None = None,
                 log=print) -> dict[str, Any]:
    """Render one sample through run_film into jobs/_fallback/<sample>/ and write meta.json.
    The old film stays in place until the new one is complete. Raises RuntimeError if the film failed
    or ended on the pre-rendered fallback."""
    jobs = jobs or jobs_dir()
    brief = sample_brief(sample)
    out = fallback_dir(jobs) / sample
    work = fallback_dir(jobs) / f"{sample}.building"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    cache = cache_dir(jobs)
    before = cache_files(cache)
    t0 = time.monotonic()
    with build_env(live):
        events = asyncio.run(_run(f"fallback-{sample}", brief["prompt"], work))
    wall = round(time.monotonic() - t0, 2)
    term = events[-1] if events else {}
    data = term.get("data") or {}
    if term.get("step") != "film" or term.get("status") != "done" or data.get("fallback"):
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError(f"sample {sample}: film did not finish cleanly: {term.get('status')} "
                           f"{data.get('error') or ''} (fallback={data.get('fallback')})")
    final = work / "final.mp4"
    if not final.is_file():
        raise RuntimeError(f"sample {sample}: the pipeline reported done but wrote no final.mp4")
    ensure_poster(final, work / "poster.jpg")
    qc = data.get("qc") or {}
    new_cache = sorted(cache_files(cache) - before)
    meta = {
        "sample": sample, "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stub": bool(data.get("stub")), "seconds": data.get("film_seconds"), "lufs": qc.get("lufs"),
        "rejects": data.get("rejects"), "title": data.get("title"), "label": LABEL,
        "prompt": brief["prompt"], "tier": TIER, "flagged_shots": data.get("flagged_shots"),
        "fallbacks": data.get("fallbacks"), "build_wall_seconds": wall, "cache_new_files": len(new_cache),
    }
    (work / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    shutil.rmtree(out, ignore_errors=True)
    work.rename(out)
    manifest = cache / "fallback" / f"{sample}.json"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    prev = _read_json(manifest) or {}
    runs = (prev.get("runs") or [])[-4:] + [{"built_at": meta["built_at"], "stub": meta["stub"], "wall_seconds": wall,
                                              "cache_new_files": len(new_cache)}]
    manifest.write_text(json.dumps({"sample": sample, "runs": runs}, indent=1))
    log(f"built {sample}: {meta['title']!r} {meta['seconds']} s, LUFS {meta['lufs']}, rejects {meta['rejects']}, "
        f"{wall} s wall, cache +{len(new_cache)} files" + (" (reused: nothing new cached)" if prev and not new_cache else ""))
    return meta


def ensure_poster(video: Path, poster: Path) -> None:
    if poster.is_file():
        return
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", str(video), "-frames:v", "1", "-q:v", "3",
                    str(poster)], capture_output=True)


def choose(sample: str, jobs: Path | None = None) -> Path:
    """Make jobs/_fallback/<sample>/ the fallback film the pipeline finds (jobs/_fallback/final.mp4).
    The id must be one of SAMPLE_FILES (04 and path tricks like '../x' are ValueError, whoever calls)."""
    if sample in FORBIDDEN:
        raise ValueError(FORBIDDEN[sample])
    if not isinstance(sample, str) or sample not in SAMPLE_FILES:
        raise ValueError(f"cannot choose {sample!r}: pick one of {sorted(SAMPLE_FILES)}")
    base = fallback_dir(jobs)
    src = base / sample
    if not (src / "final.mp4").is_file() or (src / "final.mp4").stat().st_size == 0:
        raise FileNotFoundError(f"{src / 'final.mp4'} is not built; run: python -m studio.fallback build --sample {sample}")
    for name in ("final.mp4", "poster.jpg", "meta.json"):
        if (src / name).is_file():
            tmp = base / f".{name}.new"
            shutil.copyfile(src / name, tmp)
            os.replace(tmp, base / name)
    return base / "final.mp4"


# ---------------------------------------------------------------- serving the fallback

def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def use_fallback(job: Path, jobs: Path | None = None, video_name: str = "final.mp4",
                 poster_name: str = "poster.jpg") -> dict[str, Any] | None:
    """Copy the pre-rendered film (+ poster) into job/ and return the terminal-event data for it, or None when
    there is no fallback film. data = {video_url, poster_url, title, film_seconds, fallback: True,
    fallback_label: 'Pre-rendered earlier today', fallback_sample, stub}. Honours FALLBACK_FILM like
    pipeline.fallback_film (default jobs/_fallback/final.mp4). URLs are /jobs/<job name>/..."""
    from studio import pipeline
    jobs = jobs or Path(job).parent
    src = pipeline.fallback_film(jobs)
    if src is None:
        return None
    job = Path(job)
    job.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, job / video_name)
    poster = None
    if (src.parent / "poster.jpg").is_file():
        shutil.copyfile(src.parent / "poster.jpg", job / poster_name)
        poster = f"/jobs/{job.name}/{poster_name}"
    meta = _read_json(src.parent / "meta.json") or {}
    return {"video_url": f"/jobs/{job.name}/{video_name}", "poster_url": poster, "title": meta.get("title"),
            "film_seconds": meta.get("seconds"), "fallback": True, "fallback_label": meta.get("label") or LABEL,
            "fallback_sample": meta.get("sample"), "stub": meta.get("stub")}


# ---------------------------------------------------------------- checking

def _frame(video: Path, t: float):
    from PIL import Image
    import io
    p = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                        "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True)
    if p.returncode or not p.stdout:
        raise RuntimeError(f"cannot decode a frame at {t:.1f} s")
    return Image.open(io.BytesIO(p.stdout)).convert("RGB")


def label_present(frame) -> bool:
    """The AI-generated pill: a dark rounded box with white text, top left. Crop the pill's box and look for
    both its dark fill and its white lettering."""
    import numpy as np
    w, h = frame.size
    x0, y0, x1, y1 = LABEL_BOX
    crop = np.asarray(frame.crop((round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))).convert("L"),
                      dtype=np.float32)
    if crop.size == 0:
        return False
    return bool((crop > 235).mean() >= 0.03 and (crop < 70).mean() >= 0.25)


def check_film(video: Path) -> tuple[list[str], dict[str, Any]]:
    """Problems (empty = OK) + facts for one film file."""
    from studio.render import assemble as av
    problems: list[str] = []
    facts: dict[str, Any] = {}
    if not video.is_file():
        return [f"missing {video}"], facts
    if video.stat().st_size == 0:
        return [f"empty {video} (0 bytes)"], facts
    try:
        info = av.probe(video)
    except Exception as e:  # noqa: BLE001 - ffprobe failure = does not play
        return [f"does not play (ffprobe: {str(e)[:120]})"], facts
    facts.update(seconds=info["duration"], size=f"{info['width']}x{info['height']}")
    if info["duration"] < PLAY_MIN_SECONDS or info["frames"] < 1:
        problems.append(f"too short ({info['duration']} s)")
    if info["audio_codec"] is None:
        problems.append("no audio track")
    if abs(info["width"] / info["height"] - FRAME_RATIO[0] / FRAME_RATIO[1]) > 0.01:
        problems.append(f"not 9:16 ({info['width']}x{info['height']})")
    try:
        lufs = av.measure_lufs(video)["lufs"]
        facts["lufs"] = lufs
        if abs(lufs - LUFS_TARGET) > LUFS_TOL:
            problems.append(f"LUFS {lufs} outside {LUFS_TARGET} +/- {LUFS_TOL}")
    except Exception as e:  # noqa: BLE001
        problems.append(f"LUFS not measurable ({str(e)[:80]})")
    try:
        d = info["duration"]
        hits = [label_present(_frame(video, t)) for t in (0.5, d / 2, max(0.5, d - 0.8))]
        facts["label"] = f"{sum(hits)}/3"
        if not all(hits):
            problems.append(f"AI label missing on {3 - sum(hits)} of 3 frames")
    except Exception as e:  # noqa: BLE001
        problems.append(f"label frames not readable ({str(e)[:80]})")
    return problems, facts


def check_sample(base: Path) -> tuple[list[str], dict[str, Any]]:
    """base = jobs/_fallback or jobs/_fallback/<sample>."""
    problems: list[str] = []
    for name in ("poster.jpg", "meta.json"):
        if not (base / name).is_file():
            problems.append(f"missing {name}")
    fp, facts = check_film(base / "final.mp4")
    problems += fp
    meta = _read_json(base / "meta.json")
    if isinstance(meta, dict):
        facts.update(stub=meta.get("stub"), title=meta.get("title"), rejects=meta.get("rejects"))
        if meta.get("label") != LABEL:
            problems.append(f"meta label {meta.get('label')!r} != {LABEL!r}")
        for k in ("sample", "built_at", "stub", "seconds", "lufs", "rejects", "title"):
            if k not in meta:
                problems.append(f"meta.json lacks {k}")
    elif (base / "meta.json").is_file():
        problems.append("meta.json is not valid JSON")
    return problems, facts


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def check(jobs: Path | None = None, log=print) -> bool:
    """One line per film (01, 02, 03, and the chosen jobs/_fallback itself). True only if all pass."""
    base = fallback_dir(jobs)
    ok = True
    rows = [(s, base / s) for s in SAMPLE_FILES] + [("fallback", base)]
    for name, path in rows:
        problems, facts = check_sample(path)
        if name == "fallback" and not problems:
            meta = _read_json(base / "meta.json") or {}
            src = base / str(meta.get("sample")) / "final.mp4"
            if not src.is_file() or _sha(src) != _sha(base / "final.mp4"):
                problems.append(f"final.mp4 is not the built sample {meta.get('sample')!r}")
        ok &= not problems
        f = facts
        bits = [f"{f.get('seconds', '?')} s", f"{f.get('size', '?')}", f"LUFS {f.get('lufs', '?')}",
                f"label {f.get('label', '?')}", f"stub={f.get('stub')}", f"rejects={f.get('rejects')}",
                f"title={f.get('title')!r}"]
        log(f"{name:9s} {'OK  ' if not problems else 'FAIL'} " + " | ".join(bits)
            + ("" if not problems else "  <- " + "; ".join(problems)))
    return bool(ok)


# ---------------------------------------------------------------- CLI

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.fallback", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="render sample films through the real pipeline")
    b.add_argument("--sample", default="all", help="01 | 02 | 03 | all (default). 04 is refused")
    b.add_argument("--live", action="store_true", help="real model calls (LLM_PROVIDER=auto); default is offline STUB_AGENTS=1")
    b.add_argument("--choose", default=DEFAULT_CHOSEN, help=f"sample that becomes jobs/_fallback/final.mp4 (default {DEFAULT_CHOSEN})")
    sub.add_parser("check", help="verify the built films; exit 1 if any fails")
    args = ap.parse_args(argv)
    if args.cmd == "check":
        return 0 if check() else 1
    try:
        ids = sample_ids(args.sample)
        if args.choose in FORBIDDEN or args.choose not in SAMPLE_FILES:
            raise ValueError(f"cannot choose {args.choose!r}: pick one of {sorted(SAMPLE_FILES)}")
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    failed = 0
    for s in ids:
        try:
            build_sample(s, live=args.live)
        except Exception as e:  # noqa: BLE001 - keep building the others
            failed += 1
            print(f"build {s} FAILED: {e}", file=sys.stderr)
    if args.choose in ids and (fallback_dir() / args.choose / "final.mp4").is_file():
        print(f"fallback film: {choose(args.choose)} (sample {args.choose})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())

"""Smoke film (T-009, gate G1): `python -m studio.smoke`.

Hard-coded 5-line script -> Voice (run_voice: Kokoro if installed, else macOS say)
-> hard-coded shots on kits/office, cut to the MEASURED voice timeline by the Director's
timing code (time_shots: cuts in the middle of each pause, every shot 2.5-5 s)
-> render (RENDER_PROCS parallel three_runner processes on contiguous frame ranges)
-> Editor (final.mp4: captions, AI label, watermark, limiter + loudnorm) in jobs/smoke-<ts>/.

No network: STUB_AGENTS=1 and the Hugging Face hub is put in offline mode (Kokoro loads
its cached weights). Writes jobs/<id>/cost.json (INR 0, wall time + fps per step).
Prints the final.mp4 path, duration and LUFS; exits 0 only when the Editor's QC is ok.

    python -m studio.smoke [--procs 4] [--jobs-dir jobs] [--width 720 --height 1280 --fps 24]
"""
from __future__ import annotations

import os

os.environ.setdefault("STUB_AGENTS", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")

import argparse  # noqa: E402
import json  # noqa: E402
import math  # noqa: E402
import shutil  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from datetime import datetime  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

from studio import pipeline  # noqa: E402
from studio.agents import editor  # noqa: E402
from studio.agents.director import check_shots, time_shots  # noqa: E402
from studio.agents.voice import run_voice  # noqa: E402
from studio.providers import get_voice_provider  # noqa: E402
from studio.providers.base import VoiceProvider  # noqa: E402
from studio.providers.tiers import load_tiers  # noqa: E402
from studio.render import assemble as av  # noqa: E402
from studio.schemas.validate import check_shots_timeline, validate  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER = REPO_ROOT / "studio" / "render" / "three_runner.mjs"
KIT = REPO_ROOT / "kits" / "office"
RENDER_PROCS = 4          # docs/decisions.md (T-030 bench: 38 fps at 720x1280)
RUNNER_TIMEOUT_S = 300

SCRIPT: dict[str, Any] = {
    "title": "Smoke film: the 9 AM deadline",
    "language": "en",
    "genre": "comedy",
    "target_seconds": 20,
    "punchline_card": None,
    "lines": [
        {"id": 1, "beat": "hook", "scene_break": False, "headline": "9 AM deadline. *2%* brain.",
         "text": "A deadline at 9 AM, and a brain running at 2 percent battery."},
        {"id": 2, "beat": "sting", "scene_break": False, "headline": None,
         "text": "It is 11 PM, and the report still has 3 empty slides."},
        {"id": 3, "beat": "open_loop", "scene_break": False, "headline": "Coffee is *not* the fix",
         "text": "Everyone says more coffee. Coffee is not the problem."},
        {"id": 4, "beat": "payoff", "scene_break": True, "headline": None,
         "text": "Write the ugly version first, then make it pretty. Done beats perfect."},
        {"id": 5, "beat": "cta", "scene_break": False, "headline": "Your *last-minute* trick?",
         "text": "So what is your last minute trick? Tell us in the comments below."},
    ],
}


def _kp(screen: str, tod: str = "night", notes: str | None = None) -> dict[str, Any]:
    return {"time_of_day": tod, "props_on": None, "props_off": None, "screen_text": screen, "notes": notes}


# one planned shot per line; start/seconds come from the measured voice (time_shots)
PLAN: list[dict[str, Any]] = [
    {"line_id": 1, "engine": "3d", "location": "office", "camera": "wide",
     "subject": "a tired person alone at an office desk at night, monitor showing the deadline",
     "prompt": "establishing wide, monitor and lamp on", "kit_params": _kp("Deadline: 9 AM"),
     "ref_image": None, "headline": "9 AM deadline. *2%* brain."},
    {"line_id": 2, "engine": "3d", "location": "office", "camera": "closeup",
     "subject": "the phone on its stand: 3 slides left",
     "prompt": "close-up of the phone lock screen", "kit_params": _kp("11 PM: 3 slides left"),
     "ref_image": None, "headline": None},
    {"line_id": 3, "engine": "3d", "location": "office", "camera": "overhead",
     "subject": "the desk from above: mug, keyboard, legal pad, monitor",
     "prompt": "top-down on the desk, the mug in frame", "kit_params": _kp("Coffee #4"),
     "ref_image": None, "headline": "Coffee is *not* the fix"},
    {"line_id": 4, "engine": "3d", "location": "office", "camera": "tracking",
     "subject": "the person typing at the desk, monitor showing the draft",
     "prompt": "lateral tracking move along the desk", "kit_params": _kp("Ugly draft first", "dusk"),
     "ref_image": None, "headline": None},
    {"line_id": 5, "engine": "3d", "location": "office", "camera": "low",
     "subject": "the person at the desk from floor level, done",
     "prompt": "low angle, relief", "kit_params": _kp("Done. Sent.", "dusk"),
     "ref_image": None, "headline": "Your *last-minute* trick?"},
]


class SmokeError(RuntimeError):
    pass


def build_shots(timeline: list[dict], fps: float, tier: str = "draft", plan: list[dict] | None = None,
                title: str = SCRIPT["title"]) -> dict[str, Any]:
    """Cut the planned shots to the measured voice timeline; the last shot ends on the first
    frame-grid point at or after the last word, so renderer and Editor agree on the frame count."""
    shots = time_shots(plan or PLAN, timeline)
    voice_end = float(timeline[-1]["end"])
    end = math.ceil(voice_end * fps - 1e-6) / fps
    last = shots[-1]
    if end - last["start"] <= 5:   # else keep the voice end; the Editor holds the last frame
        last["seconds"] = round(end - last["start"], 4)
    out = {"film": {"title": title, "aspect": "9:16",
                    "target_seconds": min(65, max(15, round(voice_end))), "tier": tier},
           "shots": shots}
    validate("shots", out)
    problems = check_shots_timeline(out) + check_shots(out, voice_end)
    if problems:
        raise SmokeError("shots do not fit the voice: " + "; ".join(problems))
    return out


frame_ranges = pipeline.frame_ranges   # one splitter for the smoke film and the live pipeline


def render(shots_path: Path, frames_dir: Path, *, total: int, fps: float, size: tuple[int, int],
           procs: int, kit: Path = KIT) -> dict[str, Any]:
    """Run `procs` three_runner processes in parallel; raise SmokeError if any fails. On the first
    failure (or Ctrl-C) the sibling processes are killed; the message carries each failing runner's
    exit code and the tail of its log (stdout + stderr)."""
    frames_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    jobs = []
    for a, b in frame_ranges(total, procs):
        cmd = ["node", str(RUNNER), str(kit), str(shots_path), str(frames_dir), "--from", str(a), "--to", str(b),
               "--fps", f"{fps:g}", "--width", str(size[0]), "--height", str(size[1])]
        jobs.append({"cmd": cmd, "log": frames_dir.parent / f"render_{a:05d}_{b:05d}.log", "label": f"frames {a}..{b}"})
    try:
        pipeline.run_processes(jobs, timeout=RUNNER_TIMEOUT_S, cwd=REPO_ROOT)
    except pipeline.RenderError as e:
        raise SmokeError(str(e)) from e
    wall = time.monotonic() - t0
    n = len(list(frames_dir.glob("*.png")))
    if n != total:
        raise SmokeError(f"render wrote {n} frames, expected {total}")
    return {"frames": total, "procs": len(jobs), "wall_seconds": round(wall, 2), "fps": round(total / wall, 2)}


def _voice(script: dict, job: Path, provider: VoiceProvider | None, tier: str, film_id: str) -> dict[str, Any]:
    """run_voice with the default provider (Kokoro if installed); if Kokoro fails, fall back to say."""
    try:
        return run_voice(script, job, provider, tier=tier, film_id=film_id)
    except Exception as e:  # noqa: BLE001 - any engine failure: the smoke film must still come out
        if provider is not None:
            raise
        print(f"voice: default provider failed ({e!r}); falling back to say", file=sys.stderr)
        res = run_voice(script, job, get_voice_provider("say", tier=tier, film_id=film_id), tier=tier,
                        film_id=film_id)
        res["fallback_from"] = repr(e)[:200]
        return res


def run_smoke(jobs_dir: str | Path = REPO_ROOT / "jobs", *, tier: str = "draft", procs: int = RENDER_PROCS,
              fps: float | None = None, size: tuple[int, int] | None = None,
              voice_provider: VoiceProvider | None = None, script: dict | None = None,
              plan: list[dict] | None = None, film_id: str | None = None) -> dict[str, Any]:
    """Make the smoke film; returns {job_dir, final, qc, cost}. Raises SmokeError / EditorError."""
    t_all = time.monotonic()
    script = script or SCRIPT
    t = load_tiers()[tier]
    fps = float(fps or t["fps"])
    size = tuple(size or t["resolution"])
    film_id = film_id or "smoke-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f")   # unique per run
    job = Path(jobs_dir) / film_id
    job.mkdir(parents=True, exist_ok=False)
    (job / "script.json").write_text(json.dumps(script, indent=1))
    steps: list[dict[str, Any]] = []

    # 1. voice (measured, BEFORE any shot is cut)
    t0 = time.monotonic()
    v = _voice(script, job, voice_provider, tier, film_id)
    if v["error"]:
        raise SmokeError(f"voice: {v['error']} ({v['total_seconds']} s)")
    steps.append({"step": "voice", "provider": v["provider"], "voice": v["voice"],
                  "audio_seconds": v["total_seconds"], "wall_seconds": round(time.monotonic() - t0, 2),
                  "x_realtime": round(v["total_seconds"] / max(time.monotonic() - t0, 1e-6), 2),
                  "cost_inr": 0, **({"fallback_from": v["fallback_from"]} if "fallback_from" in v else {})})

    # 2. shots cut to the measured timeline
    t0 = time.monotonic()
    shots = build_shots(v["timeline"], fps, tier, plan, script.get("title", SCRIPT["title"]))
    shots_path = job / "shots.json"
    shots_path.write_text(json.dumps(shots, indent=1))
    film_end = shots["shots"][-1]["start"] + shots["shots"][-1]["seconds"]
    total = round(film_end * fps)
    steps.append({"step": "director", "mode": "hard-coded plan, code timing", "shots": len(shots["shots"]),
                  "seconds": [s["seconds"] for s in shots["shots"]],
                  "wall_seconds": round(time.monotonic() - t0, 2), "cost_inr": 0})

    # 3. render all frames, RENDER_PROCS processes in parallel
    r = render(shots_path, job / "frames", total=total, fps=fps, size=size, procs=procs)
    steps.append({"step": "render", "kit": KIT.name, "width": size[0], "height": size[1], "fps_film": fps,
                  **r, "cost_inr": 0})

    # 4. editor: captions, AI label, watermark, limiter + loudnorm, measured on final.mp4
    t0 = time.monotonic()
    qc = editor.assemble(job, tier, script=script, fps=fps, size=size)
    qc = av.ensure_loudness(job, qc)   # one more correction pass if still outside +/-0.5 LU
    wall = time.monotonic() - t0
    steps.append({"step": "editor", "wall_seconds": round(wall, 2),
                  "fps": round(qc["frames"] / max(wall, 1e-6), 2), "lufs": qc["lufs"], "cost_inr": 0})

    cost = {"film_id": film_id, "tier": tier, "currency": "INR", "cost_inr": 0, "steps": steps,
            "film_seconds": qc["film_seconds"], "wall_seconds": round(time.monotonic() - t_all, 2)}
    (job / "cost.json").write_text(json.dumps(cost, indent=1))
    return {"job_dir": str(job), "final": qc["final"], "qc": qc, "cost": cost}


REQUIRED_PROGRAMS = ("node", "ffmpeg", "ffprobe")


def missing_programs() -> list[str]:
    return [p for p in REQUIRED_PROGRAMS if shutil.which(p) is None]


def missing_file_message(e: FileNotFoundError) -> str:
    """Blame a program only when it really is off PATH; else name the missing file."""
    name = str(e.filename or "")
    gone = missing_programs()
    if gone and (not name or Path(name).name in gone):
        return (f"a required program is missing ({', '.join(gone)}); install node 22+ and ffmpeg and make sure "
                "they are on PATH")
    return f"a required file is missing: {name or e}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.smoke", description=__doc__.splitlines()[0])
    ap.add_argument("--jobs-dir", default=str(REPO_ROOT / "jobs"))
    ap.add_argument("--procs", type=int, default=int(os.environ.get("RENDER_PROCS", RENDER_PROCS)))
    ap.add_argument("--tier", default="draft")
    ap.add_argument("--fps", type=float)
    ap.add_argument("--width", type=int)
    ap.add_argument("--height", type=int)
    a = ap.parse_args(argv)
    size = (a.width, a.height) if a.width and a.height else None
    gone = missing_programs()
    if gone:
        print(f"smoke FAILED: a required program is missing ({', '.join(gone)}); install node 22+ and ffmpeg "
              "and make sure they are on PATH", file=sys.stderr)
        return 1
    try:
        res = run_smoke(a.jobs_dir, tier=a.tier, procs=a.procs, fps=a.fps, size=size)
    except (SmokeError, editor.EditorError, av.AssembleError) as e:
        print(f"smoke FAILED: {e}", file=sys.stderr)
        return 1
    except FileNotFoundError as e:   # a data file, or (rarely, PATH changed mid-run) a program
        print(f"smoke FAILED: {missing_file_message(e)}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("smoke interrupted; render processes stopped", file=sys.stderr)
        return 130
    qc, cost = res["qc"], res["cost"]
    for s in cost["steps"]:
        extra = f", {s['fps']} fps" if "fps" in s else ""
        print(f"  {s['step']:<8} {s['wall_seconds']:>6.2f} s{extra}")
    print(f"final: {res['final']}")
    print(f"duration: {qc['duration']:.3f} s ({qc['frames']} frames @ {qc['fps']:g} fps)")
    print(f"LUFS: {qc['lufs']:.1f} (target {qc['lufs_target']}, true peak {qc['true_peak']} dBTP)")
    print(f"total wall: {cost['wall_seconds']:.1f} s, cost INR {cost['cost_inr']}")
    if not qc["ok"]:
        print(f"smoke FAILED QC: {json.dumps({k: qc[k] for k in ('lufs_ok', 'frames_ok', 'voice_clipped_seconds')})}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

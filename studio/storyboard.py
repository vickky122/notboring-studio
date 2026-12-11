"""Storyboard films (T-053): a fixed script AND hand-authored shots -> film. No Writer, no Director call.

    python -m studio.storyboard samples/storyboards/test_office.json
    python -m studio.storyboard board.json --out jobs/sb_demo --header "AI Hackathon Demo" --label small

storyboard.json:
    {"script": <studio/schemas/script.json shape>,
     "shots": [{"line_id": 1, "kit": "office", "camera": "wide", "headline": "1% battery" | null,
                "kit_params": {...} | null, "weight": 2,            # the six documented fields
                "subject": "...", "prompt": "..."}, ...]}            # optional, see below
- 1 to 3 shots per script line, in film order (a line's shots are consecutive, lines in script order).
- kit: any folder under kits/ that has a scene.html (office, shop, motion, hackathon ...). Kit "motion"
  is a motion card (engine motion); every other kit is a 3d shot.
- camera: wide | overhead | pov | closeup | low | tracking | pushin.  headline: <= 40 characters or null.
- kit_params: the shots.json kit_params object; keys left out are null (time_of_day, props_on, props_off,
  screen_text, notes, optional screen_sub, camera_offset). Unknown KEYS fail the schema check (exit 2).
  Unknown VALUES the schema cannot know (a prop id, a camera or scene the kit lacks) are NOT repaired here:
  the kit's own error stops the film and is printed (exit 1).
- weight: > 0, default 1: the shot's share of its line's time.
- subject (optional): what must be visible; when it names a kit prop or a person, the numeric QC also checks
  that subject (studio/render/qc.py). Default "storyboard shot: <kit> <camera>" (no subject check).
- prompt (optional): for motion cards, the layout tag ("layout: countup") or a quoted phrase.

What runs (everything reused, nothing forked): studio.pipeline.run_film in-process like studio.story, with
seams swapped for this run only and restored in a finally:
- do_writer returns the script; do_shorten refuses (only the 65 s hard cap applies: FILM_TARGET_SECONDS 60);
  make_voice_provider gets studio.story's per-language voice wrapper. Voice itself is unchanged (so a
  spoken-text normaliser inside run_voice applies here too).
- do_director = time_plan(): the Director's own timing code. director.line_spans puts the line cuts in the
  middle of the pauses; inside a line the shots share the time by weight, each kept inside 2.5-5 s when the
  line allows it; director.time_shots then merges anything under 2.5 s and splits anything over 5 s. A line
  too short for its shots loses the lightest ones; every such change is listed in "notes" (printed and in
  storyboard.json). director.check_shots proves 2.5-5 s per shot and total = voice length.
- fit_to_kits is the identity and do_render has no motion-card fallback: a kit error is an error.
- scene_builder.kit_dir resolves the storyboard's kit per shot id (a kit that is not a schema location,
  e.g. hackathon, is written to shots.json as location "free"; storyboard_shots.json keeps the kit names).
- do_critic = loop.run_critic_loop with 0 retries (hand-authored shots are never changed): 3 QC frames per
  shot, numeric QC, one contact sheet per shot. Verdicts are QC-only unless --critic (the Critic LLM).
- do_editor = the pipeline's, with captions.render_branding wrapped: --header replaces the watermark text,
  --label small draws the "AI-generated" pill at 60 % size (built from render_branding's own output; the
  label is never removed).
Output in --out (default jobs/sb_<file stem>), like studio.story: final.mp4, poster.jpg, script.json,
timeline.json, shots.json, cost.json, qc.json, terminal.json, plus storyboard.json (summary + notes),
storyboard_input.json, storyboard_shots.json (timed shots with kit and QC), and sheets/:
  shot_NN.jpg      start / middle / end of each shot (raw kit frames)
  film.jpg         every shot, raw kit frames
  film_final.jpg   the same frames taken from final.mp4 (captions, header and AI label burnt in; a shot's
                   start is its 3rd frame, the first one clear of the Editor's 3-frame blend)
Exit 0 when the film is done, 1 when it failed, 2 when the storyboard is invalid (nothing rendered).
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterator

from studio import story

REPO_ROOT = Path(__file__).resolve().parent.parent
TIERS = ("draft", "standard")
MAX_SHOTS_PER_LINE = 3
SHOT_KEYS = ("line_id", "kit", "camera", "headline", "kit_params", "weight", "subject", "prompt")
SMALL_LABEL = 0.6
LABELS = {"normal": 1.0, "small": SMALL_LABEL}
SRC = "sb:"                       # time_shots carries the storyboard shot index in `location`


class StoryboardError(ValueError):
    """The storyboard cannot be filmed as given."""


def default_out(path: Path) -> Path:
    from studio.fallback import jobs_dir
    return jobs_dir() / f"sb_{story.slugify(Path(path).stem)}"


def kits_dir() -> Path:
    from studio.agents import scene_builder as sb
    return sb.KITS_DIR


def kit_path(name: str) -> Path:
    return kits_dir() / name


def kit_names() -> list[str]:
    return sorted(p.parent.name for p in kits_dir().glob("*/scene.html"))


# ---------------------------------------------------------------- 1. validate

def plan_shot(shot: dict, idx: int) -> dict:
    """A storyboard shot as a shots.json shot (untimed). Kit "motion" = a motion card, any other kit = 3d."""
    from studio.agents import scene_builder as sb
    motion = shot["kit"] == sb.MOTION_KIT.name
    kp = shot.get("kit_params")
    if kp is not None:
        kp = {**sb.EMPTY_KIT_PARAMS, **copy.deepcopy(kp)}
    elif not motion:
        kp = copy.deepcopy(sb.EMPTY_KIT_PARAMS)
    return {"id": idx + 1, "line_id": shot["line_id"], "engine": "motion" if motion else "3d",
            "location": location_of(shot["kit"]), "camera": shot["camera"], "start": 3.0 * idx, "seconds": 3.0,
            "subject": shot.get("subject") or f"storyboard shot: {shot['kit']} {shot['camera']}",
            "prompt": shot.get("prompt") or "", "kit_params": kp, "ref_image": None,
            "headline": shot.get("headline")}


def location_of(kit: str) -> str:
    """shots.json location for a kit: its name when the schema knows it, else "free"."""
    from studio.agents import director, scene_builder as sb
    return kit if kit in director.LOCATIONS and kit != sb.MOTION_KIT.name else "free"


def check_script(script: dict) -> tuple[list[str], list[str]]:
    """(problems, warnings) from the Writer's own rules. A bespoke film may break the Writer's line count
    and beat order (warnings); ids, English-only text and the 65 s estimate stay errors."""
    from studio.agents import writer
    problems, warnings = [], []
    for p in writer.check_script(script, language=script["language"]):
        (warnings if ("film needs" in p or ".beat:" in p) else problems).append(p)
    if script["language"] == "hi" and not any(re.search(r"[ऀ-ॿ]", ln["text"]) for ln in script["lines"]):
        problems.append("$.script.lines: language 'hi' but no Devanagari text; the Hindi voice reads Devanagari")
    return problems, warnings


def check_board_shots(shots: Any, script: dict) -> list[str]:
    """Storyboard rules for the shot list (shape, kits, 1-3 per line, film order)."""
    if not isinstance(shots, list) or not shots:
        return ["$.shots: must be a non-empty list"]
    problems: list[str] = []
    kits = kit_names()
    ids = [ln["id"] for ln in script["lines"]]
    for i, s in enumerate(shots):
        at = f"$.shots[{i}]"
        if not isinstance(s, dict):
            problems.append(f"{at}: must be an object")
            continue
        extra = sorted(set(s) - set(SHOT_KEYS))
        if extra:
            problems.append(f"{at}: unknown key(s) {extra}; allowed: {list(SHOT_KEYS)}")
        for k in ("line_id", "kit", "camera"):
            if k not in s:
                problems.append(f"{at}.{k}: missing")
        if "line_id" in s and s["line_id"] not in ids:
            problems.append(f"{at}.line_id: {s['line_id']!r} is not a script line id {ids}")
        if "kit" in s and s["kit"] not in kits:
            problems.append(f"{at}.kit: no kit {s['kit']!r} under kits/ (have: {', '.join(kits)})")
        w = s.get("weight", 1)
        if isinstance(w, bool) or not isinstance(w, (int, float)) or not w > 0:
            problems.append(f"{at}.weight: must be a number > 0, got {w!r}")
        if s.get("kit_params") is not None and not isinstance(s["kit_params"], dict):
            problems.append(f"{at}.kit_params: must be an object or null")
        for k in ("subject", "prompt"):
            if s.get(k) is not None and not isinstance(s[k], str):
                problems.append(f"{at}.{k}: must be a string")
    if problems:
        return problems
    order = [s["line_id"] for s in shots]
    if [ids.index(x) for x in order] != sorted(ids.index(x) for x in order):
        problems.append(f"$.shots: must be in film order (line ids {order} are not in script order {ids})")
    for lid in ids:
        n = order.count(lid)
        if not 1 <= n <= MAX_SHOTS_PER_LINE:
            problems.append(f"$.shots: line {lid} has {n} shots, needs 1-{MAX_SHOTS_PER_LINE}")
    return problems


def load_storyboard(path: Path) -> tuple[dict[str, Any], list[str]]:
    """Read + validate a storyboard. Returns (board, warnings); raises StoryboardError listing every problem."""
    from studio.schemas.validate import SchemaValidationError, validate
    path = Path(path)
    try:
        board = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise StoryboardError(f"{path}: no such file") from e
    except json.JSONDecodeError as e:
        raise StoryboardError(f"{path}: not JSON ({e})") from e
    if not isinstance(board, dict) or set(board) != {"script", "shots"}:
        raise StoryboardError(f"{path}: must be an object with exactly the keys 'script' and 'shots'")
    script = board["script"]
    try:
        validate("script", script)
    except SchemaValidationError as e:
        raise StoryboardError(f"{path}: script schema: {e}") from e
    problems, warnings = check_script(script)
    problems += check_board_shots(board["shots"], script)
    if not problems:
        # the shots as shots.json shots (placeholder timing) against the schema: camera, headline, kit_params keys
        plan = [plan_shot(s, i) for i, s in enumerate(board["shots"])]
        n = len(plan)
        while len(plan) < 3:              # schema minItems 3; the padding repeats a shot already checked
            plan.append({**plan[-1], "id": len(plan) + 1, "start": 3.0 * len(plan)})
        try:
            validate("shots", {"film": film_header(script, "draft"), "shots": plan})
        except SchemaValidationError as e:
            idx = re.compile(r"\$\.shots\[(\d+)\]")
            problems += [x for x in e.errors if not (m := idx.match(x)) or int(m.group(1)) < n]
    if problems:
        raise StoryboardError(f"{path}: " + "; ".join(problems))
    return board, warnings


def film_header(script: dict, tier: str) -> dict:
    return {"title": script["title"], "aspect": "9:16",
            "target_seconds": min(65, max(15, float(script.get("target_seconds") or 60))), "tier": tier}


# ---------------------------------------------------------------- 2. timing (the Director's code)

def share(span: int, weights: list[float], lo: int, hi: int) -> list[int]:
    """Split `span` (centiseconds) by weight into whole parts summing to span, each inside [lo, hi] when
    lo * n <= span <= hi * n (otherwise only the lower bound is kept; time_shots splits what is over hi)."""
    n = len(weights)
    hi = hi if span <= hi * n else span
    fixed: dict[int, float] = {}
    while True:
        free = [i for i in range(n) if i not in fixed]
        rest = span - sum(fixed.values())
        wsum = sum(weights[i] for i in free)
        parts = {i: rest * weights[i] / wsum for i in free}
        bad = [(max(lo - parts[i], parts[i] - hi), i) for i in free if parts[i] < lo - 1e-9 or parts[i] > hi + 1e-9]
        if not bad:
            break
        _, i = max(bad)
        fixed[i] = lo if parts[i] < lo else hi
    vals = [fixed.get(i, parts.get(i, 0.0)) for i in range(n)]
    cuts = [round(sum(vals[:i + 1])) for i in range(n)]
    cuts[-1] = span
    return [b - a for a, b in zip([0] + cuts, cuts)]


def time_plan(board: dict, timeline: list[dict], tier: str = "draft") -> tuple[dict, list[str], list[str]]:
    """Cut the storyboard's shots to the measured voice timeline with the Director's timing code.
    Returns (validated shots.json dict, kit name per shot in order, notes about every merge/split/move)."""
    from studio.agents import director, scene_builder as sb
    from studio.schemas.validate import SchemaValidationError, check_shots_timeline, validate
    script, src = board["script"], board["shots"]
    notes: list[str] = []
    by_line: dict[int, list[int]] = {}
    for i, s in enumerate(src):
        by_line.setdefault(s["line_id"], []).append(i)

    def name(i: int) -> str:
        return f"shot {by_line[src[i]['line_id']].index(i) + 1} of line {src[i]['line_id']} ({src[i]['kit']} {src[i]['camera']})"

    # one synthetic "line" per shot: line_spans() then returns exactly these cuts, and time_shots()
    # does the Director's merge (< 2.5 s) and split (> 5 s) on them
    plan, synth, planned = [], [], {}
    for lid, a, b in director.line_spans(timeline):
        idxs = by_line[lid]
        k = max(1, min(len(idxs), (b - a) // director.MIN_CS))
        if k < len(idxs):
            keep = sorted(sorted(idxs, key=lambda i: (-float(src[i].get("weight", 1)), i))[:k])
            gone = [i for i in idxs if i not in keep]
            notes.append(f"line {lid} is {(b - a) / 100:.2f} s, too short for {len(idxs)} shots of 2.5 s: kept "
                         f"{', '.join(name(i) for i in keep)}; merged away {', '.join(name(i) for i in gone)}")
            idxs = keep
        pos = a
        for i, part in zip(idxs, share(b - a, [float(src[i].get("weight", 1)) for i in idxs],
                                       director.MIN_CS, director.MAX_CS)):
            shot = plan_shot(src[i], i)
            shot.update(line_id=len(synth) + 1, location=f"{SRC}{i}")
            plan.append(shot)
            synth.append({"line_id": len(synth) + 1, "start": pos / 100, "end": (pos + part) / 100})
            planned[i] = (pos, pos + part)
            pos += part
    try:
        timed = director.time_shots(plan, synth)
    except director.DirectorError as e:
        raise StoryboardError(str(e)) from e

    kits: list[str] = []
    parts: dict[int, list[dict]] = {}
    for s in timed:
        i = int(s["location"][len(SRC):])
        parts.setdefault(i, []).append(s)
        kit = src[i]["kit"]
        if len(parts[i]) > 1:            # a split part: its fresh camera must be one the kit has
            cams = sb.kit_cameras(kit_path(kit))
            used = {p["camera"] for p in parts[i][:-1]}
            if s["camera"] not in cams or s["camera"] in used:
                s["camera"] = next((c for c in cams if c not in used), s["camera"])
        s.update(line_id=src[i]["line_id"], location=location_of(kit))
        kits.append(kit)
    for i in sorted(planned):
        got = parts.get(i)
        a, b = planned[i]
        if not got:
            notes.append(f"{name(i)} had {(b - a) / 100:.2f} s (under 2.5 s): merged into the neighbouring shot")
            continue
        ga, gb = director._cs(got[0]["start"]), director._cs(got[-1]["start"] + got[-1]["seconds"])
        if len(got) > 1:
            notes.append(f"{name(i)} is {(gb - ga) / 100:.2f} s (over 5 s): split into {len(got)} parts, cameras "
                         f"{[p['camera'] for p in got]}; add a shot to line {src[i]['line_id']} to choose the pictures")
        elif (ga, gb) != (a, b):
            notes.append(f"{name(i)}: planned {a / 100:.2f}-{b / 100:.2f} s, now {ga / 100:.2f}-{gb / 100:.2f} s "
                         f"(a neighbour under 2.5 s took time from it or was merged into it)")
    out = {"film": film_header(script, tier), "shots": timed}
    try:
        validate("shots", out)
    except SchemaValidationError as e:
        raise StoryboardError(f"timed shots: {e}") from e
    problems = check_shots_timeline(out) + director.check_shots(out, director._cs(timeline[-1]["end"]) / 100)
    if problems:
        raise StoryboardError("timed shots: " + "; ".join(problems))
    return out, kits, notes


# ---------------------------------------------------------------- 3. branding

def branding_renderer(real, header: str | None, label_scale: float):
    """captions.render_branding with the storyboard's header and label size. Built only from `real`'s own
    output, so the pill, font and positions stay the Editor's; the AI label is always drawn."""
    from PIL import Image
    from studio.render import captions as cap

    def render_branding(path, width, height, label=None, watermark=None):
        label = label or cap.AI_LABEL
        path = Path(real(path, width, height, label, header or watermark or cap.WATERMARK))
        if label_scale >= 1:
            return path
        tmp = path.with_name(path.stem + "_label.png")
        try:
            with Image.open(real(tmp, width, height, label, "")) as im:      # the pill alone, normal size
                box = im.convert("RGBA").getchannel("A").getbbox()
            sw, sh = round(width * label_scale), round(height * label_scale)
            with Image.open(real(tmp, sw, sh, label, "")) as im:             # the pill alone, small
                small = im.convert("RGBA")
                small = small.crop(small.getchannel("A").getbbox())
        finally:
            tmp.unlink(missing_ok=True)
        if not box or not small.width:
            raise RuntimeError("branding: the AI label did not render")
        with Image.open(path) as im:
            img = im.convert("RGBA")
        pad = 2
        img.paste((0, 0, 0, 0), (max(0, box[0] - pad), max(0, box[1] - pad), box[2] + pad, box[3] + pad))
        img.paste(small, (box[0], (box[1] + box[3] - small.height) // 2))    # same margin, same centre line
        img.save(path)
        return path

    return render_branding


# ---------------------------------------------------------------- 4. sheets

def kit_error(e: BaseException) -> str:
    """The kit's own words out of a render failure (the runner prints 'three_runner failed: ...')."""
    text = " ".join(str(e).split())
    m = re.search(r"three_runner failed:\s*(.+)", text)
    return ("kit error: " + m.group(1) if m else text)[:380]


def write_shot_sheets(job: Path, res: dict, kits: dict[int, str]) -> list[dict]:
    """sheets/shot_NN.jpg (the loop's own sheet of each shot), sheets/film.jpg, storyboard_shots.json."""
    from studio.render.sheet import make_sheet
    sheets = job / "sheets"
    sheets.mkdir(parents=True, exist_ok=True)
    rows, groups = [], []
    for rep, shot in zip(res["report"], res["shots"]["shots"]):
        att = rep["attempts"][-1]
        sid = shot["id"]
        dest = sheets / f"shot_{sid:02d}.jpg"
        shutil.copyfile(att["sheet"], dest)
        groups.append({"id": f"{sid} L{shot['line_id']} {kits.get(sid, '')}", "camera": shot["camera"],
                       "frames": list(zip(("start", "mid", "end"), att["frames"]))})
        rows.append({**{k: shot[k] for k in ("id", "line_id", "camera", "start", "seconds", "headline")},
                     "kit": kits.get(sid), "sheet": f"sheets/{dest.name}", "qc_problems": att["qc"]["problems"],
                     "qc_notes": att["qc"]["notes"], "verdict": att["verdict"]["verdict"],
                     "verdict_problems": att["verdict"]["problems"], "flagged": rep["flagged"]})
    make_sheet(groups, str(sheets / "film.jpg"), cols=2, tile=200, title=f"{job.name} | raw kit frames")
    (job / "storyboard_shots.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    return rows


def write_final_sheet(job: Path, spec: dict, kits: dict[int, str], tier: str) -> Path | None:
    """sheets/film_final.jpg: start / middle / end of every shot taken from final.mp4 (captions + branding)."""
    from studio.agents import scene_builder as sb
    from studio.render.sheet import make_sheet
    fps = sb.tier_settings(tier)["fps"]
    shots = spec["shots"]
    end = max(s["start"] + s["seconds"] for s in shots)
    picks = [sb.sample_frames(s, fps, end) for s in shots]
    # the Editor's 3-frame tmix blends a shot's first 2 frames with the previous shot: take the first clean one
    picks = [[min(a + 2, m), m, b] if i else [a, m, b] for i, (a, m, b) in enumerate(picks)]
    flat = sorted({f for p in picks for f in p})
    tmp = job / "sheets" / "_final"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        sel = "+".join(f"eq(n\\,{f})" for f in flat)
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(job / "final.mp4"), "-vf", f"select='{sel}'",
                            "-fps_mode", "passthrough", str(tmp / "%04d.png")], capture_output=True, text=True)
        files = sorted(tmp.glob("*.png"))
        if r.returncode != 0 or len(files) != len(flat):
            return None
        at = dict(zip(flat, files))
        groups = [{"id": f"{s['id']} L{s['line_id']} {kits.get(s['id'], '')}", "camera": s["camera"],
                   "frames": [(lab, str(at[f])) for lab, f in zip(("start", "mid", "end"), p)]}
                  for s, p in zip(shots, picks)]
        out = job / "sheets" / "film_final.jpg"
        make_sheet(groups, str(out), cols=2, tile=200, guides=False, title=f"{job.name} | final.mp4")
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- 5. the run

@contextlib.contextmanager
def storyboard_seams(board: dict, state: dict, voices: list, *, header: str | None = None,
                     label: str = "normal", critic: bool = False) -> Iterator[None]:
    """Swap the seams listed in the module docstring and set the run's env; everything is restored after.
    state collects {"kits": {shot id: kit}, "notes": [...], "rows": [...]} for the summary."""
    from studio import pipeline
    from studio.agents import scene_builder as sb
    from studio.agents.loop import run_critic_loop
    from studio.render import captions as cap
    script = board["script"]
    saved = [(mod, k, getattr(mod, k)) for mod, ks in (
        (pipeline, ("do_writer", "do_shorten", "make_voice_provider", "do_director", "fit_to_kits", "do_critic",
                    "do_render", "do_editor")),
        (sb, ("kit_dir",)), (cap, ("render_branding", "WATERMARK"))) for k in ks]
    real = {k: v for _, k, v in saved}
    old_env = dict(os.environ)
    state.setdefault("kits", {})
    state.setdefault("notes", [])

    def do_writer(run):
        return json.loads(json.dumps(script)), {"storyboard": True}, None

    def do_shorten(run, script_, over_by):
        raise pipeline.PipelineError("storyboard voice is over the 65 s maximum; cut lines in the script "
                                     "(the Writer is skipped)")

    def make_voice_provider(name, tier, film_id):
        v = story.LangVoice(real["make_voice_provider"](name, tier, film_id))
        voices.append(v)
        return v

    def do_director(run, script_, timeline):
        try:
            shots, kits, notes = time_plan(board, timeline, run.tier)
        except StoryboardError as e:
            raise pipeline.PipelineError(str(e)) from e
        state["kits"] = {s["id"]: k for s, k in zip(shots["shots"], kits)}
        state["notes"] = notes
        return shots, {"storyboard": True}, None

    def fit_to_kits(spec):
        return spec, []                 # hand-authored: nothing is repaired, the kit reports its own errors

    def kit_dir(shot):
        kit = state["kits"].get(shot.get("id"))
        return kit_path(kit) if kit else real["kit_dir"](shot)

    def do_critic(run, shots, script_):
        t0 = time.monotonic()
        held: list[dict] = []

        def on_event(ev):
            run.check_cancel()
            data = dict(ev.get("data") or {})
            if ev["status"] == "running":       # as pipeline.do_critic: scenes done comes first
                held.append(data)
                return
            if held is not None and "sent" not in state:
                state["sent"] = True
                run.emit("scenes", "done", time.monotonic() - t0, 0.0, {"shots": len(shots["shots"])})
                run.emit("critic", "running", 0.0, 0.0, held[0] if held else {})
            run.emit("critic", ev["status"], time.monotonic() - t0 if ev["status"] == "done" else 0.0, 0.0, data)

        try:
            res = run_critic_loop(shots, script_, run.job, tier=run.tier, emit=on_event, retries=0,
                                  seed_flaw_shot=None, renderer=pipeline.cancellable_renderer(run),
                                  critic=pipeline.live_critic(run) if critic else pipeline.stub_critic)
        except pipeline.FilmCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - a storyboard never ships unchecked shots: the kit's error is the result
            raise pipeline.PipelineError(kit_error(e)) from e
        finally:
            state.pop("sent", None)
        shutil.rmtree(run.job / "critic" / "_render", ignore_errors=True)
        state["rows"] = write_shot_sheets(run.job, res, state["kits"])
        return res, None

    def do_render(run, spec, script_):
        ts = sb.tier_settings(run.tier)
        try:
            r = pipeline.render_film(spec, run.job / "frames", fps=ts["fps"], size=(ts["width"], ts["height"]),
                                     procs=pipeline.render_procs(), cancel=run.cancel)
        except pipeline.RenderError as e:
            if run.cancel.is_set():
                raise
            raise pipeline.PipelineError(kit_error(e)) from e
        return r, spec, None

    def do_editor(run, script_):
        qc = real["do_editor"](run, script_)
        try:
            spec = json.loads((run.job / "shots.json").read_text())
            state["final_sheet"] = write_final_sheet(run.job, spec, state["kits"], run.tier)
        except Exception as e:  # noqa: BLE001 - the film is made; the raw sheets exist
            state["notes"].append(f"film_final.jpg not written: {type(e).__name__}: {e}"[:200])
        return qc

    swaps = {"do_writer": do_writer, "do_shorten": do_shorten, "make_voice_provider": make_voice_provider,
             "do_director": do_director, "fit_to_kits": fit_to_kits, "do_critic": do_critic,
             "do_render": do_render, "do_editor": do_editor}
    try:
        for k, fn in swaps.items():
            setattr(pipeline, k, fn)
        sb.kit_dir = kit_dir
        cap.render_branding = branding_renderer(real["render_branding"], header, LABELS[label])
        if header:
            cap.WATERMARK = header          # qc.json reports the watermark text that is on screen
        os.environ["FILM_TARGET_SECONDS"] = "60"       # Voice cap = the 65 s hard maximum only
        os.environ["FALLBACK_FILM"] = str(Path(os.devnull).parent / "no-fallback-for-storyboard.mp4")
        yield
    finally:
        for mod, k, v in saved:
            setattr(mod, k, v)
        os.environ.clear()
        os.environ.update(old_env)


def make_storyboard(path: Path, *, tier: str = "draft", out: Path | None = None, header: str | None = None,
                    label: str = "normal", critic: bool = False, voice_name: str | None = None,
                    log=print) -> dict[str, Any]:
    """Validate, then film the storyboard through run_film. Returns the summary also written to storyboard.json."""
    path = Path(path)
    board, warnings = load_storyboard(path)
    if tier not in TIERS:
        raise StoryboardError(f"tier must be one of {TIERS}, got {tier!r}")
    if label not in LABELS:
        raise StoryboardError(f"label must be one of {sorted(LABELS)}, got {label!r}")
    header = (header or "").strip() or None
    if header and len(header) > 40:
        raise StoryboardError(f"header is {len(header)} characters; the top-right watermark fits 40")
    out = Path(out) if out else default_out(path)
    try:
        story.prepare_out(out)
    except story.StoryError as e:
        raise StoryboardError(str(e)) from e
    (out / "storyboard_input.json").write_text(json.dumps(board, ensure_ascii=False, indent=1))
    script = board["script"]
    state: dict[str, Any] = {}
    voices: list = []
    t0 = time.monotonic()
    with storyboard_seams(board, state, voices, header=header, label=label, critic=critic):
        events = asyncio.run(story._run(out.name, script, tier, out, voice_name))
    wall = round(time.monotonic() - t0, 2)
    term = events[-1] if events else {}
    data = term.get("data") or {}
    qc = data.get("qc") or {}
    voice_ev = next((e["data"].get("voice") or {} for e in events
                     if e["step"] == "voice" and e["status"] == "done"), {})
    rows = state.get("rows") or []
    sheets = sorted(str(p.relative_to(out)) for p in (out / "sheets").glob("*.jpg")) if (out / "sheets").is_dir() else []
    summary = {
        "film_id": out.name, "storyboard": str(path), "title": script["title"], "language": script["language"],
        "tier": tier, "status": term.get("status"), "error": data.get("error"), "step": data.get("step"),
        "film_seconds": data.get("film_seconds"), "voice_seconds": voice_ev.get("total_seconds"),
        "lufs": qc.get("lufs"), "qc_ok": qc.get("ok"),
        "voice_provider": voice_ev.get("provider"), "voice_ids": voices[0].used if voices else [],
        "header": header, "label": label, "critic": critic,
        "shots": [{k: r[k] for k in ("id", "line_id", "kit", "camera", "start", "seconds")} for r in rows],
        "qc_flagged_shots": [r["id"] for r in rows if r["qc_problems"]],
        "flagged_shots": data.get("flagged_shots"), "notes": state.get("notes") or [], "warnings": warnings,
        "sheets": sheets, "wall_seconds": wall, "out": str(out),
    }
    (out / "storyboard.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for w in warnings:
        log(f"storyboard warning: {w}")
    for n in summary["notes"]:
        log(f"storyboard timing: {n}")
    for r in rows:
        if r["qc_problems"]:
            log(f"storyboard QC: shot {r['id']} ({r['kit']} {r['camera']}): {', '.join(r['qc_problems'])}")
    log(f"storyboard {out.name}: {term.get('status')} | {summary['film_seconds']} s | {len(rows)} shots | "
        f"LUFS {summary['lufs']} | voice {summary['voice_provider']} | header {header or '(default)'} | "
        f"label {label} | sheets {len(sheets)} | wall {wall} s | {out}"
        + (f" | error at {summary['step']}: {summary['error']}" if summary["error"] else ""))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.storyboard",
                                 description="Film a storyboard: a fixed script and hand-authored shots.")
    ap.add_argument("storyboard", type=Path, help="storyboard JSON, e.g. samples/storyboards/test_office.json")
    ap.add_argument("--out", type=Path, default=None, help="job folder (default jobs/sb_<file stem>)")
    ap.add_argument("--header", default=None, help='top-right watermark text (default "No Cap Studios")')
    ap.add_argument("--label", choices=sorted(LABELS), default="normal",
                    help='size of the "AI-generated" tag: small = 60 %% (it is never removed)')
    ap.add_argument("--critic", action="store_true", help="also run the Critic LLM on every contact sheet")
    ap.add_argument("--tier", choices=TIERS, default="draft")
    a = ap.parse_args(argv)
    try:
        s = make_storyboard(a.storyboard, tier=a.tier, out=a.out, header=a.header, label=a.label, critic=a.critic)
    except StoryboardError as e:
        print(f"storyboard: {e}", file=sys.stderr)
        return 2
    return 0 if s["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())

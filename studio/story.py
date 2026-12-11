"""Story films from a fixed script (T-042): the live chain minus the Writer.

    python -m studio.story samples/stories/test_en.json
    python -m studio.story samples/stories/test_hi.json --tier draft --out jobs/story_test_hi

1. The script is checked first: studio/schemas/script.json, then the Writer's own rules
   (writer.check_script: 12-14 lines for a 60 s film, ids 1..n, meme/sting hook, cta last, the
   65 s estimate, and check_english for language "en"). A failing script exits 2, nothing is rendered.
2. The film is made by studio.pipeline.run_film itself (Voice -> Director -> Critic loop -> render ->
   Editor, unchanged), in-process like studio.fallback, with three seams swapped for this run only:
   - pipeline.do_writer returns the given script (the only skipped step);
   - pipeline.do_shorten refuses: a fixed script is never rewritten, so a voice track over 65 s fails
     the film with "cut lines in the script" (the 65 s hard cap);
   - pipeline.make_voice_provider wraps the engine so a language "hi" line is spoken by a Hindi Kokoro
     voice (STORY_HI_VOICE, default hf_alpha; kokoro.lang_code reads 'h' from the id -> Hindi pipeline)
     on the Devanagari text. English keeps the pipeline's default voice (af_heart).
   FILM_TARGET_SECONDS is the script's target_seconds (60), so Voice's cap is min(65, target + 5) and
   the Director plans the full length, whatever the tier's demo default is.
   FALLBACK_FILM points at nothing, so a failed story never "succeeds" by copying the pre-rendered film.
Output (jobs/ is gitignored): final.mp4, poster.jpg, script.json, timeline.json, shots.json, cost.json,
qc.json, terminal.json, story.json (input path, language, voice, wall time) in --out
(default jobs/story_<script file stem>). Exit 0 when the film is done, 1 when it failed.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
TIERS = ("draft", "standard")
HINDI_VOICE = "hf_alpha"          # Kokoro v1.0 Hindi voices: hf_alpha, hf_beta (female), hm_omega, hm_psi (male)
JOB_FILES = ("final.mp4", "terminal.json", "script.json", "cost.json", "qc.json", "story.json")


class StoryError(ValueError):
    """The script cannot be filmed as given."""


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "story"


def default_out(script_path: Path) -> Path:
    from studio.fallback import jobs_dir
    return jobs_dir() / f"story_{slugify(script_path.stem)}"


def hindi_voice() -> str:
    return (os.environ.get("STORY_HI_VOICE") or HINDI_VOICE).strip()


def voice_for(lang: str, voice: str) -> str:
    """The voice id a line is spoken with: a Hindi Kokoro voice ('h' prefix) for "hi", else unchanged."""
    if lang == "hi" and not (voice or "").startswith("h"):
        return hindi_voice()
    return voice


# ---------------------------------------------------------------- 1. validate

def load_script(path: Path) -> dict[str, Any]:
    """Read + validate a story script. Raises StoryError listing every problem."""
    from studio.agents import writer
    from studio.schemas.validate import SchemaValidationError, validate
    try:
        script = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as e:
        raise StoryError(f"{path}: no such file") from e
    except json.JSONDecodeError as e:
        raise StoryError(f"{path}: not JSON ({e})") from e
    try:
        validate("script", script)
    except SchemaValidationError as e:
        raise StoryError(f"{path}: schema: {e}") from e
    problems = writer.check_script(script, language=script["language"])
    if script["language"] == "hi" and not any(re.search(r"[ऀ-ॿ]", ln["text"]) for ln in script["lines"]):
        problems.append("$.lines: language 'hi' but no Devanagari text; the Hindi voice reads Devanagari")
    if problems:
        raise StoryError(f"{path}: " + "; ".join(problems))
    return script


# ---------------------------------------------------------------- 2. the run

class LangVoice:
    """Wraps the pipeline's voice provider (FallbackVoice): swaps the voice id per language and logs it."""

    def __init__(self, inner):
        self.inner = inner
        self.used: list[str] = []

    def __getattr__(self, name):          # name, primary, fallbacks, tier_cap_inr ... from the wrapped engine
        return getattr(self.inner, name)

    def synth(self, text: str, voice: str, lang: str = "en"):
        v = voice_for(lang, voice)
        if v not in self.used:
            self.used.append(v)
        return self.inner.synth(text, v, lang)


@contextlib.contextmanager
def story_seams(script: dict[str, Any], voices: list[LangVoice]) -> Iterator[None]:
    """Swap the three pipeline seams (see the module docstring) and set the story env; all restored after."""
    from studio import pipeline
    saved = {k: getattr(pipeline, k) for k in ("do_writer", "do_shorten", "make_voice_provider")}
    old_env = dict(os.environ)
    real_make = saved["make_voice_provider"]

    def do_writer(run):
        return json.loads(json.dumps(script)), {"story": True}, None

    def do_shorten(run, script_, over_by):
        raise pipeline.PipelineError(f"story voice is {over_by:.1f} s over its {script_['target_seconds']:g} s "
                                     f"target and past the cap; cut lines in the script (the Writer is skipped)")

    def make_voice_provider(name, tier, film_id):
        v = LangVoice(real_make(name, tier, film_id))
        voices.append(v)
        return v

    try:
        pipeline.do_writer, pipeline.do_shorten = do_writer, do_shorten
        pipeline.make_voice_provider = make_voice_provider
        os.environ["FILM_TARGET_SECONDS"] = str(script["target_seconds"])
        os.environ["FALLBACK_FILM"] = str(Path(os.devnull).parent / "no-fallback-for-story.mp4")
        yield
    finally:
        for k, v in saved.items():
            setattr(pipeline, k, v)
        os.environ.clear()
        os.environ.update(old_env)


def prepare_out(out: Path) -> None:
    """Create --out. An existing folder is cleared only if it is empty or an earlier film's job folder."""
    if out.exists():
        if any(out.iterdir()) and not any((out / f).exists() for f in JOB_FILES):
            raise StoryError(f"{out} exists and is not a film job folder; pick another --out")
        shutil.rmtree(out)
    out.mkdir(parents=True)


async def _run(film_id: str, script: dict, tier: str, job: Path, voice_name: str | None) -> list[dict]:
    from studio import pipeline, providers
    from studio.events import EventBus
    from studio.providers.tiers import load_tiers
    tiers = load_tiers()
    providers.set_tiers(tiers)
    bus = EventBus()
    await pipeline.run_film(film_id, f"story: {script['title']}", tier, bus, job=job, tiers=tiers,
                            voice_name=voice_name)
    return bus.history(film_id)


def make_story(script_path: Path, *, tier: str = "draft", out: Path | None = None,
               voice_name: str | None = None, log=print) -> dict[str, Any]:
    """Validate, then film the script through run_film. Returns the summary also written to story.json."""
    script_path = Path(script_path)
    script = load_script(script_path)
    if tier not in TIERS:
        raise StoryError(f"tier must be one of {TIERS}, got {tier!r}")
    out = Path(out) if out else default_out(script_path)
    prepare_out(out)
    film_id = out.name
    voices: list[LangVoice] = []
    t0 = time.monotonic()
    with story_seams(script, voices):
        events = asyncio.run(_run(film_id, script, tier, out, voice_name))
    wall = round(time.monotonic() - t0, 2)
    term = events[-1] if events else {}
    data = term.get("data") or {}
    qc = data.get("qc") or {}
    voice_ev = next((e["data"].get("voice") or {} for e in events
                     if e["step"] == "voice" and e["status"] == "done"), {})
    from studio.providers.kokoro import lang_code
    used = voices[0].used if voices else []
    summary = {
        "film_id": film_id, "script": str(script_path), "title": script["title"], "language": script["language"],
        "tier": tier, "status": term.get("status"), "error": data.get("error"), "step": data.get("step"),
        "film_seconds": data.get("film_seconds"), "lufs": qc.get("lufs"), "qc_ok": qc.get("ok"),
        "voice_provider": voice_ev.get("provider"), "voice_ids": used,
        "kokoro_lang_codes": [lang_code(v, script["language"]) for v in used],
        "rejects": data.get("rejects"), "flagged_shots": data.get("flagged_shots"),
        "fallbacks": data.get("fallbacks"), "wall_seconds": wall, "out": str(out),
    }
    (out / "story.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    log(f"story {film_id}: {term.get('status')} | {summary['film_seconds']} s | LUFS {summary['lufs']} | "
        f"voice {summary['voice_provider']} {used} lang {summary['kokoro_lang_codes']} | wall {wall} s | {out}"
        + (f" | error at {summary['step']}: {summary['error']}" if summary["error"] else ""))
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.story",
                                 description="Film a fixed story script (skips only the Writer).")
    ap.add_argument("script", type=Path, help="script JSON (studio/schemas/script.json), e.g. samples/stories/test_en.json")
    ap.add_argument("--tier", choices=TIERS, default="draft")
    ap.add_argument("--out", type=Path, default=None, help="job folder (default jobs/story_<script stem>)")
    a = ap.parse_args(argv)
    try:
        s = make_story(a.script, tier=a.tier, out=a.out)
    except StoryError as e:
        print(f"story: {e}", file=sys.stderr)
        return 2
    return 0 if s["status"] == "done" else 1


if __name__ == "__main__":
    raise SystemExit(main())

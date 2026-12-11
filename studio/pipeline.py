"""Live pipeline (T-029): one film = one asyncio task.

    Writer -> Voice (over the length cap -> Writer shortens, Voice reruns) -> Director
    -> Scenes + Critic loop on contact sheets (studio/agents/loop.py)
    -> Editor: full render (RENDER_PROCS parallel three_runner processes) + assemble -> final.mp4

Every blocking step runs in a worker thread (asyncio.to_thread); events from threads reach the
bus through loop.call_soon_threadsafe, so the event loop never blocks. Events keep the T-001
envelope {film_id, step, status, seconds, cost_inr, data} (event name `step`); the data fields
follow the T-017 extension, recorded in docs/decisions.md (T-029 lines).

Demo-day safety: a failing agent step falls back to its cached/fixture output (Writer -> fixture
script cut to the demo length, Director -> the deterministic stub plan, Critic -> QC-only verdicts,
Kokoro line -> macOS say, a kit that will not render -> its shots as motion cards) and the step's
event carries data.fallback {reason, source}. Only if Voice or the Editor cannot produce anything
does the film use the pre-rendered fallback film (FALLBACK_FILM, default jobs/_fallback/final.mp4;
terminal data.fallback = true); without one the film fails.

Spend: before every Claude call (Writer, shorten, Director, and EACH Critic call, so per Critic round)
the ledger (jobs/_cache/spend.json) is checked against BUDGET_INR, for tiers with cap_inr > 0 the
tier cap, and the per-film Claude ceiling FILM_CLAUDE_CAP_INR (default 25; refused once the film's
Claude spend is > 0 and >= the ceiling, so claude_cli at INR 0 never trips it). A refused Writer/
Director uses its fallback; a refused Critic call gets the QC-only verdict (disclosed in
critic_fallback). Claude cost (meta.cost_usd -> INR via $USD_INR) is recorded per call. jobs/<id>/cost.json = {film_id, tier,
currency, cost_inr, steps: [{step, wall_seconds, cost_inr, ...}], film_seconds, wall_seconds}. T-065: cost.json, the
terminal event and each step row with Claude calls also carry the API-equivalent shadow numbers (api_equivalent_usd,
api_equivalent_inr at API_EQUIVALENT_USD_INR, tokens_in, tokens_out, llm_calls, cached_calls); cost_inr stays the real spend.

STUB_AGENTS=1: every agent runs from fixtures (no network); the Critic loop seeds one disclosed
flaw so a reject -> fix -> pass always shows.

Events (T-035): no absolute disk paths (every *_path key is dropped; the /jobs/... *_url stays).
Order is monotone per step: scenes running -> scenes done -> critic running -> critic progress...
-> critic done. Critic cost: a progress event's cost_inr is that event's increment, the done event's
cost_inr is the Critic step total (as for every other step), data.cumulative_cost_inr is the Critic
total so far. The first event (writer running) carries run_film's first_data (e.g. data.tier when a
Hero request was downgraded). Cancel (task.cancel(), POST /films/{id}/cancel) sets run.cancel: render
and QC-render processes are killed within ~0.1 s, pending Critic calls are skipped, worker-thread
events are dropped, and the bus drops anything published after the terminal event.
jobs/<id>/terminal.json = the terminal event (read by GET /films/{id}/events after a restart).
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from studio.events import STEPS, TERMINAL_STEP, EventBus, make_event

log = logging.getLogger("studio.pipeline")

REPO_ROOT = Path(__file__).resolve().parent.parent
RUNNER = REPO_ROOT / "studio" / "render" / "three_runner.mjs"
KITS = ("office", "shop", "world", "motion")   # world: kits/world, six scenes (T-060/T-061)
RENDER_PROCS = 4            # docs/decisions.md (T-030 bench)
RUNNER_TIMEOUT_S = 600
HARD_MAX_SECONDS = 65.0
MAX_SHORTEN_ROUNDS = 2


class PipelineError(RuntimeError):
    pass


class FilmCancelled(BaseException):
    """Raised in a worker thread once run.cancel is set. BaseException on purpose: the Critic loop's
    `except Exception` fallbacks (failed retry render, failed Critic call) must not swallow a cancel."""


class SpendCeiling(RuntimeError):
    """A Claude call refused by the spend guard (the caller falls back)."""


class RenderError(RuntimeError):
    """A render process failed; .labels names the failing chunks (e.g. 'office 0..120')."""

    def __init__(self, msg: str, labels: list[str] | None = None):
        super().__init__(msg)
        self.labels = labels or []


# ---------------------------------------------------------------- settings

def stub_mode() -> bool:
    return os.environ.get("STUB_AGENTS", "").strip().lower() in ("1", "true", "yes")


def target_seconds(tier: str) -> float:
    """Film length the Writer aims at: FILM_TARGET_SECONDS, else 35 s for Draft (live demo, PLAN rev 2), else 60."""
    raw = os.environ.get("FILM_TARGET_SECONDS")
    if raw:
        return float(raw)
    return 35.0 if tier == "draft" else 60.0


def soft_max_seconds(target: float) -> float:
    """Voice longer than this sends the script back to the Writer: target + 5 s (40 s for the demo), max 65."""
    return min(HARD_MAX_SECONDS, target + 5.0)


def film_claude_cap() -> float:
    """Per-film Claude ceiling in INR: FILM_CLAUDE_CAP_INR, default 25."""
    try:
        return float(os.environ.get("FILM_CLAUDE_CAP_INR", "25"))
    except ValueError:
        return 25.0


def strip_paths(obj: Any) -> Any:
    """Copy of an event payload without absolute disk paths: every dict key ending in _path is dropped."""
    if isinstance(obj, dict):
        return {k: strip_paths(v) for k, v in obj.items() if not (isinstance(k, str) and k.endswith("_path"))}
    if isinstance(obj, list):
        return [strip_paths(v) for v in obj]
    return obj


def render_procs() -> int:
    try:
        return max(1, int(os.environ.get("RENDER_PROCS", RENDER_PROCS)))
    except ValueError:
        return RENDER_PROCS


_CUTS: set[str] = set()     # film ids with a pending manual cut (POST /films/{id}/fallback)
CUT_ERROR = "cut to the pre-rendered film"


def request_cut(film_id: str) -> bool:
    """Mark a running film for the manual cut; False if one is already pending. The caller then cancels the
    film's task: run_film's except branch sees the mark and serves the pre-rendered film instead of failing."""
    if film_id in _CUTS:
        return False
    _CUTS.add(film_id)
    return True


def consume_cut(film_id: str) -> bool:
    try:
        return film_id in _CUTS
    finally:
        _CUTS.discard(film_id)


def fallback_film(jobs_dir: Path) -> Path | None:
    p = Path(os.environ.get("FALLBACK_FILM") or Path(jobs_dir) / "_fallback" / "final.mp4")
    return p if p.is_file() else None


def _err(e: BaseException) -> str:
    return (f"{type(e).__name__}: {e}" if str(e) else type(e).__name__)[:400]


# failures that mean Claude itself is unreachable or hung (claude_cli / ollama / SDK wording), not a bad reply
_CLAUDE_DOWN_RE = re.compile(r"timed out|could not start|exited -?\d+|not reachable|APITimeoutError|"
                             r"APIConnectionError|ReadTimeout|ConnectTimeout", re.I)


# ---------------------------------------------------------------- voice provider

def pick_voice_name() -> str:
    """VOICE_PROVIDER, else kokoro if it imports (loads torch: call this in a thread), else say."""
    from studio import providers
    return (os.environ.get("VOICE_PROVIDER") or providers.default_voice_name()).strip().lower()


async def resolve_voice_name(fut: "asyncio.Future") -> str:
    """Await the shared startup voice Future WITHOUT letting this film's cancel (or manual cut) cancel it:
    a cancelled Future would fail every later film. If the shared Future is already cancelled or failed,
    pick the engine again once (in a thread)."""
    try:
        return await asyncio.shield(fut)
    except asyncio.CancelledError:
        if not fut.cancelled():
            raise                    # this film was cancelled; the shared Future lives on
    except Exception as e:  # noqa: BLE001
        log.warning("startup voice pick failed (%s); picking again", _err(e))
    return await asyncio.to_thread(pick_voice_name)


def startup_voice() -> str:
    """Run once at startup in a worker thread: pick the voice engine and, for Kokoro, load its
    pipeline (weights + spaCy) so the first film does not pay ~30 s. Never raises."""
    try:
        name = pick_voice_name()
    except Exception as e:  # noqa: BLE001
        log.warning("voice pick failed (%s); using say", _err(e))
        return "say"
    if name == "kokoro" and os.environ.get("VOICE_WARMUP", "1") != "0":
        try:
            from studio.providers.kokoro import DEFAULT_VOICE, _pipeline, lang_code
            _pipeline(lang_code(DEFAULT_VOICE, "en"))
        except Exception as e:  # noqa: BLE001 - per-line say fallback covers a broken Kokoro
            log.warning("kokoro warm-up failed (%s); lines will fall back to say", _err(e))
    return name


def _voice_base():
    from studio.providers.base import VoiceProvider
    return VoiceProvider


class FallbackVoice(_voice_base()):
    """The chosen engine per line; if it raises on a line (ProviderError or anything else), that one
    line is spoken by macOS `say` instead and the failure is logged in .fallbacks."""

    def __init__(self, primary, backup_factory: Callable[[], Any]):
        super().__init__(primary.tier_cap_inr, primary.film_id)
        self.primary = primary
        self.backup_factory = backup_factory
        self._backup = None
        self.name = primary.name
        self.fallbacks: list[dict[str, str]] = []

    def synth(self, text: str, voice: str, lang: str = "en") -> Path:
        try:
            return self.primary.synth(text, voice, lang)
        except Exception as e:  # noqa: BLE001
            if self.primary.name == "say":
                raise
            self.fallbacks.append({"text": text[:80], "error": _err(e)})
            log.warning("voice: %s failed on a line (%s); retrying that line with say", self.primary.name, _err(e))
            self.name = f"{self.primary.name}+say"
            if self._backup is None:
                self._backup = self.backup_factory()
            return self._backup.synth(text, voice, lang)


def make_voice_provider(name: str | None, tier: str, film_id: str, emotion: str | None = None):
    """Tests monkeypatch this to inject a fast fake engine. emotion (T-055) is this film's own-voice
    mode: it is set on this film's provider instance, never in the env, so it cannot leak to
    another film. run_film passes it only when the film asked for one."""
    from studio.providers import get_voice_provider
    primary = get_voice_provider(name, tier=tier, film_id=film_id)
    if emotion and hasattr(primary, "emotion"):
        primary.emotion = emotion
    preflight_fb = None
    check = getattr(primary, "preflight", None)
    if check is not None:  # myvoice (T-051): ask the consent gate once, before any line is spoken
        try:
            check()
        except Exception as e:  # noqa: BLE001 - refused: the WHOLE film uses the default voice, never a mix
            from studio.providers import default_voice_name
            backup = default_voice_name()
            log.warning("voice: %s refused before the film (%s); the whole film uses %s", primary.name, _err(e), backup)
            preflight_fb = {"reason": f"{primary.name} refused: {_err(e)}", "source": f"{backup} for the whole film"}
            primary = get_voice_provider(backup, tier=tier, film_id=film_id)
    provider = FallbackVoice(primary, lambda: get_voice_provider("say", tier=tier, film_id=film_id))
    provider.preflight_fallback = preflight_fb
    return provider


# ---------------------------------------------------------------- render processes

def run_processes(jobs: list[dict[str, Any]], *, timeout: float = RUNNER_TIMEOUT_S,
                  cancel: threading.Event | None = None, cwd: Path = REPO_ROOT) -> None:
    """Start every job's command at once (jobs: [{cmd, log, label}], stdout+stderr to its log), wait
    for all. On the first failure, a timeout, `cancel`, or KeyboardInterrupt, every sibling still
    running is killed; then RenderError carries each failing job's exit code and log tail.
    FileNotFoundError (no `node`) propagates."""
    procs: list[tuple[subprocess.Popen, Any, dict]] = []
    try:
        for j in jobs:
            fh = open(j["log"], "w")
            try:
                p = subprocess.Popen(j["cmd"], cwd=cwd, stdout=fh, stderr=subprocess.STDOUT)
            except BaseException:
                fh.close()
                raise
            procs.append((p, fh, j))
        deadline = time.monotonic() + timeout
        while True:
            codes = [p.poll() for p, _, _ in procs]
            bad = [(j, c) for (_, _, j), c in zip(procs, codes) if c not in (None, 0)]
            if bad:
                tails = []
                for j, c in bad:
                    try:
                        tail = Path(j["log"]).read_text(errors="replace")[-600:].strip()
                    except OSError:
                        tail = "(no log)"
                    tails.append(f"{j['label']}: exit {c}: {tail}")
                raise RenderError("render failed: " + " | ".join(tails), [j["label"] for j, _ in bad])
            if all(c == 0 for c in codes):
                return
            if cancel is not None and cancel.is_set():
                raise RenderError("render cancelled")
            if time.monotonic() > deadline:
                raise RenderError(f"render timed out after {timeout:.0f} s",
                                  [j["label"] for (_, _, j), c in zip(procs, codes) if c is None])
            time.sleep(0.1)
    finally:  # first failure / timeout / cancel / Ctrl-C: no orphan Chromium left behind
        for p, fh, _ in procs:
            if p.poll() is None:
                p.kill()
                try:
                    p.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            fh.close()


def frame_ranges(total: int, procs: int) -> list[tuple[int, int]]:
    """Split frames 0..total-1 into <= procs contiguous ranges (sizes differ by at most 1)."""
    procs = max(1, min(procs, total))
    bounds = [total * i // procs for i in range(procs + 1)]
    return [(a, b - 1) for a, b in zip(bounds, bounds[1:]) if b > a]


def shot_frames(spec: dict, fps: float) -> tuple[list[tuple[dict, int, int]], int]:
    """[(shot, first_frame, last_frame)] with the runner's own rules (first = ceil(start*fps - 1e-9),
    film = round(end*fps) frames), plus the film's frame count."""
    shots = sorted(spec["shots"], key=lambda s: s["start"])
    total = round(max(s["start"] + s["seconds"] for s in shots) * fps)
    out = []
    for i, s in enumerate(shots):
        a = math.ceil(s["start"] * fps - 1e-9)
        b = math.ceil(shots[i + 1]["start"] * fps - 1e-9) - 1 if i + 1 < len(shots) else total - 1
        if b >= a:
            out.append((s, a, b))
    return out, total


def render_plan(spec: dict, fps: float, procs: int, kit_of: Callable[[dict], Path]) -> tuple[list[dict], int]:
    """Group the film by kit. Each kit renders a PACKED spec: its segments (runs of consecutive shots
    on that kit) moved back to back by whole frames, so packed frame o+i has exactly the local time of
    global frame a+i; a never-rendered tail shot keeps the last packed frame inside the runner's range.
    Processes are shared out by frame count (>= 1 per kit). Returns ([{kit, spec, segments:[(a, o, n)],
    frames, chunks:[(from, to)]}], total_frames)."""
    frames, total = shot_frames(spec, fps)
    kits: dict[Path, dict] = {}
    prev_kit, seg = None, None
    for s, a, b in frames:
        kit = kit_of(s)
        k = kits.setdefault(kit, {"kit": kit, "shots": [], "segments": [], "frames": 0})
        if kit != prev_kit:
            seg = [a, k["frames"], 0]
            k["segments"].append(seg)
        shift = (seg[0] - seg[1]) / fps
        packed = copy.deepcopy(s)
        packed["start"] = s["start"] - shift
        k["shots"].append(packed)
        seg[2] += b - a + 1
        k["frames"] += b - a + 1
        prev_kit = kit
    plans = list(kits.values())
    # processes per kit, proportional to frames, at least one each
    n = max(procs, len(plans))
    alloc = [1] * len(plans)
    for _ in range(n - len(plans)):
        i = max(range(len(plans)), key=lambda j: plans[j]["frames"] / alloc[j])
        alloc[i] += 1
    for k, procs_k in zip(plans, alloc):
        tail = copy.deepcopy(k["shots"][-1])
        tail.update(start=k["frames"] / fps, seconds=1.0)
        k["spec"] = {"film": copy.deepcopy(spec.get("film", {})), "shots": k.pop("shots") + [tail]}
        k["segments"] = [tuple(s) for s in k["segments"]]
        k["chunks"] = frame_ranges(k["frames"], procs_k)
    return plans, total


def render_film(spec: dict, frames_dir: Path, *, fps: float, size: tuple[int, int], procs: int,
                cancel: threading.Event | None = None, kit_of: Callable[[dict], Path] | None = None) -> dict:
    """Full render of every frame into frames_dir/%05d.png (global numbers), all kits in parallel."""
    from studio.agents.scene_builder import kit_dir
    kit_of = kit_of or kit_dir
    frames_dir = Path(frames_dir)
    if frames_dir.exists():
        shutil.rmtree(frames_dir)
    frames_dir.mkdir(parents=True)
    work = frames_dir.parent / "render"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    plans, total = render_plan(spec, fps, procs, kit_of)
    jobs = []
    for k in plans:
        name = k["kit"].name
        kdir = work / name
        kdir.mkdir()
        spec_path = work / f"{name}_spec.json"
        spec_path.write_text(json.dumps(k["spec"], indent=1))
        for a, b in k["chunks"]:
            jobs.append({"cmd": ["node", str(RUNNER), str(k["kit"]), str(spec_path), str(kdir),
                                 "--from", str(a), "--to", str(b), "--fps", f"{fps:g}",
                                 "--width", str(size[0]), "--height", str(size[1])],
                         "log": work / f"{name}_{a:05d}_{b:05d}.log", "label": f"{name} {a}..{b}", "kit": name})
    t0 = time.monotonic()
    run_processes(jobs, cancel=cancel)
    wall = time.monotonic() - t0
    for k in plans:
        kdir = work / k["kit"].name
        for a, o, n in k["segments"]:
            for i in range(n):
                os.replace(kdir / f"{o + i:05d}.png", frames_dir / f"{a + i:05d}.png")
    got = len(list(frames_dir.glob("*.png")))
    if got != total:
        raise RenderError(f"render wrote {got} frames, expected {total}")
    shutil.rmtree(work, ignore_errors=True)
    return {"frames": total, "procs": len(jobs), "kits": {k["kit"].name: k["frames"] for k in plans},
            "wall_seconds": round(wall, 2), "fps": round(total / max(wall, 1e-6), 2)}


# ---------------------------------------------------------------- the film

def public_script(script: dict) -> dict:
    return {"title": script.get("title"), "language": script.get("language"), "genre": script.get("genre"),
            "target_seconds": script.get("target_seconds"), "punchline_card": script.get("punchline_card"),
            "lines": [{k: ln.get(k) for k in ("id", "beat", "scene_break", "headline", "text")}
                      for ln in script["lines"]]}


def public_shots(spec: dict) -> list[dict]:
    keys = ("id", "line_id", "engine", "location", "camera", "start", "seconds", "subject", "headline")
    return [{k: s.get(k) for k in keys} for s in spec["shots"]]


# T-065: the one USD -> INR rate of the "API-equivalent" shadow cost (cost.json, the terminal event, the page's
# meter). Fixed on purpose (not $USD_INR, which converts real spend): the number is a like-for-like comparison.
API_EQUIVALENT_USD_INR = 84.0


class FilmRun:
    def __init__(self, film_id: str, prompt: str, tier: str, bus: EventBus, job: Path,
                 tiers: dict[str, dict[str, Any]], voice_name: str | None):
        self.film_id, self.prompt, self.tier, self.bus, self.job = film_id, prompt, tier, bus, Path(job)
        self.tiers = tiers
        self.voice_name = voice_name
        self.loop = asyncio.get_running_loop()
        self.loop_thread = threading.get_ident()
        self.cancel = threading.Event()
        self.lock = threading.Lock()   # cost_inr / critic_inr are charged from Critic worker threads
        self.cost_inr = 0.0
        self.critic_inr = 0.0
        self.usage: dict[str, dict[str, Any]] = {}   # T-065: per step, see note_usage (shadow numbers, never billed)
        self.steps: list[dict[str, Any]] = []
        self.fallbacks: list[dict[str, Any]] = []
        self.t0 = time.monotonic()
        self.claude_down: str | None = None   # T-043 circuit breaker: set on the first Claude timeout/start/exit failure

    def url(self, rel: str | Path) -> str:
        return f"/jobs/{self.job.name}/{Path(rel).as_posix()}"

    # thread-safe: publish on the loop thread
    def emit(self, step: str, status: str, seconds: float = 0.0, cost_inr: float = 0.0,
             data: dict[str, Any] | None = None) -> None:
        """Publish one event (no *_path keys). From a worker thread: dropped once run.cancel is set, else
        handed to the loop (where the bus drops it if the terminal event got there first)."""
        data = strip_paths(dict(data or {}))
        data.setdefault("film_cost_inr", round(self.cost_inr, 2))
        data.setdefault("api_equivalent_inr", self.usage_totals()["api_equivalent_inr"])   # T-065: the page's meter
        ev = make_event(self.film_id, step, status, seconds, cost_inr, data)
        if threading.get_ident() == self.loop_thread:
            self.bus.publish(ev)
        elif not self.cancel.is_set():
            self.loop.call_soon_threadsafe(self.bus.publish, ev)

    def check_cancel(self) -> None:
        if self.cancel.is_set():
            raise FilmCancelled("cancelled")

    def step_done(self, step: str, t0: float, cost_inr: float = 0.0, **extra) -> float:
        wall = round(time.monotonic() - t0, 2)
        self.steps.append({"step": step, "wall_seconds": wall, "cost_inr": round(cost_inr, 2), **extra})
        return wall

    def fallback(self, step: str, reason: str, source: str) -> dict[str, str]:
        fb = {"reason": reason[:400], "source": source}
        self.fallbacks.append({"step": step, **fb})
        log.warning("film %s: %s fell back to %s: %s", self.film_id, step, source, reason)
        return fb

    def note_claude_failure(self, e: BaseException, meta: dict | None = None) -> None:
        """T-043 circuit breaker: after one Claude timeout or start/exit failure, every later Claude call of this
        film is skipped at once (guard() refuses it) and the step uses its existing fallback. A refusal or an
        invalid reply does not trip it: those are per-request, the next step may well succeed."""
        kind = (meta or {}).get("llm_failure")
        if not kind and _CLAUDE_DOWN_RE.search(_err(e)):
            kind = "timeout/start/exit"
        if kind and not self.claude_down:
            self.claude_down = f"{kind}: {_err(e)}"[:200]
            log.warning("film %s: Claude circuit breaker tripped (%s); later steps skip Claude", self.film_id,
                        self.claude_down)

    # spend guard, before every Claude call
    def guard(self) -> str | None:
        if self.claude_down:
            return f"claude down, skipped (circuit breaker after {self.claude_down})"
        if stub_mode():
            return None
        ceiling = film_claude_cap()
        with self.lock:
            spent = self.cost_inr
        if spent > 0 and spent >= ceiling - 1e-9:
            return f"spend guard: film Claude spend {spent:.2f} INR reached FILM_CLAUDE_CAP_INR {ceiling:g}"
        from studio.providers import spend
        cap = float(self.tiers.get(self.tier, {}).get("cap_inr", 0) or 0)
        try:
            # Draft's cap_inr 0 means "no paid media"; the Claude brain is checked against BUDGET_INR only
            spend.check(cap if cap > 0 else float("inf"), film_id=self.film_id)
        except spend.BudgetExceeded as e:
            return f"spend guard: {e}"
        return None

    def note_usage(self, step: str, meta: dict) -> None:
        """T-065: add one agent call's tokens and API-equivalent USD to the step's totals. Shadow numbers only:
        cost_inr (what was really billed; 0 on the flat-rate claude_cli login) is untouched. claude_cli: the
        CLI's own total_cost_usd and usage, summed in llm.py over the calls sharing this meta. anthropic_api:
        the billed cost_usd and input/output tokens. A cache hit made no call: it counts 0 and is marked
        (cached_calls)."""
        with self.lock:
            u = self.usage.setdefault(step, {"llm_calls": 0, "cached_calls": 0, "tokens_in": 0, "tokens_out": 0,
                                             "api_equivalent_usd": 0.0})
            if meta.get("cached"):
                u["cached_calls"] += 1
                return
            cli = "llm_calls" in meta
            calls = int(meta.get("llm_calls") or 0) if cli else (0 if meta.get("stub") else int(meta.get("attempts") or 0))
            usd = meta.get("api_equivalent_usd") if cli else (0.0 if meta.get("stub") else meta.get("cost_usd"))
            u["llm_calls"] += calls
            u["tokens_in"] += int(meta.get("tokens_in" if cli else "input_tokens") or 0)
            u["tokens_out"] += int(meta.get("tokens_out" if cli else "output_tokens") or 0)
            u["api_equivalent_usd"] += float(usd or 0.0)

    def usage_totals(self, step: str | None = None) -> dict[str, Any]:
        """T-065: the shadow numbers of one step (or the whole film). USD -> INR at API_EQUIVALENT_USD_INR."""
        with self.lock:
            rows = [dict(u) for s, u in self.usage.items() if step is None or s == step]
        usd = sum(r["api_equivalent_usd"] for r in rows)
        return {"api_equivalent_usd": round(usd, 4), "api_equivalent_inr": round(usd * API_EQUIVALENT_USD_INR, 2),
                "tokens_in": sum(r["tokens_in"] for r in rows), "tokens_out": sum(r["tokens_out"] for r in rows),
                "llm_calls": sum(r["llm_calls"] for r in rows), "cached_calls": sum(r["cached_calls"] for r in rows)}

    def charge(self, step: str, meta: dict) -> float:
        self.note_usage(step, meta)
        usd = float(meta.get("cost_usd") or 0)
        if usd <= 0 or meta.get("cached") or meta.get("stub"):
            return 0.0
        from studio.providers import spend
        inr = spend.usd_to_inr(usd)
        spend.record(f"claude:{step}", inr, self.film_id)
        with self.lock:
            self.cost_inr += inr
            if step == "critic":
                self.critic_inr += inr
        return inr

    def write_cost(self, film_seconds: float | None = None, fallback_label: str | None = None) -> None:
        # T-065: a step can have several rows (none today) or none (a film that failed mid-step): the step's
        # shadow numbers go on its first row, and by_step always has them
        steps, seen = [], set()
        for row in self.steps:
            if row["step"] in self.usage and row["step"] not in seen:
                seen.add(row["step"])
                row = {**row, **self.usage_totals(row["step"])}
            steps.append(row)
        cost = {"film_id": self.film_id, "tier": self.tier, "currency": "INR", "cost_inr": round(self.cost_inr, 2),
                **self.usage_totals(), "api_equivalent_usd_inr_rate": API_EQUIVALENT_USD_INR,
                "api_equivalent_note": "what these Claude calls would cost on the pay-per-token API; not billed "
                                       "(cost_inr is the real spend). Cached calls count 0.",
                "api_equivalent_by_step": {s: self.usage_totals(s) for s in list(self.usage)},
                "steps": steps, "film_seconds": film_seconds,
                "wall_seconds": round(time.monotonic() - self.t0, 2), "fallbacks": self.fallbacks,
                "stub_agents": stub_mode()}
        if fallback_label:   # the film in this folder is the pre-rendered one, not this run's output
            cost.update(fallback=True, fallback_label=fallback_label)
        (self.job / "cost.json").write_text(json.dumps(cost, indent=1))


# ---- steps (each runs in a worker thread)

def fit_offline(script: dict, target: float) -> dict:
    """Fixture/stub scripts (13 lines) cut to the demo length deterministically (no network)."""
    from studio.agents.writer import _stub_shorten, estimate_seconds, line_range
    lo, hi = line_range(target)
    if len(script["lines"]) > hi or estimate_seconds(script) > soft_max_seconds(target):
        script = _stub_shorten(script, estimate_seconds(script) - target)
        script["target_seconds"] = target
    return script


def do_writer(run: FilmRun) -> tuple[dict, dict, dict | None]:
    from studio.agents import writer
    from studio.schemas.validate import validate
    target = target_seconds(run.tier)
    meta: dict = {}
    fb = None
    reason = run.guard()
    if reason is None:
        try:
            script = writer.write_script(run.prompt, target, "en", meta=meta)
        except Exception as e:  # noqa: BLE001 - never blank the demo
            run.note_claude_failure(e, meta)
            reason = _err(e)
    if reason is not None:
        script = json.loads(writer.STUB_FIXTURE.read_text())
        fb = run.fallback("writer", reason, "fixture script")
    if fb or stub_mode():
        script = fit_offline(script, target)
    validate("script", script)
    return script, meta, fb


def do_shorten(run: FilmRun, script: dict, over_by: float) -> tuple[dict, dict, dict | None]:
    from studio.agents import writer
    meta: dict = {}
    reason = run.guard()
    if reason is None:
        try:
            return writer.shorten(script, over_by, meta=meta), meta, None
        except Exception as e:  # noqa: BLE001
            run.note_claude_failure(e, meta)
            reason = _err(e)
    return writer._stub_shorten(script, over_by), meta, run.fallback("writer", reason, "offline middle-line cut")


def do_voice_once(run: FilmRun, script: dict, provider, max_seconds: float) -> dict:
    from studio.agents.voice import run_voice
    try:
        return run_voice(script, run.job, provider, tier=run.tier, film_id=run.film_id, max_seconds=max_seconds)
    except Exception as e:  # noqa: BLE001 - whole-engine failure: one more try with say only
        if getattr(provider, "name", "") == "say":
            raise
        from studio.providers import get_voice_provider
        fb = run.fallback("voice", _err(e), "say (whole script)")
        res = run_voice(script, run.job, get_voice_provider("say", tier=run.tier, film_id=run.film_id),
                        tier=run.tier, film_id=run.film_id, max_seconds=max_seconds)
        res["fallback"] = fb
        return res


def do_director(run: FilmRun, script: dict, timeline: list[dict]) -> tuple[dict, dict, dict | None]:
    from studio.agents import director
    meta: dict = {}
    # the silent punchline end card (+2.5 s) only when the script has one AND the film stays <= 65 s
    end_card = bool(script.get("punchline_card")) and not director.check_timing(timeline, True)
    reason = run.guard()
    if reason is None:
        try:
            return director.direct_film(script, timeline, run.tier, KITS, meta=meta,
                                       end_card=end_card, prompt=run.prompt), meta, None
        except Exception as e:  # noqa: BLE001
            run.note_claude_failure(e, meta)
            reason = _err(e)
    place = director.film_place(script, run.prompt, KITS)      # T-061: the film's place, also offline
    kits = director.place_kits(place, KITS)
    engines = director.allowed_engines(run.tier, kits)
    shots = director.finalize(director.stub_plan(script, engines, kits), script, timeline, run.tier,
                              engines, kits, end_card, place)
    meta.update(place=place, match=director.picture_match(shots, script, place))
    return shots, meta, run.fallback("director", reason, "deterministic stub plan")


def picture_match_of(shots: dict, script: dict, meta: dict, prompt: str | None) -> dict | None:
    """The film's picture match (T-061) for cost.json and the Director event: share of 3d shots in the film's
    place, share of motion cards, off-place count (must be 0). Measured on the shots that will render."""
    try:
        from studio.agents import director
        return director.picture_match(shots, script, meta.get("place") or director.film_place(script, prompt, KITS))
    except Exception as e:  # noqa: BLE001 - a measurement never stops a film
        log.warning("picture match failed: %s", _err(e))
        return None


def fit_to_kits(spec: dict) -> tuple[dict, list[str]]:
    """Make every 3d shot renderable by its kit (a kit exits 1 on an unknown prop id, camera preset or
    time_of_day, which would cost the whole shot): unknown prop ids are dropped (aliases mapped, e.g.
    laptop -> monitor), an unsupported camera becomes the kit's closest preset, an unknown time_of_day
    becomes night. Returns (validated spec, notes). The Director's own output is kept in shots_director.json."""
    from studio.agents import scene_builder as sb
    from studio.schemas.validate import validate
    out = copy.deepcopy(spec)
    notes: list[str] = []
    near = {"overhead": "wide", "low": "pov", "tracking": "pushin", "pushin": "tracking", "pov": "closeup",
            "closeup": "pov", "wide": "pushin"}
    for s in out["shots"]:
        if sb.route(s) != "3d":
            continue
        if s.get("location") == "world":   # one kit, six scenes: the scene's own props, cameras and weather
            from studio.agents import director
            notes += [f"shot {s['id']}: world {n}" for n in director.fit_world_shot(s)]
            continue
        kit = sb.kit_dir(s)
        props = set(sb.kit_props(kit))
        kp = s.get("kit_params") or {}
        for key in ("props_on", "props_off"):
            ids = kp.get(key)
            if not ids or not props:
                continue
            keep = []
            for p in ids:
                p2 = sb.PROP_ALIASES.get(p, p)
                if p2 in props and p2 not in keep:
                    keep.append(p2)
                elif p2 not in props:
                    notes.append(f"shot {s['id']}: {kit.name} has no prop '{p}', dropped from {key}")
            kp[key] = keep or None
        cams = sb.kit_cameras(kit)
        if s.get("camera") not in cams:
            new = near.get(s.get("camera"), cams[0])
            new = new if new in cams else cams[0]
            notes.append(f"shot {s['id']}: {kit.name} has no '{s.get('camera')}' preset, using '{new}'")
            s["camera"] = new
        if kp and kp.get("time_of_day") not in (None, *sb.TIMES_OF_DAY):
            notes.append(f"shot {s['id']}: unknown time_of_day '{kp['time_of_day']}', using night")
            kp["time_of_day"] = "night"
    validate("shots", out)
    return out, notes


def stub_critic(shot, line, sheet, qc, tier, attempt):
    from studio.agents import critic
    return critic.apply_rules(critic.stub_verdict(shot, qc, attempt), tier, qc, shot)


def cancellable_renderer(run: FilmRun) -> Callable:
    """scene_builder.node_renderer with the runner under run_processes, so run.cancel kills a QC render
    within ~0.1 s (node_renderer's subprocess.run would keep Chromium alive up to its 180 s timeout)."""
    from studio.agents import scene_builder as sb

    def render(kit: Path, samples: list, out_dir: Path, tier: str) -> list[Path]:
        run.check_cancel()
        ts = sb.tier_settings(tier)
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        spec = sb.qc_spec(samples, {"title": "qc", "aspect": "9:16", "target_seconds": 15, "tier": tier})
        spec_path = out_dir / "qc_spec.json"
        spec_path.write_text(json.dumps(spec))
        cmd = ["node", str(sb.RUNNER), str(kit), str(spec_path), str(out_dir), "--from", "0",
               "--to", str(len(samples) - 1), "--fps", str(1.0 / sb.SLOT), "--width", str(ts["width"]),
               "--height", str(ts["height"])]
        try:
            run_processes([{"cmd": cmd, "log": out_dir / "runner.log", "label": f"{kit.name} qc"}],
                          timeout=180, cancel=run.cancel, cwd=sb.REPO_ROOT)
        except RenderError as e:
            run.check_cancel()
            raise sb.SceneBuildError(f"QC render of {kit.name} failed: {e}") from e
        except OSError as e:
            raise sb.SceneBuildError(f"QC render failed to run ({e})") from e
        run.check_cancel()
        paths = [out_dir / f"{k:05d}.png" for k in range(len(samples))]
        missing = [x.name for x in paths if not x.is_file()]
        if missing:
            raise sb.SceneBuildError(f"QC render of {kit.name} wrote no {missing[:3]}")
        return paths

    return render


def live_critic(run: FilmRun) -> Callable:
    """critic.critique per call, behind the cancel check and the spend guard (per call = per round);
    each call's cost is charged at once, so film_cost_inr moves during the loop. A refused call raises
    SpendCeiling: the loop gives that attempt the QC-only verdict, disclosed in critic_fallback."""
    from studio.agents import critic

    def judge(shot, line, sheet, qc, tier, attempt):
        run.check_cancel()
        reason = run.guard()
        if reason:
            raise SpendCeiling(reason)
        meta: dict = {}
        try:
            return critic.critique(shot, line, sheet, qc, tier=tier, attempt=attempt, meta=meta)
        except Exception as e:  # the loop gives this attempt the QC-only verdict; later calls skip Claude
            run.note_claude_failure(e, meta)
            raise
        finally:
            run.charge("critic", meta)

    return judge


def do_critic(run: FilmRun, shots: dict, script: dict) -> tuple[dict, dict | None]:
    """Scenes + Critic loop. Returns (result, fallback). On a loop failure the Director's shots ship
    unchecked (fallback says so). FilmCancelled propagates (the film is over)."""
    from studio.agents.loop import run_critic_loop
    t0 = time.monotonic()
    state = {"scenes_done": False, "running": None, "reported_inr": 0.0}
    reason = run.guard()
    critic_fb = run.fallback("critic", reason, "QC-only verdicts") if reason else None

    def scenes_done() -> None:
        if not state["scenes_done"]:
            state["scenes_done"] = True
            run.emit("scenes", "done", time.monotonic() - t0, 0.0, {"shots": len(shots["shots"])})

    def on_event(ev: dict) -> None:
        run.check_cancel()        # stops the loop between shots; nothing is emitted after a cancel
        data = dict(ev.get("data") or {})
        if critic_fb and ev["status"] in ("running", "done"):
            data["fallback"] = critic_fb
        if ev["status"] == "running":   # held until the QC renders are back: scenes done comes first
            state["running"] = data
            return
        scenes_done()
        if state["running"] is not None:
            run.emit("critic", "running", 0.0, 0.0, state.pop("running") or {})
            state["running"] = None
        with run.lock:
            cum = run.critic_inr
        data["cumulative_cost_inr"] = round(cum, 2)
        if ev["status"] == "done":
            secs, inr = time.monotonic() - t0, cum
        else:
            secs, inr = 0.0, cum - state["reported_inr"]
        state["reported_inr"] = cum
        run.emit("critic", ev["status"], secs, inr, data)

    try:
        res = run_critic_loop(shots, script, run.job, tier=run.tier, emit=on_event,
                              renderer=cancellable_renderer(run), hook_card=True,   # T-065: no flagged first frame
                              critic=stub_critic if critic_fb else live_critic(run))
        return res, critic_fb
    except Exception as e:  # noqa: BLE001 - the film still finishes, unchecked
        fb = run.fallback("critic", _err(e), "director shots shipped without QC")
        if not state["scenes_done"]:
            state["scenes_done"] = True
            run.emit("scenes", "done", time.monotonic() - t0, 0.0, {"fallback": fb})
        run.emit("critic", "running", 0.0, 0.0, {"fallback": fb})
        run.emit("critic", "done", time.monotonic() - t0, 0.0,
                 {"fallback": fb, "rejects": 0, "retries": 0, "flagged_shots": [], "shots": len(shots["shots"])})
        return {"shots": shots, "rejects": 0, "retries": 0, "flagged_shots": [], "cost_usd": 0.0,
                "seeded_flaw_shot": None}, fb


def do_render(run: FilmRun, spec: dict, script: dict) -> tuple[dict, dict, dict | None]:
    """Full render; a kit that fails has its shots turned into motion cards and the film re-renders."""
    from studio.agents import scene_builder as sb
    ts = sb.tier_settings(run.tier)
    fps, size = ts["fps"], (ts["width"], ts["height"])
    lines = {ln["id"]: ln["text"] for ln in script["lines"]}
    fb = None
    for attempt in range(3):
        try:
            r = render_film(spec, run.job / "frames", fps=fps, size=size, procs=render_procs(), cancel=run.cancel)
            return r, spec, fb
        except RenderError as e:
            if run.cancel.is_set() or attempt == 2:
                raise
            bad = {lbl.split(" ")[0] for lbl in e.labels} - {"motion"}
            if not bad:
                raise
            spec = copy.deepcopy(spec)
            spec["shots"] = [sb.to_motion(s, lines.get(s["line_id"])) if sb.kit_dir(s).name in bad else s
                             for s in spec["shots"]]
            fb = run.fallback("editor", _err(e), f"kit(s) {sorted(bad)} replaced by motion cards")
            run.emit("editor", "progress", 0.0, 0.0, {"fallback": fb})
            (run.job / "shots.json").write_text(json.dumps(spec, ensure_ascii=False, indent=2))
    raise PipelineError("unreachable")


def do_editor(run: FilmRun, script: dict) -> dict:
    from studio.agents import editor
    from studio.render import assemble as av
    # T-043: check run.cancel before each ffmpeg step, so a cut film's orphaned thread stops early
    label = getattr(run, "ai_label", None)  # set after Voice, only for a consented own-voice film (T-051)
    qc = editor.assemble(run.job, run.tier, script=script, check=run.check_cancel,
                         **({"ai_label": label} if label else {}))
    qc = av.ensure_loudness(run.job, qc, check=run.check_cancel)
    run.check_cancel()
    poster = run.job / "poster.jpg"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "1", "-i", str(run.job / "final.mp4"), "-frames:v", "1",
                    "-q:v", "3", str(poster)], capture_output=True)
    if os.environ.get("KEEP_FRAMES", "0") != "1":
        shutil.rmtree(run.job / "frames", ignore_errors=True)   # ~1 MB per PNG; final.mp4 is the record
    return qc


async def run_film(film_id: str, prompt: str, tier: str, bus: EventBus, *, job: Path,
                   tiers: dict[str, dict[str, Any]], voice_name: "asyncio.Future | str | None" = None,
                   on_finish: Callable[[str, str, float], None] | None = None,
                   first_data: dict[str, Any] | None = None,
                   voice: str | None = None, emotion: str | None = None) -> None:
    """The live chain for one film. Always ends with exactly one terminal `film` event.
    first_data is merged into the first event's data (writer running).
    voice / emotion (T-055) are this film's own choice: "myvoice" = the enrolled own voice whatever
    VOICE_PROVIDER says; "default" = the studio voice, never the clone; None = VOICE_PROVIDER as before."""
    run = FilmRun(film_id, prompt, tier, bus, job, tiers, None)
    status, error, current = "failed", None, None
    final: dict[str, Any] = {}
    film_seconds = None
    to_thread = asyncio.to_thread
    try:
        # 1. Writer
        current = "writer"
        run.emit("writer", "running", data=first_data)
        t0 = time.monotonic()
        script, meta, fb = await to_thread(do_writer, run)
        inr = run.charge("writer", meta)
        (run.job / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
        run.emit("writer", "done", time.monotonic() - t0, inr,
                 {"script": public_script(script), "fallback": fb, "stub": stub_mode()})
        run.step_done("writer", t0, inr, lines=len(script["lines"]), cached=bool(meta.get("cached")),
                      **({"fallback": fb} if fb else {}))

        # 2. Voice (BEFORE the Director: shots are cut to measured audio)
        current = "voice"
        run.emit("voice", "running")
        t0 = time.monotonic()
        if voice == "myvoice":
            run.voice_name = "myvoice"
        elif isinstance(voice_name, asyncio.Future) or asyncio.isfuture(voice_name):
            run.voice_name = await resolve_voice_name(voice_name)
        elif voice_name is None:
            run.voice_name = await to_thread(pick_voice_name)
        else:
            run.voice_name = voice_name
        if voice == "default" and run.voice_name == "myvoice":   # asked for the studio voice: not the clone
            from studio import providers
            run.voice_name = await to_thread(providers.default_voice_name)
        provider = await to_thread(make_voice_provider, run.voice_name, tier, film_id,
                                   **({"emotion": emotion} if emotion else {}))
        target = target_seconds(tier)
        cap = soft_max_seconds(target)
        shorten_cost = 0.0
        rounds = 0
        while True:
            v = await to_thread(do_voice_once, run, script, provider, cap)
            if not v["error"]:
                break
            if rounds >= MAX_SHORTEN_ROUNDS:
                if v["total_seconds"] <= HARD_MAX_SECONDS:
                    run.emit("voice", "progress", 0.0, 0.0, {"warning": f"voice {v['total_seconds']} s is over "
                             f"the {cap:g} s target cap after {rounds} cuts; under the 65 s maximum, continuing"})
                    break
                raise PipelineError(f"voice is {v['total_seconds']} s after {rounds} Writer cuts (max 65 s)")
            rounds += 1
            over = round(v["total_seconds"] - target, 2)
            run.emit("voice", "progress", 0.0, 0.0, {"over_length": {"total_seconds": v["total_seconds"],
                                                                      "max_seconds": cap, "round": rounds}})
            script, meta, fb = await to_thread(do_shorten, run, script, over)
            inr = run.charge("writer", meta)
            shorten_cost += inr
            (run.job / "script.json").write_text(json.dumps(script, ensure_ascii=False, indent=2))
            run.emit("writer", "progress", 0.0, inr, {"script": public_script(script), "fallback": fb,
                                                       "shortened": {"over_by": over, "round": rounds}})
        line_fbs = list(getattr(provider, "fallbacks", []))
        pre_fb = getattr(provider, "preflight_fallback", None)
        voice_fb = v.get("fallback") or (run.fallback("voice", f"{len(line_fbs)} line(s) failed on "
                                                      f"{provider.primary.name}", "say for those lines")
                                         if line_fbs else None)
        if pre_fb and not voice_fb:
            voice_fb = run.fallback("voice", pre_fb["reason"], pre_fb["source"])
        run.ai_label = v.get("label") if v.get("cloned_voice") else None
        voice_data = {"provider": v["provider"], "total_seconds": v["total_seconds"],
                      "lines": [{"line_id": t["line_id"], "start": t["start"], "seconds": t["seconds"],
                                 "audio_url": run.url(t["file"])} for t in v["timeline"]],
                      "voice_url": run.url("voice.wav"), "shorten_rounds": rounds,
                      "line_fallbacks": line_fbs, "fallback": voice_fb,
                      **({"cloned_voice": True, "label": v.get("label"), "note": v.get("note")}
                         if v.get("cloned_voice") else {})}
        run.emit("voice", "done", time.monotonic() - t0, 0.0, {"voice": voice_data})
        run.step_done("voice", t0, 0.0, provider=v["provider"], audio_seconds=v["total_seconds"],
                      shorten_rounds=rounds, shorten_cost_inr=round(shorten_cost, 2),
                      **({"fallback": voice_fb} if voice_fb else {}))

        # 3. Director
        current = "director"
        run.emit("director", "running")
        t0 = time.monotonic()
        shots, meta, fb = await to_thread(do_director, run, script, v["timeline"])
        inr = run.charge("director", meta)
        (run.job / "shots_director.json").write_text(json.dumps(shots, ensure_ascii=False, indent=2))
        try:
            shots, kit_fit = await to_thread(fit_to_kits, shots)
        except Exception as e:  # noqa: BLE001 - keep the Director's shots; the render fallbacks still apply
            kit_fit = [f"kit fit skipped: {_err(e)}"]
        (run.job / "shots.json").write_text(json.dumps(shots, ensure_ascii=False, indent=2))
        match = picture_match_of(shots, script, meta, run.prompt)
        run.emit("director", "done", time.monotonic() - t0, inr,
                 {"shots": public_shots(shots), "fallback": fb, "kit_fit": kit_fit, "match": match})
        run.step_done("director", t0, inr, shots=len(shots["shots"]), match=match,
                      seconds=[s["seconds"] for s in shots["shots"]], **({"fallback": fb} if fb else {}))

        # 4. Scenes + Critic on contact sheets (the loop emits the critic events)
        current = "critic"
        run.emit("scenes", "running", 0.0, 0.0, {"shots": len(shots["shots"])})
        t0 = time.monotonic()
        res, fb = await to_thread(do_critic, run, shots, script)
        inr = run.critic_inr   # charged per Critic call (live_critic)
        final_shots = res["shots"]
        (run.job / "shots.json").write_text(json.dumps(final_shots, ensure_ascii=False, indent=2))
        run.step_done("critic", t0, inr, rejects=res["rejects"], retries=res["retries"],
                      flagged_shots=res["flagged_shots"], seeded_flaw_shot=res.get("seeded_flaw_shot"),
                      hook_shot_replaced=res.get("hook_shot_replaced"),
                      **({"fallback": fb} if fb else {}))

        # 5. Editor: full render + assemble
        current = "editor"
        run.emit("editor", "running")
        t0 = time.monotonic()
        r, final_shots, fb = await to_thread(do_render, run, final_shots, script)
        run.step_done("render", t0, 0.0, **r, **({"fallback": fb} if fb else {}))
        run.emit("editor", "progress", time.monotonic() - t0, 0.0, {"render": r})
        t1 = time.monotonic()
        qc = await to_thread(do_editor, run, script)
        film_seconds = qc["film_seconds"]
        run.step_done("editor", t1, 0.0, lufs=qc["lufs"], qc_ok=qc["ok"], extra_loudness_passes=qc["lufs_extra_passes"])
        qc_public = {k: qc.get(k) for k in ("ok", "lufs", "lufs_ok", "true_peak", "duration", "frames",
                                            "voice_clipped_seconds", "lufs_extra_passes")}
        run.emit("editor", "done", time.monotonic() - t0, 0.0, {"video_url": run.url("final.mp4"), "qc": qc_public})
        current = None
        status = "done"
        final = {"steps": list(STEPS), "video_url": run.url("final.mp4"), "poster_url": run.url("poster.jpg"),
                 "film_seconds": film_seconds, "fallback": False, "fallbacks": run.fallbacks,
                 "flagged_shots": res["flagged_shots"], "rejects": res["rejects"],
                 "hook_shot_replaced": res.get("hook_shot_replaced"),
                 "seeded_flaw_shot": res.get("seeded_flaw_shot"), "title": script.get("title"),
                 "cost_url": run.url("cost.json"), "qc": qc_public, "stub": stub_mode()}
    except BaseException as exc:  # incl. CancelledError on shutdown
        run.cancel.set()           # kills any render processes still running in a worker thread
        cancelled = isinstance(exc, (asyncio.CancelledError, FilmCancelled))
        cut = cancelled and consume_cut(film_id)       # POST /films/{id}/fallback: the demo cut
        error = CUT_ERROR if cut else "cancelled" if cancelled else _err(exc)
        if current:
            run.emit(current, "failed", 0.0, 0.0, {"error": error, **({"cut": True} if cut else {})})
        if (cut or not cancelled) and fallback_film(run.job.parent) is not None:
            try:
                fbd = serve_fallback(run)
                if fbd:
                    status = "done"
                    final = {"steps": list(STEPS), **fbd, "fallbacks": run.fallbacks, "error": error,
                             "step": current, "flagged_shots": [], "manual_cut": cut}
            except Exception as e:  # noqa: BLE001 - e.g. disk full: the film then fails, the stream still ends
                error = f"{error}; fallback film copy failed: {_err(e)}"
        if status != "done":
            final = {"error": error, "step": current, "fallbacks": run.fallbacks}
        if not isinstance(exc, (Exception, FilmCancelled)):
            _finish(run, status, final, film_seconds, on_finish)
            raise
    _finish(run, status, final, film_seconds, on_finish)


FALLBACK_VIDEO, FALLBACK_POSTER = "fallback.mp4", "fallback_poster.jpg"


def serve_fallback(run: FilmRun) -> dict | None:
    """use_fallback's terminal data, but the pre-rendered film is served from its own files (fallback.mp4,
    fallback_poster.jpg), copied straight from the source: after a cut, the Editor's orphaned ffmpeg may
    still write final.mp4 / poster.jpg, and must not replace the film on screen (T-043)."""
    from studio.fallback import use_fallback   # lazy: it imports this module
    fbd = use_fallback(run.job, video_name=FALLBACK_VIDEO, poster_name=FALLBACK_POSTER)   # one copy (T-047)
    return fbd


def _finish(run: FilmRun, status: str, final: dict, film_seconds, on_finish) -> None:
    try:
        run.write_cost(film_seconds, (final.get("fallback_label") or "Pre-rendered earlier today")
                       if final.get("fallback") is True else None)
    except Exception as e:  # noqa: BLE001
        final["cost_error"] = _err(e)
    if on_finish:
        try:
            on_finish(run.film_id, status, round(run.cost_inr, 2))
        except Exception as e:  # noqa: BLE001
            final["db_error"] = _err(e)
    final.update(run.usage_totals())   # T-065: api_equivalent_usd/_inr, tokens_in/_out, llm_calls, cached_calls
    ev = make_event(run.film_id, TERMINAL_STEP, status, time.monotonic() - run.t0, run.cost_inr,
                    strip_paths(final))
    try:   # GET /films/{id}/events after a restart replays this (video, poster, title or the error)
        (run.job / "terminal.json").write_text(json.dumps(ev, ensure_ascii=False, indent=1))
    except OSError as e:
        log.warning("film %s: terminal.json not written (%s)", run.film_id, _err(e))
    run.bus.publish(ev)

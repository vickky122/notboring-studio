"""T-029 live pipeline: render planning, process pool, voice fallback, kit fit, agent fallbacks,
and one whole film through POST /films (STUB_AGENTS=1, tiny frame size, tone voice)."""
import asyncio
import copy
import json
import math
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import pipeline  # noqa: E402
from studio.events import EventBus  # noqa: E402
from studio.providers.base import ProviderError, VoiceProvider  # noqa: E402

HAS_RUNNER = shutil.which("node") is not None and (ROOT / "node_modules" / "playwright").exists()
PY = sys.executable


def _spec(cuts, kits):
    shots, t = [], 0.0
    for i, (sec, kit) in enumerate(zip(cuts, kits), start=1):
        shots.append({"id": i, "line_id": i, "start": round(t, 2), "seconds": sec, "kit": kit})
        t += sec
    return {"film": {"tier": "draft"}, "shots": shots}


# ---------------------------------------------------------------- render plan

def test_render_plan_packs_each_kit_with_identical_local_times():
    fps = 24
    spec = _spec([2.5, 3.27, 4.01, 2.89, 3.33, 4.6], ["office", "motion", "office", "shop", "office", "motion"])
    plans, total = pipeline.render_plan(spec, fps, 4, lambda s: Path("kits") / s["kit"])
    assert total == round((spec["shots"][-1]["start"] + spec["shots"][-1]["seconds"]) * fps)
    assert sum(len(p["chunks"]) for p in plans) == 4 and all(p["chunks"] for p in plans)
    frames, _ = pipeline.shot_frames(spec, fps)
    owner = {f: (s, a) for s, a, b in frames for f in range(a, b + 1)}
    covered = []
    for p in plans:
        shots = sorted(p["spec"]["shots"], key=lambda s: s["start"])
        # chunks cover the packed range exactly once
        assert [f for a, b in p["chunks"] for f in range(a, b + 1)] == list(range(p["frames"]))
        # the runner's own frame count keeps the last packed frame in range (tail shot)
        assert round(max(s["start"] + s["seconds"] for s in shots) * fps) > p["frames"] - 1
        for a, o, n in p["segments"]:
            for i in range(n):
                g, f = a + i, o + i
                covered.append(g)
                pick = [s for s in shots if s["start"] <= f / fps + 1e-9][-1]      # runner shotAt
                orig, _ = owner[g]
                assert pick["id"] == orig["id"] and pick["kit"] == p["kit"].name
                assert f / fps - pick["start"] == pytest.approx(g / fps - orig["start"], abs=1e-9)
    assert sorted(covered) == list(range(total))


def test_frame_ranges_shared_with_smoke():
    from studio import smoke
    assert smoke.frame_ranges is pipeline.frame_ranges
    assert pipeline.frame_ranges(10, 4) == [(0, 1), (2, 4), (5, 6), (7, 9)]


# ---------------------------------------------------------------- process pool

def test_run_processes_kills_siblings_on_first_failure(tmp_path):
    marker = tmp_path / "survived"
    jobs = [
        {"cmd": [PY, "-c", "import sys; print('boom on stderr', file=sys.stderr); sys.exit(3)"],
         "log": tmp_path / "a.log", "label": "a 0..9"},
        {"cmd": [PY, "-c", f"import time; time.sleep(20); open({str(marker)!r}, 'w')"],
         "log": tmp_path / "b.log", "label": "b 10..19"},
    ]
    t0 = time.monotonic()
    with pytest.raises(pipeline.RenderError) as ei:
        pipeline.run_processes(jobs, timeout=60)
    assert time.monotonic() - t0 < 10
    assert "a 0..9: exit 3" in str(ei.value) and "boom on stderr" in str(ei.value)
    assert ei.value.labels == ["a 0..9"]
    time.sleep(0.3)
    assert not marker.exists()


def test_run_processes_cancel_and_success(tmp_path):
    ok = [{"cmd": [PY, "-c", "print('hi')"], "log": tmp_path / f"{i}.log", "label": str(i)} for i in range(3)]
    pipeline.run_processes(ok, timeout=30)
    cancel = threading.Event()
    threading.Timer(0.3, cancel.set).start()
    slow = [{"cmd": [PY, "-c", "import time; time.sleep(20)"], "log": tmp_path / "s.log", "label": "s"}]
    t0 = time.monotonic()
    with pytest.raises(pipeline.RenderError, match="cancelled"):
        pipeline.run_processes(slow, timeout=60, cancel=cancel)
    assert time.monotonic() - t0 < 5


def test_run_processes_missing_program_raises_file_not_found(tmp_path):
    with pytest.raises(FileNotFoundError):
        pipeline.run_processes([{"cmd": ["definitely-not-node-xyz"], "log": tmp_path / "x.log", "label": "x"}])


# ---------------------------------------------------------------- voice fallback

class Broken(VoiceProvider):
    name = "kokoro"

    def synth(self, text, voice, lang="en"):
        if "fail" in text:
            raise ProviderError("kokoro exploded")
        return Path(f"/k/{text}.wav")


class Backup(VoiceProvider):
    name = "say"

    def synth(self, text, voice, lang="en"):
        return Path(f"/say/{text}.wav")


def test_kokoro_line_failure_retries_that_line_with_say():
    v = pipeline.FallbackVoice(Broken(), Backup)
    assert v.synth("ok line", "af_heart") == Path("/k/ok line.wav") and v.name == "kokoro"
    assert v.synth("this will fail", "af_heart") == Path("/say/this will fail.wav")
    assert v.name == "kokoro+say" and len(v.fallbacks) == 1
    assert "kokoro exploded" in v.fallbacks[0]["error"]
    assert v.synth("ok again", "af_heart") == Path("/k/ok again.wav")   # later lines go back to Kokoro


def test_say_failure_is_not_masked():
    class BadSay(Backup):
        def synth(self, text, voice, lang="en"):
            raise ProviderError("no say")
    with pytest.raises(ProviderError):
        pipeline.FallbackVoice(BadSay(), Backup).synth("x", "v")


# ---------------------------------------------------------------- kit fit

def test_fit_to_kits_drops_unknown_props_and_fixes_cameras():
    spec = json.loads((ROOT / "tests" / "fixtures" / "shots_valid.json").read_text())
    spec["film"]["tier"] = "draft"
    for s in spec["shots"]:
        if s["engine"] == "3d":
            s["location"] = "office"
    s3d = [s for s in spec["shots"] if s["engine"] == "3d"]
    s3d[0]["kit_params"]["props_on"] = ["phone", "laptop", "server_rack"]
    s3d[1]["location"], s3d[1]["camera"] = "shop", "overhead"
    out, notes = pipeline.fit_to_kits(spec)
    a = next(s for s in out["shots"] if s["id"] == s3d[0]["id"])
    b = next(s for s in out["shots"] if s["id"] == s3d[1]["id"])
    assert a["kit_params"]["props_on"] == ["phone", "monitor"]
    assert b["camera"] == "wide"
    assert any("server_rack" in n for n in notes) and any("overhead" in n for n in notes)


# ---------------------------------------------------------------- agent fallbacks (no rendering)

def test_writer_and_director_failures_fall_back(monkeypatch, tmp_path):
    from studio.agents import director, writer
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))

    def boom(*a, **k):
        raise writer.WriterError("API down")

    monkeypatch.setattr(writer, "write_script", boom)
    monkeypatch.setattr(director, "direct_film", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network")))

    async def go():
        run = pipeline.FilmRun("f1", "why is the sky blue", "draft", EventBus(), tmp_path, {"draft": {"cap_inr": 0}}, None)
        script, meta, fb = await asyncio.to_thread(pipeline.do_writer, run)
        assert fb["source"] == "fixture script" and "API down" in fb["reason"]
        assert 8 <= len(script["lines"]) <= 10 and script["target_seconds"] == 35
        # a made-up timeline, 3.3 s per line
        tl, t = [], 0.0
        for ln in script["lines"]:
            tl.append({"line_id": ln["id"], "start": round(t, 3), "end": round(t + 3.0, 3), "seconds": 3.0})
            t += 3.3
        shots, meta, fb2 = await asyncio.to_thread(pipeline.do_director, run, script, tl)
        assert fb2["source"] == "deterministic stub plan" and shots["shots"]
        assert [f["step"] for f in run.fallbacks] == ["writer", "director"]

    asyncio.run(go())


def test_budget_exceeded_uses_fallback_without_calling_claude(monkeypatch, tmp_path):
    from studio.agents import writer
    from studio.providers import spend
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    (tmp_path / "cache").mkdir()
    monkeypatch.setenv("BUDGET_INR", "1")
    spend.record("claude:writer", 2.0, "older-film")
    called = []
    monkeypatch.setattr(writer, "write_script", lambda *a, **k: called.append(1))

    async def go():
        run = pipeline.FilmRun("f2", "x", "draft", EventBus(), tmp_path, {"draft": {"cap_inr": 0}}, None)
        _, _, fb = await asyncio.to_thread(pipeline.do_writer, run)
        assert "spend guard" in fb["reason"] and called == []

    asyncio.run(go())


@pytest.fixture
def live_client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "jobs" / "_cache"))
    monkeypatch.setenv("AUTEUR_PIPELINE", "live")
    monkeypatch.setenv("VOICE_PROVIDER", "say")
    monkeypatch.delenv("AUTEUR_STEP_SECONDS", raising=False)
    from studio.main import create_app
    with TestClient(create_app()) as c:
        c.tmp = tmp_path
        yield c


def read_events(client, film_id):
    evs = []
    with client.stream("GET", f"/films/{film_id}/events") as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                evs.append(json.loads(line[5:].strip()))
    return evs


def test_unrecoverable_failure_uses_prerendered_film(live_client, monkeypatch, tmp_path):
    pre = tmp_path / "pre.mp4"
    pre.write_bytes(b"not really a film")
    monkeypatch.setenv("FALLBACK_FILM", str(pre))
    monkeypatch.setattr(pipeline, "do_writer", lambda run: (_ for _ in ()).throw(RuntimeError("disk on fire")))
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    evs = read_events(live_client, fid)
    assert [(e["step"], e["status"]) for e in evs][-2:] == [("writer", "failed"), ("film", "done")]
    last = evs[-1]["data"]
    assert last["fallback"] is True and "disk on fire" in last["error"]
    assert live_client.get(last["video_url"]).content == b"not really a film"
    assert json.loads((tmp_path / "jobs" / fid / "cost.json").read_text())["film_id"] == fid

    monkeypatch.setenv("FALLBACK_FILM", str(tmp_path / "missing.mp4"))
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    last = read_events(live_client, fid)[-1]
    assert last["status"] == "failed" and last["data"]["step"] == "writer"
    assert live_client.get(f"/films/{fid}").json()["status"] == "failed"


def test_jobs_cache_is_not_served(live_client):
    cache = live_client.tmp / "jobs" / "_cache"
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "spend.json").write_text("{}")
    assert live_client.get("/jobs/_cache/spend.json").status_code == 404


# ---------------------------------------------------------------- whole film

class ToneVoice(VoiceProvider):
    """0.27 s of modulated tone per word: speech-like lengths, no engine."""
    name = "tone"

    def __init__(self, out_dir):
        super().__init__(0.0, None)
        self.out_dir, self.n = Path(out_dir), 0

    def synth(self, text, voice, lang="en"):
        self.n += 1
        out = self.out_dir / f"tone_{self.n}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "aevalsrc='0.2*sin(2*PI*220*t)*(0.6+0.4*sin(2*PI*4*t))':s=24000",
                        "-t", f"{0.27 * len(text.split()):.3f}", "-ac", "1", "-c:a", "pcm_s16le", str(out)], check=True)
        return out


@pytest.mark.skipif(not HAS_RUNNER, reason="needs node + playwright (symlink kits node_modules)")
def test_judge_prompt_to_final_mp4_through_post_films(live_client, monkeypatch, tmp_path):
    """STUB_AGENTS=1 whole chain at 180x320 @ 6 fps: script, voice, shots, a seeded reject with
    before/after frames on disk, full render, final.mp4 at -15.3 LUFS, cost.json."""
    from studio.agents import scene_builder as sb
    from studio.render import assemble as av
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.delenv("SEED_FLAW_SHOT", raising=False)
    tiers = json.loads((ROOT / "studio" / "tiers.json").read_text())
    tiers["draft"].update(resolution=[180, 320], fps=6)
    tfile = tmp_path / "tiers.json"
    tfile.write_text(json.dumps(tiers))
    monkeypatch.setenv("AUTEUR_TIERS", str(tfile))     # Editor (load_tiers)
    real_ts = sb.tier_settings
    monkeypatch.setattr(sb, "tier_settings", lambda tier: {**real_ts(tier), "fps": 6.0, "width": 180, "height": 320})
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda name, tier, film_id: ToneVoice(tmp_path))

    r = live_client.post("/films", json={"prompt": "Why does my phone battery die faster in winter?", "tier": "draft"})
    assert r.status_code == 201
    fid = r.json()["id"]
    evs = read_events(live_client, fid)
    job = tmp_path / "jobs" / fid
    last = evs[-1]
    assert last["step"] == "film" and last["status"] == "done", last
    for ev in evs:
        assert set(ev) == {"film_id", "step", "status", "seconds", "cost_inr", "data"}
    assert [e["step"] for e in evs if e["status"] == "running"] == list(pipeline.STEPS)
    assert [e["step"] for e in evs if e["status"] == "done"] == list(pipeline.STEPS) + ["film"]
    by = {(e["step"], e["status"]): e for e in evs}
    script = by[("writer", "done")]["data"]["script"]
    assert 8 <= len(script["lines"]) <= 10 and script["lines"][0]["text"]
    voice = by[("voice", "done")]["data"]["voice"]
    assert 20 <= voice["total_seconds"] <= 45 and len(voice["lines"]) == len(script["lines"])
    assert live_client.get(voice["lines"][0]["audio_url"]).status_code == 200
    shots = by[("director", "done")]["data"]["shots"]
    assert shots and all(2.5 <= s["seconds"] <= 5 for s in shots)
    verdicts = [e["data"]["verdict"] for e in evs if e["step"] == "critic" and e["status"] == "progress"]
    rejects = [v for v in verdicts if v["verdict"] == "reject"]
    assert rejects, verdicts
    fixed = [v for v in verdicts if v["attempt"] > 1 and v["before_url"]]
    assert fixed
    for v in rejects[:1] + fixed[:1]:
        for u in (v["frame_url"], v.get("before_url")):
            if u:
                assert (tmp_path / "jobs" / u.removeprefix("/jobs/")).is_file()
                assert live_client.get(u).status_code == 200
    assert last["data"]["seeded_flaw_shot"] is not None and last["data"]["fallback"] is False
    # final film
    final = job / "final.mp4"
    assert final.is_file() and live_client.get(last["data"]["video_url"]).status_code == 200
    loud = av.measure_lufs(final)
    assert abs(loud["lufs"] - av.TARGET_LUFS) <= 0.5
    info = av.probe(final)
    assert (info["width"], info["height"]) == (180, 320)
    assert info["frames"] == round(last["data"]["film_seconds"] * 6)   # film_seconds = frames / fps
    cost = json.loads((job / "cost.json").read_text())
    assert [s["step"] for s in cost["steps"]] == ["writer", "voice", "director", "critic", "render", "editor"]
    assert cost["cost_inr"] == 0 and all("wall_seconds" in s for s in cost["steps"])
    assert live_client.get(f"/films/{fid}").json()["status"] == "done"


# ---------------------------------------------------------------- T-035: Critic events, spend, cancel

SCRIPT = json.loads((ROOT / "tests" / "fixtures" / "script_valid.json").read_text())
SHOTS = json.loads((ROOT / "tests" / "fixtures" / "shots_valid.json").read_text())


def fake_loop(n=3, block_in_renderer=False):
    """Stands in for studio.agents.loop.run_critic_loop: same emit shapes (incl. *_path keys), calls the
    critic it is given once per shot; optionally first blocks in the renderer it is given."""
    def run(spec, script, film_dir, *, tier, emit, renderer=None, critic=None, **kw):
        emit({"step": "critic", "status": "running", "cost_usd": 0.0, "data": {"shots": n}})
        if block_in_renderer:
            while True:   # one QC render after another until the cancel kills it
                renderer(Path("kits/office"), [({}, 0.0)], Path(film_dir) / "critic" / "_render", tier)
        for i in range(1, n + 1):
            verdict, _ = critic({"id": i, "line_id": i}, "line", Path(film_dir) / "sheet.jpg", {}, tier=tier, attempt=1)
            emit({"step": "critic", "status": "progress", "cost_usd": 99.0, "data": {
                "kind": "verdict", "shot": {"id": i, "thumb_path": f"{film_dir}/a/mid.png", "thumb_url": "/jobs/x/a/mid.png"},
                "verdict": {**verdict, "frame_path": f"{film_dir}/a/mid.png", "frame_url": "/jobs/x/a/mid.png",
                            "before_path": None, "before_url": None, "sheet_path": f"{film_dir}/a/sheet.jpg",
                            "sheet_url": "/jobs/x/a/sheet.jpg"}}})
        emit({"step": "critic", "status": "done", "cost_usd": 99.0,
              "data": {"rejects": 0, "retries": 0, "flagged_shots": [], "shots": n}})
        return {"shots": spec, "rejects": 0, "retries": 0, "flagged_shots": [], "cost_usd": 99.0,
                "seeded_flaw_shot": None}
    return run


def _paid_critic(monkeypatch, usd=0.1):
    from studio.agents import critic

    def fake(shot, line, sheet, qc, *, tier, attempt, client=None, meta=None):
        meta.update(cost_usd=usd, cached=False)
        return {"verdict": "pass", "score": 8, "problems": [], "fix_note": ""}, []
    monkeypatch.setattr(critic, "critique", fake)


def _critic_events(run, monkeypatch, loop_fn):
    from studio.agents import loop
    monkeypatch.setattr(loop, "run_critic_loop", loop_fn)

    async def go():
        res = await asyncio.to_thread(pipeline.do_critic, run, SHOTS, SCRIPT)
        await asyncio.sleep(0.05)     # let call_soon_threadsafe deliver
        return res
    return go


def _new_run(tmp_path, bus=None):
    """FilmRun needs a running loop at construction (emit is not used by the callers of this helper)."""
    async def mk():
        return pipeline.FilmRun("fc", "x", "draft", bus or EventBus(), tmp_path, {"draft": {"cap_inr": 0}}, None)
    return asyncio.run(mk())


def test_critic_events_order_cost_and_no_disk_paths(monkeypatch, tmp_path):
    """Items 4, 6, 7: scenes done before critic running; per-event cost_inr + cumulative_cost_inr, done =
    step total; no *_path key anywhere; spend charged per Critic call (film_cost_inr moves)."""
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("USD_INR", "100")
    _paid_critic(monkeypatch, usd=0.1)       # INR 10 per call

    async def main():
        run = pipeline.FilmRun("fc", "x", "draft", EventBus(), tmp_path, {"draft": {"cap_inr": 0}}, None)
        res, fb = await _critic_events(run, monkeypatch, fake_loop(3))()
        return run, res, fb
    run, res, fb = asyncio.run(main())
    evs = run.bus.history("fc")
    assert [(e["step"], e["status"]) for e in evs] == [("scenes", "done"), ("critic", "running")] + \
        [("critic", "progress")] * 3 + [("critic", "done")]
    prog = [e for e in evs if e["status"] == "progress"]
    assert [e["cost_inr"] for e in prog] == [10.0, 10.0, 10.0]
    assert [e["data"]["cumulative_cost_inr"] for e in prog] == [10.0, 20.0, 30.0]
    assert [e["data"]["film_cost_inr"] for e in prog] == [10.0, 20.0, 30.0]
    assert evs[-1]["cost_inr"] == 30.0 and evs[-1]["data"]["cumulative_cost_inr"] == 30.0
    assert run.critic_inr == pytest.approx(30.0) and run.cost_inr == pytest.approx(30.0)
    blob = json.dumps(evs)
    assert "_path" not in blob and str(tmp_path) not in blob and "/jobs/x/a/mid.png" in blob
    assert fb is None


def test_strip_paths_keeps_urls():
    d = {"a_path": "/abs", "verdict": {"frame_path": "/abs", "frame_url": "/jobs/1/f.png"},
         "list": [{"sheet_path": "/abs", "sheet_url": "/jobs/1/s.jpg"}], "n": 1}
    assert pipeline.strip_paths(d) == {"verdict": {"frame_url": "/jobs/1/f.png"},
                                       "list": [{"sheet_url": "/jobs/1/s.jpg"}], "n": 1}


def test_film_claude_ceiling_checked_per_critic_call(monkeypatch, tmp_path):
    """Item 5: FILM_CLAUDE_CAP_INR trips mid-loop; later attempts get the QC-only fallback via SpendCeiling."""
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("USD_INR", "100")
    monkeypatch.setenv("FILM_CLAUDE_CAP_INR", "15")
    _paid_critic(monkeypatch, usd=0.1)       # INR 10 per call: call 1 ok (0 < 15), call 2 ok (10 < 15), call 3 refused
    run = _new_run(tmp_path)
    judge = pipeline.live_critic(run)
    judge({"id": 1}, "l", tmp_path / "s.jpg", {}, tier="draft", attempt=1)
    judge({"id": 2}, "l", tmp_path / "s.jpg", {}, tier="draft", attempt=1)
    with pytest.raises(pipeline.SpendCeiling, match="FILM_CLAUDE_CAP_INR"):
        judge({"id": 3}, "l", tmp_path / "s.jpg", {}, tier="draft", attempt=1)
    assert run.cost_inr == pytest.approx(20.0)
    assert "FILM_CLAUDE_CAP_INR" in run.guard()


def test_film_claude_ceiling_never_trips_at_zero_cost(monkeypatch, tmp_path):
    """claude_cli costs INR 0: even a 0 ceiling never refuses."""
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("FILM_CLAUDE_CAP_INR", "0")
    _paid_critic(monkeypatch, usd=0.0)
    run = _new_run(tmp_path)
    judge = pipeline.live_critic(run)
    for i in range(10):
        judge({"id": i}, "l", tmp_path / "s.jpg", {}, tier="draft", attempt=1)
    assert run.guard() is None and run.cost_inr == 0
    assert pipeline.film_claude_cap() == 0.0
    monkeypatch.delenv("FILM_CLAUDE_CAP_INR")
    assert pipeline.film_claude_cap() == 25.0


def test_writer_refused_once_film_ceiling_reached(monkeypatch, tmp_path):
    from studio.agents import writer
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    called = []
    monkeypatch.setattr(writer, "write_script", lambda *a, **k: called.append(1))
    run = _new_run(tmp_path)
    run.cost_inr = 25.0
    _, _, fb = pipeline.do_writer(run)
    assert "FILM_CLAUDE_CAP_INR" in fb["reason"] and called == []


def _runner_pids(marker: str) -> list[int]:
    out = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True).stdout.split()
    return [int(p) for p in out]


@pytest.mark.skipif(shutil.which("node") is None or shutil.which("pgrep") is None, reason="needs node + pgrep")
def test_cancel_during_critic_kills_runner_and_nothing_follows_terminal(monkeypatch, tmp_path):
    """Item 4: cancel the film task while the Critic loop's QC render runs. The runner (a sleeping node
    script standing in for three_runner.mjs) is gone within 4 s, the terminal event is the last event,
    and the worker thread's later events are dropped."""
    from studio.agents import scene_builder as sb
    sleeper = tmp_path / f"sleepy_runner_{time.time_ns()}.mjs"
    sleeper.write_text("setTimeout(() => {}, 60000);\n")
    monkeypatch.setattr(sb, "RUNNER", sleeper)
    monkeypatch.setattr(sb, "qc_spec", lambda samples, film: {"film": film, "shots": []})
    monkeypatch.setattr(sb, "tier_settings", lambda tier: {"fps": 24, "width": 18, "height": 32})
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setattr(pipeline, "do_writer", lambda run: (copy.deepcopy(SCRIPT), {}, None))
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda name, tier, film_id: object())
    tl = [{"line_id": ln["id"], "start": i * 3.3, "seconds": 3.0, "file": f"audio/line_{i:02d}.wav"}
          for i, ln in enumerate(SCRIPT["lines"])]
    monkeypatch.setattr(pipeline, "do_voice_once", lambda run, script, provider, cap: {
        "error": None, "total_seconds": 33.0, "provider": "fake", "timeline": tl})
    monkeypatch.setattr(pipeline, "do_director", lambda run, script, timeline: (copy.deepcopy(SHOTS), {}, None))
    monkeypatch.setattr(pipeline, "fit_to_kits", lambda shots: (shots, []))
    from studio.agents import loop
    monkeypatch.setattr(loop, "run_critic_loop", fake_loop(block_in_renderer=True))
    marker = sleeper.name

    async def main():
        bus = EventBus()
        task = asyncio.create_task(pipeline.run_film("fx", "x", "draft", bus, job=tmp_path,
                                                     tiers={"draft": {"cap_inr": 0}}, voice_name="fake"))
        for _ in range(200):             # wait until the QC render process is alive
            await asyncio.sleep(0.05)
            if _runner_pids(marker):
                break
        assert _runner_pids(marker), "fake runner never started"
        assert [e["step"] for e in bus.history("fx")][-1] == "scenes"
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        t_cancel = time.monotonic()
        n_after = len(bus.history("fx"))
        while _runner_pids(marker) and time.monotonic() - t_cancel < 4:
            await asyncio.sleep(0.1)
        alive = _runner_pids(marker)
        await asyncio.sleep(1.0)
        return bus.history("fx"), n_after, alive, time.monotonic() - t_cancel

    evs, n_after, alive, _ = asyncio.run(main())
    assert alive == []
    assert len(evs) == n_after
    assert evs[-1]["step"] == "film" and evs[-1]["status"] == "failed" and evs[-1]["data"]["error"] == "cancelled"
    assert [e["step"] for e in evs].count("film") == 1
    assert ("critic", "failed") in [(e["step"], e["status"]) for e in evs]
    saved = json.loads((tmp_path / "terminal.json").read_text())
    assert saved == evs[-1]


# ---------------------------------------------------------------- T-038: fallback wiring

def put_fallback(jobs: Path, seconds=6.0) -> bytes:
    """A fake pre-rendered film where fallback_film() finds it by default (jobs/_fallback/)."""
    base = jobs / "_fallback"
    base.mkdir(parents=True, exist_ok=True)
    body = b"pre-rendered film bytes"
    (base / "final.mp4").write_bytes(body)
    (base / "poster.jpg").write_bytes(b"poster bytes")
    (base / "meta.json").write_text(json.dumps({"sample": "02", "title": "Pre-made UPI film", "seconds": seconds,
                                               "label": "Pre-rendered earlier today", "stub": True}))
    return body


def patch_chain_to_editor(monkeypatch, render, editor=None):
    """Writer .. Critic are instant fakes; `render` and `editor` stand in for the last two steps."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.delenv("FALLBACK_FILM", raising=False)
    monkeypatch.setattr(pipeline, "do_writer", lambda run: (copy.deepcopy(SCRIPT), {}, None))
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda name, tier, film_id: object())
    tl = [{"line_id": ln["id"], "start": i * 3.3, "seconds": 3.0, "file": f"audio/line_{i:02d}.wav"}
          for i, ln in enumerate(SCRIPT["lines"])]
    monkeypatch.setattr(pipeline, "do_voice_once", lambda run, script, provider, cap: {
        "error": None, "total_seconds": 33.0, "provider": "fake", "timeline": tl})
    monkeypatch.setattr(pipeline, "do_director", lambda run, script, timeline: (copy.deepcopy(SHOTS), {}, None))
    monkeypatch.setattr(pipeline, "fit_to_kits", lambda shots: (shots, []))
    from studio.agents import loop
    monkeypatch.setattr(loop, "run_critic_loop", fake_loop(n=2))
    monkeypatch.setattr(pipeline, "do_render", render)
    if editor:
        monkeypatch.setattr(pipeline, "do_editor", editor)


def _instant_render(run, spec, script):
    return {"frames": 1}, spec, None


def _boom_editor(run, script):
    raise RuntimeError("editor exploded")


def test_editor_failure_terminal_event_carries_banner_label_poster_title(live_client, monkeypatch):
    jobs = live_client.tmp / "jobs"
    body = put_fallback(jobs)
    patch_chain_to_editor(monkeypatch, _instant_render, _boom_editor)
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    evs = read_events(live_client, fid)
    assert [(e["step"], e["status"]) for e in evs][-2:] == [("editor", "failed"), ("film", "done")]
    assert [e["step"] for e in evs].count("film") == 1
    d = evs[-1]["data"]
    assert d["fallback"] is True and d["fallback_label"] == "Pre-rendered earlier today"
    assert d["title"] == "Pre-made UPI film" and d["film_seconds"] == 6.0 and d["manual_cut"] is False
    assert "editor exploded" in d["error"] and d["step"] == "editor" and d["fallbacks"] == []
    # T-043: served from its own files, so an orphaned Editor ffmpeg cannot overwrite it
    assert d["video_url"] == f"/jobs/{fid}/fallback.mp4" and d["poster_url"] == f"/jobs/{fid}/fallback_poster.jpg"
    assert live_client.get(d["video_url"]).content == body
    assert live_client.get(d["poster_url"]).content == b"poster bytes"
    assert live_client.get(f"/films/{fid}").json()["status"] == "done"
    saved = json.loads((jobs / fid / "terminal.json").read_text())      # a ?film= reload replays this
    assert saved["data"]["fallback_label"] == "Pre-rendered earlier today" and saved["data"]["fallback"] is True


def test_editor_failure_without_a_fallback_film_still_fails_cleanly(live_client, monkeypatch):
    patch_chain_to_editor(monkeypatch, _instant_render, _boom_editor)
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    last = read_events(live_client, fid)[-1]
    assert last["status"] == "failed" and "editor exploded" in last["data"]["error"]
    assert "fallback" not in last["data"]


def _sleeping_render(marker):
    def render(run, spec, script):
        pipeline.run_processes([{"cmd": [PY, "-c", f"import time; time.sleep(60)  # {marker}"],
                                 "log": run.job / "sleep.log", "label": "office 0..9"}], cancel=run.cancel)
        return {}, spec, None
    return render


def _wait_for(pred, seconds=15):
    t0 = time.monotonic()
    while time.monotonic() - t0 < seconds:
        if pred():
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="needs pgrep")
def test_manual_cut_during_render_serves_the_prerendered_film(live_client, monkeypatch):
    jobs = live_client.tmp / "jobs"
    body = put_fallback(jobs)
    marker = f"cut_marker_{time.time_ns()}"
    patch_chain_to_editor(monkeypatch, _sleeping_render(marker))
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    bus = live_client.app.state.bus
    assert _wait_for(lambda: _runner_pids(marker)), "render process never started"
    assert bus.history(fid)[-1]["step"] == "editor"

    r = live_client.post(f"/films/{fid}/fallback")
    assert r.status_code == 200
    assert r.json() == {"id": fid, "cut": True, "fallback": True, "fallback_label": "Pre-rendered earlier today"}
    assert _wait_for(lambda: not _runner_pids(marker), 5), "render process outlived the cut"

    evs = read_events(live_client, fid)
    term = evs[-1]
    assert [e["step"] for e in evs].count("film") == 1 and term["status"] == "done"
    d = term["data"]
    assert d["fallback"] is True and d["fallback_label"] == "Pre-rendered earlier today" and d["manual_cut"] is True
    assert d["title"] == "Pre-made UPI film" and d["poster_url"] == f"/jobs/{fid}/fallback_poster.jpg"
    assert d["error"] == pipeline.CUT_ERROR
    assert (evs[-2]["step"], evs[-2]["status"], evs[-2]["data"].get("cut")) == ("editor", "failed", True)
    assert live_client.get(d["video_url"]).content == body
    n = len(bus.history(fid))
    time.sleep(1.0)
    assert len(bus.history(fid)) == n                    # nothing published after the terminal event
    assert live_client.get(f"/films/{fid}").json()["status"] == "done"
    assert fid not in pipeline._CUTS
    assert live_client.post(f"/films/{fid}/fallback").status_code == 409       # finished now
    assert live_client.post(f"/films/{fid}/cancel").status_code == 409


@pytest.mark.skipif(shutil.which("pgrep") is None, reason="needs pgrep")
def test_manual_cut_404_409_and_a_refused_cut_leaves_the_film_running(live_client, monkeypatch):
    marker = f"cut_marker_{time.time_ns()}"
    patch_chain_to_editor(monkeypatch, _sleeping_render(marker))
    assert live_client.post("/films/nope/fallback").status_code == 404
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    assert _wait_for(lambda: _runner_pids(marker))
    r = live_client.post(f"/films/{fid}/fallback")            # no pre-rendered film on this machine
    assert r.status_code == 409 and "no pre-rendered film" in r.json()["detail"]
    assert _runner_pids(marker), "a refused cut must not stop the film"
    assert live_client.app.state.bus.history(fid)[-1]["step"] == "editor"
    put_fallback(live_client.tmp / "jobs")
    assert pipeline.request_cut(fid) is True                   # a cut already under way
    assert live_client.post(f"/films/{fid}/fallback").status_code == 409
    pipeline._CUTS.discard(fid)
    assert live_client.post(f"/films/{fid}/cancel").status_code == 200     # a plain cancel is still a failure
    last = read_events(live_client, fid)[-1]
    assert last["status"] == "failed" and last["data"]["error"] == "cancelled" and "fallback" not in last["data"]
    assert _wait_for(lambda: not _runner_pids(marker), 5)


def test_cancel_during_voice_warmup_does_not_poison_the_next_film(monkeypatch, tmp_path):
    """Cancelling (or cutting) a film while it awaits the shared startup voice Future must not cancel that
    Future: the next film still gets the voice engine and finishes (here: the manual-cut fallback path)."""
    body = put_fallback(tmp_path)
    patch_chain_to_editor(monkeypatch, _instant_render, _boom_editor)
    pipeline._CUTS.clear()
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()

    async def go():
        gate = threading.Event()
        shared = asyncio.ensure_future(asyncio.to_thread(lambda: (gate.wait(10), "say")[1]))
        bus = EventBus()
        t1 = asyncio.create_task(pipeline.run_film("a", "x", "draft", bus, job=tmp_path / "a", voice_name=shared,
                                                   tiers={"draft": {"cap_inr": 0}}))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if bus.history("a") and bus.history("a")[-1]["step"] == "voice":
                break
        pipeline.request_cut("a")
        t1.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t1
        assert not shared.cancelled() and not shared.done()
        gate.set()
        await pipeline.run_film("b", "x", "draft", bus, job=tmp_path / "b", voice_name=shared,
                                tiers={"draft": {"cap_inr": 0}})
        return bus

    bus = asyncio.run(go())
    a, b = bus.history("a")[-1], bus.history("b")[-1]
    assert a["status"] == "done" and a["data"]["manual_cut"] is True and a["data"]["fallback"] is True
    assert (tmp_path / "a" / "fallback.mp4").read_bytes() == body and not (tmp_path / "a" / "final.mp4").exists()   # T-047
    assert "voice failed" not in json.dumps(bus.history("b"))      # film b got past the voice step
    assert [(e["step"], e["status"]) for e in bus.history("b")][-2:] == [("editor", "failed"), ("film", "done")]
    cost = json.loads((tmp_path / "a" / "cost.json").read_text())
    assert cost["fallback"] is True and cost["fallback_label"] == "Pre-rendered earlier today"


def test_already_cancelled_or_failed_startup_voice_future_is_repicked(monkeypatch):
    monkeypatch.setattr(pipeline, "pick_voice_name", lambda: "say")

    async def go():
        cancelled = asyncio.get_running_loop().create_future()
        cancelled.cancel()
        failed = asyncio.get_running_loop().create_future()
        failed.set_exception(RuntimeError("torch import exploded"))
        ok = asyncio.get_running_loop().create_future()
        ok.set_result("kokoro")
        return [await pipeline.resolve_voice_name(f) for f in (cancelled, failed, ok)]

    assert asyncio.run(go()) == ["say", "say", "kokoro"]


# ---------------------------------------------------------------- T-061 step 3: the world kit in the live pipeline

def test_t061_world_kit_is_registered_and_resolves_to_its_folder():
    from studio.agents import director, scene_builder as sb
    from studio.schemas.validate import schema
    assert "world" in pipeline.KITS and "world" in director.LOCATIONS
    assert "world" in schema("shots")["properties"]["shots"]["items"]["properties"]["location"]["enum"]
    shot = {"engine": "3d", "location": "world"}
    assert sb.kit_dir(shot).name == "world" and (sb.kit_dir(shot) / "scene.html").is_file()
    html = (sb.kit_dir(shot) / "scene.html").read_text()
    for sid, sc in director.WORLD_SCENES.items():      # the Director's table names only what the kit has
        assert f"'{sid}'" in html
        for prop in sc["props"]:
            assert re.search(rf"\b{prop}\b", html), (sid, prop)


def test_t061_fit_to_kits_validates_world_shots_and_keeps_office_shots_as_before():
    spec = json.loads((ROOT / "kits" / "world" / "demo_shots.json").read_text())
    spec["shots"] = spec["shots"][:4]
    spec["film"]["target_seconds"] = 60
    for s in spec["shots"]:
        s["location"] = "world"
    spec["shots"][0]["camera"] = "pov"
    spec["shots"][1]["kit_params"].update(props_on=["qr", "snowman"], notes="scene: nowhere; weather: hail")
    out, notes = pipeline.fit_to_kits(spec)
    assert out["shots"][0]["camera"] == "closeup"
    assert out["shots"][1]["kit_params"]["props_on"] == ["snowman"]
    assert out["shots"][1]["kit_params"]["notes"] == "scene: mountain_snow"
    assert any("world" in n for n in notes)


def test_t061_picture_match_reaches_the_director_event_and_cost_json():
    src = Path(pipeline.__file__).read_text()
    assert '"match": match' in src and "match=match" in src
    from studio.agents import director
    script = json.loads((ROOT / "tests" / "fixtures" / "script_valid.json").read_text())
    shots = json.loads((ROOT / "tests" / "fixtures" / "shots_valid.json").read_text())
    m = pipeline.picture_match_of(shots, script, {}, "How does UPI work?")
    assert m["place"] == "office/shop" and set(m) >= {"shots", "in_place_3d", "motion_cards", "off_place", "share_in_place_3d", "share_motion"}


# ---------------------------------------------------------------- T-065 item 1: API-equivalent cost (shadow numbers)

def _cli_meta(usd, tin, tout, calls=1):
    """What studio.llm leaves in an agent's meta after `calls` claude_cli calls (flat-rate login: cost_usd 0)."""
    return {"provider": "claude_cli", "cost_usd": 0.0, "cached": False, "attempts": calls, "llm_calls": calls,
            "tokens_in": tin, "tokens_out": tout, "api_equivalent_usd": usd}


def test_t065_llm_meta_sums_tokens_and_reported_usd_over_cli_calls(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from studio import llm
    reply = {"type": "result", "result": "{}", "structured_output": {}, "total_cost_usd": 0.0125,
             "usage": {"input_tokens": 10, "output_tokens": 40, "cache_read_input_tokens": 1000,
                       "cache_creation_input_tokens": 200}}
    monkeypatch.setattr(llm, "cli_path", lambda: "/usr/bin/true")
    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(reply), stderr=""))
    meta: dict = {}
    for _ in range(2):   # an agent's retry reuses the meta
        llm._claude_cli("sys", "text", {"type": "object"}, "low", None, meta, RuntimeError, "writer")
    assert meta["llm_calls"] == 2 and meta["tokens_in"] == 2 * 1210 and meta["tokens_out"] == 80
    assert meta["api_equivalent_usd"] == pytest.approx(0.025)
    assert meta["cli_reported_cost_usd"] == 0.0125 and meta["cli_usage"]["output_tokens"] == 40   # as before


def test_t065_cost_json_sums_api_equivalent_per_step_and_film(monkeypatch, tmp_path):
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_SPEND_FILE", str(tmp_path / "spend.json"))
    monkeypatch.setenv("USD_INR", "90")          # converts REAL spend only; the shadow rate is the fixed constant
    assert pipeline.API_EQUIVALENT_USD_INR == 84.0
    run = _new_run(tmp_path)
    t0 = time.monotonic()
    assert run.charge("writer", _cli_meta(0.05, 5000, 700, calls=2)) == 0.0     # flat-rate login: nothing billed
    run.step_done("writer", t0, 0.0, lines=9)
    assert run.charge("director", {"cached": True, "cache_key": "k", "cost_usd": 0.0}) == 0.0   # cache hit
    run.step_done("director", t0, 0.0)
    for usd in (0.01, 0.02, 0.03):
        run.charge("critic", _cli_meta(usd, 2000, 100))
    run.charge("critic", {"cached": True})
    run.charge("critic", {"stub": True, "cached": False, "attempts": 0, "cost_usd": 0.0, "provider": "stub"})
    run.charge("critic", {})                                                    # a refused / never-made call
    run.step_done("critic", t0, 0.0, rejects=1)
    run.step_done("editor", t0, 0.0)
    assert run.cost_inr == 0.0
    run.write_cost(31.5)
    cost = json.loads((tmp_path / "cost.json").read_text())
    assert cost["cost_inr"] == 0.0                                              # unchanged: the real spend
    assert cost["api_equivalent_usd"] == pytest.approx(0.11) and cost["api_equivalent_inr"] == 9.24
    assert cost["api_equivalent_usd_inr_rate"] == 84.0
    assert (cost["tokens_in"], cost["tokens_out"], cost["llm_calls"], cost["cached_calls"]) == (11000, 1000, 5, 2)
    by = {s["step"]: s for s in cost["steps"]}
    assert by["writer"]["api_equivalent_usd"] == 0.05 and by["writer"]["api_equivalent_inr"] == 4.2
    assert by["writer"]["llm_calls"] == 2 and by["writer"]["tokens_in"] == 5000 and by["writer"]["lines"] == 9
    assert by["director"]["cached_calls"] == 1 and by["director"]["llm_calls"] == 0     # counts 0, and is marked
    assert by["director"]["api_equivalent_usd"] == 0.0
    assert by["critic"]["api_equivalent_usd"] == pytest.approx(0.06) and by["critic"]["llm_calls"] == 3
    assert by["critic"]["cached_calls"] == 1 and by["critic"]["rejects"] == 1 and by["critic"]["cost_inr"] == 0.0
    assert "api_equivalent_usd" not in by["editor"]                                     # no Claude in that step
    assert cost["api_equivalent_by_step"]["critic"] == {k: by["critic"][k] for k in (
        "api_equivalent_usd", "api_equivalent_inr", "tokens_in", "tokens_out", "llm_calls", "cached_calls")}


def test_t065_anthropic_api_calls_count_their_billed_cost_as_the_equivalent(monkeypatch, tmp_path):
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("AUTEUR_SPEND_FILE", str(tmp_path / "spend.json"))
    monkeypatch.delenv("USD_INR", raising=False)
    run = _new_run(tmp_path)
    inr = run.charge("writer", {"provider": "anthropic_api", "cost_usd": 0.5, "cached": False, "attempts": 2,
                                "input_tokens": 3000, "output_tokens": 900})
    assert inr == 42.0 and run.cost_inr == 42.0
    assert run.usage_totals() == {"api_equivalent_usd": 0.5, "api_equivalent_inr": 42.0, "tokens_in": 3000,
                                  "tokens_out": 900, "llm_calls": 2, "cached_calls": 0}


def _ok_editor(run, script):
    return {"film_seconds": 33.0, "lufs": -14.0, "ok": True, "lufs_extra_passes": 0}


def test_t065_events_and_terminal_carry_the_api_equivalent(live_client, monkeypatch):
    patch_chain_to_editor(monkeypatch, _instant_render, _ok_editor)
    monkeypatch.setattr(pipeline, "do_writer", lambda run: (copy.deepcopy(SCRIPT), _cli_meta(0.25, 9000, 800), None))
    fid = live_client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    evs = read_events(live_client, fid)
    term = evs[-1]
    assert term["step"] == "film" and term["status"] == "done" and term["cost_inr"] == 0.0
    d = term["data"]
    assert (d["api_equivalent_usd"], d["api_equivalent_inr"], d["tokens_in"], d["tokens_out"], d["llm_calls"],
            d["cached_calls"]) == (0.25, 21.0, 9000, 800, 1, 0)
    assert evs[0]["data"]["api_equivalent_inr"] == 0.0                         # writer running: nothing yet
    assert all(e["data"]["api_equivalent_inr"] == 21.0 for e in evs if e["step"] not in ("writer", "film"))
    cost = live_client.get(d["cost_url"]).json()
    assert cost["api_equivalent_inr"] == 21.0 and cost["cost_inr"] == 0.0
    saved = json.loads((live_client.tmp / "jobs" / fid / "terminal.json").read_text())   # a reload shows the meter
    assert saved["data"]["api_equivalent_inr"] == 21.0


def test_t065_page_has_one_api_equivalent_meter_and_the_409_message_path():
    html = (ROOT / "web" / "index.html").read_text()
    assert html.count('id="api-cost"') == 1 and "API-equivalent" in html
    assert html.index('id="cost"') < html.index('id="api-cost"') < html.index("Agency (est.)")
    js = (ROOT / "web" / "app.js").read_text()
    assert 'd.api_equivalent_inr' in js and '$("api-cost").textContent = fmtINR(d.api_equivalent_inr)' in js
    assert "r.status === 409" in js and "if (err.busy) status(err.message" in js


# ---------------------------------------------------------------- T-065 item 2: one film at a time

def _held_render(gate):
    def render(run, spec, script):
        while not gate.is_set() and not run.cancel.is_set():
            time.sleep(0.02)
        run.check_cancel()
        return {"frames": 1}, spec, None
    return render


def _slot_free(client):
    return _wait_for(lambda: all(t.done() for t in list(client.app.state.film_tasks.values())), 10)


def _post(client):
    return client.post("/films", json={"prompt": "x", "tier": "draft"})


def _busy(client):
    r = _post(client)
    assert r.status_code == 409
    assert r.json() == {"detail": "A film is already being made. Wait for it or cancel it."}


def _films_on_disk(client):
    return sorted(p.name for p in (client.tmp / "jobs").iterdir() if not p.name.startswith("_"))


def test_t065_second_film_is_409_until_the_first_finishes(live_client, monkeypatch):
    gate = threading.Event()
    patch_chain_to_editor(monkeypatch, _held_render(gate), _ok_editor)
    fid = _post(live_client).json()["id"]
    _busy(live_client)
    assert _wait_for(lambda: live_client.app.state.bus.history(fid)[-1]["step"] == "editor")
    _busy(live_client)
    assert _films_on_disk(live_client) == [fid]            # a refused request creates no job folder and no row
    assert live_client.get(f"/films/{fid}").json()["status"] == "running"    # and does not disturb the film
    gate.set()
    assert read_events(live_client, fid)[-1]["status"] == "done"
    assert _slot_free(live_client)
    r = _post(live_client)
    assert r.status_code == 201 and r.json()["id"] != fid
    assert read_events(live_client, r.json()["id"])[-1]["status"] == "done"


def test_t065_slot_is_freed_after_a_failure_and_after_a_fallback_film(live_client, monkeypatch):
    patch_chain_to_editor(monkeypatch, _instant_render, _boom_editor)
    fid = _post(live_client).json()["id"]
    assert read_events(live_client, fid)[-1]["status"] == "failed"
    assert _slot_free(live_client)
    put_fallback(live_client.tmp / "jobs")                 # now the same failure ends as the pre-rendered film
    r = _post(live_client)
    assert r.status_code == 201
    last = read_events(live_client, r.json()["id"])[-1]
    assert last["status"] == "done" and last["data"]["fallback"] is True
    assert _slot_free(live_client)
    assert _post(live_client).status_code == 201


def test_t065_slot_is_freed_by_cancel_and_by_the_manual_cut(live_client, monkeypatch):
    gate = threading.Event()
    patch_chain_to_editor(monkeypatch, _held_render(gate), _ok_editor)
    fid = _post(live_client).json()["id"]
    assert _wait_for(lambda: live_client.app.state.bus.history(fid)[-1]["step"] == "editor")
    _busy(live_client)
    assert live_client.post(f"/films/{fid}/cancel").status_code == 200
    last = read_events(live_client, fid)[-1]
    assert last["status"] == "failed" and last["data"]["error"] == "cancelled"
    assert _slot_free(live_client)
    put_fallback(live_client.tmp / "jobs")
    fid2 = _post(live_client).json()["id"]
    assert _wait_for(lambda: live_client.app.state.bus.history(fid2)[-1]["step"] == "editor")
    _busy(live_client)
    assert live_client.post(f"/films/{fid2}/fallback").status_code == 200
    last = read_events(live_client, fid2)[-1]
    assert last["status"] == "done" and last["data"]["manual_cut"] is True
    assert _slot_free(live_client)
    gate.set()
    r = _post(live_client)
    assert r.status_code == 201
    assert read_events(live_client, r.json()["id"])[-1]["status"] == "done"


def test_t065_slot_is_freed_when_the_film_task_itself_crashes(live_client, monkeypatch):
    """The slot is the task, not a flag set and cleared by hand: a film that dies outside run_film's own
    error handling still frees it."""
    async def crash(*a, **k):
        raise RuntimeError("run_film exploded before its try block")
    monkeypatch.setattr(pipeline, "run_film", crash)
    assert _post(live_client).status_code == 201
    assert _slot_free(live_client)
    assert _post(live_client).status_code == 201


# ---------------------------------------------------------------- T-065 item 3: the hook shot never ships flagged

def _harsh(reject_ids):
    from studio.agents import critic as critic_mod

    def judge(shot, line, sheet, qc, tier, attempt):
        bad = shot["id"] in reject_ids
        return ({"shot_id": shot["id"], "verdict": "reject" if bad else "pass", "attempt": attempt,
                 "problems": ["artifact"] if bad else [],
                 "fix_note": ("time_of_day dusk: brighter" if attempt == 1 else "dolly -0.3: further back") if bad else "",
                 "scores": dict.fromkeys(critic_mod.SCORE_KEYS, 2 if bad else 5)}, [])
    return judge


def _hook_loop(tmp_path, monkeypatch, script, reject_ids=(1, 4), **kw):
    import test_critic_loop as tcl
    from studio.agents import loop
    from studio.agents import scene_builder as sb
    monkeypatch.setenv("STUB_AGENTS", "1")                 # stub mode; the Critic's verdicts come from _harsh
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(sb, "kit_props", lambda kit: tcl.PROPS)
    events = []
    res = loop.run_critic_loop(tcl.make_spec(), script, tmp_path / "film", emit=events.append,
                               renderer=tcl.FakeRenderer(), critic=_harsh(set(reject_ids)), **kw)
    return res, events


def _hook_script(headline):
    import test_critic_loop as tcl
    script = copy.deepcopy(tcl.SCRIPT)
    script["lines"][0]["headline"] = headline
    return script


def test_t065_rejected_hook_shot_ships_as_a_card_with_its_reject_history(tmp_path, monkeypatch):
    from studio.agents import director
    from studio.schemas.validate import validate
    res, events = _hook_loop(tmp_path, monkeypatch, _hook_script("Still awake at 11:48"), hook_card=True)
    first = res["shots"]["shots"][0]
    assert first["id"] == 1 and first["start"] == 0 and first["seconds"] == 3            # same slot in the film
    assert first["engine"] == "motion" and first["location"] == "free" and first["headline"] is None
    assert first["kit_params"]["screen_text"] == "Still awake at 11:48" and first["prompt"] == director.CARD_PROMPT
    assert first["kit_params"] == director._card_params("Still awake at 11:48", None)    # the Director's own repair
    validate("shots", res["shots"])
    # not flagged, and said so in the critic data
    assert res["flagged_shots"] == [4] and res["hook_shot_replaced"] == 1 and 1 not in res["flag_reasons"]
    r1 = res["report"][0]
    assert r1["flagged"] is False and r1["hook_shot_replaced"] is True
    assert r1["fallback"]["kind"] == "hook_card" and r1["fallback"]["reason"] == "hook shot replaced by a card"
    assert r1["fallback"]["rejected_attempts"] == 3
    # the reject history is all still there: in the report and in the events
    assert [a["verdict"]["verdict"] for a in r1["attempts"]] == ["reject"] * 3
    mine = [e["data"] for e in events if e["status"] == "progress" and e["data"]["shot"]["id"] == 1]
    assert [d["kind"] for d in mine] == ["verdict", "verdict", "verdict", "ship"]
    assert [d["verdict"]["verdict"] for d in mine[:3]] == ["reject"] * 3 and mine[2]["verdict"]["final"] is True
    ship = mine[3]
    assert ship["fallback"]["kind"] == "hook_card" and "hook shot replaced by a card" in ship["reasons"]
    assert ship["verdict"]["flagged"] is False and ship["shot"]["engine"] == "motion"
    assert events[-1]["status"] == "done" and events[-1]["data"]["hook_shot_replaced"] == 1
    assert events[-1]["data"]["flagged_shots"] == [4]
    # other shots keep the flag behaviour: shot 4 ships its best attempt, flagged, still 3d
    r4 = res["report"][3]
    assert r4["flagged"] is True and r4["hook_shot_replaced"] is False and res["shots"]["shots"][3]["engine"] == "3d"
    saved = json.loads((tmp_path / "film" / "shots_final.json").read_text())
    assert saved["shots"][0]["engine"] == "motion"


def test_t065_hook_card_text_falls_back_to_the_lines_first_words(tmp_path, monkeypatch):
    import test_critic_loop as tcl
    from studio.agents import director
    for headline in (None, "this headline is far too long to sit on one kinetic card"):
        res, _ = _hook_loop(tmp_path / str(bool(headline)), monkeypatch, _hook_script(headline), hook_card=True)
        text = res["shots"]["shots"][0]["kit_params"]["screen_text"]
        assert text == director.first_words(tcl.SCRIPT["lines"][0]["text"]) and 0 < len(text) <= 60


def test_t065_hook_shot_that_passes_and_the_default_loop_are_unchanged(tmp_path, monkeypatch):
    res, _ = _hook_loop(tmp_path / "a", monkeypatch, _hook_script("Still awake"), reject_ids=(4,), hook_card=True)
    assert res["hook_shot_replaced"] is None and res["flagged_shots"] == [4]
    assert res["shots"]["shots"][0]["engine"] == "3d" and res["report"][0]["fallback"] is None
    res, events = _hook_loop(tmp_path / "b", monkeypatch, _hook_script("Still awake"))   # hook_card off (default)
    assert res["flagged_shots"] == [1, 4] and res["hook_shot_replaced"] is None
    assert res["shots"]["shots"][0]["engine"] == "3d"


def test_t065_the_film_pipeline_turns_the_hook_rule_on(monkeypatch, tmp_path):
    seen = {}

    def spy(spec, script, film_dir, **kw):
        seen.update(kw)
        return fake_loop(n=1)(spec, script, film_dir, **kw)
    monkeypatch.setenv("STUB_AGENTS", "1")

    async def main():
        run = pipeline.FilmRun("fc", "x", "draft", EventBus(), tmp_path, {"draft": {"cap_inr": 0}}, None)
        return await _critic_events(run, monkeypatch, spy)()
    res, fb = asyncio.run(main())
    assert seen["hook_card"] is True and fb is None

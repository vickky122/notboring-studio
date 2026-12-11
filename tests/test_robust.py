"""T-043 demo robustness: cut/cancel vs. the Editor's ffmpeg, Claude circuit breaker, cache key lock after a
cancel, NaN-safe SSE, lone-surrogate prompt 422. In-process, STUB_AGENTS=1 or fakes; no live Claude.

The cut and key-lock tests are the audit's reproduction scripts (scratchpad/audit_bugs/t_cut_editor.py and
t_keylock.py) turned into tests: both failed before the T-043 fix."""
import asyncio
import json
import math
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import llm, pipeline  # noqa: E402
from studio.events import EventBus, make_event  # noqa: E402

SCRIPT = json.loads((ROOT / "tests" / "fixtures" / "script_valid.json").read_text())


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "s.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.delenv("FALLBACK_FILM", raising=False)
    (tmp_path / "jobs").mkdir()
    pipeline._CUTS.clear()
    return tmp_path


# ---------------------------------------------------------------- item 2: cut during the Editor (t_cut_editor)

def _chain_to_slow_editor(monkeypatch, editor_seconds=1.5):
    tl = [{"line_id": ln["id"], "start": i, "seconds": 1.0, "file": f"audio/line_{ln['id']:02d}.wav"}
          for i, ln in enumerate(SCRIPT["lines"])]

    class P:
        name = "say"
        primary = type("x", (), {"name": "say"})()
        fallbacks: list = []

    monkeypatch.setattr(pipeline, "do_writer", lambda run: (json.loads(json.dumps(SCRIPT)), {}, None))
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda *a, **k: P())
    monkeypatch.setattr(pipeline, "do_voice_once", lambda run, s, p, cap: {
        "error": None, "total_seconds": 10, "provider": "say", "timeline": tl})
    monkeypatch.setattr(pipeline, "do_director", lambda run, s, t: ({"shots": [{"id": 1, "seconds": 1}]}, {}, None))
    monkeypatch.setattr(pipeline, "fit_to_kits", lambda s: (s, []))
    monkeypatch.setattr(pipeline, "do_critic", lambda run, shots, script: (
        {"shots": shots, "rejects": 0, "retries": 0, "flagged_shots": []}, None))
    monkeypatch.setattr(pipeline, "do_render", lambda run, spec, script: ({"frames": 1}, spec, None))

    def slow_editor(run, script):
        time.sleep(editor_seconds)                   # the ffmpeg mux is still running when F is pressed
        (run.job / "final.mp4").write_bytes(b"LIVE-RENDER")
        return {"film_seconds": 1, "lufs": -15, "ok": True, "lufs_extra_passes": 0}

    monkeypatch.setattr(pipeline, "do_editor", slow_editor)


def test_cut_during_editor_orphaned_ffmpeg_cannot_overwrite_the_served_fallback(env, monkeypatch):
    jobs = env / "jobs"
    fb = jobs / "_fallback"
    fb.mkdir()
    (fb / "final.mp4").write_bytes(b"FALLBACK-FILM" * 100)
    (fb / "poster.jpg").write_bytes(b"FALLBACK-POSTER")
    _chain_to_slow_editor(monkeypatch)
    job = jobs / "f1"
    job.mkdir()

    async def main():
        bus = EventBus()
        t = asyncio.create_task(pipeline.run_film("f1", "p", "draft", bus, job=job,
                                                  tiers={"draft": {"cap_inr": 0}}, voice_name="say"))
        await asyncio.sleep(0.5)
        assert bus.history("f1")[-1]["step"] == "editor"
        assert pipeline.request_cut("f1")
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        await asyncio.sleep(1.6)                     # the orphaned editor thread has now finished writing
        return bus

    bus = asyncio.run(main())
    term = bus.history("f1")[-1]
    d = term["data"]
    assert term["status"] == "done" and d["fallback"] is True and d["manual_cut"] is True
    served = job / Path(d["video_url"]).name
    assert d["video_url"].startswith("/jobs/f1/") and served.name != "final.mp4"
    assert served.read_bytes() == b"FALLBACK-FILM" * 100        # not b"LIVE-RENDER"
    assert (job / Path(d["poster_url"]).name).read_bytes() == b"FALLBACK-POSTER"
    saved = json.loads((job / "terminal.json").read_text())
    assert saved["data"]["video_url"] == d["video_url"]


def test_editor_checks_cancel_before_each_ffmpeg_step(env, monkeypatch):
    """A cancelled run's Editor stops before its first ffmpeg call: nothing renders, no final.mp4."""
    from studio.agents import editor
    from studio.render import assemble as av
    job = env / "jobs" / "f2"
    job.mkdir()
    (job / "voice.wav").write_bytes(b"RIFF")
    (job / "timeline.json").write_text("[]")
    calls = []
    for name in ("scan_frames", "render_video", "normalize_voice", "mux", "measure_lufs"):
        monkeypatch.setattr(av, name, lambda *a, _n=name, **k: calls.append(_n))

    def cancelled():
        raise pipeline.FilmCancelled("cancelled")

    with pytest.raises(pipeline.FilmCancelled):
        editor.assemble(job, "draft", script=SCRIPT, check=cancelled)
    assert calls == [] and not (job / "final.mp4").exists()

    # check is called again between the steps: cancel after the video render -> no mux
    state = {"n": 0}

    def cancel_after_video():
        if "render_video" in calls:
            raise pipeline.FilmCancelled("cancelled")
    monkeypatch.setattr(av, "scan_frames", lambda *a, **k: {"size": (10, 10), "count": 1})
    monkeypatch.setattr(av, "probe_audio_seconds", lambda *a, **k: 1.0)
    monkeypatch.setattr(av, "has_filter", lambda *a: False)
    from studio.render import captions as cap
    monkeypatch.setattr(cap, "render_caption_pngs", lambda *a, **k: [])
    monkeypatch.setattr(cap, "render_branding", lambda *a, **k: job / "branding.png")
    monkeypatch.setattr(cap, "write_ass", lambda *a, **k: job / "captions.ass")
    with pytest.raises(pipeline.FilmCancelled):
        editor.assemble(job, "draft", script=SCRIPT, check=cancel_after_video)
    assert "render_video" in calls and "normalize_voice" not in calls and "mux" not in calls
    del state


def test_ensure_loudness_checks_cancel_before_correcting(env, monkeypatch):
    from studio.render import assemble as av
    job = env / "jobs" / "f3"
    job.mkdir()
    monkeypatch.setattr(av, "correct_loudness", lambda *a, **k: pytest.fail("ffmpeg ran after cancel"))

    def cancelled():
        raise pipeline.FilmCancelled("cancelled")

    with pytest.raises(pipeline.FilmCancelled):
        av.ensure_loudness(job, {"lufs": -20.0, "lufs_ok": False}, check=cancelled)


# ---------------------------------------------------------------- item 3: Claude circuit breaker

def _run(env, coro_fn):
    async def go():
        run = pipeline.FilmRun("cb", "How does UPI work?", "draft", EventBus(), env / "jobs" / "cb",
                               {"draft": {"cap_inr": 0}}, "say")
        run.job.mkdir(parents=True, exist_ok=True)
        return await asyncio.to_thread(coro_fn, run)
    return asyncio.run(go())


def test_claude_timeout_trips_the_breaker_and_later_steps_skip_claude(env, monkeypatch):
    monkeypatch.delenv("STUB_AGENTS")
    from studio.agents import critic, director, writer
    calls = []

    def hung_writer(*a, meta=None, **k):
        calls.append("writer")
        raise writer.WriterError("writer: claude_cli timed out after 90 s (LLM_TIMEOUT_S)")
    monkeypatch.setattr(writer, "write_script", hung_writer)
    monkeypatch.setattr(writer, "shorten", lambda *a, **k: calls.append("shorten"))
    monkeypatch.setattr(director, "direct_film", lambda *a, **k: calls.append("director"))
    monkeypatch.setattr(critic, "critique", lambda *a, **k: calls.append("critic"))

    def steps(run):
        script, _, fb = pipeline.do_writer(run)
        assert fb and "timed out" in fb["reason"] and run.claude_down
        _, _, fb2 = pipeline.do_shorten(run, script, 3.0)
        assert "claude down" in fb2["reason"]
        tl = [{"line_id": ln["id"], "start": i * 3.0, "seconds": 3.0, "end": i * 3.0 + 3.0,
               "file": f"audio/line_{ln['id']:02d}.wav"} for i, ln in enumerate(script["lines"])]
        _, _, fb3 = pipeline.do_director(run, script, tl)
        assert "claude down" in fb3["reason"]
        with pytest.raises(pipeline.SpendCeiling, match="claude down"):
            pipeline.live_critic(run)({"id": 1}, "line", None, {}, "draft", 1)
        return run

    run = _run(env, steps)
    assert calls == ["writer"]                       # one timeout, then no more Claude calls this film
    assert any(f["step"] == "director" for f in run.fallbacks)


@pytest.mark.parametrize("msg,down", [
    ("writer: claude_cli could not start: [Errno 2]", True),
    ("writer: claude_cli exited 1 (details in the job log)", True),
    ("Writer output invalid after one retry: $.lines: too few", False),
    ("Claude refused the Writer request (claude_cli)", False),
])
def test_breaker_trips_only_on_timeout_start_or_exit_failures(env, monkeypatch, msg, down):
    monkeypatch.delenv("STUB_AGENTS")
    from studio.agents import writer

    def bad(*a, **k):
        raise writer.WriterError(msg)
    monkeypatch.setattr(writer, "write_script", bad)
    run = _run(env, lambda run: (pipeline.do_writer(run), run)[1])
    assert bool(run.claude_down) is down


def test_critic_timeout_trips_the_breaker(env, monkeypatch):
    monkeypatch.delenv("STUB_AGENTS")
    from studio.agents import critic
    n = []

    def hung(*a, meta=None, **k):
        n.append(1)
        meta["llm_failure"] = "timeout"
        raise critic.CriticError("critic: claude_cli timed out after 90 s")
    monkeypatch.setattr(critic, "critique", hung)

    def steps(run):
        judge = pipeline.live_critic(run)
        with pytest.raises(critic.CriticError):
            judge({"id": 1}, "l", None, {}, "draft", 1)
        with pytest.raises(pipeline.SpendCeiling, match="claude down"):
            judge({"id": 2}, "l", None, {}, "draft", 1)
        return run
    run = _run(env, steps)
    assert len(n) == 1 and run.claude_down


def test_llm_cli_marks_timeout_and_start_failures_in_meta(monkeypatch):
    monkeypatch.setattr(llm, "cli_path", lambda: "/bin/claude")
    monkeypatch.setattr(llm, "fallback_ollama", lambda: False)

    def timeout(*a, **k):
        raise subprocess.TimeoutExpired("claude", 1)
    monkeypatch.setattr(llm.subprocess, "run", timeout)
    meta: dict = {}
    with pytest.raises(llm.LLMError, match="timed out"):
        llm._claude_cli("s", "t", {"type": "object"}, "low", None, meta, llm.LLMError, "writer")
    assert meta["llm_failure"] == "timeout"

    def nostart(*a, **k):
        raise FileNotFoundError("no claude")
    monkeypatch.setattr(llm.subprocess, "run", nostart)
    meta = {}
    with pytest.raises(llm.LLMError, match="could not start"):
        llm._claude_cli("s", "t", {"type": "object"}, "low", None, meta, llm.LLMError, "writer")
    assert meta["llm_failure"] == "start"

    monkeypatch.setattr(llm.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "boom"))
    meta = {}
    with pytest.raises(llm.LLMError, match="exited 1"):
        llm._claude_cli("s", "t", {"type": "object"}, "low", None, meta, llm.LLMError, "writer")
    assert meta["llm_failure"] == "exit"


# ---------------------------------------------------------------- item 4: cache key lock after a cancel (t_keylock)

def test_restart_of_a_cancelled_prompt_does_not_wait_on_the_orphans_key_lock(env, monkeypatch):
    monkeypatch.delenv("STUB_AGENTS")
    monkeypatch.setenv("CACHE_LOCK_WAIT_S", "0.5")
    from studio.agents import writer
    hang = threading.Event()
    calls = []

    def fake_complete(**kw):
        calls.append(time.monotonic())
        if len(calls) == 1:
            hang.wait(30)                            # film A's `claude -p`, orphaned by the cancel, still hung
        return json.dumps(SCRIPT)

    monkeypatch.setattr(llm, "complete", fake_complete)
    monkeypatch.setattr(writer, "_stub", lambda c=None: False)
    monkeypatch.setattr(writer, "check_script", lambda *a, **k: [])
    res = {}

    def film(name, delay):
        time.sleep(delay)
        t0 = time.monotonic()
        m: dict = {}
        out = writer.write_script("How does UPI work?", 35, "en", meta=m)
        res[name] = (time.monotonic() - t0, m.get("cached"), out["title"])

    a = threading.Thread(target=film, args=("A", 0), daemon=True)
    b = threading.Thread(target=film, args=("B", 0.3), daemon=True)
    a.start()
    b.start()
    b.join(5)
    try:
        assert not b.is_alive(), "film B blocked on the orphaned film A's cache key lock"
        assert res["B"][0] < 3 and res["B"][1] is False and res["B"][2] == SCRIPT["title"]
        assert len(calls) == 2
    finally:
        hang.set()
        a.join(5)
    assert res["A"][2] == SCRIPT["title"]           # the orphan finishing later still stores cleanly


def test_key_lock_wait_helper(monkeypatch):
    from studio.providers import cache
    with cache.key_lock("k-robust", 0.1) as got:
        assert got is True
        box = {}
        t = threading.Thread(target=lambda: box.setdefault("got", cache.key_lock("k-robust", 0.1).__enter__()))
        t.start()
        t.join(2)
        assert box["got"] is False                   # timed out: the caller skips the cache
    with cache.key_lock("k-robust", 0.1) as got:     # released on exit
        assert got is True


# ---------------------------------------------------------------- T-047 item 1: Director + Critic use the timed key lock

def _hold_key_in_a_thread(key):
    """Film A's orphaned thread: holds the cache key lock until released."""
    from studio.providers import cache
    held, release = threading.Event(), threading.Event()

    def orphan():
        with cache.key_lock(key, 1) as got:
            assert got
            held.set()
            release.wait(30)

    t = threading.Thread(target=orphan, daemon=True)
    t.start()
    assert held.wait(5)
    return t, release


def test_t047_director_does_not_wait_on_an_orphaned_key_lock(env, monkeypatch):
    from studio.agents import director
    monkeypatch.setenv("CACHE_LOCK_WAIT_S", "0.3")
    monkeypatch.setattr(director, "_stub", lambda c=None: False)
    monkeypatch.setattr(director, "cache_key", lambda *a, **k: "k-t047-director")
    monkeypatch.setattr(director, "_call", lambda c, text, meta: "{}")
    monkeypatch.setattr(director, "_parse", lambda text: {})
    monkeypatch.setattr(director, "finalize", lambda *a, **k: {"shots": [{"id": 1}], "marker": "own call"})
    script = json.loads(json.dumps(SCRIPT))
    tl = director.fixture_timeline(script)
    t, release = _hold_key_in_a_thread("k-t047-director")
    try:
        t0 = time.monotonic()
        out = director.direct_film(script, tl, client=object(), meta={})
        assert time.monotonic() - t0 < 3 and out["marker"] == "own call"   # skipped the cache, made its own call
    finally:
        release.set()
        t.join(5)
    # the orphan's lock is free again, so the next call finds the stored result without a call
    meta = {}
    assert director.direct_film(script, tl, client=object(), meta=meta)["marker"] == "own call" and meta["cached"]


def test_t047_critic_does_not_wait_on_an_orphaned_key_lock(env, monkeypatch, tmp_path):
    from studio.agents import critic
    monkeypatch.setenv("CACHE_LOCK_WAIT_S", "0.3")
    monkeypatch.setattr(critic, "_stub", lambda c=None: False)
    monkeypatch.setattr(critic, "cache_key", lambda *a, **k: "k-t047-critic")
    sheet = tmp_path / "sheet.jpg"
    sheet.write_bytes(b"jpg")
    verdict = {"shot_id": 1, "verdict": "pass", "attempt": 1, "problems": [], "fix_note": "",
               "scores": dict.fromkeys(critic.SCORE_KEYS, 5)}
    calls = []
    monkeypatch.setattr(critic, "_generate", lambda *a, **k: calls.append(1) or dict(verdict))
    shot = json.loads((ROOT / "tests" / "fixtures" / "shots_valid.json").read_text())["shots"][0]
    t, release = _hold_key_in_a_thread("k-t047-critic")
    try:
        t0 = time.monotonic()
        v, _ = critic.critique(shot, "line", sheet, None, client=object(), meta={})
        assert time.monotonic() - t0 < 3 and v["verdict"] == "pass" and len(calls) == 1
    finally:
        release.set()
        t.join(5)
    meta = {}
    critic.critique(shot, "line", sheet, None, client=object(), meta=meta)
    assert meta["cached"] is True and len(calls) == 1


def test_t047_no_untimed_key_lock_left_in_the_agents():
    for name in ("director", "critic", "writer"):
        src = (ROOT / "studio" / "agents" / f"{name}.py").read_text()
        assert "_key_lock" not in src.replace("key_lock", "")


# ---------------------------------------------------------------- T-047 item 2: one fallback copy, fallback.mp4 wins

def _fallback_film(jobs):
    fb = jobs / "_fallback"
    fb.mkdir(exist_ok=True)
    (fb / "final.mp4").write_bytes(b"FB-FILM")
    (fb / "poster.jpg").write_bytes(b"FB-POSTER")


def test_t047_serve_fallback_copies_the_film_once_and_writes_no_final_mp4(env, monkeypatch):
    import shutil
    jobs = env / "jobs"
    _fallback_film(jobs)
    job = jobs / "f9"
    job.mkdir()
    copies = []
    real = shutil.copyfile
    monkeypatch.setattr(shutil, "copyfile", lambda a, b, **k: copies.append(Path(b).name) or real(a, b, **k))
    run = SimpleNamespace(job=job)              # serve_fallback only needs run.job
    d = pipeline.serve_fallback(run)
    assert copies.count("fallback.mp4") == 1 and copies.count("fallback_poster.jpg") == 1 and len(copies) == 2
    assert not (job / "final.mp4").exists() and not (job / "poster.jpg").exists()
    assert d["video_url"] == "/jobs/f9/fallback.mp4" and d["poster_url"] == "/jobs/f9/fallback_poster.jpg"
    assert (job / "fallback.mp4").read_bytes() == b"FB-FILM" and d["fallback"] is True


def test_t047_use_fallback_default_dest_is_unchanged(env):
    from studio import fallback
    jobs = env / "jobs"
    _fallback_film(jobs)
    d = fallback.use_fallback(jobs / "f8")
    assert d["video_url"] == "/jobs/f8/final.mp4" and (jobs / "f8" / "final.mp4").read_bytes() == b"FB-FILM"
    assert d["poster_url"] == "/jobs/f8/poster.jpg"


def test_t047_terminal_from_row_prefers_fallback_mp4(env):
    from studio.main import terminal_from_row
    job = env / "jobs" / "f7"
    job.mkdir()
    row = {"id": "f7", "status": "done", "started": None, "cost_inr": 0}
    (job / "final.mp4").write_bytes(b"ORPHAN-LIVE")
    (job / "poster.jpg").write_bytes(b"x")
    d = terminal_from_row(row, job)["data"]
    assert d["video_url"] == "/jobs/f7/final.mp4" and d["poster_url"] == "/jobs/f7/poster.jpg"
    (job / "fallback.mp4").write_bytes(b"FB")
    (job / "fallback_poster.jpg").write_bytes(b"FBP")
    d = terminal_from_row(row, job)["data"]
    assert d["video_url"] == "/jobs/f7/fallback.mp4" and d["poster_url"] == "/jobs/f7/fallback_poster.jpg"
    (job / "fallback_poster.jpg").unlink()
    assert terminal_from_row(row, job)["data"]["poster_url"] == "/jobs/f7/poster.jpg"


# ---------------------------------------------------------------- T-047 item 3: focus returns to #prompt

def test_t047_failed_post_returns_focus_to_the_prompt():
    js = (ROOT / "web" / "app.js").read_text()
    i = js.index('status("Could not start the film: "')
    tail = js[i:i + 300]
    assert '$("go").disabled = false;' in tail and '$("prompt").focus()' in tail
    assert tail.index('$("prompt").focus()') < tail.index("});")


# ---------------------------------------------------------------- item 5: SSE NaN, lone surrogate

def test_sse_data_is_strict_json_even_with_nan_and_inf():
    from studio.main import sse_json
    ev = make_event("x", "critic", "progress", float("nan"), float("inf"),
                    {"lufs": float("-inf"), "vals": [1.0, float("nan")], "ok": True})
    s = sse_json(ev)

    def bad(c):
        raise ValueError(c)
    out = json.loads(s, parse_constant=bad)
    assert out["data"]["lufs"] is None and out["data"]["vals"] == [1.0, None] and out["data"]["ok"] is True
    assert out["seconds"] is None or not math.isnan(out["seconds"])


@pytest.fixture
def stub_client(env, monkeypatch):
    monkeypatch.setenv("AUTEUR_PIPELINE", "stub")
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "0.01")
    from studio.main import create_app
    with TestClient(create_app(), raise_server_exceptions=False) as c:
        yield c


def test_lone_surrogate_prompt_is_422_not_500(stub_client):
    r = stub_client.post("/films", content='{"prompt":"hi \\ud83d there","tier":"draft"}',
                         headers={"content-type": "application/json"})
    assert r.status_code == 422, r.text
    r = stub_client.post("/films", json={"prompt": "UPI kaise kaam karta hai 🙏🏽"})
    assert r.status_code == 201


def test_sse_stream_survives_a_nan_event(stub_client):
    fid = stub_client.post("/films", json={"prompt": "x"}).json()["id"]
    bus = stub_client.app.state.bus
    evs = []
    with stub_client.stream("GET", f"/films/{fid}/events") as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                evs.append(json.loads(line[5:].strip(), parse_constant=lambda c: pytest.fail(c)))
    assert evs and evs[-1]["step"] == "film"
    # a replay through the same encoder with a NaN in it is still strict JSON
    bus_ev = make_event(fid, "editor", "progress", 0.0, 0.0, {"lufs": float("nan")})
    from studio.main import sse_json
    assert json.loads(sse_json(bus_ev))["data"]["lufs"] is None
    del bus

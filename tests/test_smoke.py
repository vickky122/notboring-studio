"""Smoke film (T-009). Unit tests for the timing/splitting helpers, plus the whole smoke path
(voice -> shots -> parallel render on kits/office -> Editor) at a tiny size and frame rate with
a synthetic tone voice, so it runs in seconds. The full 720x1280 film is `python -m studio.smoke`."""
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import smoke  # noqa: E402
from studio.providers.base import VoiceProvider  # noqa: E402
from studio.render import assemble as av  # noqa: E402

HAS_RUNNER = shutil.which("node") is not None and (ROOT / "node_modules" / "playwright").exists()


class ToneVoice(VoiceProvider):
    """0.27 s of amplitude-modulated tone per word: speech-like length, no engine, no network."""
    name = "tone"

    def __init__(self, out_dir: Path):
        super().__init__(0.0, None)
        self.out_dir = Path(out_dir)
        self.n = 0

    def synth(self, text, voice, lang="en"):
        self.n += 1
        out = self.out_dir / f"tone_{self.n}.wav"
        secs = 0.27 * len(text.split())
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "aevalsrc='0.2*sin(2*PI*220*t)*(0.6+0.4*sin(2*PI*4*t))':s=24000",
                        "-t", f"{secs:.3f}", "-ac", "1", "-c:a", "pcm_s16le", str(out)], check=True)
        return out


def timeline_from(seconds, gaps):
    tl, t = [], 0.0
    for i, (s, g) in enumerate(zip(seconds, [0.0] + gaps)):
        t += g
        tl.append({"line_id": i + 1, "start": round(t, 3), "end": round(t + s, 3), "seconds": s})
        t += s
    return tl


def test_frame_ranges_cover_every_frame_once():
    for total, procs in [(463, 4), (10, 4), (3, 8), (1, 1), (100, 3)]:
        r = smoke.frame_ranges(total, procs)
        frames = [f for a, b in r for f in range(a, b + 1)]
        assert frames == list(range(total)) and len(r) <= procs
        sizes = [b - a + 1 for a, b in r]
        assert max(sizes) - min(sizes) <= 1


def test_build_shots_cut_to_the_voice_timeline():
    tl = timeline_from([4.009, 3.761, 3.05, 3.8, 3.2], [0.26, 0.26, 0.6, 0.26])
    shots = smoke.build_shots(tl, fps=24)
    s = shots["shots"]
    assert [x["line_id"] for x in s] == [1, 2, 3, 4, 5] and s[0]["start"] == 0
    assert all(2.5 <= x["seconds"] <= 5 for x in s)
    # each cut sits inside the pause between two lines
    for prev, cur, a, b in zip(s, s[1:], tl, tl[1:]):
        assert cur["start"] == pytest.approx(prev["start"] + prev["seconds"], abs=1e-6)
        assert a["end"] <= cur["start"] <= b["start"]
    # the film ends on the first frame-grid point at or after the last word
    end = s[-1]["start"] + s[-1]["seconds"]
    assert tl[-1]["end"] <= end + 1e-6 < tl[-1]["end"] + 1 / 24
    assert abs(end * 24 - round(end * 24)) < 1e-2


def test_build_shots_rejects_a_voice_that_cannot_be_cut():
    with pytest.raises(Exception):
        smoke.build_shots(timeline_from([1.0, 1.0, 1.0, 1.0, 1.0], [0.26] * 4), fps=24)


@pytest.mark.skipif(not HAS_RUNNER, reason="needs node + playwright (symlink kits node_modules)")
def test_smoke_path_end_to_end_tiny(tmp_path):
    W, H, FPS = 180, 320, 6
    res = smoke.run_smoke(tmp_path / "jobs", procs=2, fps=FPS, size=(W, H),
                          voice_provider=ToneVoice(tmp_path), film_id="smoke-test")
    job, qc, cost = Path(res["job_dir"]), res["qc"], res["cost"]
    assert qc["ok"], qc
    assert abs(qc["lufs"] - av.TARGET_LUFS) <= 0.5 and qc["true_peak"] <= av.TRUE_PEAK + 0.05
    voice_end = json.loads((job / "timeline.json").read_text())[-1]["end"]
    assert qc["frames"] == math.ceil(voice_end * FPS - 1e-3) == round(qc["duration"] * FPS)
    assert qc["voice_clipped_seconds"] == 0 and qc["captions"] > 0
    assert (qc["width"], qc["height"]) == (W, H)
    # cost.json: every step, INR 0
    assert [s["step"] for s in cost["steps"]] == ["voice", "director", "render", "editor"]
    assert cost["cost_inr"] == 0 and all(s["cost_inr"] == 0 for s in cost["steps"])
    assert json.loads((job / "cost.json").read_text())["steps"][2]["frames"] == qc["frames"]
    # overlays only in the top strip (label, watermark), headline zone comes from the kit, captions in 76-82 %
    t = 1.0
    grab = tmp_path / "g.png"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t}", "-i", str(job / "final.mp4"),
                    "-frames:v", "1", str(grab)], check=True)
    out = np.asarray(Image.open(grab).convert("L"), dtype=np.float64)
    src = np.asarray(Image.open(job / "frames" / f"{round(t * FPS):05d}.png").convert("L"), dtype=np.float64)
    d = np.abs(out - src)
    band = slice(math.ceil(0.76 * H), math.floor(0.82 * H))
    assert d[band].mean() > 10                                  # a caption is on screen at 1 s
    assert d[: int(0.07 * H), : int(0.33 * W)].mean() > 10      # AI label pill
    assert d[int(0.25 * H): int(0.75 * H)].mean() < 8           # subject zone untouched (tmix/eq only)
    assert d[int(0.84 * H):].mean() < 8                         # nothing below the caption band


def test_voice_falls_back_to_say_when_kokoro_raises(monkeypatch, tmp_path):
    """T-009 carry-over: the default engine (Kokoro) failing must not stop the smoke film."""
    from studio.providers.base import ProviderError
    calls = []

    def fake_run_voice(script, job, provider, tier, film_id):
        calls.append(provider)
        if provider is None:
            raise ProviderError("kokoro exploded")
        return {"error": None, "provider": provider.name, "total_seconds": 1.0}

    monkeypatch.setattr(smoke, "run_voice", fake_run_voice)
    res = smoke._voice(smoke.SCRIPT, tmp_path, None, "draft", "f")
    assert calls[0] is None and calls[1].name == "say"
    assert res["provider"] == "say" and "kokoro exploded" in res["fallback_from"]
    # an explicitly chosen engine is not silently replaced
    monkeypatch.setattr(smoke, "run_voice", lambda *a, **k: (_ for _ in ()).throw(ProviderError("tone broke")))
    with pytest.raises(ProviderError, match="tone broke"):
        smoke._voice(smoke.SCRIPT, tmp_path, ToneVoice(tmp_path), "draft", "f")


def test_smoke_job_ids_are_unique_and_missing_node_is_reported(monkeypatch, tmp_path, capsys):
    ids = set()
    for _ in range(3):
        ids.add(smoke.datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    assert len(ids) == 3

    def no_node(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "node")

    monkeypatch.setattr(smoke, "run_smoke", no_node)
    real_which = smoke.shutil.which
    monkeypatch.setattr(smoke.shutil, "which", lambda p: None if p == "node" else real_which(p))
    assert smoke.main(["--jobs-dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "required program is missing (node)" in err


def test_missing_data_file_is_not_blamed_on_node_or_ffmpeg(monkeypatch, tmp_path, capsys):
    """T-035 item 8: node + ffmpeg are on PATH, a data file is missing -> the message names the file."""
    monkeypatch.setattr(smoke.shutil, "which", lambda p: f"/usr/bin/{p}")

    def no_file(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "/x/kits/office/scene.js")

    monkeypatch.setattr(smoke, "run_smoke", no_file)
    assert smoke.main(["--jobs-dir", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "required file is missing: /x/kits/office/scene.js" in err
    assert "install node" not in err


def test_render_failure_kills_siblings_and_shows_runner_stderr(monkeypatch, tmp_path):
    """The first runner failure stops the others and its stderr is in the message."""
    from studio import pipeline
    seen = {}

    def fake_run_processes(jobs, timeout, cwd):
        seen["n"] = len(jobs)
        jobs = [{**jobs[0], "cmd": [sys.executable, "-c", "import sys; sys.stderr.write('kit exploded'); sys.exit(1)"]},
                {**jobs[1], "cmd": [sys.executable, "-c", "import time; time.sleep(20)"]}]
        return real(jobs, timeout=timeout, cwd=cwd)

    real = pipeline.run_processes
    monkeypatch.setattr(pipeline, "run_processes", fake_run_processes)
    import time as _t
    t0 = _t.monotonic()
    with pytest.raises(smoke.SmokeError, match="kit exploded"):
        smoke.render(tmp_path / "shots.json", tmp_path / "frames", total=20, fps=6, size=(18, 32), procs=2)
    assert seen["n"] == 2 and _t.monotonic() - t0 < 10

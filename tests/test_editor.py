"""Editor (T-006). Synthetic inputs only: ffmpeg testsrc frames and a tone voice.wav,
a few seconds at small sizes, so the whole file runs in seconds."""
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents.editor import EditorError, assemble, film_seconds  # noqa: E402
from studio.render import assemble as av  # noqa: E402
from studio.render import captions as cap  # noqa: E402

W, H, FPS = 360, 640, 12
SCRIPT = {"lines": [
    {"id": 1, "text": "UPI travels faster than gossip."},
    {"id": 2, "text": "So why does your money sit pending for a whole hour?"},
    {"id": 3, "text": "Wait."},
]}
TIMELINE = [
    {"line_id": 1, "start": 0.0, "end": 1.4, "seconds": 1.4},
    {"line_id": 2, "start": 1.66, "end": 3.9, "seconds": 2.24},
    {"line_id": 3, "start": 4.16, "end": 4.6, "seconds": 0.44},
]


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


def make_job(tmp_path: Path, n_frames: int, *, voice_seconds: float = 4.6, ext: str = "png",
             shots_end: float | None = 4.6, script: bool = True) -> Path:
    job = tmp_path / "job"
    (job / "frames").mkdir(parents=True)
    ff("-f", "lavfi", "-i", f"testsrc2=size={W}x{H}:rate={FPS}", "-frames:v", str(n_frames), "-start_number", "0",
       str(job / "frames" / f"%05d.{ext}"))
    # speech-ish: a 3 Hz amplitude-modulated 200 Hz tone, quiet (about -30 LUFS)
    ff("-f", "lavfi", "-i", "aevalsrc='0.05*sin(2*PI*200*t)*(0.6+0.4*sin(2*PI*3*t))':s=24000",
       "-t", str(voice_seconds), "-ac", "1", "-c:a", "pcm_s16le", str(job / "voice.wav"))
    (job / "timeline.json").write_text(json.dumps(TIMELINE))
    if shots_end is not None:
        (job / "shots.json").write_text(json.dumps({"film": {}, "shots": [
            {"id": 1, "start": 0, "seconds": 2.0}, {"id": 2, "start": 2.0, "seconds": shots_end - 2.0}]}))
    if script:
        (job / "script.json").write_text(json.dumps(SCRIPT))
    return job


# ---------- captions ----------

@pytest.mark.parametrize("n", range(1, 16))
def test_word_groups_sizes_and_order(n):
    words = [f"w{i}" for i in range(n)]
    groups = cap.word_groups(" ".join(words))
    assert " ".join(groups).split() == words
    sizes = [len(g.split()) for g in groups]
    assert all(s <= 4 for s in sizes)
    if n >= 2:
        assert all(s >= 2 for s in sizes)


def test_caption_events_spread_over_each_line_span():
    ev = cap.caption_events(SCRIPT, TIMELINE)
    for entry in TIMELINE:
        mine = [e for e in ev if e["line_id"] == entry["line_id"]]
        assert mine[0]["start"] == entry["start"] and mine[-1]["end"] == entry["end"]
        for a, b in zip(mine, mine[1:]):
            assert a["end"] == b["start"] and a["start"] < a["end"]
        text = next(l["text"] for l in SCRIPT["lines"] if l["id"] == entry["line_id"])
        assert " ".join(e["text"] for e in mine) == text
    # nothing shown in the gaps between lines
    assert not [e for e in ev if 1.4 < e["start"] < 1.66]


def test_ass_file_style_band_and_times(tmp_path):
    ev = cap.caption_events(SCRIPT, TIMELINE)
    p = cap.write_ass(ev, tmp_path / "c.ass", 720, 1280)
    s = p.read_text()
    assert "Style: Caption,Noto Sans," in s and "PlayResY: 1280" in s
    rows = [l for l in s.splitlines() if l.startswith("Dialogue:")]
    assert len(rows) == len(ev)
    assert "0:00:01.66" in s and "0:00:04.60" in s
    y = int(rows[0].split("\\pos(")[1].split(",")[1].split(")")[0])
    assert 0.76 * 1280 <= y <= 0.82 * 1280


def test_caption_png_fits_band_and_width(tmp_path):
    long = "Unbelievably extraordinarily incomprehensible verbosity"
    p = cap.render_caption_png(long, tmp_path / "c.png", W, H)
    img = Image.open(p)
    y0, y1 = cap.band_box(H)
    assert img.size == (W, y1 - y0)
    box = img.getchannel("A").getbbox()
    assert box is not None and box[0] > 0 and box[2] < W   # not clipped at the sides
    assert box[1] > 0 and box[3] < y1 - y0                 # not clipped top/bottom


def test_branding_in_top_strip(tmp_path):
    img = Image.open(cap.render_branding(tmp_path / "b.png", W, H))
    box = img.getchannel("A").getbbox()
    assert box is not None and box[3] < 0.17 * H


# ---------- assembly ----------

def test_assemble_end_to_end(tmp_path):
    job = make_job(tmp_path, n_frames=56)
    qc = assemble(job, fps=FPS, size=(W, H))
    assert qc["ok"], qc
    assert abs(qc["lufs"] - (-15.3)) <= 0.5
    # 4.6 s x 12 fps = 55.2 -> 56 frames: the frame grid covers the whole voice
    assert qc["frames"] == round(qc["film_seconds"] * FPS) == 56
    assert qc["film_seconds"] >= qc["voice_seconds"] and qc["voice_clipped_seconds"] == 0
    assert qc["held_frames"] == 0 and qc["captions"] == 4
    assert json.loads((job / "qc.json").read_text())["lufs"] == qc["lufs"]
    info = av.probe(job / "final.mp4")
    assert info["video_codec"] == "h264" and info["audio_codec"] == "aac"
    assert (info["width"], info["height"]) == (W, H)
    # independent re-measure of the final file
    assert abs(av.measure_lufs(job / "final.mp4")["lufs"] + 15.3) <= 0.5
    # overlays change the top strip (label, watermark) and the caption band, not the subject zone
    ff("-i", str(job / "final.mp4"), "-frames:v", "1", str(tmp_path / "g.png"))
    out = Image.open(tmp_path / "g.png").convert("L")
    src = Image.open(job / "frames" / "00000.png").convert("L")

    def diff(box):
        a = np.asarray(out.crop(box), dtype=np.float64)
        b = np.asarray(src.crop(box), dtype=np.float64)
        return float(np.abs(a - b).mean())
    assert diff((int(0.044 * W), int(0.035 * H), int(0.33 * W), int(0.069 * H))) > 20   # AI label pill (tight crop)
    assert diff((0, int(0.76 * H), W, int(0.82 * H))) > 20     # caption
    assert diff((0, int(0.25 * H), W, int(0.75 * H))) < 8      # subject zone: only tmix/eq
    assert (job / "video.mp4").is_file() and (job / "voice_norm.wav").is_file()


def test_short_frames_hold_last_frame_and_audio_not_stretched(tmp_path):
    job = make_job(tmp_path, n_frames=30, shots_end=5.0)
    qc = assemble(job, fps=FPS, size=(W, H))
    assert qc["expected_frames"] == 60 and qc["frames"] == 60
    assert qc["held_frames"] == 30
    assert qc["voice_seconds"] == pytest.approx(4.6, abs=0.01)
    # last two frames identical (held); audio padded to the film, not stretched
    assert abs(qc["duration"] - 5.0) < 0.05


def test_extra_frames_are_trimmed_jpg_and_scaled(tmp_path):
    job = make_job(tmp_path, n_frames=70, ext="jpg")
    qc = assemble(job, fps=FPS, size=(180, 320))
    assert qc["frames"] == 56 and qc["trimmed_frames"] == 14
    assert (qc["width"], qc["height"]) == (180, 320)
    assert any("scaled" in w for w in qc["warnings"])


def test_no_script_still_builds_without_captions(tmp_path):
    job = make_job(tmp_path, n_frames=56, script=False, shots_end=None)
    qc = assemble(job, fps=FPS, size=(W, H))
    assert qc["captions"] == 0 and qc["frames_ok"]
    assert any("captions skipped" in w for w in qc["warnings"])


def test_voice_longer_than_shots_is_never_trimmed(tmp_path):
    # shots end at 4.0 s but the voice runs to 4.6 s: the film grows to cover the voice
    job = make_job(tmp_path, n_frames=48, shots_end=4.0)
    qc = assemble(job, fps=FPS, size=(W, H))
    assert qc["ok"] and qc["voice_clipped_seconds"] == 0
    assert qc["frames"] / FPS >= qc["voice_seconds"]
    info = av.probe(job / "final.mp4")
    assert info["frames"] == 56


def test_positive_fixup_gain_is_relimited(tmp_path):
    # a loud tone peaking at -1 dBFS boosted by +6 dB would clip; the re-limit holds it under -1.5 dBTP
    src = tmp_path / "loud.wav"
    ff("-f", "lavfi", "-i", "aevalsrc='0.89*sin(2*PI*440*t)':s=48000", "-t", "3", "-ac", "1",
       "-c:a", "pcm_s16le", str(src))
    out = av.apply_gain(src, tmp_path / "boosted.wav", 6.0)
    assert av.measure_lufs(out)["true_peak"] <= av.TRUE_PEAK
    # a negative correction stays plain gain (no limiter needed)
    quiet = av.apply_gain(src, tmp_path / "quiet.wav", -6.0)
    assert av.measure_lufs(quiet)["true_peak"] == pytest.approx(-7.0, abs=0.3)


def test_missing_frames_and_inputs_raise(tmp_path):
    job = make_job(tmp_path, n_frames=12)
    (job / "frames" / "00005.png").unlink()
    with pytest.raises(EditorError, match="missing"):
        assemble(job, fps=FPS, size=(W, H))
    (job / "voice.wav").unlink()
    with pytest.raises(EditorError, match="voice.wav"):
        assemble(job, fps=FPS, size=(W, H))


def test_film_seconds_uses_longest_of_shots_and_voice():
    assert film_seconds({"shots": [{"start": 0, "seconds": 3}, {"start": 3, "seconds": 4.5}]}, TIMELINE, 4.6) == 7.5
    assert film_seconds(None, TIMELINE, 4.62) == 4.62


@pytest.mark.skipif(not av.has_filter("ass"), reason="this ffmpeg has no libass")
def test_ass_mode_when_libass_present(tmp_path):
    job = make_job(tmp_path, n_frames=56)
    qc = assemble(job, fps=FPS, size=(W, H), captions_mode="ass")
    assert qc["captions_mode"] == "ass" and qc["ok"]


def test_ass_mode_without_libass_is_an_error(tmp_path, monkeypatch):
    monkeypatch.setattr(av, "has_filter", lambda name: False)
    job = make_job(tmp_path, n_frames=55)
    with pytest.raises(EditorError, match="libass"):
        assemble(job, fps=FPS, size=(W, H), captions_mode="ass")


def test_second_loudness_pass_when_still_outside_tolerance(tmp_path):
    """T-009 carry-over: a final file still outside -15.3 +/- 0.5 after the Editor's fix-up gets
    one more correction pass (ensure_loudness), and qc.json is updated."""
    job = make_job(tmp_path, 4 * FPS + 8)
    qc = assemble(job, "draft", fps=FPS, size=(W, H))
    assert qc["lufs_ok"]
    # make the final file 3 LU too quiet, as if the AAC encode / re-limit had moved it
    src = job / ("voice_norm_fixed.wav" if (job / "voice_norm_fixed.wav").is_file() else "voice_norm.wav")
    quiet = av.apply_gain(src, job / "voice_quiet.wav", -3.0)
    av.mux(job / "video.mp4", quiet, job / "final.mp4")
    qc.update(av.measure_lufs(job / "final.mp4"))
    qc["lufs_ok"], qc["ok"] = False, False
    (job / "voice_norm_fixed.wav").write_bytes(quiet.read_bytes())
    assert abs(qc["lufs"] - av.TARGET_LUFS) > 2
    out = av.ensure_loudness(job, qc)
    assert out["lufs_extra_passes"] == 1 and out["lufs_ok"] and out["ok"]
    assert abs(av.measure_lufs(job / "final.mp4")["lufs"] - av.TARGET_LUFS) <= 0.5
    assert out["true_peak"] <= av.TRUE_PEAK + 0.1
    assert json.loads((job / "qc.json").read_text())["lufs_extra_passes"] == 1
    # inside the tolerance: nothing to do
    assert av.ensure_loudness(job, dict(out, lufs_extra_passes=0))["lufs_extra_passes"] == 0


def test_limiter_compensates_its_delay(tmp_path):
    """alimiter latency=1: the limited voice starts on time and keeps its last samples."""
    src = tmp_path / "click.wav"
    # silence, one loud click at exactly 0.5 s, silence to 1.0 s
    ff("-f", "lavfi", "-i", "aevalsrc='if(between(t,0.5,0.5005),0.9,0)':s=48000", "-t", "1.0",
       "-ac", "1", "-c:a", "pcm_s16le", str(src))
    out = av.normalize_voice(src, tmp_path, seconds=1.0)
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", out["voice_limited"], "-f", "s16le", "-ac", "1", "-"],
                         capture_output=True, check=True).stdout
    x = np.abs(np.frombuffer(raw, dtype="<i2").astype(np.float64))
    peak_t = int(np.argmax(x)) / 48000
    assert abs(peak_t - 0.5) < 0.002          # without latency compensation it lands ~5 ms late
    assert len(x) / 48000 == pytest.approx(1.0, abs=0.002)


# ---------- T-051: own-voice label ----------

LONG_LABEL = "AI-generated · AI voice, cloned with consent"


def test_default_label_and_qc_are_unchanged(tmp_path):
    """No ai_label (every film that is not a consented own-voice film): the branding image is byte-for-byte
    what render_branding makes on its own, and qc records the plain label."""
    job = make_job(tmp_path, n_frames=56)
    qc = assemble(job, fps=FPS, size=(W, H))
    plain = cap.render_branding(tmp_path / "plain.png", W, H).read_bytes()
    assert (job / "branding.png").read_bytes() == plain
    assert qc["ai_label"] == "AI-generated" == cap.AI_LABEL
    assert json.loads((job / "qc.json").read_text())["ai_label"] == "AI-generated"
    keys = list(qc)
    job2 = make_job(tmp_path / "b", n_frames=56)
    qc2 = assemble(job2, fps=FPS, size=(W, H), ai_label=None)
    qc3 = assemble(job2, fps=FPS, size=(W, H), ai_label="AI-generated")
    assert (job2 / "branding.png").read_bytes() == plain
    assert list(qc2) == list(qc3) == keys and qc2["ai_label"] == qc3["ai_label"] == "AI-generated"


@pytest.mark.parametrize("w,h", [(W, H), (720, 1280), (1080, 1920)])
def test_long_label_is_a_second_pill_inside_the_frame(tmp_path, w, h):
    from studio.agents.editor import add_label_line
    plain = Image.open(cap.render_branding(tmp_path / "plain.png", w, h)).convert("RGBA")
    add_label_line(cap.render_branding(tmp_path / "long.png", w, h), LONG_LABEL, w, h)
    long = Image.open(tmp_path / "long.png").convert("RGBA")
    a, b = np.asarray(plain, dtype=np.int16), np.asarray(long, dtype=np.int16)
    ys, xs = np.nonzero(np.abs(a - b).sum(axis=2))
    first_bottom = plain.crop((0, 0, w // 2, h)).getchannel("A").getbbox()[3]
    assert ys.min() > first_bottom                       # the AI-generated pill and watermark are untouched
    assert ys.max() < 0.17 * h                           # still in the top strip, above the headline
    assert xs.min() >= round(0.045 * w) and xs.max() <= w - round(0.045 * w)   # fully inside the frame
    assert long.getchannel("A").getbbox()[3] < 0.17 * h


def test_assemble_with_own_voice_label(tmp_path):
    job = make_job(tmp_path, n_frames=56)
    qc = assemble(job, fps=FPS, size=(W, H), ai_label=LONG_LABEL)
    assert qc["ok"], qc
    assert qc["ai_label"] == LONG_LABEL == json.loads((job / "qc.json").read_text())["ai_label"]
    assert (job / "branding.png").read_bytes() != cap.render_branding(tmp_path / "plain.png", W, H).read_bytes()
    from studio.agents.editor import EditorError
    for bad in ("AI voice, cloned with consent", "AI-generated · ", "Human-made · x"):
        with pytest.raises(EditorError, match="ai_label"):
            assemble(job, fps=FPS, size=(W, H), ai_label=bad)   # the AI-generated part can never be dropped

"""T-058: python -m studio.cut. Synthetic clips only (ffmpeg testsrc / colour stripes + sine), a stub film,
a temporary jobs folder (AUTEUR_JOBS_DIR). No model is ever called: STUB_AGENTS=1 or a mocked llm.complete."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import cut, llm  # noqa: E402
from studio.render import assemble as av  # noqa: E402

STRIPES = "color=c=red:s=160x360,color=c=lime:s=160x360,color=c=blue:s=160x360,color=c=yellow:s=160x360"


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


def speech_like(amp: float, hz: int = 220) -> str:
    return f"aevalsrc='{amp}*sin(2*PI*{hz}*t)*(0.6+0.4*sin(2*PI*4*t))':s=48000"


def grab(video: Path, t: float, out: Path) -> Image.Image:
    ff("-ss", str(t), "-i", str(video), "-frames:v", "1", str(out))
    return Image.open(out).convert("RGB")


def near(px, rgb, tol=60) -> bool:
    return all(abs(a - b) <= tol for a, b in zip(px, rgb))


@pytest.fixture(scope="module")
def jobs(tmp_path_factory):
    root = tmp_path_factory.mktemp("proj") / "jobs"
    foot = root / "_footage"
    foot.mkdir(parents=True)
    # landscape webcam clip, 30 fps, stereo, quiet (a phone mic): 4 vertical stripes
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30", "-f", "lavfi", "-i", speech_like(0.01, 440),
       "-t", "3", "-ac", "2", "-pix_fmt", "yuv420p", "-shortest", str(foot / "land.mp4"))
    ff(*sum((["-f", "lavfi", "-i", s] for s in STRIPES.split(",")), []), "-f", "lavfi", "-i",
       "sine=f=330:r=44100", "-filter_complex", "[0:v][1:v][2:v][3:v]hstack=4,fps=25[v]", "-map", "[v]", "-map", "4:a",
       "-t", "2", "-pix_fmt", "yuv420p", "-shortest", str(foot / "stripes.mp4"))
    # portrait 25 fps mono clip
    ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=25", "-f", "lavfi", "-i", speech_like(0.05, 300),
       "-t", "2.5", "-ac", "1", "-pix_fmt", "yuv420p", "-shortest", str(foot / "port.mp4"))
    # a video with no audio track
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "1.5", "-pix_fmt", "yuv420p", str(foot / "silent.mp4"))
    # phone footage: stripes stored landscape + a 90 degree display rotation tag (what an iPhone writes)
    ff("-i", str(foot / "stripes.mp4"), "-t", "1", "-c", "copy", str(foot / "plain_copy.mp4"))
    ff("-display_rotation", "90", "-i", str(foot / "plain_copy.mp4"), "-c", "copy", str(foot / "rotated.mp4"))
    (foot / "plain_copy.mp4").unlink()
    # a stub studio film: 720x1280 24 fps, mono, already at a film's loudness
    film = root / "film1"
    film.mkdir()
    ff("-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=24", "-f", "lavfi", "-i", speech_like(0.2),
       "-t", "4", "-ac", "1", "-pix_fmt", "yuv420p", "-shortest", str(film / "final.mp4"))
    film2 = root / "film2"
    film2.mkdir()
    ff("-f", "lavfi", "-i", "testsrc2=size=720x1280:rate=24", "-f", "lavfi", "-i", speech_like(0.2, 180),
       "-t", "3", "-ac", "1", "-pix_fmt", "yuv420p", "-shortest", str(film2 / "final.mp4"))
    mp = pytest.MonkeyPatch()
    mp.setenv("AUTEUR_JOBS_DIR", str(root))
    mp.setenv("STUB_AGENTS", "1")
    yield root
    mp.undo()


def edl(*segments, **kw):
    return {"name": kw.pop("name", "t"), **kw, "segments": list(segments)}


# ---------------------------------------------------------------- the render

def test_full_cut_durations_frames_lufs_and_real_vs_ai(jobs):
    e = edl({"source": "_footage/land.mp4", "fit": "blur_pad", "caption": "Knock knock. Anyone here?"},
            {"source": "film1"},
            {"source": "film2", "in": 0.5, "out": 2.5},
            {"source": "_footage/port.mp4", "in": 0.25, "out": 2.0},
            name="full", dip_to_black=True)
    qc = cut.render_cut(e)
    final = jobs / "cut_full" / "final.mp4"
    assert Path(qc["final"]) == final.resolve() and final.is_file()
    # conformed pieces + 3 dips of 6 frames (clip->film, film->film has none, film->clip)
    expected = round(3 * 24) + round(4 * 24) + round(2 * 24) + round(1.75 * 24) + 2 * cut.DIP_FRAMES
    info = av.probe(final)
    assert qc["expected_frames"] == info["frames"] == expected
    assert abs(info["duration"] - expected / 24) < 0.1
    assert info["frames"] == pytest.approx(info["duration"] * 24, abs=2.5)
    assert (info["width"], info["height"], info["fps"]) == (720, 1280, 24.0)
    assert info["video_codec"] == "h264" and info["audio_codec"] == "aac"
    assert info["audio_rate"] == 48000 and info["audio_channels"] == 1
    # loudness measured on the final mp4, again here independently
    measured = av.measure_lufs(final)
    assert abs(measured["lufs"] - (-15.3)) <= 0.5
    assert abs(qc["lufs"] - measured["lufs"]) < 0.05 and qc["ok"] and qc["lufs_ok"]
    assert measured["true_peak"] <= -1.0
    # timings add up and nothing overlaps
    segs = qc["segments"]
    assert [s["type"] for s in segs] == ["segment", "dip", "segment", "segment", "dip", "segment"]
    for a, b in zip(segs, segs[1:]):
        assert a["end"] == pytest.approx(b["start"], abs=1e-3)
    assert segs[-1]["end"] == pytest.approx(qc["seconds"], abs=1e-3)
    assert sum(s["frames"] for s in segs) == expected
    # real footage vs AI-generated
    assert qc["real_segments"] == ["_footage/land.mp4", "_footage/port.mp4"]
    assert qc["ai_segments"] == ["film1", "film2"]
    assert [s["footage"] for s in segs if "footage" in s] == ["real", "ai-generated", "ai-generated", "real"]
    assert qc["real_seconds"] + qc["ai_seconds"] == pytest.approx(qc["seconds"] - 2 * cut.DIP_FRAMES / 24, abs=1e-2)
    assert (jobs / "cut_full" / "qc.json").is_file() and (jobs / "cut_full" / "edl.json").is_file()
    assert not (jobs / "cut_full" / "work").exists()
    # the quiet phone clip was lifted to the film's level before the joint pass
    assert segs[0]["level_match_db"] > 10
    # the dip is black
    dip = grab(final, (segs[1]["start"] + segs[1]["end"]) / 2 - 0.01, jobs / "dip.png")
    assert max(dip.getpixel((360, 640))) < 30 and max(dip.getpixel((50, 50))) < 30


def test_each_segment_has_exact_frames(jobs):
    qc = cut.render_cut(edl({"source": "_footage/land.mp4", "in": 0.1, "out": 1.2},       # 30 fps source
                            {"source": "_footage/port.mp4", "in": 0, "out": 1.0},          # 25 fps source
                            {"source": "_footage/silent.mp4"}, name="frames"))            # 24 fps, no audio track
    assert [s["frames"] for s in qc["segments"]] == [round(1.1 * 24), 24, 36]
    assert qc["frames_ok"] and qc["frames"] == round(1.1 * 24) + 24 + 36
    assert qc["segments"][2]["muted"] is True            # no audio track -> silence, not an error
    assert abs(qc["lufs"] + 15.3) <= 0.5


def test_mute_gives_a_silent_stretch(jobs):
    qc = cut.render_cut(edl({"source": "film1", "out": 2}, {"source": "film2", "out": 2, "mute": True},
                            {"source": "film1", "in": 2, "out": 4}, name="mute"))
    final = jobs / "cut_mute" / "final.mp4"
    s = qc["segments"][1]
    p = subprocess.run(["ffmpeg", "-hide_banner", "-ss", str(s["start"] + 0.2), "-t", "1.5", "-i", str(final),
                        "-af", "volumedetect", "-vn", "-f", "null", "-"], capture_output=True, text=True)
    peak = p.stderr.split("max_volume:")[1].split("dB")[0].strip()
    assert peak == "-inf" or float(peak) < -60
    assert abs(qc["lufs"] + 15.3) <= 0.5


def test_fill_crops_the_middle_and_blur_pad_shows_the_whole_frame(jobs):
    stripes = jobs / "_footage" / "stripes.mp4"        # red | lime | blue | yellow, 640x360
    out = jobs.parent / "grabs"
    out.mkdir(exist_ok=True)
    cut.render_cut(edl({"source": "_footage/stripes.mp4", "fit": "fill"}, name="fillcut"))
    fill = grab(jobs / "cut_fillcut" / "final.mp4", 0.5, out / "fill.png")
    cut.render_cut(edl({"source": "_footage/stripes.mp4", "fit": "blur_pad"}, name="padcut"))
    pad = grab(jobs / "cut_padcut" / "final.mp4", 0.5, out / "pad.png")
    assert fill.size == pad.size == (720, 1280) and stripes.is_file()
    # fill: only the middle two stripes (lime | blue) survive, the picture covers the whole frame
    assert near(fill.getpixel((60, 640)), (0, 255, 0)) and near(fill.getpixel((660, 640)), (0, 0, 255))
    assert not any(near(fill.getpixel((x, y)), (255, 0, 0), 50) for x in (20, 360, 700) for y in (20, 640, 1260))
    # blur_pad: the whole frame sits in the middle (red ... yellow), 720 x 405 centred (rows ~437..842)
    assert near(pad.getpixel((40, 640)), (255, 0, 0)) and near(pad.getpixel((680, 640)), (255, 255, 0))
    assert near(pad.getpixel((250, 640)), (0, 255, 0)) and near(pad.getpixel((520, 640)), (0, 0, 255))
    # above and below it the blurred, dimmed copy: soft colour, never black and no red stripe on the far left
    for y in (60, 1220):
        px = pad.getpixel((40, y))
        assert max(px) > 40 and not near(px, (255, 0, 0), 50)
    # the soft bands blend neighbouring stripes (a hard-edged copy would be pure lime / blue at the seam)
    seam = pad.getpixel((360, 60))
    assert seam[1] > 40 and seam[2] > 40
    # and the picture area itself is not blurred: a hard edge at x=180 between red and lime in row 640
    assert near(pad.getpixel((170, 640)), (255, 0, 0), 70) and near(pad.getpixel((190, 640)), (0, 255, 0), 70)


def test_caption_lands_in_the_caption_band(jobs):
    out = jobs.parent / "grabs"
    out.mkdir(exist_ok=True)
    cut.render_cut(edl({"source": "_footage/port.mp4", "out": 1, "caption": "Hello there"}, name="cap"))
    cut.render_cut(edl({"source": "_footage/port.mp4", "out": 1}, name="nocap"))
    a = grab(jobs / "cut_cap" / "final.mp4", 0.5, out / "cap.png")
    b = grab(jobs / "cut_nocap" / "final.mp4", 0.5, out / "nocap.png")
    y0, y1 = 0.76 * 1280, 0.82 * 1280

    def mean_diff(box):      # mean absolute difference per value (separate x264 encodes differ a little)
        ca, cb = np.asarray(a.crop(box), dtype=int), np.asarray(b.crop(box), dtype=int)
        return float(np.abs(ca - cb).mean())
    assert mean_diff((0, int(y0), 720, int(y1))) > 10                       # the caption
    assert mean_diff((0, 0, 720, int(y0) - 5)) < 1.5                        # nothing above the band
    assert mean_diff((0, int(y1) + 5, 720, 1280)) < 1.5                     # nor below it


def test_phone_rotation_metadata_is_honoured(jobs):
    rot = jobs / "_footage" / "rotated.mp4"
    info = cut.probe_source(rot)
    assert abs(info["rotation"]) == 90 and (info["width"], info["height"]) == (360, 640)
    assert info["height"] > info["width"]                    # stored 640x360, displayed portrait
    assert cut.auto_fit(info) == "fill"
    out = jobs.parent / "grabs"
    out.mkdir(exist_ok=True)
    qc = cut.render_cut(edl({"source": "_footage/rotated.mp4", "fit": "fill"}, name="rot"))
    assert qc["segments"][0]["rotation"] in (90, -90, 90.0, -90.0)
    img = grab(jobs / "cut_rot" / "final.mp4", 0.4, out / "rot.png")
    # unrotated, the stripes run left to right; rotated they run top to bottom: a row is one colour,
    # the column changes colour from top to bottom
    row = [img.getpixel((x, 300)) for x in (60, 360, 660)]
    assert all(near(row[0], p, 60) for p in row)
    col = [img.getpixel((360, y)) for y in (120, 480, 800, 1160)]
    assert len({tuple(round(c / 90) for c in px) for px in col}) >= 3
    # the picture fills the frame with no bars (fill) and the first strip is red or yellow (an end stripe)
    assert near(col[0], (255, 0, 0), 70) or near(col[0], (255, 255, 0), 70)


# ---------------------------------------------------------------- paths stay inside jobs/

def test_sources_outside_jobs_are_refused(jobs, tmp_path):
    clip = tmp_path / "outside.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24", "-t", "1", "-pix_fmt", "yuv420p", str(clip))
    with pytest.raises(cut.CutError, match="outside the project's jobs folder"):
        cut.plan_segments(edl({"source": str(clip)}))
    with pytest.raises(cut.CutError, match="outside"):
        cut.plan_segments(edl({"source": "_footage/../../outside.mp4"}))


def test_symlink_escaping_jobs_is_refused_but_an_inside_one_is_fine(jobs, tmp_path):
    clip = tmp_path / "secret.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=360x640:rate=24", "-t", "1", "-pix_fmt", "yuv420p", str(clip))
    link = jobs / "_footage" / "escape.mp4"
    link.symlink_to(clip)
    folder_link = jobs / "escape_film"
    folder_link.symlink_to(tmp_path, target_is_directory=True)
    try:
        with pytest.raises(cut.CutError, match="outside the project's jobs folder"):
            cut.plan_segments(edl({"source": "_footage/escape.mp4"}))
        with pytest.raises(cut.CutError, match="outside"):
            cut.plan_segments(edl({"source": "escape_film/secret.mp4"}))
        with pytest.raises(cut.CutError, match="outside"):
            cut.inventory(jobs / "_footage", [])           # --ask also refuses it
    finally:
        link.unlink()
        folder_link.unlink()
    ok = jobs / "_footage" / "inside.mp4"
    ok.symlink_to(jobs / "_footage" / "port.mp4")
    try:
        [seg] = cut.plan_segments(edl({"source": "_footage/inside.mp4"}))
        assert seg["kind"] == "real"
    finally:
        ok.unlink()


def test_out_must_be_inside_jobs_and_an_mp4(jobs, tmp_path):
    e = edl({"source": "film1", "out": 1})
    with pytest.raises(cut.CutError, match="outside"):
        cut.render_cut(e, tmp_path / "x" / "final.mp4")
    with pytest.raises(cut.CutError, match=r"\.mp4"):
        cut.render_cut(e, jobs / "cut_x" / "final.mov")
    assert not (tmp_path / "x").exists()


def test_bad_edit_lists_name_the_problem(jobs):
    with pytest.raises(cut.CutError, match="no such file"):
        cut.plan_segments(edl({"source": "_footage/missing.mp4"}))
    with pytest.raises(cut.CutError, match="without final.mp4"):
        (jobs / "empty_job").mkdir(exist_ok=True)
        cut.plan_segments(edl({"source": "empty_job"}))
    with pytest.raises(cut.CutError, match="past the end"):
        cut.plan_segments(edl({"source": "film1", "out": 9}))
    with pytest.raises(cut.CutError, match="past the end"):
        cut.plan_segments(edl({"source": "film1", "in": 9}))
    with pytest.raises(cut.CutError, match="shorter than"):
        cut.plan_segments(edl({"source": "film1", "in": 2, "out": 2.05}))
    with pytest.raises(cut.CutError, match="caption"):
        cut.validate_edl(edl({"source": "film1", "caption": "x" * 80}))
    with pytest.raises(cut.CutError, match="fit"):
        cut.validate_edl(edl({"source": "film1", "fit": "stretch"}))
    with pytest.raises(cut.CutError, match="segments"):
        cut.validate_edl({"segments": []})
    with pytest.raises(cut.CutError, match="bogus"):
        cut.validate_edl({"segments": [{"source": "film1", "bogus": 1}]})
    assert cut.validate_edl([{"source": "film1"}]) == {"segments": [{"source": "film1"}]}   # bare list


def test_an_all_silent_cut_is_a_clear_error(jobs):
    with pytest.raises(cut.CutError, match="joined audio is silent"):
        cut.render_cut(edl({"source": "_footage/silent.mp4"}, {"source": "film1", "out": 1, "mute": True}, name="quiet"))


def test_a_non_video_is_refused(jobs):
    (jobs / "_footage" / "notes.mp4").write_text("not a video")
    try:
        with pytest.raises(cut.CutError, match="ffprobe cannot read"):
            cut.plan_segments(edl({"source": "_footage/notes.mp4"}))
    finally:
        (jobs / "_footage" / "notes.mp4").unlink()


# ---------------------------------------------------------------- --ask

def test_ask_stub_gives_files_in_the_order_the_instruction_names_them(jobs):
    assert llm.use_stub()
    e = cut.ask_edl("open with port.mp4, then film2, then land.mp4", jobs / "_footage", [jobs / "film2", jobs / "film1"])
    names = [Path(s["source"]).name for s in e["segments"]]
    assert names[:3] == ["port.mp4", "film2", "land.mp4"]
    assert set(names) == {"land.mp4", "port.mp4", "stripes.mp4", "silent.mp4", "rotated.mp4", "film2", "film1"}
    assert all(Path(s["source"]).is_absolute() for s in e["segments"])


def inv_two(jobs):
    return cut.inventory(jobs / "_footage", [jobs / "film1", jobs / "film2"])


def mock_llm(monkeypatch, replies):
    calls = []

    def fake(**kw):
        calls.append(kw)
        r = replies[min(len(calls), len(replies)) - 1]
        return r if isinstance(r, str) else json.dumps(r)
    monkeypatch.setattr(llm, "complete", fake)
    monkeypatch.setattr(llm, "use_stub", lambda client=None: False)
    return calls


def row(source, **kw):
    return {"source": source, "in": None, "out": None, "fit": None, "mute": None, "caption": None, **kw}


def test_ask_with_a_mocked_reply(jobs, monkeypatch):
    calls = mock_llm(monkeypatch, [{"dip_to_black": True, "segments": [
        row("land.mp4", fit="blur_pad", caption="Anyone here?", out=2.0), row("film1"), row("film2"),
        row("port.mp4", mute=True)]}])
    meta = {}
    e = cut.ask_edl("land, film1, film2, port", jobs / "_footage", [jobs / "film1", jobs / "film2"], meta=meta)
    assert len(calls) == 1 and calls[0]["schema"] is cut.ASK_SCHEMA and calls[0]["agent"] == "cut"
    assert "film1" in calls[0]["text"] and str(jobs) not in calls[0]["text"]      # ids and facts, no paths
    assert e["dip_to_black"] is True
    assert [Path(s["source"]).name for s in e["segments"]] == ["land.mp4", "film1", "film2", "port.mp4"]
    assert e["segments"][0] == {"source": str((jobs / "_footage" / "land.mp4").resolve()), "out": 2.0,
                                "fit": "blur_pad", "caption": "Anyone here?"}
    assert e["segments"][3]["mute"] is True
    cut.plan_segments(e)                                        # the printed list is renderable


def test_ask_unknown_file_is_an_error_after_one_retry(jobs, monkeypatch):
    calls = mock_llm(monkeypatch, [{"dip_to_black": False, "segments": [row("knock.mov"), row("film1")]}])
    with pytest.raises(cut.CutError, match=r"unknown file 'knock.mov'.*after one retry"):
        cut.ask_edl("knock then film1", jobs / "_footage", [jobs / "film1"])
    assert len(calls) == 2 and "rejected" in calls[1]["text"] and "knock.mov" in calls[1]["text"]


def test_ask_retry_can_recover_and_a_path_outside_is_not_guessed(jobs, monkeypatch, tmp_path):
    calls = mock_llm(monkeypatch, [
        {"dip_to_black": False, "segments": [row(str(tmp_path / "x.mp4"))]},
        "not json at all",
        {"dip_to_black": False, "segments": [row("film1", out=1.5)]}])
    with pytest.raises(cut.CutError, match="not JSON.*after one retry"):     # first reply: a path, not an id; retry: junk
        cut.ask_edl("x", None, [jobs / "film1"])
    assert len(calls) == 2 and "unknown file" in calls[1]["text"]
    mock_llm(monkeypatch, [{"dip_to_black": False, "segments": [row("nope")]},
                           {"dip_to_black": False, "segments": [row("film1", out=1.5)]}])
    e = cut.ask_edl("x", None, [jobs / "film1"])
    assert [s["out"] for s in e["segments"]] == [1.5]


def test_ask_out_of_range_times_are_an_error(jobs, monkeypatch):
    mock_llm(monkeypatch, [{"dip_to_black": False, "segments": [row("film1", out=99)]}])
    with pytest.raises(cut.CutError, match="past the end"):
        cut.ask_edl("x", None, [jobs / "film1"])


def test_ask_needs_files_and_refuses_outside_ones(jobs, tmp_path):
    with pytest.raises(cut.CutError, match="no footage and no films"):
        cut.inventory(None, [])
    with pytest.raises(cut.CutError, match="outside"):
        cut.inventory(None, [tmp_path])
    with pytest.raises(cut.CutError, match="two files"):
        cut.inventory(None, [jobs / "film1", jobs / "film1"])


# ---------------------------------------------------------------- CLI

def test_cli_dry_run_prints_the_list_and_renders_nothing(jobs, capsys):
    rc = cut.main(["--ask", "film2 then film1", "--films", str(jobs / "film1"), str(jobs / "film2"), "--dry-run"])
    cap = capsys.readouterr()
    assert rc == 0 and "dry run" in cap.out and "stub" in cap.out
    printed = json.loads(cap.out[cap.out.index("{"):cap.out.rindex("}") + 1])
    assert [Path(s["source"]).name for s in printed["segments"]] == ["film2", "film1"]
    assert not (jobs / "cut_ask").exists()


def test_cli_edl_file_renders_and_exit_codes(jobs, tmp_path, capsys):
    f = tmp_path / "mine.json"
    f.write_text(json.dumps({"segments": [{"source": "_footage/port.mp4", "out": 1}, {"source": "film1", "out": 1}]}))
    assert cut.main([str(f), "--dry-run"]) == 0
    assert not (jobs / "cut_mine").exists()
    assert cut.main([str(f), "--name", "cli1"]) == 0
    qc = json.loads((jobs / "cut_cli1" / "qc.json").read_text())
    assert qc["ok"] and qc["frames"] == 48
    f.write_text(json.dumps({"segments": [{"source": "_footage/nope.mp4"}]}))
    assert cut.main([str(f)]) == 2 and "no such file" in capsys.readouterr().err
    assert cut.main([]) == 2
    assert cut.main([str(f), "--ask", "x"]) == 2
    assert cut.main([str(tmp_path / "absent.json")]) == 2
    assert cut.main(["--ask", "x"]) == 2


def test_cli_runs_as_a_module(jobs, tmp_path):
    f = tmp_path / "m.json"
    f.write_text(json.dumps({"segments": [{"source": "film1", "out": 1}]}))
    env = {**__import__("os").environ, "AUTEUR_JOBS_DIR": str(jobs), "STUB_AGENTS": "1"}
    p = subprocess.run([sys.executable, "-m", "studio.cut", str(f), "--dry-run"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    p = subprocess.run([sys.executable, "-m", "studio.cut", str(f), "--out", "/tmp/x.mp4"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 2 and "outside" in p.stderr


def test_sample_edit_list_is_valid():
    e = cut.load_edl(ROOT / "samples" / "cuts" / "cold_open.json")
    assert [s["source"] for s in e["segments"]][0].endswith("knock.mov") and len(e["segments"]) == 4

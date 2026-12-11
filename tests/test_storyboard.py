"""T-053: python -m studio.storyboard (fixed script + hand-authored shots -> film), stub mode."""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import pipeline, storyboard as sbd  # noqa: E402
from studio.agents import director, scene_builder as sb  # noqa: E402
from studio.render import captions as cap  # noqa: E402
from tests.test_story import ToneVoice  # noqa: E402

HAS_RUNNER = shutil.which("node") is not None and (ROOT / "node_modules" / "playwright").exists()
SAMPLE = ROOT / "samples" / "storyboards" / "test_office.json"


def board() -> dict:
    return json.loads(SAMPLE.read_text())


def write(tmp_path, obj, name="b.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(obj, ensure_ascii=False))
    return p


def timeline(lengths, gap=0.26) -> list[dict]:
    out, pos = [], 0.0
    for i, n in enumerate(lengths, start=1):
        out.append({"line_id": i, "start": round(pos, 3), "end": round(pos + n, 3)})
        pos += n + gap
    return out


# ---------------------------------------------------------------- validation

def test_sample_storyboard_validates():
    b, warnings = sbd.load_storyboard(SAMPLE)
    assert warnings == [] and len(b["script"]["lines"]) == 5
    assert {s["kit"] for s in b["shots"]} == {"office", "motion"}


@pytest.mark.parametrize("change,match", [
    (lambda b: b["shots"][0].update(kit="moon"), "no kit 'moon' under kits/"),
    (lambda b: b["shots"].pop(1), "line 2 has 0 shots"),
    (lambda b: b["shots"].insert(0, {**b["shots"][0]}) or b["shots"].insert(0, {**b["shots"][0]})
     or b["shots"].insert(0, {**b["shots"][0]}), "line 1 has 4 shots"),
    (lambda b: b["shots"][0].update(weight=0), "weight: must be a number > 0"),
    (lambda b: b["shots"][0].update(camera="drone"), "camera"),
    (lambda b: b["shots"][0]["kit_params"].update(colour="red"), "colour"),
    (lambda b: b["shots"][0].update(headline="x" * 41), "headline"),
    (lambda b: b["shots"].reverse(), "film order"),
    (lambda b: b["shots"][0].update(engine="3d"), "unknown key"),
    (lambda b: b["script"]["lines"][0].pop("beat"), "script schema"),
    (lambda b: b["script"]["lines"][2].update(text="Bhai, low power mode on, brightness down."), "Roman-Hindi"),
    (lambda b: b.update(extra=1), "exactly the keys"),
])
def test_invalid_storyboards_are_refused(tmp_path, change, match):
    b = board()
    change(b)
    with pytest.raises(sbd.StoryboardError, match=match):
        sbd.load_storyboard(write(tmp_path, b))


def test_writer_line_count_and_beat_order_are_only_warnings(tmp_path):
    b = board()
    b["script"]["lines"][1]["beat"] = "explain"
    b["script"]["target_seconds"] = 60
    _, warnings = sbd.load_storyboard(write(tmp_path, b))
    assert len(warnings) == 2 and "needs 12-14" in warnings[0] and "must be 'sting'" in warnings[1]


def test_cli_exits_2_on_an_invalid_storyboard_and_renders_nothing(tmp_path, capsys):
    b = board()
    b["shots"][0]["kit"] = "moon"
    out = tmp_path / "out"
    assert sbd.main([str(write(tmp_path, b)), "--out", str(out)]) == 2
    assert "storyboard:" in capsys.readouterr().err and not out.exists()
    assert sbd.main([str(tmp_path / "missing.json"), "--out", str(out)]) == 2


def test_any_kit_folder_is_accepted_and_maps_to_a_schema_location(tmp_path, monkeypatch):
    kits = tmp_path / "kits"
    for k in ("office", "motion", "hackathon"):
        (kits / k).mkdir(parents=True)
        (kits / k / "scene.html").write_text("<html></html>")
    monkeypatch.setattr(sb, "KITS_DIR", kits)
    b = board()
    b["shots"][1]["kit"] = "hackathon"
    b["shots"][1]["kit_params"] = {"notes": "scene: canteen", "props_on": ["pizza"]}
    sbd.load_storyboard(write(tmp_path, b))
    spec, kit_of, _ = sbd.time_plan(b, timeline([4, 3, 4, 5.5, 3]))
    assert kit_of[1] == "hackathon" and spec["shots"][1]["location"] == "free" and spec["shots"][1]["engine"] == "3d"
    assert spec["shots"][1]["kit_params"]["notes"] == "scene: canteen"
    assert spec["shots"][0]["location"] == "office" and spec["shots"][2]["engine"] == "motion"


def test_default_out_is_jobs_sb_slug(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    assert sbd.default_out(Path("samples/storyboards/Test Office.json")) == tmp_path / "sb_test_office"


# ---------------------------------------------------------------- timing

def test_share_respects_weights_and_bounds():
    assert sbd.share(800, [1, 1], 250, 500) == [400, 400]
    assert sbd.share(800, [3, 1], 250, 500) == [500, 300]          # 600/200 pulled inside 2.5-5 s
    assert sbd.share(542, [3, 2], 250, 500) == [292, 250]
    assert sbd.share(900, [1, 2, 1], 250, 500) == [250, 400, 250]
    assert sbd.share(1300, [1, 1], 250, 500) == [650, 650]         # cannot fit: time_shots splits these
    assert sum(sbd.share(777, [5, 1, 3], 250, 500)) == 777


def test_time_plan_cuts_in_pauses_by_weight_and_total_equals_voice():
    b = board()
    tl = timeline([4.1, 2.9, 3.6, 5.2, 2.6], gap=0.3)
    spec, kits, notes = sbd.time_plan(b, tl)
    shots = spec["shots"]
    assert notes == [] and kits == [s["kit"] for s in b["shots"]]
    assert [s["line_id"] for s in shots] == [1, 2, 3, 4, 4, 5]
    assert all(2.5 <= s["seconds"] <= 5 for s in shots)
    assert director.check_shots(spec, tl[-1]["end"]) == []
    assert abs(sum(s["seconds"] for s in shots) - tl[-1]["end"]) < 0.02
    # line cuts sit in the middle of the pause between two lines
    for s in shots[1:]:
        if s["line_id"] != 4 or s["camera"] == "closeup":
            prev, cur = tl[s["line_id"] - 2], tl[s["line_id"] - 1]
            assert abs(s["start"] - (prev["end"] + cur["start"]) / 2) <= 0.011
    a, c = shots[3], shots[4]              # line 4: weights 3 and 2
    assert a["seconds"] > c["seconds"] >= 2.5 and a["camera"] == "closeup" and c["camera"] == "overhead"
    # hand-authored fields survive untouched
    assert shots[0]["headline"] == "9 AM *deadline*" and shots[0]["kit_params"]["screen_sub"] == "Do not turn off"
    assert shots[2]["kit_params"]["screen_text"] == "12% done" and shots[2]["prompt"] == "layout: countup"


def test_a_line_too_short_for_its_shots_merges_them_and_says_so():
    b = board()
    spec, kits, notes = sbd.time_plan(b, timeline([4.1, 2.9, 3.6, 3.6, 2.6]))
    assert [s["line_id"] for s in spec["shots"]] == [1, 2, 3, 4, 5]
    assert spec["shots"][3]["camera"] == "closeup"          # the heavier shot (weight 3) stays
    assert len(notes) == 1 and "line 4" in notes[0] and "too short for 2 shots" in notes[0]
    assert "merged away shot 2 of line 4 (office overhead)" in notes[0]
    assert director.check_shots(spec, timeline([4.1, 2.9, 3.6, 3.6, 2.6])[-1]["end"]) == []


def test_long_and_very_short_lines_are_split_and_merged_by_the_directors_code():
    b = board()
    tl = timeline([7.0, 1.2, 3.6, 5.6, 3.0])
    spec, kits, notes = sbd.time_plan(b, tl)
    shots = spec["shots"]
    assert all(2.5 <= s["seconds"] <= 5 for s in shots) and director.check_shots(spec, tl[-1]["end"]) == []
    first = [s for s in shots if s["line_id"] == 1]
    assert len(first) == 2 and first[0]["camera"] == "wide" and first[1]["camera"] != "wide"
    assert first[1]["camera"] in sb.kit_cameras(sb.KITS_DIR / "office") and kits[:2] == ["office", "office"]
    assert any("over 5 s" in n and "split into 2 parts" in n for n in notes)
    assert any("line 2" in n and ("planned" in n or "merged" in n) for n in notes)


def test_same_kit_same_camera_on_neighbouring_shots_is_kept():
    b = board()
    b["shots"][1]["camera"] = "wide"       # the Director would re-aim this; a storyboard is hand-authored
    spec, _, _ = sbd.time_plan(b, timeline([4.1, 2.9, 3.6, 5.2, 2.6]))
    assert [s["camera"] for s in spec["shots"][:2]] == ["wide", "wide"]


def test_voice_under_three_shots_is_refused():
    b = board()
    with pytest.raises(sbd.StoryboardError, match="at least 7.5 s"):
        sbd.time_plan(b, timeline([1.0, 1.0, 1.0, 1.0, 1.0]))


# ---------------------------------------------------------------- branding

def _alpha_box(path, left: bool):
    with Image.open(path) as im:
        a = im.convert("RGBA").getchannel("A")
    w, h = a.size
    return a.crop((0, 0, w // 2, h) if left else (w // 2, 0, w, h)).getbbox()


def test_header_replaces_the_watermark_and_small_label_is_60_percent(tmp_path):
    real = cap.render_branding
    normal = real(tmp_path / "n.png", 720, 1280)
    hdr = sbd.branding_renderer(real, "AI Hackathon Demo", 1.0)(tmp_path / "h.png", 720, 1280)
    small = sbd.branding_renderer(real, None, sbd.SMALL_LABEL)(tmp_path / "s.png", 720, 1280)
    nl, hl, sl = (_alpha_box(p, True) for p in (normal, hdr, small))
    nr, hr, sr = (_alpha_box(p, False) for p in (normal, hdr, small))
    assert hl == nl and hr != nr              # header: only the top-right text changes
    assert sr == nr                           # small label: the watermark is untouched
    assert sl is not None                     # the AI label is never removed
    ratio = (sl[3] - sl[1]) / (nl[3] - nl[1])
    assert 0.5 <= ratio <= 0.7 and sl[0] == nl[0]
    assert abs((sl[1] + sl[3]) - (nl[1] + nl[3])) <= 2          # same centre line
    assert not list(tmp_path.glob("*_label.png"))


def test_seams_are_restored(tmp_path):
    names = ("do_writer", "do_shorten", "make_voice_provider", "do_director", "fit_to_kits", "do_critic",
             "do_render", "do_editor")
    before = [getattr(pipeline, n) for n in names] + [sb.kit_dir, cap.render_branding, cap.WATERMARK]
    env = dict(os.environ)
    b = board()
    with pytest.raises(RuntimeError):
        with sbd.storyboard_seams(b, {}, [], header="Demo Day", label="small"):
            assert pipeline.do_writer(None)[0] == b["script"] and cap.WATERMARK == "Demo Day"
            assert os.environ["FILM_TARGET_SECONDS"] == "60" and pipeline.fallback_film(tmp_path) is None
            spec = {"shots": []}
            assert pipeline.fit_to_kits(spec) == (spec, [])
            with pytest.raises(pipeline.PipelineError, match="cut lines in the script"):
                pipeline.do_shorten(None, b["script"], 3.0)
            raise RuntimeError("boom")
    assert [getattr(pipeline, n) for n in names] + [sb.kit_dir, cap.render_branding, cap.WATERMARK] == before
    assert dict(os.environ) == env


def test_kit_error_keeps_the_kits_own_words():
    e = RuntimeError("QC render of office failed: render failed: office qc: exit 1: kit office ready\n"
                     "three_runner failed: kit errors in setup(shot 2): [kit office] shot 2: unknown prop \"sofa\"")
    assert sbd.kit_error(e) == 'kit error: kit errors in setup(shot 2): [kit office] shot 2: unknown prop "sofa"'


# ---------------------------------------------------------------- whole film, stub agents

@pytest.fixture
def small_film(monkeypatch, tmp_path):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    tiers = json.loads((ROOT / "studio" / "tiers.json").read_text())
    tiers["draft"].update(resolution=[180, 320], fps=6)
    tfile = tmp_path / "tiers.json"
    tfile.write_text(json.dumps(tiers))
    monkeypatch.setenv("AUTEUR_TIERS", str(tfile))
    real_ts = sb.tier_settings
    monkeypatch.setattr(sb, "tier_settings", lambda tier: {**real_ts(tier), "fps": 6.0, "width": 180, "height": 320})
    tone = ToneVoice(tmp_path)
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda name, tier, film_id: tone)
    return tone


@pytest.mark.skipif(not HAS_RUNNER, reason="needs node + playwright (symlink kits node_modules)")
def test_storyboard_film_stub(small_film, tmp_path):
    from studio.render import assemble as av
    b = board()
    b["shots"][1]["kit"] = "shop"          # a third kit; shop has no 'low' preset
    b["shots"][1]["camera"] = "pov"
    b["shots"][1]["kit_params"] = None
    path = write(tmp_path, b, "three_kits.json")
    s = sbd.make_storyboard(path, header="Demo Day", label="small", voice_name="tone", log=lambda *_: None)
    job = tmp_path / "jobs" / "sb_three_kits"
    assert s["status"] == "done", s
    assert s["out"] == str(job) and s["header"] == "Demo Day" and s["label"] == "small" and s["critic"] is False
    assert json.loads((job / "script.json").read_text()) == b["script"]
    assert [c[2] for c in small_film.calls] == [ln["text"] for ln in b["script"]["lines"]]
    for f in ("final.mp4", "poster.jpg", "cost.json", "qc.json", "terminal.json", "storyboard.json", "shots.json",
              "storyboard_input.json", "storyboard_shots.json", "sheets/film.jpg", "sheets/film_final.jpg"):
        assert (job / f).is_file(), f
    shots = json.loads((job / "shots.json").read_text())["shots"]
    rows = json.loads((job / "storyboard_shots.json").read_text())
    assert len(rows) == len(shots) == len(s["shots"]) and {r["kit"] for r in rows} == {"office", "shop", "motion"}
    for r in rows:
        assert (job / "sheets" / f"shot_{r['id']:02d}.jpg").is_file() and r["sheet"] == f"sheets/shot_{r['id']:02d}.jpg"
        assert isinstance(r["qc_problems"], list)
    # timing: every shot 2.5-5 s and the total is the voice length
    tl = json.loads((job / "timeline.json").read_text())
    assert all(2.5 <= x["seconds"] <= 5 for x in shots)
    assert abs(sum(x["seconds"] for x in shots) - tl[-1]["end"]) <= 0.1
    assert abs(s["film_seconds"] - s["voice_seconds"]) <= 0.2
    # hand-authored shots are never rewritten by a fix loop
    assert shots[0]["kit_params"]["screen_text"] == "Updating 12%" and shots[0]["camera"] == "wide"
    qc = json.loads((job / "qc.json").read_text())
    assert qc["ok"] and qc["watermark"] == "Demo Day" and qc["ai_label"] == cap.AI_LABEL
    assert abs(av.measure_lufs(job / "final.mp4")["lufs"] - av.TARGET_LUFS) <= 0.5
    # branding.png: small label on the left, the header on the right
    ref = cap.render_branding(tmp_path / "ref.png", 180, 320)
    got, want = _alpha_box(job / "branding.png", True), _alpha_box(ref, True)
    assert got is not None and (got[3] - got[1]) <= (want[3] - want[1])   # 10 px font floor at 180x320
    assert _alpha_box(job / "branding.png", False) != _alpha_box(ref, False)
    cost = json.loads((job / "cost.json").read_text())
    assert [x["step"] for x in cost["steps"]] == ["writer", "voice", "director", "critic", "render", "editor"]
    assert cost["cost_inr"] == 0 and cost["fallbacks"] == []
    term = json.loads((job / "terminal.json").read_text())
    assert term["status"] == "done" and term["data"]["fallback"] is False
    assert not (job / "frames").exists() and not (job / "critic" / "_render").exists()
    assert "FILM_TARGET_SECONDS" not in os.environ and cap.WATERMARK == "No Cap Studios"


@pytest.mark.skipif(not HAS_RUNNER, reason="needs node + playwright (symlink kits node_modules)")
def test_unknown_kit_param_value_surfaces_the_kits_own_error(small_film, tmp_path, capsys):
    b = board()
    b["shots"][0]["kit_params"]["props_on"] = ["sofa"]
    path = write(tmp_path, b, "bad_prop.json")
    assert sbd.main([str(path)]) == 1
    s = json.loads((tmp_path / "jobs" / "sb_bad_prop" / "storyboard.json").read_text())
    assert s["status"] == "failed" and s["step"] == "critic"
    assert "[kit office]" in s["error"] and 'unknown prop "sofa"' in s["error"]
    assert 'unknown prop "sofa"' in capsys.readouterr().out
    assert not (tmp_path / "jobs" / "sb_bad_prop" / "final.mp4").exists()

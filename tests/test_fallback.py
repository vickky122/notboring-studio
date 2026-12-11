"""T-023 fallback films: sample selection, check() on tiny synthetic films, use_fallback, pipeline pick-up.
No real render here; the real offline build is the slow test (RUN_SLOW=1)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import fallback, pipeline  # noqa: E402
from studio.render import captions  # noqa: E402

W, H = 180, 320


def make_film(path: Path, *, label=True, loud=True, seconds=6, size=(W, H)) -> Path:
    """Tiny 9:16 film: a grey frame with the real branding pill (or not) and a tone at -15.3 LUFS (or quiet)."""
    w, h = size
    png = path.with_suffix(".png")
    img = Image.new("RGB", (w, h), (90, 110, 130))
    if label:
        branding = path.with_suffix(".brand.png")
        captions.render_branding(branding, w, h)
        img.paste(Image.open(branding), (0, 0), Image.open(branding))
    img.save(png)
    af = "loudnorm=I=-15.3:TP=-1.5:LRA=11" if loud else "volume=0.02"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", "6", "-i", str(png), "-f", "lavfi",
                    "-i", "sine=frequency=300:sample_rate=48000", "-t", str(seconds), "-af", af, "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-shortest", str(path)], check=True)
    return path


def make_sample(base: Path, **kw) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    make_film(base / "final.mp4", **kw)
    Image.new("RGB", (W, H)).save(base / "poster.jpg")
    (base / "meta.json").write_text(json.dumps({
        "sample": base.name, "built_at": "2026-12-05T00:00:00+00:00", "stub": True, "seconds": 6.0, "lufs": -15.3,
        "rejects": 1, "title": "T", "label": fallback.LABEL}))
    return base


@pytest.fixture(scope="module")
def good_film(tmp_path_factory):
    return make_film(tmp_path_factory.mktemp("film") / "good.mp4")


# ---------------------------------------------------------------- samples

def test_sample_04_is_never_built():
    for which in ("04", "01,04"):
        with pytest.raises(ValueError, match="presenter-only"):
            fallback.sample_ids(which)
    assert fallback.sample_ids("all") == ["01", "02", "03"]
    assert fallback.sample_ids("02") == ["02"]
    with pytest.raises(ValueError):
        fallback.sample_ids("07")
    assert fallback.main(["build", "--sample", "04"]) == 2
    assert fallback.main(["build", "--choose", "04"]) == 2


def test_sample_prompts_come_from_the_sample_files():
    assert "UPI" in fallback.sample_brief("02")["prompt"]
    assert "chai" in fallback.sample_brief("03")["prompt"].lower()
    assert "charging" in fallback.sample_brief("01")["prompt"]


def test_build_env_never_lets_a_failed_render_copy_an_old_fallback(monkeypatch):
    monkeypatch.delenv("STUB_AGENTS", raising=False)
    monkeypatch.setenv("FALLBACK_FILM", "/keep/me.mp4")
    with fallback.build_env(live=False):
        assert os.environ["STUB_AGENTS"] == "1"
        assert not Path(os.environ["FALLBACK_FILM"]).exists()
    assert "STUB_AGENTS" not in os.environ and os.environ["FALLBACK_FILM"] == "/keep/me.mp4"
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    with fallback.build_env(live=True):
        assert "STUB_AGENTS" not in os.environ and os.environ["LLM_PROVIDER"] == "auto"
        assert not Path(os.environ["FALLBACK_FILM"]).exists()


# ---------------------------------------------------------------- check

def test_check_passes_a_labelled_film_at_target_loudness(tmp_path):
    base = make_sample(tmp_path / "02")
    problems, facts = fallback.check_sample(base)
    assert problems == [], problems
    assert abs(facts["lufs"] - fallback.LUFS_TARGET) <= fallback.LUFS_TOL and facts["label"] == "3/3"


def test_check_fails_on_each_defect(tmp_path):
    p, _ = fallback.check_sample(make_sample(tmp_path / "a", label=False))
    assert any("AI label" in x for x in p)
    p, _ = fallback.check_sample(make_sample(tmp_path / "b", loud=False))
    assert any("LUFS" in x for x in p)
    p, _ = fallback.check_sample(make_sample(tmp_path / "c", size=(320, 320)))
    assert any("9:16" in x for x in p)
    c = make_sample(tmp_path / "d")
    (c / "poster.jpg").unlink()
    (c / "meta.json").write_text(json.dumps({"label": "Live"}))
    p, _ = fallback.check_sample(c)
    assert any("poster" in x for x in p) and any("label" in x for x in p) and any("lacks" in x for x in p)
    e = make_sample(tmp_path / "e")
    (e / "final.mp4").write_bytes(b"not a video")
    p, _ = fallback.check_sample(e)
    assert any("does not play" in x for x in p)
    p, _ = fallback.check_sample(tmp_path / "nothing")
    assert any("missing" in x for x in p)


def test_check_command_exit_code_and_one_line_per_sample(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    base = tmp_path / "_fallback"
    for s in ("01", "02", "03"):
        make_sample(base / s)
    # only the samples are built: the chosen top-level film is missing -> exit 1
    assert fallback.main(["check"]) == 1
    fallback.choose("02")
    capsys.readouterr()
    assert fallback.main(["check"]) == 0
    lines = [ln for ln in capsys.readouterr().out.splitlines() if ln.strip()]
    assert [ln.split()[0] for ln in lines] == ["01", "02", "03", "fallback"] and all(" OK " in ln for ln in lines)
    # one bad sample fails the whole check
    shutil.copyfile(base / "02" / "final.mp4", base / "03" / "final.mp4")
    make_film(base / "01" / "final.mp4", label=False)
    capsys.readouterr()
    assert fallback.main(["check"]) == 1
    assert "FAIL" in capsys.readouterr().out


def test_check_fails_when_top_level_film_is_not_a_built_sample(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    base = tmp_path / "_fallback"
    for s in ("01", "02", "03"):
        make_sample(base / s)
    fallback.choose("02")
    make_film(base / "final.mp4", seconds=7)
    assert fallback.check(log=lambda *_: None) is False


# ---------------------------------------------------------------- serving

def test_built_fallback_is_picked_up_with_no_env_var_and_carries_the_banner_label(tmp_path, monkeypatch):
    monkeypatch.delenv("FALLBACK_FILM", raising=False)
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    assert pipeline.fallback_film(tmp_path) is None and fallback.use_fallback(tmp_path / "f1") is None
    make_sample(tmp_path / "_fallback" / "02")
    fallback.choose("02")
    assert pipeline.fallback_film(tmp_path) == tmp_path / "_fallback" / "final.mp4"
    job = tmp_path / "f1"
    data = fallback.use_fallback(job)
    assert data["fallback"] is True and data["fallback_label"] == "Pre-rendered earlier today"
    assert data["video_url"] == "/jobs/f1/final.mp4" and data["poster_url"] == "/jobs/f1/poster.jpg"
    assert data["title"] == "T" and data["film_seconds"] == 6.0 and data["fallback_sample"] == "02"
    assert (job / "final.mp4").read_bytes() == (tmp_path / "_fallback" / "final.mp4").read_bytes()
    assert (job / "poster.jpg").is_file()


def test_use_fallback_honours_fallback_film_env(tmp_path, monkeypatch):
    other = make_film(tmp_path / "other.mp4")
    monkeypatch.setenv("FALLBACK_FILM", str(other))
    data = fallback.use_fallback(tmp_path / "j")
    assert data["fallback_label"] == fallback.LABEL and data["poster_url"] is None
    assert (tmp_path / "j" / "final.mp4").is_file()


def test_manifest_and_cache_listing_ignore_build_manifests(tmp_path):
    (tmp_path / "ab").mkdir()
    (tmp_path / "ab" / "x.wav").write_bytes(b"1")
    (tmp_path / "fallback").mkdir()
    (tmp_path / "fallback" / "02.json").write_text("{}")
    (tmp_path / "spend.json").write_text("{}")
    assert fallback.cache_files(tmp_path) == {os.path.join("ab", "x.wav")}


# ---------------------------------------------------------------- the real build (slow)

@pytest.mark.skipif(os.environ.get("RUN_SLOW") != "1", reason="real offline render (~45 s); RUN_SLOW=1")
def test_real_offline_build_then_check(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    meta = fallback.build_sample("02", jobs=tmp_path, log=lambda *_: None)
    fallback.choose("02", tmp_path)
    assert meta["stub"] is True and meta["label"] == fallback.LABEL
    problems, _ = fallback.check_sample(tmp_path / "_fallback")
    assert problems == []
    again = fallback.build_sample("02", jobs=tmp_path, log=lambda *_: None)
    assert again["cache_new_files"] == 0


# ---------------------------------------------------------------- T-038: choose() validates, empty says empty

def test_choose_validates_its_id_against_the_sample_list(tmp_path):
    for s in ("02", "01", "03"):
        make_sample(tmp_path / "_fallback" / s)
    make_sample(tmp_path / "_fallback" / "04")      # even a built-looking 04 is refused
    make_sample(tmp_path / "x")
    for bad in ("04", "07", "", "../x", "02/..", "/etc", None, 2):
        with pytest.raises(ValueError):
            fallback.choose(bad, tmp_path)
    assert not (tmp_path / "_fallback" / "final.mp4").exists()
    assert fallback.choose("03", tmp_path) == tmp_path / "_fallback" / "final.mp4"
    assert json.loads((tmp_path / "_fallback" / "meta.json").read_text())["sample"] == "03"


def test_choose_refuses_an_empty_film(tmp_path):
    base = make_sample(tmp_path / "_fallback" / "02")
    (base / "final.mp4").write_bytes(b"")
    with pytest.raises(FileNotFoundError):
        fallback.choose("02", tmp_path)
    assert not (tmp_path / "_fallback" / "final.mp4").exists()


def test_check_says_empty_for_a_zero_byte_film_and_missing_for_no_file(tmp_path):
    base = make_sample(tmp_path / "a")
    (base / "final.mp4").write_bytes(b"")
    problems, _ = fallback.check_sample(base)
    assert any("empty" in p for p in problems) and not any("missing final.mp4" in p or "does not play" in p for p in problems)
    (base / "final.mp4").unlink()
    problems, _ = fallback.check_sample(base)
    assert any(p.startswith("missing") and "final.mp4" in p for p in problems)

"""T-042: python -m studio.story (fixed script -> film, Writer skipped), English + Hindi, stub mode."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import pipeline, story  # noqa: E402
from studio.agents.speak_text import spoken  # noqa: E402
from studio.providers.base import VoiceProvider  # noqa: E402
from studio.providers.kokoro import lang_code  # noqa: E402

HAS_RUNNER = shutil.which("node") is not None and (ROOT / "node_modules" / "playwright").exists()
STORIES = ROOT / "samples" / "stories"
EN, HI = STORIES / "test_en.json", STORIES / "test_hi.json"


class ToneVoice(VoiceProvider):
    """0.27 s of tone per word; records the (voice, lang) of every line."""
    name = "tone"

    def __init__(self, out_dir):
        super().__init__(0.0, None)
        self.out_dir, self.n, self.calls = Path(out_dir), 0, []

    def synth(self, text, voice, lang="en"):
        self.n += 1
        self.calls.append((voice, lang, text))
        out = self.out_dir / f"tone_{self.n}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                        "aevalsrc='0.2*sin(2*PI*220*t)*(0.6+0.4*sin(2*PI*4*t))':s=24000",
                        "-t", f"{0.27 * len(text.split()):.3f}", "-ac", "1", "-c:a", "pcm_s16le", str(out)], check=True)
        return out


def write(tmp_path, script, name="s.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(script, ensure_ascii=False))
    return p


# ---------------------------------------------------------------- validation

def test_sample_story_scripts_validate():
    en, hi = story.load_script(EN), story.load_script(HI)
    assert en["language"] == "en" and hi["language"] == "hi"
    assert len(en["lines"]) == len(hi["lines"]) == 12
    assert all(any("ऀ" <= ch <= "ॿ" for ch in ln["text"]) for ln in hi["lines"])


def test_schema_failure_is_refused(tmp_path):
    bad = json.loads(EN.read_text())
    bad["lines"][0].pop("beat")
    with pytest.raises(story.StoryError, match="schema"):
        story.load_script(write(tmp_path, bad))


def test_writer_checks_apply_including_check_english(tmp_path):
    bad = json.loads(EN.read_text())
    bad["lines"][4]["text"] = "Bhai, low power mode on, brightness down."
    bad["lines"][-1]["beat"] = "payoff"
    with pytest.raises(story.StoryError) as e:
        story.load_script(write(tmp_path, bad))
    assert "Roman-Hindi" in str(e.value) and "must be 'cta'" in str(e.value)


def test_hindi_script_without_devanagari_is_refused(tmp_path):
    bad = json.loads(HI.read_text())
    for ln in bad["lines"]:
        ln["text"] = "phone ki battery 1% thi"
    with pytest.raises(story.StoryError, match="Devanagari"):
        story.load_script(write(tmp_path, bad))


def test_cli_exits_2_on_an_invalid_script_and_renders_nothing(tmp_path, capsys):
    bad = json.loads(EN.read_text())
    bad["lines"] = bad["lines"][:5]
    out = tmp_path / "out"
    assert story.main([str(write(tmp_path, bad)), "--out", str(out)]) == 2
    assert "story:" in capsys.readouterr().err and not out.exists()


def test_out_folder_that_is_not_a_job_is_never_cleared(tmp_path):
    (tmp_path / "keep.txt").write_text("x")
    with pytest.raises(story.StoryError, match="not a film job"):
        story.prepare_out(tmp_path)
    assert (tmp_path / "keep.txt").is_file()


def test_default_out_is_jobs_story_slug(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path))
    assert story.default_out(Path("samples/stories/Test EN.json")) == tmp_path / "story_test_en"


# ---------------------------------------------------------------- voice + seams

def test_hindi_lines_get_a_hindi_kokoro_voice_and_lang_code(monkeypatch):
    monkeypatch.delenv("STORY_HI_VOICE", raising=False)
    assert story.voice_for("hi", "af_heart") == "hf_alpha" and lang_code("hf_alpha", "hi") == "h"
    assert story.voice_for("en", "af_heart") == "af_heart"
    monkeypatch.setenv("STORY_HI_VOICE", "hm_omega")
    assert story.voice_for("hi", "af_heart") == "hm_omega"


def test_seams_are_restored_and_shorten_refuses(tmp_path):
    before = (pipeline.do_writer, pipeline.do_shorten, pipeline.make_voice_provider)
    env = dict(os.environ)
    script = story.load_script(EN)
    with story.story_seams(script, []):
        assert pipeline.do_writer(None)[0] == script
        assert os.environ["FILM_TARGET_SECONDS"] == "60"
        assert pipeline.fallback_film(tmp_path) is None
        with pytest.raises(pipeline.PipelineError, match="cut lines in the script"):
            pipeline.do_shorten(None, script, 3.0)
    assert (pipeline.do_writer, pipeline.do_shorten, pipeline.make_voice_provider) == before
    assert dict(os.environ) == env


def test_story_voice_wrapper_passes_spoken_text_and_script_keeps_digits(tmp_path, monkeypatch):
    """T-050: through the story's LangVoice wrapper the Hindi engine gets number words; the script
    (what script.json and the captions are made from) keeps its digits."""
    from studio.agents import voice as voice_agent
    from studio.render.captions import caption_events
    monkeypatch.delenv("STORY_HI_VOICE", raising=False)
    script = story.load_script(STORIES / "story_hi_1.json")
    before = json.dumps(script, ensure_ascii=False, sort_keys=True)
    tone = ToneVoice(tmp_path)
    res = voice_agent.run_voice(script, tmp_path / "film", story.LangVoice(tone), max_seconds=999)
    heard = {ln["id"]: c[2] for ln, c in zip(script["lines"], tone.calls)}
    assert {(c[0], c[1]) for c in tone.calls} == {("hf_alpha", "hi")}
    assert not any(ch.isdigit() or ch == "₹" for t in heard.values() for ch in t)
    assert heard[4] == "मैंने तय किया: दिन एक हज़ार की सुबह, बैंक में शिकायत।"
    assert heard[9].startswith("लिखा था: दो हज़ार सोलह में")
    assert json.dumps(script, ensure_ascii=False, sort_keys=True) == before
    shown = " ".join(e["text"] for e in caption_events(script, res["timeline"]))
    for digits in ("6", "999", "1,000", "2016"):
        assert digits in shown.split() or any(digits in w for w in shown.split())
    assert "हज़ार" not in shown


# ---------------------------------------------------------------- whole film, stub agents

@pytest.fixture
def small_film(monkeypatch, tmp_path):
    from studio.agents import scene_builder as sb
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("SEED_FLAW_SHOT", raising=False)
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
@pytest.mark.parametrize("path,voice,code", [(EN, "af_heart", "a"), (HI, "hf_alpha", "h")])
def test_story_film_stub(small_film, tmp_path, path, voice, code):
    from studio.render import assemble as av
    s = story.make_story(path, tier="draft", voice_name="tone", log=lambda *_: None)
    job = tmp_path / "jobs" / f"story_{path.stem}"
    assert s["status"] == "done", s
    assert s["out"] == str(job) and s["voice_ids"] == [voice] and s["kokoro_lang_codes"] == [code]
    script = json.loads(path.read_text())
    # the Writer is skipped: the film's script is the input, word for word
    assert json.loads((job / "script.json").read_text()) == script
    # ...and the voice engine hears each line with its numbers as words (T-050), nothing else changed
    assert [c[2] for c in small_film.calls] == [spoken(ln["text"], script["language"]) for ln in script["lines"]]
    assert {(c[0], c[1]) for c in small_film.calls} == {(voice, script["language"])}
    for f in ("final.mp4", "poster.jpg", "cost.json", "qc.json", "terminal.json", "story.json", "shots.json"):
        assert (job / f).is_file(), f
    term = json.loads((job / "terminal.json").read_text())
    assert term["step"] == "film" and term["status"] == "done" and term["data"]["fallback"] is False
    cost = json.loads((job / "cost.json").read_text())
    assert [x["step"] for x in cost["steps"]] == ["writer", "voice", "director", "critic", "render", "editor"]
    assert cost["cost_inr"] == 0
    assert s["film_seconds"] <= pipeline.HARD_MAX_SECONDS
    assert abs(av.measure_lufs(job / "final.mp4")["lufs"] - av.TARGET_LUFS) <= 0.5
    assert "FILM_TARGET_SECONDS" not in os.environ


class LongVoice(ToneVoice):
    """6 s per line: 12 lines + gaps is well past 65 s."""

    def synth(self, text, voice, lang="en"):
        self.n += 1
        out = self.out_dir / f"long_{self.n}.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=220:r=24000", "-t", "6",
                        "-ac", "1", "-c:a", "pcm_s16le", str(out)], check=True)
        return out


def test_story_over_65s_fails_without_the_writer_or_the_fallback_film(small_film, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "make_voice_provider", lambda name, tier, film_id: LongVoice(tmp_path))
    fb = tmp_path / "jobs" / "_fallback"
    fb.mkdir(parents=True)
    (fb / "final.mp4").write_bytes(b"old film")
    s = story.make_story(EN, voice_name="tone", log=lambda *_: None)
    assert s["status"] == "failed" and s["step"] == "voice" and "cut lines in the script" in (s["error"] or "")
    assert not (Path(s["out"]) / "final.mp4").exists()

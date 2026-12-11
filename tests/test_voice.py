"""Voice agent (T-005). No network, no Kokoro: a fake provider writes tones; the
Kokoro path runs with a fake KPipeline; the `say` test runs only where say exists."""
import json
import math
import subprocess
import sys
import wave
from array import array
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents import voice as voice_agent  # noqa: E402
from studio.providers import kokoro as kokoro_mod  # noqa: E402
from studio.providers.base import VoiceProvider  # noqa: E402
from studio.providers.cache import cached, scratch_dir  # noqa: E402
from studio.providers.kokoro import KokoroVoice  # noqa: E402
from studio.providers.say import SayVoice  # noqa: E402

FIXTURE = json.loads((ROOT / "tests/fixtures/script_valid.json").read_text())


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("VOICE_PROVIDER", raising=False)


def tone(path: Path, seconds: float, rate: int = 22050) -> Path:
    """A 440 Hz tone at a different rate than 24 kHz, so the agent must convert."""
    n = int(seconds * rate)
    pcm = array("h", (int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(n)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


class ToneVoice(VoiceProvider):
    """Line length ~ 0.06 s per character, like natural speech."""
    name = "tone"

    def __init__(self):
        super().__init__(0.0)
        self.calls = 0

    @cached(".wav")
    def synth(self, text, voice, lang="en"):
        self.calls += 1
        return tone(scratch_dir() / "line.wav", 0.5 + 0.06 * len(text))


def ffprobe(path: Path) -> float:
    return voice_agent.ffprobe_seconds(path)


def script(n_lines: int, text: str = "A short line of speech.", breaks=()) -> dict:
    return {"language": "en", "lines": [
        {"id": i + 1, "text": f"{text} {i}", "beat": "explain", "scene_break": (i + 1) in breaks}
        for i in range(n_lines)]}


def test_timeline_no_overlap_and_gaps(tmp_path):
    res = voice_agent.run_voice(FIXTURE, tmp_path / "film", ToneVoice())
    tl = res["timeline"]
    assert res["error"] is None and len(tl) == len(FIXTURE["lines"])
    assert tl[0]["start"] == 0
    for prev, cur, line in zip(tl, tl[1:], FIXTURE["lines"][1:]):
        gap = cur["start"] - prev["end"]
        assert gap > 0, "overlap"
        assert gap == pytest.approx(0.6 if line["scene_break"] else 0.26, abs=0.002)
        assert cur["end"] > cur["start"]
    assert [e["line_id"] for e in tl] == [ln["id"] for ln in FIXTURE["lines"]]
    on_disk = json.loads((tmp_path / "film/timeline.json").read_text())
    assert on_disk == tl and set(on_disk[0]) == {"line_id", "start", "end", "seconds", "file"}


def test_voice_wav_matches_last_end_and_line_lengths(tmp_path):
    film = tmp_path / "film"
    res = voice_agent.run_voice(FIXTURE, film, ToneVoice())
    assert abs(ffprobe(film / "voice.wav") - res["timeline"][-1]["end"]) < 0.05
    assert res["total_seconds"] == res["timeline"][-1]["end"]
    for e in res["timeline"]:  # never squeezed: slot == measured line length
        assert e["end"] - e["start"] == pytest.approx(ffprobe(film / e["file"]), abs=0.002)
    with wave.open(str(film / "voice.wav")) as w:
        assert (w.getnchannels(), w.getframerate()) == (1, 24000)


def test_over_length_reported(tmp_path):
    long = script(14, text="x" * 80)  # ~5.3 s each -> ~78 s
    res = voice_agent.run_voice(long, tmp_path / "film", ToneVoice())
    assert res["total_seconds"] > 65 and res["error"] == "over_length"
    assert (tmp_path / "film/voice.wav").is_file()


def test_second_run_is_cached(tmp_path):
    p = ToneVoice()
    voice_agent.run_voice(script(4), tmp_path / "a", p)
    assert p.calls == 4
    p2 = ToneVoice()
    res = voice_agent.run_voice(script(4), tmp_path / "b", p2)
    assert p2.calls == 0 and len(res["timeline"]) == 4


class FakePipeline:
    calls = 0

    def __call__(self, text, voice, speed):
        FakePipeline.calls += 1
        assert speed == 1
        n = 24000 // 2
        yield ("gs", "ps", [0.25 * math.sin(2 * math.pi * 220 * i / 24000) for i in range(n)])


def test_kokoro_cached_second_run_makes_no_kokoro_call(tmp_path, monkeypatch):
    monkeypatch.setattr(kokoro_mod, "_pipeline", lambda code: FakePipeline())
    FakePipeline.calls = 0
    res = voice_agent.run_voice(script(4), tmp_path / "a", KokoroVoice())
    assert FakePipeline.calls == 4 and res["provider"] == "kokoro"
    assert res["timeline"][0]["seconds"] == pytest.approx(0.5, abs=0.002)
    voice_agent.run_voice(script(4), tmp_path / "b", KokoroVoice())
    assert FakePipeline.calls == 4


def test_kokoro_lang_code():
    assert kokoro_mod.lang_code("af_heart", "en") == "a"
    assert kokoro_mod.lang_code("bm_george", "en") == "b"
    assert kokoro_mod.lang_code("", "hi") == "h"


def test_provider_scratch_dir_is_removed(tmp_path):
    seen = []

    class Peek(ToneVoice):
        name = "peek"

        @cached(".wav")
        def synth(self, text, voice, lang="en"):
            seen.append(scratch_dir())
            return tone(scratch_dir() / "x.wav", 0.3)

    out = Peek().synth("hi", "v")
    assert out.is_file() and seen and not seen[0].exists()


@pytest.mark.skipif(not SayVoice.available(), reason="needs macOS say + ffmpeg")
def test_say_provider_real(tmp_path):
    res = voice_agent.run_voice(script(2), tmp_path / "film", SayVoice())
    assert res["provider"] == "say" and 1.0 < res["total_seconds"] < 10
    assert abs(ffprobe(tmp_path / "film/voice.wav") - res["total_seconds"]) < 0.05


def test_say_text_starting_with_dash(tmp_path):
    if not SayVoice.available():
        pytest.skip("needs say")
    assert SayVoice().synth("-v is not a flag", "af_heart").is_file()


# --- silence trim (fix r1: Kokoro pads ~0.3 s before and ~0.5 s after each line) ----

def padded_tone(path: Path, lead: float, body: float, tail: float, rate: int = 24000,
                floor: int = 20) -> Path:
    """lead s of near-silence (+-floor, ~-64 dBFS) + body s of 440 Hz tone + tail s of it."""
    def hiss(n):
        return [floor if i % 2 else -floor for i in range(n)]
    tone_pcm = [int(8000 * math.sin(2 * math.pi * 440 * i / rate)) for i in range(int(body * rate))]
    pcm = array("h", hiss(int(lead * rate)) + tone_pcm + hiss(int(tail * rate)))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


def test_to_line_wav_trims_engine_padding(tmp_path):
    src = padded_tone(tmp_path / "raw.wav", lead=0.30, body=1.0, tail=0.50)
    dest = tmp_path / "line.wav"
    voice_agent.to_line_wav(src, dest)
    measured = ffprobe(dest)
    # 1.0 s of tone + 30 ms kept each end (tone's first sample is 0, so <= 1 sample of slack)
    assert measured == pytest.approx(1.0 + 2 * voice_agent.TRIM_PAD_S, abs=0.002)
    with wave.open(str(dest)) as w:
        n = w.getnframes()
        data = array("h", w.readframes(n))
    assert measured == pytest.approx(n / 24000, abs=0.001)  # measured == trimmed file length
    pad = round(voice_agent.TRIM_PAD_S * 24000)
    assert max(abs(x) for x in data[:pad - 2]) <= 20 and max(abs(x) for x in data[-pad + 2:]) <= 20
    assert max(abs(x) for x in data[pad:-pad]) > 7000  # the tone itself is untouched
    untrimmed = tmp_path / "untrimmed.wav"
    voice_agent.to_line_wav(src, untrimmed, trim=False)
    assert ffprobe(untrimmed) == pytest.approx(1.8, abs=0.002)


def test_trim_keeps_quiet_speech_between_loud_parts():
    """Only the ends are cut: a quiet stretch inside the line stays."""
    loud = array("h", [5000, -5000] * 100)
    quiet = array("h", [0] * 24000)
    pcm = (array("h", [0] * 12000) + loud + quiet + loud + array("h", [0] * 12000)).tobytes()
    out = voice_agent.trim_silence(pcm)
    assert len(out) // 2 == 200 + 24000 + 200 + 2 * 720


def test_trim_all_silent_line_does_not_crash(tmp_path):
    assert voice_agent.trim_silence(b"") == b""
    silent = array("h", [3] * 4800).tobytes()
    assert voice_agent.trim_silence(silent) == silent
    src = padded_tone(tmp_path / "s.wav", lead=0.2, body=0.0, tail=0.2)
    dest = tmp_path / "s_line.wav"
    voice_agent.to_line_wav(src, dest)
    assert ffprobe(dest) == pytest.approx(0.4, abs=0.002)


def test_run_voice_timeline_uses_trimmed_lengths(tmp_path):
    class Padded(ToneVoice):
        name = "padded"

        @cached(".wav")
        def synth(self, text, voice, lang="en"):
            return padded_tone(scratch_dir() / "p.wav", 0.3, 1.0, 0.5)

    res = voice_agent.run_voice(script(3), tmp_path / "film", Padded())
    for e in res["timeline"]:
        assert e["seconds"] == pytest.approx(1.06, abs=0.002)
    assert res["total_seconds"] == pytest.approx(3 * 1.06 + 2 * 0.26, abs=0.003)


# ---------------------------------------------------------------- T-050 spoken numbers

class RecordingVoice(VoiceProvider):
    name = "recording"

    def __init__(self, out_dir):
        super().__init__(0.0)
        self.out_dir, self.texts = Path(out_dir), []

    def synth(self, text, voice, lang="en"):
        self.texts.append((text, lang))
        return tone(self.out_dir / f"r{len(self.texts)}.wav", 0.4)


@pytest.mark.parametrize("lang,text,heard", [
    ("hi", "आए पूरे 1,000 रुपये। और पहली बार, एक नोट।", "आए पूरे एक हज़ार रुपये। और पहली बार, एक नोट।"),
    ("hi", "₹1 हर सुबह, 2016 से।", "एक रुपया हर सुबह, दो हज़ार सोलह से।"),
    ("en", "He sent ₹50,000 in 2-5 days.", "He sent fifty thousand rupees in 2 to 5 days."),
    ("en", "Only 1% of people check the PNR.", "Only 1% of people check the PNR."),
])
def test_provider_gets_spoken_text_and_the_script_keeps_digits(tmp_path, lang, text, heard):
    from studio.render.captions import caption_events
    s = {"language": lang, "lines": [{"id": 1, "text": text, "beat": "meme", "scene_break": False}]}
    before = json.dumps(s, ensure_ascii=False, sort_keys=True)
    prov = RecordingVoice(tmp_path)
    res = voice_agent.run_voice(s, tmp_path / "film", prov)
    assert prov.texts == [(heard, lang)]
    assert json.dumps(s, ensure_ascii=False, sort_keys=True) == before          # script untouched
    # captions are built from the script line, so they still show the digits as written
    shown = " ".join(e["text"] for e in caption_events(s, res["timeline"]))
    assert shown.split() == text.split()
    assert "line_id" in res["timeline"][0] and "text" not in res["timeline"][0]

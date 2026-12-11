"""Voice agent (pipeline step 2): speak every script line, measure it, lay out the timeline.

run_voice(script, film_dir, provider=None) -> result dict
  1. synth each line at natural speed with the voice provider (cached by input hash);
     the provider gets speak_text.spoken(line text, language) (T-050: numbers, rupees and times
     as words the engine reads correctly); line["text"] itself is never changed, so captions,
     headlines and script.json keep their digits
  2. convert to 24 kHz mono 16-bit, trim the engine's leading/trailing silence
     (below -50 dBFS, 30 ms kept each end) -> <film_dir>/audio/line_<id>.wav;
     measure the trimmed file with ffprobe
  3. timeline: line 1 starts at 0; each next line starts after a 0.26 s gap
     (0.6 s when that line has scene_break); no line is ever squeezed
  4. concatenate lines + exact-length silences -> <film_dir>/voice.wav
     (built in samples, so voice.wav duration == last end)
  5. write <film_dir>/timeline.json = [{line_id, start, end, seconds, file}]
Result: {"error": None | "over_length", "total_seconds", "max_seconds", "provider",
         "voice", "voice_wav", "timeline_json", "timeline"}.
error == "over_length" when total > 65 s: the Writer cuts middle lines (never the
hook) and Voice runs again; files are still written so the dashboard can show them.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
import wave
from array import array
from pathlib import Path
from typing import Any

from studio.agents.speak_text import spoken
from studio.providers import get_voice_provider
from studio.providers.base import VoiceProvider

SAMPLE_RATE = 24000
GAP_S = 0.26
SCENE_BREAK_GAP_S = 0.6
MAX_SECONDS = 65.0
DEFAULT_VOICE = "af_heart"
TRIM_THRESHOLD_DB = -50.0  # engine padding (Kokoro ~0.3 s lead, ~0.5 s tail) sits below this
TRIM_PAD_S = 0.03


class VoiceError(RuntimeError):
    pass


def ffprobe_seconds(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True, timeout=60)
    if out.returncode != 0 or not out.stdout.strip():
        raise VoiceError(f"ffprobe failed on {path}: {out.stderr.strip()[:200]}")
    return float(out.stdout.strip())


def trim_silence(pcm: bytes, threshold_db: float = TRIM_THRESHOLD_DB,
                 pad_s: float = TRIM_PAD_S) -> bytes:
    """Cut leading/trailing samples quieter than threshold_db (dBFS, per sample), keeping
    pad_s of the original audio at each end. Only the ends are cut: everything from
    the first to the last sample at or above the threshold is kept untouched, so
    speech is never cut. All-silent (or empty) input is returned unchanged."""
    a = array("h")
    a.frombytes(pcm)
    if sys.byteorder == "big":
        a.byteswap()
    limit = 32768 * 10 ** (threshold_db / 20)
    first = next((i for i, x in enumerate(a) if abs(x) >= limit), None)
    if first is None:
        return pcm
    last = next(i for i in range(len(a) - 1, -1, -1) if abs(a[i]) >= limit)
    pad = round(pad_s * SAMPLE_RATE)
    lo, hi = max(0, first - pad), min(len(a), last + 1 + pad)
    return pcm[lo * 2:hi * 2]


def to_line_wav(src: Path, dest: Path, trim: bool = True) -> None:
    """Any audio -> 24 kHz mono s16 wav, then trim the engine's leading/trailing
    silence (see trim_silence). Dry: no normalising, no other filters."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-ar", str(SAMPLE_RATE),
                        "-ac", "1", "-c:a", "pcm_s16le", "-f", "wav", str(dest)],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise VoiceError(f"ffmpeg convert failed for {src}: {r.stderr.strip()[:200]}")
    if trim:
        data = trim_silence(_frames(dest))
        with wave.open(str(dest), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(SAMPLE_RATE)
            w.writeframes(data)


def _frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (1, 2, SAMPLE_RATE):
            raise VoiceError(f"{path}: expected 24 kHz mono 16-bit")
        return w.readframes(w.getnframes())


def build_timeline(lines: list[dict[str, Any]], sample_counts: list[int],
                   gap: float = GAP_S, break_gap: float = SCENE_BREAK_GAP_S) -> tuple[list[dict], list[int]]:
    """Return (timeline, gap_samples_before_each_line). Times in seconds, rounded to ms,
    derived from sample positions so they match voice.wav exactly."""
    timeline, gaps, pos = [], [], 0
    for i, (line, n) in enumerate(zip(lines, sample_counts)):
        g = 0 if i == 0 else round((break_gap if line.get("scene_break") else gap) * SAMPLE_RATE)
        pos += g
        start, pos = pos, pos + n
        gaps.append(g)
        timeline.append({"line_id": line["id"], "start": round(start / SAMPLE_RATE, 3),
                         "end": round(pos / SAMPLE_RATE, 3), "seconds": round(n / SAMPLE_RATE, 3)})
    return timeline, gaps


def run_voice(script: dict[str, Any], film_dir: Path, provider: VoiceProvider | None = None, *,
              voice: str = DEFAULT_VOICE, tier: str = "draft", film_id: str | None = None,
              max_seconds: float = MAX_SECONDS) -> dict[str, Any]:
    lines = script.get("lines") or []
    if not lines:
        raise VoiceError("script has no lines")
    provider = provider or get_voice_provider(tier=tier, film_id=film_id)
    lang = script.get("language", "en")
    film_dir = Path(film_dir)
    audio_dir = film_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.monotonic()
    pcm: list[bytes] = []
    files: list[str] = []
    for line in lines:
        raw = provider.synth(spoken(line["text"], lang), voice, lang)
        dest = audio_dir / f"line_{int(line['id']):02d}.wav"
        to_line_wav(Path(raw), dest)
        measured = ffprobe_seconds(dest)
        data = _frames(dest)
        if abs(measured - len(data) / 2 / SAMPLE_RATE) > 0.05:
            raise VoiceError(f"{dest}: ffprobe {measured:.3f}s disagrees with sample count")
        pcm.append(data)
        files.append(str(dest.relative_to(film_dir)))

    timeline, gaps = build_timeline(lines, [len(d) // 2 for d in pcm])
    for entry, f in zip(timeline, files):
        entry["file"] = f

    voice_wav = film_dir / "voice.wav"
    with wave.open(str(voice_wav), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        for g, data in zip(gaps, pcm):
            w.writeframes(b"\x00\x00" * g)
            w.writeframes(data)

    timeline_json = film_dir / "timeline.json"
    timeline_json.write_text(json.dumps(timeline, indent=1))
    total = timeline[-1]["end"]
    engine = getattr(provider, "primary", provider)  # FallbackVoice wraps the chosen engine
    cloned = bool(getattr(engine, "cloned_voice", False) and getattr(engine, "lines_made", 0))
    return {
        "error": "over_length" if total > max_seconds else None,
        "total_seconds": total,
        "max_seconds": max_seconds,
        "provider": provider.name,
        "voice": voice,
        "voice_wav": str(voice_wav),
        "timeline_json": str(timeline_json),
        "timeline": timeline,
        "wall_seconds": round(time.monotonic() - t0, 2),
        **({"cloned_voice": True, "label": getattr(engine, "film_label", None),
            "note": getattr(engine, "note", None)} if cloned else {}),
    }


if __name__ == "__main__":  # python -m studio.agents.voice script.json out_dir
    import sys
    res = run_voice(json.loads(Path(sys.argv[1]).read_text()), Path(sys.argv[2]))
    print(json.dumps({k: v for k, v in res.items() if k != "timeline"}, indent=1))

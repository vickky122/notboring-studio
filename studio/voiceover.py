"""Voice-over from a reel script, in the enrolled own voice (consent-gated, see providers/myvoice.py).

    python -m studio.voiceover script.txt --lang en --out jobs/vo_bank
    python -m studio.voiceover script.txt --lang hi --emotion lively

The script is the format the reels already use: one spoken line per text line, delivery tags in
square brackets ("[sarcastic]", "[whispers]"; a tag holds until the next tag on the same line) and
pauses as <break time="0.3s" />. Tags and breaks are never spoken.
Output (jobs/ is git-ignored): line_01.wav ..., voice.wav (all lines, GAP_S between them),
voice_loud.wav (-15.3 LUFS when ffmpeg is present) and timeline.json (start, end, text per line).
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import wave
from pathlib import Path

from studio.agents.speak_text import spoken_hi
from studio.providers import myvoice

GAP_S = 0.45          # between lines: room to breathe (was 0.26; sounded rushed, 14 Dec 2026)
JOIN_S = 0.15         # between two differently tagged parts of one line (was 0.08)
SENT_S = 0.30         # between two sentences of one part (was 0.14)
_SENT = re.compile(r'(?<=[।.?!…])["”’]?\s+(?=\S)')
LUFS = -15.3
_TOKEN = re.compile(r'(<break\s+time="([0-9.]+)s"\s*/>|\[[^\[\]]{1,24}\])')


_LEXICON = Path(__file__).with_name("hinglish_lexicon.json")
_ROMAN = re.compile(r"[A-Za-z]+(?:'[a-z]+)?")


def hindi_voice_text(text: str) -> tuple[str, list[str]]:
    """What the Hindi voice is given for a Hinglish line, and the English words it could not respell.

    The engine takes one language per sentence, so an English word left in Roman letters inside a Hindi line is
    read with Hindi sound rules and comes out wrong. Each English word is respelled in Devanagari from the word
    list, and digits become Hindi words. Captions are not touched: this is the voice's text only."""
    words = {k: v for k, v in json.loads(_LEXICON.read_text(encoding="utf-8")).items() if not k.startswith("_")}
    missing: list[str] = []

    def swap(m: re.Match) -> str:
        w = m.group(0).lower()
        if w not in words:
            missing.append(m.group(0))
            return m.group(0)
        return words[w]
    return spoken_hi(_ROMAN.sub(swap, text)), missing


def parts(line: str) -> list[tuple[str, object]]:
    """[("say", "[tag] text") | ("pause", seconds)] for one script line."""
    out: list[tuple[str, object]] = []
    tag, pos = "", 0
    for m in _TOKEN.finditer(line):
        text = line[pos:m.start()].strip()
        if text:
            out.append(("say", f"{tag} {text}".strip()))
        if m.group(2):
            out.append(("pause", float(m.group(2))))
        else:
            tag = m.group(1)
        pos = m.end()
    text = line[pos:].strip()
    if text:
        out.append(("say", f"{tag} {text}".strip()))
    return out


def sentences(say: str) -> list[str]:
    """One tagged part cut into sentences, each keeping the tag: short pieces are spoken more cleanly."""
    tag, text = myvoice.split_tag(say)
    cut, merged = [c.strip() for c in _SENT.split(text) if c.strip()], []
    for c in cut:                            # a 1-2 word piece ("बस इतना।") rides with its neighbour
        if merged and (len(c.split()) < 3 or len(merged[-1].split()) < 3):
            merged[-1] += " " + c
        else:
            merged.append(c)
    return [f"[{tag}] {c}" if tag else c for c in merged]


def _pcm(path: Path) -> tuple[bytes, int]:
    with wave.open(str(path), "rb") as w:
        return w.readframes(w.getnframes()), w.getframerate()


def _write(path: Path, pcm: bytes, rate: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("script", type=Path)
    ap.add_argument("--lang", default="en", choices=["en", "hi"])
    ap.add_argument("--emotion", default=None, choices=sorted(myvoice.EMOTION))
    ap.add_argument("--out", type=Path, default=None)
    a = ap.parse_args(argv)
    lines = [ln.strip() for ln in a.script.read_text(encoding="utf-8").splitlines() if ln.strip()]
    if not lines:
        print("the script has no lines", file=sys.stderr)
        return 2
    out = a.out or myvoice.REPO_ROOT / "jobs" / f"vo_{a.script.stem}"
    out.mkdir(parents=True, exist_ok=True)
    voice = myvoice.MyVoice()
    voice.emotion = a.emotion
    voice.preflight()                       # the consent gate: refuses here, before any line
    rate, whole, timeline, t = myvoice.SAMPLE_RATE, b"", [], 0.0
    silence = lambda s: b"\x00\x00" * int(s * rate)   # noqa: E731
    for i, line in enumerate(lines, 1):
        pcm, prev, cues = b"", None, []
        for kind, value in parts(line):
            if kind == "pause":
                pcm += silence(float(value))
            else:
                if prev == "say":
                    pcm += silence(JOIN_S)
                for n, sent in enumerate(sentences(str(value))):
                    if n:
                        pcm += silence(SENT_S)
                    say = sent
                    if a.lang == "hi":               # English words in Devanagari, digits as words (voice only)
                        tag, clean = myvoice.split_tag(sent)
                        clean, missing = hindi_voice_text(clean)
                        if missing:
                            print(f"not in studio/hinglish_lexicon.json: {sorted(set(missing))}", file=sys.stderr)
                            return 2
                        say = f"[{tag}] {clean}" if tag else clean
                    data, rate = _pcm(voice.synth(say, "", a.lang))
                    at = t + len(pcm) / 2 / rate
                    pcm += data
                    cues.append({"start": round(at, 2), "end": round(t + len(pcm) / 2 / rate, 2),
                                 "text": myvoice.split_tag(sent)[1]})
            prev = kind
        if not pcm:
            continue
        _write(out / f"line_{i:02d}.wav", pcm, rate)
        secs = len(pcm) / 2 / rate
        timeline.append({"line": i, "start": round(t, 2), "end": round(t + secs, 2),
                         "text": myvoice.split_tag(_TOKEN.sub(" ", line))[1], "cues": cues})
        whole += pcm + silence(GAP_S)
        t += secs + GAP_S
        print(f"line {i:02d}  {secs:5.1f} s  {timeline[-1]['text'][:60]}")
    _write(out / "voice.wav", whole, rate)
    (out / "timeline.json").write_text(json.dumps({"label": myvoice.LABEL, "lang": a.lang, "seconds": round(t, 2),
                                                   "lines": timeline}, ensure_ascii=False, indent=1))
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(out / "voice.wav"), "-af",
                        f"loudnorm=I={LUFS}:TP=-1.5:LRA=11", "-ar", "48000", str(out / "voice_loud.wav")],
                       check=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"voice_loud.wav not made ({type(e).__name__})", file=sys.stderr)
    print(f"{len(timeline)} lines, {t:.1f} s -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

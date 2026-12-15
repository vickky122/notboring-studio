"""Shorten long pauses in a voice-over to ElevenLabs-like pacing, and remap its timeline.

    .venv/bin/python samples/puzzle/tighten.py jobs/puzzle02/vo jobs/puzzle02/vo_tight [max_pause_s]

Measured (9 Dec 2026) on 8 published ElevenLabs reels: speech ~3.5 words/s, silence 16-20 % of the runtime.
The local Chatterbox voice speaks as fast but leaves 35-40 % silence (pauses at "...", commas, sentence joins).
Every silent run longer than max_pause (default 0.35 s) is cut down to max_pause; shorter gaps (like the
spoken "3... 2... 1..." countdown) are untouched. timeline.json cue and line times are remapped piecewise.
"""
import json
import sys
import wave
from pathlib import Path

import numpy as np

SRC, DST = Path(sys.argv[1]), Path(sys.argv[2])
MAXP = float(sys.argv[3]) if len(sys.argv) > 3 else 0.65   # was 0.35: it deleted the scripted pauses
WIN = 0.02                                  # analysis window, s
THRESH_DB = -38.0                           # below this RMS (dBFS) a window is silence


def main() -> None:
    with wave.open(str(SRC / "voice.wav")) as w:
        sr, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(axis=1)
    n = int(WIN * sr)
    frames = len(x) // n
    rms = np.sqrt((x[: frames * n].reshape(frames, n) ** 2).mean(axis=1) + 1e-12)
    silent = 20 * np.log10(rms) < THRESH_DB
    keep = np.ones(len(x), dtype=bool)
    cuts = []                                # (start_s, removed_s) in source time
    i = 0
    while i < frames:
        if not silent[i]:
            i += 1
            continue
        j = i
        while j < frames and silent[j]:
            j += 1
        dur = (j - i) * WIN
        if dur > MAXP:
            a = i * n + int(MAXP / 2 * sr)              # keep half the max pause on each side
            b = j * n - int(MAXP / 2 * sr)
            keep[a:b] = False
            cuts.append((a / sr, (b - a) / sr))
        i = j
    y = x[keep]

    def remap(t: float) -> float:
        shift = 0.0
        for a, d in cuts:
            if t >= a + d:
                shift += d
            elif t > a:
                shift += t - a
        return round(t - shift, 3)

    DST.mkdir(parents=True, exist_ok=True)
    with wave.open(str(DST / "voice.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
        w.writeframes((np.clip(y, -1, 1) * 32767).astype("<i2").tobytes())
    tl = json.loads((SRC / "timeline.json").read_text())
    for ln in tl["lines"]:
        ln["start"], ln["end"] = remap(ln["start"]), remap(ln["end"])
        for c in ln["cues"]:
            c["start"], c["end"] = remap(c["start"]), remap(c["end"])
    before, after = len(x) / sr, len(y) / sr
    tl["seconds"] = round(after, 2)
    tl["tightened"] = {"from": str(SRC), "max_pause_s": MAXP, "before_s": round(before, 1), "removed_s": round(before - after, 1)}
    (DST / "timeline.json").write_text(json.dumps(tl, ensure_ascii=False, indent=1))
    sil = (20 * np.log10(np.sqrt((y[: len(y) // n * n].reshape(-1, n) ** 2).mean(axis=1) + 1e-12)) < THRESH_DB).mean()
    print(f"{before:.1f} s -> {after:.1f} s ({len(cuts)} pauses shortened), silence now {sil * 100:.0f} %")


if __name__ == "__main__":
    main()

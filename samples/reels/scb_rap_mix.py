"""15-second talk-rap recap: the voiced lines (jobs/reel_scb/rap/line_NN.wav) laid one per bar over a synthesized beat.

    python samples/reels/scb_rap_mix.py        # writes jobs/reel_scb/rap/rap_mix.wav and rap_bars.json

Everything is synthesized here (numpy): no samples, no licensed loops. A line longer than its bar is sped up with
ffmpeg atempo (never more than MAX_SPEED), a shorter one starts on the downbeat and leaves the rest of the bar to the beat.
"""
import json
import subprocess
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
RAP = ROOT / "jobs" / "reel_scb" / "rap"
SR = 48000
BPM = 94
BEAT = 60 / BPM
BAR = 4 * BEAT
PICKUP = BEAT                  # one beat of drums before the first line
FIT = BAR - 0.1                # a line must end before the next downbeat
MAX_SPEED = 1.4
rng = np.random.default_rng(7)


def env(n, attack, decay):
    t = np.arange(n) / SR
    return np.minimum(1, t / max(attack, 1e-4)) * np.exp(-t / decay)


def kick():
    n = int(0.45 * SR); t = np.arange(n) / SR
    f = 45 + 95 * np.exp(-t / 0.045)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * env(n, 0.002, 0.16)


def snare():
    n = int(0.3 * SR); t = np.arange(n) / SR
    noise = rng.standard_normal(n); noise = np.convolve(noise, [1, -0.85], "same")      # bright noise
    return 0.55 * noise * env(n, 0.001, 0.07) + 0.5 * np.sin(2 * np.pi * 185 * t) * env(n, 0.001, 0.05)


def hat(open_=False):
    n = int((0.18 if open_ else 0.05) * SR)
    x = np.diff(rng.standard_normal(n + 1)); return 0.25 * x * env(n, 0.0005, 0.06 if open_ else 0.012)


def bass(freq, dur):
    n = int(dur * SR); t = np.arange(n) / SR
    x = np.sin(2 * np.pi * freq * t) + 0.25 * np.sin(2 * np.pi * 2 * freq * t)
    return 0.6 * x * env(n, 0.005, dur * 0.7)


def stab(freqs, dur=0.35):
    n = int(dur * SR); t = np.arange(n) / SR
    x = sum(np.sign(np.sin(2 * np.pi * f * t)) * 0.3 + np.sin(2 * np.pi * f * t) for f in freqs)
    return 0.07 * np.convolve(x, np.ones(24) / 24, "same") * env(n, 0.004, 0.12)


def read(path):
    with wave.open(str(path)) as w:
        rate = w.getframerate(); x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768
    if rate != SR:
        x = np.interp(np.arange(int(len(x) * SR / rate)) * rate / SR, np.arange(len(x)), x)
    return x


def fitted(src: Path, out: Path):
    """Trim the silence round a line, then speed it up only if it overruns its bar."""
    trim = "silenceremove=start_periods=1:start_threshold=-45dB,areverse,silenceremove=start_periods=1:start_threshold=-45dB,areverse"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af", trim, "-ar", str(SR), "-ac", "1", str(out)], check=True)
    d = len(read(out)) / SR
    k = min(MAX_SPEED, max(1.0, d / FIT))
    if k > 1.0:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-af", f"{trim},atempo={k:.3f}", "-ar", str(SR), "-ac", "1", str(out)], check=True)
    return read(out), k


def main():
    lines = sorted(RAP.glob("line_*.wav"))
    total = PICKUP + len(lines) * BAR + BEAT * 1.5
    beat, voice = np.zeros(int(total * SR) + SR), np.zeros(int(total * SR) + SR)

    def put(track, at, x, g=1.0):
        i = int(at * SR); track[i:i + len(x)] += g * x[: len(track) - i]

    roots = [55.0, 43.65, 65.41, 49.0]                                  # A1, F1, C2, G1: one per bar
    chords = [(220, 261.6, 329.6), (174.6, 220, 261.6), (261.6, 329.6, 392), (196, 246.9, 293.7)]
    put(beat, 0, snare(), 0.5); put(beat, BEAT * 0.5, snare(), 0.35)   # pickup fill
    bars = []
    for b in range(len(lines) + 1):                                     # one bar per line, plus a closing downbeat
        t0 = PICKUP + b * BAR
        if b == len(lines):
            put(beat, t0, kick()); put(beat, t0, stab(chords[0], 0.8), 1.2); put(beat, t0, bass(roots[0], 1.0)); break
        for q in range(4):
            tq = t0 + q * BEAT
            if q in (0, 2): put(beat, tq, kick())
            if q == 2 and b % 2: put(beat, tq + BEAT * 0.75, kick(), 0.6)
            if q in (1, 3): put(beat, tq, snare(), 0.8)
            for e in range(2): put(beat, tq + e * BEAT / 2, hat(q == 3 and e == 1), 0.9 if e == 0 else 0.6)
        put(beat, t0, bass(roots[b % 4], BAR * 0.45)); put(beat, t0 + 2.5 * BEAT, bass(roots[b % 4], BEAT * 0.9), 0.8)
        put(beat, t0, stab(chords[b % 4])); put(beat, t0 + 1.5 * BEAT, stab(chords[b % 4]), 0.7)
        x, k = fitted(lines[b], RAP / f"fit_{b + 1:02d}.wav")
        put(voice, t0 + 0.04, x)
        bars.append({"line": b + 1, "start": round(t0, 3), "end": round(t0 + 0.04 + len(x) / SR, 3), "speed": round(k, 3)})
    n = int(total * SR)
    beat, voice = beat[:n], voice[:n]
    voice /= max(1e-6, np.abs(voice).max())
    beat /= max(1e-6, np.abs(beat).max())
    duck = np.convolve(np.abs(voice) > 0.05, np.ones(int(0.08 * SR)) / int(0.08 * SR), "same")   # beat dips under the voice
    mix = voice * 0.9 + beat * (0.42 - 0.12 * np.clip(duck, 0, 1))
    mix = np.clip(mix / np.abs(mix).max() * 0.9, -1, 1)
    with wave.open(str(RAP / "rap_mix.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes((mix * 32767).astype("<i2").tobytes())
    (RAP / "rap_bars.json").write_text(json.dumps({"bpm": BPM, "bar": BAR, "seconds": round(total, 3), "bars": bars}, indent=1))
    for b in bars: print(b)
    print(f"rap_mix.wav {total:.1f} s at {BPM} BPM")


if __name__ == "__main__":
    main()

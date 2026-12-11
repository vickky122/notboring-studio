"""Beat-locked talk-rap from the cloned speaking voice.

    python samples/reels/rap_engine.py samples/reels/scb_rap_v2.json      # -> jobs/<out>/rap_mix.wav, lyrics.json

The speaking voice cannot rap by itself, so every short phrase ("chunk") is voiced on its own, trimmed, time-stretched
(pitch kept, ffmpeg atempo) to fill its slot on a 16th-note grid, and dropped exactly on that slot. Stressed words sit on
the kick/snare, rhyme words get a double, and the beat pumps under a sidechain from the kick.

Spec (JSON):
  {"out": "reel_scb/rap2", "bpm": 90, "swing": 0.12, "intro_bars": 1, "stop": [3], "outro_beats": 2,
   "bars": [[{"at": 0, "len": 4, "say": "[excited] फ़ेल क्लोज़्ड", "cap": "Fail closed", "dbl": false}, ...], ...]}
  at/len are in 16ths inside the bar (0..15); "stop" lists rap-bar indexes where the drums drop out (punchline space).
Everything here is synthesized (numpy): no samples, no licensed loops.
"""
import hashlib
import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
SR = 48000
rng = np.random.default_rng(11)
PY = str(ROOT / ".venv" / "bin" / "python")


# ------------------------------------------------------------------ io
def read(path: Path) -> np.ndarray:
    with wave.open(str(path)) as w:
        rate, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float) / 32768
    if ch > 1:
        x = x.reshape(-1, ch).mean(1)
    if rate != SR:
        x = np.interp(np.arange(int(len(x) * SR / rate)) * rate / SR, np.arange(len(x)), x)
    return x


def write(path: Path, x: np.ndarray) -> None:
    x = np.atleast_2d(x.T).T if x.ndim == 1 else x
    with wave.open(str(path), "wb") as w:
        w.setnchannels(x.shape[1] if x.ndim == 2 else 1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


# ------------------------------------------------------------------ drums and bass (all synthesized)
def env(n, attack, decay):
    t = np.arange(n) / SR
    return np.minimum(1, t / max(attack, 1e-4)) * np.exp(-t / decay)


def kick():
    n = int(0.5 * SR); t = np.arange(n) / SR
    f = 42 + 110 * np.exp(-t / 0.035)
    body = np.sin(2 * np.pi * np.cumsum(f) / SR) * env(n, 0.001, 0.2)
    click = rng.standard_normal(n) * env(n, 0.0002, 0.003) * 0.4
    return np.tanh(1.6 * (body + click))


def snare():
    n = int(0.32 * SR); t = np.arange(n) / SR
    noise = np.convolve(rng.standard_normal(n), [1, -0.9], "same")
    tone = np.sin(2 * np.pi * 190 * t) + 0.5 * np.sin(2 * np.pi * 330 * t)
    return np.tanh(1.4 * (0.6 * noise * env(n, 0.001, 0.09) + 0.45 * tone * env(n, 0.001, 0.045)))


def clap():
    n = int(0.3 * SR); x = np.zeros(n)
    for k, d in enumerate((0, 0.009, 0.019)):
        i = int(d * SR); m = n - i
        x[i:] += np.convolve(rng.standard_normal(m), [1, -0.95], "same") * env(m, 0.0005, 0.012 if k < 2 else 0.11)
    return 0.6 * x


def hat(open_=False):
    n = int((0.2 if open_ else 0.045) * SR)
    return 0.22 * np.diff(rng.standard_normal(n + 1)) * env(n, 0.0004, 0.07 if open_ else 0.01)


def sub(freq, dur):
    n = int(dur * SR); t = np.arange(n) / SR
    x = np.sin(2 * np.pi * freq * t) + 0.18 * np.sin(2 * np.pi * 2 * freq * t)
    return 0.75 * np.tanh(1.3 * x) * env(n, 0.004, max(0.15, dur * 0.8))


def keys(freqs, dur):
    n = int(dur * SR); t = np.arange(n) / SR
    x = sum(np.sin(2 * np.pi * f * t) * (1 + 0.3 * np.sin(2 * np.pi * 2 * f * t)) for f in freqs)
    return 0.08 * x * env(n, 0.01, dur * 0.6)


def crash():
    n = int(1.6 * SR)
    x = np.diff(rng.standard_normal(n + 1)) + 0.3 * rng.standard_normal(n)
    return 0.3 * x * env(n, 0.001, 0.5)


def riser(dur):
    n = int(dur * SR); t = np.arange(n) / SR
    x = np.convolve(rng.standard_normal(n), np.ones(6) / 6, "same") * (t / dur) ** 2
    return 0.18 * x


# ------------------------------------------------------------------ vocal chunks
def voice_chunks(spec: dict, job: Path) -> list[Path]:
    chunks = [c for bar in spec["bars"] for c in bar]
    text = "\n".join(c["say"] for c in chunks) + "\n"
    key = hashlib.sha1(text.encode()).hexdigest()[:12]
    vo = job / f"chunks_{key}"
    if not (vo / "timeline.json").exists():
        (job / f"chunks_{key}.txt").write_text(text, encoding="utf-8")
        r = subprocess.run([PY, "-m", "studio.voiceover", str(job / f"chunks_{key}.txt"), "--lang", "hi", "--out", str(vo)], cwd=ROOT)
        if r.returncode:
            sys.exit(r.returncode)
    return sorted(vo.glob("line_*.wav"))


def fit(src: Path, out: Path, target: float) -> tuple[np.ndarray, float]:
    trim = ("silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.01,areverse,"
            "silenceremove=start_periods=1:start_threshold=-42dB:start_silence=0.03,areverse")
    ff("-i", str(src), "-af", trim, "-ar", str(SR), "-ac", "1", str(out))
    d = len(read(out)) / SR
    k = d / target
    k = 1.0 if 0.92 <= k <= 1.0 else min(1.75, max(0.8, k))     # squeeze to the slot; stretch a little if short
    if k != 1.0:
        ff("-i", str(src), "-af", f"{trim},atempo={k:.4f}", "-ar", str(SR), "-ac", "1", str(out))
    x = read(out)
    fade = int(0.008 * SR); x[:fade] *= np.linspace(0, 1, fade); x[-fade:] *= np.linspace(1, 0, fade)
    return x, k


def chain(x: np.ndarray, job: Path) -> np.ndarray:
    """Rap vocal chain: high-pass, presence, hard compression, a little saturation."""
    write(job / "_v_in.wav", x / max(1e-6, np.abs(x).max()) * 0.8)
    ff("-i", str(job / "_v_in.wav"), "-af",
       "highpass=f=95,equalizer=f=3200:t=q:w=1.2:g=3.5,equalizer=f=250:t=q:w=1:g=-2.5,"
       "acompressor=threshold=-20dB:ratio=5:attack=4:release=70:makeup=6dB", "-ar", str(SR), "-ac", "1", str(job / "_v_out.wav"))
    y = read(job / "_v_out.wav")
    return np.tanh(1.5 * y) / np.tanh(1.5)


# ------------------------------------------------------------------ main
def main(spec_path: str) -> None:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    job = ROOT / "jobs" / spec["out"]; job.mkdir(parents=True, exist_ok=True)
    bpm, swing = spec["bpm"], spec.get("swing", 0.1)
    beat = 60 / bpm; s16 = beat / 4; bar_s = 4 * beat
    intro = spec.get("intro_bars", 1); nbars = len(spec["bars"]); stops = set(spec.get("stop", []))
    tails = set(spec.get("stop_tail", [])); crashes = set(spec.get("crash", []))
    total = (intro + nbars) * bar_s + spec.get("outro_beats", 2) * beat + 0.6
    n = int(total * SR)
    L = lambda: np.zeros(n + SR)                                      # noqa: E731
    drums, bass, music, vox, dbl = L(), L(), L(), L(), L()

    def put(tr, at, x, g=1.0):
        i = int(round(at * SR)); m = min(len(x), len(tr) - i)
        if m > 0: tr[i:i + m] += g * x[:m]

    def pos(bar, p):                                                  # 16th position -> seconds, with swing on the off 16ths
        return (intro + bar) * bar_s + p * s16 + (swing * s16 if int(round(p)) % 2 else 0)

    # beat: 1 intro bar (keys + hats + riser), then one bar per rap bar, then a closing hit
    roots = spec.get("roots", [55.0, 43.65, 49.0, 41.2])              # A1 F1 G1 E1
    chords = spec.get("chords", [(220, 261.6, 329.6), (174.6, 220, 261.6), (196, 246.9, 293.7), (164.8, 207.7, 246.9)])
    kick_times = []
    for b in range(-intro, nbars):
        t0 = pos(b, 0); r = roots[b % len(roots)]; ch = chords[b % len(chords)]
        put(music, t0, keys(ch, bar_s * 0.95)); put(music, t0 + 2 * beat, keys(ch, bar_s * 0.45), 0.6)
        if b < 0:                                                     # intro: hats + riser into bar 1
            for k in range(8): put(drums, pos(b, 2 * k), hat(), 0.5 + 0.06 * k)
            put(drums, t0, riser(bar_s), 1.0)
            continue
        if b in stops:                                                # beat-stop: only a muted hat pulse, so the line lands
            for k in range(4): put(drums, pos(b, 4 * k), hat(), 0.35)
            continue
        cut = 13 if b in tails else 16                                # stop_tail: drums stop after the bar's last snare
        if b in crashes: put(drums, t0, crash(), 0.9)
        for p in (0, 7, 10):                                          # kicks (16th positions)
            put(drums, pos(b, p), kick()); kick_times.append(pos(b, p))
        for p in (4, 12):                                             # snare + clap on 2 and 4
            put(drums, pos(b, p), snare(), 0.8); put(drums, pos(b, p), clap(), 0.5)
        for k in range(8):                                            # 8th hats with quiet ghost 16ths, open hat on 15
            if 2 * k < cut: put(drums, pos(b, 2 * k), hat(k == 7), 0.85 if k % 2 == 0 else 0.55)
            if 2 * k + 1 < cut: put(drums, pos(b, 2 * k + 1), hat(), 0.18)
        if b % 2 == 1 and cut == 16:                                  # 32nd hat roll in the last beat of every second bar
            for k in range(8): put(drums, pos(b, 12) + k * s16 / 2, hat(), 0.3 + 0.07 * k)
        put(bass, t0, sub(r, 1.7 * beat)); put(bass, pos(b, 7), sub(r, 0.7 * beat), 0.8)
        if cut == 16: put(bass, pos(b, 10), sub(r * (1.5 if b % 2 else 1), 1.4 * beat), 0.9)
    end = pos(nbars, 0)
    put(drums, end, kick()); put(drums, end, clap(), 0.6); put(bass, end, sub(roots[0], 2 * beat)); put(music, end, keys(chords[0], 2 * beat), 1.3)
    kick_times.append(end)

    # vocals on the grid
    files = voice_chunks(spec, job)
    flat = [(bi, c) for bi, bar in enumerate(spec["bars"]) for c in bar]
    assert len(files) == len(flat), f"{len(files)} voiced chunks for {len(flat)} in the spec"
    lyr = []
    for f, (bi, c) in zip(files, flat):
        target = c["len"] * s16 - 0.03
        x, k = fit(f, job / f"fit_{f.stem}.wav", target)
        at = pos(bi, c["at"]) - 0.012                                 # consonant a hair early so the vowel hits the beat
        put(vox, at, x)
        if c.get("dbl"):
            put(dbl, at + 0.018, x, 0.5)
        lyr.append({"t": round(at, 3), "end": round(at + len(x) / SR, 3), "text": c.get("cap", ""), "bar": bi, "dbl": bool(c.get("dbl")), "speed": round(k, 3)})

    vox = chain(vox[:n], job); dbl = dbl[:n] * 0.6
    # sidechain pump: bass + keys duck on each kick
    pump = np.ones(n)
    rel = np.exp(-np.arange(int(0.22 * SR)) / (0.07 * SR))
    for kt in kick_times:
        i = int(kt * SR); m = min(len(rel), n - i)
        if m > 0: pump[i:i + m] = np.minimum(pump[i:i + m], 1 - 0.6 * rel[:m])
    duck = np.convolve(np.abs(vox) > 0.04, np.ones(int(0.06 * SR)) / int(0.06 * SR), "same")
    beat_bus = (drums[:n] * 0.9 + (bass[:n] * 0.9 + music[:n]) * pump) * (1 - 0.18 * np.clip(duck, 0, 1))
    beat_bus /= max(1e-6, np.abs(beat_bus).max())
    slap = np.zeros(n); d = int(0.11 * SR); slap[d:] = vox[:-d] * 0.16
    left = vox * 0.95 + slap + dbl * 1.0 + beat_bus * 0.55
    right = vox * 0.95 + slap * 0.8 + np.roll(dbl, int(0.007 * SR)) * 0.8 + beat_bus * 0.55
    st = np.stack([left, right], 1)
    st = np.tanh(1.2 * st / np.abs(st).max()) * 0.95
    write(job / "rap_mix.wav", st)
    (job / "lyrics.json").write_text(json.dumps({"bpm": bpm, "bar": bar_s, "intro": intro * bar_s, "seconds": round(total, 3),
                                                 "bar_starts": [round(pos(b, 0), 3) for b in range(nbars + 1)], "lyrics": lyr},
                                                ensure_ascii=False, indent=1))
    sp = [l["speed"] for l in lyr]
    print(f"{job / 'rap_mix.wav'}: {total:.1f} s, {bpm} BPM, {len(lyr)} chunks, stretch {min(sp):.2f}-{max(sp):.2f}")


if __name__ == "__main__":
    main(sys.argv[1])

"""Synthesized sound effects for a puzzle episode (no samples, no licence exposure): jobs/<job>/sfx.wav.

    .venv/bin/python samples/puzzle/sfx.py jobs/puzzle01

Cues come from shots.json: whoosh on a change of set, egg crack / bounce on each drop, a tick on every
countdown digit, a ding + pop on the reveal stamp, blips on git-bisect steps and ladder rows.
"""
import json
import math
import sys
import wave
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reels"))
from scb_sfx import SR, beep, click, env, lowpass, rng, thud, whoosh  # noqa: E402


def tone(f, dur, decay=0.25, harm=(1, 0.4, 0.15)):
    n = int(dur * SR); t = np.arange(n) / SR
    return sum(a * np.sin(2 * np.pi * f * (k + 1) * t) for k, a in enumerate(harm)) * env(n, 0.003, decay) * 0.5


def crack(dur=0.35):
    n = int(dur * SR)
    x = rng.standard_normal(n) * env(n, 0.001, 0.03)
    x += lowpass(rng.standard_normal(n), 0.3) * env(n, 0.01, 0.12) * 0.6       # the wet splat after the shell
    x[: int(0.25 * SR)] += thud(120, 0.25, 0.2) * 0.5
    return x


def fall_time(floor):           # must match the tower set in kits/puzzle/_sets.html
    return 0.35 + 0.55 * math.sqrt(floor / 100)


def main(job: Path) -> None:
    shots = json.loads((job / "shots.json").read_text())["shots"]
    total = shots[-1]["start"] + shots[-1]["seconds"]
    track = np.zeros(int((total + 1) * SR))

    def put(at, x, gain=1.0):
        i = int(max(0, at) * SR); x = x[: len(track) - i]
        track[i:i + len(x)] += x * gain

    prev = None
    for s in shots:
        kp, at = s["kit_params"], s["start"]
        if prev and (kp["set"] != prev or kp.get("countdown")) and not s.get("card"):
            put(at - 0.16, whoosh(), 0.3)
        prev = kp["set"]
        for d in kp.get("drops", []):
            land = at + d["t"] + fall_time(d["floor"])
            put(at + d["t"], whoosh(0.3), 0.25)
            put(land, crack() if d["breaks"] else thud(180, 0.2, 0.1), 0.9 if d["breaks"] else 0.5)
        cd = kp.get("countdown")
        if cd:
            for k, m in enumerate(cd.get("marks") or range(cd.get("n", 3))):
                put(at + cd["t0"] + m, click(0.06), 1.0); put(at + cd["t0"] + m, tone(1400 if k < 2 else 1900, 0.12, 0.05), 0.5)
        for d in kp.get("draw", []):
            if d["op"] == "stamp":
                put(at + d["t0"], tone(880, 0.6, 0.3) + np.pad(tone(1320, 0.45, 0.3), (int(0.08 * SR), int(0.6 * SR)))[: int(0.6 * SR)], 0.8)
            elif d["op"] == "strike":
                put(at + d.get("t1", d["t0"] + 0.6), beep((300, 200), 0.25), 0.7)
            elif d["op"] == "commits":
                for k in range(1, 5):
                    put(at + d["t0"] + k * d.get("dt", 0.55), tone(600 + 120 * k, 0.08, 0.04), 0.5)
            elif d["op"] == "ladder" and d.get("dt"):
                for k in range(len(d["steps"])):
                    put(at + d["t0"] + k * d["dt"], tone(700 + 40 * k, 0.05, 0.03), 0.25)
            elif d["op"] == "rhyme":
                for k in range(len(d["lines"])):
                    put(at + d["t0"] + k * d.get("dt", 1.25), thud(70, 0.4, 0.3), 0.6)
        if s.get("card"):
            put(at + 0.05, thud(70, 0.45, 0.2), 0.6)
    track = np.clip(track / max(1.0, np.abs(track).max()) * 0.5, -1, 1)
    with wave.open(str(job / "sfx.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((track * 32767).astype("<i2").tobytes())
    print(f"sfx.wav {len(track) / SR:.1f} s")


if __name__ == "__main__":
    main(Path(sys.argv[1]))

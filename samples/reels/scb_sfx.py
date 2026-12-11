"""Synthesized sound effects for the reel (no samples, so no licence exposure): jobs/reel_scb/sfx.wav.

Cues come from jobs/reel_scb/shots.json: a soft whoosh on every change of place, plus a few hits tied to
what happens on screen (error beep, shutter slam, button press, lock, vault door).
"""
import json
import wave
from pathlib import Path

import numpy as np

JOB = Path(__file__).resolve().parents[2] / "jobs" / "reel_scb"
SR = 48000
rng = np.random.default_rng(7)


def env(n, a, d):
    t = np.arange(n) / SR
    return np.minimum(t / a, 1) * np.exp(-np.maximum(t - a, 0) / d)


def lowpass(x, k):
    y = np.empty_like(x); acc = 0.0
    for i, v in enumerate(x):
        acc += k * (v - acc); y[i] = acc
    return y


def whoosh(dur=0.42):
    n = int(dur * SR); t = np.arange(n) / SR
    x = lowpass(rng.standard_normal(n), 0.12) - lowpass(rng.standard_normal(n), 0.01)
    return x * np.sin(np.pi * t / dur) ** 2 * 0.5


def thud(f=58, dur=0.5, noise=0.5):
    n = int(dur * SR); t = np.arange(n) / SR
    return (np.sin(2 * np.pi * f * t * (1 + 0.6 * np.exp(-t * 30))) * env(n, 0.004, 0.12)
            + lowpass(rng.standard_normal(n), 0.2) * env(n, 0.002, 0.05) * noise)


def click(dur=0.09):
    n = int(dur * SR)
    return rng.standard_normal(n) * env(n, 0.001, 0.012) * 0.8 + thud(140, dur, 0)[:n] * 0.6


def beep(freqs=(620, 440), dur=0.16):
    out = []
    for f in freqs:
        n = int(dur * SR); t = np.arange(n) / SR
        out.append(np.sin(2 * np.pi * f * t) * env(n, 0.005, 0.07) * 0.5)
    return np.concatenate(out)


def powerdown(dur=0.7):
    n = int(dur * SR); t = np.arange(n) / SR
    return np.sin(2 * np.pi * np.cumsum(240 * np.exp(-t * 3.2)) / SR) * env(n, 0.01, 0.3) * 0.5


def main() -> None:
    shots = json.loads((JOB / "shots.json").read_text())["shots"]
    total = shots[-1]["start"] + shots[-1]["seconds"]
    track = np.zeros(int((total + 1) * SR))

    def put(at, x, gain=1.0):
        i = int(max(0, at) * SR); x = x[: len(track) - i]
        track[i:i + len(x)] += x * gain

    prev = None
    for s in shots:
        kp, at = s["kit_params"], s["start"]
        if prev and kp["set"] != prev and not s.get("card"):
            put(at - 0.16, whoosh(), 0.55)
        prev = kp["set"]
        if kp["set"] == "phone" and kp.get("mode") in ("unavailable", "login") and not kp.get("toff"):
            put(at + 0.2, beep())
        if "drop" in kp:
            put(at + kp["drop"][1] - 0.03, thud(), 1.0)
        if kp.get("pull") is not None:                     # the WiFi plug: click out, router powers down
            put(at + kp["pull"] + 0.1, click(), 1.0); put(at + kp["pull"] + 0.2, powerdown(), 0.5)
        if kp.get("hot") is not None and kp.get("view") == "hotspot":
            put(at + kp["hot"], beep(), 0.5)
        if kp.get("press") is not None:
            put(at + kp["press"], click(), 0.9); put(at + kp["press"] + 0.12, powerdown(), 0.6)
        if kp["set"] == "doors" and kp["view"] == "closed":
            put(at + 0.7, click(), 0.8)
        if kp["set"] == "vault" and "t1" in kp:
            put(at + kp["t1"], thud(46, 0.7, 0.3), 0.9)
        if kp.get("gate") == "closing":
            put(at + 1.5, thud(90, 0.35, 0.8), 0.7)
        if s.get("card"):
            put(at + 0.05, thud(70, 0.45, 0.2), 0.6)
    track = np.clip(track / max(1.0, np.abs(track).max()) * 0.5, -1, 1)
    with wave.open(str(JOB / "sfx.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR)
        w.writeframes((track * 32767).astype("<i2").tobytes())
    print(f"sfx.wav {len(track) / SR:.1f} s")


if __name__ == "__main__":
    main()

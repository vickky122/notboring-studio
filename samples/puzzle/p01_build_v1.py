"""Puzzle #01 (2 eggs, 100 floors): shot list cut to the measured voice -> jobs/puzzle01/shots.json.

    .venv/bin/python samples/puzzle/p01_build.py

Shot starts are on the FINAL clock (voice already sped up by SPEED), read off jobs/puzzle01/vo/timeline.json / SPEED.
Times inside kit_params (t0, drops[].t, marks, countdown) are seconds from the start of that shot.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "puzzle01"
SPEED = 1.08
TAIL = 0.4
CARD = 2.4
HEAD = "Puzzle [y:#01] 🥚"
LADDER = [14, 27, 39, 50, 60, 69, 77, 84, 90, 95, 99, 100]

# (start, set, view, params, headline, caption)
S = [
    (0.00, "room", "pov", {"smirk": True}, "Job maangi... 🥚🥚", "Job maangi...\n[y:do ande] pakda diye"),
    (2.76, "room", "board", {}, HEAD, "Sau floors, [y:do ande]"),
    (4.59, "tower", "iso", {"draw": [{"op": "eggs", "x": 690, "y": 560, "total": 2}]},
     "Kis floor tak [g:nahi phoot'ta]?", "Kis floor tak anda\n[g:nahi phoot'ta]?"),
    (6.94, "tower", "high", {"draw": [{"op": "meter", "t0": 0.2, "dur": 2.2, "y": 1150}]},
     "[r:Worst case] mein", "Minimum drops, [r:worst case]"),
    (9.94, "room", "pov", {"smirk": True}, "Tumhara [y:guess]? 🤔", "Tumhara guess kitna?"),
    (11.85, "tower", "mid", {"drops": [{"floor": 50, "t": 2.0, "breaks": True}],
                             "draw": [{"op": "strike", "t0": 0.15, "t1": 2.3, "text": "BINARY SEARCH", "y": 760, "size": 88}]},
     "Sab bolenge...", "Sab bolenge [b:binary search]...\n[r:galat.] Jawab aage."),
    (15.93, "tower", "iso", {"drops": [{"floor": 50, "t": 0.2, "breaks": True}], "climb": {"from": 1, "to": 49, "t0": 2.0, "dur": 2.4},
                             "draw": [{"op": "eggs", "x": 690, "y": 560, "total": 2, "broken": [0.9]},
                                      {"op": "counter", "t0": 2.0, "dur": 2.4, "from": 1, "to": 50, "x": 330, "y": 1250}]},
     "50 se giraya... [r:phoota] 💥", "Ab ek-ek floor chadho.\n[r:Fifty drops!]"),
    (20.50, "kitchen", "tray", {"empty": [0.2, 2.4]}, "Mummy ki tray 🥚", "Mummy ki tray mein\nbas [y:do ande]..."),
    (23.20, "kitchen", "mom", {"empty": [-2, -1], "angry": True}, "Ghar pe [r:interrogation] 😤", "Har phoota anda,\nghar pe [r:interrogation]"),
    (26.70, "tower", "iso", {"countdown": {"t0": 0.0, "n": 3, "marks": [0.14, 0.75, 1.24], "hold": 5.5,
                                           "text": "PAUSE · SOCHO · COMMENT", "sub": "Kitne drops? Number comment karo 👇"}},
     "Tumhara [y:jawab]?", ""),
    (32.20, "tower", "iso", {"marks": [[f, 1.2 + i * 0.25, "#42e08a"] for i, f in enumerate(LADDER[:3])],
                             "drops": [{"floor": 14, "t": 0.6, "breaks": False}],
                             "draw": [{"op": "stamp", "t0": 0.05, "text": "14", "x": 300, "y": 760, "size": 240, "color": "#42e08a"},
                                      {"op": "ladder", "t0": 1.2, "steps": LADDER, "dt": 0.25}]},
     "Answer: [g:14] ✅", "14 se shuru... bacha to [g:13 upar],\nphir [g:12 upar]"),
    (37.44, "tower", "iso", {"draw": [{"op": "bars", "t0": 0.6, "dt": 0.22}]},
     "Kyun [y:14]?", "Har drop ke baad [y:step chhota]:\nkahin bhi phoote, total 14"),
    (42.50, "room", "wide", {}, "[b:Engineers] roz yahi karte hain", "Engineers roz yahi karte hain"),
    (45.02, "tower", "split", {"draw": [{"op": "commits", "t0": 1.2, "dt": 0.45, "y": 1420}]},
     "1000 commits mein [r:bug] 🐛", "[b:Git bisect]: sirf ~10 tests"),
    (49.43, "room", "eggs", {"draw": [{"op": "panel", "y0": 940, "y1": 1300, "fill": "#0b1020c8"}, {"op": "rhyme", "t0": 0.1, "dt": 2.35, "y": 1080,
                                       "lines": ["Test sasta? Aadha kaato ✂️", "Failure mehnga? Seedhi baanto 🪜"]}]},
     "Yaad rakhna 📌", ""),
    (54.02, "room", "pov", {}, "[y:Bhejo] us dost ko 📤", "Jiska interview\n[y:next week] hai"),
    (57.63, "room", "board", {}, "Tumhara [y:pehla guess]? 👇", "Tumhara pehla guess kya tha?"),
]


def main() -> None:
    tl = json.loads((JOB / "vo" / "timeline.json").read_text())
    end = tl["seconds"] / SPEED + TAIL
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": round(start, 3),
                      "seconds": round(nxt - start, 3), "headline": head, "caption": cap,
                      "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "iso", "start": a, "seconds": CARD,
                  "headline": "2 ande · 100 floors\nAnswer: [g:14] ✅", "caption": "Puzzle [y:#02] Wednesday ko 🧪", "card": True,
                  "kit_params": {"set": "tower", "view": "iso", "marks": [[f, 0, "#42e08a"] for f in LADDER],
                                 "draw": [{"op": "ladder", "t0": 0, "steps": LADDER, "dt": 0.001}]}})
    out = {"film": {"title": "Puzzle #01: 2 eggs, 100 floors", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(a + CARD, 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")


if __name__ == "__main__":
    main()

"""Puzzle #02 (1000 juice bottles, 1 bad, 10 tasters): shot list cut to the measured voice -> jobs/puzzle02/shots.json.

    .venv/bin/python samples/puzzle/p02_build.py [voice folder] [speed]

Defaults: jobs/puzzle02/vo (local draft voice) at 1.04x. For the ElevenLabs take, align it first (one cue per sentence
in timeline.json, same sentence order as samples/puzzle/p02_script_elevenlabs.txt), then pass its folder and 1.0.
Times inside kit_params are seconds from the start of that shot.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "puzzle02"
VO = sys.argv[1] if len(sys.argv) > 1 else "vo"
SPEED = float(sys.argv[2]) if len(sys.argv) > 2 else 1.04
TAIL = 0.5
CARD = 2.6
TL = json.loads((JOB / VO / "timeline.json").read_text())
DIGITS = [round(d / SPEED, 3) for d in (0.148, 0.78, 1.197)]   # spoken "3", "2", "1" after line 6's third sentence starts (measured, raw voice)


def C(line: int, cue: int = 0) -> float:
    return round(TL["lines"][line - 1]["cues"][cue]["start"] / SPEED, 3)


SETS3 = [["T1", [4, 5, 6, 7]], ["T2", [2, 3, 6, 7]], ["T3", [1, 3, 5, 7]]]
HL = lambda t1, t2, t3: [{"t": t1, "set": [4, 5, 6, 7], "color": "#3db8ff"}, {"t": t2, "set": [2, 3, 6, 7], "color": "#42e08a"},  # noqa: E731
                         {"t": t3, "set": [1, 3, 5, 7], "color": "#c77dff"}]
SICK = {"t": 0.0, "pattern": [1, 1, 0]}
BOARD = ["🧃  1000 bottles", "😖  1 kharaab", "Min tasters = ?", "(sirf 1 round, 24 ghante)"]

# (start, set, view, params, headline, caption)
S = [
    # 1 hook: dive into the wall of 1000 bottles, one starts glowing red
    (0.0, "party", "dive", {"bad": C(1, 1), "tasters": False},
     "Interview ka sawaal 🧃", "Kal shaadi hai...\n[y:1000 juice bottles]"),
    (C(1, 2), "party", "wall", {"bad": -1, "tasters": False}, "1 kharaab hai... 😬", "Aur pata bhi nahi [r:kaun si]"),
    (C(1, 3), "party", "tasters", {"bad": -1}, "Kitne [y:tasters]? 🤔", "Kam se kam kitne tasters\nchahiye, use dhoondhne ke liye?"),
    # 2 the rules
    (C(2, 0), "party", "wall", {"bad": -1, "tasters": False,
                                "draw": [{"op": "stamp", "t0": 1.2, "text": "⏱ 24 GHANTE", "x": 540, "y": 760, "size": 110, "color": "#ff5a4d"}]},
     "Ek dikkat hai ⚠️", "Kharaab juice ka asar\n[r:24 ghante] baad dikhta hai"),
    (C(2, 1), "party", "tasters", {"bad": -1, "draw": [{"op": "stamp", "t0": 0.4, "text": "SIRF 1 ROUND", "x": 540, "y": 700, "size": 100}]},
     "Chakhane ka [r:ek hi mauka]", "Aur chakhane ka mauka,\nsirf [r:ek baar]"),
    # 3-5 the two easy mistakes
    (C(3, 0), "room", "pov", {"smirk": True}, "2 galtiyaan [r:bahut aasaan] 😬", "Dekho, tumne [y:kaun si] ki?"),
    (C(4, 0), "party", "wall", {"bad": -1, "tasters": False,
                                "draw": [{"op": "counter", "t0": 0.6, "dur": 2.2, "from": 1, "to": 1000, "x": 540, "y": 1150, "label": "TASTERS"}]},
     "Galti #1: har bottle pe 1 taster", "Matlab [r:1000 log]! 😂"),
    (C(5, 0), "party", "wide", {"bad": -1,
                                "draw": [{"op": "stamp", "t0": 0.4, "text": "½ → ½ → ½ ...", "x": 540, "y": 700, "size": 100, "color": "#3db8ff"},
                                         {"op": "counter", "t0": C(5, 1) - C(5, 0), "dur": 2.4, "from": 1, "to": 6, "x": 540, "y": 1150, "label": "DIN", "color": "#ffc21a"}]},
     "Galti #2: [y:aadha-aadha]", "Aadhi chakhao, phir aadhi...\nhar baar [r:24 ghante] ka intezaar"),
    (C(5, 3), "party", "wall", {"bad": -1, "tasters": False,
                                "draw": [{"op": "stamp", "t0": 0.05, "text": "SHAADI KAL HAI! 😱", "x": 540, "y": 800, "size": 96, "color": "#ff5a4d"}]},
     "Kai din lag jaayenge...", "Shaadi toh [r:kal] hai!"),
    # 6 twist + countdown (digits on the spoken 3 / 2 / 1)
    (C(6, 0), "room", "pov", {"smirk": True}, "Interviewer: [g:bahut kam] 😏", "Isse bahut kam tasters\nmein ho jaayega"),
    (C(6, 1), "party", "wall", {"bad": -1, "tasters": False,
                                "countdown": {"t0": 0.0, "n": 3, "marks": [round(C(6, 2) - C(6, 1) + d, 3) for d in DIGITS],
                                              "ring": round(C(7, 0) - C(6, 1), 3), "hold": round(C(7, 0) - C(6, 1), 3),
                                              "text": "PAUSE · SOCHO", "sub": "Kitne tasters? 🤔"}},
     "Kitne [y:tasters]? 🤔", ""),
    # 7 answer
    (C(7, 0), "party", "tasters", {"bad": -1, "draw": [{"op": "stamp", "t0": 0.05, "text": "10", "x": 540, "y": 720, "size": 300, "color": "#42e08a"}]},
     "Jawaab: sirf [g:10] ✅", "10 tasters, [y:1000 bottles]"),
    # 8-10 the 8-bottle demo
    (C(8, 0), "party", "eight", {"demo": True}, "Chhota version: [y:8 bottles]", "Number 0 se 7,\naur sirf [y:3 tasters]"),
    (C(8, 1), "party", "eight", {"demo": True}, "Har taster = [y:haan ya na]", "Kharaab bottle,\nmere hisse mein thi kya?"),
    (C(9, 0), "party", "eight", {"demo": True, "hl": HL(0, 99, 99)}, "Taster 1 chakhega 🔵", "Taster 1: [b:4, 5, 6, 7]"),
    (C(9, 1), "party", "eight", {"demo": True, "hl": HL(-1, 0, 99)}, "Taster 2 chakhega 🟢", "Taster 2: [g:2, 3, 6, 7]"),
    (C(9, 2), "party", "eight", {"demo": True, "hl": HL(-2, -1, 0)}, "Taster 3 chakhega 🟣", "Taster 3: [y:1, 3, 5, 7]\nSabne ek hi raat chakha"),
    (C(9, 4), "party", "wide", {"bad": -1, "draw": [{"op": "sets", "t0": 0.1, "dt": 0.2, "y": 640, "rows": SETS3, "mark": 6, "markT": 1.0}]},
     "Bottle [y:6] kahan hai? 🔍", "Bottle 6, kin-kin tasters\nke hisse mein hai?"),
    (C(10, 0), "party", "tasters", {"sick": {"t": 0.4, "pattern": [1, 1, 0]}}, "Agle din... 🤢🤢🙂", "Taster 1 aur 2 [r:beemar],\ntaster 3 [g:theek]"),
    (C(10, 1), "party", "wide", {"sick": SICK, "draw": [{"op": "sets", "t0": -1, "dt": 0, "y": 640, "rows": SETS3, "sick": [1, 1, 0], "sickT": 0,
                                                         "mark": 6, "markT": C(10, 2) - C(10, 1) - 0.4}]},
     "Dono mein, teesre mein [r:nahi]?", "Kaun si bottle pehle dono mein thi,\npar teesre mein nahi?"),
    (C(10, 2), "party", "eight", {"demo": True, "sick": SICK, "win": {"t": 0.0, "n": 6}}, "Sirf [r:6]! 🎯", "Beemar aur theek ka pattern hi,\n[y:bottle ka number] hai"),
    # 11-12 scale up
    (C(11, 0), "party", "wall", {"bad": -1, "tasters": False,
                                 "draw": [{"op": "stamp", "t0": 0.1, "text": "8 → 1000 ?", "x": 540, "y": 760, "size": 130}]},
     "8 se [y:1000] kaise? 🤔", "Par 8 se 1000 tak kaise?"),
    (C(11, 1), "party", "wide", {"bad": -1, "draw": [{"op": "double", "t0": 0.3, "dt": 0.6, "y": 520}]},
     "Har taster: [y:double] ✖️2", "Har naya taster,\nbottles ki ginti [y:dugni] karta hai"),
    (C(11, 2), "party", "wide", {"bad": -1, "draw": [{"op": "double", "t0": -9, "dt": 0, "y": 520},
                                                     {"op": "stamp", "t0": 0.1, "text": "1024 ✅", "x": 760, "y": 1230, "size": 90, "color": "#42e08a"}]},
     "10 tasters = [g:1024] ✅", "Aur 10 tasters se,\npoori [g:1024]!"),
    (C(12, 0), "party", "wide", {"bad": -1, "draw": [{"op": "double", "t0": -9, "dt": 0, "y": 520, "warn": True},
                                                     {"op": "stamp", "t0": C(12, 2) - C(12, 0), "text": "512 < 1000 ❌", "x": 640, "y": 1230, "size": 80, "color": "#ff5a4d"}]},
     "[r:9] kyun nahi? 🤔", "9 tasters se sirf [r:512] bottles.\n1000 tak pahunchte hi nahi"),
    # 13-15 real world
    (C(13, 0), "room", "wide", {}, "Ye sirf [b:puzzle] nahi hai", "Ye sirf puzzle nahi hai..."),
    (C(13, 1), "party", "wide", {"nowall": True, "tasters": False, "draw": [{"op": "tubes", "t0": 2.5, "t1": 99, "y": 860, "title": "1943 · ROBERT DORFMAN"}]},
     "1943: [b:Robert Dorfman] 💡", "Army bharti ke blood tests mehnge...\ntoh [y:samples mix karke] test karo"),
    (C(13, 2), "party", "wide", {"nowall": True, "tasters": False, "draw": [{"op": "tubes", "t0": -2, "t1": 0.2, "y": 860}]},
     "Mix theek? [g:Sab pass] ✅", "Mix theek aaya, toh [g:sab pass]"),
    (C(13, 3), "party", "wide", {"nowall": True, "tasters": False, "draw": [{"op": "tubes", "t0": -2, "t1": 0.2, "y": 860, "bad": 5}]},
     "Gadbad? Tabhi [r:alag-alag] 🔍", "Gadbad aayi, tabhi us group ko\n[r:alag-alag] jaancho"),
    (C(14, 0), "room", "wide", {"draw": [{"op": "batch", "t0": 1.0, "y": 1350}]}, "[b:Software] wale pehchaanenge 💻", "100 commits ka [y:ek build]"),
    (C(14, 1), "room", "wide", {"draw": [{"op": "batch", "t0": -2, "y": 1350}]}, "Green? [g:Sab ship] 🚀", "Green aaya, toh [g:sab ship]"),
    (C(14, 2), "room", "wide", {"draw": [{"op": "batch", "t0": -2, "y": 1350, "red": True}]}, "Red? Tabhi [r:bisect] 🔍", "Red aaya, tabhi [r:bisect] karo"),
    (C(14, 3), "party", "wide", {"nowall": True, "tasters": False, "draw": [{"op": "tubes", "t0": 0.2, "t1": 99, "y": 860, "title": "COVID LABS · POOLING"}]},
     "Covid mein bhi 🧪", "Labs ne samples mix karke\n[g:tests bachaaye]"),
    (C(15, 0), "party", "tasters", {"sick": SICK, "draw": [{"op": "stamp", "t0": 0.3, "text": "10 CHECKS · EK SAATH ⚡", "x": 540, "y": 700, "size": 72}]},
     "Hamari trick [y:aur tez] ⚡", "10 checks, [y:ek saath]..."),
    (C(15, 1), "party", "wide", {"sick": SICK, "draw": [{"op": "sets", "t0": -1, "dt": 0, "y": 640, "rows": SETS3, "sick": [1, 1, 0], "sickT": 0, "mark": 6, "markT": 0},
                                                        {"op": "stamp", "t0": 0.4, "text": "PATTERN = ID 🆔", "x": 540, "y": 1230, "size": 80, "color": "#42e08a"}]},
     "Pass-fail = [y:ID] 🆔", "Pass-fail pattern hi,\nkharaab wale ka [y:ID] hai"),
    # 16-17 comment bait + share
    (C(16, 0), "party", "wall", {"bad": -1, "tasters": False,
                                 "draw": [{"op": "stamp", "t0": 0.1, "text": "2 KHARAAB? 🤯", "x": 540, "y": 760, "size": 120, "color": "#ff5a4d"}]},
     "Agar [r:2 bottles] kharaab?", "Tab ye trick [r:phans] jaati hai...\nkyun?"),
    (C(16, 2), "room", "board", {}, "Tum kaise [y:fix] karte? 🤔", "Kyun phans jaati hai?"),
    (C(17, 0), "room", "pov", {}, "Kal: [y:naya puzzle] 🧩", "Apna tareeka samjhao 🤔"),
]


def main() -> None:
    end = TL["seconds"] / SPEED + TAIL
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        if set_ == "room":
            params = {"board": BOARD, "noeggs": True, **params}
        nxt = S[i + 1][0] if i + 1 < len(S) else end
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": round(start, 3),
                      "seconds": round(nxt - start, 3), "headline": head, "caption": cap,
                      "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "wall", "start": a, "seconds": CARD,
                  "headline": "1000 bottles · 1 kharaab\nAnswer: [g:10 tasters] ✅", "caption": "Agla puzzle [y:kal] 🧪", "card": True,
                  "kit_params": {"set": "party", "view": "wall", "bad": -1, "tasters": False}})
    out = {"film": {"title": "Puzzle #02: 1000 bottles, 1 bad", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(a + CARD, 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")


if __name__ == "__main__":
    main()

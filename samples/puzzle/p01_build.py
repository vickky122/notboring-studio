"""Puzzle #01 (2 eggs, 100 floors), script v5: shot list cut to the measured voice -> jobs/puzzle01/shots.json.

    .venv/bin/python samples/puzzle/p01_build.py

Shots start on spoken sentences: C(line, cue) reads jobs/puzzle01/vo4/timeline.json and converts to the final
clock (voice sped up by SPEED). Times inside kit_params are seconds from the start of that shot.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "puzzle01"
VO = sys.argv[1] if len(sys.argv) > 1 else "vo6_t"          # v6: natural voice, emotions + pauses (15 Dec 2026)
SPEED = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
TAIL = 0.5
CARD = 2.6
LADDER = [14, 27, 39, 50, 60, 69, 77, 84, 90, 95, 99, 100]
TL = json.loads((JOB / VO / "timeline.json").read_text())


def C(line: int, cue: int = 0) -> float:
    return round(TL["lines"][line - 1]["cues"][cue]["start"] / SPEED, 3)


def F(floor: int) -> float:          # fall time of a drop in the tower set (kits/puzzle/_sets.html)
    return 0.35 + 0.55 * (floor / 100) ** 0.5


def EGGS(broken=None):
    return {"op": "eggs", "x": 700, "y": 560, "total": 2, **({"broken": broken} if broken else {})}


HOOK = "100 floors. [y:Sirf 2 ande] 🥚"
# v6 speaks the countdown as separate cues: line 6 = [twist, "bolo kitne drops?", "teen…", "do…", "ek…", "video pause karo…"]
CD0 = round(C(6, 2) - C(6, 1), 3)
CDM = [0.0, round(C(6, 3) - C(6, 2), 3), round(C(6, 4) - C(6, 2), 3)]

# (start, set, view, params, headline, caption)
S = [
    # 1 hook: the camera rides down the tower with a falling egg
    (0.0, "tower", "fall", {"drops": [{"floor": 100, "t": 0.15, "breaks": True, "lin": True, "dur": 2.05}],
                            "draw": [{"op": "stamp", "t0": 0.25, "text": "100 FLOORS", "x": 540, "y": 560, "size": 120, "color": "#fff"},
                                     {"op": "stamp", "t0": 0.85, "text": "2 EGGS 🥚🥚", "x": 540, "y": 690, "size": 100, "rot": 3},
                                     {"op": "counter", "t0": 0.15, "dur": 2.05, "from": 100, "to": 1, "x": 300, "y": 1250, "label": "FLOOR", "color": "#ffc21a"}]},
     HOOK, "[y:Hundred floors] ki building,\naur haath mein sirf [y:do ande]"),
    (C(1, 1), "room", "pov", {"smirk": True}, "Interviewer: '[y:chhota sa sawaal]' 😏", "Interviewer bola: bas ek\n[y:chhota sa] sawaal hai"),
    # 2 the rule
    (C(2, 0), "tower", "iso", {"marks": [[37, 0.1, "#ffc21a"]], "drops": [{"floor": 45, "t": C(2, 1) - C(2, 0) + 0.6, "breaks": True}],
                               "draw": [{"op": "stamp", "t0": 0.2, "text": "?", "x": 300, "y": 1050, "size": 200, "rot": 0}, EGGS()]},
     "Ek [y:khaas floor] hai", "Uske upar se giraao,\ntoh anda [r:phoot'ta] hai..."),
    (C(2, 2), "tower", "low", {"drops": [{"floor": 25, "t": 0.2, "breaks": False}],
                               "draw": [{"op": "meter", "t0": C(2, 3) - C(2, 2) + 0.2, "dur": 2.6, "y": 1180, "label": "KITNE DROPS?"}]},
     "Neeche se [g:nahi] ✅", "Sabse buri kismat mein bhi,\nkam se kam [y:kitne drops]?"),
    # 3 most people fail
    (C(3, 0), "room", "pov", {"smirk": True}, "Zyaadatar log yahin [r:phaste] hain", "Pehle hi drop par galti...\n[r:maine bhi ki]"),
    # 4 my mistake: binary search
    (C(4, 0), "room", "eggs", {}, "Maine socha, [g:easy] hai 😎", "Maine socha, easy hai"),
    (C(4, 1), "tower", "mid", {"drops": [{"floor": 50, "t": C(4, 2) - C(4, 1) - F(50) + 0.1, "breaks": True}],
                               "draw": [{"op": "stamp", "t0": 0.3, "text": "AADHA = 50", "x": 330, "y": 700, "size": 90, "color": "#3db8ff"},
                                        EGGS([C(4, 2) - C(4, 1) + 0.15])]},
     "Seedha [y:50] se 💥", "Seedha aadhe pe, fifty se...\naur anda [r:phoot gaya]"),
    # 5 one egg left: linear
    (C(5, 0), "tower", "low", {"climb": {"from": 1, "to": 18, "t0": C(5, 1) - C(5, 0), "dur": 3.0}, "draw": [EGGS([-1])]},
     "Ab sirf [r:1 anda] 😬", "Toh pehle floor se,\n[y:ek-ek karke] upar"),
    (C(5, 2), "tower", "iso", {"climb": {"from": 18, "to": 49, "t0": 0, "dur": 2.4},
                               "draw": [{"op": "counter", "t0": 0, "dur": 2.4, "from": 18, "to": 50, "x": 330, "y": 1150}]},
     "Kul [r:50 drops]! 😩", "Kismat kharaab ho,\ntoh kul [r:pachaas drops]!"),
    # 6 twist + countdown (digits on the spoken teen / do / ek)
    (C(6, 0), "room", "pov", {"smirk": True}, "Interviewer: [g:isse bahut kam] 😏", "Pachaas nahi,\nisse [g:bahut kam]"),
    (C(6, 1), "tower", "iso", {"countdown": {"t0": CD0, "n": 3, "marks": CDM, "hold": round(C(7, 0) - C(6, 1) - CD0, 3),
                                             "text": "PAUSE · SOCHO", "sub": "Kitne drops? Tumhara plan? 🤔"}},
     "Bolo, [y:kitne drops]? 🤔", "Bolo, kitne drops?"),
    # 7 answer + plan
    (C(7, 0), "tower", "iso", {"draw": [{"op": "stamp", "t0": 0.05, "text": "14", "x": 300, "y": 800, "size": 260, "color": "#42e08a"}]},
     "Jawaab: [g:14] ✅", "Plan suno: pehla anda\n[y:floors skip] karta hai"),
    (C(7, 2), "tower", "iso", {"marks": [[14, 0.1, "#42e08a"], [27, 1.2, "#42e08a"], [39, 2.2, "#42e08a"]],
                               "drops": [{"floor": 14, "t": 0.05, "breaks": False}, {"floor": 27, "t": 1.0, "breaks": False}],
                               "draw": [{"op": "ladder", "t0": 0.2, "steps": LADDER, "dt": 0.22}]},
     "14 → 27 → ... ⬆️", "Chaudah, phir sattaais,\naur aise hi upar"),
    (C(7, 3), "tower", "low", {"marks": [[14, 0, "#ff5a4d"]], "climb": {"from": 1, "to": 13, "t0": 0.8, "dur": 3.4}, "draw": [EGGS([-1])]},
     "Phoota? [y:2nd anda] neeche se", "Jahan phoota, wahan doosra anda,\nneeche ke floors [y:ek-ek karke]"),
    # 8 example: breaks at 14
    (C(8, 0), "tower", "low", {"drops": [{"floor": 14, "t": 0.0, "breaks": True}], "climb": {"from": 1, "to": 13, "t0": C(8, 1) - C(8, 0), "dur": 2.4},
                               "draw": [{"op": "counter", "t0": C(8, 1) - C(8, 0), "dur": 2.4, "from": 1, "to": 14, "x": 330, "y": 1150, "color": "#42e08a"}]},
     "14 pe phoota? 💥", "Doosra anda: 1 se 13.\n13 drops + pehla = [g:14]"),
    # 9 example: breaks at 27
    (C(9, 0), "tower", "mid", {"marks": [[14, 0, "#42e08a"]], "drops": [{"floor": 14, "t": 0.2, "breaks": False}, {"floor": 27, "t": 2.4, "breaks": True}]},
     "Nahi phoota? [g:13 upar] → 27", "14 pe bacha... 27 pe [r:phoota]"),
    (C(9, 1), "tower", "low", {"marks": [[14, 0, "#42e08a"], [27, 0, "#ff5a4d"]], "climb": {"from": 15, "to": 26, "t0": 0.2, "dur": 2.4},
                               "draw": [{"op": "counter", "t0": 0.2, "dur": 2.4, "from": 2, "to": 14, "x": 330, "y": 1150, "color": "#42e08a"}]},
     "Phir bhi [g:14] ✅", "15 se 26: 12 drops.\n2 pehle ke milaakar: [g:14]"),
    # 10 why the jump shrinks
    (C(10, 0), "tower", "iso", {"marks": [[f, 0.2 + i * 0.25, "#42e08a"] for i, f in enumerate(LADDER)],
                                "draw": [{"op": "ladder", "t0": 0.2, "steps": LADDER, "dt": 0.25}]},
     "Har drop: [y:jump −1]", "Har drop ke baad,\njump [y:ek floor chhota]"),
    (C(10, 1), "room", "board", {}, "Kyun? 🤔", "Kyunki ek drop toh\n[r:kharch] ho gaya"),
    (C(10, 2), "tower", "iso", {"marks": [[f, 0, "#42e08a"] for f in LADDER],
                                "draw": [{"op": "stamp", "t0": 0.15, "text": "MAX 14 ✅", "x": 540, "y": 800, "size": 130, "color": "#42e08a"}]},
     "Kahin bhi phoote: [g:max 14]", "Isliye chaudah se\nupar [g:kabhi nahi]"),
    # 11 why not 13
    (C(11, 0), "tower", "iso", {"draw": [{"op": "bars", "n": 13, "t0": C(11, 1) - C(11, 0), "dt": 0.2}]},
     "[r:13] kyun nahi? 🤔", "13 + 12 + 11 + ...\nsirf [r:ninety one] floors"),
    (C(11, 3), "tower", "iso", {"draw": [{"op": "bars", "n": 14, "t0": 0.0, "dt": 0.07}]},
     "14 se [g:105] ✅", "Hundred tak pahunchte hi nahi"),
    # 12 the rule (v5: the git-bisect tail was cut; halving is the opposite of the egg strategy)
    (C(12, 0), "room", "eggs", {"draw": [{"op": "panel", "y0": 940, "y1": 1300, "fill": "#0b1020c8"},
                                         {"op": "rhyme", "t0": 0.2, "dt": round(C(12, 1) - C(12, 0), 3), "y": 1080,
                                          "lines": ["Test sasta? Aadha kaato ✂️", "Galti mehngi? Jumps ghatao 🪜"]}]},
     "Rule yaad rakho 📌", ""),
    # 13 the viewer's own answer
    (C(13, 0), "room", "pov", {}, "Tumhara [y:pehla jawaab]? 🤔", "Tumhara pehla jawaab kya tha...\naur [y:kyun]?"),
]


def main() -> None:
    end = TL["seconds"] / SPEED + TAIL
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": round(start, 3),
                      "seconds": round(nxt - start, 3), "headline": head, "caption": cap,
                      "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "iso", "start": a, "seconds": CARD,
                  "headline": "2 ande · 100 floors\nAnswer: [g:14] ✅", "caption": "Agla puzzle [y:kal] 🧪", "card": True,
                  "kit_params": {"set": "tower", "view": "iso", "marks": [[f, 0, "#42e08a"] for f in LADDER],
                                 "draw": [{"op": "ladder", "t0": 0, "steps": LADDER, "dt": 0.001}]}})
    out = {"film": {"title": "Puzzle #01: 2 eggs, 100 floors", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(a + CARD, 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")


if __name__ == "__main__":
    main()

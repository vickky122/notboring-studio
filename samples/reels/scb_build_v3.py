"""Shot list for the Standard Chartered reel (script v3): cut to the measured voice (jobs/reel_scb/vo3/timeline.json).

    python samples/reels/scb_build.py            # writes jobs/reel_scb/shots.json

Every shot starts on a spoken sentence (or a hand-picked point inside a long one). Times below are in the
voice's own clock; SPEED is the tempo applied to the voice in the final mix, so shots are divided by it.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "reel_scb"
SPEED = 1.08
VO = "vo3"          # the voice folder the cut follows
TAIL = 0.4
CARD = 2.6          # silent punchline card after the CTA (production-notes: "plus the silent punchline card")

# (start, set, view, params, headline, caption) on the vo3 voice clock (jobs/reel_scb/vo3/timeline.json)
S = [
    (0.00, "home", "wide", {}, "Mummy vs [r:WiFi] 😭", "Exam se pehle mummy ne kabhi\n[r:WiFi ka plug] kheencha hai?"),
    (2.60, "home", "socket", {"pull": 0.45, "hand": True}, "Mummy vs [r:WiFi] 😭", "Ek [y:bank] ne bhi yahi kiya..."),
    (6.16, "phone", "hero", {"mode": "login"}, "Ek bank, [r:6 desh] 🔒", "...chhah deshon mein"),
    (8.60, "phone", "side", {"mode": "login", "toff": 2.4}, "Tum bank hote to? 🤔", "Shak pe app [r:band] karte\nya [g:chaalu]?"),
    (11.68, "shutter", "wide", {"down": 1}, "Lagega bank [r:haar gaya]...", "Lagega bank haar gaya"),
    (13.82, "ops", "front", {"mode": "title", "t0": 9}, "Par [y:system design] mein...", "...yahi [g:sahi chaal] hai.\nKyun? Aage."),
    (17.60, "globe", "wide", {"times": [0.1, 0.7, 1.3, 1.9, 2.5, 3.1]}, "[b:Standard Chartered]", "[y:5 December] se\nIndia + 5 aur desh"),
    (21.50, "globe", "clock", {"times": [-9] * 6, "clock": True}, "[r:24 ghante] se zyada", "Internet + mobile banking [r:band]"),
    (25.48, "ops", "front", {"mode": "statement", "t0": 0.6, "t1": 1.8, "t2": 3.0}, "Bank ka [y:official] jawab", "\"additional [b:cybersecurity] controls\""),
    (29.54, "vault", "door", {"closed": 1, "thief": True}, "[b:Bloomberg] ke sources", "Pehle [r:cyberattack] ki koshishein"),
    (33.80, "ops", "right", {"mode": "news", "q": True}, "Koi andar [r:ghusa]?", "[y:Saaf nahi.]"),
    (36.50, "home", "router", {}, "Shak ho? [y:Do raaste]", "Shak ho, to do raaste"),
    (38.76, "home", "laptop", {}, "[g:FAIL OPEN]", "WiFi [g:chaalu], padhai chalti rahe"),
    (42.78, "home", "socket", {"pull": 0.5, "hand": True}, "[r:FAIL CLOSED]", "Plug [r:kheencho]"),
    (45.20, "kill", "wide", {"press": 0.9, "noplate": True}, "Bank ne [r:plug kheencha]", "Bank ne plug kheencha"),
    (47.22, "home", "laptop", {"out": True}, "To [y:paisa]?", "WiFi kata..."),
    (50.28, "home", "hotspot", {"out": True, "hot": 0.35}, "Papa ka [g:hotspot] 📶", "Dheema, par [g:chalta] hai"),
    (54.54, "branch", "wide", {}, "[g:Branch] khuli thi", "Branch · call centre · phone banking\n[g:chaalu]"),
    (57.60, "branch", "phone", {}, "Ise kehte hain [b:FALLBACK]", "Yahi [b:fallback]"),
    (59.96, "kill", "button", {"flip": 0.4, "press": 1.7}, "[r:KILL SWITCH]", "Ek button, poora [r:channel band]"),
    (63.48, "kill", "top", {"allOff": True}, "Bank ne [y:nahi bataya]", "Uske paas hai ya nahi..."),
    (66.30, "kill", "plate", {"allOff": True}, "Pehle se [y:bana] hota hai", "...par engineering mein\nye [y:pehle se] banta hai"),
    (68.90, "home", "socket", {"out": True}, "[y:Twist] 🔄", "Band karna aasaan...\n[r:kholna nahi]"),
    (71.70, "ops", "front", {"mode": "ret", "second": 3.0, "dur": 5.0}, "Sab ek saath [r:nahi]", "Pehle [g:mobile app] lauta"),
    (74.50, "ops", "tight", {"mode": "ret", "second": 3.0, "dur": 5.0, "toff": 2.6}, "Sab ek saath [r:nahi]", "India mein internet banking\n[r:7 December] ko bhi band"),
    (76.52, "ops", "right", {"mode": "quote"}, "Bank ke shabd", "[y:\"paced and coordinated\"]"),
    (79.68, "doors", "open", {"lock": 0}, "Thoda kholo, dekho...", "...[g:phir aur]"),
    (82.54, "ops", "front", {"mode": "rules", "t1": 0.9, "t2": 3.2}, "[b:Engineers] ke liye", "Login + payment: [r:fail closed]"),
    (85.00, "ops", "left", {"mode": "rules", "t1": 0.9, "t2": 3.2, "toff": 2.3}, "[b:Engineers] ke liye", "Feed: [g:fail open]\n📸 screenshot this"),
    (87.56, "phone", "hero", {"mode": "comment"}, "Tum hote to? 👇", "[r:\"Band\"] ya [g:\"Chaalu\"]?"),
    (89.70, "phone", "side", {"mode": "comment", "toff": 2.0}, "[y:Comment] karo 👇", "Aur us dost ko bhejo..."),
    (92.50, "home", "wide", {"out": True, "folded": True}, "Send this reel 📤", "...jo har outage pe bolta hai\n[r:\"bas server down hoga\"]"),
]


def retime(old: dict, new: dict):
    """Map a time on the first recording's clock onto the current recording: the S list was cut against
    jobs/reel_scb/timeline_v1.json, and every re-voicing moves each sentence. A time inside sentence k keeps its
    fraction of that sentence; a time in a gap snaps to the next sentence's start."""
    a = [c for ln in old["lines"] for c in ln["cues"]]
    b = [c for ln in new["lines"] for c in ln["cues"]]
    assert len(a) == len(b), f"sentence count changed: {len(a)} -> {len(b)}"

    def f(t: float) -> float:
        for k, c in enumerate(a):
            if t <= c["start"] + 1e-6:
                return b[k]["start"]
            if t < c["end"]:
                u = (t - c["start"]) / (c["end"] - c["start"])
                return b[k]["start"] + u * (b[k]["end"] - b[k]["start"])
        return b[-1]["end"] + (t - a[-1]["end"])
    return f


def main() -> None:
    global S
    new = json.loads((JOB / VO / "timeline.json").read_text())
    end = new["seconds"]
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end + TAIL * SPEED
        a, b = round(start / SPEED, 3), round(nxt / SPEED, 3)
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": a, "seconds": round(b - a, 3),
                      "headline": head, "caption": cap, "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "wide", "start": a, "seconds": CARD,
                  "headline": "Fail closed:\nMummy → [y:1 router]\nBank → [r:6 desh] 💀", "caption": "", "card": True,
                  "kit_params": {"set": "home", "view": "wide", "out": True, "folded": True}})
    out = {"film": {"title": "The bank that shut its own shutter", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(shots[-1]["start"] + shots[-1]["seconds"], 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")


if __name__ == "__main__":
    main()

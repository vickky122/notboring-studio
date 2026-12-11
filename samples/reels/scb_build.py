"""Shot list for the Standard Chartered reel: cut to the measured voice (jobs/reel_scb/vo/timeline.json).

    python samples/reels/scb_build.py            # writes jobs/reel_scb/shots.json

Every shot starts on a spoken sentence (or a hand-picked point inside a long one). Times below are in the
voice's own clock; SPEED is the tempo applied to the voice in the final mix, so shots are divided by it.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "reel_scb"
SPEED = 1.08
VO = "vo2"          # the voice folder the cut follows
TAIL = 0.4
CARD = 2.6          # silent punchline card after the CTA (production-notes: "plus the silent punchline card")

# (start, set, view, params, headline, caption)
S = [
    (0.00, "phone", "hero", {"mode": "unavailable"}, "Tumhara bank app bhi aise [r:band] hua? 👇", "[r:\"Service temporarily unavailable\"]"),
    (4.02, "shutter", "close", {"down": 0}, "Server crash [r:nahi] hua", "Server crash nahi hua..."),
    (6.16, "shutter", "wide", {"drop": [0.25, 1.3]}, "Bank ne khud [y:shutter] gira diya", "...bank ne [y:khud] apna shutter gira diya"),
    (9.02, "shutter", "low", {"down": 1}, "[b:Standard Chartered]", "[y:5 December] se..."),
    (11.40, "phone", "side", {"mode": "unavailable", "toff": 2}, "[b:Standard Chartered]", "Internet + mobile banking [r:band]"),
    (13.84, "globe", "wide", {"times": [0.1, 0.8, 1.6, 2.4, 3.1, 3.7]}, "[r:6] deshon mein band", "India · Singapore · Hong Kong\nPakistan · Kenya · Botswana"),
    (18.34, "globe", "clock", {"times": [-9] * 6, "clock": True}, "[r:24 ghante] se zyada", "Poora din. Aur usse bhi zyada."),
    (20.76, "kill", "wide", {"press": 1.7, "noplate": True}, "Ye outage [r:nahi] tha", "Ye [y:faisla] tha"),
    (23.80, "shutter", "wide", {"down": 1}, "Khud apni dukaan [r:band]?", "Koi bank aisa [y:kyun] karega?"),
    (26.82, "vault", "low", {"closed": 1}, "Aur tumhara [y:paisa]?", "...wo last mein batata hoon"),
    (29.92, "ops", "front", {"mode": "statement", "t0": 1.4, "t1": 3.6, "t2": 5.3}, "Bank ka [y:official] jawab", "\"additional [b:cybersecurity] controls\""),
    (33.60, "ops", "tight", {"mode": "statement", "t0": 1.4, "t1": 3.6, "t2": 5.3, "toff": 3.68}, "Bank ka [y:official] jawab", "...laga rahe hain. [r:Bas itna.]"),
    (36.66, "vault", "door", {"closed": 1, "thief": True}, "[b:Bloomberg] ke sources", "Usse pehle [r:cyberattack] ki koshishein hui thi"),
    (41.28, "ops", "right", {"mode": "news", "q": True}, "Koi andar [r:ghusa]?", "Ye [y:saaf nahi] hai"),
    (44.34, "ops", "front", {"mode": "title", "t0": 9}, "Ab [b:system design]", ""),
    (46.08, "doors", "both", {"open": 0, "lock": 0}, "Shak ho? [y:Do raaste.]", "Shak ho, to do raaste hain"),
    (48.38, "doors", "open", {"lock": 0}, "[g:FAIL OPEN]", "Darwaza [g:khula] rakho"),
    (51.32, "doors", "closed", {"open": 1}, "[r:FAIL CLOSED]", "Ya [r:taala] maar do"),
    (54.30, "gate", "wide", {"open": 1, "thief": True}, "Society mein [r:chor] ki khabar", "Society mein chor ki khabar aayi..."),
    (56.60, "gate", "guard", {"gate": "closing", "thief": True}, "Society mein [r:chor] ki khabar", "Guard ne [y:gate hi band] kar diya"),
    (59.12, "gate", "outside", {"open": 0, "thief": True, "sharma": True, "stop": True}, "Chor bahar. [y:Sharma ji] bhi.", "Chor bahar... aur Sharma ji bhi,\n[g:sabzi ka thaila] lekar"),
    (63.78, "ops", "left", {"mode": "servers"}, "[b:Outlook] wali reel yaad hai?", "Servers [g:fail open] hue the — kaam chalta rahe"),
    (68.16, "vault", "wide", {"t0": 0.15, "t1": 1.3, "mail": True}, "Bank [r:ulta] karta hai", "Bank ulta karta hai"),
    (70.10, "vault", "door", {"closed": 1, "thief": True, "mail": True, "toff": 3}, "Mail late? [g:Chalega.]", "Paisa [r:galat haath] mein? Kabhi nahi."),
    (74.52, "kill", "button", {"flip": 0.7}, "Ise kehte hain [r:KILL SWITCH]", "Ek button..."),
    (76.70, "kill", "top", {"flip": -2, "press": 1.2}, "Ise kehte hain [r:KILL SWITCH]", "...jo poora [r:channel band] kar de"),
    (79.38, "kill", "plate", {"flip": -9, "allOff": True}, "Ye [y:pehle se] bana hota hai", "Us din nahi banta"),
    (83.12, "phone", "low", {"mode": "unavailable", "toff": 2}, "To paisa nikla [y:kaise]?", ""),
    (84.90, "branch", "wide", {}, "[g:Branch] khuli thi", "Branch · phone banking · call centre\nsab [g:chaalu] the"),
    (88.64, "branch", "phone", {}, "Ise kehte hain [b:FALLBACK]", "Ek raasta band, doosra tayyar"),
    (90.54, "branch", "queue", {}, "App band hua. [g:Bank nahi.]", ""),
    (92.76, "gate", "wide", {"open": 0, "family": 6, "first": 0}, "Aur [y:wapsi]?", "Ek saath [r:nahi]"),
    (95.30, "ops", "front", {"mode": "ret", "second": 3.3, "dur": 5.5}, "Sab ek saath [r:nahi] lauta", "Pehle [g:mobile app] lauta"),
    (98.20, "ops", "tight", {"mode": "ret", "second": 3.3, "dur": 5.5, "toff": 2.9}, "Sab ek saath [r:nahi] lauta", "India mein internet banking\n[r:7 December] tak band"),
    (100.84, "ops", "right", {"mode": "quote"}, "Bank ke shabd", "[y:\"paced and coordinated\"]"),
    (103.94, "gate", "wide", {"gate": "opening", "dur": 4.4, "max": 0.55, "family": 6, "first": 2}, "Gate [y:dheere-dheere] khula", "Pehle [g:gharwale], phir rishtedaar"),
    (108.28, "ops", "front", {"mode": "rules", "t1": 0.9, "t2": 3.5}, "[b:Engineers] ke liye", "Login + payment: [r:fail closed]"),
    (111.50, "ops", "left", {"mode": "rules", "t1": 0.9, "t2": 3.5, "toff": 3.22}, "[b:Engineers] ke liye", "Feed + search: [g:fail open]\n📸 screenshot this"),
    (114.16, "phone", "hero", {"mode": "comment"}, "Ab [y:tum] batao 👇", "Tumhara bank app last kab [r:dhoka] de gaya?"),
    (118.10, "phone", "side", {"mode": "comment", "toff": 3.94}, "[y:Comment] karo 👇", "Aur ye reel us dost ko bhejo..."),
    (120.90, "shutter", "close", {"down": 1}, "Send this reel 📤", "...jo har baar bolta hai\n[r:\"server down tha\"]"),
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
    f = retime(json.loads((JOB / "timeline_v1.json").read_text()), new)
    S = [(f(t), *rest) for t, *rest in S]
    end = new["seconds"]
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end + TAIL * SPEED
        a, b = round(start / SPEED, 3), round(nxt / SPEED, 3)
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": a, "seconds": round(b - a, 3),
                      "headline": head, "caption": cap, "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "sharma", "start": a, "seconds": CARD,
                  "headline": "Sharma ji: abhi bhi [r:bahar] 💀", "caption": "", "card": True,
                  "kit_params": {"set": "gate", "view": "sharma", "open": 0, "sharma": True, "stop": True}})
    out = {"film": {"title": "The bank that shut its own shutter", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(shots[-1]["start"] + shots[-1]["seconds"], 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")


if __name__ == "__main__":
    main()

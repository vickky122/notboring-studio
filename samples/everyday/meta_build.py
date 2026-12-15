"""Everyday #: Meta outage (14 Dec 2026), shot list cut to the measured voice -> jobs/meta_outage/shots.json.

    .venv/bin/python samples/everyday/meta_build.py [voice folder] [speed]

Kit: kits/outage. Times inside kit_params are seconds from the start of that shot (already divided by speed where needed).
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "meta_outage"
VO = sys.argv[1] if len(sys.argv) > 1 else "vo2_tight"
SPEED = float(sys.argv[2]) if len(sys.argv) > 2 else 1.05
TAIL = 0.5
CARD = 2.6
TL = json.loads((JOB / VO / "timeline.json").read_text())


def C(line: int, cue: int = 0) -> float:
    return round(TL["lines"][line - 1]["cues"][cue]["start"] / SPEED, 3)


def R(raw: float) -> float:          # a raw (un-sped) voice time -> video time
    return round(raw / SPEED, 3)


SPIN3 = ["spin", "spin", "spin"]
# (start, set, view, params, headline, caption)
S = [
    # 1 hook: Mummy calls
    (C(1, 0), "home", "call", {"modes": ["call", "dark", "dark"]},
     "WhatsApp band.\nMummy: '[y:Beta, tune kuch kiya kya?]'", "Subah Mummy ka phone: 'Beta, WhatsApp\nkyun nahi chal raha? Tune kuch kiya?'"),
    (C(1, 2), "home", "three", {"modes": SPIN3}, "[r:Insta] aur [r:Facebook] bhi gaye", "Nahi Mummy... aaj Instagram\naur Facebook bhi gaye"),
    (C(1, 3), "home", "table", {"modes": SPIN3}, "Teeno [y:ek saath] kaise? 🤔", "Teeno ek saath kaise gire?"),
    # 2 office jokes
    (C(2, 0), "office", "wide", {}, "Office: '[y:WiFi kharaab hai]' 🙄", "Office mein sab bole,\n'WiFi kharaab hai'..."),
    (C(2, 1), "office", "router", {"reboot": 0.4}, "Router: [r:bina galti] restart 🔁", "Aur router bechaara, bina galti\nke restart ho gaya"),
    (C(2, 2), "office", "chat", {}, "Office group: [b:sannata] 🦗", "Group itna shaant tha, laga\nsabka [y:notice period] shuru 😂"),
    # 3 one house
    (C(3, 0), "block", "shops", {}, "Teeno ka [y:ek hi ghar] 🏢", "Teeno apps Meta ke hain,\naur andar se ek hi ghar mein"),
    (C(3, 1), "block", "wide", {"draw": [{"op": "stack", "t0": 0.2, "y": 760}]}, "Andar kya [y:shared] hai?", "Network, data centres..."),
    (R(26.3), "block", "shops", {"draw": [{"op": "stack", "t0": -9, "y": 760}]}, "[y:Bahut kuch] saajha 🤝",
     "Jahan saara data rakha jaata hai,\naur andar ke systems... [y:saajha]"),
    # 4 one meter
    (C(4, 0), "block", "meter", {}, "3 dukaanein, [y:1 meter] ⚡", "Ek building, teen dukaanein,\npar bijli ka meter [y:ek]"),
    (C(4, 1), "block", "wide", {"off": R(36.43 - 35.34) - 0.2}, "Meter gaya... [r:sab andhere mein] 🌑",
     "Agar meter gaya... toh teeno\ndukaanein [r:andhere] mein"),
    # 5 no guessing
    (C(5, 0), "grid", "wide", {"mode": "down", "draw": [{"op": "stamp", "t0": 0.5, "text": "WAJAH: ABHI NAHI 🤐", "x": 540, "y": 900, "size": 90}]},
     "Meta: [y:sorry]... par wajah?", "Meta ne maafi maangi, par wajah\nabhi nahi batayi. [r:Tukka nahi] 🙅"),
    (C(5, 2), "grid", "server", {"mode": "down", "draw": [{"op": "stamp", "t0": 0.3, "text": "1 · 2", "x": 540, "y": 1180, "size": 130}]},
     "Bade outages: [y:2 cheezein] 👇", "Par aise bade outages mein,\naksar do cheezein dikhti hain"),
    # 6 #1 shared part, 2021, blast radius
    (C(6, 0), "block", "wide", {"off": 2.6, "draw": [{"op": "stamp", "t0": 0.2, "text": "#1", "x": 160, "y": 760, "size": 120}]},
     "#1: [r:shared] hissa gira", "Koi shared hissa girta hai, jaise\n[y:network] ya common setting"),
    (C(6, 1), "block", "meter", {"off": -1, "draw": [{"op": "stamp", "t0": 0.3, "text": "2021: META ✔", "x": 540, "y": 1180, "size": 100}]},
     "[y:2021] mein bhi yahi hua tha", "2021 mein Meta ke saath\nyahi hua tha"),
    (C(6, 2), "block", "wide", {"blast": 0.6}, "[y:Blast radius] 💥", "Ek galti, [r:kitni door] tak faili"),
    (C(6, 3), "block", "street", {"blast": 0.25}, "Ek pataka, [r:poori gali] hili 🎇", "Jaise ek pataka phoota, aur poori\ngali ki khidkiyaan hil gayi"),
    # 7 #2 what we all do
    (C(7, 0), "home", "phone", {"modes": ["spin", "dark", "dark"], "draw": [{"op": "stamp", "t0": 0.2, "text": "#2", "x": 160, "y": 760, "size": 120}]},
     "#2: [y:sabse mazedaar] 😂", "App nahi chala... toh hum\nkya karte hain?"),
    (C(7, 1), "home", "call", {"modes": ["refresh", "dark", "dark"], "swap": {"t": C(7, 2) - C(7, 1), "mode": "air"}},
     "Refresh... [y:airplane mode] ✈️", "Refresh. Phir refresh.\nPhir airplane mode..."),
    (C(7, 3), "home", "call", {"modes": ["sms", "dark", "dark"]}, "[g:SMS] pe bhaage 📩", "Phir Telegram aur SMS pe bhaage"),
    (C(7, 4), "home", "phone", {"modes": ["sms", "dark", "dark"], "toff": 2.0}, "SMS: '[y:main zinda hoon]' 😂",
     "SMS ko aaj yaad aaya,\nki woh bhi exist karta hai"),
    # 8 retry storm
    (C(8, 0), "stall", "cart", {}, "Golgappe wala [y:abhi khul raha] 🥣", "Golgappe waale ka thela\nabhi khul hi raha hai..."),
    (R(75.4), "stall", "wide", {"rush": 0.1}, "Poora mohalla [r:toot pada] 🏃🏃", "...aur poora mohalla\n[r:ek saath] toot pada"),
    (C(8, 1), "stall", "top", {"rush": -5, "crush": 0.0}, "Thela [r:dab gaya] 😵 = [y:retry storm]", "Thela dab gaya.\nIse [y:retry storm] kehte hain"),
    # 9 backoff + jitter (the gate / gradual-recovery beat was cut: Outlook Part 1 already taught it)
    (C(9, 0), "grid", "phones", {"mode": "down", "draw": [{"op": "backoff", "t0": 0.3, "dt": 1.4, "rows": 2, "y": 640}]},
     "Achhe apps: [y:ruko], phir try ⏳", "Retry se pehle ruko:\n1 second, phir 2, phir 4..."),
    (round(C(9, 0) + R(4.31), 3), "grid", "wide", {"mode": "jitter", "span": 4.5, "draw": [{"op": "backoff", "t0": -9, "y": 640, "title": "+ THODA RANDOM = JITTER"}]},
     "+ thoda [y:random] 🎲", "Thoda random bhi, taaki karodon\nphones [r:ek pal pe] na takraayein"),
    (C(9, 1), "grid", "wide", {"mode": "jitter", "span": 1.2, "toff": 0.0}, "[y:Backoff with jitter] ✅", "Ise [y:backoff with jitter]\nkehte hain"),
    # 10 the payoff joke
    (C(10, 0), "home", "call", {"modes": ["refresh", "dark", "dark"]}, "Agli baar [y:refresh] dabao...", "Agli baar app gire, aur tum\nbaar-baar refresh dabao..."),
    (C(10, 1), "grid", "wide", {"mode": "storm"}, "Tum bhi [b:toofan ki ek boond] 🌧️", "Yaad rakhna... tum bhi us\ntoofan ki [y:ek boond] ho 😄"),
    # 11 Part 2 + question
    (C(11, 0), "home", "three", {"modes": ["ok", "ok", "ok"]}, "[y:Part 2]: jab Meta wajah bataaye", "Meta asli wajah bataayega,\ntab Part 2 aayega"),
    (C(11, 1), "home", "call", {"modes": ["sms", "dark", "dark"]}, "Tum [y:sabse pehle] kahan bhaage? 🏃",
     "Aaj WhatsApp band hua, toh tum\nsabse pehle kahan bhaage?"),
]
COVER = {"set": "home", "view": "three", "modes": ["call", "spin", "spin"],
         "cover": {"kicker": "META OUTAGE · 14 DEC", "title": "WhatsApp band.\nMummy: '[y:Tune kuch kiya?]'",
                   "sub": "Teeno apps ek saath kyun gire?", "chips": ["BLAST RADIUS", "RETRY STORM", "JITTER"]}}


def main() -> None:
    end = TL["seconds"] / SPEED + TAIL
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": round(start, 3),
                      "seconds": round(nxt - start, 3), "headline": head, "caption": cap,
                      "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "wide", "start": a, "seconds": CARD,
                  "headline": "[y:Blast radius] · [r:Retry storm]\n[g:Backoff + jitter]", "caption": "Part 2: jab Meta wajah bataayega 🔜", "card": True,
                  "kit_params": {"set": "grid", "view": "wide", "mode": "ok"}})
    out = {"film": {"title": "Everyday: Meta outage (WhatsApp, Instagram, Facebook)", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(a + CARD, 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    (JOB / "cover.json").write_text(json.dumps({"shots": [{"id": 999, "start": 0, "seconds": 1, "headline": "", "caption": "",
                                                          "kit_params": COVER}]}, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")
    for s in shots:
        if s["seconds"] < 1.6 or s["seconds"] > 6.5:
            print(f"  check shot {s['id']}: {s['seconds']} s")


if __name__ == "__main__":
    main()

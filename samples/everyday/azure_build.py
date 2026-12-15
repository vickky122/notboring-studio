"""Everyday: Azure storage outage -> IndiGo 280+ flights cancelled (14 Dec 2026). Shot list cut to the measured voice -> jobs/azure_indigo/shots.json.

    .venv/bin/python samples/everyday/azure_build.py [voice folder] [speed]

Kit: kits/cloud (sets: airport, cloud, kitchen, notes + the outage kit's sets/ops). Script: private/everyday/azure_indigo_script_v2.txt; v3 voice (natural pacing, 15 lines): private/everyday/azure_indigo_tts_v3_natural.txt.
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOB = ROOT / "jobs" / "azure_indigo"
VO = sys.argv[1] if len(sys.argv) > 1 else "vo3_t"
SPEED = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
TAIL = 0.3
CARD = 1.6
TL = json.loads((JOB / VO / "timeline.json").read_text())


def C(line: int, cue: int = 0) -> float:
    return round(TL["lines"][line - 1]["cues"][cue]["start"] / SPEED, 3)


ALL = list(range(8))
BOARD_DONE = {"cancel_from": -9, "stagger": 0.0, "rows": ALL}
STAMP = lambda text, y=1180, size=80, t0=0.2: {"op": "stamp", "t0": t0, "text": text, "x": 540, "y": y, "size": size}

# (start, set, view, params, headline, caption)
S = [
    # 1 hook
    (C(1, 0), "airport", "board", {"board": {"cancel_from": 0.15, "stagger": 0.18, "rows": ALL}, "counter": {"t0": 0.1, "to": 280, "label": "FLIGHTS CANCEL", "dur": 2.0}},
     "IndiGo: [r:280+ flights CANCEL] ✈️", "IndiGo ki 280 flights cancel."),
    (C(1, 1), "airport", "wide", {"board": BOARD_DONE, "desk": "down"}, "Wajah [g:plane] nahi...", "Wajah plane nahi,"),
    (C(1, 2), "cloud", "aisle", {"fail": {"t0": 0.15, "rows": "one", "speed": 1.4}}, "[b:Microsoft ka cloud] ☁️", "Microsoft ka cloud."),
    # 2-4 stakes + dependency
    (C(2), "cloud", "aisle_low", {"fail": {"t0": 0.3, "rows": "cascade", "speed": 1.0}}, "Raat ~11 baje: [r:Azure storage atka]",
     "Kal raat, Azure ka\nstorage thap ho gaya"),
    (C(3), "airport", "queue", {"desk": "down"}, "[r:51,000+] yatri atke 🧳", "51,000 se zyada yatri atke"),
    (C(4), "airport", "desk", {"desk": "connecting", "cable": "red"}, "Check-in: [b:usi cloud] pe", "IndiGo ka check-in system\nisi cloud pe chalta hai"),
    # 5 analogy: shaadi kitchen
    (C(5, 0), "kitchen", "mithai", {"flame": {"state": "off"}}, "Halwai ready. [y:Mithai ready.]", "Halwai ready. Mithai ready."),
    (C(5, 1), "kitchen", "godown", {"shutter": {"t0": 0.15}}, "Gas godown [r:BAND] 🔒", "Gas ka godown band."),
    (C(5, 2), "kitchen", "pull", {"flame": {"state": "try", "t0": 0.05}}, "Chulha [r:nahi jala] 🔥", "Chulha hi nahi jala."),
    # 6 the repeatable line
    (C(6), "cloud", "stack", {"stack": {"crack_t": 1.6}}, "Upar sab theek... [r:neeche wala] gira",
     "Yaad rakhna: tumhara system utna hi\nmazboot, jitna uske [y:neeche wala]"),
    # 7-8 backup twist
    (C(7, 0), "airport", "backup", {"desk": "connecting", "desk2": "backup"}, "Par [y:backup check-in] tha 🟠", "Par IndiGo ke paas\nbackup check-in tha"),
    (C(8), "airport", "board_wide", {"board": {"cancel_from": 0.1, "stagger": 0.2, "rows": [1, 3, 4, 6]}, "desk": "backup"}, "Phir bhi [r:cancel] 🤔",
     "Phir bhi kai flights\ncancel karni padi"),
    # 9-12 why not just jump to the copy
    (C(9), "cloud", "drives", {"copy": {"lag": 0.18, "t0": 0.1}}, "Doosri copy pe [y:shift]?", "Toh data ki doosri copy pe\nshift kyun nahi kar dete?"),
    (C(10), "cloud", "drives", {"copy": {"lag": 0.18, "t0": 0.0}}, "Copy hamesha [y:thodi peeche] ⏳", "Kyunki doosri copy hamesha\nthodi peeche chalti hai"),
    (C(11, 0), "notes", "desk", {}, "Topper ke [y:notes] 📒", "Jaise topper ke notes\nki photocopy."),
    (C(11, 1), "notes", "copy", {"copy": {"t0": 0.3, "reveal": True}}, "Photocopy [y:kal ki] 📄", "Woh kal ki hai, aaj ki nahi."),
    (C(11, 2), "notes", "compare", {"copy": {"t0": -9, "reveal": True}}, "[r:Ch 7 kahan?]", "Aaj ka chapter usme\nhai hi nahi."),
    (C(12, 0), "cloud", "drives_gap", {"copy": {"lag": 0.18, "t0": -2, "drop_t": 0.4}}, "Jaldi bhaage = [r:data gayab]",
     "Jaldi mein bhaage, toh kuch\ndata kho sakta hai"),
    (C(12, 1), "cloud", "drives", {"copy": {"lag": 0.18, "t0": -2, "drop_t": -1}, "draw": [STAMP("MICROSOFT KI WARNING ⚠️", y=1330, size=56)]},
     "[y:Microsoft ki khud ki] warning", "Microsoft ki khud ki warning."),
    # 13 cause, carefully
    (C(13, 0), "cloud", "aisle_low", {"fail": {"t0": -9, "rows": "one", "speed": 1.0}, "draw": [STAMP("SHURUAATI UPDATE · JAANCH JAARI", y=1300, size=42)]},
     "[g:Hacking nahi] ✅", "Microsoft ka kehna hai,\nye koi hacking nahi thi"),
    # 14 callback
    (C(14, 0), "airport", "wide", {"board": BOARD_DONE, "desk": "ok"}, "Plane mein [g:kharabi nahi]", "Plane mein kharabi nahi thi."),
    (C(14, 1), "cloud", "stack", {"stack": {"crack_t": -9, "highlight": "bottom"}}, "Bas [r:neeche wala] gira", "Bas, neeche wala gir gaya."),
    # 15 the viewer's own story
    (C(15), "airport", "board", {"board": BOARD_DONE}, "Tumhara [y:neeche wala] kaun? 🤔", "Tumhara kaunsa kaam kisi\n'neeche wale' pe tika hai?"),
]
COVER = {"set": "airport", "view": "board", "board": BOARD_DONE, "counter": {"t0": -9, "to": 280, "label": "FLIGHTS CANCEL", "dur": 0.1},
         "cover": {"kicker": "AZURE OUTAGE · 14 DEC", "title": "IndiGo: [r:280+ flights]\n[r:CANCEL.]",
                   "sub": "Wajah plane nahi, [b:Microsoft ka cloud]", "chips": ["HIDDEN DEPENDENCY", "BACKUP COPY", "FAILOVER"]}}


def main() -> None:
    end = TL["seconds"] / SPEED + TAIL
    shots = []
    for i, (start, set_, view, params, head, cap) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else end
        shots.append({"id": i + 1, "line_id": i + 1, "engine": "3d", "camera": view, "start": round(start, 3),
                      "seconds": round(nxt - start, 3), "headline": head, "caption": cap,
                      "kit_params": {"set": set_, "view": view, **params}})
    a = round(shots[-1]["start"] + shots[-1]["seconds"], 3)
    shots.append({"id": len(shots) + 1, "line_id": len(shots) + 1, "engine": "3d", "camera": "stack", "start": a, "seconds": CARD,
                  "headline": "Tumhara system utna hi mazboot,\njitna uske [y:neeche wala]", "caption": "Microsoft ki final wajah: jaanch jaari",
                  "card": True, "kit_params": {"set": "cloud", "view": "stack", "stack": {"crack_t": -9, "highlight": "bottom"}}})
    out = {"film": {"title": "Everyday: Azure outage -> IndiGo 280+ flights cancelled", "aspect": "9:16", "speed": SPEED,
                    "target_seconds": round(a + CARD, 2)}, "shots": shots}
    (JOB / "shots.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    (JOB / "cover.json").write_text(json.dumps({"shots": [{"id": 999, "start": 0, "seconds": 1, "headline": "", "caption": "",
                                                          "kit_params": COVER}]}, ensure_ascii=False, indent=1))
    secs = [s["seconds"] for s in shots]
    print(f"{len(shots)} shots, {out['film']['target_seconds']} s, shot length {min(secs):.1f}-{max(secs):.1f} s, mean {sum(secs)/len(secs):.1f} s")
    for s in shots:
        if s["seconds"] < 1.0 or s["seconds"] > 6.5:
            print(f"  check shot {s['id']}: {s['seconds']} s")


if __name__ == "__main__":
    main()

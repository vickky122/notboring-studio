"""Director agent: script + measured voice timeline + tier + kits -> shots.json (studio/schemas/shots.json).

    from studio.agents.director import direct_film
    shots = direct_film(script, timeline, tier="draft", kits=("office", "shop", "motion"))

timeline is Voice's (T-005) list of {line_id, start, end} in seconds, one entry per
script line, in order, with the pauses between lines as gaps.

Split of work:
- Claude (one structured-output call, api_schema("shots"), effort low) chooses, per line,
  1-2 shots: engine, location, camera, subject, prompt, kit_params, headline.
- CODE (never the model) sets start/seconds: each line owns the span from the middle of the
  gap before it to the middle of the gap after it (first line from 0, last line to the end of
  the voice), so every cut between lines lands in a pause, never mid-word. A line with k shots
  is cut into k equal parts (never under 2.5 s). Then, deterministically: a shot under 2.5 s
  borrows the missing time from a neighbour that can spare it (the one cut that then moves off
  the pause); if no neighbour can, it merges into one (preferring the merge that stays <= 5 s;
  the hook shot keeps its picture). Shots over 5 s
  split into ceil(d/5) equal parts (the camera changes on each part). Times are integer
  centiseconds internally, so the shots sum to the voice length exactly.
- The result runs through validate("shots") + check_shots_timeline() + check_shots();
  on failure ONE retry carrying the error, then DirectorError. Cached by input hash.

STUB_AGENTS=1: no network. The plan is built from tests/fixtures/shots_valid.json (locations
mapped onto the available kits; lines the fixture lacks get a motion card) and timed by the
same code.
"""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import re
import time
from pathlib import Path
from typing import Iterable

from studio import llm
from studio.agents.writer import USD_PER_MTOK_IN, USD_PER_MTOK_OUT, _client, _model, _stub  # noqa: F401
from studio.providers.cache import cache_key, cache_path, key_lock
from studio.schemas.api import api_schema
from studio.schemas.validate import SchemaValidationError, check_shots_timeline, schema, validate

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "director.md"
STUB_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "shots_valid.json"
TIERS_PATH = REPO_ROOT / "studio" / "tiers.json"
log = logging.getLogger(__name__)

MAX_TOKENS = 6000
FALLBACK_BETA = llm.FALLBACK_BETA
MIN_CS, MAX_CS = 250, 500          # shot length bounds in centiseconds (2.5-5 s)
END_CARD_CS = 250                  # silent punchline card
DEFAULT_KITS = ("office", "shop", "motion")   # the live pipeline adds "world" (studio.pipeline.KITS)
LOCATIONS = tuple(schema("shots")["properties"]["shots"]["items"]["properties"]["location"]["enum"])
CAMERAS = ("wide", "overhead", "pov", "closeup", "low", "tracking", "pushin")
# Kit presets that fail QC per location (decisions.md 2026-12-04 22:50, T-022): never planned,
# never produced by split/merge camera cycling, never left by the stub repair. Motion cards are
# exempt (location 'free', the kit ignores camera).
UNSUPPORTED_CAMERAS: dict[str, frozenset[str]] = {"shop": frozenset({"overhead", "low"}),
                                                  "world": frozenset({"pov"})}   # + sky_weather: no overhead
MIN_FILM_CS = 3 * MIN_CS           # schema minItems 3 x 2.5 s
MAX_FILM_S = 65.0
# Motion kit (kits/motion, T-013) layout tag, read from shot.prompt: "layout: kinetic|countup|steps".
MOTION_LAYOUTS = ("kinetic", "countup", "steps")
LAYOUT_TAG = re.compile(r"layout\s*[:=]\s*[\"']?(kinetic|countup|count-up|steps)\b", re.I)  # = kits/motion LAYOUT_RE
FLOW_SEP = re.compile(r"\s*(?:->|→|=>|\|)\s*")
NUMBER = re.compile(r"(?:₹|Rs\.?\s?|\$)?\d[\d,]*(?:\.\d+)?\s*(?:%|crore|lakh|seconds?|s\b|days?|hops?|minutes?|hours?)?", re.I)
FLOW_WORDS = re.compile(r"\b(?:then|goes to|passes to|hands (?:it )?to|on to)\b|->|→", re.I)
TIER_ENGINE = {"3d": "3d", "motion": "motion", "open_clip": "generated", "premium_clip": "generated"}
# Prop ids each 3d kit can render (kits/office/README.md, kits/shop/README.md; decisions.md T-007/T-022).
# An unknown id fails the kit's render, so check_plan rejects it. 'laptop' is the office's alias of monitor.
KIT_PROPS: dict[str, tuple[str, ...]] = {
    "office": ("figure", "monitor", "phone", "mug", "bottle", "lamp", "notebook", "keyboard", "books", "plant",
               "cabinet", "whiteboard", "partition", "panel"),
    "shop": ("shopkeeper", "customer", "figure", "qr", "phone", "shelves", "jars", "kettle", "glasses", "lights",
             "sign", "menu", "bench"),
}
PROP_ALIASES: dict[str, dict[str, str]] = {"office": {"laptop": "monitor"}, "shop": {}}
# Fixture (T-011 era) prop ids no kit has -> the nearest id each kit does have (stub only).
FIXTURE_PROP_MAP: dict[str, dict[str, str | None]] = {
    "office": {"phone_2": "phone", "phone_wall": "phone", "street_lamp": "lamp", "server_rack": "cabinet",
               "ledger_screen": "monitor", "stamp": "notebook", "debit_slip": "notebook", "person": "figure",
               "shopkeeper": "figure", "desk": None, "sofa": None, "wallet": None, "shop_counter": None,
               "qr_standee": None, "cable_bundle": None, "stopwatch": None},
    "shop": {"phone_2": "phone", "phone_wall": "phone", "street_lamp": "lights", "qr_standee": "qr",
             "person": "customer", "ledger_screen": None, "stamp": None, "debit_slip": None, "server_rack": None,
             "desk": None, "sofa": None, "wallet": None, "shop_counter": None, "cable_bundle": None,
             "stopwatch": None},
}
# What each kit can and cannot show (kits/office/README.md, kits/shop/README.md, kits/motion/README.md;
# T-037). One table feeds the Director prompt + user message, the Critic prompt + user message and the
# checks in check_plan / the Critic's fix_note guard, so the three never disagree.
KIT_CAPABILITIES: dict[str, dict] = {
    "office": {
        "set": "an after-hours open-plan office desk",
        "people": "ONE seated figure working at the desk (no standing, walking or second person)",
        "props": {
            "figure": "the seated worker", "monitor": "a monitor that shows screen_text (an inbox)",
            "phone": "a phone on a stand, ALWAYS upright with a lit lock screen that shows screen_text; its only "
                     "states are shown or hidden",
            "mug": "a mug", "bottle": "a water bottle", "lamp": "an LED desk lamp", "notebook": "a legal pad and paper tray",
            "keyboard": "a keyboard", "books": "binders", "plant": "a small plant", "cabinet": "a filing cabinet",
            "whiteboard": "a whiteboard (Q4 PLAN, a bar chart)", "partition": "a cubicle partition with sticky notes",
            "panel": "the ceiling light panel"},
        "screen_text_on": ("monitor", "phone"),
        "time_of_day": ("night", "dusk", "golden_hour", "day"),
        "hero": "phone",
        "hero_big_on": ("closeup", "pov"),     # large from the first frame; elsewhere small
        "hero_late_on": ("pushin",),           # tiny at the start of the move, large only at the end (README: 0.35-0.76)
        "cannot": ("a phone lying face down, flat, switched off or with a dark/blank screen (it is always upright and lit)",
                   "a phone being picked up, held, moved, swiped or ringing", "a shutter, a door opening, rain, a crowd, "
                   "traffic or any outdoor scene", "more than one person, or a person standing or walking",
                   "text anywhere except the monitor and the phone screen", "any prop that is not in the list above"),
    },
    "shop": {
        "set": "an Indian kirana / chai stall counter at night, seen from the street",
        "people": "the SHOPKEEPER (standing behind the counter, holding out a chai glass) and ONE customer "
                  "(standing, holding a phone up to the QR standee); nobody else",
        "props": {
            "shopkeeper": "the shopkeeper", "customer": "the customer with a backpack",
            "figure": "shows or hides both people", "qr": "the UPI QR standee (the hero prop)",
            "phone": "the customer's phone, upright with a payment screen that shows screen_text (default 'Paid Rs 20'); "
                     "its only states are shown or hidden",
            "shelves": "shelves of packets and jars", "jars": "biscuit jars on the counter", "kettle": "a kettle on a stove",
            "glasses": "a tray of chai glasses", "lights": "string lights", "sign": "the shop signboard",
            "menu": "a rate-list chalkboard", "bench": "a bench and a soda crate in the street"},
        "screen_text_on": ("phone",),
        "time_of_day": ("night", "dusk", "golden_hour", "day"),
        "hero": "qr",
        "hero_big_on": ("closeup", "pov"),
        "hero_late_on": ("pushin",),           # medium shot of the shopkeeper -> tight on the QR plate at the end
        "late_is_a_reveal": True,              # that reveal is what pushin is for here: a QR pushin is fine
        "cannot": ("a phone lying face down, switched off or with a dark/blank screen (it is always upright and lit)",
                   "a shutter being lifted or lowered, a door, a gate (the shutter is a static rolled-up drum, the "
                   "neighbouring shutters stay down)", "rain, a crowd, a queue, traffic", "any third person",
                   "a monitor or laptop (the shop has none)", "text anywhere except the phone screen",
                   "any prop that is not in the list above"),
    },
    "motion": {
        "set": "a flat motion-graphics card (no 3D scene)",
        "people": "no people, no physical objects, no photos",
        "props": {},
        "screen_text_on": (),
        "time_of_day": (),
        "hero": None,
        "hero_big_on": (),
        "hero_late_on": (),
        "cannot": ("any physical object, person or place (cards show TEXT only: kinetic words, a counting number, "
                   "a 2-4 step flow)", "more than 6 words of text"),
    },
}
# Things a 3d shot (subject / prompt / notes / screen_text) or a Critic fix_note must not ask for:
# label -> regex. Both 3d kits lack all of these (a phone is always upright and lit; the shutter is static).
IMPOSSIBLE = {
    "a face-down or dark-screen phone": re.compile(
        r"face[\s-]*down|facedown|upside[\s-]*down phone"
        r"|(?:dark|black|blank|dead)[\s-]+(?:screen(?:ed)?[\s-]+)?phone\b"
        r"|\bphone(?:'s)?\s+screen\s+(?:is\s+|goes\s+|turns\s+|stays\s+)?(?:dark|black|blank)\b"
        r"|\bphone\s+(?:is\s+|goes\s+|turns\s+|stays\s+)(?:dark|dead|black)\b"
        r"|\bphone\s+(?:is\s+)?(?:switched|turned)\s+off|phone\s+(?:lying|laid|placed)\s+(?:down|flat)|lying\s+flat", re.I),
    "a shutter": re.compile(r"\bshutters?\b|roll[\s-]*(?:up|down)\s+door|rolling\s+door|\bgate\b", re.I),
    "a door": re.compile(r"\bdoors?\b|\bdoorway\b", re.I),
    "rain or a crowd": re.compile(r"\brain(?:ing|s|y)?\b|\bcrowds?(?:ed)?\b|\bqueue\b|\btraffic\b", re.I),
}
# Stub topic props: words in the voice line -> (office id, shop id).
PROP_KEYWORDS: tuple[tuple[re.Pattern, tuple[str, str]], ...] = tuple(
    (re.compile(pat, re.I), ids) for pat, ids in (
        (r"\b(?:qr|scan\w*)\b", ("phone", "qr")),
        (r"\b(?:phone|app|upi|message|text|notification|battery|charg\w*)\b", ("phone", "phone")),
        (r"\b(?:bank|ledger|statement|screen|laptop|computer|dashboard|email|data)\b", ("monitor", "sign")),
        (r"\b(?:chai|tea|coffee|cup|drink)\b", ("mug", "kettle")),
        (r"\b(?:shop|store|kirana|counter|customer|buyer|seller|pay\w*)\b", ("figure", "customer")),
        (r"\b(?:water|bottle)\b", ("bottle", "jars")),
        (r"\b(?:night|light|lamp|dark)\b", ("lamp", "lights")),
        (r"\b(?:list|notes?|plan|rules?|menu)\b", ("notebook", "menu")),
        (r"\b(?:chart|steps?|board)\b", ("whiteboard", "sign")),
    ))
QUOTED = re.compile(r"\"([^\"]{2,60})\"|\u201c([^\u201d]{2,60})\u201d|(?<!\w)'([^']{2,60})'(?!\w)")
CARD_MAX_WORDS = 6                  # motion-card screen_text (a number, A -> B -> C, or the line's first words)
HEADLINE_MAX = 40
# Stub: fixture locations with no kit yet -> the closest real kit.
STUB_LOCATION_MAP = {"street": "office", "living_room": "office", "control_room": "office", "lab": "office"}


class DirectorError(RuntimeError):
    """The Director step failed (invalid twice, refusal, no text, or an unusable timeline)."""


# ---------------------------------------------------------------- inputs

def fixture_timeline(script: dict | None = None) -> list[dict]:
    """Voice timeline derived from tests/fixtures/shots_valid.json (stand-in until T-005 lands).

    Each line starts where its first fixture shot starts and ends one pause (0.26 s, 0.6 s
    before a scene_break line) before the next line starts. The fixture's punchline card
    (last shot) is not voice, so the voice ends where it starts.
    """
    script = script or json.loads((REPO_ROOT / "tests" / "fixtures" / "script_valid.json").read_text())
    shots = json.loads(STUB_FIXTURE.read_text())["shots"]
    voice_end = shots[-1]["start"] if "punchline card" in shots[-1]["subject"] else shots[-1]["start"] + shots[-1]["seconds"]
    starts: dict[int, float] = {}
    for s in shots:
        starts.setdefault(s["line_id"], s["start"])
    lines = script["lines"]
    out = []
    for i, ln in enumerate(lines):
        start = starts[ln["id"]]
        if i + 1 < len(lines):
            nxt = lines[i + 1]
            end = starts[nxt["id"]] - (0.6 if nxt["scene_break"] else 0.26)
        else:
            end = voice_end
        out.append({"line_id": ln["id"], "start": round(start, 3), "end": round(end, 3)})
    return out


def check_timeline(script: dict, timeline: list[dict]) -> list[str]:
    """The timeline must cover every script line once, in order, without overlap."""
    problems: list[str] = []
    ids = [ln["id"] for ln in script["lines"]]
    got = [t.get("line_id") for t in timeline]
    if got != ids:
        problems.append(f"timeline line_ids {got} do not match script line ids {ids}")
    prev_end = 0.0
    for i, t in enumerate(timeline):
        try:
            start, end = float(t["start"]), float(t["end"])
        except (KeyError, TypeError, ValueError):
            problems.append(f"timeline[{i}]: needs numeric start and end")
            continue
        if end <= start:
            problems.append(f"timeline[{i}]: end {end} is not after start {start}")
        if start < prev_end - 1e-6:
            problems.append(f"timeline[{i}]: starts at {start} before the previous line ends at {prev_end}")
        prev_end = end
    return problems


def check_timing(timeline: list[dict], end_card: bool = False) -> list[str]:
    """Timing faults the model cannot fix: voice under 7.5 s (3 shots x 2.5 s) or film over 65 s."""
    voice = _cs(timeline[-1]["end"]) / 100 if timeline else 0.0
    film = voice + (END_CARD_CS / 100 if end_card else 0)
    problems = []
    if _cs(voice) < MIN_FILM_CS:
        problems.append(f"voice is {voice:.2f} s; a film needs at least {MIN_FILM_CS / 100:g} s (3 shots of 2.5 s)")
    if film > MAX_FILM_S + 1e-9:
        problems.append(f"film would be {film:.2f} s; hard maximum is {MAX_FILM_S:g} s (Writer must cut lines)")
    return problems


def allowed_engines(tier: str, kits: Iterable[str]) -> list[str]:
    """Engines the tier allows AND the kits support (3d needs a 3d kit, motion needs 'motion')."""
    tiers = json.loads(TIERS_PATH.read_text())
    if tier not in tiers:
        raise DirectorError(f"unknown tier {tier!r}; known: {sorted(tiers)}")
    kits = list(kits)
    out: list[str] = []
    for e in tiers[tier]["engines"]:
        eng = TIER_ENGINE.get(e)
        if eng == "3d" and not kit_locations(kits):
            continue
        if eng == "motion" and "motion" not in kits:
            continue
        if eng and eng not in out:
            out.append(eng)
    return out


def camera_ok(location: str | None, camera: str | None) -> bool:
    """False when the location's kit cannot render this camera preset (UNSUPPORTED_CAMERAS)."""
    return camera not in UNSUPPORTED_CAMERAS.get(location or "", ())


def supported_cameras(location: str | None) -> list[str]:
    """CAMERAS minus the location's unsupported presets, in CAMERAS order."""
    return [c for c in CAMERAS if camera_ok(location, c)]


def kit_locations(kits: Iterable[str]) -> list[str]:
    """3d kits that are real schema locations (e.g. office, shop)."""
    return [k for k in kits if k in LOCATIONS and k != "free"]


def kit_props(location: str | None) -> list[str]:
    """The prop ids the location's 3d kit can render ([] for places without a kit)."""
    return list(KIT_PROPS.get(location or "", ()))


def prop_ok(location: str | None, prop: object) -> bool:
    return isinstance(prop, str) and (prop in KIT_PROPS.get(location or "", ())
                                      or prop in PROP_ALIASES.get(location or "", {}))


def kit_for_location(location: str | None) -> str | None:
    """The KIT_CAPABILITIES key a shot's location renders in: 3d kits by name, 'free' = motion cards."""
    if location == "free":
        return "motion"
    return location if location in KIT_CAPABILITIES else None


def capability_violations(shot: dict) -> list[str]:
    """Things a 3d shot asks for (subject, prompt, notes, screen_text) that no 3d kit can show: a face-down or
    dark-screen phone, a shutter, a door, rain, a crowd. [] for motion cards and clips."""
    if shot.get("engine") != "3d" or shot.get("location") == "world":   # the world kit has rain, streets, crowds
        return []
    kp = shot.get("kit_params") if isinstance(shot.get("kit_params"), dict) else {}
    text = " ".join(str(x) for x in (shot.get("subject"), shot.get("prompt"), kp.get("notes"), kp.get("screen_text")) if x)
    return [label for label, rx in IMPOSSIBLE.items() if rx.search(text)]


def impossible_request(text: str) -> list[str]:
    """The impossible things (IMPOSSIBLE labels) a free text, e.g. a Critic fix_note, asks for."""
    return [label for label, rx in IMPOSSIBLE.items() if rx.search(text or "")]


def kit_capability_text(kit: str) -> str:
    """One kit's capabilities as prompt text (from KIT_CAPABILITIES; cameras from UNSUPPORTED_CAMERAS)."""
    c = KIT_CAPABILITIES[kit]
    if kit == "motion":
        return (f"### motion (engine motion, location free): {c['set']}\n- Layouts: kinetic words, countup (one big number), "
                f"steps (2-4 labelled nodes). People: {c['people']}.\n- Cannot show: " + "; ".join(c["cannot"]) + ".")
    if kit == "world":
        rows = [f"### world (engine 3d, location world): {c['set']}. ALWAYS write kit_params.notes as "
                f"`scene: <id>; weather: <{'|'.join(WORLD_WEATHER)}>` (weather optional). time_of_day: "
                f"{', '.join(c['time_of_day'])} (null = day). Fix directives that work here: dolly, height, pan, "
                f"fov_delta, time_of_day, `camera <{'|'.join(_WORLD_CAMS)}>`, and show / hide of the scene's own prop ids."]
        for sid, sc in WORLD_SCENES.items():
            rows.append(f"- `{sid}`. Use for: {sc['when']}. It shows: {sc['what']}. Default weather {sc['weather']}. "
                        f"Cameras: " + "; ".join(f"{cam} = {txt}" for cam, txt in sc["shows"].items())
                        + f". Prop ids (props_on / props_off, all on by default): {', '.join(sc['props'])}. "
                        + (f"screen_text = {sc['screen']}." if sc["screen"] else "No screen_text."))
        rows.append("- CANNOT show: " + "; ".join(c["cannot"]) + ".")
        return "\n".join(rows)
    cams = supported_cameras(kit)
    props = "; ".join(f"{k} = {v}" for k, v in c["props"].items())
    hero, big, late = c["hero"], list(c["hero_big_on"]), list(c["hero_late_on"])
    small = [x for x in cams if x not in big and x not in late]
    return "\n".join([
        f"### {kit} (engine 3d, location {kit}): {c['set']}",
        f"- People: {c['people']}.",
        f"- Props (the ONLY ids for props_on / props_off; a prop is shown or hidden, nothing else): {props}.",
        f"- Cameras: {', '.join(cams)}" + (f" (NO {', '.join(sorted(UNSUPPORTED_CAMERAS[kit]))})" if kit in UNSUPPORTED_CAMERAS else "")
        + f". The hero prop `{hero}` reads large from the first frame in {', '.join(big)}; in {', '.join(late)} it is "
          f"tiny at the start and large only at the END of the move; in {', '.join(small)} it is small. So a shot "
          f"whose subject is the {hero} itself uses {' or '.join(big)}"
        + (f" (a {' / '.join(late)} that ends on it is a deliberate reveal)" if c.get("late_is_a_reveal") else "")
        + f", never {' or '.join(small + ([] if c.get('late_is_a_reveal') else late))}.",
        f"- screen_text (max 60 characters) shows only on: {', '.join(c['screen_text_on'])}.",
        f"- time_of_day: {', '.join(c['time_of_day'])}.",
        "- CANNOT show: " + "; ".join(c["cannot"]) + ".",
    ])


def capability_text(kits: Iterable[str] | None = None) -> str:
    """The capability block for the given kits (default all) for the Director and Critic prompts."""
    names = [k for k in (kits if kits is not None else KIT_CAPABILITIES) if k in KIT_CAPABILITIES]
    return "\n\n".join(kit_capability_text(k) for k in names)


def _words(text: str) -> list[str]:
    return re.sub(r"\*", "", text or "").split()


CLAUSE_SEPS = (" -> ", ". ", "; ", ", ", ": ", " - ", " \u2013 ", " \u2014 ")


def cut_text(text: str, n: int = 60) -> str:
    """text cut to at most n characters at a clause boundary (-> . ; , : dashes) when one keeps 40 % or
    more of n, else at a word boundary; only a single very long word is cut inside the word."""
    t = " ".join((text or "").split())
    if len(t) <= n:
        return t
    for sep in CLAUSE_SEPS:
        i = t.rfind(sep, 0, n + len(sep))      # a separator starting at or before n ends the cut text exactly
        if i >= n * 0.4:
            return t[:i].rstrip(" .,;:-\u2013\u2014")
    i = t.rfind(" ", 0, n + 1)
    if i > 0:
        return t[:i].rstrip(" .,;:-\u2013\u2014")
    return t[:n]


def first_words(text: str, n: int = CARD_MAX_WORDS, max_chars: int = 60) -> str:
    """The first n words of a voice line (trailing punctuation trimmed), at most max_chars."""
    text = " ".join((text or "").split())
    sent = re.split(r"(?<=[.!?])\s+", text)[0] if text else ""
    if 2 <= len(sent.split()) <= n and len(sent) <= max_chars:   # a whole first sentence reads better than a cut
        return sent.rstrip(" .,;:-\u2013\u2014")
    out: list[str] = []
    for w in text.split():
        if len(out) == n or len(" ".join(out + [w])) > max_chars:
            break
        out.append(w)
    if not out and text.split():       # the first word alone is longer than max_chars: cut inside it, never return ""
        out = [text.split()[0][:max_chars]]
    return " ".join(out).rstrip(" .,;:-\u2013\u2014")


def short_card_text(text: str, line_text: str = "", prompt: str = "") -> str:
    """Motion-card screen_text of at most 6 words. Keeps a short text as is; else a short quoted
    phrase from the prompt; else the first words of the voice line. NEVER the subject sentence."""
    t = " ".join((text or "").split())
    if t and len(_words(t)) <= CARD_MAX_WORDS and len(t) <= 60:
        return t
    for q in QUOTED.findall(prompt or ""):
        q = next(g for g in q if g)
        if len(_words(q)) <= CARD_MAX_WORDS:
            return q.strip()
    return first_words(line_text) or first_words(t) or "..."


def _end_text(punchline: str) -> str:
    """End-card text <= 6 words: the whole punchline, else its last sentence, else its first words."""
    p = " ".join((punchline or "").split())
    if len(_words(p)) <= CARD_MAX_WORDS:
        return p
    last = [x for x in re.split(r"(?<=[.!?])\s+", p) if x][-1]
    return last if len(_words(last)) <= CARD_MAX_WORDS else first_words(p)


def topic_props(location: str, text: str) -> list[str] | None:
    """Stub: up to 3 kit-valid prop ids for what the line talks about, or None (kit default)."""
    i = 0 if location == "office" else 1
    out: list[str] = []
    for rx, ids in PROP_KEYWORDS:
        if rx.search(text) and ids[i] not in out:
            out.append(ids[i])
    return out[:3] or None


def fit_props(location: str, props: list | None, mapping: bool = True) -> list[str] | None:
    """Stub: keep kit-valid ids, map known fixture ids onto the kit's nearest prop, drop the rest."""
    out: list[str] = []
    for p in props or []:
        if not prop_ok(location, p):
            p = FIXTURE_PROP_MAP.get(location, {}).get(p) if mapping else None
        p = PROP_ALIASES.get(location, {}).get(p, p)
        if p and prop_ok(location, p) and p not in out:
            out.append(p)
    return out or None


# ---------------------------------------------------------------- the world kit (T-060 kit, T-061 step 3)

# kits/world/README.md. One kit folder (location "world"), six scenes picked in kit_params.notes as
# "scene: <id>" (+ "; weather: <snow|rain|clear|fog>"). `when` is the README's "when to use which scene".
WORLD_WEATHER = ("snow", "rain", "clear", "fog")
_WORLD_CAMS = ("wide", "closeup", "overhead", "low", "tracking", "pushin")
WORLD_SCENES: dict[str, dict] = {
    "mountain_snow": {
        "when": "snow, snowfall, hills, mountains, winter trips, cold, Manali, Shimla, Kashmir, trekking, a hill station, "
                "hot chai in the cold, a snowman, a viewpoint",
        "what": "a hill viewpoint in snowfall: snow ground, snow-capped pines, a wooden railing over a valley, distant "
                "peaks, a wooden chai stall with a lantern, kettle and steam (its keeper behind the counter), a lamp post, "
                "a snowman, a snowy bench; a figure in a red jacket and beanie holding a steaming cup; a walker with a backpack",
        # the kit has an overhead here too, but it is white on white (README, known limits): never planned
        "weather": "snow", "cameras": ("closeup", "low", "tracking", "pushin", "wide"), "screen": None,
        "props": ("peaks", "trees", "railing", "stall", "steam", "lamp", "snowman", "bench", "walker", "figures"),
        "shows": {"wide": "the stall on the left, the figure with the steaming cup in the middle, pines, railing, snowman, peaks",
                  "closeup": "the figure in a jacket, beanie and scarf holding a steaming cup, snow falling",
                  "low": "from the snow up to the figure, the stall and the peaks",
                  "tracking": "a lateral move past the wooden chai stall and the figure, snow falling",
                  "pushin": "from the wide viewpoint in to the figure with the steaming cup"},
    },
    "city_street": {
        "when": "a busy Indian street or market, shops, traffic, an auto-rickshaw, a scooter, commuting, rush hour, a "
                "traffic signal, street lights, city rain at night, small business, crowds",
        "what": "a street running away from the camera: shopfronts, sign boards, awnings, crates of fruit, poles and "
                "wires, street lights, a traffic signal that cycles, a zebra crossing, a yellow auto-rickshaw driving "
                "toward the camera, a parked scooter, 5 figures (3 walking, one on the phone at the crossing, one with a cup)",
        "weather": "clear", "cameras": _WORLD_CAMS, "screen": None,
        "props": ("zebra", "signs", "awnings", "wires", "lamps", "signal", "auto", "scooter", "figures"),
        "shows": {"wide": "down the street: both rows of shops, wires, the auto-rickshaw coming, the zebra crossing",
                  "closeup": "the figure on the phone at the crossing, a scooter in the corner, shop shelves behind",
                  "overhead": "the zebra crossing from above, the auto-rickshaw entering",
                  "low": "road level: the auto-rickshaw drives at the camera, a scooter at the edge",
                  "tracking": "along the footpath past the shopfronts and a figure with a cup",
                  "pushin": "down the street toward the traffic signal"},
    },
    "home_room": {
        "when": "at home, a living room, a sofa, watching TV, news or a match on the screen, a lazy Sunday, rain or snow "
                "seen through the window, making tea, a kettle, family time, staying in",
        "what": "a living room: a sofa with a figure sitting, a TV on a console, rug, coffee table with a steaming cup, a "
                "window with curtains (the weather is outside it), a kitchen counter with a kettle and steam, fridge, "
                "floor lamp, picture frames, a plant, a second figure standing with a mug",
        "weather": "rain", "cameras": _WORLD_CAMS, "screen": "the TV screen (up to 2 short lines)",
        "props": ("window", "curtains", "tv", "sofa", "rug", "table", "kitchen", "steam", "lamp", "frames", "plant",
                  "sitter", "stander", "figures"),
        "shows": {"wide": "the sofa and the sitter, the TV, the window and a plant",
                  "closeup": "the TV screen, readable",
                  "overhead": "the sofa, the sitter, the rug and the coffee table from above",
                  "low": "across the floor: the sofa corner, the TV, the window",
                  "tracking": "the standing figure with a mug at the kitchen counter, kettle steam, the window behind",
                  "pushin": "past the standing figure up to the window and the weather outside"},
    },
    "sky_weather": {
        "when": "science lines about weather with no people: how clouds form, why it rains, one raindrop, one snowflake, "
                "the sun, sunrise or sunset, the water cycle, monsoon, climate",
        "what": "NO figures. Soft round clouds that grow and drift, the sun, low green hills and trees, birds. With "
                "weather rain one large raindrop falls slowly; with weather snow one large six-armed snowflake",
        "weather": "clear", "cameras": ("wide", "closeup", "low", "tracking", "pushin"), "screen": None,
        "props": ("hills", "clouds", "birds", "drop", "flake"),
        "shows": {"wide": "the main cloud, smaller clouds, the sun glow above, hills at the bottom",
                  "closeup": "the large raindrop (rain) or snowflake (snow) falling, else the main cloud",
                  "low": "looking up into the main cloud",
                  "tracking": "a lateral move past the main cloud",
                  "pushin": "a move toward the sun (best at golden_hour or dusk)"},
    },
    "park_day": {
        "when": "a park, a garden, morning walk, jogging, fitness, a bench, fresh air, trees, a kite, birds, a picnic, a "
                "free day outdoors (also the nearest scene for a beach or any sunny day out)",
        "what": "grass, a sand path, trees, flower bushes, a bench with a figure holding a cup, a jogger on the path, a "
                "walker, a figure flying a kite, birds, a picnic blanket with a basket, a lamp post, green hills",
        "weather": "clear", "cameras": _WORLD_CAMS, "screen": None,
        "props": ("trees", "flowers", "bench", "lamp", "picnic", "kite", "birds", "jogger", "figures"),
        "shows": {"wide": "the path, the bench and its sitter, a jogger crossing, trees, a kite above, a picnic in the corner",
                  "closeup": "the figure on the bench with a steaming cup",
                  "overhead": "the path, the bench and the picnic blanket from above, the jogger crossing",
                  "low": "over the grass to the bench, the jogger passing",
                  "tracking": "the jogger running along the path",
                  "pushin": "a rise from the path to the kite above the trees"},
    },
    "travel": {
        "when": "a railway station or platform, a train arriving, waiting, luggage, a departure board, a journey starting "
                "or ending, holidays, going home, delays",
        "what": "a railway platform: tiled floor with a yellow line, tracks, a train rolling in, a canopy with hanging "
                "lamps, a departure board, a clock, a station name board, benches, suitcases, 4 figures (one standing "
                "with a suitcase, one sitting, one walking, one pointing)",
        "weather": "clear", "cameras": _WORLD_CAMS, "screen": "the departure board (up to 3 rows split by ' | ')",
        "props": ("train", "board", "clock", "nameboard", "canopy", "lamps", "benches", "luggage", "wires", "figures"),
        "shows": {"wide": "the platform: the board and clock above, the figure with the suitcase, the train coming in",
                  "closeup": "the departure board, readable, the platform and train below",
                  "overhead": "the platform edge, the yellow line, the tracks, the figure and suitcase from above",
                  "low": "floor level past the suitcase and the standing figure, lamps receding",
                  "tracking": "a lateral move along the platform as the train rolls in",
                  "pushin": "along the platform under the lamps to the departure board"},
    },
    "space_moon": {
        "when": "space and the Moon: a landing on the Moon, a lander or spacecraft, a satellite, a rocket, orbit, "
                "astronauts, Chandrayaan, ISRO, NASA, Apollo, Artemis, planets, gravity in space, why there is no air",
        "what": "NO figures. The Moon's grey surface with craters and rocks, a black sky full of stars, the Earth above the "
                "horizon, a lunar lander (NASA's Apollo Lunar Module) descending on its engine plume and touching down "
                "in a ring of dust by the end of the shot, a satellite crossing the sky",
        "weather": "clear", "cameras": _WORLD_CAMS, "screen": None,
        "props": ("lander", "plume", "dust", "satellite", "earth", "rocks"),
        "shows": {"wide": "the lander descending over the craters, its plume firing, the Earth in the sky",
                  "closeup": "the lander's legs, ladder and engine bell, the plume hitting the ground",
                  "overhead": "straight down on the lander, its shadow and the dust ring growing as it lands",
                  "low": "from the ground up at the lander coming down on its plume, stars behind",
                  "tracking": "a lateral move past the descending lander, craters behind",
                  "pushin": "from far out in to the lander as it touches down, the Earth above"},
    },
}
WORLD_PROPS = tuple(dict.fromkeys(p for sc in WORLD_SCENES.values() for p in sc["props"]))
# What a prompt / title / line must talk about for each place to be the film's PLACE (film_place).
PLACE_TOPICS: dict[str, re.Pattern] = {k: re.compile(v, re.I) for k, v in {
    "mountain_snow": r"\b(?:snow\w*|mountains?|hills?|hill station|valley\w*|glaciers?|blizzard|frost\w*|icicles?|winter|"
                     r"freezing|trek\w*|hik(?:e|es|ed|ing)|viewpoint|bonfire|manali|shimla|ladakh|kashmir|himalaya\w*|"
                     r"mussoorie|gulmarg|auli|darjeeling|rishikesh|kedarnath|nainital|sikkim|uttarakhand)\b",
    "city_street": r"\b(?:streets?|roads?|traffic|jam|signal|auto|autos|rickshaws?|scooter\w*|bikes?|commut\w*|rush hour|"
                   r"market|bazaar|city|crowd\w*|honk\w*|footpath|potholes?|cabs?|bus|buses|metro|parking|highway)\b",
    "home_room": r"\b(?:home|house|sofa|couch|tv|television|living room|sunday|window|blanket|family|mom|mother|dad|"
                 r"father|kitchen|cook\w*|exams?|results?|marks|stud(?:y|ies|ying)|homework|bed|sleep\w*|nap|netflix|"
                 r"binge\w*|cricket|match|festival|diwali|guests?|relatives|lazy|wedding|birthday|party|dinner|breakfast|lunch)\b",
    "sky_weather": r"\b(?:clouds?|raindrops?|snowflakes?|water cycle|monsoon|climate|weather|sunrise|sunset|rains?|"
                   r"raining|rainfall|thunder\w*|lightning|rainbows?|sky|skies|sun|heatwave|storm\w*|cyclone|fog|smog|"
                   r"pollution|air quality|earthquake)\b",
    "park_day": r"\b(?:parks?|gardens?|jog\w*|run|runs|running|walk|walks|walking|fitness|workout|exercise|yoga|bench|"
                r"fresh air|trees?|kites?|birds?|picnic\w*|outdoors?|beach\w*|sea|seaside|ocean|waves?|sand|shore|goa|"
                r"lake\w*|rivers?|playground|village|farm\w*|fields?|forest|jungle|zoo|camping|cycling|mela|temple)\b",
    # only words or pairs that mean space. Not "stars" (GTA 5 stars), "space" (storage), "launch", "planet" (Planet
    # Fitness), "mars" (Mars bar), "apollo" (tyres, hospitals), "galaxy" (Samsung), "satellite TV", "iss" (Hinglish "this")
    "space_moon": r"\b(?:moon|moons|lunar|chaand|chand (?:par|pe|tak)|chandrayaan\w*|gaganyaan|isro|nasa|spacex|"
                  r"astronauts?|spacecraft|spaceships?|landers?|moon landing|satellites?(?! ?(?:tv|dish|channels?|recharge|dth))|"
                  r"(?:rocket|satellite) launch\w*|rocket (?:engines?|science|scientists?)|mars (?:missions?|rovers?|landing|surface)|"
                  r"orbit(?:s|ing)? (?:the )?(?:earth|moon|planet)|apollo (?:11|missions?|moon)|solar system|black holes?|"
                  r"asteroids?|outer space|space station|space missions?|in space|into space|antariksh)\b",
    "travel": r"\b(?:trains?|railway\w*|station|platform|journey\w*|luggage|suitcases?|departure\w*|tickets?|tatkal|"
              r"holidays?|vacation|going home|delay\w*|coach|berth|irctc|trip|travel\w*|flights?|airport|passport|visa|"
              r"hotel|tourist\w*|tour|pilgrim\w*|yatra)\b",
}.items()}
PLACE_ORDER = ("mountain_snow", "travel", "home_room", "park_day", "city_street", "sky_weather", "space_moon")   # tie-break: space last   # tie-break
LEGACY_PLACE = "office/shop"


def _place_scores(text: str) -> dict[str, int]:
    out = {k: len(rx.findall(text or "")) for k, rx in PLACE_TOPICS.items()}
    out["shop"] = len(PAY_TOPIC.findall(text or "")) + len(STALL_TOPIC.findall(text or ""))
    out["office"] = len(DESK_TOPIC.findall(text or "")) + len(PHONE_TOPIC.findall(text or ""))
    return out


def film_place(script: dict, prompt: str | None = None, kits: Iterable[str] | None = None) -> str:
    """The film's PLACE, decided before any shot is planned: a world scene id, or LEGACY_PLACE ("office/shop").

    The user's prompt counts most (x6), then the title (x3), then each line (x1). Office and shop keep every
    film that is about money, a phone, office work or a shop (those explainers stay exactly as they were). A
    world scene needs the world kit in `kits` (None = it is there). A moment film with no place words at all
    is at home; an explainer with none stays in the office / shop sets."""
    if kits is not None and "world" not in list(kits):
        return LEGACY_PLACE
    total: dict[str, int] = {}
    texts = _film_text(script)
    for weight, text in [(6, prompt or ""), (3, texts[0])] + [(1, t) for t in texts[1:]]:
        for k, n in _place_scores(text).items():
            total[k] = total.get(k, 0) + weight * min(n, 2)
    legacy = total.get("shop", 0) + total.get("office", 0)
    # sky_weather has no people: only a film that is not about a person's moment (an explainer) lives there
    # sky_weather and space_moon have no people: a person's story that also names another place lives there instead
    if script.get("genre") == "cinematic-story":
        for empty in ("sky_weather", "space_moon"):
            if any(total.get(k) for k in PLACE_ORDER if k not in ("sky_weather", "space_moon")):
                total[empty] = 0
    best = max(PLACE_ORDER, key=lambda k: (total.get(k, 0), -PLACE_ORDER.index(k)))
    if total.get(best, 0) > 0 and total[best] >= legacy:
        return best
    if legacy == 0 and script.get("genre") == "cinematic-story":
        return "home_room"
    return LEGACY_PLACE


def place_kits(place: str, kits: Iterable[str]) -> list[str]:
    """The kits a film in `place` may use: a world scene -> world (+ motion); office/shop -> everything but world."""
    kits = list(kits)
    if place in WORLD_SCENES:
        return [k for k in kits if k in ("world", "motion")]
    return [k for k in kits if k != "world"]


def shot_scene(shot: dict) -> str | None:
    """The world scene a shot asks for in kit_params.notes ("scene: mountain_snow"), None when it names none."""
    kp = shot.get("kit_params") if isinstance(shot.get("kit_params"), dict) else {}
    m = re.search(r"(?:^|[;\n])\s*scene\s*:\s*([a-z_]+)", str(kp.get("notes") or ""), re.I)
    return m.group(1).lower() if m else None


def line_scenes(place: str, line_text: str) -> list[str]:
    """World scenes that fit one line of a film set in `place`: the film's place first, then any other scene the
    line itself names (a second fitting place, e.g. the train home at the end of a snow trip)."""
    extra = [k for k in PLACE_ORDER if k != place and PLACE_TOPICS[k].search(line_text or "")
             and not PLACE_TOPICS[place].search(line_text or "")]
    if place != "sky_weather":      # the sky scene has no people: never a second place inside a person's film
        extra = [k for k in extra if k != "sky_weather"]
    if place == "space_moon":       # a Moon film stays on the Moon: an everyday analogy line is a card, not a street
        extra = []
    else:                           # and the Moon (no people) is never a second place inside another film
        extra = [k for k in extra if k != "space_moon"]
    return [place] + extra


def _world_weather(scene: str, text: str, place: str) -> str:
    """Weather for a world shot: what the line says, else the film's own weather, else the scene default."""
    if scene == "space_moon":       # no air on the Moon: no rain, snow or fog
        return "clear"
    t = (text or "").lower()
    for wx, rx in (("snow", r"\bsnow\w*|blizzard"), ("rain", r"\brain\w*|monsoon|drizzl\w*|downpour"),
                   ("fog", r"\bfog\w*|mist\w*|smog"), ("clear", r"\bsunny|sunshine|clear sky|blue sky")):
        if re.search(rx, t):
            return wx
    return WORLD_SCENES[place if scene != place and place == "mountain_snow" else scene]["weather"]


def fit_world_shot(s: dict, scene: str | None = None, weather: str | None = None) -> list[str]:
    """In place: make one location "world" shot renderable (the kit exits 1 on an unknown scene, weather, camera
    or prop id). scene: force this scene (else the one in the notes, else mountain_snow, the kit default).
    Notes become exactly "scene: <id>; weather: <w>"; props keep only that scene's ids; pov -> closeup;
    sky_weather overhead -> wide; screen_text only where the scene has a screen. Returns what changed."""
    notes: list[str] = []
    kp = s.get("kit_params") if isinstance(s.get("kit_params"), dict) else None
    if kp is None:
        kp = {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": None, "notes": None}
        s["kit_params"] = kp
    asked = shot_scene(s)
    sid = scene or (asked if asked in WORLD_SCENES else "mountain_snow")
    if asked != sid:
        notes.append(f"scene {asked!r} -> {sid}")
    sc = WORLD_SCENES[sid]
    m = re.search(r"weather\s*:\s*([a-z]+)", str(kp.get("notes") or ""), re.I)
    wx = weather or (m.group(1).lower() if m else None)
    wx = wx if wx in WORLD_WEATHER else None
    if sid == "space_moon" and wx:
        wx = "clear"
    kp["notes"] = f"scene: {sid}" + (f"; weather: {wx}" if wx else "")
    for key in ("props_on", "props_off"):
        ids = [p for p in (kp.get(key) or []) if isinstance(p, str)]
        keep = [p for p in dict.fromkeys(ids) if p in sc["props"]]
        if len(keep) != len(ids):
            notes.append(f"{key}: dropped {[p for p in ids if p not in sc['props']]} (not in {sid})")
        kp[key] = keep or None
    if kp.get("props_off") and "figures" in kp["props_off"] and sid != "sky_weather" and scene:
        kp["props_off"] = [p for p in kp["props_off"] if p != "figures"] or None
    if kp.get("screen_text") and not sc["screen"]:
        kp["screen_text"] = None
    if kp.get("time_of_day") not in (None, "day", "golden_hour", "dusk", "night"):
        kp["time_of_day"] = None
    if s.get("camera") not in sc["cameras"]:
        new = {"pov": "closeup", "overhead": "wide"}.get(s.get("camera"), "wide")
        notes.append(f"camera {s.get('camera')} -> {new} ({sid} has no such preset)")
        s["camera"] = new
    return notes


def off_place(shot: dict, line_text: str, script: dict, place: str) -> bool:
    """True when a 3d shot is NOT in a place consistent with the film's place (the count that must be 0)."""
    if shot.get("engine") != "3d":
        return False
    loc = shot.get("location")
    if place in WORLD_SCENES:
        return loc != "world" or (shot_scene(shot) or "mountain_snow") not in line_scenes(place, line_text)
    return loc == "world" or unrelated_place(loc, line_text, script)


def picture_match(shots: dict | list, script: dict, place: str | None = None, prompt: str | None = None,
                  kits: Iterable[str] | None = None) -> dict:
    """The film's "picture match" (T-061): how many shots are 3d in a place consistent with the film's place, how
    many are motion cards, and how many are off-place (must be 0). The silent end card is not counted."""
    items = shots["shots"] if isinstance(shots, dict) else shots
    place = place or film_place(script, prompt, kits)
    texts = {ln["id"]: ln["text"] for ln in script["lines"]}
    items = [s for s in items if not str(s.get("subject", "")).startswith("punchline card:")]
    off = [s.get("id") for s in items if off_place(s, texts.get(s.get("line_id"), ""), script, place)]
    cards = sum(s.get("engine") != "3d" for s in items)
    in_place = len(items) - cards - len(off)
    n = max(1, len(items))
    scenes: dict[str, int] = {}
    for s in items:
        if s.get("engine") == "3d":
            k = (shot_scene(s) or "mountain_snow") if s.get("location") == "world" else str(s.get("location"))
            scenes[k] = scenes.get(k, 0) + 1
    return {"place": place, "shots": len(items), "in_place_3d": in_place, "motion_cards": cards,
            "off_place": len(off), "off_place_shots": off, "share_in_place_3d": round(in_place / n, 2),
            "share_motion": round(cards / n, 2), "places_used": scenes}


WORLD_MAX_CARDS = 3


def _is_number_card(s: dict, line_text: str) -> bool:
    return motion_layout(s) in ("countup", "steps") or bool(re.search(r"\d", line_text or ""))


def fit_place(plan: dict, script: dict, place: str, engines: list[str] | None = None) -> list[str]:
    """In place, for a film whose place is a world scene: every 3d shot is in that place (or a second scene its
    own line names). An office / shop shot, a world shot in another scene and a card beyond the limit become a
    shot of the film's place; a camera the neighbour already uses moves on. Returns notes. The chai stall and
    the office never survive here, not even on a chai line: mountain_snow has its own stall and steaming cup."""
    if place not in WORLD_SCENES or (engines is not None and "3d" not in engines):
        return []
    lines = {ln["id"]: ln for ln in script.get("lines") or []}
    shots = [s for s in plan.get("shots") or [] if isinstance(s, dict)]
    notes: list[str] = []
    # motion cards are for numbers, steps and rules: keep at most WORLD_MAX_CARDS, number cards first, never 2 in a row
    cards = [i for i, s in enumerate(shots) if s.get("engine") != "3d"]
    keep = sorted(cards, key=lambda i: (not _is_number_card(shots[i], (lines.get(shots[i].get("line_id")) or {}).get("text", "")), i))
    kept: set[int] = set()
    for i in keep:
        if len(kept) < WORLD_MAX_CARDS and i != 0 and i - 1 not in kept and i + 1 not in kept \
                and _is_number_card(shots[i], (lines.get(shots[i].get("line_id")) or {}).get("text", "")):
            kept.add(i)
    for i, s in enumerate(shots):
        ln = lines.get(s.get("line_id")) or {}
        text = ln.get("text", "")
        ok = line_scenes(place, text)
        was = f"{s.get('engine')} {s.get('location')}" + (f"/{shot_scene(s)}" if s.get("location") == "world" else "")
        if s.get("engine") != "3d":
            if i in kept:
                continue
            s.update(engine="3d", location="world", headline=s.get("headline") or ln.get("headline"),
                     kit_params={"time_of_day": None, "props_on": None, "props_off": None, "screen_text": None, "notes": None})
            scene, rewrite = ok[0], True
        elif s.get("location") != "world":
            s["location"] = "world"
            old = s.get("kit_params") if isinstance(s.get("kit_params"), dict) else {}
            s["kit_params"] = {"time_of_day": old.get("time_of_day"), "props_on": None, "props_off": None,
                               "screen_text": None, "notes": None}
            scene, rewrite = ok[0], True
        else:
            asked = shot_scene(s)
            scene, rewrite = (asked, False) if asked in ok else (ok[0], True)
        notes_i = fit_world_shot(s, scene, _world_weather(scene, text, place) if rewrite or not re.search(
            r"weather\s*:", str((s.get("kit_params") or {}).get("notes") or "")) else None)
        if rewrite:
            cam = s["camera"]
            s["subject"] = cut_text(f"{scene.replace('_', ' ')}: {WORLD_SCENES[scene]['shows'][cam]}", 200)
            s["prompt"] = f"world kit, scene {scene}, {cam}: fill light between camera and subject"
            notes.append(f"$.shots[{i}]: {was} is not the film's place; now world/{scene} (line {ln.get('id')})")
        elif notes_i:
            notes.append(f"$.shots[{i}]: {'; '.join(notes_i)}")
    for i in range(1, len(shots)):      # same place twice in a row: a different camera (and a matching subject)
        prev, cur = shots[i - 1], shots[i]
        if cur.get("engine") == "3d" and prev.get("engine") == "3d" and cur.get("camera") == prev.get("camera"):
            scene = shot_scene(cur) or place
            nxt = shots[i + 1].get("camera") if i + 1 < len(shots) and shots[i + 1].get("engine") == "3d" else None
            cams = WORLD_SCENES[scene]["cameras"]
            start = cams.index(cur["camera"]) if cur["camera"] in cams else 0
            for k in range(1, len(cams) + 1):
                c = cams[(start + 2 * k) % len(cams)] if len(cams) % 2 else cams[(start + k) % len(cams)]
                if c not in (prev.get("camera"), nxt):
                    cur["camera"] = c
                    break
            if str(cur.get("prompt", "")).startswith("world kit, scene"):
                cur["subject"] = cut_text(f"{scene.replace('_', ' ')}: {WORLD_SCENES[scene]['shows'][cur['camera']]}", 200)
                cur["prompt"] = f"world kit, scene {scene}, {cur['camera']}: fill light between camera and subject"
    return notes


KIT_PROPS["world"] = WORLD_PROPS
PROP_ALIASES["world"] = {}
KIT_CAPABILITIES["world"] = {
    "set": "seven outdoor / home / space places in one kit; the scene is picked in kit_params.notes as 'scene: <id>'",
    "people": "generic faceless figures that belong to each scene (see the scenes); none in sky_weather or space_moon",
    "props": {p: "" for p in WORLD_PROPS}, "screen_text_on": ("home_room TV", "travel departure board"),
    "time_of_day": ("day", "golden_hour", "dusk", "night"), "hero": None, "hero_big_on": (), "hero_late_on": (),
    "cannot": ("the `pov` camera (no scene has it); `overhead` in sky_weather", "a prop id of another scene",
               "a phone in a hand, a readable phone or laptop screen, a QR code, a payment counter",
               "a beach, a hospital, a classroom or any place that is not one of the seven scenes",
               "text anywhere except the home_room TV and the travel departure board"),
}


# ---------------------------------------------------------------- the set must match the line (T-061)

# What a line must talk about before a set, or its hero prop, may be on screen. Deliberately broad:
# a wrong "fits" leaves the choice to the Director, a wrong "does not fit" would take a good set away.
PAY_TOPIC = re.compile(
    r"\b(?:pay\w*|paid|upi|qr|scan\w*|buy\w*|bought|purchase\w*|shopping|price\w*|cost\w*|rupees?|cash|bill\w*|"
    r"refund\w*|money|transaction\w*|transfer\w*|bank\w*|debit\w*|credit\w*|merchant\w*|wallet\w*|npci|pending|"
    r"settlement|sell\w*|sold|sale)\b|₹", re.I)
STALL_TOPIC = re.compile(
    r"\b(?:shop\w*|store|stall|kirana|counter|vendor|chai\w*|tea|kettle|biscuits?|snacks?|samosas?|customers?|"
    r"market|bazaar|grocer\w*|sip\w*|brew\w*|boil\w*|simmer\w*|milk|ginger|cups?)\b", re.I)
PHONE_TOPIC = re.compile(
    r"\b(?:phones?|smartphones?|mobile|apps?|messag\w*|sms|text(?:s|ed|ing)?|call(?:s|ed|ing)?|notif\w*|whatsapp|otp|"
    r"alerts?|ring(?:s|ing)?|screens?|battery|charg\w*|scroll\w*|swip\w*|tap(?:s|ped|ping)?|online|wifi|internet|"
    r"download\w*|storage|selfies?|upi|unread|emails?|inbox|repl(?:y|ies|ied))\b", re.I)
DESK_TOPIC = re.compile(
    r"\b(?:office|desk|work|working|workplace|workday|boss|manager|laptop|computer|monitor|meetings?|deadlines?|"
    r"colleagues?|job|salary|overtime|keyboard|spreadsheet|reports?|clients?|login|password|whiteboard|cubicle|"
    r"shift|intern|appraisal|resign\w*|files?|mug|coffee)\b", re.I)
# Places no kit has. A line (or a whole film) about one of these is never drawn on an office desk or a chai stall.
ELSEWHERE = re.compile(
    r"\b(?:snow\w*|mountains?|hills?|valley\w*|glaciers?|blizzard|frost\w*|icicles?|beach\w*|sea|seaside|ocean\w*|waves?|"
    r"sand|shore\w*|rivers?|lakes?|waterfalls?|forests?|jungle|pines?|meadows?|monsoon|sunsets?|sunrise|desert|"
    r"dunes?|trek\w*|hik(?:e|es|ed|ing)|bonfire|manali|goa|shimla|ladakh|kashmir|himalaya\w*)\b", re.I)
# kit -> (the line fits the SET, the line allows the kit's payment/phone props)
SET_TOPICS: dict[str, tuple[re.Pattern, ...]] = {"shop": (STALL_TOPIC, PAY_TOPIC), "office": (DESK_TOPIC, PHONE_TOPIC)}
# kit -> (props shown only on a matching line, the topic that allows them, cameras that frame those props)
GATED_PROPS: dict[str, tuple[tuple[str, ...], re.Pattern, tuple[str, ...]]] = {
    "shop": (("qr", "phone"), PAY_TOPIC, ("closeup", "pov", "pushin")),
    "office": (("phone",), PHONE_TOPIC, ("closeup", "pov")),
}
CARD_PROMPT = "layout: kinetic; no set matches this line, so the words carry it; centred between headline band and captions"


def _film_text(script: dict) -> list[str]:
    return [str(script.get("title") or "")] + [str(ln.get("text") or "") for ln in script.get("lines") or []]


def film_elsewhere(script: dict) -> bool:
    """True when the film is set in a place no kit has (snow, a beach, a trek): the title names it, or 2+ lines do."""
    texts = _film_text(script)
    return bool(ELSEWHERE.search(texts[0])) or sum(bool(ELSEWHERE.search(t)) for t in texts[1:]) >= 2


def line_fits_kit(kit: str | None, text: str) -> bool:
    """True when the voice line talks about something the 3d kit's set really is (shop: paying, shopping, the
    stall, chai; office: desk work, a phone, a message). Kits without a topic table always fit."""
    topics = SET_TOPICS.get(kit or "")
    return topics is None or any(rx.search(text or "") for rx in topics)


def unrelated_place(kit: str | None, line_text: str, script: dict) -> bool:
    """A 3d set that contradicts the line: the line does not fit the kit AND the line, or the film as a whole,
    is about a place no kit has (a chai stall under a line about snow in Manali)."""
    if kit not in SET_TOPICS or line_fits_kit(kit, line_text):
        return False
    return bool(ELSEWHERE.search(line_text or "")) or film_elsewhere(script)


def no_set_fits(line_text: str, script: dict, locs3d: list[str]) -> bool:
    """True when every available 3d kit would be an unrelated place for this line: it gets a motion card."""
    return bool(locs3d) and all(unrelated_place(k, line_text, script) for k in locs3d)


def gated_props_allowed(kit: str | None, line_text: str, script: dict) -> bool:
    """May the kit's payment/phone props (shop: QR standee + payment phone; office: the phone) be on screen?
    Yes when the line is about paying / a phone, or the film as a whole is (its title, or a third of its lines)."""
    gate = GATED_PROPS.get(kit or "")
    if gate is None:
        return True
    rx = gate[1]
    if rx.search(line_text or ""):
        return True
    texts = _film_text(script)
    return bool(rx.search(texts[0])) or sum(bool(rx.search(t)) for t in texts[1:]) * 3 >= max(1, len(texts) - 1)


def set_violations(plan: dict, script: dict) -> list[str]:
    """What fit_sets would change, as problems (the plan is not touched). [] = every picture matches its line."""
    probe = copy.deepcopy(plan)
    return fit_sets(probe, script)


def fit_sets(plan: dict, script: dict, engines: list[str] | None = None) -> list[str]:
    """In place (T-061): the picture never contradicts the line. Returns notes of what changed.

    - A 3d shot in an unrelated place (unrelated_place) becomes a kinetic motion card that carries the line's
      headline (else its first words). Without the motion engine the shot is left alone.
    - The shop's QR standee and payment phone, and the office phone, show only when the line (or the whole
      film) is about paying / a phone: otherwise they go to props_off, leave props_on, and a camera that
      frames them (closeup, pov, a QR pushin) changes to one that shows the set."""
    lines = {ln["id"]: ln for ln in script.get("lines") or []}
    shots = [s for s in plan.get("shots") or [] if isinstance(s, dict)]
    can_card = engines is None or "motion" in engines
    notes: list[str] = []
    for i, s in enumerate(shots):
        ln = lines.get(s.get("line_id"))
        kit = s.get("location")
        if s.get("engine") != "3d" or ln is None or kit not in SET_TOPICS:
            continue
        text = ln["text"]
        def to_card(why: str) -> None:
            card = (ln.get("headline") or "").strip()
            card = card if card and len(_words(card)) <= CARD_MAX_WORDS else first_words(text)
            s.update(engine="motion", location="free", prompt=CARD_PROMPT, headline=None,
                     subject=cut_text(f"kinetic text card: {card}", 200), kit_params=_card_params(card, None))
            notes.append(f"$.shots[{i}]: {why} (line {ln['id']}: {text!r}); now a motion card")

        if can_card and unrelated_place(kit, text, script):
            to_card(f"the {kit} set contradicts the line")
            continue
        kp = s.get("kit_params")
        if not isinstance(kp, dict) or gated_props_allowed(kit, text, script):
            continue
        hide, _, hero_cams = GATED_PROPS[kit]
        # shop: with the customer hidden a wide shot is a still frame (the Critic then asks for a pushin, which
        # ends on the empty QR spot: live film f102ededfc43), so the moving counter shot is preferred
        still = kit == "shop" and s.get("camera") == "wide" and not any(
            shots[j].get("camera") == "tracking" and shots[j].get("location") == kit
            for j in (i - 1, i + 1) if 0 <= j < len(shots))
        if still:
            cam_note = ["camera wide -> tracking"]
            s["camera"] = "tracking"
        elif s.get("camera") in hero_cams:   # that camera frames the hidden prop: move to one that shows the set
            near = {shots[j].get("camera") for j in (i - 1, i + 1)
                    if 0 <= j < len(shots) and shots[j].get("location") == kit and shots[j].get("engine") == "3d"}
            free = [c for c in ("tracking", "wide", "low", "overhead")
                    if camera_ok(kit, c) and c not in hero_cams and c not in near]
            if not free and can_card:
                to_card(f"no {kit} camera is left that avoids the QR / phone")
                continue
            cam_note = [f"camera {s['camera']} -> {free[0]}"] if free else []
            s["camera"] = free[0] if free else s["camera"]   # no card engine and no free camera: keep the angle
        else:
            cam_note = []
        off = [p for p in (kp.get("props_off") or []) if isinstance(p, str)]
        on = [p for p in (kp.get("props_on") or []) if isinstance(p, str)]
        if kit == "shop" and "customer" not in on:   # the customer's pose is holding the phone up to the QR
            hide = hide + ("customer",)
        changed = [p for p in hide if p not in off or p in on]
        kp["props_off"] = off + [p for p in hide if p not in off]
        kp["props_on"] = [p for p in on if p not in hide] or None
        if kp.get("screen_text") and kit == "shop":   # the shop's only screen is the hidden phone
            kp["screen_text"] = None
        changed += cam_note
        if changed:
            notes.append(f"$.shots[{i}]: line {ln['id']} is not about {'paying' if kit == 'shop' else 'a phone'}; "
                         f"hidden/changed {changed}")
    return notes


# ---------------------------------------------------------------- rules

def check_plan(plan: dict, script: dict, engines: list[str], kits: list[str]) -> list[str]:
    """Rules for the model's creative choices (before timing). Empty list = OK."""
    problems: list[str] = []
    shots = plan.get("shots") or []
    ids = [ln["id"] for ln in script["lines"]]
    locs3d = kit_locations(kits)
    if not shots:
        return ["$.shots: no shots"]
    if shots[0].get("line_id") != ids[0]:
        problems.append(f"$.shots[0].line_id: the first shot must show the hook (line {ids[0]}), got {shots[0].get('line_id')}")
    prev = 0
    for i, s in enumerate(shots):
        lid, eng, loc = s.get("line_id"), s.get("engine"), s.get("location")
        if lid not in ids:
            problems.append(f"$.shots[{i}].line_id: {lid} is not a script line id")
        elif ids.index(lid) < prev:
            problems.append(f"$.shots[{i}].line_id: shots must follow line order (line {lid} after a later line)")
        else:
            prev = ids.index(lid)
        if eng not in engines:
            problems.append(f"$.shots[{i}].engine: '{eng}' is not allowed on this tier/kit set; use one of {engines}")
        if eng != "motion" and not camera_ok(loc, s.get("camera")):
            problems.append(f"$.shots[{i}].camera: the {loc} kit does not support camera '{s.get('camera')}'; "
                            f"use one of {supported_cameras(loc)}")
        if eng == "3d":
            bad = capability_violations(s)
            if bad:
                problems.append(f"$.shots[{i}]: the {loc} kit cannot show {', '.join(bad)}; a shot may only ask for what "
                                f"its kit can show (subject, prompt, notes). Use a motion card or the nearest visible prop")
            if loc not in locs3d:
                problems.append(f"$.shots[{i}].location: 3d shots need a real kit, one of {locs3d}; got '{loc}'")
            elif loc == "world":
                sid = shot_scene(s)
                if sid not in WORLD_SCENES:
                    problems.append(f"$.shots[{i}].kit_params.notes: a world shot names its scene as 'scene: <id>', one "
                                    f"of {list(WORLD_SCENES)}; got {sid!r}")
                elif s.get("camera") not in WORLD_SCENES[sid]["cameras"]:
                    problems.append(f"$.shots[{i}].camera: scene {sid} has no '{s.get('camera')}' camera; use one of "
                                    f"{list(WORLD_SCENES[sid]['cameras'])}")
            if not isinstance(s.get("kit_params"), dict):
                problems.append(f"$.shots[{i}].kit_params: 3d shots need kit_params")
            elif loc in KIT_PROPS:
                for key in ("props_on", "props_off"):
                    bad = [p for p in (s["kit_params"].get(key) or []) if not prop_ok(loc, p)]
                    if bad:
                        problems.append(f"$.shots[{i}].kit_params.{key}: {bad} are not props of the {loc} kit "
                                        f"(an unknown id fails the render); use only {kit_props(loc)}")
        elif eng == "motion":
            if loc != "free":
                problems.append(f"$.shots[{i}].location: motion cards use location 'free', got '{loc}'")
            problems += _check_motion_card(i, s)
        elif s.get("kit_params") is not None:
            problems.append(f"$.shots[{i}].kit_params: must be null for {eng} shots")
    missing = [lid for lid in ids if lid not in {s.get("line_id") for s in shots}]
    if missing:
        problems.append(f"$.shots: every line needs at least one shot; missing lines {missing}")
    problems += _check_variety(shots, script, engines, locs3d)
    return problems


def _settings(shots: list[dict], engines: list[str], locs3d: list[str]) -> int:
    """How many genuinely different settings the film can cut between: each real 3d kit, the motion
    cards (one setting), and generated clips only if the plan actually uses one."""
    n = len(locs3d) if "3d" in engines else 0
    n += "motion" in engines
    n += any(s.get("engine") == "generated" for s in shots)
    return n


def _check_variety(shots: list[dict], script: dict, engines: list[str], locs3d: list[str]) -> list[str]:
    """Film rule 3. 'free' (motion cards) is not a place.

    - at least 2 distinct real places when 2+ 3d kits are available (a generated shot's location
      counts only when the plan uses one);
    - the first shot of every scene_break line changes location OR engine from the shot before it
      (only when the film has 2+ settings to cut between);
    - no two adjacent shots share location and camera (motion cards are exempt: the kit ignores camera).
    """
    problems: list[str] = []
    places = {s.get("location") for s in shots if s.get("engine") in ("3d", "generated") and s.get("location") != "free"}
    # T-061: a film set where no kit is (snow, a beach) is not forced into 2 unrelated sets
    if (len(script["lines"]) > 3 and "3d" in engines and len(locs3d) >= 2 and len(places) < 2
            and not film_elsewhere(script)):
        problems.append(f"$.shots[*].location: use at least 2 different real places (3d kits {locs3d}); "
                        f"got {sorted(places)} ('free' motion cards do not count)")
    breaks = {ln["id"] for ln in script["lines"] if ln.get("scene_break")}
    texts = {ln["id"]: ln["text"] for ln in script["lines"]}
    can_change = _settings(shots, engines, locs3d) >= 2
    seen: set = set()
    for i in range(1, len(shots)):
        prev, cur = shots[i - 1], shots[i]
        lid = cur.get("line_id")
        same_place = cur.get("location") == prev.get("location") and cur.get("engine") == prev.get("engine")
        cards_only = (cur.get("engine") == "motion" and no_set_fits(texts.get(lid, ""), script, locs3d)) or (
            cur.get("location") == "world" and cur.get("engine") == "3d")   # one place: a new angle is the cut
        if lid in breaks and lid not in seen and can_change and same_place and not cards_only:
            problems.append(f"$.shots[{i}].location: line {lid} is a scene_break; change location or engine from "
                            f"'{prev.get('location')}' ({prev.get('engine')})")
        seen.add(lid)
        if (same_place and cur.get("location") != "free" and cur.get("camera") == prev.get("camera")):
            problems.append(f"$.shots[{i}].camera: same location '{cur.get('location')}' and camera "
                            f"'{cur.get('camera')}' as the shot before; change one")
    return problems


def motion_layout(shot: dict) -> str:
    """The motion kit layout a shot asks for (tag in prompt, else kit_params.notes), default kinetic."""
    kp = shot.get("kit_params") or {}
    for text in (kp.get("notes") or "", shot.get("prompt") or ""):
        m = LAYOUT_TAG.search(text)
        if m:
            return m.group(1).lower().replace("-", "")
    return "kinetic"


def _check_motion_card(i: int, s: dict) -> list[str]:
    """Motion cards: kit_params null, or only screen_text/notes set; countup needs a number,
    steps needs 'A -> B -> C' in screen_text."""
    problems: list[str] = []
    kp = s.get("kit_params")
    if kp is not None:
        extra = [k for k in ("time_of_day", "props_on", "props_off") if kp.get(k) is not None]
        if extra:
            problems.append(f"$.shots[{i}].kit_params: motion cards only use screen_text/notes; set {extra} to null")
    layout = motion_layout(s)
    screen = (kp or {}).get("screen_text") or ""
    if layout == "countup" and not re.search(r"\d", screen):
        problems.append(f"$.shots[{i}].kit_params.screen_text: layout countup needs the number in screen_text "
                        f"(e.g. '₹470 crore', '2 s')")
    if layout == "steps" and len([p for p in FLOW_SEP.split(screen) if p.strip()]) < 2:
        problems.append(f"$.shots[{i}].kit_params.screen_text: layout steps needs 'A -> B -> C' in screen_text")
    return problems


def check_shots(shots: dict, voice_seconds: float, end_card: bool = False) -> list[str]:
    """Durations: every shot 2.5-5 s, total = voice (+ end card) within 0.1 s. Run after validate()."""
    items = shots["shots"]
    problems = [f"$.shots[{i}].seconds: {s['seconds']} s is outside 2.5-5 s"
                for i, s in enumerate(items) if not 2.5 - 1e-9 <= s["seconds"] <= 5 + 1e-9]
    total = sum(s["seconds"] for s in items)
    want = voice_seconds + (END_CARD_CS / 100 if end_card else 0)
    if abs(total - want) > 0.1:
        problems.append(f"$.shots: shots sum to {total:.2f} s, voice needs {want:.2f} s")
    return problems


# ---------------------------------------------------------------- timing (code, not the model)

def _cs(x: float) -> int:
    return int(round(float(x) * 100))


def line_spans(timeline: list[dict]) -> list[tuple[int, int, int]]:
    """(line_id, start_cs, end_cs) per line: cuts sit in the middle of each pause."""
    spans = []
    n = len(timeline)
    for i, t in enumerate(timeline):
        a = 0 if i == 0 else (_cs(timeline[i - 1]["end"]) + _cs(t["start"])) // 2
        b = _cs(t["end"]) if i == n - 1 else (_cs(t["end"]) + _cs(timeline[i + 1]["start"])) // 2
        spans.append((t["line_id"], a, b))
    return spans


def _next_camera(cam: str, avoid: str | None = None, location: str | None = None) -> str:
    """The next camera after cam in CAMERAS order that differs from cam and avoid and that the
    location's kit supports (UNSUPPORTED_CAMERAS)."""
    i = CAMERAS.index(cam) if cam in CAMERAS else 0
    for k in range(1, len(CAMERAS) + 1):
        c = CAMERAS[(i + k) % len(CAMERAS)]
        if c != cam and c != avoid and camera_ok(location, c):
            return c
    return cam if camera_ok(location, cam) else supported_cameras(location)[0]


def time_shots(plan_shots: list[dict], timeline: list[dict]) -> list[dict]:
    """Give each planned shot start/seconds from the timeline, then merge <2.5 s and split >5 s.

    Deterministic; returns new shot dicts with ids 1..n. Raises DirectorError if the voice
    is too short for a valid film (3 shots of 2.5 s).
    """
    by_line: dict[int, list[dict]] = {}
    for s in plan_shots:
        by_line.setdefault(s["line_id"], []).append(copy.deepcopy(s))
    # (shot, start_cs, end_cs)
    segs: list[list] = []
    for lid, a, b in line_spans(timeline):
        group = by_line.get(lid)
        if not group:  # no shot for this line: the previous shot holds over it
            if segs:
                segs[-1][2] = b
                continue
            group = [copy.deepcopy(plan_shots[0])]
        k = len(group)
        # never cut a line into pieces shorter than 2.5 s
        k = max(1, min(k, (b - a) // MIN_CS))
        group = group[:k]
        for j, shot in enumerate(group):
            segs.append([shot, a + (b - a) * j // k, a + (b - a) * (j + 1) // k])
    if not segs or segs[-1][2] < 3 * MIN_CS:
        raise DirectorError(f"voice is {segs[-1][2] / 100 if segs else 0:.2f} s; a film needs at least 7.5 s")

    # merge: shortest offender first; prefer the neighbour that keeps the result <= 5 s
    while True:
        short = [i for i, s in enumerate(segs) if s[2] - s[1] < MIN_CS]
        if not short:
            break
        i = min(short, key=lambda x: (segs[x][2] - segs[x][1], x))
        cands = [j for j in (i - 1, i + 1) if 0 <= j < len(segs)]
        # first choice: borrow the missing time from a neighbour that stays >= 2.5 s (both pictures kept)
        need = MIN_CS - (segs[i][2] - segs[i][1])
        donors = [j for j in cands if (segs[j][2] - segs[j][1]) - need >= MIN_CS]
        if donors:
            j = max(donors, key=lambda c: (segs[c][2] - segs[c][1], c))
            if j > i:
                segs[i][2] += need
                segs[j][1] += need
            else:
                segs[i][1] -= need
                segs[j][2] -= need
            continue
        # else merge
        merged_len = {j: max(segs[i][2], segs[j][2]) - min(segs[i][1], segs[j][1]) for j in cands}
        j = min(cands, key=lambda c: (merged_len[c] > MAX_CS, merged_len[c], c))
        lo, hi = min(i, j), max(i, j)
        a, b = segs[lo], segs[hi]
        if lo == 0:
            keep = a[0]  # the hook picture stays first
        else:
            keep = a[0] if (a[2] - a[1]) >= (b[2] - b[1]) else b[0]
        segs[lo:hi + 1] = [[keep, a[1], b[2]]]

    # split: > 5 s -> ceil(d/5) equal parts, each with a fresh camera
    out: list[list] = []
    for shot, a, b in segs:
        d = b - a
        n = max(1, math.ceil(d / MAX_CS))
        prev_cam = None
        for j in range(n):
            part = copy.deepcopy(shot)
            if j:
                part["camera"] = _next_camera(prev_cam or shot["camera"], avoid=shot["camera"] if j > 1 else None,
                                              location=part.get("location"))
                part["headline"] = None
            prev_cam = part["camera"]
            out.append([part, a + d * j // n, a + d * (j + 1) // n])

    # schema minItems 3: a 7.5-10 s voice can end with 1-2 shots; re-cut the film into equal thirds
    # (each 2.5-3.33 s) and give each third the picture playing at its midpoint.
    if len(out) < 3:
        total_a, total_b = out[0][1], out[-1][2]
        d = total_b - total_a
        thirds = []
        for j in range(3):
            a, b = total_a + d * j // 3, total_a + d * (j + 1) // 3
            mid = (a + b) // 2
            src = next(seg for seg in out if seg[1] <= mid < seg[2] or seg is out[-1])
            part = copy.deepcopy(src[0])
            if thirds and thirds[-1][0].get("_src") is src:
                part["camera"] = _next_camera(thirds[-1][0]["camera"], avoid=src[0]["camera"],
                                              location=part.get("location"))
                part["headline"] = None
            part["_src"] = src
            thirds.append([part, a, b])
        out = thirds

    shots = []
    for idx, (shot, a, b) in enumerate(out, start=1):
        shot = {k: v for k, v in shot.items() if not k.startswith("_")}
        shot.update(id=idx, start=round(a / 100, 2), seconds=round((b - a) / 100, 2))
        if shots and shots[-1]["location"] == shot["location"] and shots[-1]["camera"] == shot["camera"]:
            nxt = out[idx][0]["camera"] if idx < len(out) else None
            shot["camera"] = _next_camera(shot["camera"], avoid=nxt, location=shot["location"])
        shots.append(shot)
    return shots


def fix_hero_cameras(shots: list[dict]) -> None:
    """In place (T-037): a 3d shot must not show its kit's hero prop (the office phone) from a camera where it is
    small. wide: the prop is tiny; asking for it in props_on is the fault. pushin: the prop is tiny at the start
    and large only at the end, so a shot whose subject is the hero (id in props_on or the word in subject) is not
    a pushin. The camera changes to one that frames it (KIT_CAPABILITIES hero_big_on, one that no neighbour in
    the same kit uses). None free: a wide shot drops the hero id from props_on; a pushin is left as it is."""
    for i, s in enumerate(shots):
        cam = s.get("camera")
        if s.get("engine") != "3d" or cam not in ("wide", "pushin"):
            continue
        cap = KIT_CAPABILITIES.get(s.get("location") or "")
        kp = s.get("kit_params")
        hero = cap and cap.get("hero")
        if not hero or not isinstance(kp, dict):
            continue
        asked = hero in (kp.get("props_on") or [])
        if cam == "pushin" and cap.get("late_is_a_reveal"):
            continue
        if cam == "pushin" and not asked:
            asked = bool(re.search(rf"\b{re.escape(hero)}\b", s.get("subject") or "", re.I))
        if not asked:
            continue
        near = {shots[j].get("camera") for j in (i - 1, i + 1)
                if 0 <= j < len(shots) and shots[j].get("location") == s.get("location")}
        free = [c for c in cap["hero_big_on"] if camera_ok(s["location"], c) and c not in near]
        if free:
            s["camera"] = free[0]
        elif cam == "wide":
            kp["props_on"] = [p for p in kp["props_on"] if p != hero] or None


def _card_params(text: str, old: dict | None) -> dict:
    """A motion card's kit_params: only screen_text (and the old notes) set."""
    return {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": text,
            "notes": (old or {}).get("notes")}


def fix_cards(shots: list[dict], script: dict) -> None:
    """In place: every motion card gets a SHORT screen_text (<= 6 words): a number, 'A -> B -> C', or
    the first words of its voice line. The kit prints the whole subject sentence when screen_text is
    missing, so a card is never left without one and a long model text is replaced (T-036)."""
    texts = {ln["id"]: ln["text"] for ln in script["lines"]}
    for s in shots:
        if s.get("engine") != "motion":
            continue
        kp = s.get("kit_params") or {}
        st = " ".join((kp.get("screen_text") or "").split())
        layout = motion_layout(s)
        if layout == "steps" and len([p for p in FLOW_SEP.split(st) if p.strip()]) >= 2:
            new = cut_text(st, 60)
            if len([p for p in FLOW_SEP.split(new) if p.strip()]) < 2:   # the cut left one node: a plain card
                new = short_card_text("", texts.get(s.get("line_id"), ""), s.get("prompt") or "")
        elif layout == "countup" and re.search(r"\d", st):
            nums = [m.group(0).strip() for m in NUMBER.finditer(st) if re.search(r"\d", m.group(0))]
            new = st if len(_words(st)) <= CARD_MAX_WORDS and len(st) <= 60 else (nums[0] if nums else first_words(st))
        else:
            new = short_card_text(st, texts.get(s.get("line_id"), ""), s.get("prompt") or "")
        if new != kp.get("screen_text") or s.get("kit_params") is None:
            s["kit_params"] = _card_params(new, kp)


def _end_card(script: dict, start_cs: int, next_id: int, engines: list[str]) -> dict:
    return {
        "id": next_id, "line_id": script["lines"][-1]["id"], "engine": "motion" if "motion" in engines else engines[0],
        "location": "free", "camera": "pushin", "start": round(start_cs / 100, 2), "seconds": END_CARD_CS / 100,
        "subject": cut_text(f"punchline card: {script.get('punchline_card') or script['title']}", 200),
        "prompt": "layout: kinetic; silent end card, punchline in two lines, AI-generated label bottom-left",
        "kit_params": _card_params(_end_text(script.get("punchline_card") or script["title"]), None),
        "ref_image": None, "headline": None,
    }


def assemble(plan: dict, script: dict, timeline: list[dict], tier: str, engines: list[str],
             end_card: bool = False) -> dict:
    """Plan (model or stub) -> timed shots.json dict (not yet validated)."""
    shots = time_shots(plan["shots"], timeline)
    fix_hero_cameras(shots)
    fix_cards(shots, script)
    if end_card:
        voice_cs = _cs(timeline[-1]["end"])
        shots.append(_end_card(script, voice_cs, len(shots) + 1, engines))
    target = min(65, max(15, float(script.get("target_seconds") or 60)))
    return {"film": {"title": script["title"], "aspect": "9:16", "target_seconds": target, "tier": tier},
            "shots": shots}


def finalize(plan: dict, script: dict, timeline: list[dict], tier: str, engines: list[str], kits: list[str],
             end_card: bool = False, place: str | None = None) -> dict:
    """check_plan -> assemble -> validate + check_shots_timeline + check_shots. Raises SchemaValidationError."""
    place = place or film_place(script, None, kits)
    kits = place_kits(place, kits)
    # T-061: the picture is in the film's place (world scenes), and a set never contradicts the line (office / shop)
    for note in (fit_place(plan, script, place, engines) if place in WORLD_SCENES else fit_sets(plan, script, engines)):
        log.info("director: %s", note)
    problems = check_plan(plan, script, engines, kits)
    if problems:
        raise SchemaValidationError("shots", problems)
    try:
        out = assemble(plan, script, timeline, tier, engines, end_card)
    except (KeyError, TypeError) as e:
        raise SchemaValidationError("shots", [f"$.shots: malformed shot ({e!r})"]) from e
    validate("shots", out)
    problems = check_shots_timeline(out) + check_shots(out, _cs(timeline[-1]["end"]) / 100, end_card)
    if out["shots"][0]["line_id"] != script["lines"][0]["id"]:
        problems.append("$.shots[0]: the first shot must show the hook subject (line 1)")
    if problems:
        raise SchemaValidationError("shots", problems)
    return out


# ---------------------------------------------------------------- stub

def stub_plan(script: dict, engines: list[str], kits: list[str]) -> dict:
    """Deterministic plan. The fixture script gets the fixture's shots (locations mapped onto the
    available kits); any other script gets one shot per line, alternating 3d kits and motion cards."""
    fixture = json.loads(STUB_FIXTURE.read_text())
    use_fixture = script["title"] == fixture["film"]["title"]
    locs3d = kit_locations(kits)
    by_line: dict[int, list[dict]] = {}
    for s in fixture["shots"]:
        if "punchline card" not in s["subject"]:
            by_line.setdefault(s["line_id"], []).append(s)
    shots = []
    for i, ln in enumerate(script["lines"]):
        src = by_line.get(ln["id"]) if use_fixture else None
        if not src:
            three_d = "3d" in engines and locs3d and (i % 2 == 0 or "motion" not in engines)
            src = [{
                "engine": "3d" if three_d else "motion",
                "location": locs3d[(i // 2) % len(locs3d)] if three_d else "free",
                "camera": CAMERAS[i % len(CAMERAS)],
                "subject": cut_text(ln["text"], 120),
                "prompt": ("3d kit shot: practical light on the hero prop, fill light between camera and subject"
                           if three_d else "Kinetic type layout; subject centred between the headline band and captions"),
                "kit_params": ({"time_of_day": "night", "props_on": None, "props_off": None,
                                "screen_text": None, "notes": None} if three_d else None),
                "ref_image": None,
                "headline": _topic_headline(script, ln, i, three_d),
            }]
        for s in src:
            s = copy.deepcopy(s)
            s.update(line_id=ln["id"], start=0, seconds=3)
            if s["engine"] == "3d":
                loc = s["location"] if s["location"] in locs3d else STUB_LOCATION_MAP.get(s["location"])
                if "3d" not in engines or not locs3d:
                    s.update(engine="motion", location="free", kit_params=None)
                else:
                    s["location"] = loc if loc in locs3d else locs3d[i % len(locs3d)]
                    _fit_3d(s, ln["text"], from_fixture=bool(use_fixture and by_line.get(ln["id"])))
            elif s["engine"] not in engines:
                if "3d" in engines and locs3d:
                    _to_3d(s, locs3d[i % len(locs3d)], ln["text"])
                else:
                    s.update(engine="motion", location="free", kit_params=None)
            if s["engine"] == "motion":
                _tag_motion(s, ln["text"], sum(1 for x in shots if x["line_id"] == ln["id"] and x["engine"] == "motion"))
            elif not camera_ok(s["location"], s["camera"]):
                s["camera"] = _next_camera(s["camera"], location=s["location"])
            shots.append(s)
    _repair_variety(shots, script, engines, locs3d)
    _sanitize_capabilities(shots)
    return {"film": {}, "shots": shots}


NEUTRAL_SUBJECT = {"office": "a phone standing upright on the desk, screen lit, a lamp beside it",
                   "shop": "the QR standee on the counter and a phone held up to it"}


def _sanitize_capabilities(shots: list[dict]) -> None:
    """Stub: the subject copies the voice line, which may talk about a face-down phone or a shutter. A 3d shot
    never asks for what its kit cannot show: the subject becomes the kit's nearest visible prop."""
    for s in shots:
        if capability_violations(s):
            s["subject"] = NEUTRAL_SUBJECT.get(s.get("location"), "the main prop of the set, lit")
            s["prompt"] = "3d kit shot: practical light on the hero prop, fill light between camera and subject"
            kp = s.get("kit_params")
            if isinstance(kp, dict):
                kp["notes"] = None
                if capability_violations({**s, "kit_params": {"screen_text": kp.get("screen_text")}}):
                    kp["screen_text"] = None


def _flow_nodes(text: str) -> list[str]:
    """'It debits you first, then NPCI tells the bank' -> ['It debits you', 'NPCI tells the bank'] (2-4 nodes)."""
    parts = [p.strip(" .,!?") for p in re.split(r",?\s*(?:\bthen\b|\bgoes to\b|\bpasses to\b|->|→|,)\s*", text, flags=re.I)]
    nodes = [" ".join(p.split()[:3]) for p in parts if p]
    return nodes[:4]


def _tag_motion(s: dict, line_text: str, nth: int = 0) -> None:
    """Stub: pick the motion layout from the line. Digit -> countup (the nth number), flow -> steps, else kinetic."""
    body = LAYOUT_TAG.sub("", s.get("prompt") or "").lstrip(" ;")
    body = re.sub(r"^Kinetic type layout;\s*", "", body)
    layout, screen = "kinetic", None
    nums = [m.group(0).strip() for m in NUMBER.finditer(line_text) if re.search(r"\d", m.group(0))]
    nodes = _flow_nodes(line_text) if FLOW_WORDS.search(line_text) else []
    if nums:
        layout, screen = "countup", cut_text(nums[nth % len(nums)], 60)
    elif len(nodes) >= 2:
        layout, screen = "steps", cut_text(" -> ".join(nodes), 60)
    s["prompt"] = f"layout: {layout}; {body}" if body else f"layout: {layout}"
    if screen is None:  # kinetic: the first words of the voice line, never the subject sentence (T-036)
        screen = short_card_text("", line_text, s["prompt"])
    s["kit_params"] = _card_params(screen, None)


def _to_3d(s: dict, kit: str, line_text: str = "") -> None:
    s.update(engine="3d", location=kit,
             prompt="3d kit shot: practical light on the hero prop, fill light between camera and subject",
             kit_params={"time_of_day": "night", "props_on": None, "props_off": None, "screen_text": None, "notes": None})
    _fit_3d(s, line_text, from_fixture=False)


def _fit_3d(s: dict, line_text: str, from_fixture: bool) -> None:
    """Stub: a 3d shot only names props its kit has. Fixture shots keep their props mapped onto the
    kit's nearest ids; other shots get props for what the line talks about (keywords) and, when the
    line has a number, that number on the in-scene screen. Never leaves an unknown id behind."""
    kp = s.get("kit_params")
    if not isinstance(kp, dict):
        return
    loc = s["location"]
    if from_fixture:
        kp["props_on"] = fit_props(loc, kp.get("props_on"))
        kp["props_off"] = fit_props(loc, kp.get("props_off"))
    else:
        kp["props_on"] = fit_props(loc, kp.get("props_on"), mapping=False) or topic_props(loc, line_text)
        kp["props_off"] = fit_props(loc, kp.get("props_off"), mapping=False)
        nums = [m.group(0).strip() for m in NUMBER.finditer(line_text) if re.search(r"\d", m.group(0))]
        if nums and not kp.get("screen_text"):
            kp["screen_text"] = cut_text(nums[0], 60)


def _topic_headline(script: dict, ln: dict, i: int, three_d: bool) -> str | None:
    """Stub headline that carries the topic: the line's own headline, else the film title on the hook
    line, else the first words of a scene_break line on a 3d shot (a card already shows its text)."""
    if ln.get("headline"):
        return cut_text(ln["headline"], HEADLINE_MAX)
    if i == 0:
        title = (script.get("title") or "").strip()
        return first_words(title, 6, HEADLINE_MAX) or None
    if ln.get("scene_break") and three_d:
        return first_words(ln["text"], 4, HEADLINE_MAX) or None
    return None


def _repair_variety(shots: list[dict], script: dict, engines: list[str], locs3d: list[str]) -> None:
    """Stub: make the plan pass _check_variety. A scene_break that lands in the same setting moves to
    another kit, else flips engine (3d <-> motion card); same place + camera twice changes the camera."""
    breaks = {ln["id"] for ln in script["lines"] if ln.get("scene_break")}
    texts = {ln["id"]: ln["text"] for ln in script["lines"]}
    can_change = _settings(shots, engines, locs3d) >= 2
    seen: set = set()
    for i in range(1, len(shots)):
        prev, cur = shots[i - 1], shots[i]
        lid = cur["line_id"]
        same = cur["location"] == prev["location"] and cur["engine"] == prev["engine"]
        if lid in breaks and lid not in seen and can_change and same:
            others = [k for k in locs3d if k != prev["location"]]
            if cur["engine"] == "3d" and others:
                cur["location"] = others[0]
                _fit_3d(cur, texts[lid], from_fixture=False)
            elif cur["engine"] == "3d" and "motion" in engines:
                cur.update(engine="motion", location="free", kit_params=None,
                           prompt="layout: kinetic; subject centred between the headline band and captions")
                _tag_motion(cur, texts[lid])
            elif cur["engine"] == "motion" and "3d" in engines and locs3d:
                _to_3d(cur, others[0] if others else locs3d[0], texts[lid])
        seen.add(lid)
        if cur["engine"] != "motion" and not camera_ok(cur["location"], cur["camera"]):
            cur["camera"] = _next_camera(cur["camera"], avoid=prev["camera"], location=cur["location"])
        if (cur["location"] == prev["location"] and cur["engine"] == prev["engine"]
                and cur["location"] != "free" and cur["camera"] == prev["camera"]):
            nxt = shots[i + 1]["camera"] if i + 1 < len(shots) else None
            cur["camera"] = _next_camera(cur["camera"], avoid=nxt, location=cur["location"])


# ---------------------------------------------------------------- client plumbing

def system_prompt() -> str:
    """prompts/director.md + the kit capability table (KIT_CAPABILITIES) as hard limits."""
    return PROMPT_PATH.read_text().rstrip() + "\n\n## What each kit can show (hard limits)\n" + capability_text() + "\n"


def _call(client, user_text: str, meta: dict) -> str:
    """One structured-output call via studio.llm (client None = the LLM_PROVIDER provider)."""
    return llm.complete(system=system_prompt(), text=user_text, schema=api_schema("shots"), effort="low",
                        max_tokens=MAX_TOKENS, client=client, meta=meta, error=DirectorError, agent="director")


def _parse(text: str) -> dict:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        raise SchemaValidationError("shots", [f"$: not valid JSON ({e})"]) from e
    if not isinstance(obj, dict) or not isinstance(obj.get("shots"), list):
        raise SchemaValidationError("shots", ["$.shots: expected an object with a shots array"])
    return obj


def _set_hint(script: dict, locs3d: list[str]) -> list[str]:
    """Extra lines for a film set where no kit is (T-061). Empty for every other film, so their request is unchanged."""
    if not film_elsewhere(script) or not locs3d or "world" in locs3d:
        return []
    fit = [f"line {ln['id']}: {', '.join(k for k in locs3d if line_fits_kit(k, ln['text']))}"
           for ln in script["lines"] if any(line_fits_kit(k, ln["text"]) for k in locs3d)]
    return ["This film is set in a place NO kit has. Never draw that place with an unrelated set: every line gets a "
            "motion card (kinetic words, a count-up or steps), EXCEPT lines that are themselves about a kit's set. "
            + ("Lines a set fits: " + "; ".join(fit) + "." if fit else "No line fits a set: plan motion cards only.")
            + " For this film the limits on motion cards (at most 3, spacing, not on the last shot, the 2-kit rule) "
            "do not apply; vary the card layouts and the words instead."]


def _place_lines(script: dict, place: str | None) -> list[str]:
    """The film's PLACE for the request (world films only; office / shop films get no extra text)."""
    if place not in WORLD_SCENES:
        return []
    sc = WORLD_SCENES[place]
    second = {ln["id"]: line_scenes(place, ln["text"])[1:] for ln in script["lines"]}
    extra = "; ".join(f"line {i}: {' or '.join(v)}" for i, v in second.items() if v)
    return [f"PLACE: this film is set in the world scene `{place}` ({sc['what']}). Every 3d shot has location `world` "
            f"and kit_params.notes `scene: {place}; weather: {sc['weather']}` (change the weather or time_of_day only "
            f"when the line says so). Tell the story with this place: {WORLD_MAX_CARDS} motion cards at most, and only "
            "for a number, a rule or steps; every other line is a 3d shot of the place, the hook and the last line "
            "included. Vary the camera on every shot and write each subject from what that camera shows in this "
            "scene. A scene_break inside the place is a new camera and, if it suits, a new time_of_day. "
            + (f"A second scene is allowed only here: {extra}. " if extra else "No other scene is allowed. ")
            + "No office, no shop: a chai or tea line is drawn with this place's own stall, kettle or cup."]


def user_message(script: dict, timeline: list[dict], tier: str, engines: list[str], kits: list[str],
                 kit_notes: dict[str, str] | None = None, place: str | None = None) -> str:
    durs = {t["line_id"]: round(float(t["end"]) - float(t["start"]), 2) for t in timeline}
    lines = "\n".join(
        f"- line {ln['id']} [{ln['beat']}{', scene_break' if ln['scene_break'] else ''}] "
        f"{durs.get(ln['id'], 0):.2f} s spoken | headline: {json.dumps(ln.get('headline'))} | {ln['text']}"
        for ln in script["lines"]
    )
    locs3d = kit_locations(kits)
    kit_lines = []
    for k in kits:
        note = (kit_notes or {}).get(k)
        if k == "motion":
            kit_lines.append(f"- motion: kinetic-type / chart / icon cards (engine motion, location free){': ' + note if note else ''}")
        elif k == "world" and k in locs3d:
            kit_lines.append("- world: 3D places (engine 3d, location world); the scene goes in kit_params.notes as "
                             f"'scene: <id>' (ids: {', '.join(WORLD_SCENES)}); cameras {list(_WORLD_CAMS)}, never pov")
        elif k in locs3d:
            bad = sorted(UNSUPPORTED_CAMERAS.get(k, ()))
            cams = f"; cameras {supported_cameras(k)} only (never {bad})" if bad else ""
            props = f" Prop ids (props_on / props_off, no others): {', '.join(kit_props(k))}." if kit_props(k) else ""
            kit_lines.append(f"- {k}: 3D set (engine 3d, location {k}{cams}){props}{': ' + note if note else ''}")
    total = float(timeline[-1]["end"])
    return "\n".join([
        f"Film: {script['title']} ({script.get('genre')}, language {script.get('language')}), tier {tier}.",
        f"Measured voice: {total:.2f} s, {len(script['lines'])} lines.",
        f"Engines allowed: {engines}.",
        "Kits available:", *kit_lines,
        "Hard limits: a shot may only ask for what its kit can show (see 'What each kit can show'). If a line needs "
        "something else (a face-down or dark phone, a shutter, a door, rain, a crowd), use a motion card or the nearest visible prop.",
        *_set_hint(script, locs3d),
        *_place_lines(script, place),
        "", "Lines (measured length of each spoken line):", lines,
        "", "Plan the shots. Code sets start/seconds from the audio: put start 0 and seconds 3 on every shot.",
        "Lines over 5 s spoken get 2 shots; lines under 5 s get 1. Shot 1 shows the hook subject of line 1.",
    ])


# ---------------------------------------------------------------- public API

def direct_film(
    script: dict,
    timeline: list[dict],
    tier: str = "draft",
    kits: Iterable[str] = DEFAULT_KITS,
    *,
    end_card: bool = False,
    kit_notes: dict[str, str] | None = None,
    client=None,
    meta: dict | None = None,
    prompt: str | None = None,
) -> dict:
    """Plan and time the shots for a voiced script. Returns a schema-valid shots.json dict.

    timeline: [{line_id, start, end}] from Voice, one per script line (seconds).
    kits: available kits; 3d kits are schema locations (office, shop), "motion" enables cards.
    end_card: append a 2.5 s silent punchline card after the voice (film = voice + 2.5 s).
    kit_notes: optional {kit: "props/prop ids"} text passed to the model.
    client: anthropic.Anthropic (tests pass a mock). meta gets cached, attempts (model calls), first_error
    (the first SchemaValidationError text when the retry ran, else None), tokens, cost_usd, seconds.
    Raises DirectorError on a bad timeline, refusal, or output invalid after one retry.
    """
    meta = {} if meta is None else meta
    place = film_place(script, prompt, kits)     # T-061: the film's PLACE is decided before any shot
    kits = place_kits(place, kits)
    meta["place"] = place
    problems = check_timeline(script, timeline)
    if problems:
        raise DirectorError("bad voice timeline: " + "; ".join(problems))
    problems = check_timing(timeline, end_card)
    if problems:  # no model can fix these: fail before any call
        raise DirectorError("; ".join(problems))
    engines = allowed_engines(tier, kits)
    if not engines:
        raise DirectorError(f"tier {tier!r} has no engine the kits {kits} can render")

    if _stub(client):
        meta.update(cached=False, stub=True, attempts=0, cost_usd=0.0, provider="stub")
        try:
            out = finalize(stub_plan(script, engines, kits), script, timeline, tier, engines, kits, end_card, place)
            meta["match"] = picture_match(out, script, place)
            return out
        except SchemaValidationError as e:
            raise DirectorError(f"stub plan invalid: {e}") from e

    user_text = user_message(script, timeline, tier, engines, kits, kit_notes, place)

    def produce() -> dict:
        c = client
        text = _call(c, user_text, meta)
        try:
            return finalize(_parse(text), script, timeline, tier, engines, kits, end_card, place)
        except SchemaValidationError as err:
            # T-044: make retry causes visible (log + meta only; the retry prompt below is unchanged)
            meta["first_error"] = str(err)[:600]
            log.warning("director: attempt 1 rejected, retrying once: %s", meta["first_error"])
            retry = (f"{user_text}\n\nA previous attempt returned this JSON:\n{text}\n\n"
                     f"It was rejected:\n{err}\n\nReturn the full corrected shots JSON.")
            text = _call(c, retry, meta)
            try:
                return finalize(_parse(text), script, timeline, tier, engines, kits, end_card, place)
            except SchemaValidationError as err2:
                raise DirectorError(f"Director output invalid after one retry: {err2}") from err2

    ns = f"claude:{_model()}:director:" + hashlib.sha256(system_prompt().encode()).hexdigest()[:12]
    inputs = {"script": script, "timeline": timeline, "tier": tier, "kits": kits,
              "end_card": end_card, "kit_notes": kit_notes, **({"place": place} if place in WORLD_SCENES else {})}
    key = cache_key(ns, "direct_film", inputs)
    dest = cache_path(key, ".json")
    meta.update(cached=False, cache_key=key, first_error=None)
    meta.setdefault("attempts", 0)   # studio.llm.complete adds 1 per model call (2 = the retry ran)
    with key_lock(key):   # T-047: timed (T-043); an orphaned thread must not block a restart
        if dest.is_file():
            meta["cached"] = True
            obj = json.loads(dest.read_text())
            meta["match"] = picture_match(obj, script, place)
            return obj
        t0 = time.monotonic()
        obj = produce()
        meta["match"] = picture_match(obj, script, place)
        meta["seconds"] = round(time.monotonic() - t0, 2)
        log.info("director: %s model call(s), %.1f s%s", meta["attempts"], meta["seconds"],
                 f"; first attempt rejected: {meta['first_error'][:200]}" if meta.get("first_error") else "")
        meta["cost_usd"] = round(meta.get("input_tokens", 0) * USD_PER_MTOK_IN / 1e6
                                 + meta.get("output_tokens", 0) * USD_PER_MTOK_OUT / 1e6, 5)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{os.urandom(6).hex()}.tmp")   # two threads may write one key
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2))
        os.replace(tmp, dest)
        return obj


if __name__ == "__main__":  # python -m studio.agents.director  (fixture script + fixture timeline)
    import sys

    s = json.loads((REPO_ROOT / "tests" / "fixtures" / "script_valid.json").read_text())
    m: dict = {}
    out = direct_film(s, fixture_timeline(s), sys.argv[1] if len(sys.argv) > 1 else "draft", meta=m)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(json.dumps(m), file=sys.stderr)

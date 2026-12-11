"""Scene builder: route a shot to a renderer, apply a Critic fix_note, render QC sample frames.

    from studio.agents import scene_builder as sb
    sb.route(shot)                         # "3d" | "motion" (no generated engine: generated -> motion card)
    shot2, change = sb.apply_fix(shot, verdict["fix_note"], verdict["problems"], qc)
    spec2 = sb.merge_shot(spec, shot2)     # validate("shots") + check_shots_timeline after the merge
    out = sb.render_attempts([(shot, attempt_dir)], tier="draft")   # start/mid/end (+ probes) per shot

Routing: engine 3d -> kits/<location> when that kit exists, else kits/_template; engine motion -> kits/motion;
engine generated -> converted to a kinetic motion card (Draft has no clip engine).

A fix changes exactly ONE thing. On a 3d shot: one camera_offset key (dolly | height | pan | fov_delta,
added to the current value and clamped), one prop (show / hide), time_of_day, or (only for too_still)
the camera preset. On a motion shot: the layout tag, or the headline off. The Critic's fix_note is
parsed first (the vocabulary is in prompts/critic.md); if it names nothing this kit can do, the fix
comes from the numeric QC problems; else a default (3d: pull back 0.3 m; motion: kinetic layout).
camera_offset is a builder-only field (not in the Director's API schema): it is merged in here and
the whole spec is re-validated (merge_shot).

QC sampling: only the start / middle / end frames of a shot are rendered, through the normal runner
(studio/render/three_runner.mjs), using a synthetic spec: sample k becomes a copy of the shot (same
id, same seconds, so camera moves, seeds and grain are identical) whose start is k*SLOT - t, rendered
at fps 1/SLOT, so global frame k lands exactly on local time t. The pixels match the full render
(checked: mean abs diff 0.0 on kits/_template). For 3d shots with a known subject prop the same frames
are also rendered with that prop hidden ("probes"); qc.py diffs them to get the subject's exact mask.

SEED_FLAW_SHOT=<id> (disclosed demo mode): attempt 1 of that shot hides its subject prop, so the
numeric QC (and any honest Critic) rejects it and the fix "show <prop>" restores it.
"""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Callable, Iterable

from studio.schemas.validate import SchemaValidationError, check_shots_timeline, validate

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
KITS_DIR = REPO_ROOT / "kits"
TEMPLATE_KIT = KITS_DIR / "_template"
MOTION_KIT = KITS_DIR / "motion"
RUNNER = REPO_ROOT / "studio" / "render" / "three_runner.mjs"
TIERS_PATH = REPO_ROOT / "studio" / "tiers.json"

SLOT = 8.0                       # seconds per QC sample slot (> 5 s max shot), fps = 1/SLOT (exact in binary)
OFFSET_KEYS = ("dolly", "height", "pan", "fov_delta")
OFFSET_LIMITS = {"dolly": (-1.5, 1.0), "height": (-0.6, 0.6), "pan": (-25.0, 25.0), "fov_delta": (-20.0, 20.0)}
TIMES_OF_DAY = ("night", "dusk", "golden_hour", "day")      # darkest -> brightest
CAMERAS = ("wide", "overhead", "pov", "closeup", "low", "tracking", "pushin")
MOVING_CAMERAS = ("pushin", "tracking")
MOTION_LAYOUTS = ("kinetic", "countup", "steps")
LAYOUT_TAG = re.compile(r"layout\s*[:=]\s*[\"']?(kinetic|countup|count-up|steps)\b[\"']?\s*[;,.|]?\s*", re.I)
PERSON_WORDS = {"person", "persons", "people", "man", "woman", "figure", "someone", "student", "guy", "girl", "boy",
                "hand", "hands", "character", "user", "customer", "worker", "shopkeeper", "owner", "he", "she",
                "his", "her", "kid", "employee", "clerk", "boss", "friend"}
DEFAULT_PULLBACK = -0.4
# Prop ids per kit when the kit's scene.html has no parsable PROP_IDS list (orchestrator, 4 Dec).
KNOWN_KIT_PROPS = {
    "office": ("figure", "monitor", "phone", "mug", "bottle", "lamp", "notebook", "keyboard", "books", "plant",
               "cabinet", "whiteboard", "partition", "panel"),
    "shop": ("shopkeeper", "customer", "figure", "qr", "phone", "shelves", "jars", "kettle", "glasses", "lights",
             "sign", "menu", "bench"),
}
PROP_ALIASES = {"laptop": "monitor"}          # office: laptop = monitor
# Camera presets a kit supports when not all seven (shop: no overhead, no low).
KIT_CAMERAS = {"shop": ("wide", "pov", "closeup", "tracking", "pushin")}
EMPTY_KIT_PARAMS = {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": None, "notes": None}

Renderer = Callable[[Path, list, Path, str], list]


class SceneBuildError(RuntimeError):
    """A QC render failed (runner exit != 0, missing frames)."""


# ---------------------------------------------------------------- routing

def route(shot: dict) -> str:
    """'3d' or 'motion'. Draft has no generated engine: a generated shot becomes a motion card."""
    return "3d" if shot.get("engine") == "3d" else "motion"


def kit_dir(shot: dict) -> Path:
    if route(shot) == "motion":
        return MOTION_KIT
    k = KITS_DIR / str(shot.get("location", ""))
    return k if (k / "scene.html").is_file() and not k.name.startswith("_") else TEMPLATE_KIT


@lru_cache(maxsize=None)
def _kit_props(kit: str) -> tuple[str, ...]:
    p = Path(kit) / "scene.html"
    try:
        m = re.search(r"PROP_IDS\s*=\s*\[([^\]]*)\]", p.read_text())
    except OSError:
        m = None
    if m:
        ids = tuple(re.findall(r"['\"]([\w-]+)['\"]", m.group(1)))
        if ids:
            return ids
    return KNOWN_KIT_PROPS.get(Path(kit).name, ())


def kit_cameras(kit: Path) -> tuple[str, ...]:
    """Camera presets the kit supports."""
    return KIT_CAMERAS.get(Path(kit).name, CAMERAS)


def kit_props(kit: Path) -> tuple[str, ...]:
    """Prop ids the kit accepts in props_on/props_off (read from its PROP_IDS list), () if unknown."""
    return _kit_props(str(Path(kit).resolve()))


def subject_prop(shot: dict, kit: Path | None = None) -> str | None:
    """The kit prop the shot's subject text names FIRST (a person word counts as 'figure'), else None
    (no subject checks). "the phone screen from the person's eyes" -> phone."""
    if route(shot) != "3d":
        return None
    props = kit_props(kit or kit_dir(shot))
    for w in re.findall(r"[a-z_]+", str(shot.get("subject", "")).lower()):
        for cand in (w, w[:-1] if w.endswith("s") else None, PROP_ALIASES.get(w)):
            if cand and cand in props:          # an exact kit prop first (shop: shopkeeper, customer)
                return cand
        if w in PERSON_WORDS and "figure" in props:
            return "figure"
    return None


def _kp(shot: dict) -> dict:
    kp = shot.get("kit_params")
    if kp is None:
        kp = copy.deepcopy(EMPTY_KIT_PARAMS)
        shot["kit_params"] = kp
    return kp


def to_motion(shot: dict, text: str | None = None) -> dict:
    """The shot as a kinetic motion card (same id/timing). Card text: `text` (e.g. the voice line),
    else the headline, else the subject; max 60 characters (schema), cut at a word."""
    s = copy.deepcopy(shot)
    text = (text or s.get("headline") or s.get("subject") or "").strip()
    if len(text) > 60:
        text = text[:60].rsplit(" ", 1)[0].rstrip(",.;:") + "..."
        text = text[-60:] if len(text) > 60 else text
    text = text or "..."
    s.update(engine="motion", location="free", ref_image=None,
             prompt="layout: kinetic; " + LAYOUT_TAG.sub("", s.get("prompt") or "").strip(),
             kit_params={**EMPTY_KIT_PARAMS, "screen_text": text})
    return s


def prepare(shot: dict, attempt: int = 1, seed_flaw: bool = False) -> tuple[dict, str | None]:
    """The shot as it will be rendered for this attempt. Returns (shot, seeded_flaw description or None)."""
    s = copy.deepcopy(shot)
    if s.get("engine") == "generated":
        s = to_motion(s)
    if not (seed_flaw and attempt == 1 and route(s) == "3d"):
        return s, None
    prop = subject_prop(s)
    if not prop:
        return s, None
    kp = _kp(s)
    kp["props_off"] = sorted(set(kp.get("props_off") or []) | {prop})
    if kp.get("props_on"):
        kp["props_on"] = [p for p in kp["props_on"] if p != prop] or None
    return s, f"seeded flaw (demo mode): {prop} hidden on attempt 1"


# ---------------------------------------------------------------- fixes

_NUM = r"([+-]?\d+(?:\.\d+)?)"
_OFFSET_RE = re.compile(r"\b(?:camera_offset\.)?(dolly|height|pan|fov_delta)\b\s*[:=]?\s*" + _NUM, re.I)
# lenient unsigned forms: "dolly in 0.3" / "dolly out 0.4", "height up 0.2" / "down", "pan left 5" / "right",
# "fov_delta wider 8" / "tighter" (the prompt asks for signed numbers; these keep a sloppy note usable)
_OFFSET_WORD_RE = re.compile(r"\b(dolly|height|pan|fov_delta)\s+(in|out|closer|back|up|down|left|right|wider|tighter)\s+(\d+(?:\.\d+)?)", re.I)
_OFFSET_WORD_SIGN = {"in": 1, "closer": 1, "out": -1, "back": -1, "up": 1, "down": -1, "right": 1, "left": -1,
                     "wider": 1, "tighter": -1}
_TOD_RE = re.compile(r"\btime_of_day\b\s*[:=]?\s*(night|dusk|golden_hour|golden hour|day)\b", re.I)
_SHOW_RE = re.compile(r"\b(show|hide|unhide|add|remove)\s+(?:the\s+)?([a-z_]+)", re.I)
_CAMERA_RE = re.compile(r"\bcamera\s*[:=]?\s*(" + "|".join(CAMERAS) + r")\b", re.I)
_LAYOUT_RE = re.compile(r"\blayout\s*[:=]?\s*(kinetic|countup|count-up|steps)\b", re.I)
_HEADLINE_OFF_RE = re.compile(r"\b(headline\s*(off|none|null)|drop the headline|remove the headline|no headline)\b", re.I)
_KEYWORDS = (  # plain-English fallbacks, first match wins (README fix_note column)
    (re.compile(r"\b(further back|pull back|back off|move back|zoom out|less close|too close)\b", re.I), ("offset", "dolly", -0.4)),
    (re.compile(r"\b(closer|move in|push in closer|too far)\b", re.I), ("offset", "dolly", 0.3)),
    (re.compile(r"\bwider\b", re.I), ("offset", "fov_delta", 8.0)),
    (re.compile(r"\btighter\b", re.I), ("offset", "fov_delta", -6.0)),
    (re.compile(r"\b(lower the camera|camera lower|lower angle)\b", re.I), ("offset", "height", -0.2)),
    (re.compile(r"\b(raise the camera|camera higher|higher angle)\b", re.I), ("offset", "height", 0.2)),
    (re.compile(r"\b(aim|pan|turn)\s+(further\s+)?left\b", re.I), ("offset", "pan", -5.0)),
    (re.compile(r"\b(aim|pan|turn)\s+(further\s+)?right\b", re.I), ("offset", "pan", 5.0)),
    (re.compile(r"\b(brighter|too dark|more light|lighter)\b", re.I), ("brighter", None, None)),
)


def parse_fix(fix_note: str, shot: dict) -> dict | None:
    """The ONE change a fix_note asks for, as {kind, ...}, or None if it names nothing usable here."""
    note = fix_note or ""
    props = kit_props(kit_dir(shot)) if route(shot) == "3d" else ()
    if route(shot) == "motion":
        m = _LAYOUT_RE.search(note)
        if m:
            return {"kind": "layout", "value": m.group(1).lower().replace("count-up", "countup")}
        if _HEADLINE_OFF_RE.search(note):
            return {"kind": "headline_off"}
        return None
    m = _OFFSET_RE.search(note)
    if m:
        return {"kind": "offset", "key": m.group(1).lower(), "delta": float(m.group(2))}
    m = _OFFSET_WORD_RE.search(note)
    if m:
        return {"kind": "offset", "key": m.group(1).lower(),
                "delta": _OFFSET_WORD_SIGN[m.group(2).lower()] * float(m.group(3))}
    m = _TOD_RE.search(note)
    if m:
        return {"kind": "time_of_day", "value": m.group(1).lower().replace(" ", "_")}
    for m in _SHOW_RE.finditer(note):
        verb, word = m.group(1).lower(), m.group(2).lower()
        word = PROP_ALIASES.get(word, word) if PROP_ALIASES.get(word) in props else word
        prop = word if word in props else "figure" if word in PERSON_WORDS and "figure" in props else word
        if prop in props:
            return {"kind": "show" if verb in ("show", "unhide", "add") else "hide", "prop": prop}
    m = _CAMERA_RE.search(note)
    if m:
        return {"kind": "camera", "value": m.group(1).lower()}
    if _HEADLINE_OFF_RE.search(note):
        return {"kind": "headline_off"}
    for rx, (kind, key, delta) in _KEYWORDS:
        if rx.search(note):
            return {"kind": "offset", "key": key, "delta": delta} if kind == "offset" else {"kind": kind}
    return None


def _hidden(shot: dict) -> set[str]:
    return set((shot.get("kit_params") or {}).get("props_off") or [])


def qc_fix(shot: dict, problems: Iterable[str], qc: dict | None = None) -> tuple[str, dict] | None:
    """Deterministic fix for numeric-QC / verdict problems: (fix_note, change) or None."""
    problems = list(problems or [])
    if route(shot) == "motion":
        if "text_collision" in problems and shot.get("headline"):
            return "headline off: the card text collides with the headline", {"kind": "headline_off"}
        if ("too_still" in problems or "empty_or_dark" in problems) and _layout(shot) != "kinetic":
            return "layout kinetic: animated type so the card moves and fills the frame", {"kind": "layout", "value": "kinetic"}
        return None
    prop = (qc or {}).get("subject") or subject_prop(shot)
    for p in problems:
        if p == "wrong_subject" and prop and prop in _hidden(shot):
            return f"show {prop}: the {prop} the line is about is missing from the shot", {"kind": "show", "prop": prop}
        if p in ("wrong_subject", "cropped_subject", "occlusion"):
            return (f"dolly {DEFAULT_PULLBACK}: pull back so the {prop or 'subject'} is fully in frame",
                    {"kind": "offset", "key": "dolly", "delta": DEFAULT_PULLBACK})
        if p == "text_collision":
            return (f"dolly {DEFAULT_PULLBACK}: pull back so the {prop or 'subject'} clears the text zones",
                    {"kind": "offset", "key": "dolly", "delta": DEFAULT_PULLBACK})
        if p == "empty_or_dark":
            tod = (shot.get("kit_params") or {}).get("time_of_day") or "night"
            i = TIMES_OF_DAY.index(tod) if tod in TIMES_OF_DAY else 0
            if i + 1 < len(TIMES_OF_DAY):
                nxt = TIMES_OF_DAY[i + 1]
                return f"time_of_day {nxt}: brighter light on the subject", {"kind": "time_of_day", "value": nxt}
            if "lamp" in _hidden(shot):
                return "show lamp: a practical light on the subject", {"kind": "show", "prop": "lamp"}
        if p == "too_still" and shot.get("camera") not in MOVING_CAMERAS and "pushin" in kit_cameras(kit_dir(shot)):
            return "camera pushin: add a slow push-in so the shot moves", {"kind": "camera", "value": "pushin"}
    return None


def suggest_fix(shot: dict, problems: Iterable[str], qc: dict | None = None) -> str:
    """A fix_note for a reject the Critic did not word (tier rule / QC override)."""
    got = qc_fix(shot, problems, qc)
    if got:
        return got[0]
    if route(shot) == "motion":
        return "layout kinetic: bolder animated type"
    return f"dolly {DEFAULT_PULLBACK}: pull back so the subject reads clearly"


def _layout(shot: dict) -> str | None:
    m = LAYOUT_TAG.search(shot.get("prompt") or "")
    return m.group(1).lower().replace("count-up", "countup") if m else None


def _applicable(change: dict, shot: dict, problems: Iterable[str] = ()) -> bool:
    kind = change["kind"]
    if route(shot) == "motion":
        if kind == "layout":
            return change["value"] != _layout(shot)
        return kind == "headline_off" and bool(shot.get("headline"))
    props = kit_props(kit_dir(shot))
    if kind == "offset":
        lo, hi = OFFSET_LIMITS[change["key"]]
        cur = ((shot.get("kit_params") or {}).get("camera_offset") or {}).get(change["key"]) or 0.0
        return change["delta"] != 0 and min(hi, max(lo, cur + change["delta"])) != cur
    if kind == "time_of_day":
        return change["value"] != ((shot.get("kit_params") or {}).get("time_of_day") or "night")
    if kind == "brighter":
        return ((shot.get("kit_params") or {}).get("time_of_day") or "night") != TIMES_OF_DAY[-1]
    if kind == "show":
        return change["prop"] in props and change["prop"] in _hidden(shot)
    if kind == "hide":
        return change["prop"] in props and change["prop"] not in _hidden(shot)
    if kind == "camera":   # the preset only changes for a shot that is too still, or to leave a push-in (T-066)
        return (("too_still" in problems or shot.get("camera") == "pushin") and change["value"] != shot.get("camera")
                and change["value"] in scene_cameras(shot))
    if kind == "headline_off":
        return bool(shot.get("headline"))
    return False


def _apply(shot: dict, change: dict) -> dict:
    """Apply one change to a copy of shot. Returns {param, before, after}."""
    kind = change["kind"]
    if kind == "brighter":
        tod = (shot.get("kit_params") or {}).get("time_of_day") or "night"
        i = TIMES_OF_DAY.index(tod) if tod in TIMES_OF_DAY else 0
        change.update(kind="time_of_day", value=TIMES_OF_DAY[min(i + 1, len(TIMES_OF_DAY) - 1)])
        kind = "time_of_day"
    if kind == "offset":
        kp = _kp(shot)
        before = copy.deepcopy(kp.get("camera_offset"))
        off = {k: None for k in OFFSET_KEYS}
        off.update(before or {})
        lo, hi = OFFSET_LIMITS[change["key"]]
        off[change["key"]] = round(min(hi, max(lo, (off[change["key"]] or 0.0) + change["delta"])), 3)
        kp["camera_offset"] = off
        return {"param": f"kit_params.camera_offset.{change['key']}", "before": (before or {}).get(change["key"]),
                "after": off[change["key"]]}
    if kind == "time_of_day":
        kp = _kp(shot)
        before = kp.get("time_of_day")
        kp["time_of_day"] = change["value"]
        return {"param": "kit_params.time_of_day", "before": before, "after": change["value"]}
    if kind in ("show", "hide"):
        kp = _kp(shot)
        before = copy.deepcopy(kp.get("props_off"))
        off = set(kp.get("props_off") or [])
        if kind == "show":
            off.discard(change["prop"])
        else:
            off.add(change["prop"])
            if kp.get("props_on"):
                kp["props_on"] = [p for p in kp["props_on"] if p != change["prop"]] or None
        kp["props_off"] = sorted(off) or None
        return {"param": "kit_params.props_off", "before": before, "after": kp["props_off"], "prop": change["prop"]}
    if kind == "camera":
        before = shot.get("camera")
        shot["camera"] = change["value"]
        return {"param": "camera", "before": before, "after": change["value"]}
    if kind == "layout":
        before = _layout(shot)
        rest = LAYOUT_TAG.sub("", shot.get("prompt") or "").strip()
        shot["prompt"] = f"layout: {change['value']}; {rest}".strip()
        return {"param": "prompt.layout", "before": before, "after": change["value"]}
    if kind == "headline_off":
        before = shot.get("headline")
        shot["headline"] = None
        return {"param": "headline", "before": before, "after": None}
    raise ValueError(f"unknown change kind {kind!r}")


# T-066: offsets a preset's own camera move swamps (a push-in ends in the same place whatever the dolly or pan
# says: jobs/a92566194da9 shots 4 and 10, jobs/b07fd11ad4c8 shot 7 rendered near-identical attempts).
SWAMPED_OFFSETS = {"pushin": ("dolly", "pan")}
PERSON_PROPS = {"figure", "figures", "shopkeeper", "customer", "sitter", "stander", "jogger", "walker"}


def directive_key(change: dict | None) -> str | None:
    """What a parsed fix asks for, without its amount: 'offset:dolly', 'camera', 'hide:phone', 'time_of_day'."""
    if not change:
        return None
    kind = change.get("kind")
    if kind == "offset":
        return f"offset:{change.get('key')}"
    if kind in ("show", "hide"):
        return f"{kind}:{change.get('prop')}"
    return kind


def scene_cameras(shot: dict) -> tuple[str, ...]:
    """Camera presets this shot's kit (and, in the world kit, its scene) can render."""
    if shot.get("location") == "world":
        from studio.agents import director   # the world kit's per-scene table (no pov; sky_weather has no overhead)
        return tuple(director.WORLD_SCENES.get(director.shot_scene(shot) or "mountain_snow", {}).get("cameras", ()))
    return tuple(kit_cameras(kit_dir(shot)))


def reframe_camera(shot: dict, tried: Iterable[str] = (), static_only: bool = False) -> str | None:
    """The nearest preset that frames the subject and was not rendered yet for this shot: a person (or a hidden
    prop) -> wide, low, then tracking (it follows the person; closeup last, it frames the kit's hero prop); a
    prop or phone that is on screen -> closeup, pov, then wide. None when nothing is left."""
    prop = subject_prop(shot)
    person = prop is None or prop in PERSON_PROPS or prop in _hidden(shot)
    order = ("wide", "low", "tracking", "closeup") if person else ("closeup", "pov", "wide", "low")
    if static_only:   # leaving a push-in: never back to it
        order = tuple(c for c in order if c != "pushin")
    cams = scene_cameras(shot)
    skip = set(tried) | {shot.get("camera")}
    return next((c for c in order if c in cams and c not in skip), None)


def _to_card(s: dict, line_text: str | None) -> dict:
    """The shot as the kinetic card repair: the headline (else the line's first words) as the card text."""
    text = (s.get("headline") or "").strip()
    if not text and line_text:
        text = " ".join(line_text.split()[:6]).rstrip(" .,;:-")
    card = to_motion(s, text or None)
    card["headline"] = None            # the card already says it
    card["subject"] = f"kinetic text card: {card['kit_params']['screen_text']}"[:200]
    return card


def apply_fix(shot: dict, fix_note: str, problems: Iterable[str] = (), qc: dict | None = None, *,
              history: list[dict] | None = None, last: bool = False, line_text: str | None = None) -> tuple[dict, dict]:
    """Return (new shot, change) with exactly ONE parameter changed per the fix_note.

    change = {param, before, after, source: fix_note | qc | default | escalation, fix_note, directive}. The new
    shot is schema-checked on its own here; merge_shot() re-validates the whole spec.

    T-066, two exceptions to "one parameter":
    - a dolly or pan on a `pushin` shot does nothing visible (the preset's move swamps it): the camera changes
      to the nearest preset that frames the subject (reframe_camera) AND the offset is applied
      (change.param "camera", change.also = the offset change, change.swamped = True).
    - history (the shot's attempt records, loop.py) shows the SAME framing directive (dolly, height, pan,
      fov_delta) was applied for the previous attempt: it is not applied again. Escalation: the camera preset switches (offsets reset); when the
      camera was already switched for this shot and this is the last retry (`last`), or no preset is left, the
      shot becomes the kinetic card repair carrying its headline (change.param "engine", escalation "card").
    """
    s = copy.deepcopy(shot)
    problems = list(problems or [])
    tried = []
    parsed = parse_fix(fix_note, s)
    key = directive_key(parsed)
    if route(s) == "3d" and parsed:
        hist = list(history or [])
        applied = [a.get("change") or {} for a in hist if (a.get("change") or {}).get("param")]
        cams_seen = {(a.get("shot") or {}).get("camera") for a in hist}
        base = {"fix_note": fix_note, "directive": key}
        # the directive the Critic gave for the PREVIOUS attempt (hist[-1] is the attempt just judged), if it was applied
        before_this = hist[-2] if len(hist) >= 2 else None
        prev_key = None
        if before_this and (before_this.get("change") or {}).get("param") and \
                before_this["change"].get("source") == "fix_note":   # an escalation did not apply the directive
            prev_key = before_this["change"].get("directive") or directive_key(
                parse_fix((before_this.get("verdict") or {}).get("fix_note") or "", before_this.get("shot") or s))
        # framing directives only (dolly, height, pan, fov_delta): a repeated show / hide / time_of_day is a
        # no-op that loop.no_fix_reason already stops (T-037)
        if prev_key is not None and prev_key == key and parsed["kind"] == "offset":
            switched = any(c.get("swamped") or c.get("escalation") == "camera" for c in applied)
            cam = reframe_camera(s, cams_seen)
            if cam is None or (last and switched):
                card = _to_card(s, line_text)
                return card, {**base, "param": "engine", "before": "3d", "after": "motion", "source": "escalation",
                              "escalation": "card", "reason": f"the Critic repeated '{key}' and the camera was already "
                              "switched: kinetic card with the headline" if cam is not None else
                              f"the Critic repeated '{key}' and no other camera is left: kinetic card with the headline"}
            before = s.get("camera")
            s["camera"] = cam
            if isinstance(s.get("kit_params"), dict) and s["kit_params"].get("camera_offset"):
                s["kit_params"]["camera_offset"] = None      # the offsets belonged to the old preset
            return s, {**base, "param": "camera", "before": before, "after": cam, "source": "escalation",
                       "escalation": "camera", "reason": f"the Critic repeated '{key}': not applied again, camera "
                       f"preset {before} -> {cam}"}
        if parsed["kind"] == "offset" and parsed["key"] in SWAMPED_OFFSETS.get(s.get("camera"), ()):
            cam = reframe_camera(s, cams_seen, static_only=True)
            if cam is not None:
                before = s.get("camera")
                s["camera"] = cam
                also = _apply(s, dict(parsed)) if _applicable(dict(parsed), s, problems) else None
                return s, {**base, "param": "camera", "before": before, "after": cam, "source": "fix_note",
                           "swamped": True, "also": also,
                           "reason": f"{parsed['key']} has no visible effect on a {before} shot: camera {before} -> {cam}"
                                     + (f" and {also['param'].rsplit('.', 1)[-1]} {also['after']:+g}" if also else "")}
    if parsed:
        tried.append(("fix_note", parsed, fix_note))
    q = qc_fix(s, problems, qc)
    if q:
        tried.append(("qc", q[1], q[0]))
    tried.append(("default", {"kind": "layout", "value": "kinetic"} if route(s) == "motion"
                  else {"kind": "offset", "key": "dolly", "delta": DEFAULT_PULLBACK}, None))
    if route(s) == "motion":
        tried.append(("default", {"kind": "layout", "value": "steps"}, None))
    else:
        tried.append(("default", {"kind": "offset", "key": "fov_delta", "delta": 8.0}, None))
    for source, change, note in tried:
        change = dict(change)
        if not _applicable(change, s, problems):
            continue
        info = _apply(s, change)
        info.update(source=source, fix_note=note or fix_note)
        return s, info
    return s, {"param": None, "before": None, "after": None, "source": "none", "fix_note": fix_note}


def merge_shot(spec: dict, shot: dict) -> dict:
    """spec with `shot` replacing the shot of the same id; validate + timeline check (raises SchemaValidationError)."""
    out = copy.deepcopy(spec)
    for i, s in enumerate(out["shots"]):
        if s["id"] == shot["id"]:
            out["shots"][i] = copy.deepcopy(shot)
            break
    else:
        raise KeyError(f"no shot {shot['id']} in spec")
    validate("shots", out)
    problems = check_shots_timeline(out)
    if problems:
        raise SchemaValidationError("shots", problems)
    return out


# ---------------------------------------------------------------- QC rendering

def tier_settings(tier: str) -> dict:
    tiers = json.loads(TIERS_PATH.read_text())
    t = tiers.get(tier) or tiers["draft"]
    return {"fps": float(t["fps"]), "width": int(t["resolution"][0]), "height": int(t["resolution"][1]),
            "min_score": t.get("min_score"), "avg_score": t.get("avg_score")}


def sample_frames(shot: dict, fps: float, film_end: float | None = None) -> list[int]:
    """Global frame numbers of the shot's start, middle and end frames, exactly as the full render
    (three_runner.mjs) numbers them and sheet.py picks them: first = ceil(start*fps - 1e-9), the shot
    ends where the next one starts (shots are contiguous), the film's last frame is round(end*fps) - 1,
    middle = frames[len // 2]."""
    start, end = float(shot["start"]), float(shot["start"]) + float(shot["seconds"])
    a = math.ceil(start * fps - 1e-9)
    b = math.ceil(end * fps - 1e-9) - 1
    if film_end is not None and abs(end - film_end) < 1e-6:
        b = round(film_end * fps) - 1
    b = max(a, b)
    return [a, a + (b - a + 1) // 2, b]


def sample_times(shot: dict, fps: float, film_end: float | None = None) -> list[float]:
    """Local times of the start, middle and end frames, computed with the runner's own float ops
    (t = f/fps - start, clamped to [0, seconds]) so the QC frames match the full render pixel for pixel.
    No rounding: 4-decimal rounding moved the end frame ~3e-5 s and changed its pixels."""
    start, secs = float(shot["start"]), float(shot["seconds"])
    return [min(max(f / fps - start, 0.0), secs) for f in sample_frames(shot, fps, film_end)]


def qc_spec(samples: list[tuple[dict, float]], film: dict) -> dict:
    """Synthetic spec so the runner at fps 1/SLOT renders frame k at local time samples[k][1]."""
    shots = []
    for k, (shot, t) in enumerate(samples):
        s = copy.deepcopy(shot)
        s["start"] = k * SLOT - float(t)
        shots.append(s)
    tail = copy.deepcopy(samples[-1][0])     # never rendered: keeps frame n-1 inside the film length
    tail.update(start=len(samples) * SLOT, seconds=SLOT)
    shots.append(tail)
    return {"film": copy.deepcopy(film), "shots": shots}


def node_renderer(kit: Path, samples: list[tuple[dict, float]], out_dir: Path, tier: str) -> list[Path]:
    """Default renderer: one three_runner.mjs run for all samples of one kit. Returns PNG paths in order."""
    ts = tier_settings(tier)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    spec = qc_spec(samples, {"title": "qc", "aspect": "9:16", "target_seconds": 15, "tier": tier})
    spec_path = out_dir / "qc_spec.json"
    spec_path.write_text(json.dumps(spec))
    cmd = ["node", str(RUNNER), str(kit), str(spec_path), str(out_dir), "--from", "0", "--to", str(len(samples) - 1),
           "--fps", str(1.0 / SLOT), "--width", str(ts["width"]), "--height", str(ts["height"])]
    try:
        r = subprocess.run(cmd, cwd=REPO_ROOT, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SceneBuildError(f"QC render failed to run ({e})") from e
    if r.returncode != 0:
        tail = (r.stderr or r.stdout).strip().splitlines()[-3:]
        raise SceneBuildError(f"QC render of {kit.name} failed (exit {r.returncode}): " + " | ".join(tail))
    paths = [out_dir / f"{k:05d}.png" for k in range(len(samples))]
    missing = [p.name for p in paths if not p.is_file()]
    if missing:
        raise SceneBuildError(f"QC render of {kit.name} wrote no {missing[:3]}")
    return paths


def probe_shot(shot: dict, prop: str) -> dict:
    """The shot with its subject prop hidden (for the subject mask)."""
    s = copy.deepcopy(shot)
    kp = _kp(s)
    kp["props_off"] = sorted(set(kp.get("props_off") or []) | {prop})
    if kp.get("props_on"):
        kp["props_on"] = [p for p in kp["props_on"] if p != prop] or None
    return s


def render_attempts(items: list[tuple[dict, Path]], tier: str = "draft", renderer: Renderer | None = None,
                    work_dir: Path | None = None, film_end: float | None = None) -> dict:
    """Render the QC frames of several shot attempts, batched into one renderer call per kit.

    items: [(shot as prepared, attempt_dir)]. Each attempt_dir gets start/mid/end.png (and
    probe_start/mid/end.png for 3d shots with a known subject prop).
    Returns {shot_id: {"frames": [3 paths], "probes": [3 paths] | None, "subject": prop | None, "kit": name}}.
    """
    renderer = renderer or node_renderer
    fps = tier_settings(tier)["fps"]
    by_kit: dict[Path, list] = {}
    plan: dict = {}
    for shot, adir in items:
        kit = kit_dir(shot)
        prop = subject_prop(shot, kit)
        times = sample_times(shot, fps, film_end)
        samples = [(shot, t) for t in times]
        if prop:
            ps = probe_shot(shot, prop)
            samples += [(ps, t) for t in times]
        lst = by_kit.setdefault(kit, [])
        plan[shot["id"]] = {"kit": kit, "prop": prop, "adir": Path(adir), "idx": list(range(len(lst), len(lst) + len(samples)))}
        lst.extend(samples)
    out: dict = {}
    tmp_root = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix="qc_"))

    def render_kit(kit: Path, samples: list) -> list[Path]:
        rdir = tmp_root / f"render_{kit.name}"
        if rdir.exists():
            shutil.rmtree(rdir)
        paths = renderer(kit, samples, rdir, tier)
        if len(paths) != len(samples):
            raise SceneBuildError(f"renderer returned {len(paths)} frames for {len(samples)} samples")
        return paths

    try:
        # One worker per kit (T-044): the kits render concurrently. Every kit finishes; then results are
        # copied in kit order and the first kit (in that order) that failed raises, as the serial loop did.
        kits = list(by_kit.items())
        if len(kits) > 1:
            with ThreadPoolExecutor(max_workers=len(kits)) as ex:   # leaving the block waits for every kit
                futs = [ex.submit(render_kit, kit, samples) for kit, samples in kits]
        for k, (kit, samples) in enumerate(kits):
            paths = futs[k].result() if len(kits) > 1 else render_kit(kit, samples)
            for sid, p in plan.items():
                if p["kit"] != kit:
                    continue
                p["adir"].mkdir(parents=True, exist_ok=True)
                names = ["start", "mid", "end"] + (["probe_start", "probe_mid", "probe_end"] if p["prop"] else [])
                dest = []
                for name, i in zip(names, p["idx"]):
                    d = p["adir"] / f"{name}.png"
                    shutil.copyfile(paths[i], d)
                    dest.append(d)
                out[sid] = {"frames": dest[:3], "probes": dest[3:] or None, "subject": p["prop"], "kit": kit.name}
    finally:
        if not work_dir:
            shutil.rmtree(tmp_root, ignore_errors=True)
    return out


def seed_flaw_choice(spec: dict, stub: bool) -> tuple[int | None, str | None]:
    """(shot id, reason) for the disclosed seeded-flaw mode. SEED_FLAW_SHOT=<id> picks it; 0/off/none
    disables. Unset: none live; in STUB_AGENTS mode the first 3d shot with a known subject prop, so an
    offline run always shows one reject -> fix. reason is set (and the id None) when SEED_FLAW_SHOT
    asks for a shot that cannot be used: not an integer, or no shot with that id."""
    raw = os.environ.get("SEED_FLAW_SHOT")
    if raw is not None and raw.strip():
        v = raw.strip().lower()
        if v in ("0", "off", "none", "no", "false"):
            return None, None
        try:
            sid = int(v)
        except ValueError:
            return None, f"SEED_FLAW_SHOT={raw.strip()!r} is not a shot id; nothing seeded"
        return check_seed_id(spec, sid)
    if not stub:
        return None, None
    for s in spec["shots"]:
        if route(s) == "3d" and subject_prop(s):
            return s["id"], None
    return None, None


def check_seed_id(spec: dict, sid: int | None) -> tuple[int | None, str | None]:
    """(sid, None) when the spec has that shot id, else (None, reason)."""
    if sid is None:
        return None, None
    ids = [s["id"] for s in spec["shots"]]
    if sid not in ids:
        return None, f"SEED_FLAW_SHOT={sid}: no shot with that id (shot ids {ids}); nothing seeded"
    return sid, None


def seed_flaw_shot(spec: dict, stub: bool) -> int | None:
    """Shot id for the seeded-flaw mode, or None (see seed_flaw_choice for the reason)."""
    return seed_flaw_choice(spec, stub)[0]

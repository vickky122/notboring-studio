"""Critic agent: one shot attempt's contact sheet + voice line + shot spec + numeric QC -> verdict.json.

    from studio.agents.critic import critique
    verdict, reasons = critique(shot, voice_line, sheet_path, qc, tier="draft", attempt=1)

Live path: a SEPARATE Claude call with its own system prompt (prompts/critic.md). The user turn is
[image block (the sheet, base64 JPEG), text block (voice line, shot spec, numeric QC, tier bar)],
image BEFORE text. The Critic never sees the builder's reasoning (no shot.prompt, no kit notes, no
previous fix notes). Structured outputs with api_schema("verdict"), effort medium, through studio.llm
(LLM_PROVIDER: anthropic_api sends the image block; claude_cli copies the sheet into its temp dir and
lets the CLI Read it, no other tool); then
validate("verdict") + check_verdict(); on failure ONE retry carrying the error, then CriticError.
stop_reason "refusal" is a failed step (CriticError). A validated model verdict is cached by input
hash (model, prompt hash, sheet bytes, text) under the cache dir; failures are never cached.

Code then applies the reject rules (apply_rules, also on cache hits, deterministic):
- any score < tier min_score, or the average < tier avg_score (hero) -> reject;
- a numeric QC failure -> reject, and the QC problems are added to problems.
An overridden pass gets problems from QC (else from the lowest score) and a fix_note from
scene_builder.suggest_fix(). `reasons` lists every override, for the dashboard/report.

STUB_AGENTS=1 (or LLM_PROVIDER resolving to stub, with no client given): no network. stub_verdict() scores from the numeric QC alone (reliable rejects):
QC problems -> reject with the QC fix; clean QC -> pass. With the seeded flaw (SEED_FLAW_SHOT, on by
default in stub mode) that is: reject once, then pass after the fix.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import time
from pathlib import Path

from studio import llm
from studio.agents import scene_builder
from studio.agents.director import capability_text, impossible_request, kit_for_location
from studio.agents.writer import USD_PER_MTOK_IN, USD_PER_MTOK_OUT, _model, _stub
from studio.providers.cache import cache_key, cache_path, key_lock
from studio.render.qc import summary as qc_summary
from studio.schemas.api import api_schema
from studio.schemas.validate import SchemaValidationError, check_verdict, validate

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "critic.md"
MAX_TOKENS = 4000
FALLBACK_BETA = llm.FALLBACK_BETA
EFFORT = "medium"
MAX_IMAGE_SIDE = llm.MAX_IMAGE_SIDE
SCORE_KEYS = ("matches_voice_line", "subject_visible", "composition", "realism")
# lowest score -> the problem it most likely means (for an overridden pass with clean QC)
SCORE_PROBLEM = {"matches_voice_line": "wrong_subject", "subject_visible": "cropped_subject",
                 "composition": "text_collision", "realism": "artifact"}


class CriticError(RuntimeError):
    """The Critic step failed (invalid twice, refusal, or no text)."""


def system_prompt() -> str:
    """prompts/critic.md + the kit capability table (director.KIT_CAPABILITIES): what a kit CAN show."""
    return PROMPT_PATH.read_text().rstrip() + "\n\n## What each kit can show\n" + capability_text() + "\n"


# ---------------------------------------------------------------- rules

def tier_bar(tier: str) -> tuple[int, float | None]:
    t = scene_builder.tier_settings(tier)
    return int(t.get("min_score") or 3), (float(t["avg_score"]) if t.get("avg_score") is not None else None)


def apply_rules(verdict: dict, tier: str, qc: dict | None, shot: dict) -> tuple[dict, list[str]]:
    """Enforce the tier bar and the numeric QC on a schema-valid verdict. Returns (verdict, reasons)."""
    v = copy.deepcopy(verdict)
    reasons: list[str] = []
    min_score, avg_score = tier_bar(tier)
    scores = v["scores"]
    parsed = scene_builder.parse_fix(v["fix_note"], shot) if v["verdict"] == "reject" else None
    camera_or_light = bool(parsed) and parsed["kind"] in ("offset", "time_of_day", "brighter")   # applicable and harmless
    if v["verdict"] == "reject" and not camera_or_light and (bad := impossible_request(v["fix_note"])):
        # never pass an impossible fix to the Scene builder (a face-down phone, a shutter): a kit-safe fix instead
        v["fix_note"] = scene_builder.suggest_fix(shot, v["problems"], qc)[:200]
        reasons.append(f"fix_note asked for something the kit cannot show ({', '.join(bad)}); replaced by a kit-safe fix")
    low = [k for k in SCORE_KEYS if scores[k] < min_score]
    avg = sum(scores[k] for k in SCORE_KEYS) / len(SCORE_KEYS)
    if low:
        reasons.append(f"score under the {tier} bar ({min_score}): " + ", ".join(f"{k}={scores[k]}" for k in low))
    if avg_score is not None and avg < avg_score:
        reasons.append(f"average score {avg:.2f} under the {tier} bar ({avg_score})")
    qc_problems = list((qc or {}).get("problems") or [])
    if qc_problems:
        reasons.append("numeric QC: " + "; ".join((qc or {}).get("notes") or qc_problems))
    if not reasons:
        return v, reasons
    if v["verdict"] == "pass":
        v["verdict"] = "reject"
        if qc_problems:
            v["problems"] = qc_problems
        else:
            worst = min(SCORE_KEYS, key=lambda k: scores[k])
            v["problems"] = [SCORE_PROBLEM[worst]]
        v["fix_note"] = scene_builder.suggest_fix(shot, v["problems"], qc)[:200]
    else:
        for p in qc_problems:
            if p not in v["problems"]:
                v["problems"].append(p)
        if not v["fix_note"].strip():
            v["fix_note"] = scene_builder.suggest_fix(shot, v["problems"], qc)[:200]
    return v, reasons


def stub_verdict(shot: dict, qc: dict | None, attempt: int) -> dict:
    """Deterministic Critic from the numeric QC alone (STUB_AGENTS=1)."""
    problems = list((qc or {}).get("problems") or [])
    if not problems:
        return {"shot_id": shot["id"], "verdict": "pass", "attempt": attempt, "problems": [], "fix_note": "",
                "scores": {"matches_voice_line": 5, "subject_visible": 5, "composition": 4, "realism": 5}}
    scores = {"matches_voice_line": 4, "subject_visible": 4, "composition": 4, "realism": 4}
    if "wrong_subject" in problems:
        scores.update(subject_visible=1, matches_voice_line=2)
    if "text_collision" in problems:
        scores["composition"] = 2
    if "empty_or_dark" in problems:
        scores.update(realism=2, subject_visible=min(scores["subject_visible"], 2))
    if "too_still" in problems:
        scores["composition"] = min(scores["composition"], 2)
    return {"shot_id": shot["id"], "verdict": "reject", "attempt": attempt, "problems": problems,
            "fix_note": scene_builder.suggest_fix(shot, problems, qc)[:200], "scores": scores}


# ---------------------------------------------------------------- message

def spec_for_critic(shot: dict) -> dict:
    """The parts of the shot spec the Critic may see (no builder notes, no prompt, no fix history)."""
    out = {k: shot.get(k) for k in ("id", "engine", "location", "camera", "seconds", "subject", "headline")}
    kp = shot.get("kit_params") or {}
    if kp.get("screen_text"):
        out["screen_text"] = kp["screen_text"]
    if kp.get("time_of_day"):
        out["time_of_day"] = kp["time_of_day"]
    return out


def kit_limits(shot: dict) -> str:
    """The shot's kit capabilities for the Critic's user message ('' for an unknown kit)."""
    kit = kit_for_location(shot.get("location"))
    if shot.get("engine") == "motion":
        kit = "motion"
    if not kit:
        return ""
    return ("Kit limits for this shot (what this kit CAN show). Judge matches_voice_line against the nearest thing it can "
            "show; never request a fix for something outside it (face-down phone, shutter, door, rain, crowd):\n"
            + capability_text([kit]))


def user_text(shot: dict, voice_line: str, qc: dict | None, tier: str, attempt: int) -> str:
    min_score, avg_score = tier_bar(tier)
    bar = f"every score >= {min_score}" + (f" and average >= {avg_score}" if avg_score is not None else "")
    parts = [
        f"shot_id: {shot['id']}   attempt: {attempt}",
        f"Voice line over this shot: {json.dumps(voice_line or '', ensure_ascii=False)}",
        "Shot spec: " + json.dumps(spec_for_critic(shot), ensure_ascii=False),
        qc_summary(qc) if qc else "Numeric QC: not available.",
        *([kit_limits(shot)] if kit_limits(shot) else []),
        f"Tier: {tier}. Pass bar: {bar}.",
        "The image above is this shot's contact sheet (start, mid, end). Judge it and return the verdict JSON.",
    ]
    return "\n".join(parts)


def image_block(sheet_path: Path) -> dict:
    """Base64 JPEG image block, long side <= MAX_IMAGE_SIDE (studio.llm.image_block)."""
    return llm.image_block(Path(sheet_path))


# ---------------------------------------------------------------- client plumbing

def _call(client, sheet: Path, text: str, meta: dict) -> str:
    """One structured-output call via studio.llm: the sheet image BEFORE the text."""
    return llm.complete(system=system_prompt(), text=text, schema=api_schema("verdict"), effort=EFFORT,
                        max_tokens=MAX_TOKENS, image=Path(sheet), client=client, meta=meta,
                        error=CriticError, agent="critic")


def _parse(text: str, shot_id: int, attempt: int) -> dict:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        raise SchemaValidationError("verdict", [f"$: not valid JSON ({e})"]) from e
    if not isinstance(obj, dict):
        raise SchemaValidationError("verdict", ["$: expected an object"])
    validate("verdict", obj)
    problems = []
    if obj["shot_id"] != shot_id:
        problems.append(f"$.shot_id: must be {shot_id}, got {obj['shot_id']}")
    if obj["attempt"] != attempt:
        problems.append(f"$.attempt: must be {attempt}, got {obj['attempt']}")
    problems += check_verdict(obj)
    if problems:
        raise SchemaValidationError("verdict", problems)
    return obj


def _generate(client, sheet: Path, text: str, shot_id: int, attempt: int, meta: dict) -> dict:
    out = _call(client, sheet, text, meta)
    try:
        return _parse(out, shot_id, attempt)
    except SchemaValidationError as err:
        retry = (f"{text}\n\nA previous answer was:\n{out}\n\nIt was rejected:\n{err}\n\n"
                 "Return the full corrected verdict JSON.")
        out = _call(client, sheet, retry, meta)
        try:
            return _parse(out, shot_id, attempt)
        except SchemaValidationError as err2:
            raise CriticError(f"Critic output invalid after one retry: {err2}") from err2


# ---------------------------------------------------------------- public API

def critique(shot: dict, voice_line: str, sheet_path: Path, qc: dict | None, *, tier: str = "draft",
             attempt: int = 1, client=None, meta: dict | None = None) -> tuple[dict, list[str]]:
    """Judge one shot attempt. Returns (verdict, reasons): a verdict.json-valid dict after the tier/QC
    rules, and the list of rule overrides (empty when the Critic's own verdict stood).
    Raises CriticError on refusal or output invalid after one retry.
    """
    meta = {} if meta is None else meta
    if _stub(client):
        meta.update(cached=False, stub=True, attempts=0, cost_usd=0.0, provider="stub")
        v = stub_verdict(shot, qc, attempt)
    else:
        text = user_text(shot, voice_line, qc, tier, attempt)
        sheet_bytes = Path(sheet_path).read_bytes()
        ns = f"claude:{_model()}:critic:" + hashlib.sha256(system_prompt().encode()).hexdigest()[:12]
        key = cache_key(ns, "critique", {"sheet": hashlib.sha256(sheet_bytes).hexdigest(), "text": text})
        dest = cache_path(key, ".json")
        meta.update(cached=False, cache_key=key)
        with key_lock(key):   # T-047: timed (T-043); an orphaned thread must not block a restart
            if dest.is_file():
                meta["cached"] = True
                v = json.loads(dest.read_text())
            else:
                t0 = time.monotonic()
                v = _generate(client, Path(sheet_path), text, shot["id"], attempt, meta)
                meta["seconds"] = round(time.monotonic() - t0, 2)
                meta["cost_usd"] = round(meta.get("input_tokens", 0) * USD_PER_MTOK_IN / 1e6
                                         + meta.get("output_tokens", 0) * USD_PER_MTOK_OUT / 1e6, 5)
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(f".{dest.name}.{os.urandom(6).hex()}.tmp")   # two threads may write one key
                tmp.write_text(json.dumps(v, ensure_ascii=False, indent=2))
                os.replace(tmp, dest)
    v, reasons = apply_rules(v, tier, qc, shot)
    validate("verdict", v)
    problems = check_verdict(v)
    if problems:  # code bug, never the model's: fail loudly
        raise CriticError("verdict inconsistent after rules: " + "; ".join(problems))
    return v, reasons

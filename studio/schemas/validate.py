"""Validate agent JSON against studio/schemas/*.json.

validate(name, obj) raises SchemaValidationError naming every failing path.
check_shots_timeline / check_verdict cover rules JSON Schema cannot express
(or that would break Claude structured outputs if put in the schema). They
assume a schema-valid object: always run validate() first, then check_*().

These are the SOURCE schemas (the contract). Do not send them to the API as-is;
use studio.schemas.api.api_schema(name) for output_config.format.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from jsonschema import Draft202012Validator

SCHEMA_DIR = Path(__file__).resolve().parent
MAX_FILM_SECONDS = 65.0
TOLERANCE = 0.05  # seconds; float noise from measured audio


class SchemaValidationError(ValueError):
    """Raised by validate(). .errors is a list of 'path: message' strings."""

    def __init__(self, name: str, errors: list[str]):
        self.name = name
        self.errors = errors
        super().__init__(f"{name} failed validation ({len(errors)} error(s)):\n- " + "\n- ".join(errors))


@lru_cache(maxsize=None)
def _validator(name: str) -> Draft202012Validator:
    path = SCHEMA_DIR / f"{name}.json"
    if not path.is_file():
        known = sorted(p.stem for p in SCHEMA_DIR.glob("*.json"))
        raise KeyError(f"unknown schema {name!r}; known: {known}")
    schema = json.loads(path.read_text())
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


BUILDER_ONLY = "x-builder-only"


def _drop_builder_only(node):
    """Copy of a schema without properties marked "x-builder-only": true (and the marker itself)."""
    if isinstance(node, list):
        return [_drop_builder_only(v) for v in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for k, v in node.items():
        if k == BUILDER_ONLY:
            continue
        if k == "properties" and isinstance(v, dict):
            dropped = {p for p, sub in v.items() if isinstance(sub, dict) and sub.get(BUILDER_ONLY)}
            out[k] = {p: _drop_builder_only(sub) for p, sub in v.items() if p not in dropped}
            if dropped and "required" in node:
                out["required"] = [r for r in node["required"] if r not in dropped]
        elif k == "required" and "required" in out:
            continue
        else:
            out[k] = _drop_builder_only(v)
    return out


@lru_cache(maxsize=None)
def _model_schema(name: str) -> dict:
    return _drop_builder_only(_validator(name).schema)


def schema(name: str) -> dict:
    """The schema a model writes against: the source schema minus properties marked
    "x-builder-only": true (fields only code writes, e.g. kit_params.camera_offset, which the
    Scene builder merges in from a Critic fix_note). Shared and cached: do not mutate.

    validate() checks the FULL source schema (builder-only fields included).
    Not for output_config.format (the API rejects some of its keywords);
    use studio.schemas.api.api_schema(name) for that.
    """
    return _model_schema(name)


def full_schema(name: str) -> dict:
    """The full source schema exactly as validate() uses it. Shared and cached: do not mutate."""
    return _validator(name).schema


def _path(error) -> str:
    out = "$"
    for part in error.absolute_path:
        out += f"[{part}]" if isinstance(part, int) else f".{part}"
    return out


def _message(error) -> str:
    if error.validator in ("maxItems", "minItems") and isinstance(error.instance, list):
        limit = "at most" if error.validator == "maxItems" else "at least"
        return f"has {len(error.instance)} items, expected {limit} {error.validator_value}"
    msg = error.message
    return msg if len(msg) <= 200 else msg[:197] + "..."


def validate(name: str, obj) -> None:
    """Raise SchemaValidationError if obj does not match studio/schemas/<name>.json."""
    errors = sorted(_validator(name).iter_errors(obj), key=lambda e: list(map(str, e.absolute_path)))
    if errors:
        raise SchemaValidationError(name, [f"{_path(e)}: {_message(e)}" for e in errors])


def check_shots_timeline(shots) -> list[str]:
    """Timeline rules for a shots.json dict (or its 'shots' list). Empty list = OK.

    Run only after validate("shots", obj) has passed.

    First shot starts at 0; each shot starts where the previous one ends
    (no overlap, no gap, within TOLERANCE); ids unique; film ends by 65 s.
    """
    items = shots["shots"] if isinstance(shots, dict) else shots
    problems: list[str] = []
    if not items:
        return ["no shots"]
    seen: set = set()
    for i, s in enumerate(items):
        if s["id"] in seen:
            problems.append(f"$.shots[{i}].id: duplicate id {s['id']}")
        seen.add(s["id"])
    if abs(items[0]["start"]) > TOLERANCE:
        problems.append(f"$.shots[0].start: first shot starts at {items[0]['start']} s, expected 0")
    for i in range(1, len(items)):
        prev, cur = items[i - 1], items[i]
        prev_end = prev["start"] + prev["seconds"]
        if cur["start"] <= prev["start"]:
            problems.append(f"$.shots[{i}].start: {cur['start']} s is not after previous start {prev['start']} s")
        elif cur["start"] < prev_end - TOLERANCE:
            problems.append(f"$.shots[{i}].start: overlaps previous shot by {prev_end - cur['start']:.2f} s")
        elif cur["start"] > prev_end + TOLERANCE:
            problems.append(f"$.shots[{i}].start: {cur['start'] - prev_end:.2f} s gap after previous shot")
    end = items[-1]["start"] + items[-1]["seconds"]
    if end > MAX_FILM_SECONDS + 1e-9:
        problems.append(f"$.shots: film ends at {end:.2f} s, hard maximum is {MAX_FILM_SECONDS:g} s")
    return problems


def check_verdict(verdict: dict) -> list[str]:
    """Critic consistency. Empty list = OK. Run only after validate("verdict", obj).

    reject: needs a non-empty fix_note and at least one problem.
    pass: needs an empty fix_note and no problems.
    """
    problems: list[str] = []
    if verdict["verdict"] == "reject":
        if not verdict["fix_note"].strip():
            problems.append("$.fix_note: reject needs a concrete fix_note")
        if not verdict["problems"]:
            problems.append("$.problems: reject needs at least one problem")
    else:
        if verdict["fix_note"].strip():
            problems.append("$.fix_note: must be empty on pass")
        if verdict["problems"]:
            problems.append("$.problems: must be empty on pass")
    return problems

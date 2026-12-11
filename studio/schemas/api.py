"""Build the schema sent to Claude structured outputs from studio/schemas/<name>.json.

Usage (Writer / Director / Critic):

    from studio.schemas.api import api_schema
    from studio.schemas.validate import validate, check_shots_timeline

    resp = client.messages.create(
        model="claude-sonnet-5-5", max_tokens=4000, messages=[...],
        output_config={"format": {"type": "json_schema", "schema": api_schema("shots")}},
    )
    obj = json.loads(resp.content[0].text)   # after checking stop_reason != "refusal"
    validate("shots", obj)                   # the source schema is the contract
    problems = check_shots_timeline(obj)     # check_* only after validate()

Never send the raw source schema: the API rejects `type: [x, "null"]` and
unsupported keywords. api_schema() takes a deep copy of the source schema, drops
`$schema`, lists every property in `required` (an optional property must be
nullable, so the model returns null for "absent"), then runs
anthropic.transform_schema, which keeps supported keywords and moves the rest
(minimum, maxLength, maxItems, uniqueItems, ...) into the description text.
Those limits are still enforced by validate() on the reply.
"""
from __future__ import annotations

import copy
from functools import lru_cache

import anthropic

from studio.schemas.validate import schema as source_schema


def _is_nullable(node: dict) -> bool:
    if node.get("type") == "null":
        return True
    if "const" in node:
        return node["const"] is None
    if None in node.get("enum", []):
        return True
    return any(_is_nullable(v) for v in node.get("anyOf", []) + node.get("oneOf", []))


def _require_all(node, path: str = "$") -> None:
    """Make every object list all its properties in `required` (in place).

    Raises ValueError if a property that was optional is not nullable: the API
    would then force the model to invent a value for it.
    """
    if isinstance(node, list):
        for i, item in enumerate(node):
            _require_all(item, f"{path}[{i}]")
        return
    if not isinstance(node, dict):
        return
    props = node.get("properties")
    if isinstance(props, dict):
        required = list(node.get("required", []))
        for key, sub in props.items():
            if key not in required:
                if not _is_nullable(sub):
                    raise ValueError(f"{path}.{key}: optional property must be nullable (anyOf [..., {{type: null}}])")
                required.append(key)
        node["required"] = required
        for key, sub in props.items():
            _require_all(sub, f"{path}.{key}")
    for key in ("items", "anyOf", "oneOf", "allOf"):
        if key in node:
            _require_all(node[key], path + ("[]" if key == "items" else ""))


@lru_cache(maxsize=None)
def _build(name: str) -> dict:
    s = copy.deepcopy(source_schema(name))
    s.pop("$schema", None)
    _require_all(s)
    return anthropic.transform_schema(s)


def api_schema(name: str) -> dict:
    """The output_config.format schema for studio/schemas/<name>.json (a fresh copy each call)."""
    return copy.deepcopy(_build(name))

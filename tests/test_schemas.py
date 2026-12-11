import copy
import json
from pathlib import Path

import pytest

from studio.schemas.api import _require_all, api_schema
from studio.schemas.validate import (
    SchemaValidationError,
    check_shots_timeline,
    check_verdict,
    schema,
    validate,
)

FIX = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIX / name).read_text())


@pytest.mark.parametrize(
    "schema_name,fixture",
    [
        ("script", "script_valid.json"),
        ("shots", "shots_valid.json"),
        ("verdict", "verdict_pass.json"),
        ("verdict", "verdict_reject.json"),
    ],
)
def test_valid_fixtures_pass(schema_name, fixture):
    validate(schema_name, load(fixture))


def test_valid_script_is_a_five_beat_hook():
    s = load("script_valid.json")
    beats = [line["beat"] for line in s["lines"]]
    assert 12 <= len(beats) <= 14
    assert beats[0] == "meme" and beats[1] == "sting"
    for b in ("open_loop", "gag", "open_loop_2", "payoff"):
        assert b in beats
    assert beats[-1] == "cta"
    assert beats.index("open_loop") < beats.index("gag") < beats.index("open_loop_2")
    assert [line["id"] for line in s["lines"]] == list(range(1, len(beats) + 1))


def test_valid_shots_timing_is_plausible():
    sh = load("shots_valid.json")
    secs = [s["seconds"] for s in sh["shots"]]
    assert all(2.5 <= x <= 5 for x in secs)
    assert 3.0 <= sum(secs) / len(secs) <= 4.0
    assert check_shots_timeline(sh) == []
    line_ids = {line["id"] for line in load("script_valid.json")["lines"]}
    assert {s["line_id"] for s in sh["shots"]} == line_ids


@pytest.mark.parametrize(
    "schema_name,fixture,path,words",
    [
        ("script", "script_invalid_15_lines.json", "$.lines", "has 15 items, expected at most 14"),
        ("shots", "shots_invalid_5_5s_shot.json", "$.shots[4].seconds", "5.5"),
        ("verdict", "verdict_invalid_bad_score.json", "$.scores.realism", "7"),
        ("verdict", "verdict_invalid_bad_score.json", "$.problems[2]", "too_blurry"),
    ],
)
def test_invalid_fixtures_fail_with_path(schema_name, fixture, path, words):
    with pytest.raises(SchemaValidationError) as exc:
        validate(schema_name, load(fixture))
    msg = str(exc.value)
    assert msg.startswith(f"{schema_name} failed validation")
    line = next((e for e in exc.value.errors if e.startswith(path + ":")), None)
    assert line is not None, msg
    assert words in line


def test_error_message_lists_every_failure():
    v = load("verdict_reject.json")
    del v["fix_note"]
    v["extra"] = 1
    with pytest.raises(SchemaValidationError) as exc:
        validate("verdict", v)
    joined = "\n".join(exc.value.errors)
    assert "'fix_note' is a required property" in joined
    assert "extra" in joined


@pytest.mark.parametrize("bad", [2.4, 5.01])
def test_shot_length_bounds(bad):
    sh = load("shots_valid.json")
    sh["shots"][0]["seconds"] = bad
    with pytest.raises(SchemaValidationError, match=r"\$\.shots\[0\]\.seconds"):
        validate("shots", sh)


def test_unknown_schema_name():
    with pytest.raises(KeyError, match="known"):
        validate("nope", {})


def test_schemas_load_once_and_are_2020_12():
    for name in ("script", "shots", "verdict"):
        assert schema(name) is schema(name)
        assert schema(name)["$schema"].endswith("2020-12/schema")


# ---- timeline rules JSON Schema cannot express ----

def test_timeline_overlap_fixture_is_schema_valid_but_fails_check():
    sh = load("shots_timeline_overlap.json")
    validate("shots", sh)
    problems = check_shots_timeline(sh)
    assert any("$.shots[6].start" in p and "overlaps" in p for p in problems)


def test_timeline_accepts_bare_list():
    assert check_shots_timeline(load("shots_valid.json")["shots"]) == []


def test_timeline_start_not_increasing():
    sh = load("shots_valid.json")
    sh["shots"][3]["start"] = sh["shots"][2]["start"]
    assert any("not after previous start" in p for p in check_shots_timeline(sh))


def test_timeline_gap_and_first_start():
    sh = load("shots_valid.json")
    for s in sh["shots"]:
        s["start"] = round(s["start"] + 1.0, 2)
    sh["shots"][5]["start"] += 0.5
    problems = check_shots_timeline(sh)
    assert any(p.startswith("$.shots[0].start") for p in problems)
    assert any("$.shots[5].start" in p and "gap" in p for p in problems)


def test_timeline_total_over_65s():
    sh = load("shots_valid.json")
    shots = sh["shots"]
    t = shots[-1]["start"] + shots[-1]["seconds"]
    nid = shots[-1]["id"]
    while t <= 65:
        nid += 1
        shots.append(dict(copy.deepcopy(shots[-1]), id=nid, start=round(t, 2), seconds=5))
        t += 5
    validate("shots", sh)
    problems = check_shots_timeline(sh)
    assert any("hard maximum is 65 s" in p for p in problems)


def test_timeline_duplicate_ids():
    sh = load("shots_valid.json")
    sh["shots"][2]["id"] = sh["shots"][1]["id"]
    assert any("duplicate id" in p for p in check_shots_timeline(sh))


def test_timeline_tolerates_float_noise():
    sh = load("shots_valid.json")
    sh["shots"][4]["start"] += 0.03
    assert check_shots_timeline(sh) == []


# ---- verdict consistency ----

def test_verdict_checks():
    assert check_verdict(load("verdict_pass.json")) == []
    assert check_verdict(load("verdict_reject.json")) == []
    nf = load("verdict_reject_no_fix_note.json")
    validate("verdict", nf)
    assert check_verdict(nf) == ["$.fix_note: reject needs a concrete fix_note"]
    p = load("verdict_pass.json")
    p["fix_note"] = "brighten it"
    assert check_verdict(p) == ["$.fix_note: must be empty on pass"]
    r = load("verdict_reject.json")
    r["problems"] = []
    assert check_verdict(r) == ["$.problems: reject needs at least one problem"]
    p = load("verdict_pass.json")
    p["problems"] = ["too_still"]
    validate("verdict", p)
    assert check_verdict(p) == ["$.problems: must be empty on pass"]


# ---- every valid fixture passes validate + check_* ----

@pytest.mark.parametrize(
    "schema_name,fixture",
    [
        ("script", "script_valid.json"),
        ("shots", "shots_valid.json"),
        ("verdict", "verdict_pass.json"),
        ("verdict", "verdict_reject.json"),
    ],
)
def test_valid_fixtures_pass_validate_then_checks(schema_name, fixture):
    obj = load(fixture)
    validate(schema_name, obj)
    if schema_name == "shots":
        assert check_shots_timeline(obj) == []
    if schema_name == "verdict":
        assert check_verdict(obj) == []


# ---- realistic film: timing follows the words ----

WPS = 2.7  # natural speaking rate used to build the fixtures


def _words(text):
    return len(text.split())


def test_fixture_film_is_about_60s_and_paced_by_words():
    script, sh = load("script_valid.json"), load("shots_valid.json")
    shots = sh["shots"]
    end = shots[-1]["start"] + shots[-1]["seconds"]
    assert 58 <= end <= 65
    assert script["target_seconds"] == sh["film"]["target_seconds"] == 60
    for line in script["lines"]:
        secs = sum(s["seconds"] for s in shots if s["line_id"] == line["id"])
        wps = _words(line["text"]) / secs
        assert wps <= 3.0, f"line {line['id']}: {wps:.2f} words/s"
        assert secs >= _words(line["text"]) / WPS, f"line {line['id']} squeezed into its slot"
    # line 1 is the meme: short, <= 2 s of speech
    assert _words(script["lines"][0]["text"]) / WPS <= 2.0


def test_fixture_asks_a_comment_question_in_first_10s():
    script, shots = load("script_valid.json"), load("shots_valid.json")["shots"]
    first_start = {}
    for s in shots:
        first_start.setdefault(s["line_id"], s["start"])
    asks = [ln for ln in script["lines"] if "?" in ln["text"] and "comment" in ln["text"].lower()]
    assert any(first_start[ln["id"]] < 10 for ln in asks)
    assert script["lines"][-1]["beat"] == "cta" and "?" in script["lines"][-1]["text"]


def test_fixture_mixes_engines_and_3d_shots_carry_kit_params():
    shots = load("shots_valid.json")["shots"]
    engines = {s["engine"] for s in shots}
    assert {"3d", "motion"} <= engines
    for s in shots:
        if s["engine"] == "3d":
            assert s["kit_params"] is not None, s["id"]
            assert set(s["kit_params"]) == {"time_of_day", "props_on", "props_off", "screen_text", "notes"}
        else:
            assert s["kit_params"] is None, s["id"]
    assert len({s["location"] for s in shots}) >= 5


def test_kit_params_rejects_unknown_keys():
    sh = load("shots_valid.json")
    sh["shots"][0]["kit_params"]["fog"] = 0.4
    with pytest.raises(SchemaValidationError, match=r"\$\.shots\[0\]\.kit_params"):
        validate("shots", sh)


# ---- API schemas for structured outputs ----

def _walk(node, fn, path="$"):
    if isinstance(node, dict):
        fn(node, path)
        for k, v in node.items():
            _walk(v, fn, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            _walk(v, fn, f"{path}[{i}]")


def test_source_schemas_have_no_type_arrays():
    def no_list_type(node, path):
        assert not isinstance(node.get("type"), list), f"{path}: use anyOf for nullables"

    for name in ("script", "shots", "verdict"):
        _walk(schema(name), no_list_type)


@pytest.mark.parametrize("name", ["script", "shots", "verdict"])
def test_api_schema_is_strict(name):
    s = api_schema(name)
    assert "$schema" not in s
    assert s["type"] == "object"

    def strict(node, path):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False, path
            assert set(node["required"]) == set(node["properties"]), path
        for bad in ("minimum", "maximum", "minLength", "maxLength", "maxItems", "uniqueItems", "$schema"):
            assert bad not in node, f"{path}: {bad}"
        if "minItems" in node:
            assert node["minItems"] in (0, 1), path

    _walk(s, strict)
    # limits moved into descriptions, not lost
    assert "maximum" in json.dumps(s)


def test_api_schema_returns_fresh_copy_and_leaves_source_alone():
    a = api_schema("shots")
    a["properties"].clear()
    assert api_schema("shots")["properties"]
    assert "$schema" in schema("shots")
    assert "headline" not in schema("script")["properties"]["lines"]["items"]["required"]


def test_api_schema_needs_nullable_optionals():
    with pytest.raises(ValueError, match=r"\$\.x: optional property must be nullable"):
        _require_all({"type": "object", "properties": {"x": {"type": "string"}}, "required": []})


@pytest.mark.parametrize(
    "name,fixture",
    [("script", "script_valid.json"), ("shots", "shots_valid.json"), ("verdict", "verdict_reject.json")],
)
def test_fixtures_carry_every_api_required_key(name, fixture):
    """A structured-outputs reply always has every key; the fixtures look like one."""
    obj = load(fixture)

    def check(node, inst, path):
        if isinstance(inst, dict) and node.get("type") == "object":
            assert set(inst) == set(node["required"]), path
            for k, sub in node["properties"].items():
                check(sub, inst[k], f"{path}.{k}")
        elif isinstance(inst, list) and "items" in node:
            for i, v in enumerate(inst):
                check(node["items"], v, f"{path}[{i}]")
        elif inst is not None and "anyOf" in node:
            for variant in node["anyOf"]:
                if variant.get("type") == "object" and isinstance(inst, dict):
                    check(variant, inst, path)

    check(api_schema(name), obj, "$")

"""Director agent tests. Offline: the Claude client is a mock; STUB_AGENTS covers the stub path."""
import copy
import json
import re
import random
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents import director  # noqa: E402
from studio.agents.director import (  # noqa: E402
    DirectorError,
    allowed_engines,
    check_plan,
    direct_film,
    fixture_timeline,
    line_spans,
    stub_plan,
    time_shots,
)
from studio.schemas.validate import check_shots_timeline, validate  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
KITS = ["office", "shop", "motion"]


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    for k in ("STUB_AGENTS", "CLAUDE_MODEL", "CLAUDE_FALLBACKS", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    # T-034: never reach the real `claude` CLI from these tests; no-client paths behave as before
    # (anthropic_api with no key fails), mock clients are used as given
    monkeypatch.setenv("LLM_PROVIDER", "anthropic_api")


def fixture_script():
    return json.loads((FIX / "script_valid.json").read_text())


def make_script(durations, title="Sample film"):
    """A script with len(durations) lines (meme, sting, ..., cta) and a timeline with real gaps."""
    n = len(durations)
    lines = []
    for i in range(n):
        beat = "meme" if i == 0 else "sting" if i == 1 else "cta" if i == n - 1 else "explain"
        lines.append({"id": i + 1, "beat": beat, "scene_break": i % 3 == 2, "headline": None,
                      "text": f"Line {i + 1} says something about a phone on a desk."})
    script = {"title": title, "language": "en", "genre": "3d-explainer", "target_seconds": 60,
              "lines": lines, "punchline_card": "Remember this."}
    t, tl = 0.0, []
    for i, d in enumerate(durations):
        if i:
            t += 0.6 if lines[i]["scene_break"] else 0.26
        tl.append({"line_id": i + 1, "start": round(t, 3), "end": round(t + d, 3)})
        t += d
    return script, tl


# The four samples: the fixture film plus three with awkward line lengths
# (very short hook, a 9 s line, many sub-2.5 s lines, a 30-40 s Draft film).
SAMPLES = {
    "fixture-upi": (fixture_script(), fixture_timeline()),
    "charging-60s": make_script([1.3, 4.8, 2.2, 3.9, 9.1, 3.3, 2.0, 5.6, 4.1, 3.0, 4.4, 2.4, 3.6]),
    "chai-draft-35s": make_script([1.1, 3.4, 1.8, 4.6, 3.2, 5.2, 2.1, 3.9, 4.0]),
    "presenter-choppy": make_script([2.0, 1.4, 1.2, 1.6, 6.3, 1.5, 1.3, 2.2, 7.8, 1.9]),
}


def model_plan(script, two_for_long=None, **over):
    """What a well-behaved model would return: one shot per line (two for long lines),
    alternating 3d kits and motion cards shot by shot, cameras rotating."""
    tl_long = two_for_long or set()
    shots, kits3d, n3d = [], ["shop", "office"], 0
    for ln in script["lines"]:
        for k in range(2 if ln["id"] in tl_long else 1):
            n = len(shots)
            three_d = n % 2 == 0
            loc = kits3d[n3d % 2] if three_d else "free"
            n3d += three_d
            shots.append({
                "id": n + 1, "line_id": ln["id"], "engine": "3d" if three_d else "motion",
                "location": loc, "camera": ["closeup", "wide", "pov", "low"][n % 4], "start": 0, "seconds": 3,
                "subject": f"subject for line {ln['id']}",
                "prompt": "notes" if three_d else "layout: kinetic; big comment bubble",
                "kit_params": ({"time_of_day": "night", "props_on": ["phone"], "props_off": None,
                                "screen_text": None, "notes": None} if three_d else None),
                "ref_image": None, "headline": ln.get("headline"),
            })
    plan = {"film": {"title": script["title"], "aspect": "9:16", "target_seconds": 60, "tier": "draft"},
            "shots": shots}
    plan.update(over)
    return plan


def resp(obj=None, *, text=None, stop_reason="end_turn"):
    body = text if text is not None else json.dumps(obj)
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="cyber") if stop_reason == "refusal" else None,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=body)],
        usage=SimpleNamespace(input_tokens=2000, output_tokens=1500),
    )


class FakeClient:
    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create("beta")))
        self.messages = SimpleNamespace(create=self._create("plain"))

    def _create(self, kind):
        def create(**kwargs):
            self.calls.append((kind, kwargs))
            return self.queue.pop(0)
        return create


def assert_good(out, script, tl, end_card=False):
    validate("shots", out)
    assert check_shots_timeline(out) == []
    secs = [s["seconds"] for s in out["shots"]]
    assert all(2.5 <= s <= 5 for s in secs), secs
    want = tl[-1]["end"] + (2.5 if end_card else 0)
    assert abs(sum(secs) - want) <= 0.1
    assert out["shots"][0]["line_id"] == script["lines"][0]["id"]
    assert [s["id"] for s in out["shots"]] == list(range(1, len(secs) + 1))


# ---------------------------------------------------------------- timing (code, not the model)

def test_fixture_timeline_has_gaps_and_matches_script():
    s, tl = fixture_script(), fixture_timeline()
    assert [t["line_id"] for t in tl] == [ln["id"] for ln in s["lines"]]
    for a, b, ln in zip(tl, tl[1:], s["lines"][1:]):
        assert b["start"] - a["end"] == pytest.approx(0.6 if ln["scene_break"] else 0.26, abs=1e-6)
    assert tl[-1]["end"] == pytest.approx(59.96)


def test_line_spans_cut_in_the_middle_of_each_pause():
    tl = fixture_timeline()
    spans = line_spans(tl)
    assert spans[0][1] == 0 and spans[-1][2] == round(tl[-1]["end"] * 100)
    for (_, _, end), t, nxt in zip(spans, tl, tl[1:]):
        assert t["end"] * 100 <= end <= nxt["start"] * 100  # the cut sits inside the gap


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_four_samples_shots_in_range_and_sum_to_voice(name):
    script, tl = SAMPLES[name]
    long_lines = {t["line_id"] for t in tl if t["end"] - t["start"] > 5}
    out = director.finalize(model_plan(script, long_lines), script, tl, "draft", ["3d", "motion"], KITS)
    assert_good(out, script, tl)


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_four_samples_stub(name, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = SAMPLES[name]
    assert_good(direct_film(script, tl, "draft", KITS), script, tl)


def test_cuts_between_lines_land_in_pauses_when_lines_are_long_enough():
    script, tl = make_script([3.0, 4.0, 3.5, 4.5, 3.2])
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS)
    assert len(out["shots"]) == 5
    for shot, t, nxt in zip(out["shots"], tl, tl[1:]):
        cut = shot["start"] + shot["seconds"]
        assert t["end"] - 1e-6 <= cut <= nxt["start"] + 1e-6


def test_short_hook_borrows_time_and_keeps_both_pictures():
    script, tl = make_script([1.3, 4.0, 3.5, 4.5])
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS)
    assert [s["line_id"] for s in out["shots"]] == [1, 2, 3, 4]
    assert out["shots"][0]["seconds"] == 2.5


def test_long_shot_splits_with_a_new_camera():
    script, tl = make_script([3.0, 9.1, 3.0])
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS)
    two = [s for s in out["shots"] if s["line_id"] == 2]
    assert len(two) == 2 and two[0]["camera"] != two[1]["camera"] and two[1]["headline"] is None


def test_random_timelines_always_valid():
    rng = random.Random(7)
    for _ in range(300):
        durs = [round(rng.uniform(0.8, 11), 2) for _ in range(rng.randint(4, 14))]
        if not 9 <= sum(durs) + 0.6 * len(durs) <= 62:
            continue
        script, tl = make_script(durs)
        out = director.finalize(model_plan(script, {i + 1 for i in range(len(durs)) if rng.random() < 0.4}),
                                script, tl, "draft", ["3d", "motion"], KITS)
        assert_good(out, script, tl)


def test_time_shots_is_deterministic():
    script, tl = SAMPLES["presenter-choppy"]
    plan = model_plan(script)
    assert time_shots(plan["shots"], tl) == time_shots(copy.deepcopy(plan["shots"]), tl)


def test_end_card_adds_2_5_s():
    script, tl = SAMPLES["fixture-upi"]
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS, end_card=True)
    assert_good(out, script, tl, end_card=True)
    assert out["shots"][-1]["engine"] == "motion" and out["shots"][-1]["seconds"] == 2.5


def test_too_short_voice_fails():
    script, tl = make_script([1.0, 1.0, 1.0, 1.0])
    with pytest.raises(DirectorError, match="7.5 s"):
        time_shots(model_plan(script)["shots"], tl)


# ---------------------------------------------------------------- plan rules

def test_allowed_engines_follow_tier_and_kits():
    assert allowed_engines("draft", KITS) == ["3d", "motion"]
    assert allowed_engines("standard", KITS) == ["3d", "motion", "generated"]
    assert allowed_engines("draft", ["motion"]) == ["motion"]
    with pytest.raises(DirectorError):
        allowed_engines("ultra", KITS)


def test_check_plan_catches_rule_breaks():
    script = fixture_script()
    plan = model_plan(script)
    plan["shots"] = plan["shots"][1:]                    # hook line has no shot, shot 1 is line 2
    plan["shots"][0].update(engine="3d", location="street")
    plan["shots"][1].update(engine="motion", location="office", kit_params={
        "time_of_day": "night", "props_on": None, "props_off": None, "screen_text": None, "notes": None})
    plan["shots"][2]["engine"] = "generated"
    problems = "\n".join(check_plan(plan, script, ["3d", "motion"], KITS))
    for needle in ("must show the hook", "3d shots need a real kit", "motion cards use location 'free'",
                   "motion cards only use screen_text/notes", "'generated' is not allowed", "missing lines [1]"):
        assert needle in problems


def test_stub_plan_maps_fixture_locations_onto_kits():
    plan = stub_plan(fixture_script(), ["3d", "motion"], KITS)
    assert {s["location"] for s in plan["shots"]} <= {"office", "shop", "free"}
    assert plan["shots"][0]["line_id"] == 1


# ---------------------------------------------------------------- stub mode

def test_stub_needs_no_client(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setattr(director, "_client", lambda: pytest.fail("stub must not build a client"))
    script, tl = SAMPLES["fixture-upi"]
    a = direct_film(script, tl)
    assert a == direct_film(script, tl)
    assert a["shots"][0]["subject"].startswith("a phone's UPI success tick")


def test_stub_motion_only_kits(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = SAMPLES["chai-draft-35s"]
    out = direct_film(script, tl, "draft", ["motion"])
    assert {s["engine"] for s in out["shots"]} == {"motion"}


def test_bad_timeline_rejected(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = SAMPLES["chai-draft-35s"]
    with pytest.raises(DirectorError, match="timeline"):
        direct_film(script, tl[:-1])


# ---------------------------------------------------------------- live path (mock client)

def test_live_call_shape_and_timing_from_code():
    script, tl = SAMPLES["fixture-upi"]
    plan = model_plan(script)
    for s in plan["shots"]:
        s["start"], s["seconds"] = 99, 99  # the model's timing is ignored
    client, meta = FakeClient(resp(plan)), {}
    out = direct_film(script, tl, "draft", KITS, client=client, meta=meta)
    assert_good(out, script, tl)
    kind, kw = client.calls[0]
    assert kind == "beta" and kw["betas"] == [director.FALLBACK_BETA] and kw["fallbacks"] == "default"
    assert kw["model"] == "claude-sonnet-5-5"
    assert kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert "temperature" not in kw and "thinking" not in kw and "tool_choice" not in kw
    assert kw["messages"][-1]["role"] == "user"
    assert "line 13" in kw["messages"][0]["content"] and "office" in kw["messages"][0]["content"]
    assert meta["attempts"] == 1 and meta["cost_usd"] > 0 and meta["cached"] is False


def test_retry_once_with_error_then_succeeds():
    script, tl = SAMPLES["charging-60s"]
    bad = model_plan(script)
    bad["shots"][0].update(location="street")
    client = FakeClient(resp(bad), resp(model_plan(script)))
    meta = {}
    out = direct_film(script, tl, client=client, meta=meta)
    assert_good(out, script, tl)
    retry_text = client.calls[1][1]["messages"][0]["content"]
    assert "3d shots need a real kit" in retry_text and len(client.calls[1][1]["messages"]) == 1
    assert meta["attempts"] == 2


def test_invalid_twice_fails_and_is_not_cached():
    script, tl = SAMPLES["charging-60s"]
    bad = model_plan(script)
    bad["shots"][0]["headline"] = "x" * 50
    with pytest.raises(DirectorError, match="after one retry"):
        direct_film(script, tl, client=FakeClient(resp(bad), resp(text="not json")))
    out = direct_film(script, tl, client=FakeClient(resp(model_plan(script))))
    assert_good(out, script, tl)


def test_refusal_is_a_failed_step():
    script, tl = SAMPLES["charging-60s"]
    with pytest.raises(DirectorError, match="refused"):
        direct_film(script, tl, client=FakeClient(resp(text="", stop_reason="refusal")))


def test_cache_hit_makes_no_call():
    script, tl = SAMPLES["chai-draft-35s"]
    first = direct_film(script, tl, client=FakeClient(resp(model_plan(script))))
    meta = {}
    again = direct_film(script, tl, client=FakeClient(), meta=meta)
    assert again == first and meta["cached"] is True


def test_plain_endpoint_when_fallbacks_off(monkeypatch):
    monkeypatch.setenv("CLAUDE_FALLBACKS", "0")
    script, tl = SAMPLES["chai-draft-35s"]
    client = FakeClient(resp(model_plan(script)))
    direct_film(script, tl, client=client)
    assert client.calls[0][0] == "plain" and "betas" not in client.calls[0][1]


# ---------------------------------------------------------------- r1 fixes

def test_r1_weak_plan_one_office_location_rejected():
    """Reviewer's case: 7 office/wide 3d shots + 1 motion card used to pass ('free' counted as a place)."""
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1, 3.6, 3.9, 3.3])
    plan = model_plan(script)
    for s in plan["shots"][:7]:
        s.update(engine="3d", location="office", camera="wide", prompt="notes",
                 kit_params={"time_of_day": "night", "props_on": None, "props_off": None,
                             "screen_text": None, "notes": None})
    problems = "\n".join(check_plan(plan, script, ["3d", "motion"], KITS))
    assert "at least 2 different real places" in problems
    assert "same location 'office' and camera 'wide'" in problems
    assert "is a scene_break; change location" in problems  # line 3 and line 6 break


def test_r1_variety_passes_with_two_kits_and_motion_free_does_not_count():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    plan = model_plan(script)
    assert check_plan(plan, script, ["3d", "motion"], KITS) == []
    for s in plan["shots"]:
        if s["engine"] == "3d":
            s["location"] = "office"
    assert any("2 different real places" in p for p in check_plan(plan, script, ["3d", "motion"], KITS))
    # with a single 3d kit, variety of places cannot be asked for
    assert not any("real places" in p for p in check_plan(plan, script, ["3d", "motion"], ["office", "motion"]))


def test_r1_scene_break_must_change_location():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8])   # line 3 is a scene_break
    plan = model_plan(script)
    plan["shots"][2].update(engine="motion", location="free", kit_params=None, camera="pov",
                            prompt="layout: kinetic; x")
    plan["shots"][1]["camera"] = "low"                # shots 2 and 3 are both free motion cards now
    problems = "\n".join(check_plan(plan, script, ["3d", "motion"], KITS))
    assert "$.shots[2].location: line 3 is a scene_break" in problems


@pytest.mark.parametrize("voice", [7.5, 7.8, 8.4, 9.3, 9.99])
def test_r1_short_voice_still_gets_three_shots(voice):
    durs = [voice / 2 - 0.13, voice / 2 - 0.13]       # 2 lines, one 0.26 s gap
    script, tl = make_script(durs)
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS)
    assert len(out["shots"]) >= 3
    assert_good(out, script, tl)


def test_r1_fuzz_short_films_never_under_three_shots():
    rng = random.Random(11)
    for _ in range(2000):
        n = rng.randint(1, 4)
        durs = [round(rng.uniform(0.5, 6), 2) for _ in range(n)]
        script, tl = make_script(durs)
        if tl[-1]["end"] < 7.5:
            continue
        out = director.finalize(model_plan(script, {i + 1 for i in range(n) if rng.random() < 0.5}),
                                script, tl, "draft", ["3d", "motion"], KITS)
        assert_good(out, script, tl)


@pytest.mark.parametrize("durs,end_card,needle", [
    ([1.5, 1.5, 1.5, 1.5], False, "at least 7.5 s"),
    ([6.0] * 11, False, "hard maximum is 65 s"),
    ([6.0] * 10 + [2.0], True, "hard maximum is 65 s"),
])
def test_r1_timing_faults_fail_before_any_call(durs, end_card, needle):
    script, tl = make_script(durs)
    client = FakeClient()
    with pytest.raises(DirectorError, match=needle):
        direct_film(script, tl, client=client, end_card=end_card)
    assert client.calls == []


def test_r1_timing_faults_fail_in_stub_mode_too(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = make_script([1.5, 1.5, 1.5, 1.5])
    with pytest.raises(DirectorError, match="7.5 s"):
        direct_film(script, tl)


# ---------------------------------------------------------------- r1 item 4: motion layout tags

def test_r1_motion_layouts_tagged_in_stub_and_checked():
    plan = stub_plan(fixture_script(), ["3d", "motion"], KITS)
    by_line = {}
    for s in plan["shots"]:
        if s["engine"] == "motion":
            by_line.setdefault(s["line_id"], []).append(s)
            assert director.LAYOUT_TAG.search(s["prompt"])
    # line 12 "back in 1 day ... 5 days" has digits -> countup with the number in screen_text
    assert director.motion_layout(by_line[12][0]) == "countup"
    assert by_line[12][0]["kit_params"]["screen_text"].startswith("1 day")
    # line 3 (comment question) -> kinetic, kit_params null
    assert director.motion_layout(by_line[3][0]) == "kinetic"
    assert by_line[3][0]["kit_params"]["screen_text"] == "Has that happened to you?"   # T-036: first words of the line
    # a flow line -> steps "A -> B -> C"
    shot = {"prompt": "x", "kit_params": None}
    director._tag_motion(shot, "It debits you first, then NPCI tells the shop's bank to credit.")
    assert director.motion_layout(shot) == "steps"
    assert shot["kit_params"]["screen_text"].count("->") >= 1
    # the check: countup without a number / steps without arrows are rejected
    script = fixture_script()
    bad = copy.deepcopy(plan)
    m = by_line[12][0]
    i = bad["shots"].index(m)
    bad["shots"][i]["kit_params"]["screen_text"] = "no number"
    j = bad["shots"].index(by_line[3][0])
    bad["shots"][j]["prompt"] = "layout: steps; flow"
    problems = "\n".join(check_plan(bad, script, ["3d", "motion"], KITS))
    assert "layout countup needs the number" in problems and "layout steps needs 'A -> B -> C'" in problems


# ---------------------------------------------------------------- r2: tier x kit-set matrix (stub)

TIERS = ["draft", "standard", "hero"]
KIT_SETS = [["office", "motion"], ["shop", "motion"], ["office"], ["motion"], ["office", "shop"],
            ["office", "shop", "motion"]]
WORDS = ["phone", "counter", "then", "goes to", "5 days", "₹240", "bank", "2 s", "desk", "app", "meter", "20 %"]


def random_scripts(n=100, seed=2026):
    rng = random.Random(seed)
    out = []
    for k in range(n):
        lines = rng.randint(4, 14)
        durs = [round(rng.uniform(0.8, 7.5), 2) for _ in range(lines)]
        script, tl = make_script(durs, title=f"Random film {k}")
        for i, ln in enumerate(script["lines"]):
            ln["scene_break"] = i > 0 and rng.random() < 0.45
            ln["text"] = " ".join(rng.choice(WORDS) for _ in range(rng.randint(3, 9))) + "."
        t, tl = 0.0, []
        for i, d in enumerate(durs):  # rebuild gaps for the new scene breaks
            if i:
                t += 0.6 if script["lines"][i]["scene_break"] else 0.26
            tl.append({"line_id": i + 1, "start": round(t, 3), "end": round(t + d, 3)})
            t += d
        out.append((script, tl))
    return out


RANDOM_SCRIPTS = random_scripts()


@pytest.mark.parametrize("tier", TIERS)
@pytest.mark.parametrize("kits", KIT_SETS, ids=["+".join(k) for k in KIT_SETS])
def test_r2_stub_matrix_every_tier_and_kit_set(tier, kits, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    cases = [(fixture_script(), fixture_timeline())] + RANDOM_SCRIPTS
    films = timing_errors = 0
    for script, tl in cases:
        try:
            out = direct_film(script, tl, tier, kits)
        except DirectorError as e:
            assert "at least 7.5 s" in str(e) or "hard maximum is 65 s" in str(e), str(e)
            timing_errors += 1
            continue
        assert_good(out, script, tl)
        engines = {s["engine"] for s in out["shots"]}
        assert "generated" not in engines                       # the stub never invents clips
        if "motion" not in kits:
            assert engines == {"3d"}
        if not director.kit_locations(kits):
            assert engines == {"motion"}
        # the plan passed check_plan inside finalize; timing may merge lines, but never repeats place+camera
        for x, y in zip(out["shots"], out["shots"][1:]):
            assert not (x["location"] == y["location"] != "free" and x["camera"] == y["camera"])
        assert not shop_bad(out["shots"]), shop_bad(out["shots"])        # T-032
        films += 1
    assert films >= 60, (films, timing_errors)


def test_r2_fixture_one_kit_draft_passes(monkeypatch):
    """Reviewer's blocker 2: one 3d kit + motion, scene_break line 2 used to fail."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    out = direct_film(fixture_script(), fixture_timeline(), "draft", ["office", "motion"])
    assert_good(out, fixture_script(), fixture_timeline())


def test_r2_generated_allowed_but_unused_does_not_demand_two_places():
    """Blocker 1: tier standard allows 'generated', kits [office, motion]: one real place is fine."""
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    plan = model_plan(script)
    for s in plan["shots"]:
        if s["engine"] == "3d":
            s["location"] = "office"
    engines = allowed_engines("standard", ["office", "motion"])
    assert "generated" in engines
    assert check_plan(plan, script, engines, ["office", "motion"]) == []


def test_r2_scene_break_satisfied_by_engine_change_and_skipped_with_one_setting():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8])  # line 3 is a scene_break
    plan = model_plan(script)                         # 3d, motion, 3d, motion: engine changes each shot
    for s in plan["shots"]:
        if s["engine"] == "3d":
            s["location"] = "office"
    assert check_plan(plan, script, ["3d", "motion"], ["office", "motion"]) == []
    # motion only: every shot is a 'free' card, scene_break and camera rules cannot apply
    cards = copy.deepcopy(plan)
    for s in cards["shots"]:
        s.update(engine="motion", location="free", kit_params=None, prompt="layout: kinetic; x", camera="wide")
    assert check_plan(cards, script, ["motion"], ["motion"]) == []


def test_r2_layout_tag_accepts_count_up_and_quotes():
    assert director.motion_layout({"prompt": 'layout: "count-up"; big number'}) == "countup"
    assert director.motion_layout({"prompt": "layout='steps'"}) == "steps"
    assert director.motion_layout({"prompt": "no tag"}) == "kinetic"


# ---------------------------------------------------------------- T-032 unsupported cameras per kit

SHOP_BAD = {"overhead", "low"}


def shop_bad(shots):
    return [(s.get("id"), s["camera"]) for s in shots if s["location"] == "shop" and s["camera"] in SHOP_BAD]


def test_t032_table_names_the_shop_presets():
    assert director.UNSUPPORTED_CAMERAS["shop"] == SHOP_BAD
    assert director.supported_cameras("shop") == ["wide", "pov", "closeup", "tracking", "pushin"]
    assert director.supported_cameras("office") == list(director.CAMERAS)
    assert director.camera_ok("free", "overhead") and director.camera_ok("office", "low")


@pytest.mark.parametrize("cam", sorted(SHOP_BAD))
def test_t032_check_plan_rejects_shop_overhead_and_low(cam):
    script, _ = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    plan = model_plan(script)
    assert check_plan(plan, script, ["3d", "motion"], KITS) == []
    shop = next(i for i, s in enumerate(plan["shots"]) if s["location"] == "shop")
    plan["shots"][shop]["camera"] = cam
    problems = check_plan(plan, script, ["3d", "motion"], KITS)
    assert problems == [f"$.shots[{shop}].camera: the shop kit does not support camera '{cam}'; "
                        "use one of ['wide', 'pov', 'closeup', 'tracking', 'pushin']"]
    with pytest.raises(director.SchemaValidationError, match="does not support camera"):
        director.finalize(plan, script, make_script([3.5, 4.0, 3.2, 3.8, 4.1])[1], "draft", ["3d", "motion"], KITS)


def test_t032_office_and_motion_cards_are_exempt():
    script, _ = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    plan = model_plan(script)
    for s in plan["shots"]:
        if s["location"] == "office":
            s["camera"] = "overhead"
        elif s["engine"] == "motion":
            s["camera"] = "low"                     # the motion kit ignores camera
    assert check_plan(plan, script, ["3d", "motion"], KITS) == []


def test_t032_next_camera_skips_unsupported_presets():
    for cam in director.CAMERAS:
        for avoid in (None, *director.CAMERAS):
            c = director._next_camera(cam, avoid=avoid, location="shop")
            assert c not in SHOP_BAD
            if cam not in SHOP_BAD:
                assert c != cam
    assert director._next_camera("pov", location="shop") == "closeup"
    assert director._next_camera("closeup", location="shop") == "tracking"   # skips low
    assert director._next_camera("wide", location="office") == "overhead"


def test_t032_fuzz_checked_plans_never_cycle_into_shop_overhead_or_low():
    """Long lines split (fresh camera per part) and 7.5-10 s films re-cut into thirds both cycle
    cameras; with the shop on every 3d shot none of them may land on overhead or low."""
    rng = random.Random(32)
    films = 0
    for _ in range(400):
        durs = [round(rng.uniform(0.8, 14), 2) for _ in range(rng.randint(3, 12))]
        if not 7.6 <= sum(durs) + 0.6 * len(durs) <= 62:
            continue
        script, tl = make_script(durs)
        plan = model_plan(script, {i + 1 for i in range(len(durs)) if rng.random() < 0.4})
        prev = None
        for s in plan["shots"]:
            if s["engine"] == "3d":
                s["camera"] = rng.choice([c for c in director.supported_cameras("shop") if c != prev])
                prev = s["camera"]
        try:
            out = director.finalize(plan, script, tl, "draft", ["3d", "motion"], KITS)
        except director.SchemaValidationError as e:
            assert "does not support camera" not in str(e), str(e)
            continue
        assert_good(out, script, tl)
        assert not shop_bad(out["shots"]), shop_bad(out["shots"])
        films += 1
    assert films >= 100


@pytest.mark.parametrize("kits", [["shop", "motion"], ["shop"], ["office", "shop", "motion"], ["shop", "office"]])
def test_t032_stub_never_puts_overhead_or_low_on_the_shop(kits, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    for script, tl in [(fixture_script(), fixture_timeline())] + RANDOM_SCRIPTS:
        engines = allowed_engines("draft", kits)
        assert not shop_bad(stub_plan(script, engines, kits)["shots"])
        try:
            out = direct_film(script, tl, "draft", kits)
        except DirectorError as e:
            assert "at least 7.5 s" in str(e) or "hard maximum is 65 s" in str(e), str(e)
            continue
        assert not shop_bad(out["shots"]), (kits, shop_bad(out["shots"]))


def test_t032_user_message_lists_the_shop_cameras():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    msg = director.user_message(script, tl, "draft", ["3d", "motion"], KITS)
    assert "- shop: 3D set (engine 3d, location shop; cameras ['wide', 'pov', 'closeup', 'tracking', 'pushin'] " \
           "only (never ['low', 'overhead']))" in msg
    assert "- office: 3D set (engine 3d, location office)" in msg
    assert "NO `overhead` and NO `low`" in director.system_prompt()


# ---------------------------------------------------------------- T-036: kit-valid props, short card text, topic

def _readme_ids(kit):
    text = (ROOT / "kits" / kit / "README.md").read_text()
    return set(re.findall(r"[a-z_]+", text))


@pytest.mark.parametrize("kit", ["office", "shop"])
def test_t036_kit_props_are_exactly_the_kit_readme_ids(kit):
    ids = director.KIT_PROPS[kit]
    assert len(ids) == len(set(ids))
    assert set(ids) <= _readme_ids(kit)
    want = {"office": "figure monitor phone mug bottle lamp notebook keyboard books plant cabinet whiteboard "
                      "partition panel",
            "shop": "shopkeeper customer figure qr phone shelves jars kettle glasses lights sign menu bench"}[kit]
    assert list(ids) == want.split()


def bad_props(shots):
    out = []
    for s in shots:
        if s["engine"] != "3d":
            continue
        for key in ("props_on", "props_off"):
            out += [(s["id"], s["location"], p) for p in (s["kit_params"].get(key) or [])
                    if not director.prop_ok(s["location"], p)]
    return out


def bad_cards(shots, script):
    out = []
    for s in shots:
        if s["engine"] != "motion":
            continue
        st = ((s["kit_params"] or {}).get("screen_text") or "").strip()
        words = re.sub(r"\*", "", st).split()
        if director.motion_layout(s) == "steps":
            ok = len([p for p in director.FLOW_SEP.split(st) if p.strip()]) >= 2
        else:
            ok = 0 < len(words) <= 6
        if not ok or len(st) > 60 or st == s["subject"] or (len(s["subject"]) > 20 and s["subject"] in st):
            out.append((s["id"], st))
    return out


def test_t036_check_plan_rejects_unknown_props_per_kit():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    engines = ["3d", "motion"]

    def plan_with(loc, **kp):
        plan = model_plan(script)
        s = next(x for x in plan["shots"] if x["engine"] == "3d")
        s["location"] = loc
        s["kit_params"].update(kp)
        return plan

    assert director.check_plan(plan_with("shop", props_on=["phone", "qr"]), script, engines, KITS) == []
    assert director.check_plan(plan_with("office", props_on=["laptop", "mug"]), script, engines, KITS) == []  # alias
    for loc, kp, needle in [("office", {"props_on": ["wallet"]}, "props_on"),
                            ("office", {"props_off": ["qr"]}, "props_off"),
                            ("shop", {"props_on": ["monitor"]}, "props_on"),
                            ("shop", {"props_on": ["phone", "shop_counter", "qr_standee"]}, "shop_counter"),
                            ("office", {"props_on": ["street_lamp"]}, "street_lamp")]:
        probs = director.check_plan(plan_with(loc, **kp), script, engines, KITS)
        assert any(needle in p and f"props of the {loc} kit" in p for p in probs), (loc, kp, probs)


def test_t036_unknown_prop_from_the_model_gets_one_retry_with_the_ids():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    bad = model_plan(script)
    next(x for x in bad["shots"] if x["engine"] == "3d")["kit_params"]["props_on"] = ["phone_2", "sofa"]
    client = FakeClient(resp(bad), resp(model_plan(script)))
    out = direct_film(script, tl, "draft", KITS, client=client)
    assert_good(out, script, tl) and not bad_props(out["shots"])
    assert "phone_2" in client.calls[1][1]["messages"][0]["content"]       # the retry names the bad id
    assert "figure, monitor, phone" in client.calls[1][1]["messages"][0]["content"]  # and the allowed ones


def test_t036_user_message_and_prompt_list_the_prop_ids():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    msg = director.user_message(script, tl, "draft", ["3d", "motion"], KITS)
    for kit in ("office", "shop"):
        assert ", ".join(director.KIT_PROPS[kit]) in msg
    prompt = director.system_prompt()
    for pid in director.KIT_PROPS["office"] + director.KIT_PROPS["shop"]:
        assert pid in prompt
    assert "screen_text" in prompt and "6 words" in prompt


@pytest.mark.parametrize("kits", [["office", "shop", "motion"], ["office", "motion"], ["shop", "motion"],
                                  ["shop"], ["office", "shop"]])
def test_t036_fixture_stub_only_kit_valid_props(kits, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = fixture_script(), fixture_timeline()
    out = direct_film(script, tl, "draft", kits)
    assert_good(out, script, tl)
    assert bad_props(out["shots"]) == []
    assert any(s["kit_params"]["props_on"] for s in out["shots"] if s["engine"] == "3d")   # props kept, not wiped
    assert bad_cards(out["shots"], script) == []


@pytest.mark.parametrize("kits", [["office", "shop", "motion"], ["office", "motion"], ["shop", "motion"],
                                  ["motion"], ["shop"]])
@pytest.mark.parametrize("tier", ["draft", "hero"])
def test_t036_fuzz_stub_samples_and_random_scripts(kits, tier, monkeypatch):
    """Sample timelines + 100 random scripts: kit-valid props, short card text, headlines <= 40 chars."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    cases = list(SAMPLES.values()) + RANDOM_SCRIPTS
    films = 0
    for script, tl in cases:
        try:
            out = direct_film(script, tl, tier, kits, end_card=films % 2 == 0)
        except DirectorError as e:
            assert "at least 7.5 s" in str(e) or "hard maximum is 65 s" in str(e), str(e)
            continue
        assert_good(out, script, tl, end_card=films % 2 == 0)
        assert bad_props(out["shots"]) == [], bad_props(out["shots"])
        assert bad_cards(out["shots"], script) == [], bad_cards(out["shots"], script)
        assert all(len(s["headline"] or "") <= 40 for s in out["shots"])
        films += 1
    assert films >= 40


def test_t036_fix_cards_shortens_missing_and_long_card_text():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    script["lines"][1]["text"] = "Your money sits in limbo for days. Nobody tells you."
    sentence = "a very long description of the whole scene with the phone and the counter and the bank"

    def card(layout, line_id, **kp):
        return {"id": 1, "line_id": line_id, "engine": "motion", "location": "free", "camera": "pushin",
                "start": 0, "seconds": 3, "subject": sentence, "prompt": f"layout: {layout}; brief",
                "kit_params": ({"time_of_day": None, "props_on": None, "props_off": None, "screen_text": None,
                                "notes": "n", **kp} if kp or layout == "x" else None),
                "ref_image": None, "headline": None}

    shots = [card("kinetic", 2), card("kinetic", 2, screen_text=sentence), card("kinetic", 2, screen_text="Pending..."),
             card("countup", 2, screen_text="you lose 470 crore every single year on this"),
             card("steps", 2, screen_text="App -> NPCI -> Bank -> Shop"),
             card("kinetic", 2, screen_text="one two three four five six seven")]
    shots[0]["prompt"] = 'layout: kinetic; show "Has this happened to you?"'
    director.fix_cards(shots, script)
    texts = [s["kit_params"]["screen_text"] for s in shots]
    assert texts[0] == "Has this happened to you?"                 # short quoted phrase from the prompt
    assert texts[1] == "Your money sits in limbo for"              # first words of the voice line, never the subject
    assert texts[2] == "Pending..."                                # short text kept
    assert texts[3] == "470 crore"                                 # countup keeps the number
    assert texts[4] == "App -> NPCI -> Bank -> Shop"               # steps untouched
    assert texts[5] == "Your money sits in limbo for"
    assert all(sentence not in t for t in texts)
    assert shots[1]["kit_params"]["notes"] == "n" and shots[0]["kit_params"]["props_on"] is None


def test_t036_card_helpers():
    assert director.first_words("Has that happened to you? Tell me.") == "Has that happened to you?"
    assert director.first_words("It debits you first, then NPCI tells the bank") == "It debits you first, then NPCI"
    assert director.first_words("x" * 90) == "x" * 60              # one very long word: cut inside it, never ""
    assert director.short_card_text("", "", "") == "..."
    assert director._end_text("Not lost. Just waiting to be matched.") == "Just waiting to be matched."
    assert director._end_text("Not lost.") == "Not lost."
    assert len(director._end_text("one two three four five six seven eight nine")) <= 60


def test_t036_end_card_has_short_text_not_the_subject_sentence():
    script, tl = SAMPLES["fixture-upi"]
    script = dict(script, punchline_card="Not lost. Just waiting to be matched.")
    out = director.finalize(model_plan(script), script, tl, "draft", ["3d", "motion"], KITS, end_card=True)
    end = out["shots"][-1]
    assert end["kit_params"]["screen_text"] == "Just waiting to be matched."
    assert len(end["kit_params"]["screen_text"].split()) <= 6


def test_t036_fuzz_model_plans_with_long_or_missing_card_text_come_out_short():
    rng = random.Random(36)
    films = 0
    for script, tl in RANDOM_SCRIPTS + list(SAMPLES.values()):
        plan = model_plan(script)
        for s in plan["shots"]:
            if s["engine"] == "motion":
                s["subject"] = "a whole sentence that the card must never print in full " + str(rng.random())
                s["kit_params"] = rng.choice([
                    None, {"time_of_day": None, "props_on": None, "props_off": None,
                           "screen_text": " ".join(["word"] * rng.randint(7, 12)), "notes": None}])
        try:
            out = director.finalize(plan, script, tl, "draft", ["3d", "motion"], KITS)
        except (director.SchemaValidationError, DirectorError) as e:
            assert "props" not in str(e) and "screen_text" not in str(e), str(e)   # only timing/variety faults
            continue
        assert bad_cards(out["shots"], script) == []
        films += 1
    assert films >= 40


def test_t036_stub_reflects_the_topic():
    def script_for(title, texts):
        script, tl = make_script([3.4, 3.6, 3.2, 3.8, 3.5, 3.9], title=title)
        for ln, t in zip(script["lines"], texts):
            ln["text"] = t
            ln["headline"] = None
        script["lines"][2]["scene_break"] = True
        return script, tl

    a = script_for("Why chai costs more", ["Your chai got pricier overnight.", "The milk price doubled this year.",
                                           "Scan the QR at the stall and pay 20 rupees.", "The kettle runs all day.",
                                           "Sugar costs 5 percent more.", "What did your chai cost?"])
    b = script_for("How phone batteries die", ["Your phone dies at 20 percent.", "The battery is chemistry.",
                                               "Charge it at night on the desk.", "Heat kills batteries fast.",
                                               "Keep it between 20 and 80 percent.", "How old is your battery?"])
    outs = []
    for script, tl in (a, b):
        plan = stub_plan(script, ["3d", "motion"], KITS)
        assert plan["shots"][0]["headline"] == script["title"]
        for s in plan["shots"]:
            assert len(s["headline"] or "") <= 40
        outs.append(plan)
    heads = lambda p: [s["headline"] for s in p["shots"]]
    assert heads(outs[0]) != heads(outs[1])
    props = lambda p: [tuple((s["kit_params"] or {}).get("props_on") or ()) for s in p["shots"] if s["engine"] == "3d"]
    assert props(outs[0]) != props(outs[1])
    texts = lambda p: [(s["kit_params"] or {}).get("screen_text") for s in p["shots"]]
    assert texts(outs[0]) != texts(outs[1])
    assert any(t and "20" in t for t in texts(outs[0]))             # the number from the line shows on screen
    for p in outs:
        assert bad_props([dict(s, id=i) for i, s in enumerate(p["shots"])]) == []


# ---------------------------------------------------------------- T-037: kit capabilities

IMPOSSIBLE_LINES = ["Your phone lies face down on the desk.", "The screen goes dark and the phone is off.",
                    "Ramu lifts the shutter every morning.", "A crowd waits at the door in the rain.",
                    "The phone sits with a black screen.", "It buzzes while you sleep."]


def mentions_impossible(shots):
    return [(s["id"], s["location"], director.capability_violations(s)) for s in shots
            if director.capability_violations(s)]


def wide_hero(shots):
    return [(s["id"], s["location"]) for s in shots if s["engine"] == "3d" and s["camera"] == "wide"
            and director.KIT_CAPABILITIES[s["location"]]["hero"] in ((s["kit_params"] or {}).get("props_on") or [])]


def impossible_scripts(n=40, seed=37):
    """Random scripts where a third of the lines talk about what no kit can show."""
    rng = random.Random(seed)
    out = []
    for script, tl in random_scripts(n, seed):
        for ln in script["lines"]:
            if rng.random() < 0.35:
                ln["text"] = rng.choice(IMPOSSIBLE_LINES) + " " + ln["text"]
        out.append((script, tl))
    return out


def test_t037_table_matches_the_kit_readmes():
    caps = director.KIT_CAPABILITIES
    for kit in ("office", "shop"):
        assert tuple(caps[kit]["props"]) == director.KIT_PROPS[kit]                     # exactly the README ids
        assert set(caps[kit]["screen_text_on"]) <= set(caps[kit]["props"])
        assert caps[kit]["hero"] in caps[kit]["props"] and set(caps[kit]["hero_big_on"]) <= set(director.supported_cameras(kit))
        assert "face down" in " ".join(caps[kit]["cannot"]) and "dark" in " ".join(caps[kit]["cannot"])
    assert caps["office"]["screen_text_on"] == ("monitor", "phone") and caps["shop"]["screen_text_on"] == ("phone",)
    assert "shutter" in " ".join(caps["shop"]["cannot"]) and "shutter" in " ".join(caps["office"]["cannot"])
    assert caps["office"]["time_of_day"] == ("night", "dusk", "golden_hour", "day")
    assert "seated" in caps["office"]["people"] and "SHOPKEEPER" in caps["shop"]["people"]
    shop = director.kit_capability_text("shop")
    assert "wide, pov, closeup, tracking, pushin (NO low, overhead)" in shop
    assert "screen_text" in director.kit_capability_text("office") and "monitor, phone" in director.kit_capability_text("office")
    assert "TEXT only" in director.kit_capability_text("motion")


def test_t037_director_prompt_and_message_carry_the_hard_limits():
    prompt = director.system_prompt()
    assert "Kit limits are hard limits" in prompt and "may only ask for what its kit can show" in prompt
    assert "motion` card or pick the nearest visible prop" in prompt
    for kit in director.KIT_CAPABILITIES:
        assert director.kit_capability_text(kit) in prompt
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    assert "Hard limits: a shot may only ask for what its kit can show" in director.user_message(
        script, tl, "draft", ["3d", "motion"], KITS)


@pytest.mark.parametrize("text", ["A phone lying face down with dark screen on a desk", "phone face-down on the counter",
                                  "the shopkeeper lifting the shutter", "Shopkeeper opening shutter repeatedly",
                                  "a crowd in the rain", "the phone screen is black", "a dark-screen phone", "a door swings open"])
def test_t037_check_plan_rejects_what_the_kit_cannot_show(text):
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    for field in ("subject", "prompt", "notes"):
        plan = model_plan(script)
        s = next(x for x in plan["shots"] if x["engine"] == "3d")
        if field == "notes":
            s["kit_params"]["notes"] = text
        else:
            s[field] = text
        probs = check_plan(plan, script, ["3d", "motion"], KITS)
        assert any("cannot show" in p and "motion card or the nearest visible prop" in p for p in probs), (field, probs)
    plan = model_plan(script)                                 # motion cards may use the words (they are text)
    next(x for x in plan["shots"] if x["engine"] == "motion")["subject"] = text
    assert not any("cannot show" in p for p in check_plan(plan, script, ["3d", "motion"], KITS))
    assert director.capability_violations({"engine": "3d", "subject": "an upright lit phone on the desk"}) == []


def test_t037_impossible_subject_from_the_model_gets_one_retry_naming_it():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    bad = model_plan(script)
    next(x for x in bad["shots"] if x["engine"] == "3d")["subject"] = "a phone face down, screen dark"
    client = FakeClient(resp(bad), resp(model_plan(script)))
    out = direct_film(script, tl, "draft", KITS, client=client)
    assert_good(out, script, tl) and not mentions_impossible(out["shots"])
    assert "cannot show a face-down or dark-screen phone" in client.calls[1][1]["messages"][0]["content"]


@pytest.mark.parametrize("name", sorted(SAMPLES))
@pytest.mark.parametrize("kits", [KITS, ["office", "motion"], ["shop", "motion"], ["office", "shop"]])
def test_t037_four_samples_stub_never_asks_for_the_impossible(name, kits, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    script, tl = SAMPLES[name]
    out = direct_film(script, tl, "draft", kits)
    assert_good(out, script, tl)
    assert mentions_impossible(out["shots"]) == [] and wide_hero(out["shots"]) == []


@pytest.mark.parametrize("kits", [KITS, ["office", "motion"], ["shop", "motion"], ["office", "shop"], ["shop"]])
def test_t037_fuzz_random_scripts_stub_never_asks_for_the_impossible(kits, monkeypatch):
    """Scripts whose lines talk about a face-down phone, a shutter, a door, rain, a crowd: the stub's 3d shots
    still name only what the kit can show, and no office wide shot asks for the phone."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    films = 0
    for script, tl in impossible_scripts() + RANDOM_SCRIPTS[:30]:
        try:
            out = direct_film(script, tl, "draft", kits)
        except DirectorError as e:
            assert "at least 7.5 s" in str(e) or "hard maximum is 65 s" in str(e), str(e)
            continue
        assert_good(out, script, tl)
        assert mentions_impossible(out["shots"]) == [], mentions_impossible(out["shots"])
        assert wide_hero(out["shots"]) == [], wide_hero(out["shots"])
        films += 1
    assert films >= 30


def test_t037_fuzz_model_plans_with_wide_phone_shots_are_fixed_in_code():
    rng = random.Random(371)
    films = 0
    for script, tl in RANDOM_SCRIPTS + list(SAMPLES.values()):
        plan = model_plan(script)
        for s in plan["shots"]:
            if s["engine"] == "3d":
                s["camera"] = rng.choice(["wide", "wide", "pov", "closeup"])
                s["location"] = rng.choice(["office", "shop"])
                s["kit_params"]["props_on"] = rng.choice([["phone"], ["phone", "lamp"], ["qr"], None])
        try:
            out = director.finalize(plan, script, tl, "draft", ["3d", "motion"], KITS)
        except (director.SchemaValidationError, DirectorError):
            continue
        assert wide_hero(out["shots"]) == [], wide_hero(out["shots"])
        films += 1
    assert films >= 20


def test_t037_wide_office_phone_gets_a_camera_that_frames_it_else_drops_the_prop():
    def shot(i, cam, props, loc="office"):
        return {"id": i, "engine": "3d", "location": loc, "camera": cam,
                "kit_params": {"props_on": props, "props_off": None, "time_of_day": None, "screen_text": None, "notes": None}}
    shots = [shot(1, "wide", ["phone", "lamp"]), shot(2, "closeup", ["mug"]), shot(3, "wide", ["phone"]),
             shot(4, "wide", ["phone"], "shop"), shot(5, "wide", ["lamp"])]
    director.fix_hero_cameras(shots)
    assert shots[0]["camera"] == "pov" and shots[0]["kit_params"]["props_on"] == ["phone", "lamp"]   # closeup is next door
    assert shots[2]["camera"] == "pov"                                                              # neighbour 2 uses closeup
    assert shots[3]["camera"] == "wide" and shots[3]["kit_params"]["props_on"] == ["phone"]          # shop hero is the QR, not the phone
    assert shots[4]["camera"] == "wide"                                                              # no hero prop asked for
    boxed = [shot(1, "closeup", None), shot(2, "wide", ["phone", "lamp"]), shot(3, "pov", None)]
    director.fix_hero_cameras(boxed)                                                                # both cameras taken: prop dropped
    assert boxed[1]["camera"] == "wide" and boxed[1]["kit_params"]["props_on"] == ["lamp"]
    only = [shot(1, "closeup", None), shot(2, "wide", ["phone"]), shot(3, "pov", None)]
    director.fix_hero_cameras(only)
    assert only[1]["kit_params"]["props_on"] is None


def test_t037_first_words_one_very_long_word():
    assert director.first_words("x" * 90) == "x" * 60
    assert director.first_words("Supercalifragilistic" * 5 + " and more") == ("Supercalifragilistic" * 3)
    assert director.first_words("") == "" and director.first_words("  ") == ""
    assert director.short_card_text("", "y" * 80) == "y" * 60                  # never the "..." placeholder when a word exists


@pytest.mark.parametrize("text,n,want", [
    ("short", 60, "short"),
    ("App -> NPCI -> Bank -> Shop -> Warehouse -> Courier -> Customer -> Home", 40, "App -> NPCI -> Bank -> Shop -> Warehouse"),
    ("Your phone is draining overnight, even while you sleep soundly", 40, "Your phone is draining overnight"),
    ("one two three four five six seven eight nine ten", 24, "one two three four five"),
    ("antidisestablishmentarianism", 10, "antidisest"),
])
def test_t037_cut_text_clause_then_word_boundary(text, n, want):
    got = director.cut_text(text, n)
    assert got == want and len(got) <= n


def test_t037_card_text_is_cut_at_a_boundary_not_mid_word():
    script, _ = make_script([3.0, 3.0, 3.0])
    long_steps = "Your phone -> The app server -> A push relay -> The carrier network -> Your lock screen"
    card = {"id": 1, "line_id": 1, "engine": "motion", "location": "free", "camera": "wide", "subject": "flow",
            "prompt": "layout: steps; flow", "headline": None,
            "kit_params": {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": long_steps, "notes": None}}
    director.fix_cards([card], script)
    st = card["kit_params"]["screen_text"]
    assert len(st) <= 60 and long_steps.startswith(st) and len(director.FLOW_SEP.split(st)) >= 2
    assert not st.endswith((" ", "-", ">"))
    # a cut that would leave ONE node falls back to the plain short card
    one = dict(card, kit_params=dict(card["kit_params"], screen_text="Supercalifragilistic " * 4 + "-> B"))
    director.fix_cards([one], script)
    assert len(one["kit_params"]["screen_text"].split()) <= 6
    # stub numbers / flows / headlines / subjects never end mid-word
    plan = stub_plan(*(lambda s: (s[0], ["3d", "motion"], KITS))(
        make_script([3.4, 3.6, 3.2, 3.8, 3.5, 3.9])))
    for s in plan["shots"]:
        assert len(s["subject"]) <= 120 and len(s["headline"] or "") <= 40


@pytest.mark.parametrize("text", ["time_of_day day: the screen is dark, brighten it", "brighten the dark screen",
                                  "the phone is off the charger", "pan -5: the monitor screen is dim", "a dark room, the phone glows",
                                  "off screen voice"])
def test_t037_impossible_patterns_do_not_over_match_brightness_or_charger_talk(text):
    assert director.impossible_request(text) == []
    assert director.capability_violations({"engine": "3d", "subject": text}) == []


def test_t037_capability_text_says_the_phone_is_tiny_at_the_start_of_a_pushin():
    office = director.kit_capability_text("office")
    assert "in pushin it is tiny at the start and large only at the END" in office
    assert "never wide or overhead or low or tracking or pushin" in office
    assert "never wide or tracking" in director.kit_capability_text("shop") and "deliberate reveal" in director.kit_capability_text("shop")
    assert "not `pushin`" in director.system_prompt()


def test_t037_office_pushin_on_the_phone_becomes_closeup_or_pov():
    def shot(i, cam, props, subject="a phone on a desk", loc="office"):
        return {"id": i, "engine": "3d", "location": loc, "camera": cam, "subject": subject,
                "kit_params": {"props_on": props, "props_off": None, "time_of_day": None, "screen_text": None, "notes": None}}
    shots = [shot(1, "pushin", ["phone"]), shot(2, "closeup", None), shot(3, "pushin", None, "the phone showing 82 %"),
             shot(4, "pushin", None, "a person at a desk"), shot(5, "pushin", ["qr"], "the QR", "shop"),
             shot(6, "pushin", ["phone"], "phone", "shop"), shot(7, "tracking", None)]
    director.fix_hero_cameras(shots)
    assert shots[0]["camera"] == "pov"                      # props_on phone, closeup is next door
    assert shots[2]["camera"] == "pov"                      # subject names the phone, closeup is next door
    assert shots[3]["camera"] == "pushin"                   # the subject is not the phone
    assert shots[4]["camera"] == "pushin" and shots[5]["camera"] == "pushin"   # shop pushin is the QR reveal
    both = [shot(1, "closeup", None), shot(2, "pushin", ["phone"]), shot(3, "pov", None)]
    director.fix_hero_cameras(both)
    assert both[1]["camera"] == "pushin" and both[1]["kit_params"]["props_on"] == ["phone"]   # nothing free: left alone


def test_t037_model_plan_with_an_office_pushin_on_the_phone_is_rewritten():
    script, tl = make_script([3.5, 4.0, 3.2, 3.8, 4.1])
    plan = model_plan(script)
    for x in plan["shots"]:
        if x["engine"] == "3d":
            x.update(location="office", camera="pushin", subject="a phone on the desk showing 82 %")
    plan["shots"][2].update(location="shop", camera="wide")        # keeps the plan in two places
    plan["shots"][4].update(location="shop", camera="pov")
    out = director.finalize(plan, script, tl, "draft", ["3d", "motion"], KITS)
    assert [s["camera"] for s in out["shots"] if s["location"] == "office" and s["engine"] == "3d"] != []
    assert not [s for s in out["shots"] if s["location"] == "office" and s["engine"] == "3d" and s["camera"] == "pushin"]


def test_t044_meta_carries_attempts_and_first_error(caplog):
    script, tl = SAMPLES["charging-60s"]
    bad = model_plan(script)
    bad["shots"][0].update(location="street")
    client, meta = FakeClient(resp(bad), resp(model_plan(script))), {}
    with caplog.at_level("WARNING", logger="studio.agents.director"):
        direct_film(script, tl, client=client, meta=meta)
    assert meta["attempts"] == 2 and "3d shots need a real kit" in meta["first_error"]
    assert any("attempt 1 rejected" in r.getMessage() for r in caplog.records)
    meta2 = {}
    direct_film(script, tl, client=FakeClient(), meta=meta2)   # cache hit: no call
    assert meta2["cached"] is True and meta2["attempts"] == 0 and meta2["first_error"] is None
    meta3 = {}
    direct_film(*SAMPLES["fixture-upi"], client=FakeClient(resp(model_plan(SAMPLES["fixture-upi"][0]))), meta=meta3)
    assert meta3["attempts"] == 1 and meta3["first_error"] is None


# ---------------------------------------------------------------- T-061: the set must match the line

def manali_script():
    """jobs/2159fb49e4fa in short: a film set in the snow, with one chai line and no paying."""
    rows = [("meme", "Manali snow: free confetti, zero cleanup.", "Free *confetti*"),
            ("sting", "Then my fingers go numb inside wet gloves. Same with you?", "Fingers *numb*"),
            ("open_loop", "But the best part of this snowfall is still coming.", "Best part *ahead*"),
            ("explain", "Fat flakes land on my sleeve and stay for a second.", "Flakes on my *sleeve*"),
            ("gag", "My nose is now redder than the tomato soup.", "Nose gone *red*"),
            ("explain", "Pine trees wear white caps and the whole valley goes quiet.", "Valley gone *quiet*"),
            ("open_loop_2", "And then comes the thing I will take home.", "What I take *home*"),
            ("payoff", "Hot chai in cold hands. Nothing has ever tasted this good.", "Chai in cold *hands*"),
            ("cta", "Snowball fight, hot chai, or blanket? Comment below.", "Your snow *plan*")]
    script = {"title": "Snowfall in Manali", "language": "en", "genre": "cinematic-story", "target_seconds": 35,
              "lines": [{"id": i, "text": t, "beat": b, "scene_break": i in (3, 7), "headline": h}
                        for i, (b, t, h) in enumerate(rows, start=1)],
              "punchline_card": "Cold hands, warm chai, zero regrets."}
    t, tl = 0.0, []
    for ln in script["lines"]:
        t += 0.3
        tl.append({"line_id": ln["id"], "start": round(t, 2), "end": round(t + 3.2, 2)})
        t += 3.2
    return script, tl


def test_t061_topic_helpers():
    script, _ = manali_script()
    upi = fixture_script()
    assert director.film_elsewhere(script) and not director.film_elsewhere(upi)
    assert director.unrelated_place("shop", "Manali snowfall is just the sky shedding glitter.", upi)   # the line itself
    assert director.unrelated_place("office", script["lines"][1]["text"], script)                    # the film's place
    assert not director.unrelated_place("shop", script["lines"][7]["text"], script)                  # hot chai
    assert director.unrelated_place("shop", "Then the clouds part, and something quiet settles in my chest.", script)
    assert not director.unrelated_place("shop", "Until it says payment pending and the shopkeeper stares.", upi)
    assert not director.unrelated_place("office", "The last 20 percent crawls.", upi)   # neutral line: the Director's call
    assert director.gated_props_allowed("shop", "Scan the QR and pay 20 rupees.", script)
    assert not director.gated_props_allowed("shop", script["lines"][7]["text"], script)
    assert not director.gated_props_allowed("office", "My boss wants the report by 9.", script)
    assert director.gated_props_allowed("office", "Then a message lands.", script)
    assert all(director.gated_props_allowed(k, ln["text"], upi) for k in ("shop", "office") for ln in upi["lines"])


def test_t061_snow_film_never_shows_the_stall_qr_or_the_office_phone():
    """The evidence film: a model plan that alternates shop / office / cards under lines about snow."""
    script, tl = manali_script()
    client = FakeClient(resp(model_plan(script)))
    meta = {}
    out = direct_film(script, tl, "draft", KITS, end_card=True, client=client, meta=meta)
    assert meta["attempts"] == 1               # repaired in code, no second model call
    validate("shots", out)
    by_line = {}
    for s in out["shots"]:
        by_line.setdefault(s["line_id"], []).append(s)
    for s in out["shots"]:
        kp = s.get("kit_params") or {}
        if s["engine"] == "3d":
            assert s["location"] == "shop" and s["line_id"] in (8, 9), s      # only the chai lines keep a set
            assert "qr" not in (kp.get("props_on") or []) and "phone" not in (kp.get("props_on") or [])
            assert {"qr", "phone", "customer"} <= set(kp["props_off"])
            assert s["camera"] in ("wide", "tracking") and kp["screen_text"] is None
        else:
            assert s["location"] == "free" and kp["screen_text"]
    assert not any(s["location"] == "office" for s in out["shots"])
    assert [s["camera"] for s in by_line[9] if s["engine"] == "3d"] == ["tracking"]   # the moving counter shot, not a still wide
    card = by_line[1][0]                       # the hook: a card with the line's headline, not a chai stall
    assert card["engine"] == "motion" and card["kit_params"]["screen_text"] == "Free *confetti*"
    assert card["headline"] is None            # the card already says it (film rule 9)
    msg = client.calls[0][1]["messages"][0]["content"]
    assert "set in a place NO kit has" in msg and "line 8: shop" in msg


def test_t061_set_violations_reports_without_touching_the_plan():
    script, _ = manali_script()
    plan = model_plan(script)
    before = copy.deepcopy(plan)
    notes = director.set_violations(plan, script)
    assert plan == before and any("contradicts the line" in n for n in notes)
    assert director.set_violations(model_plan(fixture_script()), fixture_script()) == []


def test_t061_payment_film_keeps_the_qr_the_phone_and_both_sets():
    """Explainer path unchanged: the UPI fixture film is planned exactly as before."""
    script, tl = fixture_script(), fixture_timeline()
    plan = model_plan(script, two_for_long={ln["line_id"] for ln in tl if ln["end"] - ln["start"] > 5})
    before = copy.deepcopy(plan)
    assert director.fit_sets(plan, script) == [] and plan == before
    assert "NO kit has" not in director.user_message(script, tl, "draft", ["3d", "motion"], KITS)
    stub = stub_plan(script, ["3d", "motion"], KITS)
    assert director.fit_sets(copy.deepcopy(stub), script) == []
    assert {s["location"] for s in stub["shots"] if s["engine"] == "3d"} == {"office", "shop"}


def test_t061_chai_moment_keeps_the_stall_but_hides_the_qr():
    """jobs/d11deeac3bbc: a chai film belongs at the stall, without the QR standee or the payment phone."""
    script, tl = manali_script()
    script["title"] = "My Evening Chai"
    for ln, text in zip(script["lines"], ["Chai is a hug in a glass.", "One sip and my tongue burns. Same with you?",
                                          "The kettle hisses on the stove.", "Ginger hits first, then the milk.",
                                          "The shopkeeper pours from a great height.", "Steam fogs my glasses, chai in hand.",
                                          "One more cup of tea, obviously.", "Sweet chai, strong and hot.",
                                          "Cutting chai, ginger tea or masala chai? Comment below."]):
        ln.update(text=text, scene_break=False)
    plan = {"film": {}, "shots": [
        {"id": i, "line_id": ln["id"], "engine": "3d", "location": "shop", "start": 0, "seconds": 3,
         "camera": ["closeup", "wide", "pushin", "tracking", "pov"][i % 5], "subject": "the kettle and the shopkeeper",
         "prompt": "notes", "ref_image": None, "headline": None,
         "kit_params": {"time_of_day": "night", "props_on": ["kettle", "qr"], "props_off": None,
                        "screen_text": "Paid Rs 20", "notes": None}} for i, ln in enumerate(script["lines"])]}
    assert not director.film_elsewhere(script)
    director.fit_sets(plan, script, ["3d", "motion"])
    for s in plan["shots"]:
        if s["engine"] != "3d":
            continue                           # no free camera left between two neighbours: a card
        kp = s["kit_params"]
        assert s["camera"] in ("wide", "tracking")
        assert kp["props_on"] == ["kettle"] and {"qr", "phone"} <= set(kp["props_off"]) and kp["screen_text"] is None
    assert sum(s["engine"] == "3d" for s in plan["shots"]) >= 5
    assert check_plan(plan, script, ["3d", "motion"], ["shop", "motion"]) == []


def test_t061_cards_in_a_row_pass_the_variety_check_only_when_no_set_fits():
    script, _ = manali_script()
    cards = {"film": {}, "shots": [
        {"id": i, "line_id": ln["id"], "engine": "motion", "location": "free", "camera": "wide", "start": 0,
         "seconds": 3, "subject": "card", "prompt": "layout: kinetic", "ref_image": None, "headline": None,
         "kit_params": {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": "Snow day",
                        "notes": None}} for i, ln in enumerate(script["lines"], start=1)]}
    assert check_plan(cards, script, ["3d", "motion"], KITS) == []            # scene breaks on lines 3 and 7
    upi, _ = make_script([3.0] * 9)                                           # a desk film: sets do fit
    cards["shots"] = cards["shots"][:9]
    assert any("scene_break" in p for p in check_plan(cards, upi, ["3d", "motion"], KITS))


def test_t061_prompts_carry_the_set_rules():
    from studio.agents import critic
    d = director.system_prompt()
    assert "never an unrelated place" in d and "ONLY when the line is about paying" in d
    c = critic.system_prompt()
    assert "A place that contradicts the line is the wrong subject" in c and "`hide qr`" in c


# ---------------------------------------------------------------- T-061 step 3: the world kit and the film's place

WORLD_KITS = ["office", "shop", "world", "motion"]
TWELVE = [  # prompt, the place a viewer would expect
    ("my snow trip to manali", "mountain_snow"),
    ("a beach day with friends", "park_day"),
    ("my overnight train journey", "travel"),
    ("a rainy evening at home", "home_room"),
    ("my morning jog", "park_day"),
    ("stuck in a traffic jam", "city_street"),
    ("why does it rain", "sky_weather"),
    ("how does a UPI payment work", "office/shop"),
    ("my office deadline", "office/shop"),
    ("the chai stall near my college", "office/shop"),
    ("why does my phone battery drain so fast", "office/shop"),
    ("my exam results day", "home_room"),
]


def prompt_script(prompt):
    """What the stub Writer cannot give: a 9-line script for any prompt. The title is the prompt; the lines are
    neutral, with one number line and one chai line, so the place has to come from the prompt itself."""
    from studio.agents.writer import prompt_intent
    script, tl = make_script([3.0, 3.4, 2.8, 3.6, 3.1, 3.3, 2.9, 3.5, 3.0], title=prompt.capitalize())
    texts = ["This is better than free confetti.", "Then comes the small price. Same with you?",
             "But the best part is still coming.", "It takes about 20 minutes to sink in.",
             "Somebody always brings hot chai.", "Everything slows down for a second.",
             "And then comes the thing I take home.", "Nothing has ever felt this good.",
             "Stay longer, or go back? Comment below."]
    for ln, t in zip(script["lines"], texts):
        ln.update(text=t, headline=None)
    script["genre"] = "cinematic-story" if prompt_intent(prompt) == "moment" else "3d-explainer"
    return script, tl


def test_t061_twelve_prompts_get_a_sensible_place_and_no_off_place_shot(monkeypatch, capsys):
    monkeypatch.setenv("STUB_AGENTS", "1")
    rows = []
    for prompt, want in TWELVE:
        script, tl = prompt_script(prompt)
        meta = {}
        out = direct_film(script, tl, "draft", WORLD_KITS, end_card=True, meta=meta, prompt=prompt)
        validate("shots", out)
        m = meta["match"]
        rows.append((prompt, m["place"], m["shots"], m["in_place_3d"], m["motion_cards"], m["off_place"], m["places_used"]))
        assert m["place"] == want, (prompt, m)
        assert m["off_place"] == 0 and m["off_place_shots"] == [], (prompt, m)
        assert m["in_place_3d"] + m["motion_cards"] == m["shots"] == len(out["shots"]) - 1   # the end card is not counted
        locs = {s["location"] for s in out["shots"] if s["engine"] == "3d"}
        if want in director.WORLD_SCENES:
            assert locs == {"world"} and set(m["places_used"]) == {want}, (prompt, m)
            assert m["motion_cards"] <= director.WORLD_MAX_CARDS and m["share_in_place_3d"] >= 0.6, (prompt, m)
            assert out["shots"][0]["engine"] == "3d"                                    # the hook is the place
            for s in out["shots"]:
                if s["engine"] == "3d":
                    sc = director.WORLD_SCENES[director.shot_scene(s)]
                    assert s["camera"] in sc["cameras"] and s["kit_params"]["notes"].startswith(f"scene: {want}")
                    assert all(p in sc["props"] for p in (s["kit_params"]["props_on"] or []) + (s["kit_params"]["props_off"] or []))
        else:
            assert locs <= {"office", "shop"} and "world" not in m["places_used"], (prompt, m)
    with capsys.disabled():
        print("\nprompt | place | shots | in-place 3d | cards | off-place | places used")
        for r in rows:
            print(" | ".join(str(x) for x in r))


def test_t061_snow_film_with_the_world_kit_is_drawn_on_the_mountain_even_on_chai_lines():
    """The owner's film: a model plan full of chai-stall, office and card shots ends up on mountain_snow."""
    script, tl = manali_script()
    client = FakeClient(resp(model_plan(script)))
    meta = {}
    out = direct_film(script, tl, "draft", WORLD_KITS, end_card=True, client=client, meta=meta,
                      prompt="i am enjoying snowfall in manali")
    assert meta["attempts"] == 1 and meta["place"] == "mountain_snow"
    m = meta["match"]
    assert m["off_place"] == 0 and m["motion_cards"] == 0 and m["places_used"] == {"mountain_snow": 9}
    assert not any(s["location"] in ("shop", "office") for s in out["shots"])
    chai = next(s for s in out["shots"] if s["line_id"] == 8)                 # "Hot chai in cold hands"
    assert chai["location"] == "world" and chai["kit_params"]["notes"] == "scene: mountain_snow; weather: snow"
    assert chai["kit_params"]["props_on"] is None and chai["kit_params"]["screen_text"] is None
    assert all(a["camera"] != b["camera"] for a, b in zip(out["shots"], out["shots"][1:]) if a["engine"] == b["engine"] == "3d")
    assert "overhead" not in {s["camera"] for s in out["shots"] if s["engine"] == "3d"}   # white on white there
    msg = client.calls[0][1]["messages"][0]["content"]
    assert "PLACE: this film is set in the world scene `mountain_snow`" in msg and "- shop:" not in msg
    assert "- world: 3D places" in msg and "No office, no shop" in msg


def test_t061_money_phone_and_office_explainers_are_planned_as_before_with_the_world_kit_on():
    script, tl = fixture_script(), fixture_timeline()
    assert director.film_place(script, "How does a UPI payment travel from your phone to the shop in 2 seconds?",
                               WORLD_KITS) == "office/shop"
    assert director.film_place(script, None, WORLD_KITS) == "office/shop"
    old = director.user_message(script, tl, "draft", ["3d", "motion"], KITS)
    new = director.user_message(script, tl, "draft", ["3d", "motion"], director.place_kits("office/shop", WORLD_KITS),
                                None, "office/shop")
    assert new == old                                   # the request for these films has not changed at all
    plan = model_plan(script, two_for_long={ln["line_id"] for ln in tl if ln["end"] - ln["start"] > 5})
    a = director.finalize(copy.deepcopy(plan), script, tl, "draft", ["3d", "motion"], KITS, True)
    b = director.finalize(copy.deepcopy(plan), script, tl, "draft", ["3d", "motion"], WORLD_KITS, True)
    assert a == b and director.picture_match(b, script, kits=WORLD_KITS)["off_place"] == 0
    bad = copy.deepcopy(plan)                           # a world shot in a payment film is rejected, as any unknown kit
    bad["shots"][0].update(location="world")
    bad["shots"][0]["kit_params"].update(notes="scene: travel", props_on=None)
    with pytest.raises(Exception, match="3d shots need a real kit"):
        director.finalize(bad, script, tl, "draft", ["3d", "motion"], WORLD_KITS, True)


def test_t061_fit_world_shot_never_leaves_what_the_kit_errors_on():
    s = {"id": 1, "engine": "3d", "location": "world", "camera": "pov", "subject": "x",
         "kit_params": {"time_of_day": "noon", "props_on": ["qr", "snowman", "train"], "props_off": ["phone"],
                        "screen_text": "Paid", "notes": "scene: moon_base; weather: hail; mood: sad"}}
    notes = director.fit_world_shot(s)
    kp = s["kit_params"]
    assert kp["notes"] == "scene: mountain_snow" and s["camera"] == "closeup" and notes
    assert kp["props_on"] == ["snowman"] and kp["props_off"] is None and kp["screen_text"] is None and kp["time_of_day"] is None
    sky = {"engine": "3d", "location": "world", "camera": "overhead",
           "kit_params": {"time_of_day": "dusk", "props_on": ["drop"], "props_off": None, "screen_text": None,
                          "notes": "weather: rain; scene: sky_weather"}}
    director.fit_world_shot(sky)
    assert sky["camera"] == "wide" and sky["kit_params"]["notes"] == "scene: sky_weather; weather: rain"
    tv = {"engine": "3d", "location": "world", "camera": "closeup",
          "kit_params": {"time_of_day": None, "props_on": None, "props_off": None, "screen_text": "RESULT: PASS",
                         "notes": "scene: home_room"}}
    assert director.fit_world_shot(tv) == [] and tv["kit_params"]["screen_text"] == "RESULT: PASS"


def test_t061_second_place_only_where_the_line_names_it_and_prompts_list_the_scenes():
    assert director.line_scenes("mountain_snow", "Hot chai in cold hands.") == ["mountain_snow"]
    assert director.line_scenes("mountain_snow", "Then the train pulls into the station.") == ["mountain_snow", "travel"]
    assert director.line_scenes("home_room", "Rain taps on the window.") == ["home_room"]
    d = director.system_prompt()
    assert "First decide the film's PLACE" in d
    for sid, sc in director.WORLD_SCENES.items():
        assert f"`{sid}`. Use for: {sc['when']}" in d
    from studio.agents import critic
    c = critic.system_prompt()
    assert "## World scenes" in c and "hide walker" in c and "`mountain_snow`. Use for:" in c
    assert "world" in critic.kit_limits({"engine": "3d", "location": "world"})


# ---------------------------------------------------------------- space_moon: a Moon film stays on the Moon

@pytest.mark.parametrize("prompt,place", [
    ("a satellite landing on moon", "space_moon"), ("how chandrayaan landed", "space_moon"),
    ("how ISRO puts a satellite in orbit", "space_moon"), ("my GTA 5 star chase", "office/shop"),
    ("phone storage space full", "office/shop"), ("our product launch day", "office/shop"),
    ("black hole kya hai", "space_moon"), ("gaganyaan mission", "space_moon"), ("chand par pani kaise mila", "space_moon"),
    ("SpaceX rocket launch", "space_moon"), ("Planet Fitness membership gym", "park_day"),
    ("Crater lake trek", "mountain_snow"), ("Mars bar vs Snickers price", "office/shop"),
    ("apollo tyres share price", "office/shop"), ("Samsung Galaxy S24 vs iPhone", "office/shop"),
    ("iss baar result kaisa aaya", "home_room"),
])

def test_space_moon_place(prompt, place):
    assert director.film_place(prompt_script(prompt)[0], prompt, WORLD_KITS) == place


def test_space_moon_never_hosts_a_persons_story():
    story = {"title": "x", "genre": "cinematic-story", "lines": [{"id": 1, "text": "kid dreams of becoming an astronaut at home"}]}
    assert director.film_place(story, "kid dreams of becoming an astronaut at home", WORLD_KITS) == "home_room"
    assert director.line_scenes("home_room", "Chandrayaan ne moon pe landing ki") == ["home_room"]


def test_moon_film_beats_its_street_analogies():
    """The film the dashboard made on a street: its analogy lines (parking, scooter) must not pull it off the Moon."""
    script = {"title": "How a Satellite Lands on the Moon", "lines": [
        {"id": 1, "text": "Landing on the moon is parking with no brakes."},
        {"id": 2, "text": "It's a scooter stopping with slippers, except the slippers are rockets."},
        {"id": 3, "text": "The moon has no air, so parachutes catch nothing."}]}
    assert director.film_place(script, "a satellite landing on moon", WORLD_KITS) == "space_moon"
    assert director.line_scenes("space_moon", "It's a scooter stopping on a busy street") == ["space_moon"]


def test_space_moon_shot_is_always_clear_and_renderable():
    s = {"id": 1, "location": "world", "camera": "pov", "engine": "3d",
         "kit_params": {"notes": "scene: space_moon; weather: rain", "props_on": ["lander", "auto"]}}
    director.fit_world_shot(s)
    assert s["kit_params"]["notes"] == "scene: space_moon; weather: clear"
    assert s["kit_params"]["props_on"] == ["lander"] and s["camera"] == "closeup"
    assert director._world_weather("space_moon", "heavy rain tonight", "space_moon") == "clear"

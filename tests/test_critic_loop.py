"""Critic loop (T-016): scene builder, critic, loop. Offline: a fake renderer draws frames from the
shot params, the Claude client is a mock, STUB_AGENTS covers the stub path."""
import base64
import copy
import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents import critic as critic_mod  # noqa: E402
from studio.agents import loop  # noqa: E402
from studio.agents import scene_builder as sb  # noqa: E402
from studio.agents.critic import CriticError, critique  # noqa: E402
from studio.schemas.api import api_schema  # noqa: E402
from studio.schemas.validate import SchemaValidationError, check_verdict, schema, validate  # noqa: E402

PROPS = ("figure", "laptop", "mug", "books", "plant", "lamp", "notebook", "phone")
W, H = 90, 160


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    for k in ("STUB_AGENTS", "CLAUDE_MODEL", "CLAUDE_FALLBACKS", "ANTHROPIC_API_KEY", "SEED_FLAW_SHOT",
              "CRITIC_MAX_RETRIES", "CRITIC_WORKERS"):
        monkeypatch.delenv(k, raising=False)
    # T-034: never reach the real `claude` CLI from these tests; no-client paths behave as before
    # (anthropic_api with no key fails), mock clients are used as given
    monkeypatch.setenv("LLM_PROVIDER", "anthropic_api")
    monkeypatch.setattr(sb, "kit_props", lambda kit: PROPS)   # same props whatever kits exist on disk


def kp(**over):
    d = {"time_of_day": "night", "props_on": None, "props_off": None, "screen_text": None, "notes": None}
    d.update(over)
    return d


def make_spec():
    shots = [
        {"id": 1, "line_id": 1, "engine": "3d", "location": "office", "camera": "wide", "start": 0, "seconds": 3,
         "subject": "a person at a desk at night", "prompt": "builder notes: secret", "kit_params": kp(notes="hidden note"),
         "ref_image": None, "headline": "11:48 PM. Still *awake*."},
        {"id": 2, "line_id": 2, "engine": "motion", "location": "free", "camera": "wide", "start": 3, "seconds": 3,
         "subject": "the 1% battery number", "prompt": "layout: countup", "kit_params": kp(time_of_day=None, screen_text="1%"),
         "ref_image": None, "headline": None},
        {"id": 3, "line_id": 3, "engine": "3d", "location": "shop", "camera": "closeup", "start": 6, "seconds": 3.5,
         "subject": "the phone on the counter", "prompt": "close on the phone", "kit_params": kp(),
         "ref_image": None, "headline": None},
        {"id": 4, "line_id": 4, "engine": "3d", "location": "office", "camera": "low", "start": 9.5, "seconds": 2.5,
         "subject": "the person from floor level", "prompt": "low angle", "kit_params": None,
         "ref_image": None, "headline": None},
    ]
    spec = {"film": {"title": "Test film", "aspect": "9:16", "target_seconds": 15, "tier": "draft"}, "shots": shots}
    validate("shots", spec)
    return spec


SCRIPT = {"lines": [{"id": 1, "text": "It's 11:48 and you're still awake."}, {"id": 2, "text": "Battery: 1 percent."},
                    {"id": 3, "text": "The phone just sits there."}, {"id": 4, "text": "Why does it drain so fast?"}]}

TOD = {"night": 0.25, "dusk": 0.32, "golden_hour": 0.4, "day": 0.5}


def draw(shot, t):
    """Deterministic fake frame: textured background that slides with t (motion), brightness from
    time_of_day, and the figure / phone as a bright box whose size grows with camera_offset.dolly."""
    k = shot.get("kit_params") or {}
    base = TOD.get(k.get("time_of_day") or "night", 0.25)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    a = base + 0.2 * np.sin((xx + yy + 12 * t) / 7.0)
    off = (k.get("camera_offset") or {}).get("dolly") or 0.0
    hidden = set(k.get("props_off") or [])
    if shot["engine"] == "3d":
        subj = "figure" if "person" in shot["subject"] else "phone"
        if subj not in hidden:
            h = 0.3 * (1 + off)
            y0, y1 = 0.6 - h / 2, 0.6 + h / 2
            a[int(y0 * H):int(y1 * H), int(0.3 * W):int(0.7 * W)] = 0.95
    if shot.get("camera") == "pushin":
        a = np.roll(a, int(10 * t), axis=1)
    return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L").convert("RGB")


class FakeRenderer:
    def __init__(self):
        self.calls = []

    def __call__(self, kit, samples, out_dir, tier):
        self.calls.append((Path(kit).name, len(samples)))
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, (shot, t) in enumerate(samples):
            p = out_dir / f"{i:05d}.png"
            draw(shot, t).save(p)
            paths.append(p)
        return paths


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def run(tmp_path, spec=None, **kw):
    events = []
    res = loop.run_critic_loop(spec or make_spec(), SCRIPT, tmp_path / "film1", emit=events.append,
                               renderer=kw.pop("renderer", FakeRenderer()), **kw)
    return res, events


def progress(events, sid=None):
    return [e for e in events if e["status"] == "progress" and (sid is None or e["data"]["shot"]["id"] == sid)]


# ---------------------------------------------------------------- the loop (acceptance)

def test_stub_rejects_once_then_passes_and_retry_changes_the_shot(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")          # seeded flaw defaults to the first 3d shot in stub mode
    res, events = run(tmp_path)
    assert res["seeded_flaw_shot"] == 1
    assert res["rejects"] == 1 and res["retries"] == 1 and res["flagged_shots"] == []
    a1, a2 = res["report"][0]["attempts"]
    assert a1["verdict"]["verdict"] == "reject" and a1["verdict"]["problems"] == ["wrong_subject"]
    assert a1["verdict"]["fix_note"].startswith("show figure")
    assert "figure" in a1["shot"]["kit_params"]["props_off"] and a1["seeded_flaw"]
    assert a1["change"]["param"] == "kit_params.props_off" and a1["change"]["after"] is None
    assert a2["verdict"]["verdict"] == "pass" and a2["shot"]["kit_params"]["props_off"] is None
    # the retry visibly changed the picture
    assert all(sha(x) != sha(y) for x, y in zip(a1["frames"], a2["frames"]))
    # every other shot passed first time
    assert [len(r["attempts"]) for r in res["report"]] == [2, 1, 1, 1]
    # events: running, 5 verdicts, done; the pass on retry carries before/after frames
    assert events[0]["status"] == "running" and events[-1]["status"] == "done"
    assert events[-1]["data"] == {"rejects": 1, "retries": 1, "flagged_shots": [], "shots": 4}
    rej, ok = progress(events, 1)
    assert rej["data"]["verdict"]["verdict"] == "reject" and rej["data"]["verdict"]["before_path"] is None
    assert rej["data"]["seeded_flaw"] and rej["data"]["change"]["param"] == "kit_params.props_off"
    v = ok["data"]["verdict"]
    assert v["verdict"] == "pass" and v["final"] and not v["flagged"]
    assert v["before_path"] == rej["data"]["verdict"]["frame_path"] and Path(v["before_path"]).is_file()
    assert v["frame_url"] == "/jobs/film1/critic/shot_01/a2/mid.png"
    assert v["before_url"] == "/jobs/film1/critic/shot_01/a1/mid.png"
    for e in progress(events):
        validate("verdict", {k: e["data"]["verdict"][k] for k in schema("verdict")["properties"]})
    # outputs on disk; final spec is valid and ships the fixed shot
    final = json.loads((tmp_path / "film1" / "shots_final.json").read_text())
    validate("shots", final)
    assert final == res["shots"] and final["shots"][0]["kit_params"]["props_off"] is None
    assert json.loads((tmp_path / "film1" / "critic" / "report.json").read_text())["rejects"] == 1
    with Image.open(a1["sheet"]) as im:
        assert im.format == "JPEG"


def test_retry_changes_camera_offset_and_frame_hash(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    spec = make_spec()
    spec["shots"][0]["kit_params"]["camera_offset"] = {"dolly": 0.4, "height": None, "pan": None, "fov_delta": None}
    validate("shots", spec)
    res, events = run(tmp_path, spec)
    a1, a2 = res["report"][0]["attempts"]
    assert a1["verdict"]["problems"] == ["text_collision"]
    assert a1["verdict"]["fix_note"].startswith("dolly -0.4")
    assert a1["change"] == {"param": "kit_params.camera_offset.dolly", "before": 0.4, "after": 0.0,
                            "source": "fix_note", "fix_note": a1["verdict"]["fix_note"]}
    assert a2["shot"]["kit_params"]["camera_offset"] == {"dolly": 0.0, "height": None, "pan": None, "fov_delta": None}
    assert a2["verdict"]["verdict"] == "pass"
    assert sha(a1["frames"][1]) != sha(a2["frames"][1])
    assert res["shots"]["shots"][0]["kit_params"]["camera_offset"]["dolly"] == 0.0
    # only ONE parameter differs between the attempts
    assert diff_paths(a1["shot"], a2["shot"]) == ["kit_params.camera_offset.dolly"]


def test_cap_reached_ships_best_attempt_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    seen = []

    def harsh(shot, line, sheet, qc, tier, attempt):
        seen.append((shot["id"], attempt))
        score = {1: 2, 2: 3, 3: 1}[attempt] if shot["id"] == 4 else 5
        if shot["id"] != 4:
            return ({"shot_id": shot["id"], "verdict": "pass", "attempt": attempt, "problems": [], "fix_note": "",
                     "scores": dict.fromkeys(critic_mod.SCORE_KEYS, 5)}, [])
        return ({"shot_id": 4, "verdict": "reject", "attempt": attempt, "problems": ["artifact"],
                 "fix_note": "time_of_day dusk: brighter" if attempt == 1 else "dolly -0.3: further back",
                 "scores": dict.fromkeys(critic_mod.SCORE_KEYS, score)}, [])

    res, events = run(tmp_path, critic=harsh)
    assert [a for s, a in seen if s == 4] == [1, 2, 3]
    r4 = res["report"][3]
    assert r4["flagged"] is True and r4["passed"] is False and r4["best_attempt"] == 2
    assert res["flagged_shots"] == [4] and res["rejects"] == 3 and res["retries"] == 2
    # attempt 2 (best score) is the one shipped: time_of_day changed, offset not yet
    shipped = res["shots"]["shots"][3]
    assert shipped == r4["attempts"][1]["shot"]
    assert shipped["kit_params"]["time_of_day"] == "dusk" and not shipped["kit_params"].get("camera_offset")
    last = progress(events, 4)[-1]["data"]["verdict"]
    assert last["flagged"] is True and last["final"] is True and last["attempt"] == 3
    assert events[-1]["data"]["flagged_shots"] == [4]
    validate("shots", res["shots"])


def test_max_retries_env_and_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("CRITIC_MAX_RETRIES", "1")
    assert loop.max_retries() == 1
    monkeypatch.setenv("CRITIC_MAX_RETRIES", "9")
    assert loop.max_retries() == 2            # verdict.attempt <= 3
    monkeypatch.setenv("CRITIC_MAX_RETRIES", "x")
    assert loop.max_retries() == 2
    monkeypatch.setenv("CRITIC_MAX_RETRIES", "0")
    monkeypatch.setenv("STUB_AGENTS", "1")
    res, _ = run(tmp_path)
    assert res["flagged_shots"] == [1] and res["retries"] == 0
    assert len(res["report"][0]["attempts"]) == 1


def test_stub_without_seed_and_clean_shots_passes_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", "off")
    rend = FakeRenderer()
    res, events = run(tmp_path, renderer=rend)
    assert res["rejects"] == 0 and res["seeded_flaw_shot"] is None
    # one renderer call per kit per round (office + shop on _template or their kits, motion)
    assert len(rend.calls) == len({sb.kit_dir(s) for s in make_spec()["shots"]})
    # 3 frames per shot, + 3 probes for 3d shots with a subject prop
    assert sum(n for _, n in rend.calls) == 3 * 4 + 3 * 3


def test_seed_flaw_env_picks_shot(monkeypatch):
    spec = make_spec()
    assert sb.seed_flaw_shot(spec, stub=False) is None
    assert sb.seed_flaw_shot(spec, stub=True) == 1
    monkeypatch.setenv("SEED_FLAW_SHOT", "4")
    assert sb.seed_flaw_shot(spec, stub=False) == 4
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    assert sb.seed_flaw_shot(spec, stub=True) is None


def test_live_path_seeded_flaw_uses_critic_with_fake_client(tmp_path, monkeypatch):
    """Whole loop on the real-client path (mock client): the model passes everything, but the
    seeded flaw fails numeric QC, so code overrides attempt 1 to reject; the fix restores it."""
    monkeypatch.setenv("SEED_FLAW_SHOT", "1")
    client = EchoPassClient()
    res, events = run(tmp_path, client=client)
    assert res["rejects"] == 1 and res["flagged_shots"] == []
    a1 = res["report"][0]["attempts"][0]
    assert a1["verdict"]["verdict"] == "reject" and "wrong_subject" in a1["verdict"]["problems"]
    assert any("numeric QC" in r for r in a1["reasons"])
    assert len(client.calls) == 5      # 4 shots + 1 retry, one call each


# ---------------------------------------------------------------- scene builder

def diff_paths(a, b, path=""):
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            out += diff_paths(a.get(k), b.get(k), f"{path}.{k}" if path else k)
        return out
    return [] if a == b else [path]


def test_route_and_generated_becomes_motion_card():
    spec = make_spec()
    assert sb.route(spec["shots"][0]) == "3d" and sb.route(spec["shots"][1]) == "motion"
    assert sb.kit_dir(spec["shots"][1]) == sb.MOTION_KIT
    gen = dict(spec["shots"][2], engine="generated", location="street", ref_image="x.png")
    s, flaw = sb.prepare(gen)
    assert flaw is None and s["engine"] == "motion" and s["location"] == "free"
    assert s["prompt"].startswith("layout: kinetic") and s["kit_params"]["screen_text"]
    validate("shots", dict(spec, shots=[spec["shots"][0], spec["shots"][1], s, spec["shots"][3]]))


def test_kit_dir_falls_back_to_template(monkeypatch):
    shot = dict(make_spec()["shots"][0], location="lab")
    assert sb.kit_dir(shot) == sb.TEMPLATE_KIT


def test_real_kit_props_parsed_from_template():
    assert sb._kit_props(str(sb.TEMPLATE_KIT.resolve()))[:1] == ("figure",)
    assert "phone" in sb._kit_props(str(sb.TEMPLATE_KIT.resolve()))


@pytest.mark.parametrize("subject,prop", [
    ("a person at a desk", "figure"), ("the phone screen from the person's eyes", "phone"),
    ("hands and mug from above", "figure"), ("two mugs", "mug"), ("a UPI QR code", None),
])
def test_subject_prop(subject, prop):
    assert sb.subject_prop(dict(make_spec()["shots"][0], subject=subject)) == prop


@pytest.mark.parametrize("note,change", [
    ("dolly -0.4: pull back", {"kind": "offset", "key": "dolly", "delta": -0.4}),
    ("camera_offset.pan = 5: aim right", {"kind": "offset", "key": "pan", "delta": 5.0}),
    ("fov_delta +8: wider", {"kind": "offset", "key": "fov_delta", "delta": 8.0}),
    ("height -0.2 lower", {"kind": "offset", "key": "height", "delta": -0.2}),
    ("time_of_day golden hour: warmer", {"kind": "time_of_day", "value": "golden_hour"}),
    ("show figure: the person is missing", {"kind": "show", "prop": "figure"}),
    ("show the person at the desk", {"kind": "show", "prop": "figure"}),
    ("hide laptop: clutter", {"kind": "hide", "prop": "laptop"}),
    ("camera pushin: add movement", {"kind": "camera", "value": "pushin"}),
    ("Move further back so the head clears the headline", {"kind": "offset", "key": "dolly", "delta": -0.4}),
    ("the desk is too dark", {"kind": "brighter"}),
    ("make it better", None),
])
def test_parse_fix_3d(note, change):
    assert sb.parse_fix(note, make_spec()["shots"][0]) == change


def test_parse_fix_motion():
    m = make_spec()["shots"][1]
    assert sb.parse_fix("layout kinetic: bolder", m) == {"kind": "layout", "value": "kinetic"}
    assert sb.parse_fix("headline off: collides", m) == {"kind": "headline_off"}
    assert sb.parse_fix("dolly -0.4", m) is None


def test_apply_fix_changes_exactly_one_param_and_accumulates_offsets():
    shot = make_spec()["shots"][0]
    s1, c1 = sb.apply_fix(shot, "dolly -0.4: pull back")
    assert diff_paths(shot, s1) == ["kit_params.camera_offset"]   # was absent -> one new key set
    assert s1["kit_params"]["camera_offset"] == {"dolly": -0.4, "height": None, "pan": None, "fov_delta": None}
    s2, c2 = sb.apply_fix(s1, "dolly -0.4: further")
    assert diff_paths(s1, s2) == ["kit_params.camera_offset.dolly"] and c2["after"] == -0.8
    s3, _ = sb.apply_fix(s2, "dolly -5")                            # clamped
    assert s3["kit_params"]["camera_offset"]["dolly"] == sb.OFFSET_LIMITS["dolly"][0]
    s4, c4 = sb.apply_fix(s3, "time_of_day day: brighter")
    assert diff_paths(s3, s4) == ["kit_params.time_of_day"] and c4["source"] == "fix_note"
    assert shot["kit_params"].get("camera_offset") is None          # input untouched


def test_apply_fix_falls_back_to_qc_then_default():
    shot = make_spec()["shots"][0]
    s, c = sb.apply_fix(shot, "make it better", ["empty_or_dark"])
    assert c["source"] == "qc" and c["param"] == "kit_params.time_of_day" and s["kit_params"]["time_of_day"] == "dusk"
    s, c = sb.apply_fix(shot, "show figure", [])                     # figure is not hidden: not applicable
    assert c["source"] == "default" and c["param"] == "kit_params.camera_offset.dolly"
    s, c = sb.apply_fix(shot, "", ["too_still"])
    assert c == {"param": "camera", "before": "wide", "after": "pushin", "source": "qc", "fix_note": c["fix_note"]}
    m = make_spec()["shots"][1]
    s, c = sb.apply_fix(m, "zzz", [])
    assert c["param"] == "prompt.layout" and s["prompt"].startswith("layout: kinetic")


def test_apply_fix_on_null_kit_params_and_merge_validates():
    spec = make_spec()
    shot = spec["shots"][3]                                          # kit_params null
    s, c = sb.apply_fix(shot, "pan -5: subject cut off left")
    assert s["kit_params"]["camera_offset"]["pan"] == -5.0
    merged = sb.merge_shot(spec, s)
    validate("shots", merged)
    bad = copy.deepcopy(s)
    bad["kit_params"]["camera_offset"]["zoom"] = 1
    with pytest.raises(SchemaValidationError):
        sb.merge_shot(spec, bad)
    with pytest.raises(SchemaValidationError):
        sb.merge_shot(spec, dict(s, start=99))


def test_qc_spec_maps_frames_to_sample_times():
    """Replay the runner's mapping (three_runner.mjs shotAt + local t) on the synthetic spec."""
    shot = make_spec()["shots"][2]
    times = sb.sample_times(shot, 24)
    assert times == pytest.approx([0.0, 1.75, 227 / 24 - 6], abs=1e-12)     # frames 144, 186, 227
    samples = [(shot, t) for t in times] * 2
    spec = sb.qc_spec(samples, {"tier": "draft"})
    shots = sorted(spec["shots"], key=lambda s: s["start"])
    fps = 1 / sb.SLOT
    total = round(max(s["start"] + s["seconds"] for s in shots) * fps)
    assert total >= len(samples)
    for f, (_, want_t) in enumerate(samples):
        g = f / fps
        cur = shots[0]
        for s in shots:
            if s["start"] <= g + 1e-9:
                cur = s
            else:
                break
        t = min(max(g - cur["start"], 0), cur["seconds"])
        assert abs(t - want_t) < 1e-9 and cur["id"] == shot["id"] and cur["seconds"] == shot["seconds"]


def test_render_attempts_layout(tmp_path):
    spec = make_spec()
    items = [(spec["shots"][0], tmp_path / "s1"), (spec["shots"][1], tmp_path / "s2")]
    out = sb.render_attempts(items, "draft", renderer=FakeRenderer())
    assert [p.name for p in out[1]["frames"]] == ["start.png", "mid.png", "end.png"]
    assert [p.name for p in out[1]["probes"]] == ["probe_start.png", "probe_mid.png", "probe_end.png"]
    assert out[1]["subject"] == "figure" and out[2]["probes"] is None and out[2]["kit"] == "motion"
    with pytest.raises(sb.SceneBuildError):
        sb.render_attempts(items, "draft", renderer=lambda k, s, o, t: [])


def test_node_renderer_reports_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(sb, "RUNNER", tmp_path / "missing.mjs")
    shot = make_spec()["shots"][0]
    with pytest.raises(sb.SceneBuildError, match="failed"):
        sb.node_renderer(sb.TEMPLATE_KIT, [(shot, 0.0)], tmp_path / "out", "draft")


# ---------------------------------------------------------------- schema (camera_offset)

def test_camera_offset_in_source_schema_not_in_api_schema():
    api = json.dumps(api_schema("shots"))
    assert "camera_offset" not in api and "x-builder-only" not in api
    assert "camera_offset" not in json.dumps(schema("shots"))
    spec = make_spec()
    spec["shots"][0]["kit_params"]["camera_offset"] = {"dolly": None, "height": 0.2, "pan": None, "fov_delta": None}
    validate("shots", spec)
    spec["shots"][0]["kit_params"]["camera_offset"] = None
    validate("shots", spec)
    spec["shots"][0]["kit_params"]["camera_offset"] = {"dolly": "close"}
    with pytest.raises(SchemaValidationError):
        validate("shots", spec)


# ---------------------------------------------------------------- critic (real-client path, mock client)

def resp(obj=None, *, text=None, stop_reason="end_turn"):
    body = text if text is not None else json.dumps(obj)
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="cyber") if stop_reason == "refusal" else None,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=body)],
        usage=SimpleNamespace(input_tokens=3000, output_tokens=300),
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


class EchoPassClient(FakeClient):
    """Passes every shot, echoing shot_id/attempt from the message text."""

    def _create(self, kind):
        def create(**kwargs):
            self.calls.append((kind, kwargs))
            text = kwargs["messages"][0]["content"][1]["text"]
            sid = int(text.split("shot_id: ")[1].split()[0])
            att = int(text.split("attempt: ")[1].split()[0])
            return resp(verdict(sid, att))
        return create


def verdict(sid=1, attempt=1, v="pass", scores=5, problems=(), fix=""):
    return {"shot_id": sid, "verdict": v, "attempt": attempt, "problems": list(problems), "fix_note": fix,
            "scores": dict.fromkeys(critic_mod.SCORE_KEYS, scores)}


@pytest.fixture
def sheet(tmp_path):
    p = tmp_path / "sheet.jpg"
    Image.new("RGB", (1120, 640), (40, 50, 60)).save(p, "JPEG")
    return p


CLEAN_QC = {"problems": [], "notes": [], "luma": [0.2] * 3, "motion": 0.02, "subject": "figure",
            "subject_area": [0.05] * 3, "caption_cover": [0.0] * 3, "headline_cover": [0.0] * 3}


def test_critic_request_shape(sheet):
    shot = make_spec()["shots"][0]
    c = FakeClient(resp(verdict()))
    meta = {}
    v, reasons = critique(shot, "It's 11:48 and you're still awake.", sheet, CLEAN_QC, client=c, meta=meta)
    assert v == verdict() and reasons == []
    kind, kw = c.calls[0]
    assert kind == "beta" and kw["fallbacks"] == "default" and kw["betas"] == [critic_mod.FALLBACK_BETA]
    assert kw["model"] == "claude-sonnet-5-5" and kw["max_tokens"] == 4000
    assert kw["system"] == critic_mod.system_prompt() and "Critic" in kw["system"]
    assert kw["output_config"] == {"effort": "medium", "format": {"type": "json_schema", "schema": api_schema("verdict")}}
    for banned in ("temperature", "top_p", "top_k", "thinking", "tool_choice", "output_format"):
        assert banned not in kw
    (msg,) = kw["messages"]
    assert msg["role"] == "user"
    img, txt = msg["content"]
    assert img["type"] == "image" and txt["type"] == "text"          # image BEFORE text
    assert img["source"]["type"] == "base64" and img["source"]["media_type"] == "image/jpeg"
    with Image.open(io.BytesIO(base64.b64decode(img["source"]["data"]))) as im:
        assert im.format == "JPEG"
    t = txt["text"]
    assert "11:48 and you're still awake" in t and "Numeric QC: all checks passed" in t
    assert "shot_id: 1" in t and "attempt: 1" in t and "every score >= 3" in t
    assert "builder notes" not in t and "hidden note" not in t        # never the builder's reasoning
    assert meta["attempts"] == 1 and meta["cost_usd"] > 0 and meta["cached"] is False


def test_critic_retries_once_then_caches(sheet):
    shot = make_spec()["shots"][0]
    bad = verdict(v="reject")                                        # reject with no fix_note/problems
    c = FakeClient(resp(bad), resp(verdict()))
    v, _ = critique(shot, "x", sheet, CLEAN_QC, client=c)
    assert v["verdict"] == "pass" and len(c.calls) == 2
    retry_text = c.calls[1][1]["messages"][0]["content"][1]["text"]
    assert "reject needs a concrete fix_note" in retry_text
    assert c.calls[1][1]["messages"][0]["content"][0]["type"] == "image"
    meta = {}
    v2, _ = critique(shot, "x", sheet, CLEAN_QC, client=FakeClient(), meta=meta)   # cache hit: no call
    assert v2 == v and meta["cached"] is True


def test_critic_wrong_ids_and_invalid_twice_fail(sheet):
    shot = make_spec()["shots"][0]
    c = FakeClient(resp(verdict(sid=7)), resp(text="not json"))
    with pytest.raises(CriticError, match="invalid after one retry"):
        critique(shot, "x", sheet, CLEAN_QC, client=c)
    assert "$.shot_id: must be 1" in c.calls[1][1]["messages"][0]["content"][1]["text"]


def test_critic_refusal_is_failed_step(sheet):
    with pytest.raises(CriticError, match="refused"):
        critique(make_spec()["shots"][0], "x", sheet, CLEAN_QC, client=FakeClient(resp(text="", stop_reason="refusal")))


def test_critic_plain_endpoint_when_fallbacks_off(sheet, monkeypatch):
    monkeypatch.setenv("CLAUDE_FALLBACKS", "0")
    c = FakeClient(resp(verdict()))
    critique(make_spec()["shots"][0], "x", sheet, CLEAN_QC, client=c)
    assert c.calls[0][0] == "plain" and "betas" not in c.calls[0][1]


def test_tier_rules_override_a_pass(sheet):
    shot = make_spec()["shots"][0]
    low = verdict(scores=5)
    low["scores"]["composition"] = 2
    v, reasons = critique(shot, "x", sheet, CLEAN_QC, client=FakeClient(resp(low)))
    assert v["verdict"] == "reject" and v["problems"] == ["text_collision"] and v["fix_note"]
    assert check_verdict(v) == [] and "under the draft bar" in reasons[0]
    # hero: all 4s fail the 4.5 average
    v, reasons = critique(shot, "y", sheet, CLEAN_QC, tier="hero", client=FakeClient(resp(verdict(scores=4))))
    assert v["verdict"] == "reject" and any("average" in r for r in reasons)
    # QC failure overrides a pass and is listed even on a model reject
    qc_bad = dict(CLEAN_QC, problems=["empty_or_dark"], notes=["start frame is too dark"])
    v, reasons = critique(shot, "z", sheet, qc_bad, client=FakeClient(resp(verdict())))
    assert v["verdict"] == "reject" and v["problems"] == ["empty_or_dark"] and v["fix_note"].startswith("time_of_day dusk")
    rej = verdict(v="reject", scores=2, problems=["artifact"], fix="dolly -0.3: closer to hide the seam")
    v, _ = critique(shot, "w", sheet, qc_bad, client=FakeClient(resp(rej)))
    assert v["problems"] == ["artifact", "empty_or_dark"] and v["fix_note"] == rej["fix_note"]


def test_stub_critic_is_qc_driven(sheet, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    shot = make_spec()["shots"][0]
    v, _ = critique(shot, "x", sheet, CLEAN_QC, attempt=2)
    assert v["verdict"] == "pass" and v["attempt"] == 2
    v, _ = critique(shot, "x", sheet, dict(CLEAN_QC, problems=["too_still"], notes=["nothing moves"]))
    assert v["verdict"] == "reject" and v["fix_note"].startswith("camera pushin")
    for tier in ("draft", "standard", "hero"):
        assert critique(shot, "x", sheet, CLEAN_QC, tier=tier)[0]["verdict"] == "pass"


def test_large_sheet_is_downscaled(tmp_path):
    p = tmp_path / "big.png"
    Image.new("RGB", (3000, 1000)).save(p)
    blk = critic_mod.image_block(p)
    im = Image.open(io.BytesIO(base64.b64decode(blk["source"]["data"])))
    assert im.format == "JPEG" and max(im.size) <= critic_mod.MAX_IMAGE_SIDE


# ---------------------------------------------------------------- orchestrator additions (screen_sub, kit props/cameras)

def test_screen_sub_in_source_schema_not_in_api_schema():
    assert "screen_sub" not in json.dumps(api_schema("shots"))
    spec = make_spec()
    spec["shots"][0]["kit_params"]["screen_sub"] = "Battery low"
    validate("shots", spec)
    spec["shots"][0]["kit_params"]["screen_sub"] = None
    validate("shots", spec)
    spec["shots"][0]["kit_params"]["screen_sub"] = 5
    with pytest.raises(SchemaValidationError):
        validate("shots", spec)


def test_known_props_for_office_and_shop_without_scene_html(tmp_path):
    assert "monitor" in sb._kit_props(str(tmp_path / "office")) and "laptop" not in sb._kit_props(str(tmp_path / "office"))
    assert sb._kit_props(str(tmp_path / "shop"))[:2] == ("shopkeeper", "customer")
    assert sb._kit_props(str(tmp_path / "nokit")) == ()


def test_shop_props_cameras_and_aliases(monkeypatch):
    shop = Path("kits/shop")
    monkeypatch.setattr(sb, "kit_dir", lambda shot: shop if shot.get("location") == "shop" else Path("kits/office"))
    monkeypatch.setattr(sb, "kit_props", lambda kit: sb.KNOWN_KIT_PROPS[Path(kit).name])
    s = dict(make_spec()["shots"][2], subject="the shopkeeper hands over the phone", camera="wide")
    assert sb.subject_prop(s) == "shopkeeper"
    assert sb.parse_fix("hide laptop", s) is None                      # not a shop prop: never toggled
    assert sb.apply_fix(s, "hide laptop")[1]["param"] == "kit_params.camera_offset.dolly"
    assert sb.apply_fix(s, "hide jars")[1] == {"param": "kit_params.props_off", "before": None, "after": ["jars"],
                                                "prop": "jars", "source": "fix_note", "fix_note": "hide jars"}
    assert sb.apply_fix(s, "camera overhead: show the counter")[1]["param"] != "camera"   # not too_still
    c = sb.apply_fix(s, "camera overhead", ["too_still"])[1]          # shop has no overhead: QC fix instead
    assert c["after"] == "pushin" and c["source"] == "qc"
    assert sb.apply_fix(s, "camera pushin: add movement", ["too_still"])[1]["after"] == "pushin"
    office = dict(make_spec()["shots"][0], subject="the laptop screen")
    assert sb.subject_prop(office) == "monitor"
    assert sb.parse_fix("hide the laptop", office) == {"kind": "hide", "prop": "monitor"}


# ---------------------------------------------------------------- fix round 1: real-render match, critic fallback, render error

import shutil  # noqa: E402
import subprocess  # noqa: E402


def _runner_available():
    if not shutil.which("node"):
        return False
    r = subprocess.run(["node", "-e", "import('playwright').then(()=>process.exit(0),()=>process.exit(1))"],
                       cwd=ROOT, capture_output=True)
    return r.returncode == 0


@pytest.mark.skipif(not _runner_available(), reason="node + playwright not available")
def test_qc_frames_match_full_render_pixel_for_pixel(tmp_path, monkeypatch):
    """start/mid/end QC samples == the full render's frames (sheet.py picks), on kits/_template."""
    monkeypatch.undo()       # real kit_props
    kp_ = kp()
    spec = {"film": {"title": "match", "aspect": "9:16", "target_seconds": 15, "tier": "draft"}, "shots": [
        {"id": 1, "line_id": 1, "engine": "3d", "location": "lab", "camera": "wide", "start": 0, "seconds": 2.55,
         "subject": "a person at a desk", "prompt": "", "kit_params": kp_, "ref_image": None, "headline": None},
        {"id": 2, "line_id": 2, "engine": "3d", "location": "lab", "camera": "tracking", "start": 2.55, "seconds": 2.6,
         "subject": "a person at a desk", "prompt": "", "kit_params": kp_, "ref_image": None, "headline": "Still *awake*"},
        {"id": 3, "line_id": 3, "engine": "3d", "location": "lab", "camera": "low", "start": 5.15, "seconds": 2.5,
         "subject": "a person at a desk", "prompt": "", "kit_params": kp_, "ref_image": None, "headline": None},
    ]}
    validate("shots", spec)
    shot, fps, end = spec["shots"][1], 24.0, 7.65
    frames = sb.sample_frames(shot, fps, end)
    assert frames == [62, 93, 123]
    spec_path = tmp_path / "shots.json"
    spec_path.write_text(json.dumps(spec))
    full = tmp_path / "full"
    r = subprocess.run(["node", str(sb.RUNNER), str(sb.TEMPLATE_KIT), str(spec_path), str(full), "--from", "62",
                        "--to", "123", "--tier", "draft"], cwd=ROOT, capture_output=True, text=True, timeout=180)
    assert r.returncode == 0, r.stderr
    out = sb.render_attempts([(shot, tmp_path / "a1")], "draft", film_end=end)[2]
    for f, q in zip(frames, out["frames"]):
        a = np.asarray(Image.open(full / f"{f:05d}.png").convert("RGB"), np.int16)
        b = np.asarray(Image.open(q).convert("RGB"), np.int16)
        assert a.shape == b.shape and int(np.abs(a - b).max()) == 0, (f, int((np.abs(a - b) > 0).any(2).sum()))


def test_sample_frames_follow_runner_numbering():
    shot = {"start": 2.55, "seconds": 2.6}
    assert sb.sample_frames(shot, 24, film_end=5.15) == [62, 93, 123]
    assert sb.sample_frames({"start": 0, "seconds": 3}, 24) == [0, 36, 71]
    assert sb.sample_times({"start": 0, "seconds": 3}, 24) == [0.0, 1.5, 71 / 24]
    # last shot: the runner's frame count is round(end*fps)
    assert sb.sample_frames({"start": 10, "seconds": 2.51}, 24, film_end=12.51)[-1] == round(12.51 * 24) - 1


class BoomClient(FakeClient):
    """Shot 1 fails the way `mode` says; every other shot passes (echoing ids)."""

    def __init__(self, mode):
        super().__init__()
        self.mode = mode

    def _create(self, kind):
        def create(**kwargs):
            self.calls.append((kind, kwargs))
            text = kwargs["messages"][0]["content"][1]["text"]
            sid = int(text.split("shot_id: ")[1].split()[0])
            att = int(text.split("attempt: ")[1].split()[0])
            if sid == 1:
                if self.mode == "refusal":
                    return resp(text="", stop_reason="refusal")
                if self.mode == "invalid":
                    return resp(text="{not json")
                raise ConnectionError("network down")
            return resp(verdict(sid, att))
        return create


@pytest.mark.parametrize("mode,error", [("refusal", "CriticError"), ("invalid", "CriticError"),
                                        ("transport", "ConnectionError")])
def test_critic_failure_falls_back_to_qc_verdict_and_film_continues(tmp_path, monkeypatch, mode, error):
    monkeypatch.setenv("SEED_FLAW_SHOT", "1")       # QC must still catch the flaw without the Critic
    res, events = run(tmp_path, client=BoomClient(mode))
    film = tmp_path / "film1"
    assert (film / "shots_final.json").is_file() and (film / "critic" / "report.json").is_file()
    validate("shots", res["shots"])
    a = res["report"][0]["attempts"]
    assert [x["verdict"]["verdict"] for x in a] == ["reject", "pass"]       # QC-only verdicts, fix applied
    assert all(x["critic_fallback"]["error"] == error for x in a)
    assert all(x["reasons"][0].startswith(f"critic fallback ({error})") for x in a)
    assert res["report"][0]["critic_fallbacks"] == 2 and res["flagged_shots"] == []
    ev = progress(events, 1)
    assert ev[0]["data"]["critic_fallback"]["error"] == error
    # the other shots were judged by the (mock) Critic
    for r in res["report"][1:]:
        assert r["attempts"][0]["critic_fallback"] is None and r["passed"]
        assert progress(events, r["shot_id"])[0]["data"]["critic_fallback"] is None


def test_rerender_failure_ships_best_earlier_attempt_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")          # seeded shot 1 is rejected in round 1
    rend = FakeRenderer()
    n_kits = len({sb.kit_dir(s) for s in make_spec()["shots"]})

    def flaky(kit, samples, out_dir, tier):
        if len(rend.calls) >= n_kits:                # round 1 = one call per kit; round 2 fails
            raise sb.SceneBuildError("QC render of _template failed (exit 1): kit errors")
        return rend(kit, samples, out_dir, tier)

    res, events = run(tmp_path, renderer=flaky)
    r1 = res["report"][0]
    assert r1["flagged"] is True and r1["best_attempt"] == 1 and len(r1["attempts"]) == 1
    assert "re-render failed" in r1["render_error"]
    assert res["flagged_shots"] == [1]
    assert res["shots"]["shots"][0] == r1["attempts"][0]["shot"]
    last = progress(events, 1)[-1]["data"]
    assert last["render_error"] and last["verdict"]["flagged"] and last["verdict"]["final"]
    assert (tmp_path / "film1" / "shots_final.json").is_file()
    assert events[-1]["status"] == "done" and events[-1]["data"]["flagged_shots"] == [1]


def test_first_round_render_failure_still_raises(tmp_path):
    def broken(kit, samples, out_dir, tier):
        raise sb.SceneBuildError("kit never became ready")

    with pytest.raises(sb.SceneBuildError):
        run(tmp_path, renderer=broken)


class BlackRenderer(FakeRenderer):
    """Shot 3 renders black (every attempt, or only from attempt `from_call` of that shot)."""

    def __init__(self, black_after=0):
        super().__init__()
        self.black_after = black_after
        self.seen3 = 0

    def __call__(self, kit, samples, out_dir, tier):
        paths = super().__call__(kit, samples, out_dir, tier)
        if any(sh["id"] == 3 for sh, _ in samples):
            self.seen3 += 1
            if self.seen3 > self.black_after:
                for p, (sh, _) in zip(paths, samples):
                    if sh["id"] == 3:
                        Image.new("RGB", (W, H)).save(p)
        return paths


def test_black_shot_ships_motion_card_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    res, events = run(tmp_path, renderer=BlackRenderer())
    r3 = res["report"][2]
    assert len(r3["attempts"]) == 3 and all("empty_or_dark" in a["qc"]["problems"] for a in r3["attempts"])
    assert r3["flagged"] and r3["fallback"]["kind"] == "motion_card"
    card = res["shots"]["shots"][2]
    assert card["engine"] == "motion" and card["prompt"].startswith("layout: kinetic")
    assert card["kit_params"]["screen_text"] == SCRIPT["lines"][2]["text"]
    assert card["start"] == 6 and card["seconds"] == 3.5
    validate("shots", res["shots"])
    fb = [e for e in progress(events, 3) if e["data"].get("fallback")]
    assert len(fb) == 1 and fb[0]["data"]["verdict"]["flagged"] and fb[0]["data"]["fallback"]["kind"] == "motion_card"
    assert res["flagged_shots"] == [3]


def test_black_retries_ship_first_lit_attempt(tmp_path, monkeypatch):
    """Attempt 1 is lit but rejected by the Critic; the retries render black: ship attempt 1, flagged."""
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")

    def critic3(shot, line, sheet, qc, tier, attempt):
        v, _ = critic_mod.apply_rules(critic_mod.stub_verdict(shot, qc, attempt), tier, qc, shot)
        if shot["id"] == 3 and v["verdict"] == "pass":
            v = verdict(3, attempt, "reject", 1, ["artifact"], "dolly -0.3: hide the seam")   # scores below the dark ones
        return v, []

    res, _ = run(tmp_path, renderer=BlackRenderer(black_after=1), critic=critic3)
    r3 = res["report"][2]
    assert r3["fallback"] == {"kind": "non_dark_attempt", "attempt": 1, "reason": r3["fallback"]["reason"]}
    assert res["shots"]["shots"][2] == r3["attempts"][0]["shot"] and r3["flagged"]


def test_camera_preset_changes_only_for_too_still():
    shot = make_spec()["shots"][0]
    s, c = sb.apply_fix(shot, "camera pushin: reframe", ["text_collision"])
    assert c["param"] != "camera" and s["camera"] == "wide"
    assert c["param"] == "kit_params.camera_offset.dolly"           # the QC fix for text_collision
    s, c = sb.apply_fix(shot, "camera pushin: add movement", ["too_still"])
    assert c["param"] == "camera" and s["camera"] == "pushin" and c["source"] == "fix_note"


@pytest.mark.parametrize("note,key,delta", [
    ("dolly -0.3: pull back", "dolly", -0.3), ("dolly +0.3: closer", "dolly", 0.3), ("height +0.2: raise", "height", 0.2),
    ("height -0.15", "height", -0.15), ("pan -5: subject cut off left", "pan", -5.0), ("pan +5", "pan", 5.0),
    ("fov_delta +8: wider", "fov_delta", 8.0), ("fov_delta -6", "fov_delta", -6.0),
    ("dolly in 0.3: closer", "dolly", 0.3), ("dolly out 0.4", "dolly", -0.4), ("pan left 5", "pan", -5.0),
    ("height down 0.2", "height", -0.2),
])
def test_parse_signed_offsets(note, key, delta):
    assert sb.parse_fix(note, make_spec()["shots"][0]) == {"kind": "offset", "key": key, "delta": delta}


def test_critic_prompt_demands_signed_numbers():
    p = critic_mod.system_prompt()
    assert "ALWAYS signed" in p and '"dolly -0.3"' in p and "when problems include too_still" in p


# ---------------------------------------------------------------- T-033 hardening

def _round2_fails(exc):
    """Renderer whose round 1 works and whose round 2+ raises exc."""
    rend = FakeRenderer()
    n_kits = len({sb.kit_dir(s) for s in make_spec()["shots"]})

    def flaky(kit, samples, out_dir, tier):
        if len(rend.calls) >= n_kits:
            raise exc
        return rend(kit, samples, out_dir, tier)
    return flaky


def verdict_keys(events):
    return [(e["data"]["shot"]["id"], e["data"]["shot"]["attempt"]) for e in progress(events)
            if e["data"]["kind"] == "verdict"]


@pytest.mark.parametrize("exc", [RuntimeError("chrome crashed"), OSError("disk full"), KeyError("frames")])
def test_t033_round2_any_exception_ships_best_earlier_attempt(tmp_path, monkeypatch, exc):
    monkeypatch.setenv("STUB_AGENTS", "1")          # seeded shot 1 is rejected in round 1
    res, events = run(tmp_path, renderer=_round2_fails(exc))
    r1 = res["report"][0]
    name = type(exc).__name__
    assert r1["flagged"] and r1["best_attempt"] == 1 and len(r1["attempts"]) == 1
    assert r1["render_error"].startswith(f"re-render failed ({name})")
    assert res["shots"]["shots"][0] == r1["attempts"][0]["shot"] and res["flagged_shots"] == [1]
    ship = [e for e in progress(events, 1) if e["data"]["kind"] == "ship"]
    assert len(ship) == 1 and ship[0]["data"]["render_error"] == r1["render_error"]
    assert ship[0]["data"]["reasons"] == [r1["render_error"]]
    assert json.loads((tmp_path / "film1" / "critic" / "report.json").read_text())["report"][0]["render_error"]
    assert events[-1]["status"] == "done"


def test_t033_round2_qc_failure_is_caught_too(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    calls = {"n": 0}
    real = loop.qc_shot

    def qc_boom(*a, **kw):
        calls["n"] += 1
        if calls["n"] > 4:                            # round 1 = 4 shots; the round-2 QC raises
            raise ValueError("bad frame size")
        return real(*a, **kw)

    monkeypatch.setattr(loop, "qc_shot", qc_boom)
    res, _ = run(tmp_path)
    assert res["report"][0]["render_error"].startswith("re-render failed (ValueError)")
    assert res["flagged_shots"] == [1]


@pytest.mark.parametrize("exc", [RuntimeError("boom"), sb.SceneBuildError("kit never became ready")])
def test_t033_round1_failure_still_raises(tmp_path, exc):
    def broken(kit, samples, out_dir, tier):
        raise exc

    with pytest.raises(type(exc)):
        run(tmp_path, renderer=broken)


def test_t033_no_duplicate_events_for_render_error_plus_dark_fallback(tmp_path, monkeypatch):
    """Shot 3 renders black in round 1 (rejected), round 2 fails: one verdict event per shot+attempt and
    exactly ONE ship event for shot 3 carrying both the render error and the motion-card fallback."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    black = BlackRenderer()
    calls = []

    def rend(kit, samples, out_dir, tier):
        calls.append(1)
        if any(sh["id"] == 3 for sh, _ in samples) and black.seen3 >= 1:
            raise RuntimeError("runner died")
        return black(kit, samples, out_dir, tier)

    res, events = run(tmp_path, renderer=rend)
    keys = verdict_keys(events)
    assert len(keys) == len(set(keys)) == 4                   # 4 shots, attempt 1 each, no repeats
    ids = [e["data"]["event_id"] for e in progress(events)]
    assert len(ids) == len(set(ids))
    ship = [e for e in progress(events) if e["data"]["kind"] == "ship"]
    assert [e["data"]["shot"]["id"] for e in ship] == [3]
    d = ship[0]["data"]
    assert d["event_id"] == "3:ship" and d["verdict"]["kind"] == "ship" and d["verdict"]["final"]
    assert d["render_error"].startswith("re-render failed (RuntimeError)") and d["fallback"]["kind"] == "motion_card"
    assert d["reasons"] == [d["render_error"], d["fallback"]["reason"]]
    assert res["shots"]["shots"][2]["engine"] == "motion" and res["flagged_shots"] == [3]
    # ship events come after every verdict event, before done
    kinds = [e["data"]["kind"] for e in progress(events)]
    assert kinds == sorted(kinds, key=lambda k: k == "ship") and events[-1]["status"] == "done"


def test_t033_verdict_events_unique_and_marked(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    _, events = run(tmp_path)                                 # seeded reject -> pass, no ship event
    assert all(e["data"]["kind"] == "verdict" and e["data"]["verdict"]["kind"] == "verdict" for e in progress(events))
    assert [e["data"]["event_id"] for e in progress(events, 1)] == ["1:a1", "1:a2"]
    keys = verdict_keys(events)
    assert len(keys) == len(set(keys)) == 5


def test_t033_black_fallback_ship_event_shows_the_shipped_attempt(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")

    def critic3(shot, line, sheet, qc, tier, attempt):
        v, _ = critic_mod.apply_rules(critic_mod.stub_verdict(shot, qc, attempt), tier, qc, shot)
        if shot["id"] == 3 and v["verdict"] == "pass":
            v = verdict(3, attempt, "reject", 1, ["artifact"], "dolly -0.3: hide the seam")
        return v, []

    res, events = run(tmp_path, renderer=BlackRenderer(black_after=1), critic=critic3)
    keys = verdict_keys(events)
    assert len(keys) == len(set(keys))
    ship = [e for e in progress(events, 3) if e["data"]["kind"] == "ship"]
    assert len(ship) == 1 and ship[0]["data"]["shot"]["attempt"] == 1          # the lit attempt that ships
    assert ship[0]["data"]["verdict"]["frame_path"] == res["report"][2]["attempts"][0]["frames"][1]


@pytest.mark.parametrize("raw,needle", [("99", "no shot with that id"), ("abc", "is not a shot id"),
                                        ("2", "cannot be seeded")])
def test_t033_seed_flaw_unknown_id_warns_and_seeds_nothing(tmp_path, monkeypatch, caplog, raw, needle):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", raw)                 # "2" is a motion card: nothing to hide
    with caplog.at_level("WARNING", logger="studio.agents.loop"):
        res, events = run(tmp_path)
    assert res["seeded_flaw_shot"] is None and needle in res["seeded_flaw_reason"]
    run_ev = events[0]["data"]
    assert run_ev["seeded_flaw_shot"] is None and run_ev["seeded_flaw_reason"] == res["seeded_flaw_reason"]
    assert any(needle in r.getMessage() for r in caplog.records)
    assert res["rejects"] == 0 and all(e["data"]["seeded_flaw"] is None for e in progress(events))
    assert json.loads((tmp_path / "film1" / "critic" / "report.json").read_text())["seeded_flaw_reason"]


def test_t033_seed_flaw_explicit_param_and_valid_ids_have_no_reason(tmp_path, monkeypatch, caplog):
    res, events = run(tmp_path, seed_flaw_shot=99)
    assert res["seeded_flaw_shot"] is None and "no shot with that id" in res["seeded_flaw_reason"]
    assert sb.seed_flaw_choice(make_spec(), stub=True) == (1, None)
    monkeypatch.setenv("SEED_FLAW_SHOT", "off")
    assert sb.seed_flaw_choice(make_spec(), stub=True) == (None, None)
    monkeypatch.setenv("SEED_FLAW_SHOT", "3")
    assert sb.seed_flaw_choice(make_spec(), stub=False) == (3, None)
    monkeypatch.setenv("SEED_FLAW_SHOT", "1")
    caplog.clear()
    with caplog.at_level("WARNING", logger="studio.agents.loop"):
        res, events = run(tmp_path / "b")
    assert res["seeded_flaw_shot"] == 1 and res["seeded_flaw_reason"] is None
    assert events[0]["data"]["seeded_flaw_reason"] is None and not caplog.records


# ---------------------------------------------------------------- T-037: kit capabilities + no-applicable-fix stop

def reject_critic(notes, target=1, problems=("wrong_subject",), scores=2):
    """A Critic stub: shot `target` is rejected with notes[attempt - 1] (the last note repeats), the rest pass."""
    seen = []

    def judge(shot, line, sheet, qc, tier, attempt):
        seen.append((shot["id"], attempt))
        if shot["id"] != target:
            return (verdict(shot["id"], attempt), [])
        note = notes[min(attempt, len(notes)) - 1]
        return (verdict(shot["id"], attempt, "reject", scores, problems, note), [])
    judge.seen = seen
    return judge


def attempts_of(res, sid):
    return next(r for r in res["report"] if r["shot_id"] == sid)["attempts"]


def test_t037_same_impossible_fix_repeated_ships_after_2_attempts_flagged(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    judge = reject_critic(["hide figure: the face-down phone needs the person gone"])
    res, events = run(tmp_path, critic=judge)
    atts = attempts_of(res, 1)
    assert [a["attempt"] for a in atts] == [1, 2]                      # attempt 3 never rendered
    assert [x for x in judge.seen if x[0] == 1] == [(1, 1), (1, 2)]
    assert atts[0]["change"]["param"] == "kit_params.props_off" and atts[0]["stop_reason"] is None
    assert atts[1]["change"]["param"] is None and "no applicable fix" in atts[1]["stop_reason"]
    r1 = res["report"][0]
    assert r1["flagged"] is True and r1["passed"] is False and "no applicable fix" in r1["flag_reason"]
    assert res["flagged_shots"] == [1] and res["flag_reasons"] == {1: r1["flag_reason"]}
    assert res["retries"] == 1
    last = progress(events, 1)[-1]["data"]
    assert last["verdict"]["flagged"] and last["verdict"]["final"] and "no applicable fix" in last["stop_reason"]
    assert last["stop_reason"] in last["reasons"] and last["change"]["param"] is None
    validate("shots", res["shots"])


def test_t037_repeated_same_direction_dolly_is_not_applied_twice_t066(tmp_path, monkeypatch):
    """T-037 let 'dolly +0.3' twice accumulate 0.3 -> 0.6. T-066: the Critic repeating its own directive means the
    first one did not help, so the second is not applied: the camera preset changes instead."""
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    judge = reject_critic(["dolly +0.3: the phone is tiny in the start and mid frames"])
    res, events = run(tmp_path, critic=judge, renderer=CamRenderer())
    atts = attempts_of(res, 1)
    assert [a["attempt"] for a in atts] == [1, 2, 3] and all(a["stop_reason"] is None for a in atts)
    assert atts[0]["change"]["after"] == 0.3 and atts[0]["change"]["source"] == "fix_note"
    c = atts[1]["change"]
    assert c["param"] == "camera" and c["source"] == "escalation" and c["escalation"] == "camera"
    assert c["before"] == "wide" and c["after"] == "low" and "repeated 'offset:dolly'" in c["reason"]
    assert atts[2]["shot"]["camera"] == "low" and atts[2]["shot"]["kit_params"]["camera_offset"] is None
    assert len({sha(a["frames"][1]) for a in atts}) == 3            # three different pictures
    assert res["retries"] == 2 and res["report"][0]["flag_reason"] is None     # cap reached, flagged for the cap only
    assert res["report"][0]["flagged"]


def test_t037_fix_clamped_to_the_same_value_stops(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    spec = make_spec()
    spec["shots"][0]["kit_params"]["camera_offset"] = {"dolly": -1.5, "height": None, "pan": None, "fov_delta": None}
    validate("shots", spec)
    judge = reject_critic(["dolly -0.4: further back"], problems=("artifact",))
    res, _ = run(tmp_path, spec, critic=judge)
    atts = attempts_of(res, 1)
    assert len(atts) == 1 and "no applicable fix" in atts[0]["stop_reason"]    # -1.5 is the limit: nothing to render
    assert res["retries"] == 0 and res["flagged_shots"] == [1]


def test_t037_a_fix_that_undoes_the_previous_one_stops(tmp_path, monkeypatch):
    """hide phone, then show phone (live shot 4): the second fix would bring back attempt 1's picture."""
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    judge = reject_critic(["hide figure: the person is in the way", "show figure: the person is missing"])
    res, events = run(tmp_path, critic=judge)
    atts = attempts_of(res, 1)
    assert len(atts) == 2 and "bring back attempt 1" in atts[1]["stop_reason"]
    assert res["report"][0]["flag_reason"].startswith("no applicable fix")


def test_t037_note_mapping_to_no_change_stops_instead_of_a_blind_default(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    judge = reject_critic(["make it feel more like a thriller"], problems=("artifact",))
    res, _ = run(tmp_path, critic=judge)
    atts = attempts_of(res, 1)
    assert len(atts) == 1 and atts[0]["change"]["param"] is None
    assert "maps to no change" in atts[0]["stop_reason"] or "names nothing this kit can do" in atts[0]["stop_reason"]
    assert res["retries"] == 0 and res["flagged_shots"] == [1]


def test_t037_different_fixes_still_use_both_retries(tmp_path, monkeypatch):
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    judge = reject_critic(["time_of_day dusk: brighter", "dolly -0.3: further back", "pan +5: centre it"],
                          problems=("artifact",))
    res, _ = run(tmp_path, critic=judge)
    atts = attempts_of(res, 1)
    assert [a["attempt"] for a in atts] == [1, 2, 3] and atts[2]["stop_reason"] is None
    assert res["report"][0]["flagged"] and res["report"][0]["flag_reason"] is None   # cap reached, not 'no fix'
    assert res["retries"] == 2


def test_t037_stub_seeded_flaw_still_rejects_once_then_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    res, _ = run(tmp_path)
    assert res["retries"] == 1 and res["flagged_shots"] == [] and res["flag_reasons"] == {}


def test_t037_stub_loop_stops_after_a_no_change_fix(tmp_path, monkeypatch):
    """STUB_AGENTS: a kinetic card that is still: the QC fix 'layout kinetic' changes nothing, so no retry."""
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    spec = make_spec()
    spec["shots"][1]["prompt"] = "layout: kinetic; the 1% battery number"
    validate("shots", spec)

    class StillRenderer(FakeRenderer):
        def __call__(self, kit, samples, out_dir, tier):
            if Path(kit).name != "motion":
                return super().__call__(kit, samples, out_dir, tier)
            out_dir = Path(out_dir)
            out_dir.mkdir(parents=True, exist_ok=True)
            paths = []
            for i, _ in enumerate(samples):
                p = out_dir / f"{i:05d}.png"
                Image.fromarray(np.full((H, W, 3), 90, np.uint8)).save(p)     # identical frames: too_still
                paths.append(p)
            return paths

    res, _ = run(tmp_path, spec, renderer=StillRenderer())
    atts = attempts_of(res, 2)
    assert len(atts) == 1 and atts[0]["verdict"]["verdict"] == "reject"
    assert "no applicable fix" in atts[0]["stop_reason"] and res["report"][1]["flagged"]
    assert 2 in res["flagged_shots"] and res["retries"] == 0


def test_t037_critic_prompt_and_message_carry_the_kit_limits(sheet):
    prompt = critic_mod.system_prompt()
    assert "Judge against what the kit CAN show" in prompt and "NEVER write a fix_note" in prompt
    assert "pass with a lower `matches_voice_line` score" in prompt
    from studio.agents import director
    for kit in director.KIT_CAPABILITIES:
        assert director.kit_capability_text(kit) in prompt
    spec = make_spec()
    text = critic_mod.user_text(spec["shots"][0], "x", None, "draft", 1)
    assert "Kit limits for this shot" in text and director.kit_capability_text("office") in text
    assert director.kit_capability_text("shop") not in text           # only the shot's own kit
    assert "CANNOT show" in text and "face down" in text
    card = critic_mod.user_text(spec["shots"][1], "x", None, "draft", 1)
    assert director.kit_capability_text("motion") in card and "TEXT only" in card
    shop = critic_mod.user_text(spec["shots"][2], "x", None, "draft", 1)
    assert "shutter" in shop and "NO low, overhead" in shop
    # the message the model gets carries it too
    c = FakeClient(resp(verdict()))
    critique(spec["shots"][0], "x", sheet, CLEAN_QC, client=c)
    assert "Kit limits for this shot" in c.calls[0][1]["messages"][0]["content"][1]["text"]


@pytest.mark.parametrize("note", [
    "hide phone: the upright, lit phone contradicts the face-down, dark-screen phone the line needs",
    "show phone: the shopkeeper must be lifting the shutter",
    "show phone: the phone must lie face down with the screen dark",
])
def test_t037_critic_never_passes_an_impossible_fix_note_on(sheet, note):
    shot = make_spec()["shots"][0]
    rej = verdict(v="reject", scores=2, problems=["wrong_subject"], fix=note)
    v, reasons = critique(shot, "Your phone lies face down.", sheet, CLEAN_QC, client=FakeClient(resp(rej)))
    from studio.agents import director
    assert v["verdict"] == "reject" and director.impossible_request(v["fix_note"]) == []
    assert v["fix_note"] and check_verdict(v) == []
    assert any("cannot show" in r and "kit-safe fix" in r for r in reasons)
    ok = verdict(v="reject", scores=2, problems=["wrong_subject"], fix="dolly -0.3: pull back so the phone is whole")
    v, reasons = critique(shot, "x", sheet, CLEAN_QC, client=FakeClient(resp(ok)))
    assert v["fix_note"] == ok["fix_note"] and not any("kit-safe" in r for r in reasons)


@pytest.mark.parametrize("note,ok", [
    ("time_of_day day: the screen is dark, brighten it", True),
    ("time_of_day day: brighten the dark screen", True),
    ("show phone: the phone is off the charger, bring it back", True),
    ("dolly +0.3: the room is dark and the lamp is off", True),
    ("hide phone: it should be face down and dark", False),
])
def test_t037_legit_brightness_notes_are_not_replaced(sheet, note, ok):
    shot = make_spec()["shots"][0]
    rej = verdict(v="reject", scores=2, problems=["empty_or_dark"], fix=note)
    v, reasons = critique(shot, "x", sheet, CLEAN_QC, client=FakeClient(resp(rej)))
    assert (v["fix_note"] == note) is ok
    assert any("kit-safe" in r for r in reasons) is (not ok)


# ---------------------------------------------------------------- T-044: parallel QC renders + pooled QC/sheet/Critic

class SlowRenderer(FakeRenderer):
    """FakeRenderer that takes `delay` s per kit call (a node run) and can fail chosen kits."""

    def __init__(self, delay=0.3, fail=()):
        super().__init__()
        self.delay, self.fail, self.finished = delay, set(fail), []

    def __call__(self, kit, samples, out_dir, tier):
        import time
        time.sleep(self.delay)
        if Path(kit).name in self.fail:
            raise sb.SceneBuildError(f"boom {Path(kit).name}")
        paths = super().__call__(kit, samples, out_dir, tier)
        self.finished.append(Path(kit).name)
        return paths


def test_t044_render_attempts_kits_in_parallel_same_result_and_order(tmp_path):
    import time
    shots = make_spec()["shots"]                     # office, motion, shop, office
    items = [(s, tmp_path / "par" / f"s{s['id']}") for s in shots]
    t0 = time.monotonic()
    out = sb.render_attempts(items, "draft", renderer=SlowRenderer(0.5))
    wall = time.monotonic() - t0
    assert wall < 1.2, wall                          # 3 kits x 0.5 s serial would be >= 1.5 s
    assert list(out) == [1, 4, 2, 3]                 # kit order, then shot order inside a kit (as the serial loop)
    for s in shots:                                  # identical frames to rendering each shot on its own
        ref = sb.render_attempts([(s, tmp_path / "ref" / f"s{s['id']}")], "draft", renderer=FakeRenderer())
        assert [sha(p) for p in out[s["id"]]["frames"]] == [sha(p) for p in ref[s["id"]]["frames"]]
        assert out[s["id"]]["kit"] == ref[s["id"]]["kit"] and out[s["id"]]["subject"] == ref[s["id"]]["subject"]


def test_t044_render_attempts_first_failing_kit_in_order_raises(tmp_path):
    items = [(s, tmp_path / f"s{s['id']}") for s in make_spec()["shots"]]
    r = SlowRenderer(0.1, fail={"motion", "shop"})
    with pytest.raises(sb.SceneBuildError, match="boom motion"):
        sb.render_attempts(items, "draft", renderer=r)
    assert r.finished == ["office"]                  # the other kits still ran to the end


def _slow_judge(delay):
    import time

    def judge(shot, line, sheet, qc, tier, attempt):
        time.sleep(delay)
        assert Path(sheet).is_file()                 # the sheet is made before the Critic sees it
        v, reasons = critic_mod.apply_rules(critic_mod.stub_verdict(shot, qc, attempt), tier, qc, shot)
        return v, reasons
    return judge


def test_t044_pooled_qc_sheet_judge_faster_and_identical(tmp_path, monkeypatch):
    import time
    walls, outs = {}, {}
    for workers in ("1", "4"):
        monkeypatch.setenv("CRITIC_WORKERS", workers)
        t0 = time.monotonic()
        res, events = run(tmp_path / workers, critic=_slow_judge(0.25), seed_flaw_shot=1)
        walls[workers] = time.monotonic() - t0
        outs[workers] = (res["shots"], res["rejects"], res["retries"], res["flagged_shots"],
                         [(e["data"]["event_id"], e["data"]["verdict"]["verdict"], e["data"]["qc"]) for e in progress(events)],
                         [[(a["attempt"], a["verdict"], a["qc"]) for a in r["attempts"]] for r in res["report"]])
    assert outs["1"] == outs["4"]
    assert outs["4"][1] >= 1                         # the seeded shot was rejected and retried
    assert walls["4"] < walls["1"] - 0.5, walls


def test_t044_sheet_failure_round_one_still_raises(tmp_path, monkeypatch):
    def bad_sheet(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(loop, "make_sheet", bad_sheet)
    with pytest.raises(OSError, match="disk full"):
        run(tmp_path, critic=_slow_judge(0), seed_flaw_shot=None)


# ---------------------------------------------------------------- T-066: a fix that changes the picture

def cam_draw(shot, t):
    """A fake frame like the real kits on this point: on `pushin` the preset's own move decides the picture and
    the dolly / pan offsets change nothing; every other camera has its own picture, and offsets show."""
    s = copy.deepcopy(shot)
    cam = s.get("camera")
    if cam == "pushin" and isinstance(s.get("kit_params"), dict) and s["kit_params"].get("camera_offset"):
        s["kit_params"]["camera_offset"] = {**s["kit_params"]["camera_offset"], "dolly": None, "pan": None}
    img = np.asarray(draw(s, t)).copy()
    img[:6, :, :] = (sb.CAMERAS.index(cam) * 35) % 255 if cam in sb.CAMERAS else 0      # a stripe per preset
    return Image.fromarray(img)


class CamRenderer(FakeRenderer):
    def __call__(self, kit, samples, out_dir, tier):
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for i, (shot, t) in enumerate(samples):
            p = out_dir / f"{i:05d}.png"
            (draw(shot, t) if shot["engine"] == "motion" else cam_draw(shot, t)).save(p)
            paths.append(p)
        return paths


def pushin_spec():
    spec = make_spec()
    spec["shots"][0].update(camera="pushin", subject="the worker at the desk with the monitor")
    return spec


def old_apply_fix(shot, fix_note, problems=(), qc=None, **_):
    """The path before T-066: the builder never sees the history, so every directive is applied as given."""
    return OLD_APPLY(shot, fix_note, problems, qc)


OLD_APPLY = None


def test_t066_measure_old_path_three_same_pictures_new_path_three_different(tmp_path, monkeypatch, capsys):
    """jobs/a92566194da9 shot 4 / 10, jobs/b07fd11ad4c8 shot 7: the Critic keeps saying 'dolly -0.4' on a pushin."""
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    note = ["dolly -0.4: the push-in ends on the desk and mug and loses the monitor and worker"]

    # old path: history never reaches the builder and the pushin rule is off
    real = sb.apply_fix
    monkeypatch.setattr(sb, "SWAMPED_OFFSETS", {})
    monkeypatch.setattr(sb, "apply_fix", lambda shot, fix, problems=(), qc=None, **kw: real(shot, fix, problems, qc))
    old, _ = run(tmp_path / "old", spec=pushin_spec(), critic=reject_critic(note), renderer=CamRenderer())
    monkeypatch.undo()
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("LLM_PROVIDER", "anthropic_api")
    monkeypatch.setenv("SEED_FLAW_SHOT", "0")
    monkeypatch.setattr(sb, "kit_props", lambda kit: PROPS)
    new, _ = run(tmp_path / "new", spec=pushin_spec(), critic=reject_critic(note), renderer=CamRenderer())

    def table(res):
        atts = attempts_of(res, 1)
        return [(a["attempt"], a["shot"]["engine"], a["shot"]["camera"],
                 ((a["shot"].get("kit_params") or {}).get("camera_offset") or {}).get("dolly"),
                 tuple(sha(f)[:8] for f in a["frames"])) for a in atts]
    o, n = table(old), table(new)
    with capsys.disabled():
        print("\npath | attempt | engine | camera | dolly | frame hashes (start, mid, end)")
        for name, rows in (("old", o), ("new", n)):
            for r in rows:
                print(f"{name} | {r[0]} | {r[1]} | {r[2]} | {r[3]} | {' '.join(r[4])}")
    assert [r[2] for r in o] == ["pushin"] * 3 and [r[3] for r in o] == [None, -0.4, -0.8]
    assert len({r[4] for r in o}) == 1                              # old: 3 attempts, one picture, shipped flagged
    assert old["flagged_shots"] == [1]
    assert len({r[4] for r in n}) == 3                              # new: every attempt is a different picture
    assert [(r[1], r[2]) for r in n][:2] == [("3d", "pushin"), ("3d", "wide")] and n[1][3] == -0.4
    assert n[2][1] == "motion"                                      # the last retry: the kinetic card repair
    c1, c2 = (a["change"] for a in attempts_of(new, 1)[:2])
    assert c1["param"] == "camera" and c1["swamped"] and c1["also"]["after"] == -0.4 and "no visible effect" in c1["reason"]
    assert c2["param"] == "engine" and c2["escalation"] == "card" and c2["source"] == "escalation"
    card = attempts_of(new, 1)[2]["shot"]
    assert card["kit_params"]["screen_text"] == "11:48 PM. Still *awake*." and card["headline"] is None
    validate("shots", new["shots"])


def test_t066_pushin_dolly_picks_a_preset_that_frames_the_subject():
    person = pushin_spec()["shots"][0]
    s, c = sb.apply_fix(person, "dolly -0.4: pull back")
    assert (s["camera"], c["param"], c["before"], c["after"]) == ("wide", "camera", "pushin", "wide")
    assert s["kit_params"]["camera_offset"]["dolly"] == -0.4 and c["directive"] == "offset:dolly"
    phone = {**make_spec()["shots"][2], "camera": "pushin"}                    # shop: "the phone on the counter"
    s, c = sb.apply_fix(phone, "pan -8: aim left")
    assert s["camera"] == "closeup" and s["kit_params"]["camera_offset"]["pan"] == -8.0
    hidden = copy.deepcopy(phone)
    hidden["kit_params"]["props_off"] = ["phone"]                              # T-061: the phone is hidden on this line
    assert sb.apply_fix(hidden, "dolly -0.3: pull back")[0]["camera"] == "wide"
    # history: wide was already rendered (b07fd11ad4c8 shot 7: wide -> pushin -> dolly): not wide again
    hist = [{"attempt": 1, "shot": {**hidden, "camera": "wide"}, "verdict": {"fix_note": "camera pushin: add motion"},
             "change": {"param": "camera", "source": "fix_note"}},
            {"attempt": 2, "shot": hidden, "verdict": {"fix_note": "dolly -0.3: pull back"}, "change": None}]
    s, c = sb.apply_fix(hidden, "dolly -0.3: pull back", history=hist)
    assert s["camera"] == "tracking" and c["swamped"]                          # shop has no low; tracking shows the keeper
    # height and fov_delta do show on a pushin: one parameter, camera kept
    s, c = sb.apply_fix(person, "height +0.2: raise the camera")
    assert s["camera"] == "pushin" and c["param"] == "kit_params.camera_offset.height"
    # a camera directive now leaves a pushin without too_still
    s, c = sb.apply_fix(person, "camera closeup: the push-in ends on the mug", ["wrong_subject"])
    assert s["camera"] == "closeup" and c["param"] == "camera"


def test_t066_world_shot_reframes_only_to_cameras_its_scene_has():
    shot = {"id": 1, "line_id": 1, "engine": "3d", "location": "world", "camera": "pushin", "start": 0, "seconds": 3,
            "subject": "the cloud and the falling raindrop", "prompt": "", "ref_image": None, "headline": None,
            "kit_params": kp(time_of_day="day", notes="scene: sky_weather; weather: rain")}
    assert "overhead" not in sb.scene_cameras(shot) and "pov" not in sb.scene_cameras(shot)
    s, c = sb.apply_fix(shot, "dolly -0.4: pull back")
    assert s["camera"] in ("wide", "low") and c["swamped"]


def test_t066_repeat_escalation_order_camera_then_card_and_other_directives_untouched():
    shot = make_spec()["shots"][0]                                             # office wide, a person
    a1 = {"attempt": 1, "shot": shot, "verdict": {"fix_note": "dolly -0.4: pull back"}}
    s2, c1 = sb.apply_fix(shot, "dolly -0.4: pull back", history=[{**a1, "change": None}])
    assert c1["param"] == "kit_params.camera_offset.dolly"                     # the first time: applied as before
    a1["change"] = c1
    a2 = {"attempt": 2, "shot": s2, "verdict": {"fix_note": "dolly -0.4: still too close"}, "change": None}
    s3, c2 = sb.apply_fix(s2, "dolly -0.4: still too close", history=[a1, a2], last=False)
    assert c2["escalation"] == "camera" and s3["camera"] == "low" and s3["kit_params"]["camera_offset"] is None
    a2["change"] = c2
    a3 = {"attempt": 3, "shot": s3, "verdict": {"fix_note": "dolly -0.4: again"}, "change": None}
    s4, c3 = sb.apply_fix(s3, "dolly -0.4: again", history=[a1, a2, a3], last=True)
    assert c3["param"] == "kit_params.camera_offset.dolly"                     # after a camera switch dolly is new again
    s3b, c2b = sb.apply_fix(s2, "pan +5: aim right", history=[a1, a2])
    assert c2b["param"] == "kit_params.camera_offset.pan"                      # a different directive: applied
    # a repeated hide is left to the T-037 no-op stop, not escalated
    h1 = {"attempt": 1, "shot": shot, "verdict": {"fix_note": "hide mug: clutter"}, "change": {"param": "kit_params.props_off", "source": "fix_note"}}
    hs = copy.deepcopy(shot)
    hs["kit_params"]["props_off"] = ["mug"]
    _, c = sb.apply_fix(hs, "hide mug: clutter", history=[h1, {"attempt": 2, "shot": hs, "verdict": {"fix_note": "hide mug: clutter"}, "change": None}])
    assert c.get("escalation") is None


def test_t066_critic_prompt_says_dolly_does_nothing_on_pushin_and_stays_parseable():
    p = critic_mod.system_prompt()
    assert "on a `pushin` shot" in p and "`camera wide`" in p and "`camera closeup`" in p
    assert "Never give the same directive" in p
    shot = pushin_spec()["shots"][0]
    assert sb.parse_fix("camera wide: the push-in ends on an empty counter", shot) == {"kind": "camera", "value": "wide"}
    assert sb.parse_fix("camera closeup: the push-in loses the phone", shot) == {"kind": "camera", "value": "closeup"}

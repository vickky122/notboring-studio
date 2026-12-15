"""T-055: the own-voice API. Fake recorder, fake model: no microphone, no mlx, no real voice.
The enrolment folder is a tmp folder (myvoice.MYVOICE_DIR is patched), never jobs/_myvoice."""
import json
import math
import os
import sys
import threading
import time
import wave
from array import array
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import myvoice_api as api, pipeline, providers  # noqa: E402
from studio.providers import myvoice  # noqa: E402
from tests.test_myvoice import FakeModel, enrol  # noqa: E402

LOCAL = ("127.0.0.1", 50123)
SR = myvoice.SAMPLE_RATE


def tone(seconds=0.5, amp=9000, hz=220.0) -> bytes:
    return array("h", [int(amp * math.sin(2 * math.pi * hz * i / SR)) for i in range(int(seconds * SR))]).tobytes()


class FakeMic:
    """Stands in for record_pcm. Never opens an audio device."""

    def __init__(self):
        self.calls, self.pcm, self.error = [], None, None
        self.gate = None          # a threading.Event: record() waits for it (to test "busy")
        self.started = threading.Event()

    def __call__(self, seconds, script=""):
        self.calls.append((seconds, script))
        self.started.set()
        if self.gate is not None:
            assert self.gate.wait(10)
        if self.error:
            raise self.error
        return self.pcm if self.pcm is not None else tone(hz=200.0 + 40 * len(self.calls))


@pytest.fixture
def d(tmp_path):
    return tmp_path / "_myvoice"


@pytest.fixture
def model(tmp_path, monkeypatch, d):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "jobs" / "_cache"))
    monkeypatch.setenv("AUTEUR_PIPELINE", "stub")
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "0.01")
    monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", "1")
    for k in ("MYVOICE_EMOTION", "MYVOICE_FAKE_RECORDER", "VOICE_PROVIDER", "STUB_AGENTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(myvoice, "MYVOICE_DIR", d)
    m = FakeModel()
    monkeypatch.setattr(myvoice, "_model", lambda: m)
    return m


def make_client(mic, client=LOCAL, base_url="http://127.0.0.1:8000", fixture=False):
    from studio.main import create_app
    app = create_app()
    app.dependency_overrides[api.get_recorder] = lambda: api.Recorder(mic, fixture=fixture, source="test-fake")
    return TestClient(app, client=client, base_url=base_url)


@pytest.fixture
def mic():
    return FakeMic()


@pytest.fixture
def client(model, mic, tmp_path):
    with make_client(mic) as c:
        c.tmp = tmp_path
        yield c


def read_events(client, film_id):
    evs = []
    with client.stream("GET", f"/films/{film_id}/events") as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                evs.append(json.loads(line[5:].strip()))
    return evs


def enrol_through_api(client, name="Asha Rao"):
    start = client.post("/myvoice/enrol/start", json={"name": name})
    assert start.status_code == 200, start.text
    for step in ("consent", "reference"):
        r = client.post("/myvoice/enrol/record", json={"step": step})
        assert r.status_code == 200 and r.json()["ok"] is True, r.text
    fin = client.post("/myvoice/enrol/finish")
    assert fin.status_code == 200, fin.text
    return start.json(), fin.json()


# ---------------------------------------------------------------- status, enrol, revoke

def test_status_before_and_after_enrolment(client, d, monkeypatch):
    monkeypatch.setattr(api, "engine_available", lambda: True)
    s = client.get("/myvoice").json()
    assert s == {"available": True, "enrolled": False, "speaker": None, "created": None,
                 "emotion_modes": ["flat", "natural", "story", "lively"], "default_emotion": "natural"}
    enrol_through_api(client)
    monkeypatch.setenv("MYVOICE_EMOTION", "lively")
    s = client.get("/myvoice").json()
    assert set(s) == {"available", "enrolled", "speaker", "created", "emotion_modes", "default_emotion"}
    assert s["enrolled"] is True and s["speaker"] == "Asha Rao" and s["default_emotion"] == "lively"
    assert s["created"] == json.loads((d / "consent.json").read_text())["enrolled_at"]
    monkeypatch.setattr(api, "engine_available", lambda: False)
    assert client.get("/myvoice").json()["available"] is False


def test_enrol_flow_writes_a_self_only_consent_with_hashes(client, mic, d):
    import hashlib
    start, fin = enrol_through_api(client, name="  Asha   Rao ")
    assert set(start) == {"sentence", "nonce", "consent_seconds", "reference_seconds", "reference_prompt"}
    assert len(start["nonce"]) == 6 and start["nonce"].isdigit()
    assert "I, Asha Rao, consent" in start["sentence"] and " ".join(start["nonce"]) in start["sentence"]
    assert start["consent_seconds"] == 14 and start["reference_seconds"] == 12
    assert start["reference_prompt"] == api.PASSAGE
    assert fin == {"enrolled": True}
    assert mic.calls == [(14.0, start["sentence"]), (12.0, api.PASSAGE)]   # the server chose what to record
    meta = json.loads((d / "consent.json").read_text())
    assert meta["scope"] == "self-only" and meta["speaker"] == "Asha Rao" and meta["test_fixture"] is False
    assert meta["nonce"] == start["nonce"] and meta["consent_sentence"] == start["sentence"]
    for key, name in (("consent_sha256", "consent.wav"), ("ref_sha256", "ref.wav")):
        assert meta[key] == hashlib.sha256((d / name).read_bytes()).hexdigest()
    with wave.open(str(d / "ref.wav"), "rb") as w:
        assert w.getframerate() == SR and w.readframes(w.getnframes()) == tone(hz=280.0)
    assert myvoice.check_consent().speaker == "Asha Rao"       # the provider's own gate accepts it
    assert client.post("/myvoice/enrol/finish").status_code == 409   # the session is used up


def test_record_reports_level_and_drops_a_quiet_clip(client, mic):
    client.post("/myvoice/enrol/start", json={"name": "Asha"})
    r = client.post("/myvoice/enrol/record", json={"step": "consent"}).json()
    assert set(r) == {"ok", "seconds", "peak", "too_quiet", "snr_db", "noisy"}
    assert r["ok"] is True and r["too_quiet"] is False and r["seconds"] == 0.5 and 0.25 < r["peak"] < 0.3
    mic.pcm = bytes(SR)                                     # silence: a muted microphone
    r = client.post("/myvoice/enrol/record", json={"step": "reference"}).json()
    assert r == {"ok": False, "seconds": 0.5, "peak": 0.0, "too_quiet": True, "snr_db": 0.0, "noisy": False}
    fin = client.post("/myvoice/enrol/finish")
    assert fin.status_code == 409 and "reference" in fin.json()["detail"]
    mic.pcm = None
    assert client.post("/myvoice/enrol/record", json={"step": "reference"}).json()["ok"] is True
    assert client.post("/myvoice/enrol/finish").json() == {"enrolled": True}


def test_409_without_a_session_and_422_on_bad_bodies(client, mic):
    r = client.post("/myvoice/enrol/record", json={"step": "consent"})
    assert r.status_code == 409 and "start" in r.json()["detail"]
    assert client.post("/myvoice/enrol/finish").status_code == 409
    assert mic.calls == []
    for body in ({}, {"name": ""}, {"name": "   "}, {"name": "x" * 81}, {"name": "a\x00b"}):
        assert client.post("/myvoice/enrol/start", json=body).status_code == 422
    client.post("/myvoice/enrol/start", json={"name": "Asha"})
    for body in ({}, {"step": "upload"}, {"step": "consent ", "audio": "AAAA"}):
        assert client.post("/myvoice/enrol/record", json=body).status_code == 422
    assert mic.calls == []


def test_session_expires(client, mic, monkeypatch):
    client.post("/myvoice/enrol/start", json={"name": "Asha"})
    monkeypatch.setattr(api, "SESSION_SECONDS", -1)
    r = client.post("/myvoice/enrol/record", json={"step": "consent"})
    assert r.status_code == 409 and "start again" in r.json()["detail"] and mic.calls == []


def test_one_enrolment_at_a_time_409_while_recording(client, mic, d):
    client.post("/myvoice/enrol/start", json={"name": "Asha"})
    mic.gate = threading.Event()
    out = {}
    t = threading.Thread(target=lambda: out.update(r=client.post("/myvoice/enrol/record", json={"step": "consent"})))
    t.start()
    try:
        assert mic.started.wait(10)
        # the event loop is free while the microphone records (worker thread), and everything else is busy
        assert client.get("/myvoice").status_code == 200
        for method, path, body in (("POST", "/myvoice/enrol/start", {"name": "Someone Else"}),
                                   ("POST", "/myvoice/enrol/record", {"step": "reference"}),
                                   ("POST", "/myvoice/enrol/finish", None),
                                   ("DELETE", "/myvoice", None)):
            r = client.request(method, path, json=body)
            assert r.status_code == 409 and "recording" in r.json()["detail"], (path, r.text)
    finally:
        mic.gate.set()
        t.join(10)
    assert out["r"].status_code == 200 and out["r"].json()["ok"] is True
    assert len(mic.calls) == 1
    mic.gate = None
    assert client.post("/myvoice/enrol/record", json={"step": "reference"}).status_code == 200
    assert client.post("/myvoice/enrol/finish").json() == {"enrolled": True}
    assert json.loads((d / "consent.json").read_text())["speaker"] == "Asha"


def test_recorder_failure_is_a_503_and_frees_the_microphone(client, mic):
    client.post("/myvoice/enrol/start", json={"name": "Asha"})
    mic.error = OSError("no input device")
    r = client.post("/myvoice/enrol/record", json={"step": "consent"})
    assert r.status_code == 503 and "no input device" in r.json()["detail"]
    mic.error = None
    assert client.post("/myvoice/enrol/record", json={"step": "consent"}).status_code == 200


def test_revoke_deletes_enrolment_cache_and_previews(client, d, tmp_path):
    enrol_through_api(client)
    p = client.post("/myvoice/preview", json={"text": "Hello there.", "lang": "en"}).json()
    wav = tmp_path / "jobs" / p["audio_url"].removeprefix("/jobs/")
    cached = [x for x in (tmp_path / "jobs" / "_cache").rglob("*.wav")]
    assert wav.is_file() and len(cached) == 1
    assert client.delete("/myvoice").json() == {"enrolled": False}
    assert not d.exists() and not wav.exists() and not cached[0].exists()
    assert client.get("/myvoice").json()["enrolled"] is False
    assert client.get(p["audio_url"]).status_code == 404
    assert client.delete("/myvoice").json() == {"enrolled": False}       # nothing to revoke: still fine
    assert client.post("/myvoice/preview", json={"text": "Hello"}).status_code == 409


# ---------------------------------------------------------------- preview

def test_preview_speaks_through_the_gate_and_is_served(client, model, d, tmp_path, monkeypatch):
    r = client.post("/myvoice/preview", json={"text": "Hello", "lang": "en"})
    assert r.status_code == 409 and "enrol" in r.json()["detail"] and model.calls == []
    enrol_through_api(client)
    monkeypatch.setenv("MYVOICE_EMOTION", "flat")
    r = client.post("/myvoice/preview", json={"text": "  Nobody knows!  ", "lang": "hi", "emotion": "lively"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"audio_url", "seconds"} and body["seconds"] == 0.1
    name = body["audio_url"].removeprefix("/jobs/previews/")
    assert body["audio_url"].startswith("/jobs/previews/") and len(name) == 36 and name.endswith(".wav")
    call = model.calls[-1]
    assert call["text"] == "Nobody knows!" and call["lang"] == "hi"
    assert call["ref"] == myvoice.conditioning_wav((d / "ref.wav").read_bytes(), (d / "consent.wav").read_bytes())                    # only the enrolled reference
    assert call["exaggeration"] == myvoice.line_params("Nobody knows!", "lively")["exaggeration"]
    assert os.environ["MYVOICE_EMOTION"] == "flat"                         # the env is not how it got there
    got = client.get(body["audio_url"])
    assert got.status_code == 200 and got.content[:4] == b"RIFF"
    # no emotion in the request = the server's default mode (here the env says flat)
    client.post("/myvoice/preview", json={"text": "Nobody knows!"})
    assert model.calls[-1]["exaggeration"] == myvoice.line_params("Nobody knows!", "flat")["exaggeration"]
    # tampering with the reference after enrolment: the gate refuses, nothing is spoken
    n = len(model.calls)
    (d / "ref.wav").write_bytes(b"someone else")
    r = client.post("/myvoice/preview", json={"text": "A new line."})
    assert r.status_code == 409 and "ref.wav" in r.json()["detail"] and len(model.calls) == n


def test_preview_text_cap_and_bad_fields(client, model):
    enrol(myvoice.MYVOICE_DIR)
    assert client.post("/myvoice/preview", json={"text": "x" * 200}).status_code == 200
    for body in ({"text": "x" * 201}, {"text": ""}, {"text": "   "}, {}, {"text": "hi", "lang": "fr"},
                 {"text": "hi", "emotion": "screaming"}):
        assert client.post("/myvoice/preview", json=body).status_code == 422, body
    assert len(model.calls) == 1


def test_preview_engine_failure_is_a_503(client, model, monkeypatch):
    enrol(myvoice.MYVOICE_DIR)

    def boom():
        raise myvoice.ProviderError("mlx-audio is not installed")
    monkeypatch.setattr(myvoice, "_model", boom)
    r = client.post("/myvoice/preview", json={"text": "Hello"})
    assert r.status_code == 503 and "mlx-audio" in r.json()["detail"]


def test_previews_older_than_an_hour_are_deleted(client, tmp_path):
    enrol(myvoice.MYVOICE_DIR)
    first = client.post("/myvoice/preview", json={"text": "One."}).json()["audio_url"]
    old = tmp_path / "jobs" / first.removeprefix("/jobs/")
    recent = old.with_name("recent.wav")
    recent.write_bytes(old.read_bytes())
    os.utime(old, (time.time() - 3700,) * 2)
    os.utime(recent, (time.time() - 3000,) * 2)
    second = client.post("/myvoice/preview", json={"text": "Two."}).json()["audio_url"]
    assert not old.exists() and recent.exists()
    assert first != second and (tmp_path / "jobs" / second.removeprefix("/jobs/")).is_file()


def test_static_route_hides_underscore_folders_and_guards_previews(client, mic, tmp_path):
    enrol(tmp_path / "jobs" / "_myvoice")
    (tmp_path / "jobs" / "_cache").mkdir(parents=True, exist_ok=True)
    (tmp_path / "jobs" / "_cache" / "x.wav").write_bytes(b"RIFF")
    for path in ("/jobs/_myvoice/ref.wav", "/jobs/_myvoice/consent.json", "/jobs/_cache/x.wav",
                 "/jobs//_myvoice/ref.wav", "/jobs/previews/../_myvoice/ref.wav"):
        assert client.get(path).status_code == 404, path
    enrol(myvoice.MYVOICE_DIR)
    url = client.post("/myvoice/preview", json={"text": "Hello"}).json()["audio_url"]
    assert client.get(url).status_code == 200
    with make_client(mic, client=("192.168.1.20", 4000)) as far:
        assert far.get(url).status_code == 403                      # the cloned voice stays on this machine


# ---------------------------------------------------------------- localhost only

ROUTES = [("GET", "/myvoice", None), ("POST", "/myvoice/enrol/start", {"name": "Mallory"}),
          ("POST", "/myvoice/enrol/record", {"step": "consent"}), ("POST", "/myvoice/enrol/finish", None),
          ("DELETE", "/myvoice", None), ("POST", "/myvoice/preview", {"text": "Hello"})]


@pytest.mark.parametrize("peer,base_url,headers", [
    (("192.168.1.20", 4000), "http://127.0.0.1:8000", {}),               # another machine
    (("testclient", 50000), "http://127.0.0.1:8000", {}),                # not an address at all
    (LOCAL, "http://studio.example.com", {}),                            # a tunnel / rebound DNS name
    (LOCAL, "http://127.0.0.1:8000", {"x-forwarded-for": "127.0.0.1"}),   # behind a local proxy
    (LOCAL, "http://127.0.0.1:8000", {"origin": "https://evil.example"}),  # another site's page in the local browser
    (LOCAL, "http://127.0.0.1:8000", {"origin": "null"}),
])
def test_every_route_is_403_unless_local(model, mic, d, peer, base_url, headers):
    enrol(d)
    with make_client(mic, client=peer, base_url=base_url) as c:
        for method, path, body in ROUTES:
            r = c.request(method, path, json=body, headers=headers)
            assert r.status_code == 403 and "this machine" in r.json()["detail"], (path, r.text)
        r = c.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice"}, headers=headers)
        assert r.status_code == 403
        # films that do not ask for the own voice are served to anyone, as before
        assert c.post("/films", json={"prompt": "x", "tier": "draft"}, headers=headers).status_code == 201
        assert c.post("/films", json={"prompt": "x", "tier": "draft", "voice": "default"},
                      headers=headers).status_code == 201
    assert mic.calls == [] and model.calls == [] and (d / "consent.json").is_file()


@pytest.mark.parametrize("peer,base_url,headers", [
    (("127.0.0.1", 1), "http://localhost:8000", {"origin": "http://localhost:8000"}),
    (("::1", 1), "http://[::1]:8000", {}),
    (("::ffff:127.0.0.1", 1), "http://127.0.0.1", {"origin": "http://127.0.0.1:8000"}),
])
def test_local_spellings_are_accepted(model, mic, peer, base_url, headers):
    with make_client(mic, client=peer, base_url=base_url) as c:
        assert c.get("/myvoice", headers=headers).status_code == 200


def test_no_route_takes_audio():
    """The consent design: nothing under /myvoice accepts a file, bytes or a path."""
    from studio.main import create_app
    spec = create_app().openapi()
    seen = set()
    for path, ops in spec["paths"].items():
        if not path.startswith("/myvoice"):
            continue
        for method, op in ops.items():
            seen.add((method.upper(), path))
            content = (op.get("requestBody") or {}).get("content") or {}
            assert set(content) <= {"application/json"}, (path, content)
    assert seen == {(m, p) for m, p, _ in ROUTES}
    schemas = spec["components"]["schemas"]
    assert set(schemas["StartBody"]["properties"]) == {"name"}
    assert set(schemas["RecordBody"]["properties"]) == {"step"}
    assert set(schemas["PreviewBody"]["properties"]) == {"text", "lang", "emotion"}


# ---------------------------------------------------------------- the fake-recorder flag

def test_fake_recorder_needs_all_three_flags_and_never_falls_back_to_the_mic(monkeypatch):
    for k in ("MYVOICE_FAKE_RECORDER", "STUB_AGENTS", "MYVOICE_ALLOW_FIXTURE"):
        monkeypatch.delenv(k, raising=False)
    real = api.get_recorder()
    assert real.record is api.record_pcm and real.fixture is False and real.source == "live-microphone"
    monkeypatch.setenv("STUB_AGENTS", "1")                    # a stub run alone is still the real microphone
    monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", "1")
    assert api.get_recorder().record is api.record_pcm
    monkeypatch.setattr(api, "say_pcm", lambda text: b"said:" + text.encode())
    monkeypatch.setattr(api, "record_pcm", lambda *a, **k: pytest.fail("the microphone was opened"))
    for stub, allow in (("", ""), ("1", ""), ("", "1"), ("0", "1")):
        monkeypatch.setenv("MYVOICE_FAKE_RECORDER", "1")
        monkeypatch.setenv("STUB_AGENTS", stub)
        monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", allow)
        rec = api.get_recorder()
        assert rec.fixture is True
        with pytest.raises(myvoice.ProviderError, match="STUB_AGENTS=1 and MYVOICE_ALLOW_FIXTURE=1"):
            rec.record(1.0, "hello")
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", "1")
    rec = api.get_recorder()
    assert rec.fixture is True and rec.record(14.0, "the sentence") == b"said:the sentence"


def test_fixture_recorder_marks_the_enrolment_and_never_replaces_a_real_one(model, mic, d, monkeypatch):
    with make_client(mic, fixture=True) as c:
        enrol_through_api(c, name="Asha Rao")
        meta = json.loads((d / "consent.json").read_text())
        assert meta["test_fixture"] is True and meta["speaker"] == api.FIXTURE_SPEAKER
        assert c.get("/myvoice").json()["speaker"] == api.FIXTURE_SPEAKER
        monkeypatch.delenv("MYVOICE_ALLOW_FIXTURE")           # a normal run: the gate refuses a fixture
        assert c.get("/myvoice").json()["enrolled"] is False
        assert c.post("/myvoice/preview", json={"text": "Hello"}).status_code == 409
        assert c.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice"}).status_code == 409
        monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", "1")
        enrol(d, test_fixture=False, speaker="A Real Person")
        before = (d / "ref.wav").read_bytes()
        c.post("/myvoice/enrol/start", json={"name": "Asha"})
        for step in ("consent", "reference"):
            c.post("/myvoice/enrol/record", json={"step": step})
        r = c.post("/myvoice/enrol/finish")
        assert r.status_code == 409 and "real enrolment" in r.json()["detail"]
        assert (d / "ref.wav").read_bytes() == before


def test_cli_and_api_share_the_recording_code():
    import importlib.util
    spec = importlib.util.spec_from_file_location("enrol_myvoice_shared", ROOT / "scripts" / "enrol_myvoice.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.record_pcm is api.record_pcm and mod.save is api.write_enrolment
    assert mod.remove_enrolment is api.remove_enrolment and mod.consent_sentence is api.consent_sentence
    assert "sounddevice" not in (ROOT / "scripts" / "enrol_myvoice.py").read_text()


# ---------------------------------------------------------------- POST /films: voice + emotion

def test_film_request_fields_validation_and_409(client, d):
    r = client.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice"})
    assert r.status_code == 409 and "enrol" in r.json()["detail"]
    assert not (client.tmp / "jobs").exists() or not [p for p in (client.tmp / "jobs").iterdir()
                                                       if not p.name.startswith("_")]   # no film was created
    for extra in ({"voice": "someone"}, {"voice": ""}, {"emotion": "angry"}, {"voice": "myvoice", "emotion": 3}):
        assert client.post("/films", json={"prompt": "x", "tier": "draft", **extra}).status_code == 422
    enrol(d)
    r = client.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice"})
    assert r.status_code == 201 and r.json()["voice"] == "myvoice" and r.json()["emotion"] == "natural"
    r = client.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice", "emotion": "lively"})
    assert r.status_code == 201 and r.json()["emotion"] == "lively"
    (d / "consent.json").write_text(json.dumps({**json.loads((d / "consent.json").read_text()), "scope": "anyone"}))
    r = client.post("/films", json={"prompt": "x", "tier": "draft", "voice": "myvoice"})
    assert r.status_code == 409 and "scope" in r.json()["detail"]


def shape(events):
    return [(e["step"], e["status"], json.dumps(e["data"], sort_keys=True).replace(e["film_id"], "ID"))
            for e in events]


def test_default_film_response_and_events_unchanged(client):
    """Without the new fields (and with voice "default") the response keys and the event stream are
    what they were before T-055."""
    plain = client.post("/films", json={"prompt": "tatkal", "tier": "draft"})
    assert plain.status_code == 201 and set(plain.json()) == {"id", "events", "tier"}
    a = read_events(client, plain.json()["id"])
    steps = ["writer", "voice", "director", "scenes", "critic", "editor"]
    assert [e["step"] for e in a if e["status"] == "done"] == steps + ["film"]
    for e in a:
        assert set(e) == {"film_id", "step", "status", "seconds", "cost_inr", "data"}
    explicit = client.post("/films", json={"prompt": "tatkal", "tier": "draft", "voice": "default",
                                           "emotion": "lively"})
    assert explicit.status_code == 201 and set(explicit.json()) == {"id", "events", "tier"}
    assert shape(read_events(client, explicit.json()["id"])) == shape(a)


@pytest.fixture
def live(model, mic, tmp_path, monkeypatch):
    """The live pipeline with stub agents, stopped right after Voice (the Director raises)."""
    monkeypatch.setenv("AUTEUR_PIPELINE", "live")
    monkeypatch.delenv("AUTEUR_STEP_SECONDS")
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setenv("VOICE_PROVIDER", "say")

    def stop(*a, **k):
        raise RuntimeError("stop after voice")
    monkeypatch.setattr(pipeline, "do_director", stop)
    with make_client(mic) as c:
        c.tmp = tmp_path
        yield c


def voice_event(client, body):
    r = client.post("/films", json={"prompt": "Why is my refund late?", "tier": "draft", **body})
    assert r.status_code == 201, r.text
    evs = read_events(client, r.json()["id"])
    assert evs[-1]["step"] == "film" and "stop after voice" in json.dumps(evs[-1]["data"])
    done = [e for e in evs if e["step"] == "voice" and e["status"] == "done"]
    assert len(done) == 1, evs
    return done[0]["data"]["voice"], evs


def test_film_in_own_voice_is_labelled_and_uses_its_own_emotion(live, model, d, monkeypatch):
    enrol(d)
    monkeypatch.setenv("MYVOICE_EMOTION", "flat")
    voice, _ = voice_event(live, {"voice": "myvoice", "emotion": "lively"})   # VOICE_PROVIDER says "say"
    assert voice["provider"] == "myvoice" and voice["cloned_voice"] is True
    assert voice["label"] == myvoice.FILM_LABEL == "AI-generated · AI voice, cloned with consent"
    assert voice["note"] == myvoice.NOTE and voice["fallback"] is None and voice["line_fallbacks"] == []
    assert model.calls and len(model.calls) == len(voice["lines"])
    for call in model.calls:
        assert call["ref"] == myvoice.conditioning_wav((d / "ref.wav").read_bytes(), (d / "consent.wav").read_bytes())
        want = myvoice.line_params(call["text"], "lively")
        assert {k: call[k] for k in want} == want
    assert os.environ["MYVOICE_EMOTION"] == "flat"
    # the next film, with no emotion of its own, gets the server's mode: nothing leaked from the last one
    model.calls.clear()
    voice, _ = voice_event(live, {"voice": "myvoice"})
    assert voice["cloned_voice"] is True and model.calls
    for call in model.calls:
        want = myvoice.line_params(call["text"], "flat")
        assert {k: call[k] for k in want} == want


def test_two_films_at_once_keep_their_own_emotion(model, d):
    enrol(d)
    a = pipeline.make_voice_provider("myvoice", "draft", "a", emotion="lively")
    b = pipeline.make_voice_provider("myvoice", "draft", "b", emotion="flat")
    c = pipeline.make_voice_provider("myvoice", "draft", "c")
    assert (a.primary.mode(), b.primary.mode(), c.primary.mode()) == ("lively", "flat", "natural")
    assert len({a.primary.cache_namespace(), b.primary.cache_namespace(), c.primary.cache_namespace()}) == 3
    for p in (a, b, c, a):
        p.synth("Nobody knows!", "", "en")
    got = [x["exaggeration"] for x in model.calls]                 # the 4th call is a cache hit
    assert got == [myvoice.line_params("Nobody knows!", m)["exaggeration"] for m in ("lively", "flat", "natural")]
    assert "MYVOICE_EMOTION" not in os.environ
    assert pipeline.make_voice_provider("say", "draft", "d", emotion="lively").primary.name == "say"


def test_default_film_on_the_live_pipeline_is_called_as_before(live, model, d, tmp_path, monkeypatch):
    """No fields: make_voice_provider gets the same three positional arguments as before T-055 (the
    3-argument fakes in the other test files prove the same), VOICE_PROVIDER decides, no cloned keys."""
    from tests.test_pipeline import ToneVoice
    enrol(d)
    seen = []

    def fake(name, tier, film_id):
        seen.append(name)
        return ToneVoice(tmp_path)
    monkeypatch.setattr(pipeline, "make_voice_provider", fake)
    voice, evs = voice_event(live, {})
    assert seen == ["say"] and model.calls == []
    assert set(voice) == {"provider", "total_seconds", "lines", "voice_url", "shorten_rounds", "line_fallbacks",
                          "fallback"}
    monkeypatch.setenv("VOICE_PROVIDER", "myvoice")              # the env still works without the fields...
    live.app.state.voice_name = None
    voice_event(live, {})
    assert seen == ["say", "myvoice"]
    monkeypatch.setattr(providers, "default_voice_name", lambda: "say")
    voice_event(live, {"voice": "default"})                      # ...and "default" is never the clone
    assert seen == ["say", "myvoice", "say"]

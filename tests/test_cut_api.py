"""T-064: the editor routes (/footage, /cuts). Synthetic clips only, a temporary jobs folder, no model call:
STUB_AGENTS=1 or a mocked llm.complete. Nothing here touches jobs/_myvoice."""
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import cut, cut_api, llm  # noqa: E402

LOCAL = ("127.0.0.1", 50000)
BASE = "http://127.0.0.1:8000"


def ff(*args):
    subprocess.run(["ffmpeg", "-y", "-v", "error", *map(str, args)], check=True)


def clip(path: Path, size="640x360", seconds=2.0, freq=440):
    path.parent.mkdir(parents=True, exist_ok=True)
    ff("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=24", "-f", "lavfi", "-i", f"sine=f={freq}:r=48000",
       "-t", seconds, "-ac", "1", "-pix_fmt", "yuv420p", "-shortest", path)
    return path


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    return {"land": clip(d / "land.mp4"), "port": clip(d / "port.mov", "360x640", 1.5, 300)}


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    root.mkdir()
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(root))
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_PIPELINE", "stub")
    monkeypatch.setenv("STUB_AGENTS", "1")
    cut_api._cuts.clear()
    return root


def make_client(client=LOCAL, base_url=BASE):
    from studio.main import create_app
    return TestClient(create_app(), client=client, base_url=base_url)


@pytest.fixture
def client(jobs):
    with make_client() as c:
        yield c


def upload(c, path: Path, name=None, **kw):
    with open(path, "rb") as fh:
        return c.post("/footage", files={"file": (name or path.name, fh, "video/mp4")}, **kw)


def wait_cut(c, cut_id, timeout=120):
    t0 = time.time()
    while time.time() - t0 < timeout:
        s = c.get(f"/cuts/{cut_id}").json()
        if s["status"] != "running":
            return s
        time.sleep(0.2)
    raise AssertionError("cut did not finish")


# ---------------------------------------------------------------- local only

@pytest.mark.parametrize("peer,base_url,headers", [
    (("192.168.1.20", 4000), BASE, {}),
    (LOCAL, "http://studio.example.com", {}),
    (LOCAL, BASE, {"x-forwarded-for": "8.8.8.8"}),
    (LOCAL, BASE, {"origin": "http://evil.example"}),
])
def test_every_editor_route_is_403_unless_local(jobs, clips, peer, base_url, headers):
    with make_client(client=peer, base_url=base_url) as c:
        for method, path, kw in [("GET", "/footage", {}), ("GET", "/footage/a.mp4/poster", {}),
                                 ("POST", "/footage", {"content": b"x"}), ("GET", "/cuts/cut_x", {}),
                                 ("POST", "/cuts", {"json": {"name": "x", "segments": [{"source": "a"}]}})]:
            r = c.request(method, path, headers=headers, **kw)
            assert r.status_code == 403 and "this machine" in r.json()["detail"], (path, r.text)
    assert not (jobs / "_footage").exists()


# ---------------------------------------------------------------- footage

def test_upload_lists_and_serves_a_poster(client, jobs, clips):
    assert client.get("/footage").json()["items"] == []
    r = upload(client, clips["land"], name="My Clip (1).MP4")
    assert r.status_code == 201, r.text
    item = r.json()
    assert item["name"] == "My_Clip_1.mp4" and item["source"] == "_footage/My_Clip_1.mp4" and item["kind"] == "real"
    assert abs(item["seconds"] - 2.0) < 0.2 and item["size"] == clips["land"].stat().st_size
    assert (jobs / "_footage" / "My_Clip_1.mp4").read_bytes() == clips["land"].read_bytes()
    again = upload(client, clips["land"], name="My Clip (1).MP4").json()
    assert again["name"] == "My_Clip_1_2.mp4"                       # never overwrites
    names = [i["name"] for i in client.get("/footage").json()["items"]]
    assert sorted(names) == ["My_Clip_1.mp4", "My_Clip_1_2.mp4"]
    p = client.get(item["poster_url"])
    assert p.status_code == 200 and p.headers["content-type"] == "image/jpeg" and p.content[:2] == b"\xff\xd8"
    assert not list((jobs / "_footage").glob(".upload_*"))          # no temp file left
    assert client.get("/jobs/_footage/My_Clip_1.mp4").status_code == 404    # the raw clip is not served


def test_upload_refuses_wrong_type_too_big_and_non_video(client, jobs, clips, tmp_path, monkeypatch):
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    assert upload(client, txt).status_code == 415
    assert upload(client, clips["land"], name="evil.mp4.exe").status_code == 415
    fake = tmp_path / "fake.mp4"
    fake.write_bytes(b"this is not a video" * 50)
    r = upload(client, fake)
    assert r.status_code == 400 and "not a video" in r.json()["detail"]
    assert client.post("/footage", content=b"raw bytes", headers={"content-type": "video/mp4"}).status_code == 415
    monkeypatch.setattr(cut_api, "MAX_UPLOAD_BYTES", 1000)
    assert upload(client, clips["land"]).status_code == 413
    left = [p.name for p in (jobs / "_footage").iterdir()] if (jobs / "_footage").exists() else []
    assert left == []                                               # nothing kept from any refused upload


def test_upload_name_cannot_leave_the_footage_folder(client, jobs, clips):
    r = upload(client, clips["land"], name="../../outside.mp4")
    assert r.status_code == 201 and r.json()["name"] == "outside.mp4"
    assert (jobs / "_footage" / "outside.mp4").is_file() and not (jobs.parent / "outside.mp4").exists()
    r = upload(client, clips["land"], name="..mp4")
    assert r.status_code == 201 and (jobs / "_footage" / r.json()["name"]).is_file()
    for bad in ("..%2F..%2Fsecret.mp4", ".posters", "nope.mp4", "a.txt"):
        assert client.get(f"/footage/{bad}/poster").status_code == 404


def test_footage_list_skips_symlinks_and_junk(client, jobs, clips, tmp_path):
    foot = jobs / "_footage"
    foot.mkdir()
    (foot / "link.mp4").symlink_to(clips["land"])
    (foot / "junk.mp4").write_bytes(b"nope")
    (foot / "readme.txt").write_text("x")
    clip(foot / "ok.mp4", seconds=1)
    assert [i["name"] for i in client.get("/footage").json()["items"]] == ["ok.mp4"]
    assert client.get("/footage/link.mp4/poster").status_code == 404


# ---------------------------------------------------------------- cuts

def test_cut_from_two_uploaded_clips(client, jobs, clips):
    a = upload(client, clips["land"]).json()
    b = upload(client, clips["port"]).json()
    r = client.post("/cuts", json={"name": "page_demo", "segments": [
        {"source": b["source"], "caption": "Hello"}, {"source": a["source"], "in": 0.5, "out": 1.5, "fit": "blur_pad"}]})
    assert r.status_code == 201, r.text
    assert r.json()["id"] == "cut_page_demo" and r.json()["status"] == "running"
    assert [s["source"] for s in r.json()["plan"]["segments"]] == ["_footage/port.mov", "_footage/land.mp4"]
    busy = client.post("/cuts", json={"name": "other", "segments": [{"source": a["source"]}]})
    assert busy.status_code == 409
    s = wait_cut(client, "cut_page_demo")
    assert s["status"] == "done", s
    assert s["video_url"] == "/jobs/cut_page_demo/final.mp4" and abs(s["seconds"] - 2.5) < 0.1
    assert abs(s["lufs"] - (-15.3)) <= 0.5 and s["real_seconds"] > 0 and s["ai_seconds"] == 0
    assert client.get(s["video_url"]).status_code == 200
    assert (jobs / "cut_page_demo" / "poster.jpg").read_bytes()[:2] == b"\xff\xd8"
    lib = client.get("/library").json()["items"]
    assert lib[0] == {"id": "cut_page_demo", "title": "Page Demo", "kind": "cut", "seconds": 2.5,
                      "video_url": "/jobs/cut_page_demo/final.mp4", "poster_url": "/jobs/cut_page_demo/poster.jpg"}
    cut_api._cuts.clear()                                           # after a restart the cut is read from disk
    disk = client.get("/cuts/cut_page_demo").json()
    assert disk["status"] == "done" and disk["plan"]["segments"][0]["source"] == "_footage/port.mov"
    # a finished cut can be a source of the next one (it is AI-or-mixed material from jobs/, kind ai)
    r = client.post("/cuts", json={"name": "again", "plan_only": True, "segments": [{"source": "cut_page_demo"}]})
    assert r.status_code == 201 and r.json()["status"] == "planned" and r.json()["plan"]["segments"][0]["kind"] == "ai"
    assert not (jobs / "cut_again").exists()


def test_cut_bad_input_is_400_and_nothing_runs(client, jobs, clips, tmp_path):
    a = upload(client, clips["land"]).json()
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(clips["land"].read_bytes())
    (jobs / "linkout").symlink_to(tmp_path, target_is_directory=True)
    (jobs / "_footage" / "out.mp4").symlink_to(secret)
    ok = {"source": a["source"]}
    cases = [
        {"name": "../x", "segments": [ok]}, {"name": "", "segments": [ok]}, {"segments": [ok]},
        {"name": "x", "segments": []}, {"name": "x"},
        {"name": "x", "segments": [{"source": "/etc/passwd"}]},
        {"name": "x", "segments": [{"source": "../secret.mp4"}]},
        {"name": "x", "segments": [{"source": "_footage/../../secret.mp4"}]},
        {"name": "x", "segments": [{"source": str(secret)}]},
        {"name": "x", "segments": [{"source": "_footage/out.mp4"}]},          # a symlink out of jobs/
        {"name": "x", "segments": [{"source": "linkout"}]},
        {"name": "x", "segments": [{"source": "_footage/missing.mp4"}]},
        {"name": "x", "segments": [{"source": a["source"], "in": 1.9, "out": 2.0}]},   # shorter than 0.2 s
        {"name": "x", "segments": [{"source": a["source"], "out": 99}]},
        {"name": "x", "segments": [{"source": a["source"], "fit": "stretch"}]},
        {"name": "x", "segments": [ok] * 13},
    ]
    for body in cases:
        r = client.post("/cuts", json=body)
        assert r.status_code == 400, (body, r.status_code, r.text)
    assert client.post("/cuts", content=b"not json").status_code == 422
    assert cut_api._cuts == {} and not (jobs / "cut_x").exists()
    for bad in ("cut_nope", "film1", "..", "cut_..%2Fx"):
        assert client.get(f"/cuts/{bad}").status_code == 404


def test_failed_render_reports_the_reason(client, jobs, clips):
    foot = jobs / "_footage"
    foot.mkdir()
    ff("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24", "-t", "1", "-pix_fmt", "yuv420p", foot / "silent.mp4")
    r = client.post("/cuts", json={"name": "quiet", "segments": [{"source": "_footage/silent.mp4"}]})
    assert r.status_code == 201
    s = wait_cut(client, "cut_quiet")
    assert s["status"] == "failed" and "silent" in s["error"] and s["video_url"] is None


def test_ask_path_stub_and_mocked_model(client, jobs, clips, monkeypatch):
    upload(client, clips["land"], name="knock.mp4")
    upload(client, clips["port"], name="reveal.mov")
    clip(jobs / "film1" / "final.mp4", "720x1280", 2)
    r = client.post("/cuts", json={"name": "asked", "plan_only": True, "films": ["film1"],
                                   "ask": "open with reveal, then film1, then knock"})
    assert r.status_code == 201, r.text
    plan = r.json()["plan"]
    assert [s["source"] for s in plan["segments"]] == ["_footage/reveal.mov", "film1", "_footage/knock.mp4"]
    assert [s["kind"] for s in plan["segments"]] == ["real", "ai", "real"] and plan["planned_by"] == "stub"
    assert cut_api._cuts == {}

    seen = {}

    def fake(**kw):
        seen.update(kw)
        return json.dumps({"dip_to_black": True, "segments": [
            {"source": "film1", "in": 0.5, "out": 1.5, "fit": None, "mute": None, "caption": None},
            {"source": "knock.mp4", "in": None, "out": 1.0, "fit": "blur_pad", "mute": None, "caption": "Knock"}]})
    monkeypatch.setattr(llm, "complete", fake)
    monkeypatch.setattr(llm, "use_stub", lambda client=None: False)
    r = client.post("/cuts", json={"name": "asked", "ask": "the film middle, then one second of the knock", "films": ["film1"]})
    assert r.status_code == 201, r.text
    assert "the film middle" in seen["text"] and "reveal.mov" in seen["text"]
    plan = r.json()["plan"]
    assert plan["dip_to_black"] is True and plan["segments"][1] == {
        "source": "_footage/knock.mp4", "out": 1.0, "fit": "blur_pad", "caption": "Knock", "kind": "real"}
    s = wait_cut(client, "cut_asked")
    assert s["status"] == "done" and s["plan"] == plan and s["ai_seconds"] > 0 and s["real_seconds"] > 0

    monkeypatch.setattr(llm, "complete", lambda **kw: json.dumps({"dip_to_black": False, "segments": [
        {"source": "/etc/passwd", "in": None, "out": None, "fit": None, "mute": None, "caption": None}]}))
    r = client.post("/cuts", json={"name": "bad", "ask": "x", "films": ["film1"]})
    assert r.status_code == 400 and "unknown file" in r.json()["detail"]
    for body in ({"name": "b", "ask": ""}, {"name": "b", "ask": "x", "films": ["../x"]},
                 {"name": "b", "ask": "x", "films": ["_footage/knock.mp4"]}, {"name": "b", "ask": "y" * 1001}):
        assert client.post("/cuts", json=body).status_code == 400, body


def test_cut_never_overwrites_an_existing_cut(client, jobs, clips):
    """Same name as a finished cut (e.g. a pre-made demo cut): 409, the old file is untouched."""
    a = upload(client, clips["land"]).json()
    d = jobs / "cut_keepme"
    d.mkdir()
    (d / "final.mp4").write_bytes(b"precious")
    r = client.post("/cuts", json={"name": "keepme", "segments": [{"source": a["source"]}]})
    assert r.status_code == 409 and "already exists" in r.text
    assert (d / "final.mp4").read_bytes() == b"precious"


def test_after_restart_a_cut_that_failed_its_checks_is_not_done(client, jobs):
    d = jobs / "cut_broken"
    d.mkdir()
    (d / "final.mp4").write_bytes(b"x")
    (d / "qc.json").write_text(json.dumps({"ok": False, "seconds": 8.3}))
    cut_api._cuts.clear()
    s = client.get("/cuts/cut_broken").json()
    assert s["status"] == "failed" and s["video_url"] is None and s["error"]
    d2 = jobs / "cut_nocheck"          # no qc.json at all: it never finished
    d2.mkdir()
    (d2 / "final.mp4").write_bytes(b"x")
    assert client.get("/cuts/cut_nocheck").json()["status"] == "failed"

import json
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

STEPS = ["writer", "voice", "director", "scenes", "critic", "editor"]


@pytest.fixture(autouse=True)
def stub_pipeline(monkeypatch):
    """Every test here exercises the bus with the 6-step stub, chosen explicitly (T-035 item 9):
    AUTEUR_STEP_SECONDS only sets the stub's delay."""
    monkeypatch.setenv("AUTEUR_PIPELINE", "stub")


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "test.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "0.01")
    from studio.main import create_app
    with TestClient(create_app()) as c:
        c.tmp = tmp_path
        yield c


def read_events(client, film_id):
    events = []
    with client.stream("GET", f"/films/{film_id}/events") as r:
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data:"):
                events.append(json.loads(line[5:].strip()))
    return events


def test_create_film_makes_job_dir_and_row(client):
    r = client.post("/films", json={"prompt": "why phones charge slow", "tier": "draft"})
    assert r.status_code == 201
    fid = r.json()["id"]
    assert (client.tmp / "jobs" / fid).is_dir()
    film = client.get(f"/films/{fid}").json()
    assert film["prompt"] == "why phones charge slow"
    assert film["tier"] == "draft"
    assert set(film) == {"id", "prompt", "tier", "status", "cost_inr", "started", "finished"}


def test_events_stream_six_steps_in_order(client):
    fid = client.post("/films", json={"prompt": "tatkal", "tier": "draft"}).json()["id"]
    events = read_events(client, fid)
    for ev in events:
        assert set(ev) == {"film_id", "step", "status", "seconds", "cost_inr", "data"}
        assert ev["film_id"] == fid
    done = [e["step"] for e in events if e["status"] == "done" and e["step"] != "film"]
    assert done == STEPS
    assert [e["step"] for e in events if e["status"] == "running"] == STEPS
    assert events[-1]["step"] == "film" and events[-1]["status"] == "done"
    film = client.get(f"/films/{fid}").json()
    assert film["status"] == "done" and film["finished"] is not None


def test_late_subscriber_gets_full_replay(client):
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    first = read_events(client, fid)
    second = read_events(client, fid)
    assert first == second


def test_bad_input_and_unknown_film(client):
    assert client.post("/films", json={"prompt": "", "tier": "draft"}).status_code == 422
    assert client.post("/films", json={"prompt": "x", "tier": "platinum"}).status_code == 422
    assert client.get("/films/nope").status_code == 404
    assert client.get("/films/nope/events").status_code == 404


def test_serves_web_dir_when_present(tmp_path, monkeypatch):
    web = tmp_path / "web"
    web.mkdir()
    (web / "index.html").write_text("<h1>Auteur</h1>")
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(web))
    from studio.main import create_app
    with TestClient(create_app()) as c:
        assert "Auteur" in c.get("/").text


def test_raising_step_ends_stream_with_film_failed(client, monkeypatch):
    from studio import events

    async def boom(film_id, step, delay):
        if step == "director":
            raise RuntimeError("director exploded")
        return {"stub": True}

    monkeypatch.setattr(events, "run_step", boom)
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    evs = read_events(client, fid)
    assert [e["step"] for e in evs if e["status"] == "done"] == ["writer", "voice"]
    failed = [e for e in evs if e["status"] == "failed"]
    assert [e["step"] for e in failed] == ["director", "film"]
    assert "director exploded" in failed[0]["data"]["error"]
    last = evs[-1]
    assert last["step"] == "film" and last["status"] == "failed"
    assert "director exploded" in last["data"]["error"] and last["data"]["step"] == "director"
    film = client.get(f"/films/{fid}").json()
    assert film["status"] == "failed" and film["finished"] is not None


def test_terminal_event_published_even_if_db_write_fails(client, monkeypatch):
    from studio import db
    real = db.update_film

    def flaky(film_id, path=None, **fields):
        if fields.get("status") in ("done", "failed"):
            raise RuntimeError("disk full")
        return real(film_id, path, **fields)

    monkeypatch.setattr(db, "update_film", flaky)
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    last = read_events(client, fid)[-1]
    assert last["step"] == "film" and last["status"] == "done"
    assert "disk full" in last["data"]["db_error"]


def test_events_after_restart_end_at_once(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "r.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "0.01")
    from studio.main import create_app
    with TestClient(create_app()) as c:
        fid = c.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
        assert read_events(c, fid)[-1]["status"] == "done"
    with TestClient(create_app()) as c:  # new process: empty in-memory bus
        evs = read_events(c, fid)
    assert len(evs) == 1
    ev = evs[0]
    assert set(ev) == {"film_id", "step", "status", "seconds", "cost_inr", "data"}
    assert ev["film_id"] == fid and ev["step"] == "film" and ev["status"] == "done"
    assert ev["data"]["from_db"] is True


def test_startup_fails_orphaned_running_films(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "o.db"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    from studio import db
    db.init_db()
    db.create_film("orphan", "x", "draft")
    db.update_film("orphan", status="running")
    from studio.main import create_app
    with TestClient(create_app()) as c:
        assert c.get("/films/orphan").json()["status"] == "failed"
        evs = read_events(c, "orphan")
    assert len(evs) == 1 and evs[0]["step"] == "film" and evs[0]["status"] == "failed"


def test_tier_validated_against_tiers_json(client):
    tiers = json.loads((Path(__file__).resolve().parent.parent / "studio" / "tiers.json").read_text())
    for name in tiers:
        assert client.post("/films", json={"prompt": "x", "tier": name}).status_code == 201
    r = client.post("/films", json={"prompt": "x", "tier": "platinum"})
    assert r.status_code == 422 and "unknown tier" in r.text


def test_db_connections_are_closed(tmp_path, monkeypatch):
    import sqlite3
    from studio import db
    opened = []
    real_connect = sqlite3.connect

    def tracking(*a, **k):
        conn = real_connect(*a, **k)
        opened.append(conn)
        return conn

    monkeypatch.setattr(db.sqlite3, "connect", tracking)
    p = tmp_path / "c.db"
    db.init_db(p)
    db.create_film("f", "x", "draft", p)
    db.update_film("f", p, status="done")
    assert db.get_film("f", p)["status"] == "done"
    assert opened
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")


def test_importing_main_touches_no_db(tmp_path):
    import subprocess
    root = Path(__file__).resolve().parent.parent
    env = {**__import__("os").environ, "AUTEUR_WEB_DIR": str(tmp_path / "web")}
    fresh = tmp_path / "fresh.db"
    r = subprocess.run([sys.executable, "-c", "import studio.main"], cwd=root, capture_output=True,
                       text=True, env={**env, "AUTEUR_DB": str(fresh)})
    assert r.returncode == 0, r.stderr
    assert not fresh.exists()

    from studio import db
    existing = tmp_path / "existing.db"
    db.init_db(existing)
    db.create_film("live", "x", "draft", existing)
    db.update_film("live", existing, status="running")
    r = subprocess.run([sys.executable, "-c", "import studio.main"], cwd=root, capture_output=True,
                       text=True, env={**env, "AUTEUR_DB": str(existing)})
    assert r.returncode == 0, r.stderr
    assert db.get_film("live", existing)["status"] == "running"


def test_bad_tiers_json_fails_startup(tmp_path, monkeypatch):
    bad = tmp_path / "tiers.json"
    bad.write_text('{"draft": {"voice": "kokoro"}}')
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "b.db"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    monkeypatch.setenv("AUTEUR_TIERS", str(bad))
    from studio.main import create_app
    from studio.providers.tiers import TiersError
    with pytest.raises(TiersError, match="missing"):
        with TestClient(create_app()):
            pass
    assert not (tmp_path / "b.db").exists()


def test_tiers_read_once_at_startup(client, monkeypatch):
    from studio import main
    from studio.providers import tiers
    calls = []
    monkeypatch.setattr(tiers, "load_tiers", lambda *a: calls.append(1) or {})
    monkeypatch.setattr(main, "load_tiers", lambda *a: calls.append(1) or {})
    for _ in range(3):
        assert client.post("/films", json={"prompt": "x", "tier": "draft"}).status_code == 201
    assert calls == []


# ---------------------------------------------------------------- T-035

def test_pipeline_mode_is_stub_in_these_tests(client):
    from studio.events import pipeline_mode
    assert pipeline_mode() == "stub"


def test_prompt_is_stripped_and_blank_prompt_rejected(client):
    for blank in ("   ", "\n\t ", " \u3000 "):
        r = client.post("/films", json={"prompt": blank, "tier": "draft"})
        assert r.status_code == 422 and "blank" in r.text
    fid = client.post("/films", json={"prompt": "  why phones charge slow \n", "tier": "draft"}).json()["id"]
    assert client.get(f"/films/{fid}").json()["prompt"] == "why phones charge slow"


def test_hero_without_approval_is_downgraded_and_says_so(client):
    r = client.post("/films", json={"prompt": "x", "tier": "hero"})
    assert r.status_code == 201
    body = r.json()
    assert body["tier"] == "standard" and body["tier_notice"]["requested"] == "hero"
    fid = body["id"]
    assert client.get(f"/films/{fid}").json()["tier"] == "standard"
    assert not (client.tmp / "jobs" / fid / "approval.txt").exists()
    first = read_events(client, fid)[0]
    assert first["step"] == "writer" and first["status"] == "running"
    assert first["data"]["tier"]["used"] == "standard" and first["data"]["tier"]["downgraded"] is True


def test_hero_with_approval_records_it_and_keeps_hero(client):
    r = client.post("/films", json={"prompt": "x", "tier": "hero", "approval": "  approved by Vik, 5 Dec  "})
    body = r.json()
    assert r.status_code == 201 and body["tier"] == "hero" and "tier_notice" not in body
    rec = (client.tmp / "jobs" / body["id"] / "approval.txt").read_text()
    assert rec.startswith("approved by Vik, 5 Dec\n")
    assert client.get(f"/films/{body['id']}").json()["tier"] == "hero"
    assert "tier" not in read_events(client, body["id"])[0]["data"]
    # blank approval text does not count
    assert client.post("/films", json={"prompt": "x", "tier": "hero", "approval": "  "}).json()["tier"] == "standard"


def test_draft_and_standard_unchanged(client):
    for tier in ("draft", "standard"):
        body = client.post("/films", json={"prompt": "x", "tier": tier}).json()
        assert body["tier"] == tier and "tier_notice" not in body
        assert "tier" not in read_events(client, body["id"])[0]["data"]


def _restart_film(tmp_path, monkeypatch, status, files):
    """A film row left by an earlier process, with the given job files; returns the replayed events."""
    monkeypatch.setenv("AUTEUR_DB", str(tmp_path / "restart.db"))
    monkeypatch.setenv("AUTEUR_JOBS_DIR", str(tmp_path / "jobs"))
    monkeypatch.setenv("AUTEUR_WEB_DIR", str(tmp_path / "web"))
    from studio import db
    db.init_db()
    db.create_film("old", "x", "draft")
    db.update_film("old", status=status)
    job = tmp_path / "jobs" / "old"
    job.mkdir(parents=True)
    for name, content in files.items():
        (job / name).write_bytes(content if isinstance(content, bytes) else content.encode())
    from studio.main import create_app
    with TestClient(create_app()) as c:
        return read_events(c, "old"), c


def test_restart_replays_terminal_json_with_video_and_title(tmp_path, monkeypatch):
    saved = {"film_id": "old", "step": "film", "status": "done", "seconds": 61.2, "cost_inr": 3.5,
             "data": {"video_url": "/jobs/old/final.mp4", "poster_url": "/jobs/old/poster.jpg",
                      "title": "Winter battery", "film_seconds": 34.1, "fallback": False}}
    evs, _ = _restart_film(tmp_path, monkeypatch, "done", {"terminal.json": json.dumps(saved)})
    assert len(evs) == 1
    ev = evs[0]
    assert set(ev) == {"film_id", "step", "status", "seconds", "cost_inr", "data"}
    assert ev["status"] == "done" and ev["seconds"] == 61.2 and ev["cost_inr"] == 3.5
    assert ev["data"]["video_url"] == "/jobs/old/final.mp4" and ev["data"]["title"] == "Winter battery"
    assert ev["data"]["from_db"] is True


def test_restart_orphan_shows_reason_and_seconds_without_downtime(tmp_path, monkeypatch):
    """No terminal.json (the process died mid-film): fail_orphans marks it failed at restart time; the
    event still carries the title, the reason and the run's own wall time from cost.json."""
    files = {"script.json": json.dumps({"title": "Tatkal panic"}),
             "cost.json": json.dumps({"wall_seconds": 12.5}), "poster.jpg": b"jpg"}
    evs, _ = _restart_film(tmp_path, monkeypatch, "running", files)
    ev = evs[0]
    assert ev["status"] == "failed" and ev["seconds"] == 12.5
    d = ev["data"]
    assert d["from_db"] is True and d["title"] == "Tatkal panic" and "server stopped" in d["error"]
    assert d["video_url"] is None and d["poster_url"] == "/jobs/old/poster.jpg"


def test_restart_done_film_without_terminal_json_links_the_video(tmp_path, monkeypatch):
    evs, _ = _restart_film(tmp_path, monkeypatch, "done", {"final.mp4": b"mp4"})
    d = evs[0]["data"]
    assert d["video_url"] == "/jobs/old/final.mp4" and d["error"] is None
    assert evs[0]["seconds"] < 60          # from the folder's last write, not finished - started


def test_cancel_endpoint_ends_film_and_nothing_follows(client, monkeypatch):
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "2")
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    r = client.post(f"/films/{fid}/cancel")
    assert r.status_code == 200 and r.json()["cancelled"] is True
    evs = read_events(client, fid)
    assert evs[-1]["step"] == "film" and evs[-1]["status"] == "failed"
    assert evs[-1]["data"]["error"] == "cancelled"
    assert [e for e in evs if e["step"] == "film"] == [evs[-1]]
    assert client.get(f"/films/{fid}").json()["status"] == "failed"
    assert client.post(f"/films/{fid}/cancel").status_code == 409
    assert client.post("/films/nope/cancel").status_code == 404


def test_bus_drops_events_after_the_terminal_event():
    from studio.events import EventBus, make_event
    bus = EventBus()
    assert bus.publish(make_event("f", "critic", "running"))
    assert bus.publish(make_event("f", "film", "failed", data={"error": "cancelled"}))
    assert bus.publish(make_event("f", "critic", "progress")) is False
    assert [e["step"] for e in bus.history("f")] == ["critic", "film"] and bus.is_closed("f")


def test_manual_cut_route_404_and_409(client, monkeypatch):
    """The stub pipeline has no pre-rendered film to cut to: 409, and the film is left running."""
    monkeypatch.setenv("AUTEUR_STEP_SECONDS", "2")
    assert client.post("/films/nope/fallback").status_code == 404
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    r = client.post(f"/films/{fid}/fallback")
    assert r.status_code == 409 and "live pipeline" in r.json()["detail"]
    assert client.post(f"/films/{fid}/cancel").status_code == 200
    r = client.post(f"/films/{fid}/fallback")
    assert r.status_code == 409 and "finished" in r.json()["detail"]


# ---------------------------------------------------------------- T-062: GET /library

def _lib_job(jobs, name, mtime, *, video=True, files=None):
    import os
    d = jobs / name
    d.mkdir(parents=True)
    for fname, body in (files or {}).items():
        (d / fname).write_text(body if isinstance(body, str) else json.dumps(body))
    if video:
        (d / "final.mp4").write_bytes(b"MP4")
        os.utime(d / "final.mp4", (mtime, mtime))
    return d


def test_library_lists_films_stories_and_cuts_newest_first(client):
    jobs = client.tmp / "jobs"
    done = {"status": "done", "step": "film"}
    _lib_job(jobs, "aaa111", 1000, files={"terminal.json": done, "script.json": {"title": "Old film"},
                                          "qc.json": {"film_seconds": 31.52, "duration": 99}, "poster.jpg": "x"})
    _lib_job(jobs, "story_rupee", 3000, files={"terminal.json": done, "script.json": {"title": "The rupee"}, "qc.json": {"duration": 41}})
    _lib_job(jobs, "sb_knock", 2000, files={"storyboard.json": {"title": "Knock knock"}, "script.json": "{not json"})
    _lib_job(jobs, "cut_cold open", 4000, files={"qc.json": {"seconds": 58.0}})
    items = client.get("/library").json()["items"]
    assert [i["id"] for i in items] == ["cut_cold open", "story_rupee", "sb_knock", "aaa111"]
    assert [i["kind"] for i in items] == ["cut", "story", "story", "film"]
    assert items[0] == {"id": "cut_cold open", "title": "cut cold open", "kind": "cut", "seconds": 58.0,
                        "video_url": "/jobs/cut_cold%20open/final.mp4", "poster_url": None}
    assert items[1]["title"] == "The rupee" and items[1]["seconds"] == 41
    assert items[2]["title"] == "Knock knock" and items[2]["seconds"] is None
    assert items[3] == {"id": "aaa111", "title": "Old film", "kind": "film", "seconds": 31.52,
                        "video_url": "/jobs/aaa111/final.mp4", "poster_url": "/jobs/aaa111/poster.jpg"}
    assert client.get(items[3]["video_url"]).content == b"MP4"


def test_library_hides_private_failed_unfinished_and_previews(client):
    jobs = client.tmp / "jobs"
    done = {"status": "done"}
    _lib_job(jobs, "_fallback", 1, files={"terminal.json": done})
    _lib_job(jobs, "_myvoice", 1)
    _lib_job(jobs, ".hidden", 1, files={"terminal.json": done})
    _lib_job(jobs, "previews", 1, files={"terminal.json": done})
    _lib_job(jobs, "failed1", 1, files={"terminal.json": {"status": "failed"}})
    _lib_job(jobs, "story_failed", 1, files={"terminal.json": {"status": "failed"}})
    _lib_job(jobs, "noterminal", 1)                       # a film dir nobody finished
    _lib_job(jobs, "novideo", 1, video=False, files={"terminal.json": done})
    _lib_job(jobs, "cut_empty", 1, video=False)
    (jobs / "loose.mp4").write_bytes(b"x")
    _lib_job(jobs, "good", 5, files={"terminal.json": done, "qc.json": {"film_seconds": float("nan")}})
    items = client.get("/library").json()["items"]
    assert [i["id"] for i in items] == ["good"]
    assert items[0]["seconds"] is None and items[0]["title"] == "good"


def test_library_film_status_can_come_from_the_db_row(client):
    fid = client.post("/films", json={"prompt": "x", "tier": "draft"}).json()["id"]
    read_events(client, fid)                              # the stub film is done in the DB
    (client.tmp / "jobs" / fid / "final.mp4").write_bytes(b"MP4")
    assert [i["id"] for i in client.get("/library").json()["items"]] == [fid]


def test_library_never_leaves_the_jobs_dir(client, tmp_path):
    jobs = client.tmp / "jobs"
    done = {"status": "done"}
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "final.mp4").write_bytes(b"SECRET")
    (outside / "terminal.json").write_text(json.dumps(done))
    (outside / "script.json").write_text(json.dumps({"title": "SECRET TITLE"}))
    jobs.mkdir(parents=True, exist_ok=True)
    (jobs / "linkdir").symlink_to(outside, target_is_directory=True)          # a whole folder linked out
    d = _lib_job(jobs, "linkvideo", 1, video=False, files={"terminal.json": done})
    (d / "final.mp4").symlink_to(outside / "final.mp4")                        # only the video linked out
    ok = _lib_job(jobs, "cut_ok", 9)
    (ok / "script.json").symlink_to(outside / "script.json")                   # metadata linked out: ignored
    (ok / "poster.jpg").symlink_to(outside / "final.mp4")
    items = client.get("/library").json()["items"]
    assert [i["id"] for i in items] == ["cut_ok"]
    assert items[0]["title"] == "cut ok" and items[0]["poster_url"] is None
    assert all(i["video_url"].startswith("/jobs/") and ".." not in i["video_url"] for i in items)
    assert "SECRET" not in json.dumps(items)


def test_library_is_read_only_and_empty_without_jobs(client):
    assert client.get("/library").json() == {"items": []}
    assert client.post("/library", json={}).status_code == 405
    assert client.delete("/library").status_code == 405

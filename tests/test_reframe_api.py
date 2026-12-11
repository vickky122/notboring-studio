"""POST /films/{id}/export: the page's Shape dropdown. Synthetic film in a temporary jobs folder, no model call."""
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

LOCAL = ("127.0.0.1", 50000)
BASE = "http://127.0.0.1:8000"


@pytest.fixture
def jobs(tmp_path, monkeypatch):
    root = tmp_path / "jobs"
    root.mkdir()
    for k, v in {"AUTEUR_JOBS_DIR": str(root), "AUTEUR_DB": str(tmp_path / "t.db"), "AUTEUR_WEB_DIR": str(tmp_path / "web"),
                 "AUTEUR_PIPELINE": "stub", "STUB_AGENTS": "1"}.items():
        monkeypatch.setenv(k, v)
    d = root / "film1"
    d.mkdir()
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=720x1280:rate=24:duration=1",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(d / "final.mp4")], check=True)
    return root


def client(peer=LOCAL, base=BASE):
    from studio.main import create_app
    return TestClient(create_app(), client=peer, base_url=base)


def test_export_makes_the_shape_and_caches_it(jobs):
    with client() as c:
        r = c.post("/films/film1/export", json={"format": "16:9"})
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["video_url"] == "/jobs/film1/final_16x9.mp4" and (j["width"], j["height"]) == (1920, 1080)
        assert (jobs / "film1" / "final_16x9.mp4").stat().st_size > 1000
        first = (jobs / "film1" / "final_16x9.mp4").stat().st_mtime_ns
        assert c.post("/films/film1/export", json={"format": "16:9"}).status_code == 200
        assert (jobs / "film1" / "final_16x9.mp4").stat().st_mtime_ns == first      # second click re-uses the file
        assert c.get(j["video_url"]).status_code == 200
        assert (jobs / "film1" / "final.mp4").is_file()                            # the source is untouched


def test_bad_format_unknown_film_and_traversal(jobs):
    with client() as c:
        assert c.post("/films/film1/export", json={"format": "9:16"}).status_code == 400
        assert c.post("/films/film1/export", json={"format": "2:1"}).status_code == 400
        assert c.post("/films/film1/export", json={}).status_code == 400
        assert c.post("/films/film1/export", content=b"nope").status_code == 422
        assert c.post("/films/nope/export", json={"format": "1:1"}).status_code == 404
        assert c.post("/films/..%2Ffilm1/export", json={"format": "1:1"}).status_code in (404, 400)
        (jobs / "empty").mkdir()
        assert c.post("/films/empty/export", json={"format": "1:1"}).status_code == 404   # no video yet


def test_local_only(jobs):
    with client(peer=("203.0.113.9", 50000)) as c:
        assert c.post("/films/film1/export", json={"format": "1:1"}).status_code == 403
    with client(base="http://evil.example:8000") as c:
        assert c.post("/films/film1/export", json={"format": "1:1"}).status_code == 403

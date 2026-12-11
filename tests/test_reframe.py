import json
import subprocess

import pytest

from studio import reframe


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


@pytest.fixture(scope="module")
def film(tmp_path_factory):
    d = tmp_path_factory.mktemp("rf")
    p = d / "final.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=720x1280:rate=24:duration=2", "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(p))
    return p


def streams(p):
    j = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(p)],
                                  capture_output=True, text=True, check=True).stdout)
    return j["streams"]


@pytest.mark.parametrize("fmt,size", [("16:9", (1920, 1080)), ("1:1", (1080, 1080)), ("4:5", (1080, 1350)), ("3:4", (1080, 1440))])
def test_each_format_has_the_right_size_audio_and_length(film, fmt, size):
    out = reframe.reframe(film, fmt)
    assert out.name == f"final_{fmt.replace(':', 'x')}.mp4"
    v = next(s for s in streams(out) if s["codec_type"] == "video")
    a = [s for s in streams(out) if s["codec_type"] == "audio"]
    assert (v["width"], v["height"]) == size and v["pix_fmt"] == "yuv420p"
    assert a and a[0]["codec_name"] == "aac"                      # audio copied, not re-encoded
    assert abs(float(v["duration"]) - 2.0) < 0.1
    assert film.exists() and not out.with_name(out.stem + ".part.mp4").exists()


def test_source_is_never_overwritten_and_bad_input_is_a_clean_error(film, tmp_path):
    with pytest.raises(reframe.ReframeError, match="overwrite"):
        reframe.reframe(film, "1:1", film)
    with pytest.raises(reframe.ReframeError, match="unknown format"):
        reframe.reframe(film, "9:16")
    with pytest.raises(reframe.ReframeError, match="no such file"):
        reframe.reframe(tmp_path / "nope.mp4", "1:1")
    junk = tmp_path / "junk.mp4"; junk.write_bytes(b"not a video")
    with pytest.raises(reframe.ReframeError):
        reframe.reframe(junk, "1:1")
    assert not list(tmp_path.glob("*.part.mp4"))


def test_film_without_audio_still_exports(tmp_path):
    p = tmp_path / "silent.mp4"
    ff("-f", "lavfi", "-i", "testsrc=size=720x1280:rate=24:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(p))
    out = reframe.reframe(p, "16:9")
    assert [s["codec_type"] for s in streams(out)] == ["video"]


def test_cli_exports_all_by_default(film, tmp_path, capsys):
    src = tmp_path / "final.mp4"; src.write_bytes(film.read_bytes())
    assert reframe.main([str(src)]) == 0
    assert {p.name for p in tmp_path.glob("final_*.mp4")} == {"final_16x9.mp4", "final_1x1.mp4", "final_4x5.mp4", "final_3x4.mp4"}
    assert reframe.main([str(tmp_path / "missing.mp4")]) == 2

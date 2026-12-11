"""Numeric QC (studio/render/qc.py) on synthetic 9:16 frames. Offline, no renderer."""
import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.render import qc  # noqa: E402

W, H = 180, 320


def frame(base=0.35, shift=0, box=None, box_val=0.9, flat=False):
    """A textured 9:16 frame: diagonal gradient (shifted by `shift` px for motion) + an optional
    bright 'subject' box (x0, y0, x1, y1 as fractions)."""
    if flat:
        a = np.full((H, W), base, dtype=np.float32)
    else:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        a = base + 0.25 * np.sin((xx + yy + shift) / 9.0)
    if box:
        x0, y0, x1, y1 = box
        a[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)] = box_val
    return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8), "L").convert("RGB")


def three(**kw):
    return [frame(shift=s, **kw) for s in (0, 12, 24)]


def test_clean_moving_frames_pass():
    r = qc.qc_shot(three())
    assert r["problems"] == [] and r["notes"] == []
    assert r["motion"] > qc.STILL_DIFF
    assert len(r["luma"]) == 3


def test_dark_frame_is_empty_or_dark():
    frames = [Image.fromarray(np.full((H, W), 6, np.uint8)).convert("RGB")] * 3
    r = qc.qc_shot(frames, check_motion=False)
    assert r["problems"] == ["empty_or_dark"]
    assert "too dark" in r["notes"][0]


def test_flat_frame_is_empty():
    r = qc.qc_shot([frame(flat=True)] * 3, check_motion=False)
    assert r["problems"] == ["empty_or_dark"]
    assert "flat" in r["notes"][0]


def test_identical_frames_are_too_still():
    f = frame()
    r = qc.qc_shot([f, f, f])
    assert r["problems"] == ["too_still"]
    assert r["motion"] == 0


def test_grain_alone_is_still_but_motion_is_not():
    rng = np.random.default_rng(1)
    base = np.asarray(frame().convert("L"), np.float32) / 255

    def grainy():
        a = base + rng.normal(0, 0.04, base.shape)
        return Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8)).convert("RGB")

    assert "too_still" in qc.qc_shot([grainy(), grainy(), grainy()])["problems"]
    assert "too_still" not in qc.qc_shot(three())["problems"]


def test_subject_in_caption_zone_is_text_collision():
    box = (0.3, 0.45, 0.7, 0.85)            # bottom reaches into 76-82 %
    frames, probes = three(box=box), three()
    r = qc.qc_shot(frames, probes, subject="figure")
    assert r["problems"] == ["text_collision"]
    assert "caption zone" in r["notes"][0]
    assert r["caption_cover"][0] > qc.ZONE_COVER_MAX
    assert r["box"][0]["y1"] >= 0.84


def test_subject_between_zones_passes():
    box = (0.3, 0.3, 0.7, 0.7)
    r = qc.qc_shot(three(box=box), three(), subject="figure", headline=True)
    assert r["problems"] == []
    assert r["box"][0] == pytest.approx({"x0": 0.3, "x1": 0.7, "y0": 0.3, "y1": 0.7}, abs=0.01)


def test_headline_zone_only_counts_with_a_headline():
    box = (0.3, 0.18, 0.7, 0.6)
    assert qc.qc_shot(three(box=box), three(), subject="figure", headline=False)["problems"] == []
    r = qc.qc_shot(three(box=box), three(), subject="figure", headline=True)
    assert r["problems"] == ["text_collision"] and "headline" in r["notes"][0]


def test_closeup_filling_the_frame_skips_zone_check():
    box = (0.1, 0.1, 0.9, 0.95)             # taller than SUBJECT_FIT_MAX
    assert qc.qc_shot(three(box=box), three(), subject="figure")["problems"] == []


def test_zone_check_only_for_the_figure():
    box = (0.3, 0.45, 0.7, 0.85)
    assert qc.qc_shot(three(box=box), three(), subject="phone")["problems"] == []


def test_missing_subject_is_wrong_subject():
    frames = three()
    r = qc.qc_shot(frames, frames, subject="figure")   # probe == frame: hiding it changed nothing
    assert r["problems"] == ["wrong_subject"]
    assert "figure is not on screen" in r["notes"][0]


def test_problems_are_unique_and_ordered():
    dark = [Image.fromarray(np.full((H, W), 5, np.uint8)).convert("RGB")] * 3
    r = qc.qc_shot(dark, dark, subject="figure")
    assert r["problems"] == ["empty_or_dark", "too_still", "wrong_subject"]
    assert len(r["notes"]) >= 3


def test_accepts_paths_and_summary(tmp_path):
    paths = []
    for i, f in enumerate(three()):
        p = tmp_path / f"{i}.png"
        f.save(p)
        paths.append(p)
    r = qc.qc_shot(paths)
    assert r["problems"] == []
    assert qc.summary(r).startswith("Numeric QC: all checks passed")
    bad = qc.qc_shot([paths[0]] * 3)
    assert "FAILED" in qc.summary(bad) and "nothing moves" in qc.summary(bad)


@pytest.mark.parametrize("zone,expect", [((0.76, 0.82), 1.0), ((0.0, 0.1), 0.0)])
def test_zone_cover(zone, expect):
    m = np.zeros((100, 10), bool)
    m[70:90] = True
    assert qc.zone_cover(m, zone) == expect


def test_cli(tmp_path, capsys):
    p = tmp_path / "a.png"
    frame().save(p)
    assert qc._main([str(p), str(p), str(p)]) == 0
    assert '"too_still"' in capsys.readouterr().out
    assert qc._main([]) == 2

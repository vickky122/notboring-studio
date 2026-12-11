"""Contact sheet: start / middle / end frame of every shot in a labelled grid.

Usage:
  python studio/render/sheet.py <framesDir> <out.jpg>
  python studio/render/sheet.py --shots shots.json --frames <framesDir> <out.jpg> [--fps 30]
Options: --cols N (shots per row, default 4), --tile W (tile width px, default 220), --no-guides

Shot ranges come from the manifest_*.json files that three_runner.mjs writes next to the frames
(preferred), else from --shots with the runner's mapping (first frame = ceil(start*fps - 1e-9)). With neither, the whole sequence is one "shot".
Guides: short cyan ticks on the tile edges mark the headline zone (17-24 %) and caption zone (76-82 %).
"""
from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys

from PIL import Image, ImageDraw, ImageFont

ZONES = (0.17, 0.24, 0.76, 0.82)


def font(size: int):
    for p in ("/System/Library/Fonts/Helvetica.ttc", "/System/Library/Fonts/Supplemental/Arial.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except OSError:
                pass
    return ImageFont.load_default()


def frame_numbers(frames_dir: str) -> list[int]:
    out = []
    for p in os.listdir(frames_dir):
        stem, ext = os.path.splitext(p)
        if ext.lower() == ".png" and stem.isdigit():
            out.append(int(stem))
    return sorted(out)


def first_frame(start: float, fps: float) -> int:
    """First global frame of a shot, exactly as three_runner.mjs maps it: frame f belongs to the
    last shot whose start <= f/fps (+1e-9), so the first frame is ceil(start*fps - 1e-9)."""
    return math.ceil(start * fps - 1e-9)


def spec_fps(path: str) -> float:
    """fps the runner would use without --fps: the film tier's fps from studio/tiers.json, else 30."""
    try:
        tier = json.load(open(path)).get("film", {}).get("tier")
        tiers = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tiers.json")))
        return float(tiers[tier]["fps"])
    except (OSError, KeyError, TypeError, ValueError):
        return 30.0


def shots_from_spec(path: str, fps: float, have: set[int]) -> list[dict]:
    spec = json.load(open(path))
    shots = sorted(spec["shots"], key=lambda s: s["start"])
    total = round(max(s["start"] + s["seconds"] for s in shots) * fps)   # runner: frames 0..total-1
    rows = []
    for i, s in enumerate(shots):
        a = first_frame(s["start"], fps)
        b = (first_frame(shots[i + 1]["start"], fps) if i + 1 < len(shots) else total) - 1
        fr = [f for f in range(a, b + 1) if f in have]
        if fr:
            rows.append({"id": s["id"], "camera": s.get("camera", ""), "frames": fr})
    return rows


def shots_from_manifests(frames_dir: str, have: set[int]) -> tuple[list[dict], float | None]:
    by_shot: dict = {}
    fps = None
    for mp in sorted(glob.glob(os.path.join(frames_dir, "manifest_*.json"))):
        m = json.load(open(mp))
        fps = m.get("fps", fps)
        for f, info in m["frames"].items():
            f = int(f)
            if f in have:
                by_shot.setdefault(info["shot"], {"id": info["shot"], "camera": info.get("camera", ""), "frames": []})["frames"].append(f)
    rows = sorted(by_shot.values(), key=lambda r: min(r["frames"]))
    for r in rows:
        r["frames"].sort()
    return rows, fps


def make_sheet(groups: list[dict], out: str, *, cols: int = 4, tile: int = 220, quality: int = 82,
               guides: bool = True, title: str = "") -> tuple[int, int]:
    """Draw a contact sheet from explicit frame files and save it as JPEG. Returns (W, H).

    groups: [{"id", "camera", "frames": [(label, path), ...]}], usually 3 frames (start/mid/end) per
    shot. Used by main() and by the Critic loop (studio/agents/loop.py), which renders only the
    sampled frames of each shot attempt, so there is no NNNNN.png sequence to scan.
    """
    first = groups[0]["frames"][0][1]
    with Image.open(first) as sample:
        sw, sh = sample.size
    tw = tile
    th = round(tw * sh / sw)
    per = max(len(g["frames"]) for g in groups)
    label_h, pad, gap = 22, 6, 14
    group_w = per * tw + (per - 1) * pad
    cols = max(1, min(cols, len(groups)))
    nrows = (len(groups) + cols - 1) // cols
    W = cols * group_w + (cols + 1) * gap
    H = nrows * (th + label_h + gap) + gap + 30
    sheet = Image.new("RGB", (W, H), (18, 20, 26))
    d = ImageDraw.Draw(sheet)
    f_lab, f_title = font(13), font(16)
    d.text((gap, 8), title, fill=(200, 205, 215), font=f_title)

    for i, g in enumerate(groups):
        gx = gap + (i % cols) * (group_w + gap)
        gy = 30 + gap + (i // cols) * (th + label_h + gap)
        d.text((gx, gy), f"shot {g['id']}  {g.get('camera', '')}", fill=(255, 190, 70), font=f_title)
        for j, (lab, path) in enumerate(g["frames"]):
            x, y = gx + j * (tw + pad), gy + label_h
            with Image.open(path) as src:
                im = src.convert("RGB").resize((tw, th), Image.LANCZOS)
            sheet.paste(im, (x, y))
            if guides:
                for z in ZONES:
                    zy = y + round(z * th)
                    d.line([(x, zy), (x + 7, zy)], fill=(0, 230, 200), width=1)
                    d.line([(x + tw - 8, zy), (x + tw - 1, zy)], fill=(0, 230, 200), width=1)
            d.rectangle([x, y + th - 17, x + 8 + d.textlength(lab, font=f_lab), y + th], fill=(0, 0, 0))
            d.text((x + 4, y + th - 16), lab, fill=(235, 235, 235), font=f_lab)

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    sheet.save(out, "JPEG", quality=quality, optimize=True)
    return W, H


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="+", help="<framesDir> <out.jpg>, or just <out.jpg> with --frames")
    ap.add_argument("--shots")
    ap.add_argument("--frames")
    ap.add_argument("--fps", type=float, default=None)
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--tile", type=int, default=220)
    ap.add_argument("--quality", type=int, default=82)
    ap.add_argument("--no-guides", action="store_true")
    a = ap.parse_args(argv)

    if a.frames:
        frames_dir, out = a.frames, a.paths[-1]
    elif len(a.paths) == 2:
        frames_dir, out = a.paths
    else:
        ap.error("need <framesDir> <out.jpg> or --frames DIR <out.jpg>")
    have_list = frame_numbers(frames_dir)
    if not have_list:
        print(f"no NNNNN.png frames in {frames_dir}", file=sys.stderr)
        return 1
    have = set(have_list)

    # The runner's manifest is the truth for frame -> shot; --shots is the fallback when there is none.
    rows, mfps = shots_from_manifests(frames_dir, have)
    if a.shots and not rows:
        rows = shots_from_spec(a.shots, a.fps or spec_fps(a.shots), have)
    elif a.shots:
        print("sheet: using the runner manifest for the frame -> shot map (--shots ignored)", file=sys.stderr)
    if not rows:
        rows = [{"id": "-", "camera": "", "frames": have_list}]

    groups = []
    for r in rows:
        fr = r["frames"]
        picks = [("start", fr[0]), ("mid", fr[len(fr) // 2]), ("end", fr[-1])]
        groups.append({"id": r["id"], "camera": r["camera"],
                       "frames": [(f"{tag} #{f}", os.path.join(frames_dir, f"{f:05d}.png")) for tag, f in picks]})
    title = f"{os.path.abspath(frames_dir)}  |  {len(rows)} shots  |  start / middle / end"
    W, H = make_sheet(groups, out, cols=a.cols, tile=a.tile, quality=a.quality, guides=not a.no_guides, title=title)
    print(f"wrote {out} ({W}x{H}, {len(rows)} shots, {os.path.getsize(out) // 1024} KB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

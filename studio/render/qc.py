"""Numeric QC on a shot's start / middle / end frames (no model, no listening).

    from studio.render.qc import qc_shot
    qc = qc_shot([start, mid, end], probes=[start_np, mid_np, end_np], headline=True, subject="figure")
    qc["problems"]   # subset of the verdict.json problem enum: empty_or_dark, too_still, text_collision, wrong_subject

Checks (thresholds calibrated on kits/_template at 720x1280, Draft, see T-016 log):
- empty_or_dark: a frame's mean luminance < DARK_LUMA (night scenes in the template sit at 0.08-0.12),
  or its luminance std < EMPTY_STD (a flat, empty frame).
- too_still: the largest mean abs difference between any two of the three frames, after a downsample
  + blur that removes film grain, is < STILL_DIFF. A locked-off camera measures ~0.003; the slowest
  template preset (wide truck, 12 cm) ~0.006.
- text_collision: the subject's screen mask covers more than ZONE_COVER_MAX of the caption band
  (76-82 %, always: the Editor burns captions there) or of the headline band (17-24 %, only when the
  shot has a headline). The mask is |frame - probe| > MASK_DIFF, where the probe is the same frame
  rendered with the subject prop hidden (props_off), so it is exact for any camera. Only checked when the
  subject could fit between the bands (box height <= SUBJECT_FIT_MAX): a close-up that fills the frame
  is left to the Critic. Only for ZONE_SUBJECTS (the figure): hiding a light-emitting prop (phone
  screen, lamp) also changes the light on the desk around it, so its mask is not its silhouette.
- wrong_subject: with probes, the subject mask is (nearly) empty in every frame, i.e. the subject the
  shot is about is not on screen (hidden prop, or out of frame).
Frames are file paths or PIL images.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Iterable, Sequence

import numpy as np
from PIL import Image, ImageFilter

HEADLINE_ZONE = (0.17, 0.24)
CAPTION_ZONE = (0.76, 0.82)
DARK_LUMA = 0.05
EMPTY_STD = 0.02
STILL_DIFF = 0.0045
MASK_DIFF = 0.12
ZONE_COVER_MAX = 0.04
SUBJECT_FIT_MAX = 0.58            # subject box taller than this = a deliberate close-up: zone check skipped
ZONE_SUBJECTS = ("figure",)       # props that light their surroundings (phone screen, lamp) smear the mask
SUBJECT_MIN_AREA = 0.002          # mask area (fraction of frame) under which the subject counts as absent
MASK_SIZE = (180, 320)            # w, h for mask work (9:16)
MOTION_SIZE = (90, 160)


def _img(f) -> Image.Image:
    if isinstance(f, Image.Image):
        return f
    with Image.open(f) as im:
        im.load()
        return im.copy()


def _gray(f, size=None) -> np.ndarray:
    im = _img(f).convert("L")
    if size:
        im = im.resize(size, Image.BILINEAR)
    return np.asarray(im, dtype=np.float32) / 255.0


def luminance(f) -> tuple[float, float]:
    """(mean, std) of the frame's luminance, 0..1."""
    g = _gray(f, (360, 640))
    return float(g.mean()), float(g.std())


def _motion_view(f) -> np.ndarray:
    im = _img(f).convert("L").resize(MOTION_SIZE, Image.BILINEAR).filter(ImageFilter.GaussianBlur(2))
    return np.asarray(im, dtype=np.float32) / 255.0


def motion(frames: Sequence) -> float:
    """Largest mean abs difference between any two frames (grain-free view). 0 = identical."""
    views = [_motion_view(f) for f in frames]
    best = 0.0
    for i in range(len(views)):
        for j in range(i + 1, len(views)):
            best = max(best, float(np.abs(views[i] - views[j]).mean()))
    return best


def subject_mask(frame, probe) -> np.ndarray:
    """Boolean mask (h, w) of pixels that change when the subject prop is hidden."""
    return np.abs(_gray(frame, MASK_SIZE) - _gray(probe, MASK_SIZE)) > MASK_DIFF


def zone_cover(mask: np.ndarray, zone: tuple[float, float]) -> float:
    h = mask.shape[0]
    band = mask[int(round(zone[0] * h)):int(round(zone[1] * h))]
    return float(band.mean()) if band.size else 0.0


def subject_box(mask: np.ndarray) -> dict | None:
    """{x0, x1, y0, y1} as frame fractions (rows/cols with >= 2 % mask pixels), or None."""
    rows = np.where(mask.mean(1) > 0.02)[0]
    cols = np.where(mask.mean(0) > 0.02)[0]
    if not len(rows) or not len(cols):
        return None
    h, w = mask.shape
    return {"x0": round(float(cols[0]) / w, 3), "x1": round(float(cols[-1] + 1) / w, 3),
            "y0": round(float(rows[0]) / h, 3), "y1": round(float(rows[-1] + 1) / h, 3)}


def qc_shot(frames: Sequence, probes: Sequence | None = None, *, headline: bool = False,
            subject: str | None = None, check_motion: bool = True) -> dict:
    """Run every numeric check on one shot's sampled frames (start, middle, end).

    probes: the same frames rendered with the subject prop hidden (None = skip subject checks).
    headline: the shot draws a headline, so the 17-24 % band is text too.
    Returns {problems, notes, luma, std, motion, subject, subject_area, caption_cover, headline_cover, box}.
    problems is ordered and unique; notes are short human-readable reasons (for the Critic prompt).
    """
    problems: list[str] = []
    notes: list[str] = []

    def add(p: str, note: str) -> None:
        if p not in problems:
            problems.append(p)
        notes.append(note)

    lum = [luminance(f) for f in frames]
    means = [round(m, 4) for m, _ in lum]
    stds = [round(s, 4) for _, s in lum]
    tags = ("start", "middle", "end")
    for i, (m, s) in enumerate(lum):
        tag = tags[i] if i < 3 else f"frame {i}"
        if m < DARK_LUMA:
            add("empty_or_dark", f"{tag} frame is too dark (mean luminance {m:.3f} < {DARK_LUMA})")
        elif s < EMPTY_STD:
            add("empty_or_dark", f"{tag} frame is flat/empty (luminance std {s:.3f} < {EMPTY_STD})")
    mot = round(motion(frames), 4) if len(frames) > 1 else None
    if check_motion and mot is not None and mot < STILL_DIFF:
        add("too_still", f"nothing moves between start, middle and end (frame diff {mot:.4f} < {STILL_DIFF})")

    out = {"luma": means, "std": stds, "motion": mot, "subject": subject, "subject_area": None,
           "caption_cover": None, "headline_cover": None, "box": None}
    if probes:
        masks = [subject_mask(f, p) for f, p in zip(frames, probes)]
        areas = [float(m.mean()) for m in masks]
        cap = [zone_cover(m, CAPTION_ZONE) for m in masks]
        head = [zone_cover(m, HEADLINE_ZONE) for m in masks]
        out.update(subject_area=[round(a, 4) for a in areas], caption_cover=[round(c, 3) for c in cap],
                   headline_cover=[round(c, 3) for c in head], box=[subject_box(m) for m in masks])
        name = subject or "subject"
        if max(areas) < SUBJECT_MIN_AREA:
            add("wrong_subject", f"the {name} is not on screen in any frame")
        else:
            boxes = out["box"]
            zone_ok = subject in ZONE_SUBJECTS
            fits = [zone_ok and b is not None and (b["y1"] - b["y0"]) <= SUBJECT_FIT_MAX for b in boxes]
            for i, c in enumerate(cap):
                if fits[i] and c > ZONE_COVER_MAX:
                    add("text_collision", f"the {name} sits under the caption zone (76-82 %) in the {tags[i] if i < 3 else i} frame ({c:.0%} of the band)")
                    break
            if headline:
                for i, c in enumerate(head):
                    if fits[i] and c > ZONE_COVER_MAX:
                        add("text_collision", f"the {name} sits under the headline (17-24 %) in the {tags[i] if i < 3 else i} frame ({c:.0%} of the band)")
                        break
    out["problems"] = problems
    out["notes"] = notes
    return out


def summary(qc: dict) -> str:
    """One short paragraph for the Critic prompt."""
    parts = [f"mean luminance {qc['luma']}", f"motion {qc['motion']}"]
    if qc.get("subject_area") is not None:
        parts.append(f"subject '{qc.get('subject')}' area {qc['subject_area']}, caption-band cover {qc['caption_cover']}, "
                     f"headline-band cover {qc['headline_cover']}")
    head = "Numeric QC: " + ("FAILED: " + "; ".join(qc["notes"]) if qc["problems"] else "all checks passed")
    return head + ". (" + ", ".join(parts) + ")"


def _main(argv: Iterable[str]) -> int:  # python studio/render/qc.py start.png mid.png end.png
    paths = [Path(p) for p in argv]
    if not paths:
        print("usage: qc.py <frame.png>... (start, middle, end)", file=sys.stderr)
        return 2
    import json

    print(json.dumps(qc_shot(paths), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))

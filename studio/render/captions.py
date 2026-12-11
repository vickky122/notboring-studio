"""Captions, AI label and watermark for the Editor (T-006).

Captions are word groups of 2-4 words taken from each script line and spread across
that line's span on the voice timeline (time per group proportional to its length).
They sit in the 76-82 % band of the 9:16 frame (film rule 5), Noto Sans Bold.

Two renderers share one layout (font size fitted to the band and 88 % of the width):
- write_ass(): captions.ass, burned with ffmpeg's `ass` filter when ffmpeg has libass;
- render_caption_pngs(): one band-sized RGBA PNG per group, burned with `overlay`
  (used when ffmpeg lacks libass, e.g. Homebrew ffmpeg 9.1 on this Mac).
render_branding(): the "AI-generated" label (top left) and the "No Cap Studios"
watermark (top right), both in the top 0-17 % strip, above the headline zone (rule 8).
"""
from __future__ import annotations

import logging
import math
import re
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger(__name__)
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
FONTS_DIR = REPO_ROOT / "assets" / "fonts"
FONT_BOLD = FONTS_DIR / "NotoSans-Bold.ttf"
FONT_NAME = "Noto Sans"

BAND = (0.76, 0.82)          # caption band, fraction of frame height
MAX_TEXT_W = 0.88            # caption max width, fraction of frame width
BASE_SIZE = 0.045            # caption font size, fraction of frame height (58 px at 1280)
OUTLINE = 0.0035             # outline width, fraction of frame height
AI_LABEL = "AI-generated"
WATERMARK = "No Cap Studios"


# ---------- grouping and timing ----------

FUNCTION_WORDS = frozenset(
    "a an the to of in on at for with from and but or so if your my our their his her its "
    "is are was it this that than like".split())
MIN_CAPTION_S = 0.6      # a caption shown for less than this cannot be read
MAX_JOIN_WORDS = 6


def word_groups(text: str) -> list[str]:
    """Split a line into caption groups of 2-4 words that read as phrases: break after
    punctuation first, then into groups of ~3, and never end a group on a function word
    ("the", "your", "to") when the next group can take it. Words keep their order."""
    words = text.split()
    if len(words) <= 4:
        return [" ".join(words)] if words else []
    # 1. phrases: cut after , . ; : ? ! and dashes
    phrases, cur = [], []
    for w in words:
        cur.append(w)
        if re.search(r"[,.;:?!—–]$", w):
            phrases.append(cur); cur = []
    if cur:
        phrases.append(cur)
    # 2. fold phrases of 1 word into the next (or previous) phrase
    merged: list[list[str]] = []
    for p in phrases:
        if merged and (len(merged[-1]) < 2 or len(p) < 2) and len(merged[-1]) + len(p) <= 4:
            merged[-1] += p
        else:
            merged.append(list(p))
    if len(merged) > 1 and len(merged[-1]) < 2:
        last = merged.pop()          # pop first: `merged[-2] += merged.pop()` stores into the wrong slot
        merged[-1] += last
    # 3. long phrases -> groups of ~3
    groups: list[list[str]] = []
    for p in merged:
        if len(p) <= 4:
            groups.append(p); continue
        g = math.ceil(len(p) / 3)
        base, extra = divmod(len(p), g)
        i = 0
        for k in range(g):
            size = base + (1 if k < extra else 0)
            groups.append(p[i:i + size]); i += size
    # 4. a dangling "the"/"your" moves onto the next group (sizes stay 2-4)
    for k in range(len(groups) - 1):
        while (len(groups[k]) > 2 and len(groups[k + 1]) < 4
               and groups[k][-1].lower() in FUNCTION_WORDS):
            groups[k + 1].insert(0, groups[k].pop())
    # 5. still ends on one ("under a | slow kettle"): join the two groups when they fit in 4
    k = 0
    while k < len(groups) - 1:
        if groups[k][-1].lower() in FUNCTION_WORDS and len(groups[k]) + len(groups[k + 1]) <= 4:
            groups[k] += groups.pop(k + 1)
        else:
            k += 1
    return [" ".join(g) for g in groups if g]

def caption_events(script: dict[str, Any], timeline: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """[{line_id, start, end, text}] for every word group, spread over each line's span.
    A group that would show for under MIN_CAPTION_S is joined to a neighbour (the shorter one first,
    then the other; up to MAX_JOIN_WORDS words; fit_size() shrinks the font to fit). timeline = Voice's
    [{line_id, start, end, ...}]; script = Writer's script (lines[].id/text).
    Never raises for a line's text: if the phrase grouping fails, that line falls back to plain
    3-word groups, so captions can never kill the Editor step."""
    texts = {int(l["id"]): l["text"] for l in script.get("lines") or []}
    events: list[dict[str, Any]] = []
    for entry in timeline:
        lid = int(entry["line_id"])
        text = str(texts.get(lid, "") or "")
        start, end = float(entry["start"]), float(entry["end"])
        if not text.split() or end <= start:
            continue
        try:
            line_events = _line_events(lid, word_groups(text), start, end)
            if " ".join(e["text"] for e in line_events).split() != text.split():
                raise ValueError("caption words differ from the line")
        except Exception as e:  # noqa: BLE001 - never lose the film over captions
            log.warning("captions: phrase grouping failed for line %s (%s); using simple groups", lid, e)
            line_events = _line_events(lid, simple_groups(text), start, end, join=False)
        events.extend(line_events)
    return events


def simple_groups(text: str, size: int = 3) -> list[str]:
    """Fallback grouping: consecutive groups of `size` words, in order."""
    words = text.split()
    return [" ".join(words[i:i + size]) for i in range(0, len(words), size)]


def _line_events(lid: int, groups: list[str], start: float, end: float,
                 join: bool = True) -> list[dict[str, Any]]:
    groups = [g for g in groups if g.split()]
    if not groups:
        return []
    span = lambda gs: [(end - start) * (len(g) + 1) / sum(len(x) + 1 for x in gs) for g in gs]
    # join groups too short to read: shortest first, into its shorter neighbour, else the other one
    while join and len(groups) > 1:
        secs = span(groups)
        for i in sorted(range(len(groups)), key=secs.__getitem__):
            if secs[i] >= MIN_CAPTION_S:
                i = None
                break
            nbrs = [j for j in (i - 1, i + 1) if 0 <= j < len(groups)]
            nbrs.sort(key=secs.__getitem__)
            fits = [j for j in nbrs
                    if len(groups[i].split()) + len(groups[j].split()) <= MAX_JOIN_WORDS]
            if fits:
                a, b = sorted((i, fits[0]))
                groups[a:b + 1] = [groups[a] + " " + groups[b]]
                break
        else:
            i = None          # every short group is stuck between full neighbours
        if i is None:
            break
    events: list[dict[str, Any]] = []
    t = start
    for k, (g, s) in enumerate(zip(groups, span(groups))):
        e = end if k == len(groups) - 1 else round(t + s, 3)
        if events and round(e, 3) <= round(t, 3):          # rounded to nothing: fold into the previous one
            events[-1]["text"] += " " + g
            events[-1]["end"] = round(e, 3)
        else:
            events.append({"line_id": lid, "start": round(t, 3), "end": round(e, 3), "text": g})
        t = e
    if len(events) > 1 and events[0]["end"] <= events[0]["start"]:   # first one rounded to nothing
        first = events.pop(0)
        events[0]["text"] = first["text"] + " " + events[0]["text"]
        events[0]["start"] = first["start"]
    return events


# ---------- layout ----------

def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_BOLD), size)


def fit_size(text: str, width: int, height: int) -> int:
    """Largest font size <= BASE_SIZE*height whose bbox (with outline) fits the band
    height and MAX_TEXT_W of the width on one line."""
    band_h = (BAND[1] - BAND[0]) * height
    stroke = max(1, round(OUTLINE * height))
    size = max(8, round(BASE_SIZE * height))
    while size > 8:
        l, t, r, b = _font(size).getbbox(text, stroke_width=stroke, anchor="mm")
        if r - l <= MAX_TEXT_W * width and b - t <= band_h * 0.92:
            break
        size -= 1
    return size


def band_box(height: int) -> tuple[int, int]:
    """Pixel rows [y0, y1) of the caption band."""
    return math.ceil(BAND[0] * height), math.floor(BAND[1] * height)


# ---------- ASS ----------

def _ass_time(t: float) -> str:
    cs = max(0, round(t * 100))
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", " ")


def write_ass(events: list[dict[str, Any]], path: Path, width: int, height: int) -> Path:
    """Write captions.ass (PlayRes = frame size, \\an5 centred on the band's middle)."""
    y0, y1 = band_box(height)
    cy = (y0 + y1) // 2
    outline = max(1, round(OUTLINE * height))
    head = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {width}", f"PlayResY: {height}",
        "WrapStyle: 2", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Caption,{FONT_NAME},{round(BASE_SIZE * height)},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"&H80000000,-1,0,0,0,100,100,0,0,1,{outline},1,5,0,0,0,1", "",
        "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    rows = []
    for ev in events:
        size = fit_size(ev["text"], width, height)
        rows.append(f"Dialogue: 0,{_ass_time(ev['start'])},{_ass_time(ev['end'])},Caption,,0,0,0,,"
                    f"{{\\an5\\pos({width // 2},{cy})\\fs{size}}}{_ass_escape(ev['text'])}")
    Path(path).write_text("\n".join(head + rows) + "\n", encoding="utf-8")
    return Path(path)


# ---------- PNG overlays ----------

def render_caption_png(text: str, path: Path, width: int, height: int) -> Path:
    """A width x band-height RGBA PNG with the caption centred; overlay it at y = band_box()[0]."""
    y0, y1 = band_box(height)
    img = Image.new("RGBA", (width, y1 - y0), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    size = fit_size(text, width, height)
    stroke = max(1, round(OUTLINE * height))
    font = _font(size)
    cx, cy = width / 2, (y1 - y0) / 2
    shadow = max(1, stroke // 2)
    d.text((cx + shadow, cy + shadow), text, font=font, anchor="mm", fill=(0, 0, 0, 110),
           stroke_width=stroke, stroke_fill=(0, 0, 0, 110))
    d.text((cx, cy), text, font=font, anchor="mm", fill=(255, 255, 255, 255),
           stroke_width=stroke, stroke_fill=(0, 0, 0, 255))
    img.save(path)
    return Path(path)


DEVANAGARI = re.compile(r"[\u0900-\u097F]")
CHROME_SCRIPT = Path(__file__).resolve().parent / "caption_chrome.mjs"


def needs_chrome(text: str) -> bool:
    """Devanagari cannot go through Pillow here: NotoSans-Bold has no Devanagari glyphs and this
    Pillow has no raqm, so vowel signs would land wrong even with a Devanagari font (T-045)."""
    return bool(DEVANAGARI.search(text))


def render_caption_pngs_chrome(items: list[tuple[str, Path]], width: int, height: int,
                               timeout: float = 20) -> None:
    """Render [(text, out_path)] through headless Chrome in ONE launch (caption_chrome.mjs), same
    band size, outline and placement as render_caption_png(). Raises on failure."""
    import json
    import subprocess
    import tempfile
    y0, y1 = band_box(height)
    job = {"width": width, "band_h": y1 - y0, "base_size": max(8, round(BASE_SIZE * height)),
           "stroke": max(1, round(OUTLINE * height)),
           "items": [{"text": t, "out": str(Path(o).resolve())} for t, o in items]}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump(job, f, ensure_ascii=False)
    try:
        subprocess.run(["node", str(CHROME_SCRIPT), f.name], cwd=str(REPO_ROOT), check=True,
                       capture_output=True, text=True, timeout=timeout)
    finally:
        Path(f.name).unlink(missing_ok=True)
    missing = [o for _, o in items if not Path(o).is_file()]
    if missing:
        raise RuntimeError(f"caption_chrome wrote no PNG for {len(missing)} caption(s)")


def render_caption_pngs(events: list[dict[str, Any]], out_dir: Path, width: int, height: int) -> list[Path]:
    """One PNG per caption event. Latin text goes through Pillow; Devanagari goes through headless
    Chrome in one batch (Pillow falls back for it only if Chrome fails, so the film still renders)."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = [out_dir / f"cap_{i:03d}.png" for i in range(len(events))]
    chrome = [(ev["text"], p) for ev, p in zip(events, paths) if needs_chrome(ev["text"])]
    if chrome:
        try:
            render_caption_pngs_chrome(chrome, width, height)
        except Exception as e:  # noqa: BLE001 - never lose the film over captions
            log.warning("captions: Chrome render failed (%s); %d Devanagari caption(s) fall back to "
                        "Pillow and will not shape correctly", e, len(chrome))
            chrome = []
    done = {p for _, p in chrome}
    for ev, p in zip(events, paths):
        if p not in done:
            render_caption_png(ev["text"], p, width, height)
    return paths


def render_branding(path: Path, width: int, height: int,
                    label: str = AI_LABEL, watermark: str = WATERMARK) -> Path:
    """Full-frame RGBA PNG: AI label (white on a dark pill, top left) and watermark
    (white, 70 % opacity, top right), both inside the top 0-17 % strip."""
    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    margin = round(0.045 * width)
    top = round(0.035 * height)
    size = max(10, round(0.021 * height))
    font = _font(size)
    pad_x, pad_y = round(size * 0.55), round(size * 0.3)
    l, t, r, b = font.getbbox(label)
    box = (margin, top, margin + (r - l) + 2 * pad_x, top + (b - t) + 2 * pad_y)
    d.rounded_rectangle(box, radius=(box[3] - box[1]) // 2, fill=(10, 14, 28, 190),
                        outline=(255, 255, 255, 140), width=max(1, size // 14))
    d.text((box[0] + pad_x - l, box[1] + pad_y - t), label, font=font, fill=(255, 255, 255, 255))
    wy = (box[1] + box[3]) // 2
    d.text((width - margin, wy), watermark, font=font, anchor="rm", fill=(255, 255, 255, 180),
           stroke_width=max(1, size // 12), stroke_fill=(0, 0, 0, 120))
    img.save(path)
    return Path(path)

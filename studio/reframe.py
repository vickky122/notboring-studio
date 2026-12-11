"""Export a finished film in other screen shapes (16:9 laptop, 1:1 square, 4:5 feed, 3:4).

Standalone and additive: nothing in the live pipeline calls this. The film itself is made
9:16 (shots, caption bands and Critic checks are all tuned for tall frames); this puts the
FINISHED vertical film, unchanged, in the middle of a wider canvas whose background is a
blurred, enlarged copy of the same film (the same look as the Editor's blur_pad fit).
So the burnt-in "AI-generated" label, watermark and captions stay inside the film and are
never cropped. Audio is copied untouched (loudness is unchanged).

    python -m studio.reframe jobs/<id>/final.mp4                 # 16:9, 1:1 and 4:5
    python -m studio.reframe jobs/<id>/final.mp4 --to 16:9
    python -m studio.reframe jobs/<id>/final.mp4 --to 1:1 --out /tmp/square.mp4

Outputs sit beside the source as final_16x9.mp4, final_1x1.mp4, final_4x5.mp4.
This is NOT a native re-frame: a true 16:9 film would need re-framed shots and new caption bands.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

# name -> (width, height). All even; 9:16 is the native shape and is not exported again.
FORMATS: dict[str, tuple[int, int]] = {
    "16:9": (1920, 1080),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "3:4": (1080, 1440),
}
TIMEOUT_S = 300          # a hung ffmpeg must not hang the caller


class ReframeError(RuntimeError):
    pass


def suffix(fmt: str) -> str:
    return fmt.replace(":", "x")


def default_out(src: Path, fmt: str) -> Path:
    return src.with_name(f"{src.stem}_{suffix(fmt)}.mp4")


def probe(src: Path) -> dict:
    p = subprocess.run(
        ["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(src)],
        capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        raise ReframeError(f"ffprobe could not read {src}: {p.stderr.strip()[-300:]}")
    j = json.loads(p.stdout)
    v = next((s for s in j.get("streams", []) if s.get("codec_type") == "video"), None)
    if not v:
        raise ReframeError(f"{src} has no video stream")
    return {"width": int(v["width"]), "height": int(v["height"]),
            "has_audio": any(s.get("codec_type") == "audio" for s in j["streams"]),
            "duration": float(j.get("format", {}).get("duration") or 0)}


def filter_graph(canvas_w: int, canvas_h: int) -> str:
    """Blurred, enlarged copy fills the canvas; the film is scaled to fit its height and centred."""
    return (
        f"[0:v]split=2[bg][fg];"
        f"[bg]scale={canvas_w}:{canvas_h}:force_original_aspect_ratio=increase,"
        f"crop={canvas_w}:{canvas_h},boxblur=28:6,eq=brightness=-0.06[bgb];"
        f"[fg]scale=-2:{canvas_h}[fgs];"
        f"[bgb][fgs]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]"
    )


def reframe(src: Path, fmt: str, out: Path | None = None) -> Path:
    if fmt not in FORMATS:
        raise ReframeError(f"unknown format {fmt!r}; choose from {', '.join(FORMATS)} (9:16 is the native shape)")
    src = Path(src)
    if not src.is_file():
        raise ReframeError(f"no such file: {src}")
    info = probe(src)
    w, h = FORMATS[fmt]
    out = Path(out) if out else default_out(src, fmt)
    if out.resolve() == src.resolve():
        raise ReframeError("the output would overwrite the source film")
    tmp = out.with_name(out.stem + ".part.mp4")           # only a finished file gets the final name
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
           "-filter_complex", filter_graph(w, h), "-map", "[v]"]
    cmd += ["-map", "0:a", "-c:a", "copy"] if info["has_audio"] else ["-an"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-movflags", "+faststart", str(tmp)]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        tmp.unlink(missing_ok=True)
        raise ReframeError(f"ffmpeg timed out after {TIMEOUT_S} s") from None
    if p.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise ReframeError(f"ffmpeg failed: {p.stderr.strip()[-400:]}")
    tmp.replace(out)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.reframe", description=__doc__.split("\n\n")[0])
    ap.add_argument("film", type=Path, help="a finished film, e.g. jobs/<id>/final.mp4")
    ap.add_argument("--to", nargs="+", choices=list(FORMATS), default=list(FORMATS), help="shapes to export (default: all)")
    ap.add_argument("--out", type=Path, help="output file (only with a single --to)")
    a = ap.parse_args(argv)
    if a.out and len(a.to) != 1:
        ap.error("--out needs exactly one --to")
    try:
        for fmt in a.to:
            out = reframe(a.film, fmt, a.out)
            print(f"{fmt}: {out}")
    except ReframeError as e:
        print(f"reframe: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Editor agent (T-006): frames + voice.wav + timeline.json + shots.json -> final.mp4 + qc.json.

    from studio.agents.editor import assemble, EditorError
    qc = assemble(job_dir, tier="draft")

Reads from job_dir (T-029 writes these):
  frames/NNNNN.png|jpg   numbered frames from three_runner.mjs at the tier's fps and size
  voice.wav, timeline.json   from studio.agents.voice.run_voice
  shots.json             from studio.agents.director.direct_film (film length = last shot end)
  script.json            the Writer's script (caption text); or pass script=
Writes: captions.ass, captions/cap_NNN.png (when ffmpeg lacks libass), branding.png,
  video.mp4 (7a), voice_limited.wav + voice_norm.wav (7b), final.mp4, qc.json.

Film length = max(last shot end, voice length); frames needed = ceil(length x fps), so the
video always covers the whole voice (the mux never trims the last word).
Fewer frames -> the last frame is held; more -> trimmed. Audio is padded, never stretched.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Callable

from studio.providers.tiers import load_tiers
from studio.render import assemble as av
from studio.render import captions as cap

LUFS_TOLERANCE = 0.5


class EditorError(RuntimeError):
    pass


def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text())
    except FileNotFoundError:
        raise EditorError(f"missing input: {path}") from None


def film_seconds(shots: dict | None, timeline: list[dict], voice_seconds: float) -> float:
    ends = [voice_seconds] + [float(t["end"]) for t in timeline]
    if shots and shots.get("shots"):
        ends += [float(s["start"]) + float(s["seconds"]) for s in shots["shots"]]
    return max(ends)


def add_label_line(branding_png: Path, ai_label: str, width: int, height: int) -> None:
    """ai_label = "AI-generated \u00b7 <extra>" (e.g. a consented own-voice film, T-051). The normal
    AI-generated pill stays exactly where it is; <extra> is drawn as a second pill right under it,
    same style, because one long pill would run under the watermark. Still inside the top 17 %."""
    from PIL import Image, ImageDraw
    head, sep, extra = ai_label.partition(" \u00b7 ")
    if head != cap.AI_LABEL or not sep or not extra.strip():
        raise EditorError(f"ai_label must start with {cap.AI_LABEL!r} + ' \u00b7 ': {ai_label!r}")
    img = Image.open(branding_png).convert("RGBA")
    d = ImageDraw.Draw(img)
    margin, top = round(0.045 * width), round(0.035 * height)   # as captions.render_branding
    size = max(10, round(0.021 * height))
    font = cap._font(size)
    pad_x, pad_y = round(size * 0.55), round(size * 0.3)
    _, t0, _, b0 = font.getbbox(cap.AI_LABEL)
    y = top + (b0 - t0) + 2 * pad_y + round(size * 0.4)          # under the first pill
    l, t, r, b = font.getbbox(extra)
    box = (margin, y, margin + (r - l) + 2 * pad_x, y + (b - t) + 2 * pad_y)
    if box[2] > width - margin or box[3] > 0.17 * height:
        raise EditorError(f"ai_label does not fit the top strip: {ai_label!r}")
    d.rounded_rectangle(box, radius=(box[3] - box[1]) // 2, fill=(10, 14, 28, 190),
                        outline=(255, 255, 255, 140), width=max(1, size // 14))
    d.text((box[0] + pad_x - l, box[1] + pad_y - t), extra, font=font, fill=(255, 255, 255, 255))
    img.save(branding_png)


def assemble(job_dir: str | Path, tier: str = "draft", *, script: dict | None = None,
             frames_dir: str | Path | None = None, fps: float | None = None,
             size: tuple[int, int] | None = None, captions_mode: str = "auto",
             check: Callable[[], None] | None = None, ai_label: str | None = None) -> dict[str, Any]:
    """Build job_dir/final.mp4 and write job_dir/qc.json; returns the qc dict.

    tier: key of studio/tiers.json (fps + resolution); fps/size override it (tests).
    script: the Writer's script; default job_dir/script.json (captions are skipped, with a
      warning in qc, if neither exists).
    captions_mode: "auto" (libass if ffmpeg has it, else PNG overlays) | "ass" | "overlay".
    qc keys: ok, lufs, lufs_target, lufs_ok, true_peak, duration, frames, expected_frames,
      frames_ok, fps, width, height, held_frames, trimmed_frames, captions, captions_mode, warnings...
    check: called before each ffmpeg step; it raises to stop (the pipeline passes run.check_cancel, T-043).
    Raises EditorError on missing inputs or an ffmpeg failure.
    """
    check = check or (lambda: None)
    t0 = time.monotonic()
    job = Path(job_dir)
    tiers = load_tiers()
    if tier not in tiers:
        raise EditorError(f"unknown tier {tier!r}")
    fps = float(fps or tiers[tier]["fps"])
    width, height = size or tuple(tiers[tier]["resolution"])
    warnings: list[str] = []

    voice_wav = job / "voice.wav"
    if not voice_wav.is_file():
        raise EditorError(f"missing input: {voice_wav}")
    timeline = _read_json(job / "timeline.json")
    shots = _read_json(job / "shots.json") if (job / "shots.json").is_file() else None
    if shots is None:
        warnings.append("no shots.json: film length = voice length")
    if script is None and (job / "script.json").is_file():
        script = _read_json(job / "script.json")
    if script is None:
        warnings.append("no script: captions skipped")

    try:
        check()
        frames = av.scan_frames(Path(frames_dir) if frames_dir else job / "frames")
        voice_seconds = av.probe_audio_seconds(voice_wav)
        seconds = film_seconds(shots, timeline, voice_seconds)
        # ceil (1/1000-frame slack for rounded shot times): the frame grid must cover the voice
        n_frames = math.ceil(seconds * fps - 1e-3)
        length = n_frames / fps   # the film's exact length on the frame grid
        if frames["size"] != (width, height):
            warnings.append(f"frames are {frames['size'][0]}x{frames['size'][1]}, scaled to {width}x{height}")

        # captions + branding
        events = cap.caption_events(script, timeline) if script else []
        ass_path = cap.write_ass(events, job / "captions.ass", width, height)
        mode = captions_mode
        if mode == "auto":
            mode = "ass" if av.has_filter("ass") else "overlay"
        if mode == "ass" and not av.has_filter("ass"):
            raise EditorError("captions_mode='ass' but this ffmpeg has no libass (ass filter)")
        pngs = None
        if mode == "overlay":
            y0 = cap.band_box(height)[0]
            files = cap.render_caption_pngs(events, job / "captions", width, height)
            pngs = [(f, ev["start"], ev["end"], y0) for f, ev in zip(files, events)]
        branding = cap.render_branding(job / "branding.png", width, height)
        if ai_label and ai_label != cap.AI_LABEL:
            add_label_line(branding, ai_label, width, height)

        # 7a video only
        check()
        video = av.render_video(frames, job / "video.mp4", fps=fps, size=(width, height), n_frames=n_frames,
                                ass_path=ass_path if mode == "ass" and events else None,
                                fonts_dir=cap.FONTS_DIR, caption_pngs=pngs, branding_png=branding)
        # 7b limiter -> two-pass loudnorm -> mux with -c:v copy + fresh AAC
        check()
        audio = av.normalize_voice(voice_wav, job, seconds=length)
        check()
        final = av.mux(video, Path(audio["voice_norm"]), job / "final.mp4")
        # 8 measure the FINAL file; one gain correction + re-mux if AAC moved it
        loud = av.measure_lufs(final)
        correction = 0.0
        if abs(loud["lufs"] - av.TARGET_LUFS) > 0.2:
            correction = round(av.TARGET_LUFS - loud["lufs"], 2)
            check()
            fixed = av.apply_gain(Path(audio["voice_norm"]), job / "voice_norm_fixed.wav", correction)
            final = av.mux(video, fixed, job / "final.mp4")
            loud = av.measure_lufs(final)
        info = av.probe(final)
        # the voice must end inside the VIDEO stream (frames / fps), not just the container
        voice_clipped = round(max(0.0, voice_seconds - info["frames"] / fps), 3)
        if voice_clipped > 0.02:
            warnings.append(f"voice ({voice_seconds:.3f} s) is {voice_clipped:.3f} s longer than final.mp4")
    except av.AssembleError as e:
        raise EditorError(str(e)) from e

    lufs_ok = abs(loud["lufs"] - av.TARGET_LUFS) <= LUFS_TOLERANCE
    frames_ok = info["frames"] == n_frames
    qc = {
        "ok": lufs_ok and frames_ok and voice_clipped <= 0.02,
        "final": str(final),
        "lufs": loud["lufs"], "lufs_target": av.TARGET_LUFS, "lufs_ok": lufs_ok,
        "true_peak": loud["true_peak"], "lra": loud["lra"], "lufs_correction_db": correction,
        "duration": info["duration"], "film_seconds": round(length, 3), "voice_seconds": voice_seconds,
        "voice_clipped_seconds": voice_clipped,
        "frames": info["frames"], "expected_frames": n_frames, "frames_ok": frames_ok, "fps": info["fps"],
        "width": info["width"], "height": info["height"],
        "input_frames": frames["count"], "held_frames": max(0, n_frames - frames["count"]),
        "trimmed_frames": max(0, frames["count"] - n_frames),
        "captions": len(events), "captions_mode": mode, "caption_band": list(cap.BAND),
        "font": cap.FONT_NAME, "ai_label": ai_label or cap.AI_LABEL, "watermark": cap.WATERMARK,
        "video_codec": info["video_codec"], "crf": av.CRF,
        "audio_codec": info["audio_codec"], "audio_bitrate": info["audio_bitrate"],
        "audio_rate": info["audio_rate"], "audio_channels": info["audio_channels"],
        "limiter_ceiling_db": audio["limiter_ceiling_db"], "pre_lufs": audio["pre_lufs"],
        "tier": tier, "warnings": warnings, "wall_seconds": round(time.monotonic() - t0, 2),
    }
    (job / "qc.json").write_text(json.dumps(qc, indent=1))
    return qc


if __name__ == "__main__":  # python -m studio.agents.editor jobs/<id> [tier]
    import sys
    print(json.dumps(assemble(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "draft"), indent=1))

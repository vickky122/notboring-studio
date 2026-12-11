"""ffmpeg steps for the Editor (T-006, docs/PIPELINE.md step 7). Each step is its own
ffmpeg command, never one combined render+mux (lesson: that lost 3 LU).

7a render_video : numbered frames -> tmix + eq -> captions -> AI label/watermark -> H.264 CRF 20
7b normalize_voice : limiter, then two-pass loudnorm to the target, padded with silence to the film length
   mux : video (-c:v copy) + normalized voice (fresh -c:a aac -b:a 192k)
8  probe / measure_lufs : checks on the FINAL file
"""
from __future__ import annotations

import functools
import json
import re
import subprocess
from pathlib import Path
from typing import Any

TARGET_LUFS = -15.3
TRUE_PEAK = -1.5
LRA = 11.0
AUDIO_RATE = 48000
CRF = 20
# sample-peak limiter ceiling (alimiter limits sample peaks): 0.5 dB under the true-peak target
# leaves room for inter-sample peaks and the AAC encode
RELIMIT_CEILING_DB = TRUE_PEAK - 0.5
FRAME_RE = re.compile(r"^(\d+)\.(png|jpg|jpeg)$", re.IGNORECASE)


class AssembleError(RuntimeError):
    pass


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0:
        raise AssembleError(f"{cmd[0]} failed ({p.returncode}): {' '.join(cmd[:12])} ...\n{p.stderr[-2000:]}")
    return p


@functools.lru_cache(maxsize=None)
def has_filter(name: str) -> bool:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True)
    return any(len(parts := line.split()) >= 2 and parts[1] == name for line in p.stdout.splitlines())


# ---------- frames ----------

def scan_frames(frames_dir: Path) -> dict[str, Any]:
    """Find the numbered frame sequence: {pattern, start, count, ext, size}. The sequence
    must be contiguous (the runner names frames %05d by global frame number)."""
    frames_dir = Path(frames_dir)
    found = []
    for f in frames_dir.iterdir() if frames_dir.is_dir() else []:
        m = FRAME_RE.match(f.name)
        if m:
            found.append((int(m.group(1)), m.group(1), m.group(2)))
    if not found:
        raise AssembleError(f"no numbered PNG/JPG frames in {frames_dir}")
    exts = {e.lower() for _, _, e in found}
    widths = {len(s) for _, s, _ in found}
    if len(exts) != 1 or len(widths) != 1:
        raise AssembleError(f"mixed frame names in {frames_dir}: extensions {exts}, digit widths {widths}")
    nums = sorted(n for n, _, _ in found)
    missing = sorted(set(range(nums[0], nums[-1] + 1)) - set(nums))
    if missing:
        raise AssembleError(f"{len(missing)} frames missing in {frames_dir}, first {missing[:5]}")
    ext = found[0][2]
    width = widths.pop()
    first = frames_dir / f"{nums[0]:0{width}d}.{ext}"
    w, h = probe_size(first)
    return {"pattern": str(frames_dir / f"%0{width}d.{ext}"), "start": nums[0],
            "count": len(nums), "ext": ext, "size": (w, h)}


def probe_size(path: Path) -> tuple[int, int]:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height", "-of", "json", str(path)]).stdout
    s = json.loads(out)["streams"][0]
    return int(s["width"]), int(s["height"])


# ---------- 7a: video ----------

def render_video(frames: dict[str, Any], out: Path, *, fps: float, size: tuple[int, int],
                 n_frames: int, ass_path: Path | None = None, fonts_dir: Path | None = None,
                 caption_pngs: list[tuple[Path, float, float, int]] | None = None,
                 branding_png: Path | None = None) -> Path:
    """Frames -> video.mp4 with exactly n_frames frames (last frame held if short).
    Captions: ass_path (libass) or caption_pngs [(png, start, end, y)], never both."""
    w, h = size
    inputs = ["-framerate", f"{fps:g}", "-start_number", str(frames["start"]), "-i", frames["pattern"]]
    chain = []
    if tuple(frames["size"]) != (w, h):
        chain.append(f"scale={w}:{h}:flags=lanczos")
    chain += ["tmix=frames=3:weights='1 2 1'", "eq=contrast=1.04:saturation=1.06", "format=yuv420p"]
    hold = n_frames - frames["count"]
    if hold > 0:
        chain.append(f"tpad=stop_mode=clone:stop={hold}")
    if ass_path is not None:
        esc = str(ass_path).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")
        fd = str(fonts_dir).replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'") if fonts_dir else None
        chain.append(f"ass='{esc}'" + (f":fontsdir='{fd}'" if fd else ""))
    graph = ["[0:v]" + ",".join(chain) + "[v0]"]
    last, k = "v0", 0
    for i, (png, start, end, y) in enumerate(caption_pngs or []):
        inputs += ["-i", str(png)]
        k += 1
        graph.append(f"[{last}][{k}:v]overlay=x=0:y={y}:enable='gte(t,{start:.3f})*lt(t,{end:.3f})'[c{i}]")
        last = f"c{i}"
    if branding_png is not None:
        inputs += ["-i", str(branding_png)]
        k += 1
        graph.append(f"[{last}][{k}:v]overlay=x=0:y=0[vb]")
        last = "vb"
    graph.append(f"[{last}]format=yuv420p[vout]")
    script = Path(out).with_suffix(".filter.txt")
    script.write_text(";\n".join(graph))
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
         "-/filter_complex", str(script), "-map", "[vout]", "-frames:v", str(n_frames), "-r", f"{fps:g}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", str(CRF), "-pix_fmt", "yuv420p",
         "-movflags", "+faststart", str(out)])
    return Path(out)


# ---------- 7b: audio ----------

def measure_lufs(path: Path) -> dict[str, float]:
    """EBU R128 integrated loudness (LUFS), LRA and true peak (dBTP) of a file's audio."""
    p = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-map", "a:0",
             "-af", "ebur128=peak=true", "-f", "null", "-"])
    summary = p.stderr[p.stderr.rfind("Summary:"):]
    def grab(label: str) -> float:
        m = re.search(label + r":\s+(-?[\d.]+|-inf)", summary)
        if not m:
            raise AssembleError(f"ebur128: no {label} in output for {path}")
        return float("-inf") if m.group(1) == "-inf" else float(m.group(1))
    return {"lufs": grab("I"), "lra": grab("LRA"), "true_peak": grab("Peak")}


def probe_audio_seconds(path: Path) -> float:
    out = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)]).stdout
    return round(float(out.strip()), 3)


def _loudnorm_pass1(path: Path) -> dict[str, str]:
    p = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
             f"loudnorm=I={TARGET_LUFS}:TP={TRUE_PEAK}:LRA={LRA}:print_format=json", "-f", "null", "-"])
    blob = p.stderr[p.stderr.rfind("{"):p.stderr.rfind("}") + 1]
    return json.loads(blob)


def normalize_voice(voice_wav: Path, work_dir: Path, *, seconds: float,
                    target: float = TARGET_LUFS) -> dict[str, Any]:
    """1) limiter (ceiling set so peaks land at TRUE_PEAK after the loudnorm gain),
    2) loudnorm pass 1 (measure) and pass 2 (linear, measured values), 48 kHz mono,
    padded with silence to `seconds` (never stretched). Returns paths + measurements."""
    work_dir = Path(work_dir)
    pre = measure_lufs(voice_wav)["lufs"]
    # gain loudnorm will apply = target - pre; peaks above TRUE_PEAK - gain would clip/force dynamic mode
    # RELIMIT_CEILING_DB (0.5 dB under the true-peak target) leaves room for inter-sample peaks + AAC
    def ceiling_for(lufs: float) -> float:
        return min(-1.0, max(-18.0, RELIMIT_CEILING_DB - (target - lufs))) if lufs != float("-inf") else -1.0

    ceiling_db = ceiling_for(pre)
    limited = work_dir / "voice_limited.wav"
    for _ in range(3):
        run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(voice_wav), "-af",
             f"aresample={AUDIO_RATE},alimiter=limit={10 ** (ceiling_db / 20):.4f}:attack=5:release=50:level=0:latency=1",
             "-ac", "1", "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", str(limited)])
        m = _loudnorm_pass1(limited)
        # limiting lowers the loudness, so loudnorm's gain grows: re-limit until the peaks still fit
        again = ceiling_for(float(m["input_i"]))
        if again >= ceiling_db - 0.1:
            break
        ceiling_db = again
    norm = work_dir / "voice_norm.wav"
    ln = (f"loudnorm=I={target}:TP={TRUE_PEAK}:LRA={LRA}:measured_I={m['input_i']}:"
          f"measured_TP={m['input_tp']}:measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:"
          f"offset={m['target_offset']}:linear=true")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(limited), "-af",
         f"{ln},aresample={AUDIO_RATE},apad=whole_dur={seconds:.6f}", "-t", f"{seconds:.6f}",
         "-ac", "1", "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", str(norm)])
    return {"voice_limited": str(limited), "voice_norm": str(norm), "pre_lufs": pre,
            "limiter_ceiling_db": round(ceiling_db, 2), "pass1": m}


def apply_gain(src: Path, dest: Path, gain_db: float) -> Path:
    """Plain gain; a positive gain is followed by a limiter (4x oversampled, ceiling
    RELIMIT_CEILING_DB) so the boosted peaks never pass the true-peak target or clip."""
    af = f"volume={gain_db:.2f}dB"
    if gain_db > 0:
        af += (f",aresample={AUDIO_RATE * 4},alimiter=limit={10 ** (RELIMIT_CEILING_DB / 20):.4f}"
               f":attack=5:release=50:level=0:latency=1,aresample={AUDIO_RATE}")
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src), "-af",
         af, "-ac", "1", "-ar", str(AUDIO_RATE), "-c:a", "pcm_s16le", str(dest)])
    return Path(dest)


def correct_loudness(video: Path, voice: Path, out: Path, *, work_dir: Path, measured: float,
                     passes: int = 1, tolerance: float = 0.5, target: float = TARGET_LUFS) -> dict[str, Any]:
    """Extra gain-correction passes for a muxed file whose loudness is still outside target +/- tolerance
    (the Editor's own fix-up gain re-limits a boost, which can leave it short). Each pass gains the voice
    by the remaining difference (apply_gain re-limits a boost), re-muxes `video` (-c:v copy) into `out`
    and re-measures the final file. Returns {lufs, true_peak, lra, passes, gain_db, voice}."""
    work_dir = Path(work_dir)
    loud = {"lufs": measured}
    total_gain, done, src = 0.0, 0, Path(voice)
    while done < passes and abs(loud["lufs"] - target) > tolerance and loud["lufs"] != float("-inf"):
        done += 1
        gain = round(target - loud["lufs"], 2)
        dest = work_dir / f"voice_norm_pass{done + 1}.wav"
        apply_gain(src, dest, gain)
        mux(video, dest, out)
        loud = measure_lufs(out)
        total_gain += gain
        src = dest
    return {**loud, "passes": done, "gain_db": round(total_gain, 2), "voice": str(src)}


def ensure_loudness(job_dir: Path, qc: dict[str, Any], *, passes: int = 1,
                    tolerance: float = 0.5, check=None) -> dict[str, Any]:
    """After the Editor (studio.agents.editor.assemble): if qc says the final file is outside
    target +/- tolerance, run correct_loudness on job_dir/video.mp4 + the last voice wav, then update
    qc (lufs, true_peak, lra, lufs_ok, ok, lufs_correction_db, lufs_extra_passes) and job_dir/qc.json."""
    job = Path(job_dir)
    qc.setdefault("lufs_extra_passes", 0)
    if qc.get("lufs_ok") or abs(qc["lufs"] - TARGET_LUFS) <= tolerance:
        (job / "qc.json").write_text(json.dumps(qc, indent=1))
        return qc
    if check is not None:   # T-043: a cancelled film runs no more ffmpeg
        check()
    voice = job / "voice_norm_fixed.wav"
    if not voice.is_file():
        voice = job / "voice_norm.wav"
    r = correct_loudness(job / "video.mp4", voice, Path(qc.get("final") or job / "final.mp4"), work_dir=job,
                         measured=qc["lufs"], passes=passes, tolerance=tolerance)
    lufs_ok = abs(r["lufs"] - TARGET_LUFS) <= tolerance
    qc.update(lufs=r["lufs"], true_peak=r["true_peak"], lra=r["lra"], lufs_ok=lufs_ok,
              lufs_correction_db=round(float(qc.get("lufs_correction_db") or 0) + r["gain_db"], 2),
              lufs_extra_passes=r["passes"])
    qc["ok"] = lufs_ok and bool(qc.get("frames_ok", True)) and float(qc.get("voice_clipped_seconds") or 0) <= 0.02
    (job / "qc.json").write_text(json.dumps(qc, indent=1))
    return qc


def mux(video: Path, audio: Path, out: Path) -> Path:
    """Attach the voice: video stream copied untouched, fresh AAC 192k."""
    run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(video), "-i", str(audio),
         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(out)])
    return Path(out)


# ---------- 8: checks on the final file ----------

def probe(path: Path) -> dict[str, Any]:
    """Duration, exact video frame count (packets read), fps, size and codecs."""
    out = run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
               "stream=codec_type,codec_name,width,height,r_frame_rate,nb_read_packets,bit_rate,sample_rate,channels"
               ":format=duration", "-of", "json", str(path)]).stdout
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    a = next((s for s in j["streams"] if s["codec_type"] == "audio"), None)
    num, den = (int(x) for x in v["r_frame_rate"].split("/"))
    return {
        "duration": round(float(j["format"]["duration"]), 3),
        "frames": int(v["nb_read_packets"]),
        "fps": round(num / den, 3),
        "width": int(v["width"]), "height": int(v["height"]),
        "video_codec": v["codec_name"],
        "audio_codec": a["codec_name"] if a else None,
        "audio_bitrate": int(a["bit_rate"]) if a and a.get("bit_rate") else None,
        "audio_rate": int(a["sample_rate"]) if a else None,
        "audio_channels": int(a["channels"]) if a else None,
    }

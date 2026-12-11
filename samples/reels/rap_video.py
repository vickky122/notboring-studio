"""Rap spec -> synced voice + beat -> beat-locked lyric video.

    python samples/reels/rap_video.py samples/raps/dns.json [--title "..."] [--icons 🌐,📖,...]

Writes jobs/<spec.out>/rap_mix.wav (rap_engine.py), renders kits/rap_lyric, muxes at -14.5 LUFS into jobs/raps/out/<slug>.mp4.
"""
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = str(ROOT / ".venv" / "bin" / "python")


def main(spec_path: str) -> None:
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    subprocess.run([PY, str(ROOT / "samples/reels/rap_engine.py"), spec_path], check=True, cwd=ROOT)
    job = ROOT / "jobs" / spec["out"]
    ly = json.loads((job / "lyrics.json").read_text(encoding="utf-8"))
    hook = spec.get("crash", [])
    hook = list(range(hook[0], len(spec["bars"]))) if hook else []
    shot = {"id": 1, "line_id": 1, "engine": "2d", "camera": "lyric", "start": 0, "seconds": ly["seconds"],
            "headline": spec.get("title", ""), "caption": "",
            "kit_params": {"bpm": spec["bpm"], "t0": ly["intro"], "lyrics": ly["lyrics"], "icons": spec.get("icons", []),
                           "accent": spec.get("accent", "#ffc21a"), "hook": hook, "nbars": len(spec["bars"]),
                           "intro": spec.get("intro", ""), "intro_icon": spec.get("intro_icon", "🎤")}}
    (job / "shots.json").write_text(json.dumps({"film": {"title": spec.get("title", "")}, "shots": [shot]}, ensure_ascii=False))
    n = round(ly["seconds"] * 30); per = -(-n // 6); procs = []
    frames = job / "frames"; subprocess.run(["rm", "-rf", str(frames)])
    for p in range(6):
        a, b = p * per, min(n - 1, p * per + per - 1)
        if a > b: continue
        procs.append(subprocess.Popen(["node", "studio/render/three_runner.mjs", "kits/rap_lyric", str(job / "shots.json"), str(frames),
                                       "--from", str(a), "--to", str(b), "--fps", "30", "--width", "1080", "--height", "1920"],
                                      cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
    for pr in procs:
        if pr.wait(): sys.exit("render failed: " + pr.stderr.read().decode()[-400:])
    out = ROOT / "jobs/raps/out"; out.mkdir(parents=True, exist_ok=True)
    slug = spec["out"].split("/")[-1]
    ff = lambda *a: subprocess.run(["ffmpeg", "-v", "error", "-y", *a], check=True)  # noqa: E731
    ff("-i", str(job / "rap_mix.wav"), "-af", "loudnorm=I=-14.5:TP=-1.2:LRA=7", "-ar", "48000", str(job / "rap_norm.wav"))
    ff("-framerate", "30", "-i", str(frames / "%05d.png"), "-i", str(job / "rap_norm.wav"), "-map", "0:v", "-map", "1:a",
       "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
       "-shortest", "-movflags", "+faststart", str(out / f"{slug}.mp4"))
    subprocess.run(["rm", "-rf", str(frames)])
    print(f"{out / (slug + '.mp4')}  {ly['seconds']:.1f} s")


if __name__ == "__main__":
    main(sys.argv[1])

"""macOS `say` voice provider: local, free, offline. Fallback when Kokoro is not
installed (and the default then, see studio.providers.default_voice_name()).

synth: `say -v <voice> -o line.aiff <text>`, then ffmpeg -> 24 kHz mono 16-bit wav
(same format as Kokoro). Kokoro voice ids (e.g. af_heart) map to Samantha, so
callers can pass one voice name whichever engine runs.
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from studio.providers.base import ProviderError, VoiceProvider
from studio.providers.cache import cached, scratch_dir

SAMPLE_RATE = 24000
DEFAULT_VOICE = "Samantha"


def _say_voice(voice: str | None) -> str:
    # Kokoro ids look like "af_heart" / "bm_george"; say voices are capitalised names.
    if not voice or "_" in voice:
        return DEFAULT_VOICE
    return voice


class SayVoice(VoiceProvider):
    name = "say"
    paid = False

    def cache_namespace(self) -> str:
        return f"{self.name}:{SAMPLE_RATE}:s16"

    @staticmethod
    def available() -> bool:
        return bool(shutil.which("say") and shutil.which("ffmpeg"))

    @cached(".wav")
    def synth(self, text: str, voice: str = DEFAULT_VOICE, lang: str = "en") -> Path:
        if not self.available():
            raise ProviderError("say provider needs macOS `say` and ffmpeg on PATH")
        if not text.strip():
            raise ProviderError("say: empty text")
        work = scratch_dir()
        aiff, wav = work / "line.aiff", work / "line.wav"
        # "--" ends options, so text starting with "-" is never read as a flag.
        run = subprocess.run(["say", "-v", _say_voice(voice), "-o", str(aiff), "--", text],
                             capture_output=True, text=True, timeout=120)
        if run.returncode != 0 or not aiff.is_file():
            raise ProviderError(f"say failed ({run.returncode}): {run.stderr.strip()[:300]}")
        conv = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", str(SAMPLE_RATE),
                               "-ac", "1", "-c:a", "pcm_s16le", str(wav)],
                              capture_output=True, text=True, timeout=120)
        if conv.returncode != 0 or not wav.is_file():
            raise ProviderError(f"ffmpeg aiff->wav failed: {conv.stderr.strip()[:300]}")
        return wav

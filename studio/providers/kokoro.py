"""Kokoro (open weights, offline) voice provider. Default voice provider when the
kokoro package is installed (see studio.providers.default_voice_name()).

The kokoro package (and torch) is imported lazily inside synth(), so importing
studio.providers never needs it. The first synth downloads the hexgrad/Kokoro-82M
weights from HuggingFace through kokoro's normal mechanism; after that it is offline.
Output: 24 kHz mono 16-bit wav, natural speed (speed=1).
"""
from __future__ import annotations

import sys
import threading
import wave
from array import array
from pathlib import Path
from typing import Any

from studio.providers.base import ProviderError, VoiceProvider
from studio.providers.cache import cached, scratch_dir

SAMPLE_RATE = 24000
REPO_ID = "hexgrad/Kokoro-82M"
DEFAULT_VOICE = "af_heart"

_pipelines: dict[str, Any] = {}
_pipelines_lock = threading.Lock()


def lang_code(voice: str, lang: str) -> str:
    """Kokoro pipeline language: the voice id's first letter (a=US English,
    b=UK English, h=Hindi, ...); falls back to lang."""
    if voice and len(voice) > 2 and voice[2] == "_":
        return voice[0]
    return {"en": "a", "hi": "h"}.get(lang, "a")


def _pipeline(code: str) -> Any:
    with _pipelines_lock:
        if code not in _pipelines:
            try:
                from kokoro import KPipeline  # lazy: heavy (torch)
            except ImportError as exc:
                raise ProviderError("kokoro is not installed; set VOICE_PROVIDER=say") from exc
            _pipelines[code] = KPipeline(lang_code=code, repo_id=REPO_ID)
        return _pipelines[code]


def _floats(audio: Any) -> list[float]:
    """torch tensor / numpy array / list -> list of floats."""
    if hasattr(audio, "detach"):
        audio = audio.detach().cpu()
    if hasattr(audio, "tolist"):
        audio = audio.tolist()
    return [float(x) for x in audio]


def write_wav(path: Path, samples: list[float], rate: int = SAMPLE_RATE) -> Path:
    """Write float samples in [-1, 1] as mono 16-bit PCM (no numpy needed)."""
    pcm = array("h", (int(max(-1.0, min(1.0, x)) * 32767) for x in samples))
    if sys.byteorder == "big":
        pcm.byteswap()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return path


class KokoroVoice(VoiceProvider):
    name = "kokoro"
    paid = False

    def cache_namespace(self) -> str:
        return f"{self.name}:{REPO_ID}:{SAMPLE_RATE}:speed1"

    @cached(".wav")
    def synth(self, text: str, voice: str = DEFAULT_VOICE, lang: str = "en") -> Path:
        if not text.strip():
            raise ProviderError("kokoro: empty text")
        voice = voice or DEFAULT_VOICE
        pipe = _pipeline(lang_code(voice, lang))
        samples: list[float] = []
        for result in pipe(text, voice=voice, speed=1):
            audio = getattr(result, "audio", None)
            if audio is None and isinstance(result, tuple):
                audio = result[-1]
            if audio is not None:
                samples.extend(_floats(audio))
        if not samples:
            raise ProviderError(f"kokoro produced no audio for {text[:60]!r}")
        return write_wav(scratch_dir() / "line.wav", samples)

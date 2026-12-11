"""Stub providers: paid ones refuse without their key, then pass the spend guard,
then raise NotImplementedError until their real client lands. No network here.

Estimates are conservative USD figures used only for the pre-call guard.
"""
from __future__ import annotations

from pathlib import Path

from studio.providers.base import ClipProvider, VoiceProvider
from studio.providers.cache import cached
from studio.providers.spend import usd_to_inr


class PaidVoiceStub(VoiceProvider):
    paid = True
    usd_per_1k_chars = 0.30

    @cached(".wav")
    def synth(self, text: str, voice: str, lang: str = "en") -> Path:
        self.require_key()
        self.charge(usd_to_inr(self.usd_per_1k_chars * max(len(text), 1) / 1000))
        raise NotImplementedError(f"{self.name} voice is a stub")


class PaidClipStub(ClipProvider):
    paid = True
    key_env = "FAL_KEY"
    usd_per_second = 0.10

    @cached(".mp4")
    def generate(self, prompt: str, ref_image: Path | None, seconds: float) -> Path:
        self.require_key()
        self.charge(usd_to_inr(self.usd_per_second * seconds))
        raise NotImplementedError(f"{self.name} clip is a stub")


class ElevenLabsVoice(PaidVoiceStub):
    name, key_env = "elevenlabs", "ELEVENLABS_API_KEY"


class CartesiaVoice(PaidVoiceStub):
    name, key_env = "cartesia", "CARTESIA_API_KEY"


class AzureVoice(PaidVoiceStub):
    name, key_env, usd_per_1k_chars = "azure", "AZURE_SPEECH_KEY", 0.016


class SarvamVoice(PaidVoiceStub):
    name, key_env, usd_per_1k_chars = "sarvam", "SARVAM_API_KEY", 0.02


class IndicF5Voice(VoiceProvider):
    """Open weights (local, free); not wired yet."""
    name = "indicf5"

    @cached(".wav")
    def synth(self, text: str, voice: str, lang: str = "hi") -> Path:
        raise NotImplementedError("indicf5 voice is a stub")


class FalWanClip(PaidClipStub):
    name, usd_per_second = "fal_wan", 0.10


class FalLtxClip(PaidClipStub):
    name, usd_per_second = "fal_ltx", 0.04


class FalVeoClip(PaidClipStub):
    name, usd_per_second = "fal_veo", 0.75


class FalKlingClip(PaidClipStub):
    name, usd_per_second = "fal_kling", 0.30

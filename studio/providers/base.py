"""Provider interfaces. Every external engine sits behind one of these.

VoiceProvider.synth(text, voice, lang) -> Path to a .wav
ClipProvider.generate(prompt, ref_image, seconds) -> Path to an .mp4
Implementations decorate those methods with @cached(".wav") / @cached(".mp4")
(studio.providers.cache) so identical inputs never call the engine twice.
"""
from __future__ import annotations

import os
from abc import ABC, abstractmethod
from pathlib import Path

from studio.providers import spend


class ProviderError(RuntimeError):
    pass


class MissingKey(ProviderError):
    pass


class Provider(ABC):
    name: str = "?"
    paid: bool = False
    key_env: str | None = None  # env var holding the API key (paid providers)

    def __init__(self, tier_cap_inr: float = 0.0, film_id: str | None = None) -> None:
        self.tier_cap_inr = float(tier_cap_inr)
        self.film_id = film_id

    def cache_namespace(self) -> str:
        """Part of every cache key. Add model/version here when it changes output."""
        return self.name

    def require_key(self) -> str:
        key = os.environ.get(self.key_env or "", "")
        if not key:
            raise MissingKey(f"{self.name}: {self.key_env} is not set; refusing paid call")
        return key

    def charge(self, inr: float) -> None:
        """Refuse (BudgetExceeded) before a paid call if it would pass BUDGET_INR or the tier cap."""
        spend.charge(self.name, inr, self.tier_cap_inr, self.film_id)


class VoiceProvider(Provider):
    @abstractmethod
    def synth(self, text: str, voice: str, lang: str = "en") -> Path:
        """Speak text; return the path of a mono .wav."""


class ClipProvider(Provider):
    @abstractmethod
    def generate(self, prompt: str, ref_image: Path | None, seconds: float) -> Path:
        """Generate a clip; return the path of an .mp4."""

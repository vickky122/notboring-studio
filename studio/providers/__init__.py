"""Provider registry. Pick engines by env:

VOICE_PROVIDER: kokoro | say | myvoice (opt-in, consent-gated) | indicf5 | cartesia | azure | sarvam | elevenlabs
                default: kokoro if `from kokoro import KPipeline` works, else say (macOS)
CLIP_PROVIDER:  none (default) | fal_wan | fal_ltx | fal_veo | fal_kling

get_voice_provider(tier=..., film_id=...) -> VoiceProvider
get_clip_provider(tier=..., film_id=...)  -> ClipProvider | None  (None = no clip engine)
The tier's cap_inr is handed to the provider for the spend guard. Tiers come from
set_tiers() (main.py's startup hook should pass app.state.tiers), else tiers.json
is loaded once on first use and kept; it is never re-read per call.
Importing this package imports no engine SDKs; kokoro is imported only when a
default voice is picked (VOICE_PROVIDER unset, no name) or Kokoro synthesises.
"""
from __future__ import annotations

import functools
import importlib.util
import os
from typing import Any, Callable

from studio.providers.base import ClipProvider, MissingKey, ProviderError, VoiceProvider
from studio.providers.kokoro import KokoroVoice
from studio.providers.myvoice import MyVoice
from studio.providers.say import SayVoice
from studio.providers.spend import BudgetExceeded
from studio.providers.stubs import (AzureVoice, CartesiaVoice, ElevenLabsVoice, FalKlingClip,
                                    FalLtxClip, FalVeoClip, FalWanClip, IndicF5Voice, SarvamVoice)
from studio.providers.tiers import load_tiers, tier_cap_inr

VOICE_PROVIDERS: dict[str, type[VoiceProvider]] = {
    c.name: c for c in (KokoroVoice, SayVoice, MyVoice, IndicF5Voice, CartesiaVoice, AzureVoice, SarvamVoice,
                        ElevenLabsVoice)
}
CLIP_PROVIDERS: dict[str, type[ClipProvider] | None] = {
    "none": None, **{c.name: c for c in (FalWanClip, FalLtxClip, FalVeoClip, FalKlingClip)}
}

__all__ = ["VoiceProvider", "ClipProvider", "ProviderError", "MissingKey", "BudgetExceeded",
           "get_voice_provider", "get_clip_provider", "VOICE_PROVIDERS", "CLIP_PROVIDERS",
           "default_voice_name", "kokoro_importable", "set_tiers"]

_TIERS: dict[str, dict[str, Any]] | None = None


def set_tiers(tiers: dict[str, dict[str, Any]] | None) -> None:
    """Use these (already validated) tiers; None = load tiers.json again on next use."""
    global _TIERS
    _TIERS = tiers


def _tiers() -> dict[str, dict[str, Any]]:
    global _TIERS
    if _TIERS is None:
        _TIERS = load_tiers()
    return _TIERS


@functools.lru_cache(maxsize=1)
def kokoro_importable() -> bool:
    """True when `from kokoro import KPipeline` works. Tried once per process (cached),
    only when a default voice is actually needed; loads no weights."""
    if importlib.util.find_spec("kokoro") is None:
        return False
    try:
        from kokoro import KPipeline  # noqa: F401
    except Exception:  # broken install, missing torch/espeak, etc.
        return False
    return True


def default_voice_name() -> str:
    """kokoro when it actually imports (checked once, cached), else say."""
    return "kokoro" if kokoro_importable() else "say"


def _pick(kind: str, env: str, default: Callable[[], str], registry: dict, name: str | None) -> type | None:
    choice = (name or os.environ.get(env) or default()).strip().lower()
    if choice not in registry:
        raise ProviderError(f"unknown {kind} provider {choice!r} ({env}); expected one of {list(registry)}")
    return registry[choice]


def get_voice_provider(name: str | None = None, *, tier: str = "draft",
                       film_id: str | None = None) -> VoiceProvider:
    cls = _pick("voice", "VOICE_PROVIDER", default_voice_name, VOICE_PROVIDERS, name)
    return cls(tier_cap_inr(tier, _tiers()), film_id)


def get_clip_provider(name: str | None = None, *, tier: str = "draft",
                      film_id: str | None = None) -> ClipProvider | None:
    cls = _pick("clip", "CLIP_PROVIDER", lambda: "none", CLIP_PROVIDERS, name)
    cap = tier_cap_inr(tier, _tiers())  # validates the tier even when no clip engine is chosen
    return cls(cap, film_id) if cls else None

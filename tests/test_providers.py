import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import providers  # noqa: E402
from studio.providers import spend  # noqa: E402
from studio.providers.base import ClipProvider, MissingKey, ProviderError, VoiceProvider  # noqa: E402
from studio.providers.cache import cache_key, cached  # noqa: E402
from studio.providers.spend import BudgetExceeded  # noqa: E402


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("BUDGET_INR", "500")
    monkeypatch.setenv("USD_INR", "84")
    for k in ("VOICE_PROVIDER", "CLIP_PROVIDER", "ELEVENLABS_API_KEY", "FAL_KEY"):
        monkeypatch.delenv(k, raising=False)


class FakeVoice(VoiceProvider):
    name = "fake"

    def __init__(self, tmp: Path):
        super().__init__(0.0)
        self.tmp, self.calls = tmp, 0

    @cached(".wav")
    def synth(self, text, voice, lang="en"):
        self.calls += 1
        out = self.tmp / f"raw{self.calls}.wav"
        out.write_bytes(f"{text}|{voice}|{lang}".encode())
        return out


class FakeClip(ClipProvider):
    name = "fakeclip"

    def __init__(self, tmp: Path):
        super().__init__(0.0)
        self.tmp, self.calls = tmp, 0

    @cached(".mp4")
    def generate(self, prompt, ref_image, seconds):
        self.calls += 1
        out = self.tmp / f"clip{self.calls}.mp4"
        out.write_bytes(b"mp4")
        return out


# --- cache ---------------------------------------------------------------

def test_second_identical_call_served_from_cache(tmp_path):
    v = FakeVoice(tmp_path)
    a = v.synth("hello", "af_heart", "en")
    b = v.synth("hello", voice="af_heart")  # same inputs (lang default), kwargs form
    assert v.calls == 1
    assert a == b and a.read_bytes() == b"hello|af_heart|en"
    assert str(a).startswith(os.environ["AUTEUR_CACHE_DIR"])
    v.synth("hello", "am_adam", "en")
    assert v.calls == 2


def test_cache_survives_new_instance_and_namespace_separates(tmp_path):
    FakeVoice(tmp_path).synth("x", "v")
    v2 = FakeVoice(tmp_path)
    v2.synth("x", "v")
    assert v2.calls == 0
    assert cache_key("a", "synth", {"t": "x"}) != cache_key("b", "synth", {"t": "x"})


def test_ref_image_keyed_by_content(tmp_path):
    c = FakeClip(tmp_path)
    img = tmp_path / "ref.png"
    img.write_bytes(b"one")
    c.generate("p", img, 4)
    c.generate("p", img, 4)
    assert c.calls == 1
    img.write_bytes(b"two")
    c.generate("p", img, 4)
    assert c.calls == 2


def test_concurrent_same_key_calls_provider_once(tmp_path):
    v = FakeVoice(tmp_path)
    ts = [threading.Thread(target=v.synth, args=("same", "v")) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert v.calls == 1


# --- spend ---------------------------------------------------------------

def test_spend_over_budget_raises():
    spend.record("elevenlabs", 450)
    spend.check(tier_cap=1000, budget=500, add_inr=50)  # exactly at budget is allowed
    with pytest.raises(BudgetExceeded, match="BUDGET_INR"):
        spend.check(tier_cap=1000, add_inr=51)  # budget from $BUDGET_INR
    spend.record("elevenlabs", 60)
    with pytest.raises(BudgetExceeded):
        spend.check(tier_cap=1000)


def test_tier_cap_is_per_film():
    spend.record("fal_wan", 140, film_id="a")
    spend.check(150, add_inr=10, film_id="a")
    with pytest.raises(BudgetExceeded, match="cap_inr"):
        spend.check(150, add_inr=11, film_id="a")
    spend.check(150, add_inr=150, film_id="b")


def test_charge_refuses_without_recording():
    with pytest.raises(BudgetExceeded):
        spend.charge("x", 1, tier_cap=0)  # draft cap 0
    assert spend.total() == 0
    spend.charge("x", 5, tier_cap=150, film_id="f")
    assert spend.total("f") == 5 and spend.usd_to_inr(1) == 84


def test_spend_json_thread_safe():
    def worker():
        for _ in range(20):
            spend.record("p", 0.5)
    ts = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    ledger = json.loads(spend.spend_path().read_text())
    assert len(ledger["entries"]) == 160 and ledger["total_inr"] == 80
    assert not [p for p in spend.spend_path().parent.iterdir() if p.name.endswith(".tmp")]


# --- selection + stubs ---------------------------------------------------

def test_default_providers(monkeypatch):
    v = providers.get_voice_provider()
    assert v.name == providers.default_voice_name() and not v.paid
    monkeypatch.setattr(providers, "kokoro_importable", lambda: False)
    assert providers.get_voice_provider().name == "say"
    monkeypatch.setattr(providers, "kokoro_importable", lambda: True)
    assert providers.get_voice_provider().name == "kokoro"
    assert providers.get_voice_provider("say").name == "say"
    assert providers.get_clip_provider() is None
    monkeypatch.setenv("VOICE_PROVIDER", "elevenlabs")
    monkeypatch.setenv("CLIP_PROVIDER", "fal_wan")
    assert providers.get_voice_provider(tier="hero").name == "elevenlabs"
    assert providers.get_clip_provider(tier="standard").name == "fal_wan"


def test_unknown_provider_and_tier(monkeypatch):
    monkeypatch.setenv("VOICE_PROVIDER", "nope")
    with pytest.raises(ProviderError, match="unknown voice provider"):
        providers.get_voice_provider()
    with pytest.raises(ValueError, match="unknown tier"):
        providers.get_clip_provider("none", tier="platinum")


def test_paid_stub_refuses_without_key():
    v = providers.get_voice_provider("elevenlabs", tier="hero")
    with pytest.raises(MissingKey):
        v.synth("hi", "rachel")
    c = providers.get_clip_provider("fal_veo", tier="hero")
    with pytest.raises(MissingKey):
        c.generate("p", None, 4)
    assert spend.total() == 0


def test_paid_stub_with_key_obeys_tier_cap(monkeypatch):
    monkeypatch.setenv("FAL_KEY", "test-not-real")
    draft = providers.get_clip_provider("fal_wan", tier="draft", film_id="f")
    with pytest.raises(BudgetExceeded):
        draft.generate("p", None, 4)
    hero = providers.get_clip_provider("fal_wan", tier="hero", film_id="f")
    with pytest.raises(NotImplementedError):  # guard passed, stub never calls out
        hero.generate("p", None, 4)
    assert spend.total("f") == 33.6  # 4 s * $0.10 * 84


def test_default_voice_falls_back_to_say_when_kokoro_import_fails(monkeypatch):
    """find_spec says installed, but the import itself blows up -> say."""
    import builtins
    real_import = builtins.__import__

    def failing_import(name, *a, **kw):
        if name == "kokoro" or name.startswith("kokoro."):
            raise ImportError("simulated broken kokoro install")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(providers.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(builtins, "__import__", failing_import)
    providers.kokoro_importable.cache_clear()
    try:
        assert providers.default_voice_name() == "say"
        assert providers.get_voice_provider().name == "say"
    finally:
        providers.kokoro_importable.cache_clear()


def test_kokoro_import_checked_once(monkeypatch):
    calls = []
    monkeypatch.setattr(providers.importlib.util, "find_spec", lambda name: calls.append(name))
    providers.kokoro_importable.cache_clear()
    try:
        assert providers.default_voice_name() == "say"
        assert providers.default_voice_name() == "say"
        assert calls == ["kokoro"]
    finally:
        providers.kokoro_importable.cache_clear()


def test_voice_is_part_of_cache_key(tmp_path):
    v = FakeVoice(tmp_path)
    a = v.synth("hello", "af_heart")
    b = v.synth("hello", "am_adam")
    assert v.calls == 2 and a != b
    v.synth("hello", "af_heart")
    assert v.calls == 2
    ns = v.cache_namespace()
    assert (cache_key(ns, "synth", {"text": "hi", "voice": "af_heart", "lang": "en"})
            != cache_key(ns, "synth", {"text": "hi", "voice": "am_adam", "lang": "en"}))


def test_kokoro_import_is_lazy():
    """Importing the package or naming a provider never imports kokoro."""
    code = ("import sys, studio.providers; v = studio.providers.get_voice_provider('say'); "
            "print('kokoro' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, "AUTEUR_CACHE_DIR": os.environ["AUTEUR_CACHE_DIR"]})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_cache_key_normalises_numbers_not_bools():
    assert cache_key("n", "f", {"s": 3}) == cache_key("n", "f", {"s": 3.0})
    assert cache_key("n", "f", {"s": [1, 2.5]}) == cache_key("n", "f", {"s": [1.0, 2.5]})
    assert cache_key("n", "f", {"s": True}) != cache_key("n", "f", {"s": 1})
    assert cache_key("n", "f", {"s": 3}) != cache_key("n", "f", {"s": 3.1})


def test_tiers_loaded_once_not_reread(monkeypatch):
    from studio.providers import tiers as tiers_mod
    reads = []
    real = tiers_mod.load_tiers
    monkeypatch.setattr(providers, "load_tiers", lambda: reads.append(1) or real())
    providers.set_tiers(None)
    try:
        providers.get_clip_provider("none", tier="draft")
        providers.get_voice_provider("say", tier="hero")
        assert len(reads) == 1
        providers.set_tiers({"x": {"cap_inr": 7}})
        assert providers.get_voice_provider("say", tier="x").tier_cap_inr == 7
        assert len(reads) == 1
    finally:
        providers.set_tiers(None)

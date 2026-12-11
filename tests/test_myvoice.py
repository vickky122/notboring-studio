"""T-049: the myvoice consent gate, with a fake model (no mlx, no weights, no real voice)."""
import hashlib
import json
import os
import subprocess
import sys
import wave
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio import providers  # noqa: E402
from studio.providers import myvoice  # noqa: E402
from studio.providers.base import ProviderError  # noqa: E402
from studio.providers.myvoice import ConsentError, MyVoice  # noqa: E402


class FakeResult:
    def __init__(self, n):
        self.audio = [0.25] * n


class FakeModel:
    sample_rate = 24000

    def __init__(self):
        self.calls = []

    def generate(self, text, ref_audio=None, lang_code="en", verbose=True, **kw):
        self.calls.append({"text": text, "ref": Path(ref_audio).read_bytes(), "lang": lang_code, **kw})
        yield FakeResult(2400)


def wav_bytes(path: Path, fill: int) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(bytes([fill, 1]) * 2400)


def enrol(d: Path, fill: int = 7, **over) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    wav_bytes(d / "ref.wav", fill)
    wav_bytes(d / "consent.wav", fill + 1)
    meta = {"scope": "self-only", "speaker": "TEST FIXTURE (not a person)", "test_fixture": True, "nonce": "123456",
            "ref_sha256": hashlib.sha256((d / "ref.wav").read_bytes()).hexdigest(),
            "consent_sha256": hashlib.sha256((d / "consent.wav").read_bytes()).hexdigest(), **over}
    (d / "consent.json").write_text(json.dumps(meta))
    return meta


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("VOICE_PROVIDER", raising=False)
    monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", "1")
    monkeypatch.delenv("MYVOICE_EMOTION", raising=False)
    monkeypatch.setattr(myvoice, "MYVOICE_DIR", tmp_path / "_myvoice")
    model = FakeModel()
    monkeypatch.setattr(myvoice, "_model", lambda: model)
    return model


@pytest.fixture
def d(tmp_path):
    return tmp_path / "_myvoice"


def refused(model, match):
    v = MyVoice()
    for call in (lambda: v.synth("hello"), lambda: MyVoice._synth.uncached(v, "hello"),
                 v.cache_namespace, v.voice_meta):
        with pytest.raises(ConsentError, match=match):
            call()
    assert model.calls == []


def test_refuses_without_consent(env, d):
    refused(env, "no consent")
    d.mkdir()
    wav_bytes(d / "ref.wav", 7)          # a reference clip alone is not consent
    wav_bytes(d / "consent.wav", 8)
    refused(env, "no consent")


def test_refuses_on_ref_hash_mismatch(env, d):
    enrol(d)
    wav_bytes(d / "ref.wav", 99)         # someone swapped the reference clip
    refused(env, "ref.wav does not match")


def test_refuses_on_consent_clip_mismatch_or_missing(env, d):
    enrol(d)
    wav_bytes(d / "consent.wav", 99)
    refused(env, "consent.wav does not match")
    (d / "consent.wav").unlink()
    refused(env, "consent.wav is missing")


@pytest.mark.parametrize("scope", ["anyone", "", None, "Self-Only", ["self-only"]])
def test_refuses_on_wrong_scope(env, d, scope):
    enrol(d, scope=scope)
    refused(env, "scope")


def test_refuses_on_broken_json_and_symlinked_ref(env, d, tmp_path):
    enrol(d)
    (d / "consent.json").write_text("{not json")
    refused(env, "unreadable")
    enrol(d)
    other = tmp_path / "elsewhere.wav"
    other.write_bytes((d / "ref.wav").read_bytes())
    (d / "ref.wav").unlink()
    (d / "ref.wav").symlink_to(other)     # same bytes, but not a file inside jobs/_myvoice
    refused(env, "ref.wav is missing")


def test_no_reference_parameter():
    import inspect
    assert list(inspect.signature(MyVoice.synth).parameters) == ["self", "text", "voice", "lang"]
    assert list(inspect.signature(MyVoice._synth.uncached).parameters) == ["self", "text", "voice", "lang"]
    assert myvoice.REPO_ROOT / "jobs" / "_myvoice" == ROOT / "jobs" / "_myvoice"


def test_synth_uses_only_the_enrolled_reference(env, d):
    enrol(d)
    v = MyVoice()
    out = v.synth("hello there", "af_heart", "en")
    with wave.open(str(out)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 24000, 2400)
    # the reference is built from the two verified clips and nothing else (T-057)
    assert env.calls[0]["ref"] == myvoice.conditioning_wav((d / "ref.wav").read_bytes(),
                                                           (d / "consent.wav").read_bytes())
    v.synth("hello there", "af_heart", "en")
    assert len(env.calls) == 1            # cached
    v.synth("namaste", "af_heart", "hi")
    v.synth("bonjour", "af_heart", "xx")
    assert [c["lang"] for c in env.calls] == ["en", "hi", "en"]
    with pytest.raises(ProviderError, match="empty"):
        v.synth("  ")


def test_cache_namespace_changes_with_reference_and_consent(env, d):
    enrol(d, fill=7)
    v = MyVoice()
    ns1, a = v.cache_namespace(), v.synth("hello")
    meta = enrol(d, fill=40)              # re-enrol: new reference, new consent clip
    ns2, b = v.cache_namespace(), v.synth("hello")
    assert ns1 != ns2 and a != b and len(env.calls) == 2
    assert meta["ref_sha256"] in ns2 and meta["consent_sha256"] in ns2
    assert env.calls[1]["ref"] == myvoice.conditioning_wav((d / "ref.wav").read_bytes(),
                                                           (d / "consent.wav").read_bytes())


def test_deleting_the_folder_revokes_cached_audio_too(env, d):
    import shutil
    enrol(d)
    v = MyVoice()
    assert v.synth("hello").is_file()
    shutil.rmtree(d)
    with pytest.raises(ConsentError):
        v.synth("hello")                  # the same line is in the cache, and is still refused
    assert len(env.calls) == 1


def test_meta_carries_the_label(env, d):
    enrol(d)
    m = MyVoice().voice_meta()
    assert m["label"] == "AI voice, cloned with consent" == MyVoice.label
    assert m["cloned_voice"] is True and m["scope"] == "self-only" and m["test_fixture"] is True


def test_opt_in_only_kokoro_stays_default(monkeypatch):
    assert providers.VOICE_PROVIDERS["myvoice"] is MyVoice
    monkeypatch.setattr(providers, "kokoro_importable", lambda: True)
    assert providers.default_voice_name() == "kokoro"
    assert providers.get_voice_provider().name == "kokoro"
    monkeypatch.setattr(providers, "kokoro_importable", lambda: False)
    assert providers.get_voice_provider().name == "say"
    monkeypatch.setenv("VOICE_PROVIDER", "myvoice")
    assert providers.get_voice_provider().name == "myvoice"


def test_import_never_imports_mlx():
    code = ("import sys, studio.providers; v = studio.providers.get_voice_provider('myvoice'); "
            "print(any(m == 'mlx' or m.startswith(('mlx.', 'mlx_audio')) for m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                         env={**os.environ, "AUTEUR_CACHE_DIR": os.environ["AUTEUR_CACHE_DIR"]})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "False"


def test_enrol_script_has_no_file_input():
    out = subprocess.run([sys.executable, str(ROOT / "scripts" / "enrol_myvoice.py"), "--help"],
                         capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    flags = {w.rstrip(",") for w in out.stdout.split() if w.startswith("--")}
    assert flags == {"--help", "--name", "--ref-seconds", "--consent-seconds", "--test-fixture", "--revoke", "--listen"}


# ---------------------------------------------------------------- T-051

def test_fixture_enrolment_refused_without_the_test_flag(env, d, monkeypatch):
    enrol(d)
    for value in (None, "0", "true", ""):
        if value is None:
            monkeypatch.delenv("MYVOICE_ALLOW_FIXTURE")
        else:
            monkeypatch.setenv("MYVOICE_ALLOW_FIXTURE", value)
        refused(env, "test fixture")
    enrol(d, test_fixture=False)          # a real (microphone) enrolment needs no flag
    assert MyVoice().synth("hello").is_file()


def test_refuses_when_the_folder_is_a_symlink(env, d, tmp_path):
    real = tmp_path / "somewhere_else"
    enrol(real)
    d.symlink_to(real, target_is_directory=True)
    refused(env, "symlink")


def test_revoke_purges_cached_audio(env, d, tmp_path):
    from studio.providers.cache import cache_dir
    enrol(d)
    v = MyVoice()
    a, b = v.synth("one"), v.synth("two")
    v.synth("one")
    other = cache_dir() / "ab" / "kokoro_line.wav"   # another provider's cached file stays
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_bytes(b"x")
    assert (cache_dir() / myvoice.INDEX_NAME).read_text().count("\n") == 2
    assert myvoice.purge_cache() == 2
    assert not a.exists() and not b.exists() and other.exists()
    assert not (cache_dir() / myvoice.INDEX_NAME).exists() and myvoice.purge_cache() == 0


def test_revoke_command_deletes_enrolment_and_cache(env, d, tmp_path, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("enrol_myvoice", ROOT / "scripts" / "enrol_myvoice.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "MYVOICE_DIR", d)
    enrol(d)
    out = MyVoice().synth("hello")
    monkeypatch.setattr(sys, "argv", ["enrol_myvoice.py", "--revoke"])
    mod.main()
    assert not d.exists() and not out.exists()


def tone_script():
    return {"language": "en", "lines": [{"id": 1, "text": "hello there"}, {"id": 2, "text": "second line"}]}


def test_run_voice_marks_cloned_only_when_myvoice_made_a_line(env, d, tmp_path):
    from studio import pipeline
    from studio.agents.voice import run_voice
    from studio.providers.say import SayVoice
    enrol(d)
    res = run_voice(tone_script(), tmp_path / "film", pipeline.make_voice_provider("myvoice", "draft", "f1"))
    assert res["cloned_voice"] is True and res["provider"] == "myvoice"
    assert res["label"] == "AI-generated \u00b7 AI voice, cloned with consent" == myvoice.FILM_LABEL
    if SayVoice.available():
        res = run_voice(tone_script(), tmp_path / "film2", SayVoice())
        assert "cloned_voice" not in res and "label" not in res


def test_preflight_refusal_uses_the_default_voice_for_the_whole_film(env, d, tmp_path, monkeypatch):
    from studio import pipeline

    class Default(providers.SayVoice):
        name = "kokoro"
    monkeypatch.setitem(providers.VOICE_PROVIDERS, "kokoro", Default)
    monkeypatch.setattr(providers, "kokoro_importable", lambda: True)
    p = pipeline.make_voice_provider("myvoice", "draft", "f1")     # no enrolment at all
    assert p.primary.name == "kokoro" and p.name == "kokoro" and not hasattr(p.primary, "cloned_voice")
    assert "no consent" in p.preflight_fallback["reason"]
    assert p.preflight_fallback["source"] == "kokoro for the whole film"
    assert env.calls == []
    enrol(d)
    ok = pipeline.make_voice_provider("myvoice", "draft", "f1")
    assert ok.primary.name == "myvoice" and ok.preflight_fallback is None
    plain = pipeline.make_voice_provider("say", "draft", "f1")
    assert plain.primary.name == "say" and plain.preflight_fallback is None


# ---------------------------------------------------------------- T-054 emotion

@pytest.mark.parametrize("text,kind", [
    ("So why does it still take 3 days to get a refund?", "question"),   # a question beats its number
    ("Or maybe it never arrives...", "question"),                        # doubt
    ("Or maybe it never arrives…", "question"),
    ("Nobody knows!", "exclaim"),
    ("Faster than gossip.", "punchy"),
    ("In 2026, about 3 of every 10 refunds took more than 5 days.", "calm"),
    ("The bank moves the money in batches and each batch waits for the one before it to clear first.", "calm"),
    ("Your phone is quicker than your bank.", "plain"),
    ("क्या आपका पैसा वापस आया?", "question"),      # Hindi question
    ("किसी को नहीं पता।", "punchy"),                 # short Hindi line + danda
    ("रिफंड में ३ दिन लगते हैं।", "calm"),           # Devanagari digit
    ("आपका फोन आपके बैंक से तेज है।", "plain"),
    ("वाह!", "exclaim"),
])
def test_line_kind(text, kind):
    assert myvoice.line_kind(text) == kind


def test_line_params_by_mode_and_caps():
    q, fact, punch = "Why is it late?", "It takes 3 days.", "Nobody knows!"
    flat = {myvoice.line_params(t, "flat")["exaggeration"] for t in (q, fact, punch)}
    assert len(flat) == 1                                  # flat: the same for every line
    for mode in ("natural", "lively"):
        e = {t: myvoice.line_params(t, mode) for t in (q, fact, punch)}
        assert e[fact]["exaggeration"] < e[q]["exaggeration"] < e[punch]["exaggeration"]
        assert e[punch]["cfg_weight"] < e[fact]["cfg_weight"]     # more intensity, slower pacing
    assert (myvoice.line_params(punch, "lively")["exaggeration"]
            > myvoice.line_params(punch, "natural")["exaggeration"] > min(flat))
    for mode, table in myvoice.EMOTION.items():
        for kind in table:
            p = myvoice.line_params({"exclaim": "x!", "question": "x?", "calm": "1", "punchy": "x",
                                     "plain": "a b c d e f"}[kind], mode)
            assert set(p) == {"exaggeration", "cfg_weight", "temperature"}
            assert 0.2 <= p["exaggeration"] <= 0.75 and 0.3 <= p["cfg_weight"] <= 0.6
            assert 0.6 <= p["temperature"] <= 0.9


def test_caps_hold_even_if_the_table_is_wrong(monkeypatch):
    monkeypatch.setitem(myvoice.EMOTION, "lively", {k: (2.0, 0.0, 5.0) for k in myvoice.EMOTION["lively"]})
    assert myvoice.line_params("Wow!", "lively") == {"exaggeration": 0.75, "cfg_weight": 0.3, "temperature": 0.9}


def test_mode_from_env_default_and_bad_value(monkeypatch):
    assert myvoice.emotion_mode() == "natural"
    monkeypatch.setenv("MYVOICE_EMOTION", " Lively ")
    assert myvoice.emotion_mode() == "lively"
    monkeypatch.setenv("MYVOICE_EMOTION", "screaming")
    assert myvoice.emotion_mode() == "natural"


def test_model_gets_the_line_parameters_and_modes_are_cached_apart(env, d, monkeypatch):
    enrol(d)
    v = MyVoice()
    outs, spaces = {}, {}
    for mode in ("flat", "natural", "lively"):
        monkeypatch.setenv("MYVOICE_EMOTION", mode)
        spaces[mode] = v.cache_namespace()
        outs[mode] = v.synth("Nobody knows!", "", "en")
        v.synth("Nobody knows!", "", "en")               # same mode: cached
    assert len(set(outs.values())) == 3 and len(set(spaces.values())) == 3 and len(env.calls) == 3
    for call, mode in zip(env.calls, ("flat", "natural", "lively")):
        want = myvoice.line_params("Nobody knows!", mode)
        assert {k: call[k] for k in want} == want
    assert [c["exaggeration"] for c in env.calls] == [0.3, 0.62, 0.75]
    monkeypatch.delenv("MYVOICE_EMOTION")                # unset = natural: the natural file is reused
    assert v.synth("Nobody knows!", "", "en") == outs["natural"] and len(env.calls) == 3
    monkeypatch.setitem(myvoice.EMOTION["natural"], "exclaim", (0.5, 0.5, 0.8))   # table edit = new cache key
    assert v.cache_namespace() != spaces["natural"]


def test_listen_refuses_without_consent_and_speaks_9_lines_with_it(env, d, monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("enrol_myvoice_l", ROOT / "scripts" / "enrol_myvoice.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    with pytest.raises(ConsentError):
        list(mod.listen_lines())
    with pytest.raises(SystemExit, match="Refused"):
        mod.listen()
    assert env.calls == []
    enrol(d)
    monkeypatch.setenv("MYVOICE_EMOTION", "flat")
    rows = list(mod.listen_lines())
    assert [r[0] for r in rows] == ["flat"] * 3 + ["natural"] * 3 + ["lively"] * 3
    assert len({str(r[4]) for r in rows}) == 9 and len(env.calls) == 9
    assert os.environ["MYVOICE_EMOTION"] == "flat"       # the caller's mode is put back


# ---- T-057: reference prep ------------------------------------------------------------------

def _clip(parts, rate=24000) -> bytes:
    """A wav from (seconds, amplitude) parts; amplitude 0 is silence, else a 200 Hz tone."""
    import io
    import math
    from array import array
    pcm = array("h")
    for secs, amp in parts:
        pcm.extend(int(amp * math.sin(2 * math.pi * 200 * i / rate)) for i in range(int(secs * rate)))
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm.tobytes())
    return out.getvalue()


def _frames(wav: bytes) -> tuple[int, int]:
    import io
    with wave.open(io.BytesIO(wav)) as w:
        return w.getnframes(), w.getframerate()


def test_conditioning_wav_trims_the_silence_and_appends_the_consent_clip():
    ref = _clip([(0.5, 0), (1.0, 8000), (0.2, 0), (0.5, 8000), (0.4, 0)])      # 1.7 s of speech + a pause
    consent = _clip([(0.3, 0), (1.0, 6000), (0.3, 0)])                          # 1.0 s of speech
    n, rate = _frames(myvoice.conditioning_wav(ref, consent))
    assert rate == 24000
    pad = 2 * myvoice.TRIM_PAD_S + 0.06                     # per clip: the padding and the frame edges
    assert 2.7 <= n / rate <= 2.7 + 2 * pad                 # both clips, outer silence gone, inner pause kept
    pcm, _ = myvoice._pcm16(myvoice.conditioning_wav(ref, consent))
    assert max(abs(x) for x in pcm[: int(0.2 * rate)]) > 4000        # it starts with speech, not the pause
    assert myvoice.conditioning_wav(ref, consent) == myvoice.conditioning_wav(ref, consent)   # deterministic


def test_conditioning_wav_leaves_odd_clips_alone():
    ref = _clip([(0.5, 0), (1.0, 8000)])
    assert myvoice.conditioning_wav(ref, b"not a wav") == ref
    assert myvoice.conditioning_wav(ref, _clip([(1.0, 8000)], rate=16000)) == ref     # rates differ
    flat = _clip([(1.0, 0)])                                                           # nothing to trim against
    assert _frames(myvoice.conditioning_wav(flat, flat))[0] == 48000


def test_reference_prep_is_in_the_cache_key_and_the_model_default_is_recorded(env, d, monkeypatch):
    enrol(d)
    v = MyVoice()
    before = v.cache_namespace()
    assert f":prep={myvoice.REF_PREP}:" in before and myvoice.MODEL_ID in before
    monkeypatch.setattr(myvoice, "REF_PREP", "something-else")
    assert v.cache_namespace() != before
    assert v.voice_meta()["model"] == myvoice.MODEL_ID


def test_the_gate_does_not_depend_on_the_model_named_at_enrolment(env, d):
    """consent.json records the model as information. The consent is to cloning the speaker's own
    voice, so another checkpoint does not void it; the hashes and the scope still decide."""
    enrol(d, model="some/older-checkpoint")
    MyVoice().synth("hello")
    assert len(env.calls) == 1
    enrol(d, model=myvoice.MODEL_ID, scope="anyone")     # the right model never rescues a bad scope
    with pytest.raises(ConsentError, match="scope"):
        MyVoice().synth("hello again")
    assert len(env.calls) == 1


# ---- T-063: numbers as words for the engine ---------------------------------------------------

def test_english_numbers_reach_the_model_as_words_and_hindi_is_untouched(env, d):
    enrol(d)
    v = MyVoice()
    v.synth("We shipped 11 films in 2016.", "", "en")
    v.synth("हमने ग्यारह फ़िल्में बनाईं, 11 नहीं।", "", "hi")
    v.synth("Nobody knows!", "", "en")
    assert [c["text"] for c in env.calls] == ["We shipped eleven films in twenty sixteen.",
                                              "हमने ग्यारह फ़िल्में बनाईं, 11 नहीं।", "Nobody knows!"]
    # the emotion still comes from the line as written: a line of numbers stays calm
    want = myvoice.line_params("We shipped 11 films in 2016.", "natural")
    assert {k: env.calls[0][k] for k in want} == want and myvoice.line_kind("We shipped 11 films in 2016.") == "calm"
    assert f":text={myvoice.TEXT_PREP}:" in v.cache_namespace()


def test_engine_text_never_raises_and_kokoro_does_not_use_it(monkeypatch):
    import inspect
    from studio.agents import speak_text
    from studio.providers import kokoro
    assert myvoice.engine_text("11 days", "en") == "eleven days"
    assert myvoice.engine_text("11 days", "hi") == "11 days" and myvoice.engine_text("11 days", "fr") == "11 days"
    monkeypatch.setattr(speak_text, "number_words_en", lambda t: 1 / 0)
    assert myvoice.engine_text("11 days", "en") == "11 days"
    assert "number_words" not in inspect.getsource(kokoro) and "number_words" not in inspect.getsource(speak_text.spoken)
    assert speak_text.spoken("I have 11 apples.", "en") == "I have 11 apples."      # Kokoro's text is unchanged


# ---- T-063: noise ---------------------------------------------------------------------------

def test_filters_keep_the_length_and_fall_back_without_ffmpeg(env, d, monkeypatch, tmp_path):
    pcm = _clip([(0.5, 0), (1.0, 8000)])[44:]
    out = myvoice._ffmpeg_filter(pcm, 24000, myvoice.OUT_FILTER)
    assert len(out) == len(pcm)
    assert myvoice._ffmpeg_filter(pcm, 24000, "no_such_filter=1") is pcm            # ffmpeg error: input back
    enrol(d)
    v = MyVoice()
    ns = v.cache_namespace()
    assert f":out={myvoice.OUT_PREP}:" in ns
    with_ffmpeg = v.synth("hello there")

    def gone(*a, **k):
        raise FileNotFoundError("ffmpeg")
    monkeypatch.setattr(myvoice.subprocess, "run", gone)
    assert myvoice._ffmpeg_filter(pcm, 24000, myvoice.OUT_FILTER) is pcm
    without = MyVoice._synth.uncached(v, "hello again")                              # still speaks
    for path in (with_ffmpeg, without):
        with wave.open(str(path)) as w:
            assert (w.getframerate(), w.getnframes()) == (24000, 2400)
    ref = _clip([(0.5, 0), (1.0, 8000)])
    assert _frames(myvoice.conditioning_wav(ref, ref))[1] == 24000                   # no ffmpeg: unfiltered, not broken
    monkeypatch.setattr(myvoice, "OUT_PREP", "other")
    assert v.cache_namespace() != ns


def test_the_reference_loses_rumble_but_keeps_the_voice_band():
    import math
    from array import array

    def tone(hz):
        return array("h", (int(8000 * math.sin(2 * math.pi * hz * i / 24000)) for i in range(24000))).tobytes()

    def level(pcm):
        a = array("h")
        a.frombytes(pcm)
        return (sum(x * x for x in a[6000:]) / len(a[6000:])) ** 0.5
    assert level(myvoice._ffmpeg_filter(tone(30), 24000, myvoice.COND_FILTER)) < 0.3 * level(tone(30))
    assert level(myvoice._ffmpeg_filter(tone(200), 24000, myvoice.COND_FILTER)) > 0.9 * level(tone(200))
    assert level(myvoice._ffmpeg_filter(tone(200), 24000, myvoice.OUT_FILTER)) > 0.9 * level(tone(200))

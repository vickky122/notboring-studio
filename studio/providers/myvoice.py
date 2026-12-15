"""Opt-in "myvoice" provider: narration in the presenter's OWN voice (film rule 8 exception, T-049).

Engine: Chatterbox multilingual through mlx-audio (pure MLX, no torch). Local and free.
Kokoro stays the default; this runs only with VOICE_PROVIDER=myvoice.

Consent gate (enforced on every call, before the cache is even looked at):
  jobs/_myvoice/consent.json  written by scripts/enrol_myvoice.py (live microphone only)
  jobs/_myvoice/consent.wav   the speaker reading the consent sentence with its nonce
  jobs/_myvoice/ref.wav       the ~10 s reference clip
The provider refuses (ConsentError) unless consent.json exists, its scope is exactly
"self-only", and the sha256 of BOTH wavs matches what consent.json recorded.
There is NO parameter, env var or upload path for reference audio: it is read only from
jobs/_myvoice/. Deleting that folder revokes the voice, including audio already cached,
because cache_namespace() runs the gate and carries both hashes.
The bytes that were hashed are the bytes the model's reference is built from (in scratch), so
a file cannot be swapped between the check and the synthesis.

Fidelity (T-057): the reference the model hears is conditioning_wav(): the enrolled ref clip
with its leading and trailing silence cut, followed by the consent clip (the same speaker, the
same session, both hash-verified by the gate). The port conditions its decoder on the first
10 s and its prompt tokens on the first 6 s, so those must be speech, not the pause before
the speaker starts; its voice encoder averages over the whole clip, so the extra seconds of the
same voice steady the speaker embedding. Measured in docs/tasks/T-057.md.
T-063: English numbers reach the engine as words (engine_text), the reference is high-passed
and every spoken line is high-passed and gently denoised (clean_line).

What the gate does NOT do: it cannot prove who spoke into the microphone. It proves the
reference is the clip recorded together with a consent statement, unchanged since.

A test_fixture enrolment (scripts/enrol_myvoice.py --test-fixture) is refused unless
MYVOICE_ALLOW_FIXTURE=1 (tests and smoke runs only). jobs/_myvoice must be a real folder.

Films made with this provider carry FILM_LABEL on screen: run_voice() reads cloned_voice,
label and lines_made from the provider, the pipeline hands the label to the Editor (T-051).
Every cached line is listed in <cache>/myvoice_index.txt, so purge_cache() (enrol --revoke)
can delete the cloned audio as well.
Emotion (T-054): each line gets its own exaggeration / cfg_weight / temperature, chosen from
the text alone by line_params(); MYVOICE_EMOTION=flat|natural|lively sets the range (default
natural). The mode and the whole table are in the cache namespace, so changing either re-speaks.
A film or a preview can pick its own mode (T-055): MyVoice().emotion, per instance, env untouched.

mlx / mlx_audio are imported lazily inside _model(), never at import time.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import io
import math
import threading
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from studio.providers.base import ProviderError, VoiceProvider
from studio.providers.cache import REPO_ROOT, cache_dir, cached, scratch_dir
from studio.providers.kokoro import write_wav

MODEL_ID = "mlx-community/chatterbox-8bit"  # multilingual Chatterbox, 8-bit, 0.93 GB
SAMPLE_RATE = 24000
SCOPE = "self-only"
LABEL = "AI voice, cloned with consent"
FILM_LABEL = f"AI-generated \u00b7 {LABEL}"  # the whole on-screen label of a myvoice film
NOTE = "Narrated in the presenter's own voice, cloned with recorded consent"
INDEX_NAME = "myvoice_index.txt"
MYVOICE_DIR = REPO_ROOT / "jobs" / "_myvoice"  # the ONLY place reference audio is read from
LANGS = {"ar", "da", "de", "el", "en", "es", "fi", "fr", "he", "hi", "it", "ja", "ko", "ms",
         "nl", "no", "pl", "pt", "ru", "sv", "sw", "tr", "zh"}


# ---- reference prep (T-057) --------------------------------------------------------------
REF_PREP = "trim+consent+hp80-v2"   # in the cache namespace: changing the prep re-speaks every line
TRIM_HOP_S = 0.01              # energy is measured in 10 ms blocks, 3 blocks to a frame
TRIM_TOP_DB = 35.0             # a frame is speech when it is within this of the loud frames...
TRIM_FLOOR_DB = 6.0            # ...and at least this far above the room noise
TRIM_PAD_S = 0.08              # kept on each side of the speech

TEXT_PREP = "numbers-v1"      # in the cache namespace too
# Noise (T-063), measured in docs/tasks/T-063.md. The reference loses its rumble (high-pass only:
# denoising the reference AND the output cost speaker similarity). Each spoken line gets a
# high-pass and a gentle FFT denoise. Both run through ffmpeg; without ffmpeg the audio is
# used as it is.
COND_FILTER = "highpass=f=80"
OUT_FILTER = "highpass=f=70,afftdn=nr=6:nf=-60:tn=1"
OUT_PREP = "hp70+afftdn6-v1"  # in the cache namespace too

log = logging.getLogger(__name__)


def engine_text(text: str, lang: str) -> str:
    """The text Chatterbox is given (T-063). It reads English digits one by one ("11" -> "one one"),
    so English numbers go in as words. Hindi lines arrive as words already (spoken() upstream)."""
    if lang != "en":
        return text
    try:
        from studio.agents.speak_text import number_words_en
        return number_words_en(text)
    except Exception:  # noqa: BLE001 - a normaliser problem must not stop the voice
        log.warning("myvoice: number_words_en failed; speaking the line as written")
        return text


def _ffmpeg_filter(pcm: bytes, rate: int, audio_filter: str) -> bytes:
    """Mono 16-bit little-endian PCM through one ffmpeg audio filter chain. The same number of
    samples comes back; on any problem (no ffmpeg, an error, a different length) the input does."""
    try:
        out = subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
             "-af", audio_filter, "-f", "s16le", "-ar", str(rate), "-ac", "1", "pipe:1"],
            input=pcm, capture_output=True, timeout=60, check=True).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("myvoice: ffmpeg filter %r not applied (%s)", audio_filter, type(exc).__name__)
        return pcm
    if len(out) != len(pcm):
        log.warning("myvoice: ffmpeg filter %r changed the length; not applied", audio_filter)
        return pcm
    return out


def clean_line(path: Path) -> Path:
    """High-pass and gently denoise one spoken line, in place (same rate, same length)."""
    with wave.open(str(path), "rb") as w:
        rate, pcm = w.getframerate(), w.readframes(w.getnframes())
    cleaned = _ffmpeg_filter(pcm, rate, OUT_FILTER)
    if cleaned is not pcm:
        with wave.open(str(path), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(rate)
            w.writeframes(cleaned)
    return path


def _pcm16(wav_bytes: bytes) -> tuple[array, int] | None:
    """Mono 16-bit samples and the rate, or None when the clip is in any other shape."""
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2:
                return None
            rate, raw = w.getframerate(), w.readframes(w.getnframes())
    except (wave.Error, EOFError):
        return None
    pcm = array("h")
    pcm.frombytes(raw[: len(raw) // 2 * 2])
    if sys.byteorder == "big":
        pcm.byteswap()
    return pcm, rate


def trim_silence(pcm: array, rate: int) -> array:
    """Cut the silence before the first and after the last speech frame. Pauses inside stay.
    A clip with no clear speech/silence contrast comes back unchanged."""
    hop = max(1, int(TRIM_HOP_S * rate))
    blocks = [sum(x * x for x in pcm[i:i + hop]) for i in range(0, len(pcm) - hop + 1, hop)]
    if len(blocks) < 3:
        return pcm
    db = [10 * math.log10((blocks[i] + blocks[i + 1] + blocks[i + 2]) / (3 * hop) + 1e-3)
          for i in range(len(blocks) - 2)]
    ranked = sorted(db)
    pct = lambda q: ranked[min(len(ranked) - 1, int(q * (len(ranked) - 1) + 0.5))]  # noqa: E731
    threshold = max(pct(0.95) - TRIM_TOP_DB, pct(0.05) + TRIM_FLOOR_DB)
    speech = [i for i, v in enumerate(db) if v > threshold]
    if not speech:
        return pcm
    pad = int(TRIM_PAD_S * rate)
    return pcm[max(0, speech[0] * hop - pad): min(len(pcm), (speech[-1] + 3) * hop + pad)]


def conditioning_wav(ref_bytes: bytes, consent_bytes: bytes) -> bytes:
    """The wav the model is given as its reference: trimmed ref, then trimmed consent clip.
    Built only from the two clips the gate has just verified. If the clips are not the
    mono 16-bit, same-rate files enrol writes, the ref is used exactly as recorded."""
    ref, consent = _pcm16(ref_bytes), _pcm16(consent_bytes)
    if ref is None or consent is None or ref[1] != consent[1]:
        return ref_bytes
    pcm = trim_silence(ref[0], ref[1]) + trim_silence(consent[0], consent[1])
    if sys.byteorder == "big":
        pcm.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(ref[1])
        w.writeframes(_ffmpeg_filter(pcm.tobytes(), ref[1], COND_FILTER))
    return out.getvalue()

# ---- emotion (T-054) ---------------------------------------------------------------------
# What the mlx-audio 0.6.9 Chatterbox port takes (models/chatterbox/chatterbox.py, Model.generate):
#   exaggeration  default 0.1 there; written into the T3 conditioning as emotion_adv, which
#                 t3/cond_enc.py documents as "typically 0.3-0.7"
#   cfg_weight    default 0.5; classifier-free guidance on the T3 logits; 0 switches it off
#   temperature   default 0.8; the T3 sampler
# Higher exaggeration = more intensity (and faster speech); a lower cfg_weight slows the pacing
# back down, so the two move in opposite directions here. Hard caps keep the voice from
# distorting whatever the table says.
EXAGGERATION_RANGE = (0.2, 0.75)
CFG_RANGE = (0.3, 0.6)
TEMPERATURE_RANGE = (0.6, 0.9)
DEFAULT_EMOTION = "natural"
#            kind:      (exaggeration, cfg_weight, temperature)
EMOTION: dict[str, dict[str, tuple[float, float, float]]] = {
    "flat":    {k: (0.30, 0.50, 0.70) for k in ("calm", "plain", "question", "punchy", "exclaim")},
    "natural": {"calm": (0.35, 0.50, 0.75), "plain": (0.45, 0.50, 0.80), "question": (0.55, 0.45, 0.80),
                "punchy": (0.60, 0.40, 0.80), "exclaim": (0.62, 0.40, 0.80)},
    # Storyteller pacing for reels (14 Dec 2026): same energy as "natural" but a lower cfg_weight,
    # so lines are spoken slower and with more room, instead of read out fast.
    "story":   {"calm": (0.38, 0.35, 0.70), "plain": (0.46, 0.36, 0.75), "question": (0.55, 0.34, 0.78),
                "punchy": (0.60, 0.32, 0.78), "exclaim": (0.64, 0.32, 0.78)},
    "lively":  {"calm": (0.40, 0.50, 0.80), "plain": (0.55, 0.45, 0.85), "question": (0.68, 0.38, 0.85),
                "punchy": (0.72, 0.35, 0.85), "exclaim": (0.75, 0.32, 0.85)},
}
SHORT_WORDS = 4     # a line this short is a punchline
LONG_WORDS = 14     # a line this long is explanation
_DIGIT_RE = re.compile(r"[0-9\u0966-\u096f]")          # ASCII and Devanagari digits
_WORD_STRIP = " \t\n.,;:!?\u2026\u0964\u0965\uff01\uff1f\"'()-\u2013\u2014"


def emotion_mode() -> str:
    mode = (os.environ.get("MYVOICE_EMOTION") or DEFAULT_EMOTION).strip().lower()
    if mode not in EMOTION:
        log.warning("MYVOICE_EMOTION=%r is not flat|natural|lively; using %s", mode, DEFAULT_EMOTION)
        return DEFAULT_EMOTION
    return mode


def line_kind(text: str) -> str:
    """exclaim | question | calm | punchy | plain, from the text alone. Works the same for
    Devanagari: "?" and "!" are shared, the danda is just a full stop, words split on spaces.
    Order matters: an exclamation or a question wins over numbers; numbers win over shortness."""
    t = text.strip()
    words = [w for w in (x.strip(_WORD_STRIP) for x in t.split()) if w]
    if "!" in t or "\uff01" in t:
        return "exclaim"
    if "?" in t or "\uff1f" in t or "\u2026" in t or "..." in t:   # a question, or a trailing doubt
        return "question"
    if _DIGIT_RE.search(t):
        return "calm"
    if len(words) <= SHORT_WORDS:
        return "punchy"
    if len(words) >= LONG_WORDS:
        return "calm"
    return "plain"


# ---- delivery tags ------------------------------------------------------------------------
# A line may open with one delivery tag in square brackets, the way the reel scripts are written
# ("[sarcastic] Bank ka app khola"). The tag is never spoken. It picks the line's sampling
# parameters instead of line_kind(). Chatterbox has one intensity control, not named styles, so a
# tag moves energy and pace: "sarcastic" is livelier than "matter-of-fact", it is not a new voice.
# An unknown tag is dropped and the line falls back to line_kind(). "flat" mode ignores tags.
#        tag:             (exaggeration, cfg_weight, temperature)
TAGS: dict[str, tuple[float, float, float]] = {
    # Calmer than the first set: the A/B on 8 Dec showed high exaggeration and temperature
    # cost articulation, so every tag sits closer to the engine's 0.5 / 0.5 default.
    "excited": (0.64, 0.40, 0.72), "angry": (0.64, 0.40, 0.72), "frustrated": (0.60, 0.42, 0.72),
    "happy": (0.60, 0.42, 0.72), "playful": (0.58, 0.44, 0.70), "sarcastic": (0.56, 0.45, 0.70),
    "curious": (0.54, 0.46, 0.68), "intrigued": (0.53, 0.47, 0.68), "direct": (0.50, 0.50, 0.65),
    "serious": (0.44, 0.50, 0.62), "matter-of-fact": (0.42, 0.50, 0.62), "calm": (0.38, 0.50, 0.60),
    "sad": (0.36, 0.52, 0.60), "whispers": (0.32, 0.55, 0.60),
    # Added 14 Dec 2026: tags the reel scripts already used but the engine silently dropped.
    # A lower cfg_weight gives slower, more deliberate pacing (Chatterbox's own guidance).
    "slow": (0.40, 0.30, 0.62), "warm": (0.46, 0.38, 0.65), "firm": (0.52, 0.42, 0.62),
    "deadpan": (0.30, 0.45, 0.60), "emphatic": (0.62, 0.38, 0.70), "shocked": (0.66, 0.36, 0.72),
    "worried": (0.50, 0.38, 0.66), "relieved": (0.42, 0.36, 0.64), "story": (0.48, 0.35, 0.68),
}
_TAG_RE = re.compile(r"^\s*\[([^\[\]]{1,24})\]\s*")
_ANY_TAG_RE = re.compile(r"\[[^\[\]]{1,24}\]\s*")


def split_tag(text: str) -> tuple[str | None, str]:
    """(the leading delivery tag in lower case or None, the text with every [tag] removed)."""
    m = _TAG_RE.match(text)
    tag = m.group(1).strip().lower() if m else None
    return tag, _ANY_TAG_RE.sub("", text).strip()


def _clamp(x: float, lo_hi: tuple[float, float]) -> float:
    return round(max(lo_hi[0], min(lo_hi[1], float(x))), 3)


def line_params(text: str, mode: str | None = None) -> dict[str, float]:
    """The Chatterbox sampling parameters for one line. Always inside the hard caps."""
    mode = mode if mode in EMOTION else emotion_mode()
    tag, clean = split_tag(text)
    e, c, t = TAGS[tag] if tag in TAGS and mode != "flat" else EMOTION[mode][line_kind(clean)]
    return {"exaggeration": _clamp(e, EXAGGERATION_RANGE), "cfg_weight": _clamp(c, CFG_RANGE),
            "temperature": _clamp(t, TEMPERATURE_RANGE)}


def _emotion_fingerprint(mode: str) -> str:
    blob = json.dumps([mode, EMOTION[mode], EXAGGERATION_RANGE, CFG_RANGE, TEMPERATURE_RANGE,
                       SHORT_WORDS, LONG_WORDS, TAGS], sort_keys=True)
    return f"{mode}-{hashlib.sha256(blob.encode()).hexdigest()[:10]}"


_model_obj: Any = None
_model_lock = threading.Lock()   # one load, and one generate at a time (MLX model is shared)


class ConsentError(ProviderError):
    """The consent gate refused. Never caught inside this module."""


@dataclass(frozen=True)
class Consent:
    speaker: str
    ref_sha256: str
    consent_sha256: str
    ref_bytes: bytes
    test_fixture: bool
    consent_bytes: bytes = b""   # the verified consent clip: the second half of the reference


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_clip(name: str) -> bytes:
    path = MYVOICE_DIR / name
    if path.is_symlink() or not path.is_file():
        raise ConsentError(f"myvoice: {name} is missing from jobs/_myvoice; run scripts/enrol_myvoice.py")
    return path.read_bytes()


def check_consent() -> Consent:
    """The gate. Returns the verified enrolment or raises ConsentError."""
    if MYVOICE_DIR.is_symlink():
        raise ConsentError("myvoice: jobs/_myvoice is a symlink; refusing. Enrol again in a real folder")
    cj = MYVOICE_DIR / "consent.json"
    if cj.is_symlink() or not cj.is_file():
        raise ConsentError("myvoice: no consent on file (jobs/_myvoice/consent.json); "
                           "enrol your own voice with scripts/enrol_myvoice.py")
    try:
        meta = json.loads(cj.read_text())
    except (OSError, ValueError) as exc:
        raise ConsentError("myvoice: consent.json is unreadable; enrol again") from exc
    if not isinstance(meta, dict) or meta.get("scope") != SCOPE:
        raise ConsentError(f"myvoice: consent scope must be {SCOPE!r}; refusing")
    if meta.get("test_fixture") and os.environ.get("MYVOICE_ALLOW_FIXTURE") != "1":
        raise ConsentError("myvoice: this enrolment is a test fixture, not a person; refusing "
                           "(tests set MYVOICE_ALLOW_FIXTURE=1). Enrol your own voice")
    ref, consent = _read_clip("ref.wav"), _read_clip("consent.wav")
    ref_sha, consent_sha = _sha(ref), _sha(consent)
    if meta.get("ref_sha256") != ref_sha:
        raise ConsentError("myvoice: ref.wav does not match the hash in consent.json; refusing. Enrol again")
    if meta.get("consent_sha256") != consent_sha:
        raise ConsentError("myvoice: consent.wav does not match the hash in consent.json; refusing. Enrol again")
    return Consent(str(meta.get("speaker") or "?"), ref_sha, consent_sha, ref, bool(meta.get("test_fixture")),
                   consent)


_index_lock = threading.Lock()


def _index(path: Path) -> None:
    """Remember a cached myvoice file, so revoking can delete it."""
    try:
        rel = str(Path(path).resolve().relative_to(cache_dir().resolve()))
    except ValueError:
        return
    with _index_lock:
        idx = cache_dir() / INDEX_NAME
        seen = set(idx.read_text().split("\n")) if idx.is_file() else set()
        if rel not in seen:
            with open(idx, "a") as f:
                f.write(rel + "\n")


def purge_cache() -> int:
    """Delete every cached line this provider made (any enrolment). Returns the number deleted."""
    root = cache_dir().resolve()
    idx = root / INDEX_NAME
    n = 0
    with _index_lock:
        if idx.is_file():
            for rel in idx.read_text().split("\n"):
                p = (root / rel).resolve() if rel.strip() else None
                if p and p.is_file() and root in p.parents and p.suffix == ".wav":
                    p.unlink()
                    n += 1
            idx.unlink()
    return n


def _model() -> Any:
    global _model_obj
    if _model_obj is None:
        try:
            from mlx_audio.tts.utils import load  # lazy: heavy (mlx)
        except ImportError as exc:
            raise ProviderError("mlx-audio is not installed; pip install mlx-audio") from exc
        _model_obj = load(MODEL_ID)
    return _model_obj


def _floats(audio: Any) -> list[float]:
    if hasattr(audio, "tolist"):
        audio = audio.tolist()
    while audio and isinstance(audio[0], list):  # (1, n) -> (n,)
        audio = audio[0]
    return [float(x) for x in audio]


class MyVoice(VoiceProvider):
    name = "myvoice"
    paid = False
    label = LABEL          # the on-screen label a film narrated by this provider must carry
    cloned_voice = True
    film_label = FILM_LABEL
    note = NOTE

    def __init__(self, tier_cap_inr: float = 0.0, film_id: str | None = None) -> None:
        super().__init__(tier_cap_inr, film_id)
        self.lines_made = 0   # lines this instance really returned in the cloned voice (cache hits count)
        self.emotion: str | None = None   # T-055: this instance's (one film's) mode; None = MYVOICE_EMOTION

    def mode(self) -> str:
        """The emotion mode of THIS provider instance: a per-film choice never touches the process env."""
        return self.emotion if self.emotion in EMOTION else emotion_mode()

    def preflight(self) -> None:
        """Raise ConsentError now, before the film starts, if the gate would refuse."""
        check_consent()

    def cache_namespace(self) -> str:
        """Runs the gate: no valid consent means no cache key, so cached audio is not served
        either. Both hashes are in the key, so re-enrolling never serves the old voice."""
        c = check_consent()
        return (f"{self.name}:{MODEL_ID}:{SAMPLE_RATE}:ref={c.ref_sha256}:consent={c.consent_sha256}"
                f":prep={REF_PREP}:text={TEXT_PREP}:out={OUT_PREP}:emotion={_emotion_fingerprint(self.mode())}")

    def voice_meta(self) -> dict[str, Any]:
        """For the Editor / film record. Raises ConsentError when there is no valid consent."""
        c = check_consent()
        return {"provider": self.name, "cloned_voice": True, "label": LABEL, "scope": SCOPE,
                "speaker": c.speaker, "test_fixture": c.test_fixture, "model": MODEL_ID,
                "ref_sha256": c.ref_sha256, "consent_sha256": c.consent_sha256}

    def synth(self, text: str, voice: str = "", lang: str = "en") -> Path:
        """`voice` is ignored: the only voice is the enrolled one."""
        out = self._synth(text, voice, lang)
        _index(out)
        self.lines_made += 1
        return out

    @cached(".wav")
    def _synth(self, text: str, voice: str = "", lang: str = "en") -> Path:
        c = check_consent()  # again, here: .uncached and a slow first call go through the gate too
        spoken_text = split_tag(text)[1]   # a [tag] steers the delivery and is never spoken
        if not spoken_text:
            raise ProviderError("myvoice: empty text")
        work = scratch_dir()
        ref = work / "ref.wav"
        # built from the verified bytes, not from whatever is on disk a second later
        ref.write_bytes(conditioning_wav(c.ref_bytes, c.consent_bytes))
        samples: list[float] = []
        params = line_params(text, self.mode())
        with _model_lock:
            model = _model()
            for result in model.generate(engine_text(spoken_text, lang), ref_audio=str(ref),
                                         lang_code=lang if lang in LANGS else "en", verbose=False,
                                         **params):
                audio = getattr(result, "audio", None)
                if audio is not None:
                    samples.extend(_floats(audio))
        if not samples:
            raise ProviderError(f"myvoice produced no audio for {text[:60]!r}")
        return clean_line(write_wav(work / "line.wav", samples, int(getattr(model, "sample_rate", SAMPLE_RATE))))

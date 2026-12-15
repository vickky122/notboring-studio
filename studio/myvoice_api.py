"""Own-voice API (T-055): enrol from THIS machine's microphone, preview, revoke (film rule 8, T-049).

GET    /myvoice               {available, enrolled, speaker, created, emotion_modes, default_emotion}
POST   /myvoice/enrol/start   {name} -> {sentence, nonce, consent_seconds, reference_seconds, reference_prompt}
POST   /myvoice/enrol/record  {step: "consent" | "reference"} -> records that step from the server's own
                              default microphone in a worker thread, answers when it is done:
                              {ok, seconds, peak, too_quiet}. A too-quiet clip is not kept (ok false).
POST   /myvoice/enrol/finish  writes jobs/_myvoice/{consent.wav, ref.wav, consent.json} -> {enrolled: true}
DELETE /myvoice               revoke: the folder, every cached line and every preview -> {enrolled: false}
POST   /myvoice/preview       {text (<= 200 chars), lang "en" | "hi", emotion?} -> {audio_url, seconds};
                              a wav under jobs/previews/ (deleted after an hour), consent gate enforced

Safety
- No route takes audio. The only audio source is the microphone of the machine the server runs on, the
  same code as scripts/enrol_myvoice.py (record_pcm below). There is no upload path to add a file to.
- Every route here, POST /films with voice "myvoice", and GET /jobs/previews/* answer only this machine:
  the peer address must be loopback, the Host header must name localhost / 127.0.0.1 / ::1, a proxy's
  forwarding headers or a foreign Origin are refused (403). See is_local().
- One enrolment at a time: a second start / record / finish / revoke while the microphone is recording
  is a 409. So is record or finish with nothing started, and preview without a valid enrolment.
- The recorder is a FastAPI dependency (get_recorder) so tests pass a fake. Outside tests the fake needs
  THREE env vars at once (MYVOICE_FAKE_RECORDER=1, STUB_AGENTS=1, MYVOICE_ALLOW_FIXTURE=1), speaks with
  the macOS `say` voice, and its enrolment is marked test_fixture (not a person), which the consent gate
  refuses in a normal run. MYVOICE_FAKE_RECORDER=1 without the other two never falls back to the real
  microphone: recording answers 503. A fixture enrolment never replaces a real one.

This module also holds the enrolment code the CLI shares: record_pcm, write_enrolment, remove_enrolment.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import importlib.util
import ipaddress
import json
import logging
import math
import os
import secrets
import shutil
import subprocess
import tempfile
import time
import wave
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from starlette.requests import HTTPConnection

from studio.providers import myvoice
from studio.providers.base import ProviderError
from studio.providers.myvoice import MODEL_ID, SAMPLE_RATE, SCOPE, ConsentError

log = logging.getLogger(__name__)

FIXTURE_SPEAKER = "TEST FIXTURE (macOS say voice, not a person)"
# Read with energy: the clone copies the delivery of this sample, and the engine listens hardest to
# its first six seconds, so the surprised and the excited lines come first.
# 14 Dec 2026: Hinglish and full of mood changes, read the way the reels are narrated. The clone copies the
# delivery of this clip as well as the timbre, so a flat English read gave flat Hindi reels.
PASSAGE = ("Arre yaar, phir se payment fail? Ruko... ek second. Ghabrao mat. "
           "Asli kahani sunoge toh hairaan reh jaoge. Upar sab theek tha... par neeche wala gir gaya. "
           "Aur sach bataun? Galti kisi ki nahi thi.")
MIN_RMS = 150            # of 32768: quieter than this is a dead or muted microphone
MIN_SNR_DB = 25.0        # speech this little above the room noise gives a hissy clone
CONSENT_SECONDS = 14.0
REFERENCE_SECONDS = 12.0
SESSION_SECONDS = 15 * 60   # an enrolment that is not finished in this time must be started again
PREVIEW_MAX_CHARS = 200
PREVIEW_MAX_AGE_S = 3600.0
PREVIEW_DIR = "previews"
LOCAL_NAMES = {"localhost", "127.0.0.1", "::1"}
LOCAL_ONLY = "own-voice routes answer only requests made on this machine (http://127.0.0.1 or http://localhost)"
PROXY_HEADERS = ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip")
Emotion = Literal["flat", "natural", "lively"]
STEPS = {"consent": "consent.wav", "reference": "ref.wav"}


# ---------------------------------------------------------------- enrolment code shared with the CLI

def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def consent_sentence(name: str, nonce: str) -> str:
    return (f"I, {name}, consent to No Cap Studios cloning my own voice, for narration of my own "
            f"films only. Today is {dt.date.today():%d %B %Y}. My code is {' '.join(nonce)}.")


def new_nonce() -> str:
    return f"{secrets.randbelow(10**6):06d}"


def write_wav(path: Path, pcm: bytes) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)


def _samples(pcm: bytes) -> array:
    a = array("h")
    a.frombytes(pcm[: len(pcm) // 2 * 2])
    return a


def rms(pcm: bytes) -> float:
    a = _samples(pcm)
    return (sum(x * x for x in a) / max(1, len(a))) ** 0.5


def snr_db(pcm: bytes) -> float:
    """How far the speech sits above the room noise, in dB: loud 50 ms blocks (90th percentile)
    against quiet ones (10th percentile, the gaps between words). 0.0 for a clip too short to tell."""
    a = _samples(pcm)
    n = SAMPLE_RATE // 20
    levels = sorted(math.sqrt(sum(x * x for x in a[i:i + n]) / n) for i in range(0, len(a) - n + 1, n))
    if len(levels) < 10:
        return 0.0
    quiet, loud = levels[len(levels) // 10], levels[(len(levels) * 9) // 10]
    return round(20 * math.log10(max(loud, 1.0) / max(quiet, 1.0)), 1)


def peak(pcm: bytes) -> float:
    """Loudest sample, 0.0 to 1.0 of full scale."""
    a = _samples(pcm)
    return min(1.0, max((abs(x) for x in a), default=0) / 32768.0)


def record_pcm(seconds: float, script: str = "") -> bytes:
    """Record from the default input device: 16-bit mono PCM at SAMPLE_RATE. Blocks for `seconds`.
    The ONLY audio source of a real enrolment, for the CLI and the API alike. `script` (what the
    speaker reads) is not used here; the fake recorder speaks it."""
    import sounddevice as sd   # lazy: opens PortAudio
    data = sd.rec(int(seconds * SAMPLE_RATE), samplerate=SAMPLE_RATE, channels=1, dtype="int16")
    sd.wait()
    return data.tobytes()


def say_pcm(text: str) -> bytes:
    """The macOS `say` voice reading `text`: clearly synthetic audio for fixtures. Not a person."""
    with tempfile.TemporaryDirectory(prefix="nocap-enrol-") as tmp:
        aiff, wav = Path(tmp) / "a.aiff", Path(tmp) / "a.wav"
        subprocess.run(["say", "-v", "Samantha", "-o", str(aiff), "--", text], check=True, timeout=120)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(aiff), "-ar", str(SAMPLE_RATE), "-ac", "1",
                        "-c:a", "pcm_s16le", str(wav)], check=True, timeout=120)
        with wave.open(str(wav), "rb") as w:
            return w.readframes(w.getnframes())


def remove_enrolment() -> None:
    d = myvoice.MYVOICE_DIR
    if d.is_symlink():
        d.unlink()
    shutil.rmtree(d, ignore_errors=True)


def write_enrolment(speaker: str, nonce: str, sentence: str, consent_pcm: bytes, ref_pcm: bytes,
                    consent_at: str, ref_at: str, fixture: bool, source: str | None = None) -> Path:
    """Replace the enrolment in jobs/_myvoice. consent.json is written last: the gate needs it."""
    remove_enrolment()
    d = myvoice.MYVOICE_DIR
    d.mkdir(parents=True)
    write_wav(d / "consent.wav", consent_pcm)
    write_wav(d / "ref.wav", ref_pcm)
    sha = lambda n: hashlib.sha256((d / n).read_bytes()).hexdigest()  # noqa: E731
    meta = {
        "version": 1,
        "scope": SCOPE,
        "speaker": speaker,
        "test_fixture": fixture,
        "source": source or ("macos-say-test-fixture" if fixture else "live-microphone"),
        "nonce": nonce,
        "consent_sentence": sentence,
        "consent_recorded_at": consent_at,
        "ref_recorded_at": ref_at,
        "enrolled_at": now(),
        "consent_sha256": sha("consent.wav"),
        "ref_sha256": sha("ref.wav"),
        "model": MODEL_ID,
    }
    (d / "consent.json").write_text(json.dumps(meta, indent=1) + "\n")
    return d


# ---------------------------------------------------------------- the recorder dependency

@dataclass(frozen=True)
class Recorder:
    """record(seconds, script) -> 16-bit mono PCM at SAMPLE_RATE. fixture marks the enrolment
    it makes as not-a-person (test_fixture in consent.json)."""
    record: Callable[[float, str], bytes]
    fixture: bool = False
    source: str = "live-microphone"


def fake_recorder_allowed() -> bool:
    """All three, or no fake: the flag alone can never switch a normal run to synthetic audio,
    and (see _refused) can never reach the real microphone either."""
    e = os.environ.get
    return e("MYVOICE_FAKE_RECORDER") == "1" and e("STUB_AGENTS") == "1" and e("MYVOICE_ALLOW_FIXTURE") == "1"


def _refused(seconds: float, script: str = "") -> bytes:
    raise ProviderError("MYVOICE_FAKE_RECORDER=1 also needs STUB_AGENTS=1 and MYVOICE_ALLOW_FIXTURE=1 "
                        "(tests and smoke runs only); unset it to record from the microphone")


def get_recorder() -> Recorder:
    """FastAPI dependency. Tests override it: app.dependency_overrides[get_recorder]."""
    if os.environ.get("MYVOICE_FAKE_RECORDER"):
        if not fake_recorder_allowed():
            return Recorder(_refused, fixture=True, source="refused")
        log.warning("MYVOICE_FAKE_RECORDER: the microphone is NOT used; enrolments are test fixtures (say voice)")
        return Recorder(lambda seconds, script="": say_pcm(script or PASSAGE), fixture=True,
                        source="fake-recorder-test-fixture")
    return Recorder(record_pcm)


# ---------------------------------------------------------------- localhost only

def _loopback(host: str | None) -> bool:
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return (getattr(ip, "ipv4_mapped", None) or ip).is_loopback


def _hostname(value: str) -> str:
    try:
        return (urlsplit(value if "//" in value else "//" + value).hostname or "").lower()
    except ValueError:
        return ""


def is_local(conn: HTTPConnection) -> bool:
    """True only for a request made on this machine to this machine: loopback peer, a local Host
    (so a tunnel or a rebound DNS name fails), no proxy forwarding headers, and no foreign Origin
    (so another site's page in the local browser cannot drive the microphone)."""
    if conn.client is None or not _loopback(conn.client.host):
        return False
    h = conn.headers
    if any(k in h for k in PROXY_HEADERS):
        return False
    if _hostname(h.get("host", "")) not in LOCAL_NAMES:
        return False
    origin = h.get("origin")
    return origin is None or _hostname(origin) in LOCAL_NAMES


def require_local(request: Request) -> None:
    if not is_local(request):
        raise HTTPException(403, LOCAL_ONLY)


# ---------------------------------------------------------------- state, status

@dataclass
class Session:
    name: str
    nonce: str
    sentence: str
    started: float = field(default_factory=time.monotonic)
    clips: dict[str, tuple[bytes, str]] = field(default_factory=dict)   # step -> (pcm, recorded_at)


@dataclass
class EnrolState:
    session: Session | None = None
    recording: bool = False


def _state(request: Request) -> EnrolState:
    st = getattr(request.app.state, "myvoice_enrol", None)
    if st is None:
        st = request.app.state.myvoice_enrol = EnrolState()
    return st


def engine_available() -> bool:
    """mlx-audio (the cloning model) and sounddevice (the microphone) are installed. Imports nothing."""
    try:
        return all(importlib.util.find_spec(m) is not None for m in ("mlx_audio", "sounddevice"))
    except (ImportError, ValueError):
        return False


def enrolment() -> dict[str, Any] | None:
    """{speaker, created, test_fixture} of the VALID enrolment (the consent gate passed), else None."""
    try:
        c = myvoice.check_consent()
        meta = json.loads((myvoice.MYVOICE_DIR / "consent.json").read_text())
    except (ProviderError, OSError, ValueError):
        return None
    return {"speaker": c.speaker, "created": meta.get("enrolled_at"), "test_fixture": c.test_fixture}


def require_enrolment() -> None:
    """409 with the gate's own reason when there is no valid enrolment."""
    try:
        myvoice.check_consent()
    except ConsentError as e:
        raise HTTPException(409, f"no valid own-voice enrolment: {e}. Record your voice first "
                                 "(POST /myvoice/enrol/start)") from None


def _real_enrolment_on_disk() -> bool:
    meta = None
    try:
        meta = json.loads((myvoice.MYVOICE_DIR / "consent.json").read_text())
    except (OSError, ValueError):
        pass
    return isinstance(meta, dict) and not meta.get("test_fixture")


# ---------------------------------------------------------------- previews

def previews_dir() -> Path:
    from studio import main   # lazy: main imports this module
    return main.jobs_dir() / PREVIEW_DIR


def prune_previews(max_age: float = PREVIEW_MAX_AGE_S) -> int:
    """Delete previews older than max_age seconds (0 = all of them). Returns the number deleted."""
    n, d, cutoff = 0, previews_dir(), time.time() - max_age
    if d.is_dir() and not d.is_symlink():
        for p in d.glob("*.wav"):
            try:
                if max_age <= 0 or p.stat().st_mtime < cutoff:
                    p.unlink()
                    n += 1
            except OSError:
                pass
    return n


def make_preview(text: str, lang: str, emotion: str | None) -> tuple[Path, float]:
    """Speak `text` through the provider (consent gate, cache, purge index) and copy it to
    jobs/previews/<random>.wav. Blocking: call in a thread."""
    voice = myvoice.MyVoice()
    voice.emotion = emotion          # this instance only; the env is not touched
    voice.preflight()
    src = voice.synth(text, "", lang)
    d = previews_dir()
    d.mkdir(parents=True, exist_ok=True)
    out = d / f"{secrets.token_hex(16)}.wav"
    shutil.copyfile(src, out)
    with wave.open(str(out), "rb") as w:
        return out, w.getnframes() / float(w.getframerate() or SAMPLE_RATE)


# ---------------------------------------------------------------- routes

class StartBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)

    @field_validator("name")
    @classmethod
    def clean_name(cls, v: str) -> str:
        v = " ".join(v.split())
        if not v or not all(ch.isprintable() for ch in v):
            raise ValueError("name is blank or not plain text")
        return v


class RecordBody(BaseModel):
    step: Literal["consent", "reference"]


class PreviewBody(BaseModel):
    text: str = Field(min_length=1, max_length=PREVIEW_MAX_CHARS)
    lang: Literal["en", "hi"] = "en"
    emotion: Emotion | None = None

    @field_validator("text")
    @classmethod
    def clean_text(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("text is blank")
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            raise ValueError("text is not valid Unicode text") from None
        return v


router = APIRouter(prefix="/myvoice", dependencies=[Depends(require_local)])
BUSY = "the microphone is recording an enrolment step; wait for it to finish"


@router.get("")
async def status() -> dict:
    e = enrolment()
    return {"available": engine_available(), "enrolled": e is not None,
            "speaker": e["speaker"] if e else None, "created": e["created"] if e else None,
            "emotion_modes": list(myvoice.EMOTION), "default_emotion": myvoice.emotion_mode()}


@router.post("/enrol/start")
async def enrol_start(body: StartBody, request: Request) -> dict:
    st = _state(request)
    if st.recording:
        raise HTTPException(409, BUSY)
    nonce = new_nonce()
    st.session = Session(body.name, nonce, consent_sentence(body.name, nonce))   # replaces an abandoned one
    return {"sentence": st.session.sentence, "nonce": nonce, "consent_seconds": CONSENT_SECONDS,
            "reference_seconds": REFERENCE_SECONDS, "reference_prompt": PASSAGE}


def _session(st: EnrolState) -> Session:
    if st.session is None:
        raise HTTPException(409, "no enrolment in progress; start one first (POST /myvoice/enrol/start)")
    if time.monotonic() - st.session.started > SESSION_SECONDS:
        st.session = None
        raise HTTPException(409, "the enrolment took too long and was dropped; start again")
    return st.session


@router.post("/enrol/record")
async def enrol_record(body: RecordBody, request: Request, rec: Recorder = Depends(get_recorder)) -> dict:
    st = _state(request)
    if st.recording:
        raise HTTPException(409, BUSY)
    sess = _session(st)
    seconds, script = ((CONSENT_SECONDS, sess.sentence) if body.step == "consent"
                       else (REFERENCE_SECONDS, PASSAGE))
    st.recording = True
    at = now()
    fut = asyncio.ensure_future(asyncio.to_thread(rec.record, seconds, script))

    def released(f: asyncio.Future) -> None:   # the flag drops when the microphone really stops,
        st.recording = False                   # even if this request went away first
        f.cancelled() or f.exception()
    fut.add_done_callback(released)
    try:
        pcm = await asyncio.shield(fut)
    except Exception as e:  # noqa: BLE001 - no input device, no permission, PortAudio error
        log.warning("myvoice: recording failed (%s: %s)", type(e).__name__, e)
        raise HTTPException(503, f"could not record from the microphone: {type(e).__name__}: {e}") from None
    quiet = rms(pcm) < MIN_RMS
    if quiet or st.session is not sess:
        sess.clips.pop(body.step, None)
    else:
        sess.clips[body.step] = (pcm, at)
    return {"ok": not quiet, "seconds": round(len(pcm) / 2 / SAMPLE_RATE, 2), "peak": round(peak(pcm), 3),
            "too_quiet": quiet, "snr_db": (snr := snr_db(pcm)), "noisy": not quiet and snr < MIN_SNR_DB}


@router.post("/enrol/finish")
async def enrol_finish(request: Request, rec: Recorder = Depends(get_recorder)) -> dict:
    st = _state(request)
    if st.recording:
        raise HTTPException(409, BUSY)
    sess = _session(st)
    missing = [s for s in STEPS if s not in sess.clips]
    if missing:
        raise HTTPException(409, f"not recorded yet: {', '.join(missing)} (POST /myvoice/enrol/record)")
    if rec.fixture and _real_enrolment_on_disk():
        raise HTTPException(409, "a real enrolment is on file; a test-fixture enrolment will not replace it")
    (c_pcm, c_at), (r_pcm, r_at) = sess.clips["consent"], sess.clips["reference"]
    speaker = FIXTURE_SPEAKER if rec.fixture else sess.name
    await asyncio.to_thread(write_enrolment, speaker, sess.nonce, sess.sentence, c_pcm, r_pcm, c_at, r_at,
                            rec.fixture, rec.source)
    st.session = None
    try:
        myvoice.check_consent()
    except ConsentError as e:
        raise HTTPException(409, f"the enrolment was written but the consent gate refuses it: {e}") from None
    return {"enrolled": True}


@router.delete("")
async def revoke(request: Request) -> dict:
    st = _state(request)
    if st.recording:
        raise HTTPException(409, BUSY)
    st.session = None

    def wipe() -> None:
        remove_enrolment()
        n = myvoice.purge_cache()
        log.info("myvoice revoked: enrolment removed, %d cached line(s) and %d preview(s) deleted",
                 n, prune_previews(0))
    await asyncio.to_thread(wipe)
    return {"enrolled": False}


@router.post("/preview")
async def preview(body: PreviewBody) -> dict:
    require_enrolment()
    try:
        await asyncio.to_thread(prune_previews)
        out, seconds = await asyncio.to_thread(make_preview, body.text, body.lang, body.emotion)
    except ConsentError as e:
        raise HTTPException(409, f"no valid own-voice enrolment: {e}") from None
    except Exception as e:  # noqa: BLE001 - model missing, out of memory, no audio
        log.warning("myvoice: preview failed (%s: %s)", type(e).__name__, e)
        raise HTTPException(503, f"could not make the preview: {type(e).__name__}: {e}") from None
    return {"audio_url": f"/jobs/{PREVIEW_DIR}/{out.name}", "seconds": round(seconds, 2)}

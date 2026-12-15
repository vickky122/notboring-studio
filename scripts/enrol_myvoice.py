#!/usr/bin/env python
"""Enrol YOUR OWN voice for the opt-in "myvoice" narration provider (T-049, film rule 8).

    .venv/bin/python scripts/enrol_myvoice.py --name "Your Name"

Records LIVE from the microphone only. There is no option to pass an audio file, on purpose.
  1. prints a consent sentence with today's date and a random code, and records you reading it
  2. records a ~10 s reference clip of you reading a short passage
  3. writes jobs/_myvoice/{consent.wav, ref.wav, consent.json}
The provider checks consent.json (scope "self-only" + sha256 of both clips) before every line.
Only enrol your own voice. To revoke:  .venv/bin/python scripts/enrol_myvoice.py --revoke
(stops use and deletes cached audio).

--listen speaks 3 fixed lines (a question, a punchline, a calm fact) in each emotion mode
(MYVOICE_EMOTION=flat|natural|lively) with the ALREADY ENROLLED voice and plays them, so you
can pick a mode by ear. It takes no audio input and refuses without valid consent.

--test-fixture builds a clearly synthetic enrolment from the macOS `say` voice, for tests and
smoke runs. It is marked not-a-person in consent.json.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from studio import myvoice_api as api  # noqa: E402
from studio.myvoice_api import (FIXTURE_SPEAKER, PASSAGE, consent_sentence, now, record_pcm,  # noqa: E402,F401
                                remove_enrolment, rms, say_pcm, write_enrolment as save, write_wav)
from studio.providers.myvoice import MYVOICE_DIR, purge_cache  # noqa: E402

MIN_RMS = api.MIN_RMS
# T-057: what makes the clone closer. The model copies the first 10 s of this clip most closely
# (the first 6 s above all), and both clips together set the speaker's timbre.
REF_GUIDANCE = ("    For the closest clone: a quiet room, the microphone a hand's width from your mouth,\n"
                "    the same voice and pace you narrate films in. Start speaking as soon as you see\n"
                "    RECORDING. Act it out like telling a friend: surprised, then calm, then curious,\n"
                "    then a slow punchline. Short natural pauses at '...' are good, no long silences:\n"
                "    the first 6 to 10 seconds count most.\n"
                "    If you run out of passage, start it again until the recording stops.\n")


def record(seconds: float, what: str) -> bytes:
    """Record from the default input device (studio.myvoice_api.record_pcm, the same code the
    studio page uses). The only audio source for a real enrolment."""
    input(f"\nPress Enter, then {what} ({seconds:.0f} s of recording)... ")
    for n in (3, 2, 1):
        print(f"  {n}", flush=True)
        time.sleep(0.6)
    print("  RECORDING", flush=True)
    pcm = record_pcm(seconds)
    print("  done")
    if rms(pcm) < MIN_RMS:
        sys.exit("Nothing was recorded (silence). Check the microphone and its permission, then run again. "
                 "Nothing was written.")
    return pcm


LISTEN_LINES = [("question", "So why does a refund still take a whole week?"),
                ("punchline", "Nobody knows!"),
                ("calm fact", "In 2026, about 3 of every 10 refunds took more than 5 days.")]


def listen_lines():
    """Yield (mode, kind, text, params, wav_path, seconds_to_make) for 3 lines x 3 modes, spoken by the
    enrolled voice through the normal provider (so the consent gate applies). No audio input."""
    from studio.providers import myvoice
    voice = myvoice.MyVoice()
    voice.preflight()
    before = os.environ.get("MYVOICE_EMOTION")
    try:
        for mode in ("flat", "natural", "lively"):
            os.environ["MYVOICE_EMOTION"] = mode
            for kind, text in LISTEN_LINES:
                t0 = time.monotonic()
                wav = voice.synth(text, "", "en")
                yield mode, kind, text, myvoice.line_params(text, mode), wav, time.monotonic() - t0
    finally:
        if before is None:
            os.environ.pop("MYVOICE_EMOTION", None)
        else:
            os.environ["MYVOICE_EMOTION"] = before


def listen() -> None:
    from studio.providers.base import ProviderError
    print("Speaking 3 lines in each of 3 modes with the enrolled voice (the first line loads the model).")
    try:
        for mode, kind, text, p, wav, secs in listen_lines():
            print(f"\n[{mode}] {kind}: {text}\n    exaggeration {p['exaggeration']}, cfg_weight {p['cfg_weight']}, "
                  f"temperature {p['temperature']}  (made in {secs:.1f} s)", flush=True)
            subprocess.run(["afplay", str(wav)], check=False)
    except ProviderError as e:
        sys.exit(f"Refused: {e}")
    print("\nPick one and start the server with it, e.g.  MYVOICE_EMOTION=lively VOICE_PROVIDER=myvoice "
          "uvicorn studio.main:app")


def main() -> None:
    ap = argparse.ArgumentParser(description="Enrol your own voice (live microphone only).")
    ap.add_argument("--name", help="your name, as spoken in the consent sentence")
    ap.add_argument("--ref-seconds", type=float, default=12.0)
    ap.add_argument("--consent-seconds", type=float, default=14.0)
    ap.add_argument("--test-fixture", action="store_true",
                    help="synthetic enrolment from the macOS say voice (not a person); for tests")
    ap.add_argument("--revoke", action="store_true", help="stops use and deletes cached audio: removes jobs/_myvoice and every cached myvoice line")
    ap.add_argument("--listen", action="store_true",
                    help="play 3 lines in each emotion mode with the already enrolled voice, then stop")
    args = ap.parse_args()

    if args.listen:
        listen()
        return

    if args.revoke:
        remove_enrolment()
        n = purge_cache()
        print(f"Revoked: stops use and deletes cached audio. {MYVOICE_DIR} removed, "
              f"{n} cached line(s) deleted. The myvoice provider now refuses.")
        print("Films already made keep their soundtrack; delete those jobs/<id> folders yourself.")
        return

    nonce = api.new_nonce()
    if args.test_fixture:
        sentence = consent_sentence("a test fixture, not a person", nonce)
        c_at = now()
        consent_pcm = say_pcm(sentence)
        r_at = now()
        ref_pcm = say_pcm(PASSAGE)
        out = save(FIXTURE_SPEAKER, nonce, sentence, consent_pcm, ref_pcm, c_at, r_at, True)
        print(f"TEST FIXTURE enrolment written to {out} (macOS say voice, not a person).")
        print("The provider refuses it unless MYVOICE_ALLOW_FIXTURE=1 is set.")
        return

    if not args.name or not args.name.strip():
        ap.error("--name is required (your own name)")
    name = args.name.strip()
    sentence = consent_sentence(name, nonce)
    print("This enrols YOUR OWN voice only. Do not record anyone else.\n")
    print("Step 1 of 2. Read this sentence aloud, exactly:\n")
    print(f"    {sentence}")
    c_at = now()
    consent_pcm = record(args.consent_seconds, "read the consent sentence")
    print("\nStep 2 of 2. Read this passage aloud in your normal narration voice:\n")
    print(REF_GUIDANCE)
    print(f"    {PASSAGE}")
    r_at = now()
    ref_pcm = record(args.ref_seconds, "read the passage")
    out = save(name, nonce, sentence, consent_pcm, ref_pcm, c_at, r_at, False)
    print(f"\nEnrolled. Files are in {out}.")
    print("Make a film in your voice:  VOICE_PROVIDER=myvoice uvicorn studio.main:app")
    print("Revoke (stops use and deletes cached audio):  .venv/bin/python scripts/enrol_myvoice.py --revoke")


if __name__ == "__main__":
    main()

"""Writer agent: prompt + target length + language -> script.json (studio/schemas/script.json).

    from studio.agents.writer import write_script, shorten, write_sample
    script = write_script("How does UPI work?", target_seconds=35, language="en")
    script = shorten(script, over_by=4.2)          # Voice said the film is 4.2 s too long
    script = write_sample("samples/02-upi.md")     # prompt, genre, length, language from a sample brief

Live path: one Claude call through studio.llm (structured outputs, api_schema("script"); provider
LLM_PROVIDER = auto | anthropic_api | claude_cli | stub, see studio/llm.py), then
validate("script") + check_script(); on failure ONE retry that carries the error,
then WriterError. stop_reason "refusal" (after the server-side fallback) is a
failed step. A validated result is cached by input hash under the cache dir
(studio/providers/cache.py), so a repeat run makes no call; failures are never cached.

STUB_AGENTS=1 (or LLM_PROVIDER resolving to stub, with no client given): no network. write_script
returns tests/fixtures/script_valid.json;
shorten cuts middle `explain` lines deterministically.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import time
import uuid
from pathlib import Path
from studio import llm
from studio.providers.cache import cache_key, cache_path, key_lock
from studio.schemas.api import api_schema
from studio.schemas.validate import MAX_FILM_SECONDS, SchemaValidationError, validate

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "writer.md"
STUB_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "script_valid.json"

DEFAULT_MODEL = llm.DEFAULT_MODEL
MAX_TOKENS = 4000
WORDS_PER_SECOND = 3.35       # measured Kokoro speed (latency audit, T-044); 2.6 made every film pay a shorten round
BUDGET_WPS = 3.3              # word budget per spoken second, a hair under the measured rate
BUDGET_GAPS_S = 4.0           # seconds of pauses between lines the budget leaves out
MAX_WORDS_PER_LINE = 13
SOFT_OVER = "$.lines: estimated"   # prefix of the soft-max problem (write_script drops it on the retry)
GAP_S, SCENE_GAP_S = 0.26, 0.6
USD_PER_MTOK_IN, USD_PER_MTOK_OUT = 2.0, 10.0
FALLBACK_BETA = llm.FALLBACK_BETA
HOOK_BEATS = ("meme", "sting")


class WriterError(RuntimeError):
    """The Writer step failed (invalid twice, refusal, or no text)."""


# ---------------------------------------------------------------- rules

def line_range(target_seconds: float) -> tuple[int, int]:
    """Allowed line count for a target length: 30-40 s -> 8-10, ~60 s -> 12-14."""
    t = float(target_seconds)
    if t < 30:
        lo = max(4, int(t // 4))
        return lo, lo + 2
    if t <= 40:
        return 8, 10
    if t < 55:
        return 10, 12
    return 12, 14


def word_budget(target_seconds: float) -> int:
    """Total words for a target length: (target - 4 s of gaps) x 3.3. 35 s -> 102, 60 s -> 185."""
    return max(20, int(round((float(target_seconds) - BUDGET_GAPS_S) * BUDGET_WPS)))


def soft_max_seconds(target_seconds: float) -> float:
    """Same cap as studio.pipeline.soft_max_seconds: target + 5 s, at most the 65 s hard maximum."""
    return min(MAX_FILM_SECONDS, float(target_seconds) + 5.0)


def estimate_seconds(script: dict) -> float:
    """Rough spoken length: words / WORDS_PER_SECOND (3.35, measured Kokoro), plus the gaps Voice inserts."""
    total = 0.0
    for i, line in enumerate(script["lines"]):
        total += len(line["text"].split()) / WORDS_PER_SECOND
        if i:
            total += SCENE_GAP_S if line["scene_break"] else GAP_S
    return round(total, 2)


# ---------------------------------------------------------------- English stays English (T-039)

# Roman-Hindi words an English voice would mangle ("gaadi" -> "Gotti"). Whole words, case-insensitive.
# Kept tight on purpose: nothing that is also an English word or common name (to, do, so, he, the, me,
# hi, ho, de, le, mat, main, mein, hum, bolo, lena, dena ...). Proper nouns (Paytm, Diwali) and
# English-adopted words (chai, jugaad) are not listed, so they pass. Words that are also first names or
# acronyms (abhi, aap, apna, dost, sahi, aaj) are not listed either; and any word that appears in the
# user's own prompt or notes is exempt (a character called "Abhi", the party "AAP"), see check_english.
ROMAN_HINDI = frozenset("""
bhai bhaiya bhaiyya yaar kya hai hain hoga nahi nahin kar karo karna karke karta karti karte kiya kijiye
kaise kyun kyu kyunki kahan kaun kitna kitne accha acha achha paisa paise rupaye toh bas arre arey
bahut bohot thoda jaldi chalo ruko suno dekho batao matlab bilkul ekdum zyada theek thik
kuch bhi yeh woh mera tera apni tum mujhe aur lekin magar phir sirf wahi yahi kaam pyaar
samajh samjha ghar gaya gaye jao wapas badhiya seedha shubhkamnayein
""".split())
# Ambiguous with English on its own ("lo and behold"): flagged only within 2 words of a ROMAN_HINDI token.
ROMAN_HINDI_NEAR = frozenset({"lo"})
_WORD = re.compile(r"[a-z]+(?:'[a-z]+)?")


def roman_hindi_hits(text: str, exempt: frozenset | set = frozenset()) -> list[str]:
    """Roman-Hindi words in `text` (whole words, case-insensitive), in order, no repeats.
    Words in `exempt` (lower case; the user's own prompt words) never count, not even as a neighbour of "lo"."""
    words = _WORD.findall(text.lower())
    hard = [w in ROMAN_HINDI and w not in exempt for w in words]
    hits: list[str] = []
    for i, w in enumerate(words):
        if hard[i] or (w in ROMAN_HINDI_NEAR and any(hard[max(0, i - 2):i + 3])):
            if w not in hits:
                hits.append(w)
    return hits


def check_english(script: dict, allow_text: str = "") -> list[str]:
    """Problems for a language "en" script: Roman-Hindi words in title, voice lines, headlines or the
    punchline card. Empty list = OK. Proper nouns (Paytm, Diwali) and Indian context in English words pass.
    Any word that appears in `allow_text` (the user's prompt and notes) is exempt: "Abhi pays rent" is
    the user's own name for the character, not a Hindi slip."""
    exempt = frozenset(_WORD.findall((allow_text or "").lower()))
    fields = [("$.title", script.get("title"))]
    for i, ln in enumerate(script["lines"]):
        fields += [(f"$.lines[{i}].text", ln.get("text")), (f"$.lines[{i}].headline", ln.get("headline"))]
    fields.append(("$.punchline_card", script.get("punchline_card")))
    problems = []
    for path, text in fields:
        hits = roman_hindi_hits(text, exempt) if text else []
        if hits:
            problems.append(
                f"{path}: Roman-Hindi word(s) {', '.join(repr(h) for h in hits)} in an English film; an English voice "
                f"mangles them. Say it in plain English words (₹, UPI, chai are fine): {text!r}"
            )
    return problems


# ---------------------------------------------------------------- what kind of film the prompt asks for (T-061)

MOMENT_GENRE = "cinematic-story"     # the existing genre a moment film is written as
# A question, or a problem to be explained: the film stays an explainer.
_EXPLAIN_INTENT = re.compile(
    r"\?|\b(?:why|how|what|when|which|who|explain\w*|difference|versus|vs|works?|meaning|reasons?|science|facts?|"
    r"tips|guide|steps|stuck|pending|fail(?:s|ed|ing)?|errors?|problems?|issues?|slow|scam\w*|myths?|rules?)\b", re.I)
# A described moment or scene: someone (I, we, my) living it, or "a day at ...".
_MOMENT_INTENT = re.compile(
    r"\b(?:i|i'm|im|i'll|i've|me|my|mine|myself|we|we're|our|us)\b"
    r"|^\s*(?:a|an|the|one|that|this)\s+(?:\w+\s+)?(?:day|night|morning|evening|afternoon|weekend|trip|walk|ride|"
    r"drive|moment|memory|sunset|sunrise|monsoon|winter|summer)\b"
    r"|\b(?:enjoying|celebrating|remembering|missing|watching the|first day|first time|first salary)\b", re.I)
_EXPLAINER_TITLE = re.compile(r"^\s*(?:why|how|what|when|which|who|the science|the reason)\b", re.I)


def prompt_intent(prompt: str) -> str:
    """"explainer" or "moment". A why / how / what-happens question, or a problem, stays an explainer (the
    default, also for a bare topic like "UPI"). A described moment or scene ("i am enjoying snowfall in
    manali", "a day at the beach", "my first salary") is a moment film."""
    text = prompt or ""
    if _EXPLAIN_INTENT.search(text):
        return "explainer"
    return "moment" if _MOMENT_INTENT.search(text) else "explainer"


def check_moment(script: dict) -> list[str]:
    """Rules for a moment film: its genre, and no forced "Why ..." explainer title. Empty list = OK."""
    problems = []
    if script.get("genre") != MOMENT_GENRE:
        problems.append(f"$.genre: the prompt describes a moment, not a question; write a moment film with genre "
                        f"'{MOMENT_GENRE}', got '{script.get('genre')}'")
    if _EXPLAINER_TITLE.search(script.get("title") or ""):
        problems.append(f"$.title: {script.get('title')!r} is an explainer title; a moment film is titled after the "
                        "moment itself (no 'Why ...' / 'How ...'), and it invents no science")
    return problems


def check_script(script: dict, target_seconds: float | None = None, language: str | None = None,
                 allow_text: str = "") -> list[str]:
    """Rules the schema cannot express. Empty list = OK. Run only after validate("script").
    allow_text: words from the user's prompt/notes that the English check must not flag."""
    problems: list[str] = []
    lines = script["lines"]
    target = script["target_seconds"] if target_seconds is None else target_seconds
    lo, hi = line_range(target)
    if not lo <= len(lines) <= hi:
        problems.append(f"$.lines: has {len(lines)} lines, a {target:g} s film needs {lo}-{hi}")
    ids = [ln["id"] for ln in lines]
    if ids != list(range(1, len(lines) + 1)):
        problems.append(f"$.lines[*].id: ids must be 1..{len(lines)} in order, got {ids}")
    beats = [ln["beat"] for ln in lines]
    for i, want in enumerate(HOOK_BEATS):
        if i < len(beats) and beats[i] != want:
            problems.append(f"$.lines[{i}].beat: line {i + 1} must be '{want}', got '{beats[i]}'")
    if beats and beats[-1] != "cta":
        problems.append(f"$.lines[{len(beats) - 1}].beat: last line must be 'cta', got '{beats[-1]}'")
    if language is not None and script["language"] != language:
        problems.append(f"$.language: asked for '{language}', got '{script['language']}'")
    if (script["language"] if language is None else language) == "en":
        problems += check_english(script, allow_text)
    if target_seconds is not None and abs(script["target_seconds"] - target_seconds) > 0.5:
        problems.append(f"$.target_seconds: asked for {target_seconds:g}, got {script['target_seconds']:g}")
    est = estimate_seconds(script)
    if est > MAX_FILM_SECONDS:
        problems.append(f"$.lines: estimated {est:.1f} s spoken, hard maximum is {MAX_FILM_SECONDS:g} s; cut middle lines")
    elif target_seconds is not None and est > soft_max_seconds(target):
        # Caught here, the Writer's one retry fixes it (one Claude call) instead of a Voice pass + shorten round.
        words = sum(len(ln["text"].split()) for ln in lines)
        problems.append(f"{SOFT_OVER} {est:.1f} s spoken ({words} words), over the {soft_max_seconds(target):g} s cap "
                        f"for a {target:g} s film; cut to about {word_budget(target)} words (shorter middle lines)")
    return problems


def _check_shortened(before: dict, after: dict) -> list[str]:
    problems: list[str] = []
    for i in range(min(3, len(before["lines"]))):  # the hook (meme, sting(s)) stays word for word
        b = before["lines"][i]
        if b["beat"] not in ("meme", "sting"):
            break
        if i >= len(after["lines"]) or after["lines"][i]["text"] != b["text"]:
            problems.append(f"$.lines[{i}].text: hook line {i + 1} must stay unchanged: {b['text']!r}")
    if len(after["lines"]) >= len(before["lines"]) and estimate_seconds(after) >= estimate_seconds(before):
        problems.append("$.lines: shortened script is not shorter; cut middle explain lines")
    return problems


# ---------------------------------------------------------------- client plumbing

def _stub(client=None) -> bool:
    """STUB_AGENTS=1, or no client given and LLM_PROVIDER resolves to stub (studio.llm.use_stub)."""
    return llm.use_stub(client)


def _model() -> str:
    return llm.model()


def system_prompt() -> str:
    return PROMPT_PATH.read_text()


def _client():
    """anthropic.Anthropic() (kept for callers; studio.llm builds its own when no client is given)."""
    return llm._client()


def _call(client, user_text: str, meta: dict) -> str:
    """One structured-output call via studio.llm. Returns the JSON text; raises WriterError on
    refusal/no text/CLI failure. client None = the LLM_PROVIDER provider."""
    return llm.complete(system=system_prompt(), text=user_text, schema=api_schema("script"), effort="low",
                        max_tokens=MAX_TOKENS, client=client, meta=meta, error=WriterError, agent="writer")


def _parse_and_check(text: str, check, attempt: int = 1) -> dict:
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        raise SchemaValidationError("script", [f"$: not valid JSON ({e})"]) from e
    validate("script", obj)
    problems = check(obj, attempt)   # attempt: 1 = first model call, 2 = the retry
    if problems:
        raise SchemaValidationError("script", problems)
    return obj


def _generate(user_text: str, check, client, meta: dict) -> dict:
    """Call, validate + check, one retry with the error, else WriterError."""
    text = _call(client, user_text, meta)
    try:
        return _parse_and_check(text, check, 1)
    except SchemaValidationError as err:
        # Retry as a fresh single-turn request (no assistant replay: no prefill, no thinking replay).
        retry = (
            f"{user_text}\n\nA previous attempt returned this JSON:\n{text}\n\n"
            f"It was rejected:\n{err}\n\nReturn the full corrected script JSON."
        )
        text = _call(client, retry, meta)
        try:
            return _parse_and_check(text, check, 2)
        except SchemaValidationError as err2:
            raise WriterError(f"Writer output invalid after one retry: {err2}") from err2


def _cached(fn: str, inputs: dict, produce, meta: dict) -> dict:
    """Return the cached validated script for these inputs, else produce() and store it."""
    ns = f"claude:{_model()}:writer:" + hashlib.sha256(system_prompt().encode()).hexdigest()[:12]
    key = cache_key(ns, fn, inputs)
    dest = cache_path(key, ".json")
    meta.update(cached=False, cache_key=key)
    with key_lock(key) as held:   # T-043: timed; a cancelled film's orphan can hold it for LLM_TIMEOUT_S
        if dest.is_file():
            meta["cached"] = True
            return json.loads(dest.read_text())
        if not held:
            meta["cache_lock_skipped"] = True
        t0 = time.monotonic()
        obj = produce()
        meta["seconds"] = round(time.monotonic() - t0, 2)
        meta["cost_usd"] = round(
            meta.get("input_tokens", 0) * USD_PER_MTOK_IN / 1e6 + meta.get("output_tokens", 0) * USD_PER_MTOK_OUT / 1e6, 5
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")   # two threads may write one key
        tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2))
        os.replace(tmp, dest)
        return obj


# ---------------------------------------------------------------- public API

def write_script(
    prompt: str,
    target_seconds: float = 60,
    language: str = "en",
    genre: str | None = None,
    notes: str | None = None,
    *,
    client=None,
    meta: dict | None = None,
) -> dict:
    """Write a schema-valid script for `prompt`.

    target_seconds sets the line count (line_range). genre is optional (Writer picks one
    if None). notes is extra brief text (e.g. a sample's engine/route notes). client is an
    anthropic.Anthropic (tests pass a mock). meta, if given, is filled with cached,
    attempts, input_tokens, output_tokens, cost_usd, seconds.
    """
    meta = {} if meta is None else meta
    if _stub(client):
        meta.update(cached=False, stub=True, attempts=0, cost_usd=0.0, provider="stub")
        out = json.loads(STUB_FIXTURE.read_text())
        # T-039: the language check runs on the stub too; it only reports (the stub output is never changed)
        meta["language_flags"] = check_english(out, f"{prompt}\n{notes or ''}") if language == "en" and out["language"] == "en" else []
        return out
    lo, hi = line_range(target_seconds)
    budget = word_budget(target_seconds)
    parts = [
        f"Prompt: {prompt}",
        f"Language: {language}",
        f"Target length: {target_seconds:g} seconds (target_seconds = {target_seconds:g}).",
        f"Line count: exactly {lo}-{hi} lines. Count them before answering.",
        f"Word budget: about {budget - 10}-{budget} words in total across all lines (speech runs ~{WORDS_PER_SECOND:g} "
        f"words per second plus ~{BUDGET_GAPS_S:g} s of pauses), at most {MAX_WORDS_PER_LINE} words per line. "
        "Count the words before answering.",
        f"Genre: {genre}" if genre else "Genre: choose the best fit.",
    ]
    # T-061: only a prompt that describes a moment changes the request; explainer requests stay as they were
    moment = genre is None and prompt_intent(prompt) == "moment"
    if moment:
        parts[-1] = f"Genre: {MOMENT_GENRE}"
        parts.append("Film kind: MOMENT film. The prompt describes a moment, it does not ask a question. Follow "
                     "'Moment films' in your instructions: stay inside the moment the prompt names, first or second "
                     "person, sensory and concrete. No 'Why ...' title, no science lesson, no invented facts.")
    if notes:
        parts.append(f"Brief notes (facts and look; use what helps):\n{notes}")
    user_text = "\n".join(parts)

    def check(obj: dict, attempt: int = 1) -> list[str]:
        problems = check_script(obj, target_seconds, language, f"{prompt}\n{notes or ''}")
        if attempt > 1:   # the retry still a little long is accepted: Voice measures it and shorten() handles it
            problems = [p for p in problems if not p.startswith(SOFT_OVER) or "hard maximum" in p]
        if genre and obj["genre"] != genre:
            problems.append(f"$.genre: asked for '{genre}', got '{obj['genre']}'")
        if moment:
            problems += check_moment(obj)
        return problems

    inputs = {"prompt": prompt, "target_seconds": float(target_seconds), "language": language,
              "genre": genre, "notes": notes}
    return _cached("write_script", inputs, lambda: _generate(user_text, check, client, meta), meta)


def _stub_shorten(script: dict, over_by: float) -> dict:
    out = copy.deepcopy(script)
    lines = out["lines"]
    goal = estimate_seconds(script) - over_by
    floor = 4  # schema minimum
    # Cut from the middle outwards: explain lines first, then gags; never the hook or the CTA.
    for beat in ("explain", "gag"):
        while estimate_seconds(out) > goal and len(lines) > floor:
            mid = len(lines) / 2
            cands = [i for i, ln in enumerate(lines) if ln["beat"] == beat and i >= 3 and i < len(lines) - 1]
            if not cands:
                break
            lines.pop(min(cands, key=lambda i: abs(i - mid)))
    for i, ln in enumerate(lines, start=1):
        ln["id"] = i
    return out


def shorten(script: dict, over_by: float, *, client=None, meta: dict | None = None) -> dict:
    """Cut middle lines so the film is ~over_by seconds shorter. The hook stays word for word."""
    meta = {} if meta is None else meta
    if _stub(client):
        meta.update(cached=False, stub=True, attempts=0, cost_usd=0.0, provider="stub")
        return _stub_shorten(script, over_by)
    target = script["target_seconds"]
    user_text = (
        f"Voice measured this script and the film is {over_by:.1f} s too long.\n"
        f"Shorten it by at least {over_by:.1f} s of speech: cut or merge MIDDLE lines (explain lines first). "
        "Never change the hook: the meme line and the sting line(s) stay word for word. Keep the cta last. "
        f"Keep language, genre and target_seconds; renumber ids 1..n; keep at least 4 lines "
        "and keep every fact consistent.\n\nScript:\n" + json.dumps(script, ensure_ascii=False, indent=2)
    )

    def check(obj: dict, attempt: int = 1) -> list[str]:
        allow = " ".join(filter(None, [script["title"], script.get("punchline_card")] + [
            f"{ln['text']} {ln.get('headline') or ''}" for ln in script["lines"]]))   # words already in the script stay
        problems = [p for p in check_script(obj, target, script["language"], allow) if not p.startswith("$.lines: has ")
                    and not (p.startswith(SOFT_OVER) and "hard maximum" not in p)]   # Voice re-measures; the loop cuts again
        return problems + _check_shortened(script, obj)

    inputs = {"script": script, "over_by": round(float(over_by), 2)}
    return _cached("shorten", inputs, lambda: _generate(user_text, check, client, meta), meta)


_FIELD = re.compile(r"^(Genre|Language|Length|Prompt):\s*(.+?)\s*$", re.M)


def parse_sample(path: str | Path) -> dict:
    """Read a samples/*.md brief -> {prompt, genre, language, target_seconds, notes}."""
    text = Path(path).read_text()
    fields: dict[str, str] = {}
    for line in text.splitlines():
        for part in line.split("|"):
            m = _FIELD.match(part.strip())
            if m:
                fields.setdefault(m.group(1).lower(), m.group(2))
    secs = re.search(r"(\d+(?:\.\d+)?)", fields.get("length", "60"))
    notes = "\n".join(
        ln for ln in text.splitlines()[1:]
        if ln.strip() and not ln.startswith(("Prompt:", "Genre:"))
    )
    return {
        "prompt": fields["prompt"],
        "genre": fields.get("genre"),
        "language": fields.get("language", "en"),
        "target_seconds": float(secs.group(1)) if secs else 60.0,
        "notes": notes or None,
    }


def write_sample(path: str | Path, *, client=None, meta: dict | None = None) -> dict:
    s = parse_sample(path)
    return write_script(s["prompt"], s["target_seconds"], s["language"], s["genre"], s["notes"],
                        client=client, meta=meta)


if __name__ == "__main__":  # python -m studio.agents.writer samples/02-upi.md
    import sys

    m: dict = {}
    out = write_sample(sys.argv[1], meta=m) if sys.argv[1].endswith(".md") else write_script(" ".join(sys.argv[1:]), meta=m)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    print(json.dumps(m), file=sys.stderr)

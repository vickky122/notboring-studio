"""Writer agent tests. Offline: the Claude client is a mock; STUB_AGENTS covers the stub path."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from studio.agents import writer  # noqa: E402
from studio.agents.writer import (  # noqa: E402
    WriterError,
    check_script,
    estimate_seconds,
    line_range,
    parse_sample,
    shorten,
    write_sample,
    write_script,
)
from studio.schemas.api import api_schema  # noqa: E402
from studio.schemas.validate import validate  # noqa: E402

FIX = ROOT / "tests" / "fixtures"
SAMPLES = sorted((ROOT / "samples").glob("*.md"))


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTEUR_CACHE_DIR", str(tmp_path / "cache"))
    for k in ("STUB_AGENTS", "CLAUDE_MODEL", "CLAUDE_FALLBACKS", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    # T-034: never reach the real `claude` CLI from these tests; no-client paths behave as before
    # (anthropic_api with no key fails), mock clients are used as given
    monkeypatch.setenv("LLM_PROVIDER", "anthropic_api")


def fixture_script():
    return json.loads((FIX / "script_valid.json").read_text())


def make_script(n, target=60, genre="3d-explainer", language="en"):
    """A valid n-line script built from the fixture: meme, sting first, cta last."""
    src = fixture_script()["lines"]
    assert 4 <= n <= 13
    keep = [0, 1] + list(range(3, 3 + n - 3)) + [12]
    lines = []
    for i, idx in enumerate(keep, start=1):
        ln = copy.deepcopy(src[idx])
        ln["id"] = i
        lines.append(ln)
    s = fixture_script()
    s.update(lines=lines, target_seconds=target, genre=genre, language=language)
    return s


def resp(obj=None, *, text=None, stop_reason="end_turn"):
    body = text if text is not None else json.dumps(obj)
    return SimpleNamespace(
        stop_reason=stop_reason,
        stop_details=SimpleNamespace(category="cyber") if stop_reason == "refusal" else None,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=body)],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
    )


class FakeClient:
    """Records calls to beta.messages.create / messages.create and replays queued responses."""

    def __init__(self, *responses):
        self.queue = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create("beta")))
        self.messages = SimpleNamespace(create=self._create("plain"))

    def _create(self, kind):
        def create(**kwargs):
            self.calls.append((kind, kwargs))
            r = self.queue.pop(0)
            return r(kwargs) if callable(r) else r
        return create


# ---------------------------------------------------------------- rules

@pytest.mark.parametrize("secs,expected", [(30, (8, 10)), (35, (8, 10)), (40, (8, 10)), (45, (10, 12)),
                                           (60, (12, 14)), (65, (12, 14)), (20, (5, 7)), (15, (4, 6))])
def test_line_range(secs, expected):
    assert line_range(secs) == expected


def test_fixture_script_passes_checks():
    s = fixture_script()
    validate("script", s)
    assert check_script(s, 60, "en") == []
    assert 40 < estimate_seconds(s) < 65


def test_fixture_no_longer_claims_never_stuck():
    s = fixture_script()
    assert "never stuck" not in json.dumps(s)
    assert "waiting to be matched" in s["lines"][3]["text"]


def test_shots_fixtures_show_the_phone_the_shopkeeper_stares_at():
    for f in FIX.glob("shots_*.json"):
        shot = json.loads(f.read_text())["shots"][2]
        assert "staring at the phone" in shot["subject"]
        assert "phone" in shot["kit_params"]["props_on"], f.name
        assert "phone" not in (shot["kit_params"]["props_off"] or []), f.name


def test_check_script_catches_rule_breaks():
    s = make_script(9, target=60)
    s["lines"][0]["beat"] = "explain"
    s["lines"][-1]["beat"] = "payoff"
    s["lines"][4]["id"] = 99
    problems = "\n".join(check_script(s, 60, "hi"))
    for needle in ("has 9 lines", "line 1 must be 'meme'", "last line must be 'cta'", "ids must be", "$.language"):
        assert needle in problems


# ---------------------------------------------------------------- stub mode

def test_stub_returns_fixture_without_a_client(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    monkeypatch.setattr(writer, "_client", lambda: pytest.fail("stub must not build a client"))
    s = write_script("anything", 35)
    validate("script", s)
    assert s == fixture_script()


def test_stub_shorten_cuts_middle_keeps_hook(monkeypatch):
    monkeypatch.setenv("STUB_AGENTS", "1")
    s = fixture_script()
    out = shorten(s, over_by=6)
    validate("script", out)
    assert out["lines"][:3] == s["lines"][:3]
    assert out["lines"][-1]["text"] == s["lines"][-1]["text"]
    assert [ln["id"] for ln in out["lines"]] == list(range(1, len(out["lines"]) + 1))
    assert estimate_seconds(out) <= estimate_seconds(s) - 6 + 0.01 or len(out["lines"]) < len(s["lines"])


# ---------------------------------------------------------------- live path (mocked)

def test_live_call_shape_and_result():
    good = make_script(9, target=35)
    client = FakeClient(resp(good))
    meta = {}
    out = write_script("How does UPI work?", 35, "en", "3d-explainer", client=client, meta=meta)
    assert out == good
    kind, kw = client.calls[0]
    assert kind == "beta"
    assert kw["model"] == "claude-sonnet-5-5"
    assert kw["output_config"]["format"] == {"type": "json_schema", "schema": api_schema("script")}
    assert kw["output_config"]["effort"] == "low"
    assert kw["betas"] == ["server-side-fallback-2026-07-01"] and kw["fallbacks"] == "default"
    for banned in ("temperature", "top_p", "top_k", "thinking", "tool_choice", "output_format"):
        assert banned not in kw
    assert kw["messages"][-1]["role"] == "user"  # no assistant prefill
    assert "8-10 lines" in kw["messages"][0]["content"]
    assert "five-beat hook" in kw["system"]
    assert meta["attempts"] == 1 and meta["cached"] is False
    assert meta["cost_usd"] == pytest.approx(1000 * 2 / 1e6 + 500 * 10 / 1e6)


def test_model_env_and_plain_endpoint(monkeypatch):
    monkeypatch.setenv("CLAUDE_MODEL", "claude-test-model")
    monkeypatch.setenv("CLAUDE_FALLBACKS", "0")
    client = FakeClient(resp(make_script(13)))
    write_script("x", 60, client=client)
    kind, kw = client.calls[0]
    assert kind == "plain" and kw["model"] == "claude-test-model"
    assert "betas" not in kw and "fallbacks" not in kw


def test_retry_once_with_validation_error():
    bad = make_script(13)
    bad["lines"][2]["beat"] = "joke"  # not in the enum
    client = FakeClient(resp(bad), resp(make_script(13)))
    meta = {}
    out = write_script("x", 60, client=client, meta=meta)
    validate("script", out)
    assert meta["attempts"] == 2
    retry_text = client.calls[1][1]["messages"][0]["content"]
    assert "$.lines[2].beat" in retry_text and "rejected" in retry_text
    assert len(client.calls[1][1]["messages"]) == 1


def test_retry_on_rule_break_and_bad_json():
    client = FakeClient(resp(text="{not json"), resp(make_script(10, target=35)))
    write_script("x", 35, client=client)
    assert "not valid JSON" in client.calls[1][1]["messages"][0]["content"]

    client = FakeClient(resp(make_script(13, target=35)), resp(make_script(9, target=35)))
    write_script("y", 35, client=client)
    assert "needs 8-10" in client.calls[1][1]["messages"][0]["content"]


def test_invalid_twice_fails_step_and_is_not_cached():
    client = FakeClient(resp(text="[]"), resp(text="[]"))
    with pytest.raises(WriterError, match="after one retry"):
        write_script("x", 60, client=client)
    client2 = FakeClient(resp(make_script(13)))
    write_script("x", 60, client=client2)
    assert len(client2.calls) == 1


def test_refusal_is_a_failed_step():
    client = FakeClient(resp(text="", stop_reason="refusal"))
    with pytest.raises(WriterError, match="refused"):
        write_script("x", 60, client=client)
    assert len(client.calls) == 1


def test_cache_hit_makes_no_call():
    client = FakeClient(resp(make_script(13)))
    a = write_script("same prompt", 60, client=client)
    meta = {}
    b = write_script("same prompt", 60, client=FakeClient(), meta=meta)
    assert a == b and meta["cached"] is True
    client3 = FakeClient(resp(make_script(9, target=35)))
    write_script("same prompt", 35, client=client3)  # different input -> miss
    assert len(client3.calls) == 1


def test_live_shorten_keeps_hook_or_retries():
    s = fixture_script()
    broken = copy.deepcopy(s)
    broken["lines"][0]["text"] = "A new hook."
    broken["lines"] = broken["lines"][:4] + broken["lines"][6:]
    for i, ln in enumerate(broken["lines"], 1):
        ln["id"] = i
    good = copy.deepcopy(broken)
    good["lines"][0]["text"] = s["lines"][0]["text"]
    client = FakeClient(resp(broken), resp(good))
    out = shorten(s, 4.0, client=client)
    assert out == good
    assert "hook line 1 must stay unchanged" in client.calls[1][1]["messages"][0]["content"]
    assert "4.0 s too long" in client.calls[0][1]["messages"][0]["content"]


# ---------------------------------------------------------------- samples

def test_parse_samples():
    assert len(SAMPLES) == 4
    got = {p.name: parse_sample(p) for p in SAMPLES}
    upi = got["02-upi.md"]
    assert upi["prompt"].startswith("How does a UPI payment travel")
    assert (upi["genre"], upi["language"], upi["target_seconds"]) == ("motion-graphics", "en", 45.0)
    assert "NPCI" in upi["notes"]
    assert got["04-presenter.md"]["target_seconds"] == 30.0
    assert got["01-charging.md"]["genre"] == "3d-explainer"


@pytest.mark.parametrize("path", SAMPLES, ids=lambda p: p.name)
def test_write_sample_valid_for_every_sample(path):
    brief = parse_sample(path)
    lo, hi = line_range(brief["target_seconds"])

    def reply(kw):
        return resp(make_script(lo + 1, brief["target_seconds"], brief["genre"], brief["language"]))

    client = FakeClient(reply)
    out = write_sample(path, client=client)
    validate("script", out)
    assert check_script(out, brief["target_seconds"], brief["language"]) == []
    assert out["genre"] == brief["genre"]
    assert brief["prompt"] in client.calls[0][1]["messages"][0]["content"]


# ---------------------------------------------------------------- T-039: English films stay English

ENGLISH_SENTENCES = [
    "₹2,000 at a Diwali sale.",
    "Tap Pay and the app sends a message, not money.",
    "He said to do it so the shop would hold me a seat; hi there.",
    "Then he went to the shop and said, lo and behold, the phone was dead.",
    "Paytm and PhonePe both talk to the same switch.",
    "So what do you do when the payment is pending? Tell me in the comments.",
    "The chai stall takes UPI, and the jugaad is that nobody carries change.",
    "Do not worry: the bank will give the money back in 1 day.",
    "Hi, me and my friend paid the bill, so the cashier let us go.",
    "Main street was quiet and the chow mein cart was shut.",
    "Look, the dog is home. Go on, take it.",
    "Take a mat, a mug and a bus; the lens will do the rest.",
    "Lena paid at the bolo tie stall, then left.",
]


def with_text(text, field="text", i=1):
    s = make_script(13)
    s["lines"][i][field] = text
    return s


def test_roman_hindi_fails_the_check():
    s = with_text("bhai, bas adjust kar lo")
    problems = check_script(s, 60, "en")
    assert len(problems) == 1 and problems[0].startswith("$.lines[1].text:")
    for word in ("'bhai'", "'bas'", "'kar'", "'lo'"):
        assert word in problems[0]


def test_inr_and_diwali_pass():
    assert check_script(with_text("₹2,000 at a Diwali sale"), 60, "en") == []


@pytest.mark.parametrize("sentence", ENGLISH_SENTENCES)
def test_normal_english_never_flags(sentence):
    assert writer.roman_hindi_hits(sentence) == []
    assert check_script(with_text(sentence), 60, "en") == []


def test_lo_only_near_another_hindi_word():
    assert writer.roman_hindi_hits("lo and behold") == []
    assert writer.roman_hindi_hits("Lo, the sun rose over the hills") == []
    assert writer.roman_hindi_hits("kar lo") == ["kar", "lo"]
    assert writer.roman_hindi_hits("Please wait, then lo and behold, kya hai") == ["kya", "hai"]  # 'lo' too far
    assert writer.roman_hindi_hits("BHAI, accha. Yaar!") == ["bhai", "accha", "yaar"]  # case-insensitive, whole words
    assert writer.roman_hindi_hits("barkar karma karting") == []  # whole words only


def test_headline_title_and_punchline_are_checked():
    for field, path in (("headline", "$.lines[3].headline"),):
        assert path in "\n".join(check_script(with_text("Paisa vasool", field, 3), 60, "en"))
    s = make_script(13)
    s["title"] = "Yaar, where did my money go"
    s["punchline_card"] = "Nahi, not lost."
    problems = "\n".join(check_script(s, 60, "en"))
    assert "$.title" in problems and "$.punchline_card" in problems


def test_hindi_film_is_not_checked():
    s = with_text("bhai, bas adjust kar lo", i=1)
    s["language"] = "hi"
    assert not any("Roman-Hindi" in p for p in check_script(s, 60, "hi"))


def test_hit_is_a_validation_error_and_the_single_retry_carries_it():
    bad = make_script(13)
    bad["lines"][1]["text"] = "bhai, bas adjust kar lo"
    client = FakeClient(resp(bad), resp(make_script(13)))
    meta = {}
    out = write_script("x", 60, client=client, meta=meta)
    assert meta["attempts"] == 2
    retry_text = client.calls[1][1]["messages"][0]["content"]
    assert "Roman-Hindi" in retry_text and "'bhai'" in retry_text and "rejected" in retry_text
    assert check_script(out, 60, "en") == []
    # still Hindi after the retry: the step fails
    client = FakeClient(resp(bad), resp(bad))
    with pytest.raises(WriterError, match="Roman-Hindi"):
        write_script("y", 60, client=client)


def test_shorten_checks_english_too():
    s = make_script(13)
    bad = copy.deepcopy(s)
    bad["lines"] = [ln for i, ln in enumerate(bad["lines"]) if i not in (5, 7)]
    for i, ln in enumerate(bad["lines"], start=1):
        ln["id"] = i
    bad["lines"][4]["text"] = "Yeh sab kuch hai"
    client = FakeClient(resp(bad), resp(bad))
    with pytest.raises(WriterError, match="Roman-Hindi"):
        shorten(s, over_by=4.0, client=client)


def test_prompt_forbids_hindi_words_for_english():
    p = writer.system_prompt()
    assert "English words only" in p and "bhai" in p


def test_stub_runs_the_check_without_changing_the_output(monkeypatch, tmp_path):
    monkeypatch.setenv("STUB_AGENTS", "1")
    meta = {}
    out = write_script("anything", 60, "en", meta=meta)
    assert out == fixture_script() and meta["language_flags"] == []
    assert check_script(out, 60, "en") == []
    # a tainted stub fixture is reported in meta, never rewritten
    tainted = fixture_script()
    tainted["lines"][1]["text"] = "bhai, bas adjust kar lo"
    path = tmp_path / "tainted.json"
    path.write_text(json.dumps(tainted))
    monkeypatch.setattr(writer, "STUB_FIXTURE", path)
    meta = {}
    assert write_script("anything", 60, "en", meta=meta) == tainted
    assert meta["language_flags"] and "bhai" in meta["language_flags"][0]


# ---------------------------------------------------------------- T-039 fix r1: names that are also Hindi words

def test_words_in_the_prompt_are_exempt():
    for line in ("Abhi pays rent on the 1st.", "AAP raised metro fares."):
        s = with_text(line)
        assert writer.check_english(s) == []                       # dropped from the list: no hit even without the prompt
    # words that stay on the list pass when the user's prompt or notes use them
    s = with_text("Kar pays rent on the 1st, and Bas Hai is his shop.")
    assert "'kar'" in "\n".join(check_script(s, 60, "en"))
    assert check_script(s, 60, "en", allow_text="Kar pays rent; the shop is Bas Hai") == []
    assert check_script(s, 60, "en", allow_text="Kar pays rent") != []   # only the prompt's own words are exempt
    assert writer.roman_hindi_hits("kar lo", exempt={"kar"}) == []     # an exempt word is no neighbour for 'lo'


def test_dropped_and_added_words():
    for w in ("abhi", "aap", "apna", "dost", "sahi", "aaj"):
        assert w not in writer.ROMAN_HINDI
        assert writer.roman_hindi_hits(f"{w.capitalize()} paid the bill.") == []
    for w in ("bhaiyya", "ghar", "gaya", "gaye", "jao", "wapas", "badhiya", "seedha", "shubhkamnayein"):
        assert writer.roman_hindi_hits(f"Say {w.upper()} now.") == [w]


def test_write_script_with_a_hindi_looking_name_in_the_prompt_passes_without_retry():
    s = make_script(13)
    s["lines"][1]["text"] = "Kar pays his rent on the 1st and the app says pending."
    client = FakeClient(resp(s))
    meta = {}
    out = write_script("Kar pays rent on the 1st", 60, client=client, meta=meta)
    assert meta["attempts"] == 1 and out["lines"][1]["text"].startswith("Kar pays")
    # the same line without Kar in the prompt is a validation error (retry carries it)
    client = FakeClient(resp(s), resp(make_script(13)))
    meta = {}
    write_script("How does UPI work?", 60, client=client, meta=meta)
    assert meta["attempts"] == 2 and "'kar'" in client.calls[1][1]["messages"][0]["content"]


@pytest.mark.parametrize("prompt,line", [("Abhi pays rent", "Abhi pays rent on the 1st and the app says pending."),
                                         ("AAP raised metro fares", "AAP raised metro fares, and your card feels it.")])
def test_judge_prompts_with_hindi_looking_names_pass_first_try(prompt, line):
    s = make_script(13)
    s["lines"][1]["text"] = line
    meta = {}
    out = write_script(prompt, 60, client=FakeClient(resp(s)), meta=meta)
    assert meta["attempts"] == 1 and out["lines"][1]["text"] == line


# ---------------------------------------------------------------- T-044: length right first time

def test_t044_words_per_second_and_word_budget():
    assert writer.WORDS_PER_SECOND == 3.35
    assert writer.word_budget(35) == 102 and 90 <= writer.word_budget(35) - 10 <= 100
    assert writer.word_budget(60) == 185
    assert writer.soft_max_seconds(35) == 40 and writer.soft_max_seconds(62) == 65


def test_t044_prompt_carries_the_word_budget():
    client = FakeClient(resp(make_script(9, target=35)))
    write_script("How does UPI work?", 35, "en", client=client)
    text = client.calls[0][1]["messages"][0]["content"]
    assert "Word budget: about 92-102 words" in text and "at most 13 words per line" in text
    assert "3.35 words per second" in writer.system_prompt()
    assert "2.6 words" not in writer.system_prompt()
    assert "Tell me in the comments" not in writer.system_prompt().split("## Example")[1]


def _long(script, extra_words):
    """extra_words more words, spread over the middle lines (each stays under the 160-char schema limit)."""
    s = copy.deepcopy(script)
    mid = s["lines"][2:-1]
    for k in range(extra_words):
        mid[k % len(mid)]["text"] += " so"
    assert all(len(ln["text"]) <= 160 for ln in s["lines"])
    return s


def test_t044_over_soft_max_is_flagged_for_the_writer_retry():
    s = make_script(9, target=35)
    assert check_script(s, 35, "en") == []
    over = _long(s, 40)   # +40 words: ~12 s over
    probs = check_script(over, 35, "en")
    assert any(p.startswith(writer.SOFT_OVER) and "40 s cap" in p and "102 words" in p for p in probs)
    assert not any(p.startswith(writer.SOFT_OVER) for p in check_script(over))   # no target given: no soft cap


def test_t044_soft_max_retry_then_accepted_even_if_still_a_little_long():
    s = make_script(9, target=35)
    over = _long(s, 40)
    client = FakeClient(resp(over), resp(over))
    out = write_script("x", 35, client=client)   # retry still long: accepted, Voice + shorten() handle it
    assert out == over and len(client.calls) == 2
    assert "over the 40 s cap" in client.calls[1][1]["messages"][0]["content"]


def test_t044_r1_schema_invalid_first_then_slightly_long_retry_is_accepted():
    s = make_script(9, target=35)
    over = _long(s, 25)                                   # a few seconds over the 40 s cap, under 65 s
    assert any(p.startswith(writer.SOFT_OVER) for p in check_script(over, 35, "en"))
    client = FakeClient(resp(text="{not json"), resp(over))   # attempt 1 never reaches check()
    out = write_script("x", 35, client=client)
    assert out == over and len(client.calls) == 2


# ---------------------------------------------------------------- T-061: explainer or moment film

def moment_script(**over):
    """A valid 9-line moment film for "i am enjoying snowfall in manali" (35 s)."""
    rows = [("meme", "Manali snow: free confetti, zero cleanup.", "Free *confetti*"),
            ("sting", "Then my fingers go numb inside wet gloves. Same with you?", "Fingers *numb*"),
            ("open_loop", "But the best part of this snowfall is still coming.", "Best part *ahead*"),
            ("explain", "Fat flakes land on my sleeve and stay for a second.", "Flakes on my *sleeve*"),
            ("gag", "My nose is now redder than the tomato soup.", "Nose gone *red*"),
            ("explain", "Pine trees wear white caps and the whole valley goes quiet.", "Valley gone *quiet*"),
            ("open_loop_2", "And then comes the thing I will take home.", "What I take *home*"),
            ("payoff", "Hot chai in cold hands. Nothing has ever tasted this good.", "Chai in cold *hands*"),
            ("cta", "Snowball fight, hot chai, or blanket? Comment below.", "Your snow *plan*")]
    s = {"title": "Snowfall in Manali", "language": "en", "genre": "cinematic-story", "target_seconds": 35,
         "lines": [{"id": i, "text": t, "beat": b, "scene_break": i in (3, 7), "headline": h}
                   for i, (b, t, h) in enumerate(rows, start=1)],
         "punchline_card": "Cold hands, warm chai, zero regrets."}
    s.update(over)
    return s


@pytest.mark.parametrize("prompt,kind", [
    ("i am enjoying snowfall in manali", "moment"),
    ("me enjoying snowfall in Manali", "moment"),
    ("a day at the beach", "moment"),
    ("my first salary", "moment"),
    ("I'll make a video of me drinking a chai", "moment"),
    ("Why does UPI say payment pending and then go through?", "explainer"),
    ("How does a UPI payment travel from your phone to the shop in 2 seconds?", "explainer"),
    ("Why does the last 20 percent of phone charging feel so slow?", "explainer"),
    ("what happens when I pay with UPI", "explainer"),
    ("my UPI payment is stuck", "explainer"),
    ("UPI", "explainer"),
    ("A presenter explains the film studio's critic loop in 30 seconds.", "explainer"),
    ("", "explainer"),
])
def test_t061_prompt_intent(prompt, kind):
    assert writer.prompt_intent(prompt) == kind


def test_t061_moment_script_is_a_valid_script_with_the_existing_beats():
    s = moment_script()
    validate("script", s)                      # no schema change: the beat order rules already allow it
    assert check_script(s, 35, "en", "i am enjoying snowfall in manali") == []
    assert writer.check_moment(s) == []
    assert s["genre"] in api_schema("script")["properties"]["genre"]["enum"]


def test_t061_moment_prompt_asks_for_a_moment_film_and_gets_one():
    good = moment_script()
    client = FakeClient(resp(good))
    meta = {}
    out = write_script("i am enjoying snowfall in manali", 35, "en", client=client, meta=meta)
    assert out == good and meta["attempts"] == 1
    kw = client.calls[0][1]
    user = kw["messages"][0]["content"]
    assert "Film kind: MOMENT film" in user and "Genre: cinematic-story" in user
    assert "## Moment films" in kw["system"] and "read what the prompt asks for" in kw["system"]


def test_t061_explainer_made_from_a_moment_prompt_is_sent_back_once():
    bad = make_script(9, target=35)            # a 3d-explainer for a moment prompt
    bad["title"] = "Why Manali Snowflakes Have 6 Arms"
    client = FakeClient(resp(bad), resp(moment_script()))
    meta = {}
    out = write_script("i am enjoying snowfall in manali", 35, "en", client=client, meta=meta)
    assert out["genre"] == "cinematic-story" and meta["attempts"] == 2
    retry = client.calls[1][1]["messages"][0]["content"]
    assert "the prompt describes a moment" in retry and "explainer title" in retry


def test_t061_moment_title_must_not_be_a_why_title():
    assert any("$.title" in p for p in writer.check_moment(moment_script(title="Why Manali Snow Feels Magical")))
    assert any("$.genre" in p for p in writer.check_moment(moment_script(genre="3d-explainer")))


def test_t061_explainer_prompt_request_is_unchanged_and_still_validates():
    """The default path: a why/how prompt gets no moment hint, picks its own genre, and the UPI fixture passes."""
    good = make_script(9, target=35)
    client = FakeClient(resp(good))
    out = write_script("Why does UPI say payment pending and then go through?", 35, "en", client=client)
    assert out == good and out["genre"] == "3d-explainer"
    user = client.calls[0][1]["messages"][0]["content"]
    assert "MOMENT" not in user and user.rstrip().endswith("Genre: choose the best fit.")
    assert len(client.calls) == 1
    fx = fixture_script()
    validate("script", fx)
    assert check_script(fx, 60, "en") == []


def test_t061_a_given_genre_wins_over_the_intent_guess():
    good = make_script(9, target=35, genre="presenter")
    client = FakeClient(resp(good))
    out = write_script("me explaining nothing, just my morning", 35, "en", "presenter", client=client)
    assert out["genre"] == "presenter" and "MOMENT" not in client.calls[0][1]["messages"][0]["content"]

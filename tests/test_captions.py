"""Phrase-aware caption grouping and the 0.6 s minimum (T-045)."""
import random

import pytest

from studio.render import captions as cap


def test_breaks_after_punctuation():
    groups = cap.word_groups("Your phone is full, but your photos are tiny.")
    assert groups[0].endswith("full,")
    assert all(2 <= len(g.split()) <= 4 for g in groups)
    assert " ".join(groups) == "Your phone is full, but your photos are tiny."


def test_never_ends_on_function_word():
    for line in ["I waited for the bus under a slow kettle of rain today",
                 "Open your settings and look at the system data number"]:
        groups = cap.word_groups(line)
        assert " ".join(groups) == line
        for g in groups[:-1]:
            assert g.split()[-1].lower() not in cap.FUNCTION_WORDS, groups


def test_short_lines_one_group():
    assert cap.word_groups("Storage full?") == ["Storage full?"]
    assert cap.word_groups("") == []


def test_min_caption_seconds():
    script = {"lines": [{"id": 1, "text": "Why does my phone say storage full when I barely have any photos at all?"}]}
    evs = cap.caption_events(script, [{"line_id": 1, "start": 0.0, "end": 3.6}])
    assert len(evs) >= 2
    assert all(e["end"] - e["start"] >= cap.MIN_CAPTION_S - 1e-6 for e in evs), evs
    assert evs[0]["start"] == 0.0 and evs[-1]["end"] == 3.6
    assert " ".join(e["text"] for e in evs) == script["lines"][0]["text"]


def test_devanagari_goes_through_chrome(tmp_path):
    import shutil

    import numpy as np
    import pytest
    from PIL import Image
    if not shutil.which("node") or not (cap.REPO_ROOT / "node_modules" / "playwright").exists():
        pytest.skip("node + playwright needed")
    assert cap.needs_chrome("एक रुपया") and not cap.needs_chrome("Storage full")
    paths = cap.render_caption_pngs([{"text": "एक रुपया"}, {"text": "Storage full"}], tmp_path, 360, 640)
    y0, y1 = cap.band_box(640)
    for p in paths:
        im = Image.open(p)
        assert im.size == (360, y1 - y0) and im.mode == "RGBA"
        a = np.asarray(im.getchannel("A"))
        assert a[0, 0] == 0 and (a > 200).mean() > 0.03     # transparent background, real text


# ---------- T-045 fix r1: phrase merge kept every word, never raises ----------

@pytest.mark.parametrize("line", [
    "Your phone says storage is full. Delete.",          # used to raise IndexError
    "Ask first, then pay the rupee. Done",               # used to drop and duplicate words
    "One. Two. Three. Four five six seven, eight. Nine",
    "Wait, what? No. Really, it's ₹470 crore. Done.",
    "नमस्ते, पैसा कितना है। हाँ। ठीक",
])
def test_word_groups_keep_every_word_in_order(line):
    groups = cap.word_groups(line)
    assert " ".join(groups).split() == line.split()
    for start, end in [(0.0, 3.0), (1.0, 1.4), (2.0, 9.0)]:
        ev = cap.caption_events({"lines": [{"id": 1, "text": line}]},
                                [{"line_id": 1, "start": start, "end": end}])
        assert " ".join(e["text"] for e in ev).split() == line.split()


def test_caption_events_fall_back_when_grouping_fails(monkeypatch):
    def boom(text):
        raise IndexError("boom")
    monkeypatch.setattr(cap, "word_groups", boom)
    line = "Your phone says storage is full. Delete."
    ev = cap.caption_events({"lines": [{"id": 1, "text": line}]}, [{"line_id": 1, "start": 0, "end": 3}])
    assert " ".join(e["text"] for e in ev).split() == line.split()
    assert ev[0]["start"] == 0 and ev[-1]["end"] == 3


def test_caption_fuzz_500_lines():
    rng = random.Random(7)
    toks = ["the", "your", "to", "a", "of", "and", "UPI", "₹470", "crore,", "5", "2026.", "hello",
            "world;", "wait—", "what?", "!!", "नमस्ते", "पैसा,", "कितना", "है।", "₹५००", "😀", "🙂🙃",
            "a-b", "x", "I'm", "—", "...", "का", "को"]
    for _ in range(500):
        words = []
        for _ in range(rng.randint(0, 40)):
            w = rng.choice(toks)
            if rng.random() < .2:
                w = "".join(rng.choice("abcdeé₹९क😀,.") for _ in range(rng.randint(1, 25)))
            words.append(w)
        text = rng.choice([" ", "  ", " \t", " \n"]).join(words)
        assert " ".join(cap.word_groups(text)).split() == text.split()
        start, dur = rng.uniform(0, 10), rng.choice([0.3, 0.8, 1.5, 2.5, 4, 8])
        ev = cap.caption_events({"lines": [{"id": 1, "text": text}]},
                                [{"line_id": 1, "start": start, "end": start + dur}])
        if not text.split():
            assert ev == []
            continue
        assert " ".join(e["text"] for e in ev).split() == text.split()
        assert abs(ev[0]["start"] - start) <= 1e-3 and abs(ev[-1]["end"] - (start + dur)) <= 1e-3
        for a, b in zip(ev, ev[1:]):
            assert a["end"] == b["start"]
        assert all(e["end"] > e["start"] for e in ev)


def test_short_caption_joins_the_other_neighbour():
    # "ok" is under 0.6 s; its shorter neighbour (6 words) is full, so it must join the other one
    ev = cap._line_events(1, ["a b c d e f", "ok", "seventeenths elevenths"], 0.0, 2.4)
    assert [e["text"] for e in ev] == ["a b c d e f", "ok seventeenths elevenths"]
    assert all(e["end"] - e["start"] >= cap.MIN_CAPTION_S for e in ev)

import json

from studio import batch, credits


def test_bullets_and_prompt():
    md = "# v1\n- **Export** in [4 sizes](http://x).\n* Own voice, with consent\n1. short\n2) A built-in editor for your clips\nplain line\n"
    assert batch.bullets(md) == ["Export in 4 sizes", "Own voice, with consent", "A built-in editor for your clips"]
    assert batch.prompt_for("Export in 4 sizes", "Explain it simply.") == "Release note: Export in 4 sizes. Explain it simply."


def test_dry_run_prints_and_empty_fails(tmp_path, capsys):
    f = tmp_path / "c.md"
    f.write_text("- First thing that shipped\n- Second thing that shipped\n")
    assert batch.main([str(f), "--dry-run", "--limit", "1"]) == 0
    assert capsys.readouterr().out.count("Release note:") == 1
    g = tmp_path / "e.md"
    g.write_text("nothing here\n")
    assert batch.main([str(g), "--dry-run"]) == 2


def test_credits_reads_film(tmp_path, capsys):
    j = tmp_path / "abc"
    j.mkdir()
    (j / "terminal.json").write_text(json.dumps({"data": {"film_seconds": 38.04}}))
    (j / "cost.json").write_text(json.dumps({"api_equivalent_inr": 30.0}))
    assert credits.main([str(j)]) == 0
    out = capsys.readouterr().out
    assert "38 credits" in out and "TOTAL 38 credits, Rs 30.0" in out

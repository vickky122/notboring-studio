"""Turn a changelog into films, one after another (standalone; the live server never imports this).

    python -m studio.batch CHANGELOG.md                       # one film per bullet, Draft tier
    python -m studio.batch CHANGELOG.md --style "Explain it like a chai-stall owner" --limit 3
    python -m studio.batch CHANGELOG.md --dry-run             # only print the prompts

Needs the server running (scripts/serve.py). Posts to POST /films, waits for each film's
terminal.json in --jobs, and retries while the server answers 409 (one film at a time).
Prints one line per film and a total (seconds, API-equivalent INR). Draft tier only; no paid calls.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.*\S)\s*$")
DEFAULT_STYLE = "Explain it simply, like a shopkeeper talking to a customer."


def bullets(text: str) -> list[str]:
    """Bullet or numbered lines, with markdown emphasis and links reduced to plain words."""
    out = []
    for line in text.splitlines():
        m = BULLET.match(line)
        if not m:
            continue
        t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", m.group(1))
        t = re.sub(r"[`*_]", "", t).strip().rstrip(".")
        if len(t) >= 8:
            out.append(t)
    return out


def prompt_for(note: str, style: str) -> str:
    return f"Release note: {note}. {style}"[:2000]


def post_film(server: str, prompt: str) -> str:
    while True:
        req = urllib.request.Request(f"{server}/films", data=json.dumps({"prompt": prompt, "tier": "draft"}).encode(),
                                     headers={"content-type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=30))["id"]
        except urllib.error.HTTPError as e:
            if e.code != 409:
                raise
            time.sleep(10)          # a film is running: one at a time


def wait_done(jobs: Path, film_id: str, timeout: int = 900) -> dict:
    term = jobs / film_id / "terminal.json"
    end = time.time() + timeout
    while not term.exists():
        if time.time() > end:
            raise TimeoutError(f"film {film_id} did not finish in {timeout} s")
        time.sleep(5)
    t = json.loads(term.read_text())
    cost = json.loads((jobs / film_id / "cost.json").read_text()) if (jobs / film_id / "cost.json").exists() else {}
    return {"id": film_id, "status": t.get("status"), "title": (t.get("data") or {}).get("title"),
            "film_seconds": (t.get("data") or {}).get("film_seconds"), "inr": cost.get("api_equivalent_inr", 0.0)}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.batch", description=__doc__.split("\n\n")[0])
    ap.add_argument("changelog", type=Path)
    ap.add_argument("--style", default=DEFAULT_STYLE)
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--server", default="http://localhost:8000")
    ap.add_argument("--jobs", type=Path, default=Path("jobs"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    notes = bullets(a.changelog.read_text())[: a.limit]
    if not notes:
        print("batch: no bullet lines found", file=sys.stderr)
        return 2
    if a.dry_run:
        for n in notes:
            print(prompt_for(n, a.style))
        return 0
    t0, rows = time.time(), []
    for n in notes:
        row = wait_done(a.jobs, post_film(a.server, prompt_for(n, a.style)))
        rows.append(row)
        print(f"{row['id']} {row['status']} {row['film_seconds']} s  Rs {row['inr']}  {row['title']}", flush=True)
    print(f"TOTAL {len(rows)} films, {round(time.time() - t0)} s, Rs {round(sum(r['inr'] for r in rows), 1)} API-equivalent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

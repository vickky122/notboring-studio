"""Credit estimate for finished films: 1 credit = 1 second of finished film (roadmap, not billing).

    python -m studio.credits jobs/<id> [jobs/<id> ...]

Reads each film's terminal.json and cost.json and prints seconds (credits), API-equivalent INR and
INR per credit. Read-only; nothing is charged or stored. Pricing is a placeholder: see docs/PRICING.md.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def film_credits(job: Path) -> dict:
    t = json.loads((job / "terminal.json").read_text())
    c = json.loads((job / "cost.json").read_text())
    secs = float((t.get("data") or {}).get("film_seconds") or 0)
    inr = float(c.get("api_equivalent_inr") or 0)
    return {"job": job.name, "credits": round(secs), "inr": inr, "inr_per_credit": round(inr / secs, 2) if secs else None}


def main(argv: list[str] | None = None) -> int:
    jobs = [Path(a) for a in (argv if argv is not None else sys.argv[1:])]
    if not jobs:
        print(__doc__, file=sys.stderr)
        return 2
    rows = [film_credits(j) for j in jobs]
    for r in rows:
        print(f"{r['job']}: {r['credits']} credits, Rs {r['inr']}, Rs {r['inr_per_credit']} per credit")
    print(f"TOTAL {sum(r['credits'] for r in rows)} credits, Rs {round(sum(r['inr'] for r in rows), 1)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

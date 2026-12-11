"""Load and validate studio/tiers.json. main.py calls load_tiers() once at startup."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

TIERS_PATH = Path(__file__).resolve().parent.parent / "tiers.json"
REQUIRED = ("voice", "engines", "resolution", "fps", "cap_inr", "min_score", "needs_approval")


class TiersError(ValueError):
    pass


def tiers_path() -> Path:
    return Path(os.environ.get("AUTEUR_TIERS") or TIERS_PATH)


def load_tiers(path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Parse and check tiers.json. Raises TiersError naming the bad tier/key."""
    p = path or tiers_path()
    try:
        tiers = json.loads(Path(p).read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise TiersError(f"{p}: {exc}") from exc
    if not isinstance(tiers, dict) or not tiers:
        raise TiersError(f"{p}: expected a non-empty object of tiers")
    for name, t in tiers.items():
        if not isinstance(t, dict):
            raise TiersError(f"{p}: tier {name!r} is not an object")
        missing = [k for k in REQUIRED if k not in t]
        if missing:
            raise TiersError(f"{p}: tier {name!r} missing {missing}")
        cap = t["cap_inr"]
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or cap < 0:
            raise TiersError(f"{p}: tier {name!r} cap_inr must be a number >= 0, got {cap!r}")
    return tiers


def tier_cap_inr(tier: str, tiers: dict[str, dict[str, Any]] | None = None) -> float:
    tiers = tiers if tiers is not None else load_tiers()
    if tier not in tiers:
        raise TiersError(f"unknown tier {tier!r}; expected one of {list(tiers)}")
    return float(tiers[tier]["cap_inr"])

"""Spend ledger and guard, in INR.

Ledger: <cache_dir>/spend.json = {"total_inr": float, "entries": [{ts, provider, inr, film_id}]}.
Every write holds a process-wide lock and goes temp file + os.replace, so calls
from worker threads never interleave or leave a torn file.

Guard: check(tier_cap, budget, add_inr, film_id) raises BudgetExceeded when
  all-time total + add_inr > budget   (budget default $BUDGET_INR, default 500), or
  film's spend  + add_inr > tier_cap  (film's spend = all-time total if film_id is None).
Spending exactly up to a limit is allowed; passing it is not. Draft (cap 0) refuses
any paid call. Paid providers call charge() (check + record under one lock).
USD prices convert with usd_to_inr() using $USD_INR (default 84).
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from studio.providers.cache import cache_dir

_lock = threading.RLock()


class BudgetExceeded(RuntimeError):
    pass


def spend_path() -> Path:
    return cache_dir() / "spend.json"


def budget_inr() -> float:
    return float(os.environ.get("BUDGET_INR") or 500)


def usd_inr() -> float:
    return float(os.environ.get("USD_INR") or 84)


def usd_to_inr(usd: float) -> float:
    return round(usd * usd_inr(), 2)


def load() -> dict[str, Any]:
    with _lock:
        p = spend_path()
        if not p.is_file():
            return {"total_inr": 0.0, "entries": []}
        return json.loads(p.read_text())


def _write(ledger: dict[str, Any]) -> None:
    p = spend_path()
    tmp = p.with_name(f".spend.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(json.dumps(ledger, indent=1))
        os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)


def total(film_id: str | None = None) -> float:
    ledger = load()
    if film_id is None:
        return float(ledger["total_inr"])
    return round(sum(e["inr"] for e in ledger["entries"] if e.get("film_id") == film_id), 2)


def record(provider: str, inr: float, film_id: str | None = None) -> float:
    """Append one charge; returns the new all-time total."""
    if inr < 0:
        raise ValueError("inr must be >= 0")
    with _lock:
        ledger = load()
        ledger["entries"].append({"ts": time.time(), "provider": provider,
                                  "inr": round(float(inr), 2), "film_id": film_id})
        ledger["total_inr"] = round(float(ledger["total_inr"]) + float(inr), 2)
        _write(ledger)
        return ledger["total_inr"]


def check(tier_cap: float, budget: float | None = None, add_inr: float = 0.0,
          film_id: str | None = None) -> None:
    budget = budget_inr() if budget is None else float(budget)
    with _lock:
        all_time = total()
        film = total(film_id) if film_id is not None else all_time
    if all_time + add_inr > budget + 1e-9:
        raise BudgetExceeded(f"budget: spent {all_time:.2f} + {add_inr:.2f} INR > BUDGET_INR {budget:.2f}")
    if film + add_inr > float(tier_cap) + 1e-9:
        raise BudgetExceeded(f"tier cap: film spent {film:.2f} + {add_inr:.2f} INR > cap_inr {float(tier_cap):.2f}")


def charge(provider: str, inr: float, tier_cap: float, film_id: str | None = None,
           budget: float | None = None) -> float:
    """check() then record() under one lock, so two threads cannot both pass the guard."""
    with _lock:
        check(tier_cap, budget, inr, film_id)
        return record(provider, inr, film_id)

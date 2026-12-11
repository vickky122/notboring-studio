"""SQLite store for films. One table, no migrations.

Path: $AUTEUR_DB, else <repo>/studio.db (gitignored).
Every call opens one connection and closes it (contextlib.closing); the inner
`with conn` commits or rolls back. sqlite3's own context manager never closes.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import closing, contextmanager
import time
from pathlib import Path
from typing import Any, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent

SCHEMA = """
CREATE TABLE IF NOT EXISTS films (
    id       TEXT PRIMARY KEY,
    prompt   TEXT NOT NULL,
    tier     TEXT NOT NULL,
    status   TEXT NOT NULL,
    cost_inr REAL NOT NULL DEFAULT 0,
    started  REAL,
    finished REAL
)
"""

FIELDS = ("id", "prompt", "tier", "status", "cost_inr", "started", "finished")


def db_path() -> Path:
    return Path(os.environ.get("AUTEUR_DB") or REPO_ROOT / "studio.db")


def connect(path: Path | None = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or db_path())
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def session(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """One transaction on a fresh connection, closed afterwards."""
    with closing(connect(path)) as conn, conn:
        yield conn


def init_db(path: Path | None = None) -> None:
    with session(path) as conn:
        conn.execute(SCHEMA)


def create_film(film_id: str, prompt: str, tier: str, path: Path | None = None) -> dict[str, Any]:
    with session(path) as conn:
        conn.execute(
            "INSERT INTO films (id, prompt, tier, status, cost_inr, started) VALUES (?, ?, ?, 'queued', 0, ?)",
            (film_id, prompt, tier, time.time()),
        )
    return get_film(film_id, path)  # type: ignore[return-value]


def get_film(film_id: str, path: Path | None = None) -> dict[str, Any] | None:
    with session(path) as conn:
        row = conn.execute("SELECT * FROM films WHERE id = ?", (film_id,)).fetchone()
    return dict(row) if row else None


def update_film(film_id: str, path: Path | None = None, **fields: Any) -> None:
    bad = set(fields) - set(FIELDS[1:])
    if bad:
        raise ValueError(f"unknown film fields: {sorted(bad)}")
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with session(path) as conn:
        conn.execute(f"UPDATE films SET {cols} WHERE id = ?", (*fields.values(), film_id))


def fail_orphans(path: Path | None = None) -> int:
    """At startup: films left `queued`/`running` by a dead process become `failed`."""
    with session(path) as conn:
        cur = conn.execute(
            "UPDATE films SET status = 'failed', finished = ? WHERE status IN ('queued', 'running')",
            (time.time(),),
        )
        return cur.rowcount

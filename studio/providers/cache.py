"""Input-hash cache for provider outputs.

Directory: $AUTEUR_CACHE_DIR, else <repo>/jobs/_cache.
Key: sha256 of canonical JSON {ns, fn, inputs}, where ns is the provider's
cache_namespace() (name + model/params), fn the method name, and inputs every
bound argument (defaults applied). A pathlib.Path argument that is an existing
file is keyed by its sha256 content, not its name, so an edited ref image misses
(plain strings are always keyed as text).
File: <cache_dir>/<key[:2]>/<key><ext>. Writes go to a temp file + os.replace,
so a reader never sees half a file. One lock per key: two threads asking for
the same output make one provider call (and pay once).
Numbers are normalised before hashing (3 == 3.0), bools are kept apart (True != 1).
Scratch: on a miss the wrapper opens a fresh temp dir; the provider writes its
raw output under scratch_dir() and the wrapper deletes the dir after copying the
result into the cache, so no engine leaves files behind.
"""
from __future__ import annotations

import contextlib
import contextvars
import functools
import hashlib
import inspect
import json
import os
import shutil
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_scratch: contextvars.ContextVar[Path | None] = contextvars.ContextVar("provider_scratch", default=None)


def cache_dir() -> Path:
    d = Path(os.environ.get("AUTEUR_CACHE_DIR") or REPO_ROOT / "jobs" / "_cache")
    d.mkdir(parents=True, exist_ok=True)
    return d


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _norm(v: Any) -> Any:
    if isinstance(v, Path):
        return {"file_sha256": file_sha256(v)} if v.is_file() else {"path": str(v)}
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, (int, float)):  # bool handled above: True stays distinct from 1
        f = float(v)
        return int(f) if f.is_integer() else f
    raise TypeError(f"cannot cache-key a {type(v).__name__}")


def cache_key(ns: str, fn: str, inputs: dict[str, Any]) -> str:
    blob = json.dumps({"ns": ns, "fn": fn, "inputs": _norm(inputs)},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def cache_path(key: str, ext: str) -> Path:
    return cache_dir() / key[:2] / f"{key}{ext}"


def _key_lock(key: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(key, threading.Lock())


def lock_wait_s(default: float = 5.0) -> float:
    """CACHE_LOCK_WAIT_S: how long a caller waits for another thread making the same call (T-043)."""
    try:
        return max(0.0, float(os.environ.get("CACHE_LOCK_WAIT_S", default)))
    except ValueError:
        return default


@contextlib.contextmanager
def key_lock(key: str, wait_s: float | None = None) -> Iterator[bool]:
    """Timed per-key lock. Yields True when held (released on exit), False after wait_s: the caller then
    skips the cache and makes its own call. A cancelled film's orphaned thread can hold a key for up to
    LLM_TIMEOUT_S; a restart of the same prompt must not wait that long (T-043)."""
    lock = _key_lock(key)
    got = lock.acquire(timeout=lock_wait_s() if wait_s is None else wait_s)
    try:
        yield got
    finally:
        if got:
            lock.release()


def scratch_dir() -> Path:
    """Temp dir for a provider's raw output. Inside a @cached call it is removed
    after the result is stored; outside one (e.g. .uncached) the caller owns it."""
    d = _scratch.get()
    if d is None:
        d = Path(tempfile.mkdtemp(prefix="nocap-provider-"))
    return d


def store(src: Path, dest: Path) -> Path:
    """Copy src into the cache atomically."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


def cached(ext: str) -> Callable:
    """Decorate a provider method that returns the path of a file it produced.

    The wrapped method returns the cached copy's path. A hit makes no call
    (and so records no spend). The provider must define cache_namespace().
    """
    def deco(fn: Callable) -> Callable:
        sig = inspect.signature(fn)

        @functools.wraps(fn)
        def wrapper(self, *args: Any, **kwargs: Any) -> Path:
            bound = sig.bind(self, *args, **kwargs)
            bound.apply_defaults()
            inputs = {k: v for k, v in bound.arguments.items() if k != "self"}
            key = cache_key(self.cache_namespace(), fn.__name__, inputs)
            dest = cache_path(key, ext)
            if dest.is_file():
                return dest
            with _key_lock(key):
                if dest.is_file():
                    return dest
                with tempfile.TemporaryDirectory(prefix="nocap-provider-") as tmp:
                    token = _scratch.set(Path(tmp))
                    try:
                        out = Path(fn(self, *args, **kwargs))
                        return store(out, dest)
                    finally:
                        _scratch.reset(token)

        wrapper.uncached = fn  # type: ignore[attr-defined]
        return wrapper
    return deco

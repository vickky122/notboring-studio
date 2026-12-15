"""Shared plumbing for every asset source: HTTPS-only fetches with a generic User-Agent, checked downloads that
can never write outside kits/_assets/, and the credit manifest (kits/_assets/MANIFEST.json, committed; the
files themselves are git-ignored). Everything a server returns (URLs, names, paths) is treated as untrusted."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

UA = "notboring-studio-asset-fetcher/0.1"
ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "kits" / "_assets"
MANIFEST = ASSETS / "MANIFEST.json"
MAX_BYTES = 300 * 1024 * 1024            # one file; a 1k model is ~1 MB, a 1080p clip ~20 MB
SECRET_HEADERS = {"authorization", "x-auth-token"}
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")


class _NoKeyOnRedirect(urllib.request.HTTPRedirectHandler):
    """Follow redirects, but only to https, and drop API-key headers when the host changes."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is None:
            return None
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise IOError(f"refusing non-https redirect to {newurl}")
        if urllib.parse.urlsplit(newurl).hostname != urllib.parse.urlsplit(req.full_url).hostname:
            for h in list(new.headers):
                if h.lower() in SECRET_HEADERS:
                    del new.headers[h]
        return new


_OPENER = urllib.request.build_opener(_NoKeyOnRedirect)


def safe_id(x: str, what: str = "id") -> str:
    """Asset ids and resolutions go into file paths: letters, digits, _ . - only."""
    x = str(x)
    if not _ID.fullmatch(x) or x in {".", ".."} or ".." in x:
        raise ValueError(f"unsafe {what}: {x!r}")
    return x


def q(x: str) -> str:
    return urllib.parse.quote(str(x), safe="")


def inside(base: Path, rel: str) -> Path:
    """base/rel, refusing absolute paths and anything that resolves outside base."""
    if not rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel):
        raise IOError(f"unsafe path from server: {rel!r}")
    p = (base / rel).resolve()
    if not p.is_relative_to(base.resolve()):
        raise IOError(f"unsafe path from server: {rel!r}")
    return p


def get(url: str, headers: dict | None = None) -> bytes:
    if urllib.parse.urlsplit(url).scheme != "https":
        raise IOError(f"refusing non-https URL: {url[:80]}")
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with _OPENER.open(req, timeout=120) as r:
        data = r.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise IOError(f"response over {MAX_BYTES // 2**20} MB: {url[:80]}")
    return data


def get_json(url: str, headers: dict | None = None) -> dict:
    return json.loads(get(url, headers))


def env_key(name: str, signup: str) -> str:
    """API key from the process environment only (this code never reads .env itself)."""
    k = os.environ.get(name, "").strip()
    if not k:
        raise RuntimeError(f"{name} is not set. Get a free key at {signup} and export it in your shell.")
    return k


_MAGIC = {".zip": [b"PK\x03\x04"], ".glb": [b"glTF"], ".mp4": [b"ftyp"], ".jpg": [b"\xff\xd8\xff"],
          ".png": [b"\x89PNG"], ".hdr": [b"#?"]}


def looks_valid(p: Path, data: bytes | None = None) -> bool:
    """Cheap content check so an HTML error page saved under a .zip/.mp4 name is never cached as good."""
    data = data if data is not None else p.read_bytes()[:16]
    if not data:
        return False
    sigs = _MAGIC.get(p.suffix.lower())
    if not sigs:
        return True
    head = data[:16]
    return any(s in head[:12] if s == b"ftyp" else head.startswith(s) for s in sigs)


def download(url: str, dest: Path, md5: str | None = None, headers: dict | None = None) -> Path:
    """Fetch url to dest atomically. Reuses dest only if it passes the md5 (or, without one, the content check)."""
    if dest.exists():
        good = hashlib.md5(dest.read_bytes()).hexdigest() == md5 if md5 else looks_valid(dest)
        if good:
            return dest
        dest.unlink()
    data = get(url, headers)
    if md5 and hashlib.md5(data).hexdigest() != md5:
        raise IOError(f"md5 mismatch for {url[:80]}")
    if not looks_valid(dest, data):
        raise IOError(f"downloaded file is empty or not a {dest.suffix} file: {url[:80]}")
    _atomic_write(dest, data)
    return dest


def _atomic_write(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix="." + dest.name, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def safe_unzip(zpath: Path, outdir: Path, exts: tuple[str, ...]) -> list[Path]:
    """Extract only allowed file types, flattened into outdir (zip folders dropped, so nothing can escape)."""
    out, total = [], 0
    with zipfile.ZipFile(zpath) as z:
        for info in z.infolist():
            name = Path(info.filename.replace("\\", "/")).name
            if info.is_dir() or not name or name.startswith(".") or not name.lower().endswith(exts):
                continue
            total += info.file_size
            if total > MAX_BYTES:
                raise IOError(f"{zpath.name}: unpacks to over {MAX_BYTES // 2**20} MB")
            dest = outdir / name
            _atomic_write(dest, z.read(info))
            if dest not in out:
                out.append(dest)
    return out


def record(key: str, **entry) -> None:
    """key = '<source>/<id>'. entry: kind, name, authors, licence, source (page URL), credit, files."""
    if not entry.get("files"):
        raise IOError(f"{key}: nothing was downloaded")
    try:
        m = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    except json.JSONDecodeError as e:
        raise IOError(f"{MANIFEST} is corrupt; fix it from git before fetching more ({e})") from e
    m.setdefault("_note", "Every third-party asset the kits use, with licence and credit. Committed; files are git-ignored.")
    m.setdefault("assets", {})
    entry.setdefault("fetched", dt.date.today().isoformat())
    m["assets"][key] = entry
    _atomic_write(MANIFEST, (json.dumps(m, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode())


def rel(p: Path) -> str:
    return str(p.resolve().relative_to(ASSETS.resolve()))


def clean(s) -> str:
    """Server text for the terminal: no control characters (no escape sequences)."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f]", "", str(s if s is not None else ""))

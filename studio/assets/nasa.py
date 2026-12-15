"""NASA 3D Resources (science.nasa.gov/3d-resources): spacecraft, landers, satellites, rovers, planets as GLB.
No key. NASA media is generally not under copyright in the US; the guidelines ask that it never implies NASA
endorsement and that the NASA logo / insignia are not used. Credit: "3D model: NASA".
Search uses the site's WordPress search and keeps only 3d-resources pages; fetch reads the model page and
downloads its GLB files (only from assets.science.nasa.gov)."""
from __future__ import annotations

import html
import re
import urllib.parse

from . import common as C

SITE = "https://science.nasa.gov"
SEARCH = SITE + "/wp-json/wp/v2/search"
ASSET_HOST = "assets.science.nasa.gov"
LICENCE = "NASA media (no US copyright; no endorsement, no NASA logo)"
_SLUG = re.compile(r"^https://science\.nasa\.gov/3d-resources/([a-z0-9-]+)/?$")
_GLB = re.compile(r"https://assets\.science\.nasa\.gov/[^\"'\s<>]+?\.glb", re.I)
MAX_FILES = 4


def search(kind: str = "models", query: str = "", limit: int = 10) -> list[dict]:
    if kind != "models":
        raise ValueError("NASA 3D Resources has models only")
    data = C.get_json(SEARCH + "?" + urllib.parse.urlencode({"search": query, "per_page": 100}))
    out = []
    for r in data if isinstance(data, list) else []:
        m = _SLUG.match(str(r.get("url", "")))
        if m and m.group(1) not in {x["id"] for x in out}:
            out.append({"source": "nasa", "kind": "models", "id": m.group(1),
                        "name": html.unescape(str(r.get("title", m.group(1)))), "info": "NASA 3D Resources", "licence": LICENCE})
    return out[:limit]


def glb_links(page: str) -> list[str]:
    """GLB download links on a model page, in page order, only from NASA's asset host."""
    out = []
    for u in _GLB.findall(page):
        u = html.unescape(u)
        if urllib.parse.urlsplit(u).hostname == ASSET_HOST and u not in out:
            out.append(u)
    return out


def _file_id(url: str) -> str:
    name = urllib.parse.unquote(url.rsplit("/", 1)[-1])
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", name[:-4]).strip("_.") or "model"
    return C.safe_id(stem[:100] + ".glb", "file name")


def fetch(kind: str, slug: str, res: str = "") -> list:
    if kind != "models":
        raise ValueError("NASA 3D Resources has models only")
    slug = C.safe_id(slug)
    page_url = f"{SITE}/3d-resources/{C.q(slug)}/"
    page = C.get(page_url).decode("utf-8", "replace")
    links = glb_links(page)
    if not links:
        raise LookupError(f"nasa {slug}: no GLB download on {page_url}")
    base = C.ASSETS / "nasa" / slug
    got = [C.download(u, base / _file_id(u)) for u in links[:MAX_FILES]]
    title = re.search(r"<title>([^<|]+)", page)
    C.record(f"nasa/{slug}", kind="models", name=html.unescape(title.group(1).strip()) if title else slug,
             authors=["NASA"], licence=LICENCE, source=page_url, credit="3D model: NASA", files=[C.rel(p) for p in got])
    return got

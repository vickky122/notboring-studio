"""Free stock video B-roll for real-footage shots: Pexels (PEXELS_API_KEY) and Pixabay (PIXABAY_API_KEY).
Both licences allow free commercial use without attribution in the video, but the Pexels API terms ask apps
to credit Pexels, so every clip is still logged with its creator in MANIFEST.json. Portrait (9:16) first.
Never use a clip that shows a recognisable real person as if they were in our story; the Critic still checks."""
from __future__ import annotations

import urllib.parse

from . import common as C

PEXELS = "https://api.pexels.com/videos"
PIXABAY = "https://pixabay.com/api/videos/"


def _pexels_hdr() -> dict:
    return {"Authorization": C.env_key("PEXELS_API_KEY", "https://www.pexels.com/api/")}


def _pixabay_key() -> str:
    return C.env_key("PIXABAY_API_KEY", "https://pixabay.com/api/docs/")


def _best_pexels_file(v: dict, max_h: int = 1920) -> dict | None:
    files = [f for f in v.get("video_files") or [] if f.get("file_type") == "video/mp4" and f.get("link")
             and 0 < (f.get("height") or 0) <= max_h]
    return max(files, key=lambda f: ((f.get("height") or 0) > (f.get("width") or 0), f.get("height") or 0), default=None)


def search(source: str, query: str, limit: int = 15, portrait: bool = True) -> list[dict]:
    if source == "pexels":
        p = {"query": query, "per_page": limit, **({"orientation": "portrait"} if portrait else {})}
        data = C.get_json(f"{PEXELS}/search?" + urllib.parse.urlencode(p), _pexels_hdr())
        return [{"source": "pexels", "kind": "video", "id": str(v["id"]), "name": v.get("url", "").rstrip("/").split("/")[-1],
                 "info": f"{v.get('width')}x{v.get('height')} {v.get('duration')}s by {(v.get('user') or {}).get('name')}",
                 "licence": "Pexels License"} for v in data.get("videos") or [] if v.get("id") is not None]
    if source == "pixabay":
        p = {"key": _pixabay_key(), "q": query, "per_page": max(3, min(limit, 200)), "safesearch": "true"}
        data = C.get_json(PIXABAY + "?" + urllib.parse.urlencode(p))
        out = []
        for h in data.get("hits") or []:
            big = (h.get("videos") or {}).get("large") or {}
            if portrait and big and (big.get("height") or 0) < (big.get("width") or 1):
                continue
            out.append({"source": "pixabay", "kind": "video", "id": str(h["id"]), "name": h.get("tags", ""),
                        "info": f"{big.get('width')}x{big.get('height')} {h.get('duration')}s by {h.get('user')}",
                        "licence": "Pixabay Content License"})
        return out[:limit]
    raise ValueError("source must be pexels or pixabay")


def fetch(source: str, vid: str) -> list:
    vid = C.safe_id(vid)
    base = C.ASSETS / source / vid
    if source == "pexels":
        v = C.get_json(f"{PEXELS}/videos/{C.q(vid)}", _pexels_hdr())
        user = (v.get("user") or {}).get("name") or "unknown"
        f = _best_pexels_file(v)
        if not f:
            raise LookupError(f"pexels {vid}: no mp4 file")
        dest = C.download(f["link"], base / f"{vid}.mp4")
        C.record(f"pexels/{vid}", kind="video", name=v.get("url", vid), authors=[user],
                 licence="Pexels License", source=v.get("url", ""), credit=f"Video by {user} on Pexels",
                 files=[C.rel(dest)])
        return [dest]
    if source == "pixabay":
        data = C.get_json(PIXABAY + "?" + urllib.parse.urlencode({"key": _pixabay_key(), "id": vid}))
        hits = data.get("hits", [])
        if not hits:
            raise LookupError(f"pixabay {vid}: not found")
        h = hits[0]
        if str(h.get("id")) != vid:
            raise LookupError(f"pixabay returned {h.get('id')!r} for {vid!r}")
        vids = h.get("videos") or {}
        f = next((vids[k] for k in ("large", "medium", "small") if (vids.get(k) or {}).get("url")), None)
        if not f:
            raise LookupError(f"pixabay {vid}: no video url")
        dest = C.download(f["url"], base / f"{vid}.mp4")
        C.record(f"pixabay/{vid}", kind="video", name=h.get("tags", vid), authors=[h.get("user", "")],
                 licence="Pixabay Content License", source=h.get("pageURL", ""), credit=f"Video by {h.get('user')} on Pixabay",
                 files=[C.rel(dest)])
        return [dest]
    raise ValueError("source must be pexels or pixabay")

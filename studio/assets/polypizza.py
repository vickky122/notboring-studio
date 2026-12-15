"""Poly Pizza: low-poly GLB models (stylised props, people, vehicles). Needs a free key: POLYPIZZA_API_KEY.
API v1.1 (https://api.poly.pizza/v1.1, header x-auth-token). The request shape is taken from a third-party
client (github.com/MatthewHallCom/Poly-Pizza-MCP) because the official docs page was down; field names are read
both ways (title/Title) until a live key confirms them.
Only CC0 and CC-BY models are allowed (the channel is monetisable: no NC, and no ND). CC-BY needs the credit
line from MANIFEST.json in the caption or description."""
from __future__ import annotations

import urllib.parse

from . import common as C

API = "https://api.poly.pizza/v1.1"
ALLOWED = {"CC0", "CC0 1.0", "CC-BY", "CC-BY 3.0", "CC-BY 4.0"}


def _f(d: dict, name: str, default=None):
    return d.get(name, d.get(name[:1].upper() + name[1:], default))


def _hdr() -> dict:
    return {"x-auth-token": C.env_key("POLYPIZZA_API_KEY", "https://poly.pizza/settings/api")}


def _ok(lic: str | None) -> bool:
    return (lic or "").strip().upper().replace("CC BY", "CC-BY") in {a.upper() for a in ALLOWED}


def search(kind: str, query: str = "", limit: int = 20) -> list[dict]:
    if kind != "models":
        raise ValueError("Poly Pizza only has models")
    q = C.q(query or "chair")
    data = C.get_json(f"{API}/search/{q}?" + urllib.parse.urlencode({"limit": min(limit * 2, 32)}), _hdr())
    out = []
    for m in _f(data, "results", []):
        lic = _f(m, "license") or _f(m, "licence")
        mid = _f(m, "id") or _f(m, "ID")
        if _ok(lic) and mid:
            out.append({"source": "polypizza", "kind": "models", "id": str(mid),
                        "name": _f(m, "title") or "", "info": f"tris={_f(m, 'triCount')} {lic}", "licence": lic})
    return out[:limit]


def fetch(kind: str, mid: str, res: str = "") -> list:
    if kind != "models":
        raise ValueError("Poly Pizza only has models")
    mid = C.safe_id(mid)
    m = C.get_json(f"{API}/model/{C.q(mid)}", _hdr())
    lic = _f(m, "license") or _f(m, "licence")
    if not _ok(lic):
        raise PermissionError(f"{mid} is {lic}: only CC0 / CC-BY are allowed")
    url = _f(m, "download")
    if not url:
        raise LookupError(f"{mid}: no download URL in {sorted(m)}")
    dest = C.download(url, C.ASSETS / "polypizza" / mid / f"{mid}.glb")
    creator = _f(m, "creator") or {}
    C.record(f"polypizza/{mid}", kind="models", name=_f(m, "title", mid),
             authors=[creator.get("name") or creator.get("username") or "unknown"], licence=lic,
             source=f"https://poly.pizza/m/{mid}", credit=_f(m, "attribution") or f"{_f(m, 'title', mid)} via Poly Pizza",
             files=[C.rel(dest)])
    return [dest]

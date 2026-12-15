"""Poly Haven: CC0 realistic 3D models, HDRIs (real-world lighting) and PBR textures. No key needed.
API: https://api.polyhaven.com (docs: github.com/Poly-Haven/Public-API). Credit line: "Powered by Poly Haven".
Models land as glTF folders (kits load them with kits/_template/assets.js loadModel), HDRIs as .hdr (loadHDRI)."""
from __future__ import annotations

import posixpath
import urllib.parse

from . import common as C

API = "https://api.polyhaven.com"
KINDS = {"models", "hdris", "textures"}
LICENCE = "CC0 (Poly Haven)"


def _check(kind: str) -> None:
    if kind not in KINDS:
        raise ValueError(f"Poly Haven kind must be one of {sorted(KINDS)}")


def search(kind: str, query: str = "", cat: str | None = None, limit: int = 20) -> list[dict]:
    """Assets whose id, name, tags or categories contain every word of the query; lightest models first."""
    _check(kind)
    params = {"t": kind, **({"c": cat} if cat else {})}
    data = C.get_json(f"{API}/assets?" + urllib.parse.urlencode(params))
    words = query.lower().split()
    out = []
    for aid, a in data.items():
        hay = " ".join([aid, a.get("name", ""), *a.get("tags", []), *a.get("categories", [])]).lower()
        if all(w in hay for w in words):
            out.append({"source": "polyhaven", "kind": kind, "id": aid, "name": a.get("name", aid),
                        "info": f"polys={a.get('polycount')} " + ",".join(a.get("categories", [])[:3]),
                        "licence": LICENCE, "_sort": a.get("polycount") or 0})
    out.sort(key=lambda x: x.pop("_sort"))
    return out[:limit]


def fetch(kind: str, aid: str, res: str = "1k") -> list:
    _check(kind)
    aid, res = C.safe_id(aid), C.safe_id(res, "res")
    info = C.get_json(f"{API}/info/{C.q(aid)}")
    files = C.get_json(f"{API}/files/{C.q(aid)}")
    base = C.ASSETS / "polyhaven" / aid
    got = []
    if kind == "hdris":
        f = files["hdri"][res]["hdr"]
        got.append(C.download(f["url"], base / f"{aid}_{res}.hdr", f.get("md5")))
    elif kind == "models":
        g = files["gltf"][res]["gltf"]
        # .bin + textures at the paths the .gltf references; every path is checked before anything is written
        includes = [(C.inside(base, relpath), f) for relpath, f in g.get("include", {}).items()]
        got.append(C.download(g["url"], base / f"{aid}_{res}.gltf", g.get("md5")))
        for dest, f in includes:
            got.append(C.download(f["url"], dest, f.get("md5")))
    else:
        for m in ("Diffuse", "nor_gl", "Rough", "arm", "AO"):
            if m in files and res in files[m]:
                f = files[m][res].get("jpg") or files[m][res].get("png")
                if not f:
                    continue
                ext = posixpath.splitext(f["url"].split("?")[0])[1].lower() or ".jpg"
                got.append(C.download(f["url"], base / f"{aid}_{m}_{res}{ext}", f.get("md5")))
    C.record(f"polyhaven/{aid}", kind=kind, name=info.get("name", aid), authors=sorted(info.get("authors", {})),
             licence=LICENCE, source=f"https://polyhaven.com/a/{aid}", credit="Powered by Poly Haven",
             files=[C.rel(p) for p in got])
    return got

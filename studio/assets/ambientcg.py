"""ambientCG: CC0 PBR materials (floors, walls, fabric, metal) and HDRIs. No key needed.
API: https://ambientcg.com/api/v2/full_json. Materials come as a zip; only the image maps are extracted."""
from __future__ import annotations

import pathlib
import urllib.parse

from . import common as C

API = "https://ambientcg.com/api/v2/full_json"
TYPES = {"textures": "Material", "hdris": "HDRI"}
LICENCE = "CC0 (ambientCG)"


def search(kind: str, query: str = "", limit: int = 20) -> list[dict]:
    if kind not in TYPES:
        raise ValueError(f"ambientCG kind must be one of {sorted(TYPES)}")
    q = urllib.parse.urlencode({"q": query, "type": TYPES[kind], "limit": limit, "sort": "Popular", "include": "tagData"})
    data = C.get_json(f"{API}?{q}")
    return [{"source": "ambientcg", "kind": kind, "id": a["assetId"], "name": a.get("displayName", a["assetId"]),
             "info": a.get("displayCategory", ""), "licence": LICENCE} for a in data.get("foundAssets", [])]


def fetch(kind: str, aid: str, res: str = "1k") -> list:
    if kind not in TYPES:
        raise ValueError(f"ambientCG kind must be one of {sorted(TYPES)}")
    aid, res = C.safe_id(aid), C.safe_id(res, "res")
    q = urllib.parse.urlencode({"id": aid, "include": "downloadData"})
    found = C.get_json(f"{API}?{q}").get("foundAssets", [])
    if not found:
        raise LookupError(f"ambientCG has no asset {aid}")
    a = found[0]
    if a.get("assetId") != aid:
        raise LookupError(f"ambientCG returned {a.get('assetId')!r} for {aid!r}")
    want = f"{res.upper()}-{'JPG' if kind == 'textures' else 'HDR'}"
    downloads = [d for folder in a["downloadFolders"].values()
                 for cat in folder["downloadFiletypeCategories"].values() for d in cat["downloads"]]
    pick = next((d for d in downloads if d.get("attribute") == want), None)
    if not pick:
        raise LookupError(f"{aid}: no {want} download (have {[d.get('attribute') for d in downloads]})")
    base = C.ASSETS / "ambientcg" / aid
    name = C.safe_id(pathlib.PurePosixPath(str(pick.get("fileName", ""))).name, "file name")
    path = C.download(pick["downloadLink"], base / name)
    if path.suffix.lower() == ".zip":
        got = C.safe_unzip(path, base, (".jpg", ".png", ".hdr", ".exr"))
        path.unlink()
    else:
        got = [path]
    C.record(f"ambientcg/{aid}", kind=kind, name=a.get("displayName", aid), authors=["ambientCG"], licence=LICENCE,
             source=f"https://ambientcg.com/view?id={aid}", credit="ambientCG.com (CC0)", files=[C.rel(p) for p in got])
    return got

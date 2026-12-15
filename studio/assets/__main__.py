"""One CLI for every asset source.

  python -m studio.assets sources
  python -m studio.assets search "office chair"                 # all keyless 3D sources (Poly Haven, ambientCG)
  python -m studio.assets search "night street" --kind hdris
  python -m studio.assets search "rain window" --kind video     # Pexels + Pixabay (need keys)
  python -m studio.assets fetch polyhaven models sofa_02 --res 1k
  python -m studio.assets fetch ambientcg textures WoodFloor051
  python -m studio.assets fetch pexels video 857251
  python -m studio.assets credits                                # credit lines for a caption/README
"""
from __future__ import annotations

import argparse
import json
import sys

from . import ambientcg, common as C, polyhaven, polypizza, stockvideo

SOURCES = {
    "polyhaven": ("models, hdris, textures", "CC0", "no key"),
    "ambientcg": ("textures, hdris", "CC0", "no key"),
    "polypizza": ("models (low-poly)", "CC0 / CC-BY only", "POLYPIZZA_API_KEY"),
    "pexels": ("video", "Pexels License", "PEXELS_API_KEY"),
    "pixabay": ("video", "Pixabay Content License", "PIXABAY_API_KEY"),
}


def search_all(query: str, kind: str = "models", limit: int = 10) -> tuple[list[dict], list[str]]:
    """Search every source that offers this kind; a source that fails (no key, offline) is skipped and reported."""
    calls = []
    if kind in polyhaven.KINDS:
        calls.append(("polyhaven", lambda: polyhaven.search(kind, query, limit=limit)))
    if kind in ambientcg.TYPES:
        calls.append(("ambientcg", lambda: ambientcg.search(kind, query, limit=limit)))
    if kind == "models":
        calls.append(("polypizza", lambda: polypizza.search(kind, query, limit=limit)))
    if kind == "video":
        calls += [(s, (lambda s=s: stockvideo.search(s, query, limit=limit))) for s in ("pexels", "pixabay")]
    rows, skipped = [], []
    for name, fn in calls:
        try:
            rows += fn()
        except Exception as e:  # noqa: BLE001  (one source down must not stop the others)
            skipped.append(f"{name}: {(str(e).splitlines() or [type(e).__name__])[0][:120]}")
    return rows, skipped


def fetch(source: str, kind: str, aid: str, res: str = "1k") -> list:
    if source == "polyhaven":
        return polyhaven.fetch(kind, aid, res)
    if source == "ambientcg":
        return ambientcg.fetch(kind, aid, res)
    if source == "polypizza":
        return polypizza.fetch(kind, aid)
    if source in ("pexels", "pixabay"):
        return stockvideo.fetch(source, aid)
    raise ValueError(f"unknown source {source}; see: python -m studio.assets sources")


def credits() -> list[str]:
    if not C.MANIFEST.exists():
        return []
    m = json.loads(C.MANIFEST.read_text()).get("assets", {})
    return [f"{v.get('name', k)} ({k.split('/')[0]}, {v.get('licence', '?')}): {v.get('credit', '')}".strip()
            for k, v in sorted(m.items())]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m studio.assets", description="Search and fetch free 3D assets and stock video.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("sources")
    s = sub.add_parser("search"); s.add_argument("query", nargs="+"); s.add_argument("--kind", default="models",
        choices=["models", "hdris", "textures", "video"]); s.add_argument("--limit", type=int, default=10)
    f = sub.add_parser("fetch"); f.add_argument("source", choices=sorted(SOURCES)); f.add_argument("kind"); f.add_argument("id"); f.add_argument("--res", default="1k")
    sub.add_parser("credits")
    a = ap.parse_args(argv)
    if a.cmd == "sources":
        for k, (what, lic, key) in SOURCES.items():
            print(f"{k:<10} {what:<26} {lic:<26} {key}")
    elif a.cmd == "search":
        rows, skipped = search_all(" ".join(a.query), a.kind, a.limit)
        for r in rows:
            print(f"{r['source']:<10} {C.clean(r['id']):<34} {C.clean(r['name'])[:30]:<30} {C.clean(r['info'])}")
        for sk in skipped:
            print(f"(skipped {sk})", file=sys.stderr)
    elif a.cmd == "fetch":
        for p in fetch(a.source, a.kind, a.id, a.res):
            print(p.relative_to(C.ROOT))
    else:
        print("\n".join(credits()) or "(no assets fetched yet)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

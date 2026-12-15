import hashlib, io, json, zipfile
import pytest
from studio.assets import common as C, polyhaven as ph, ambientcg as acg, polypizza as pp, stockvideo as sv
from studio.assets import __main__ as cli

GLTF = b'{"asset":{}}'; BIN = b"\x00\x01"; TEX = b"\xff\xd8\xff jpg"; HDR = b"#?RADIANCE"; MP4 = b"\x00\x00\x00\x18ftypmp42"
md5 = lambda b: hashlib.md5(b).hexdigest()

def zbytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()

ROUTES = {
    ph.API + "/assets?t=models": {"ArmChair_01": {"name": "Arm Chair 01", "tags": ["seat"], "categories": ["furniture"], "polycount": 900},
                                  "Phone_01": {"name": "Phone", "tags": ["mobile"], "categories": ["electronics"], "polycount": 300}},
    ph.API + "/info/ArmChair_01": {"name": "Arm Chair 01", "authors": {"Someone": "All"}},
    ph.API + "/files/ArmChair_01": {"gltf": {"1k": {"gltf": {"url": "u/c.gltf", "md5": md5(GLTF), "include": {
        "ArmChair_01.bin": {"url": "u/c.bin", "md5": md5(BIN)}, "textures/d.jpg": {"url": "u/d.jpg", "md5": md5(TEX)}}}}}},
    ph.API + "/info/sky": {"name": "Sky", "authors": {"A": "All"}},
    ph.API + "/files/sky": {"hdri": {"1k": {"hdr": {"url": "u/s.hdr", "md5": md5(HDR)}}}},
    ph.API + "/info/evil": {"name": "Evil"},
    ph.API + "/files/evil": {"gltf": {"1k": {"gltf": {"url": "u/c.gltf", "include": {"../../x.bin": {"url": "u/c.bin"}}}}}},
    ph.API + "/info/abs": {"name": "Abs"},
    ph.API + "/files/abs": {"gltf": {"1k": {"gltf": {"url": "u/c.gltf", "include": {"/tmp/owned.bin": {"url": "u/c.bin"}}}}}},
}
BLOBS = {"u/c.gltf": GLTF, "u/c.bin": BIN, "u/d.jpg": TEX, "u/s.hdr": HDR, "u/bad": b"x", "u/v.mp4": MP4,
         "u/wood.zip": zbytes({"Wood_1K-JPG_Color.jpg": TEX, "../evil.jpg": TEX, "Wood.mtlx": b"m"}), "u/pp.glb": b"glTF\x02\x00", "u/empty.glb": b"", "u/html.zip": b"<html>err</html>"}

@pytest.fixture
def fake(tmp_path, monkeypatch):
    calls = []
    def get(url, headers=None):
        calls.append((url, headers))
        for prefix, payload in DYN.items():
            if url.startswith(prefix):
                return json.dumps(payload).encode()
        if url in ROUTES:
            return json.dumps(ROUTES[url]).encode()
        return BLOBS[url]
    monkeypatch.setattr(C, "get", get)
    monkeypatch.setattr(C, "ASSETS", tmp_path)
    monkeypatch.setattr(C, "MANIFEST", tmp_path / "MANIFEST.json")
    return calls

DYN = {
    acg.API + "?q=": {"foundAssets": [{"assetId": "Wood", "displayName": "Wood", "displayCategory": "Wood Floor"}]},
    acg.API + "?id=": {"foundAssets": [{"assetId": "Wood", "displayName": "Wood", "downloadFolders": {"default": {
        "downloadFiletypeCategories": {"zip": {"downloads": [{"attribute": "1K-JPG", "downloadLink": "u/wood.zip", "fileName": "Wood_1K-JPG.zip"}]}}}}}]},
    pp.API + "/search/": {"results": [{"id": "a", "title": "Ok", "license": "CC-BY", "triCount": 10},
                                      {"id": "b", "title": "Nope", "license": "CC-BY-NC", "triCount": 10}]},
    pp.API + "/model/a": {"id": "a", "title": "Ok", "license": "CC0", "download": "u/pp.glb", "creator": {"name": "Ann"}, "attribution": "Ok by Ann"},
    pp.API + "/model/b": {"id": "b", "title": "Nope", "license": "CC-BY-NC", "download": "u/pp.glb"},
    sv.PEXELS + "/search": {"videos": [{"id": 7, "width": 1080, "height": 1920, "duration": 5, "url": "https://pexels.com/video/rain-7/", "user": {"name": "Raj"}}]},
    sv.PEXELS + "/videos/7": {"id": 7, "url": "https://pexels.com/video/rain-7/", "user": {"name": "Raj"}, "video_files": [
        {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "u/wide.mp4"},
        {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "u/v.mp4"},
        {"file_type": "video/mp4", "width": 2160, "height": 3840, "link": "u/4k.mp4"}]},
}

def manifest(tmp_path):
    return json.loads((tmp_path / "MANIFEST.json").read_text())["assets"]

def test_polyhaven_search(fake):
    assert [r["id"] for r in ph.search("models", "seat")] == ["ArmChair_01"]
    assert [r["id"] for r in ph.search("models")] == ["Phone_01", "ArmChair_01"]
    with pytest.raises(ValueError):
        ph.search("videos")

def test_polyhaven_model_includes_manifest_and_cache(fake, tmp_path):
    got = ph.fetch("models", "ArmChair_01")
    assert (tmp_path / "polyhaven/ArmChair_01/textures/d.jpg").read_bytes() == TEX and len(got) == 3
    m = manifest(tmp_path)["polyhaven/ArmChair_01"]
    assert m["licence"].startswith("CC0") and m["authors"] == ["Someone"]
    n = len(fake); ph.fetch("models", "ArmChair_01")
    assert not [u for u, _ in fake[n:] if u.startswith("u/")]

def test_polyhaven_rejects_path_escape(fake):
    with pytest.raises(IOError):
        ph.fetch("models", "evil")

def test_hdri_and_md5_mismatch(fake, tmp_path):
    assert ph.fetch("hdris", "sky")[0].read_bytes() == HDR
    with pytest.raises(IOError):
        C.download("u/bad", tmp_path / "x", md5(b"other"))
    assert not (tmp_path / "x").exists()

def test_ambientcg_unzips_only_flat_images(fake, tmp_path):
    assert acg.search("textures", "wood")[0]["id"] == "Wood"
    got = acg.fetch("textures", "Wood")
    assert [p.name for p in got] == ["Wood_1K-JPG_Color.jpg", "evil.jpg"]
    assert all(p.parent == tmp_path / "ambientcg/Wood" for p in got)
    assert not (tmp_path / "ambientcg/Wood/Wood_1K-JPG.zip").exists() and not (tmp_path / "ambientcg/evil.jpg").exists()

def test_polypizza_licence_filter_and_key(fake, tmp_path, monkeypatch):
    monkeypatch.delenv("POLYPIZZA_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        pp.search("models", "chair")
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    assert [r["id"] for r in pp.search("models", "chair")] == ["a"]
    assert fake[-1][1] == {"x-auth-token": "k"}
    pp.fetch("models", "a")
    assert manifest(tmp_path)["polypizza/a"]["credit"] == "Ok by Ann"
    with pytest.raises(PermissionError):
        pp.fetch("models", "b")

def test_pexels_picks_portrait_hd(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("PEXELS_API_KEY", "pk")
    assert sv.search("pexels", "rain")[0]["id"] == "7"
    assert sv.fetch("pexels", "7")[0].read_bytes() == MP4
    assert manifest(tmp_path)["pexels/7"]["credit"] == "Video by Raj on Pexels"

def test_cli_search_skips_sources_without_keys(fake, monkeypatch):
    monkeypatch.delenv("POLYPIZZA_API_KEY", raising=False)
    rows, skipped = cli.search_all("seat", "models")
    assert [r["id"] for r in rows] == ["ArmChair_01"] and any(s.startswith("polypizza: POLYPIZZA_API_KEY") for s in skipped)


def test_polyhaven_rejects_absolute_include_before_writing(fake, tmp_path):
    with pytest.raises(IOError):
        ph.fetch("models", "abs")
    assert not (tmp_path / "polyhaven/abs").exists()

@pytest.mark.parametrize("bad", ["../x", "a/b", "..", "/etc", "", "a..b"])
def test_ids_that_could_escape_are_refused(fake, bad, monkeypatch):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k"); monkeypatch.setenv("PEXELS_API_KEY", "k")
    for call in (lambda: ph.fetch("models", bad), lambda: acg.fetch("textures", bad),
                 lambda: pp.fetch("models", bad), lambda: sv.fetch("pexels", bad)):
        with pytest.raises(ValueError):
            call()

def test_ambientcg_server_filename_cannot_escape(fake, tmp_path, monkeypatch):
    d = DYN[acg.API + "?id="]["foundAssets"][0]["downloadFolders"]["default"]["downloadFiletypeCategories"]["zip"]["downloads"][0]
    monkeypatch.setitem(d, "fileName", "/Users/x/.zshrc")
    with pytest.raises(ValueError):
        acg.fetch("textures", "Wood")

def test_only_https_urls_are_fetched():
    for url in ("file:///etc/passwd", "http://example.com/x"):
        with pytest.raises(IOError):
            C.get(url)

def test_empty_or_wrong_content_is_never_saved_and_bad_cache_is_replaced(fake, tmp_path):
    with pytest.raises(IOError):
        C.download("u/empty.glb", tmp_path / "e.glb")
    with pytest.raises(IOError):
        C.download("u/html.zip", tmp_path / "h.zip")
    assert not (tmp_path / "e.glb").exists() and not (tmp_path / "h.zip").exists()
    bad = tmp_path / "w.zip"; bad.write_bytes(b"<html>")
    C.download("u/wood.zip", bad)
    assert zipfile.is_zipfile(bad)

def test_redirect_drops_keys_on_host_change():
    import urllib.request, email.message
    req = urllib.request.Request("https://api.pexels.com/v", headers={"Authorization": "secret", "X-Auth-Token": "s2"})
    h = C._NoKeyOnRedirect()
    other = h.redirect_request(req, None, 302, "Found", email.message.Message(), "https://cdn.example.com/f.mp4")
    assert not {k.lower() for k in other.headers} & C.SECRET_HEADERS
    same = h.redirect_request(req, None, 302, "Found", email.message.Message(), "https://api.pexels.com/w")
    assert "authorization" in {k.lower() for k in same.headers}
    with pytest.raises(IOError):
        h.redirect_request(req, None, 302, "Found", email.message.Message(), "http://api.pexels.com/w")

@pytest.mark.parametrize("lic", ["CC-BY-ND", "CC BY-NC 4.0", None, "CC-BY-SA"])
def test_polypizza_refuses_non_commercial_and_unknown_licences(fake, tmp_path, monkeypatch, lic):
    monkeypatch.setenv("POLYPIZZA_API_KEY", "k")
    monkeypatch.setitem(DYN[pp.API + "/model/b"], "license", lic)
    with pytest.raises(PermissionError):
        pp.fetch("models", "b")
    assert not (tmp_path / "polypizza").exists() and not (tmp_path / "MANIFEST.json").exists()

def test_keys_never_reach_the_manifest(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("PEXELS_API_KEY", "SECRET123"); monkeypatch.setenv("POLYPIZZA_API_KEY", "SECRET456")
    sv.fetch("pexels", "7"); pp.fetch("models", "a")
    assert "SECRET" not in (tmp_path / "MANIFEST.json").read_text()

def test_pixabay_search_and_fetch(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("PIXABAY_API_KEY", "xk")
    hit = {"id": 9, "pageURL": "https://pixabay.com/videos/9", "user": "Mo", "tags": "rain", "duration": 6,
           "videos": {"large": {"url": "u/v.mp4", "width": 1080, "height": 1920}}}
    monkeypatch.setitem(DYN, sv.PIXABAY, {"hits": [hit, {"id": 10, "videos": {"large": {"width": 1920, "height": 1080}}}]})
    assert [r["id"] for r in sv.search("pixabay", "rain")] == ["9"]
    assert sv.fetch("pixabay", "9")[0].read_bytes() == MP4
    assert manifest(tmp_path)["pixabay/9"]["credit"] == "Video by Mo on Pixabay"
    with pytest.raises(LookupError):
        sv.fetch("pixabay", "10")


def test_nasa_glb_links_only_from_nasa_asset_host():
    from studio.assets import nasa
    page = ('<a href="https://assets.science.nasa.gov/content/dam/x/Apollo%20LM.glb">a</a>'
            '<a href="https://evil.example.com/x.glb">b</a> https://assets.science.nasa.gov.evil.com/y.glb '
            '<a href="https://assets.science.nasa.gov/content/dam/x/Apollo%20LM.glb">dup</a>')
    assert nasa.glb_links(page) == ["https://assets.science.nasa.gov/content/dam/x/Apollo%20LM.glb"]
    assert nasa._file_id(nasa.glb_links(page)[0]) == "Apollo_LM.glb"


def test_nasa_fetch_records_credit(fake, tmp_path, monkeypatch):
    from studio.assets import nasa
    glb = b"glTF\x02\x00\x00\x00"
    page = '<title>Apollo Lunar Module | NASA</title> https://assets.science.nasa.gov/m/LM.glb'
    real_get = C.get
    monkeypatch.setattr(C, "get", lambda url, headers=None: page.encode() if url.startswith(nasa.SITE) else glb if url.endswith(".glb") else real_get(url, headers))
    got = nasa.fetch("models", "apollo-lunar-module")
    assert got[0].read_bytes() == glb
    m = manifest(tmp_path)["nasa/apollo-lunar-module"]
    assert m["credit"] == "3D model: NASA" and m["name"] == "Apollo Lunar Module"


def test_prefetch_never_raises(fake, tmp_path, monkeypatch):
    kit = tmp_path / "kits" / "k"; kit.mkdir(parents=True)
    (kit / "assets.json").write_text(json.dumps({"assets": [{"source": "nasa", "kind": "models", "id": "../bad"},
                                                            {"source": "nope", "kind": "models", "id": "x"}]}))
    monkeypatch.setattr(C, "ROOT", tmp_path)
    lines = cli.prefetch(["k"])
    assert len(lines) == 2 and all("not fetched" in l for l in lines)


def test_prefetch_survives_malformed_lists_and_refetches_partial(fake, tmp_path, monkeypatch):
    for name, body in (("a", "[1, 2]"), ("b", json.dumps({"assets": ["not-a-dict"]}))):
        k = tmp_path / "kits" / name; k.mkdir(parents=True); (k / "assets.json").write_text(body)
    monkeypatch.setattr(C, "ROOT", tmp_path)
    assert all("bad assets.json" in l for l in cli.prefetch(["a", "b"]))
    k = tmp_path / "kits" / "c"; k.mkdir(parents=True)
    (k / "assets.json").write_text(json.dumps({"assets": [{"source": "polyhaven", "kind": "hdris", "id": "sky"}]}))
    (tmp_path / "polyhaven" / "sky").mkdir(parents=True); (tmp_path / "polyhaven" / "sky" / ".x.part").write_bytes(b"half")
    assert cli.prefetch(["c"]) == ["c: polyhaven/sky fetched"]          # a stray .part is not a cached asset
    assert cli.prefetch(["c"]) == ["c: polyhaven/sky ok (cached)"]

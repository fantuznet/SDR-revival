"""Map tiles for the RF map (sdrbox/basemap.py) and setting the box's position."""

import http.server
import sys
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sdrbox import basemap, rfmap


def png(rgb=(0, 0, 255)) -> bytes:
    """A 1x1 PNG, enough to stand in for a tile."""

    def chunk(kind, data):
        body = kind + data
        return len(data).to_bytes(4, "big") + body + zlib.crc32(body).to_bytes(4, "big")

    raw = b"\x00" + bytes(rgb)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", (1).to_bytes(4, "big") * 2 + b"\x08\x02\x00\x00\x00")
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


@pytest.fixture
def tile_server():
    """A local tile server that records what it was asked and with which agent."""
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("User-Agent")))
            if self.path.startswith("/fail/"):
                self.send_response(503)
                self.end_headers()
                return
            if not self.path.startswith("/t/"):
                self.send_response(404)
                self.end_headers()
                return
            body = png()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}", seen
    srv.shutdown()


def _client(args, tmp_path):
    manager = SimpleNamespace(settings=SimpleNamespace(data_dir=tmp_path / "data", location=None))
    ext = basemap.make_extension(SimpleNamespace(**args), None, manager)
    app = FastAPI()
    ext.routes(app)
    return TestClient(app)


def test_remote_tiles_are_cached_and_polite(tile_server, tmp_path, monkeypatch):
    monkeypatch.delenv("SDRBOX_MAP_TILES", raising=False)
    url, seen = tile_server
    c = _client({"map_tiles": url + "/t/{z}/{x}/{y}.png", "map_max_zoom": 18}, tmp_path)
    info = c.get("/api/basemap").json()
    assert info["enabled"] and info["source"].startswith("127.0.0.1") and info["max_zoom"] == 18
    r = c.get("/api/basemap/12/2140/1440")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    assert r.content.startswith(b"\x89PNG")
    assert seen == [("/t/12/2140/1440.png", basemap.USER_AGENT)]
    assert seen[0][1].startswith("sdrbox/")
    # Second time from the disk cache: the tile server is not asked again.
    assert c.get("/api/basemap/12/2140/1440").status_code == 200
    assert len(seen) == 1
    assert list((tmp_path / "data" / "tiles").rglob("*.tile"))
    # Out of range or over the zoom limit: nothing, and nobody is asked.
    for bad in ("/api/basemap/19/0/0", "/api/basemap/3/8/0", "/api/basemap/3/0/-1"):
        assert c.get(bad).status_code == 204, bad
    assert len(seen) == 1


def test_offline_serves_stale_cache_and_backs_off(tile_server, tmp_path):
    url, seen = tile_server
    src = basemap.TileSource(url + "/t/{z}/{x}/{y}.png", tmp_path / "cache")
    assert src.get(5, 1, 1)
    # Make the cached tile old, then take the server "offline".
    old = time.time() - basemap.MIN_AGE_S - 10
    for p in (tmp_path / "cache").rglob("*.tile"):
        import os

        os.utime(p, (old, old))
    src.template = url + "/fail/{z}/{x}/{y}.png"
    got = src.get(5, 1, 1)
    assert got and got[1] == "image/png"  # the old tile, better than nothing
    assert src.stats["stale"] == 1
    # Backing off: an uncached tile is not even asked for for a while.
    n = len(seen)
    assert src.get(5, 2, 2) is None
    assert len(seen) == n
    assert src.describe()["offline"]


def test_no_network_at_all(tmp_path):
    # Nothing listens there: no tile, no exception, and quickly.
    src = basemap.TileSource("http://127.0.0.1:9/{z}/{x}/{y}.png", tmp_path)
    t0 = time.time()
    assert src.get(3, 1, 1) is None
    assert src.get(3, 1, 2) is None  # backed off: no second connection attempt
    assert time.time() - t0 < basemap.FETCH_TIMEOUT_S + 1


def test_folder_of_tiles_and_off(tmp_path, monkeypatch):
    monkeypatch.delenv("SDRBOX_MAP_TILES", raising=False)
    (tmp_path / "tiles" / "4" / "8").mkdir(parents=True)
    (tmp_path / "tiles" / "4" / "8" / "5.png").write_bytes(png())
    (tmp_path / "tiles" / "4" / "8" / "6.png").write_bytes(b"not an image")
    c = _client({"map_tiles": str(tmp_path / "tiles")}, tmp_path)
    assert c.get("/api/basemap").json()["source"] == "local folder"
    assert c.get("/api/basemap/4/8/5").status_code == 200
    assert c.get("/api/basemap/4/8/6").status_code == 204  # not served as an image
    assert c.get("/api/basemap/4/8/7").status_code == 204
    off = _client({"map_tiles": "off"}, tmp_path)
    assert off.get("/api/basemap").json() == {"enabled": False}
    assert off.get("/api/basemap/4/8/5").status_code == 204


@pytest.mark.parametrize(
    "coordinates",
    [
        (True, 0, 0),
        (1, "../outside", 0),
        (1, 0, "0/../../outside"),
        (object(), 0, 0),
    ],
)
def test_tile_coordinates_must_be_canonical_bounded_integers(tmp_path, coordinates):
    source = basemap.TileSource(str(tmp_path / "tiles"), None)
    assert source.get(*coordinates) is None


def test_tile_component_is_a_decimal_basename():
    for value in (0, 1, 22, 4_194_303):
        component = basemap.TileSource._component(value)
        assert component == str(value)
        assert Path(component).name == component and component.isascii() and component.isdecimal()


@pytest.mark.parametrize(
    ("base", "credit"),
    [
        ("https://openstreetmap.org", True),
        ("https://TILE.OpenStreetMap.org.:443", True),
        ("https://tiles.example/openstreetmap.org", False),
        ("https://notopenstreetmap.org", False),
        ("https://openstreetmap.org.example", False),
        ("openstreetmap.org", False),
    ],
)
def test_automatic_tile_credit_uses_hostname_only(base, credit):
    template = base + "/{z}/{x}/{y}.png"
    source = basemap.TileSource(template, None)
    assert source.attribution == (basemap.OSM_ATTRIBUTION if credit else "")
    assert basemap.TileSource(template, None, attribution="Custom").attribution == "Custom"


def test_defaults_to_openstreetmap_with_credit(tmp_path, monkeypatch):
    monkeypatch.delenv("SDRBOX_MAP_TILES", raising=False)
    src = basemap.source_from_args(SimpleNamespace(), tmp_path)
    assert src.template == basemap.OSM_URL
    assert "OpenStreetMap" in src.attribution and "copyright" in src.attribution
    assert src.cache == tmp_path / "tiles" / src.cache.name
    monkeypatch.setenv("SDRBOX_MAP_TILES", "off")
    assert basemap.source_from_args(SimpleNamespace(), tmp_path) is None
    with pytest.raises(ValueError):
        basemap.TileSource("https://example.org/tiles.png", None)
    with pytest.raises(ValueError):
        basemap.TileSource("ftp://example.org/{z}/{x}/{y}.png", None)


def test_prune_keeps_the_newest(tmp_path):
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path, cache_mb=1)
    src.cache_bytes = 3000
    for i in range(5):
        p = src.cache / "1" / "0" / f"{i}.tile"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1000)
        import os

        os.utime(p, (1000 + i, 1000 + i))
    assert src.prune() == 2
    assert sorted(p.name for p in src.cache.rglob("*.tile")) == ["2.tile", "3.tile", "4.tile"]


def test_tile_reads_and_downloads_are_bounded(tmp_path, monkeypatch):
    path = tmp_path / "large.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * basemap.MAX_TILE_BYTES)
    assert basemap.TileSource._read(path) is None

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, amount):
            assert amount == basemap.MAX_TILE_BYTES + 1
            return b"\x89PNG\r\n\x1a\n" + b"x" * (amount - 8)

    monkeypatch.setattr(basemap.urllib.request, "urlopen", lambda *_a, **_kw: Response())
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path / "cache")
    assert src.get(1, 0, 0) is None
    assert src.stats["failed"] == 1


def test_prune_enforces_file_count_and_bounded_catalogue(tmp_path, monkeypatch):
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path, cache_mb=1)
    src.cache_files = 3
    folder = src.cache / "1" / "0"
    folder.mkdir(parents=True)
    for i in range(5):
        p = folder / f"{i}.tile"
        p.write_bytes(png())
        import os

        os.utime(p, (1000 + i, 1000 + i))
    assert src.prune() == 2
    assert sorted(p.name for p in folder.glob("*.tile")) == ["2.tile", "3.tile", "4.tile"]

    monkeypatch.setattr(basemap, "MAX_CACHE_SCAN_ENTRIES", 3)
    assert src.prune() >= 1
    assert src._cache_saturated
    before = set(src.cache.rglob("*.tile"))
    src._store(folder / "new.tile", png())
    assert set(src.cache.rglob("*.tile")) == before


def test_store_reserves_cache_budget_before_each_write(tmp_path):
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path, cache_mb=1)
    too_large = b"\x89PNG\r\n\x1a\n" + b"x" * basemap.MAX_TILE_BYTES
    src._store(src.cache / "1" / "0" / "large.tile", too_large)
    assert not list(src.cache.rglob("*.tile"))

    tile = png() + b"x" * (256 * 1024)
    for i in range(199):
        src._store(src.cache / "1" / str(i) / "0.tile", tile)
        assert sum(path.stat().st_size for path in src.cache.rglob("*.tile")) <= src.cache_bytes
    assert len(list(src.cache.rglob("*.tile"))) <= 3


def test_store_is_anchored_to_cache_and_rejects_symlinked_parent(tmp_path):
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path / "cache")
    outside = tmp_path / "outside"
    outside.mkdir()
    src.cache.mkdir(parents=True)
    (src.cache / "1").symlink_to(outside, target_is_directory=True)

    src._store(src.cache / "1/0/0.tile", png())
    src._store(tmp_path / "escaped/0.tile", png())

    assert not (outside / "0/0.tile").exists()
    assert not (tmp_path / "escaped/0.tile").exists()


def test_portable_cache_store_remains_anchored_and_atomic(tmp_path, monkeypatch):
    src = basemap.TileSource("https://example.org/{z}/{x}/{y}.png", tmp_path / "cache")
    monkeypatch.setattr(basemap, "dirfd_available", lambda: False)
    target = src.cache / "1/0/0.tile"

    src._store(target, png())

    assert target.read_bytes() == png()
    assert not list(src.cache.rglob("*.part"))
    outside = tmp_path / "outside"
    outside.mkdir()
    (src.cache / "2").symlink_to(outside, target_is_directory=True)
    src._store(src.cache / "2/0/0.tile", png())
    assert not (outside / "0/0.tile").exists()


# ------------------------------------------------------------ the box's position

STATIONS = """\
devices:
  rtl0: {match: {driver: rtlsdr, serial: "00000001"}}
stations:
  fm: {device: rtl0, run: free}
location: {lat: 47.0, lon: 8.0, alt: 410}
remotes:
  pi4: {host: sdrbox-pi.local, location: {lat: 47.0, lon: 8.0}}
  pi3: 192.168.1.42
tdoa:
  nodes: NODES
  freq: 194.064M
"""
NODES = """\
[nodes.roof]
lat = 47.0001
lon = 8.0001
device = "driver=rtlsdr"
"""


def _location_app(tmp_path, allow_edit=True, lock=False):
    from sdrbox import config as cfg

    (tmp_path / "nodes.toml").write_text(NODES)
    text = STATIONS.replace("NODES", str(tmp_path / "nodes.toml"))
    stations = tmp_path / "stations.yaml"
    stations.write_text(text)
    (tmp_path / "backups").mkdir(exist_ok=True)
    conf = cfg.parse(yaml.safe_load(text))
    from sdrbox.commands import Settings

    reloaded = []

    def reload(c):
        reloaded.append(c)
        manager.config = c
        return {}

    manager = SimpleNamespace(
        settings=Settings(data_dir=tmp_path / "data", location=(47.0, 8.0)),
        config=conf,
        reload=reload,
    )
    args = SimpleNamespace(
        allow_edit=allow_edit,
        config=str(stations),
        backup_dir=str(tmp_path / "backups"),
        lock_location=lock,
    )
    ext = rfmap.make_extension(args, conf, manager)
    app = FastAPI()
    ext.routes(app)
    return TestClient(app), manager, stations, reloaded


def test_set_the_box_position(tmp_path):
    c, manager, stations, reloaded = _location_app(tmp_path)
    got = c.get("/api/location").json()
    assert got["location"] == {"lat": 47.0, "lon": 8.0} and got["editable"]
    # Every station with a place, even several at one spot: the panel spreads them.
    assert got["stations"] == [
        {"name": "this box", "kind": "box", "lat": 47.0, "lon": 8.0},
        {"name": "pi4", "kind": "edge node", "settable": True, "lat": 47.0, "lon": 8.0},
        {"name": "pi3", "kind": "edge node", "settable": True},
        {"name": "roof", "kind": "TDOA node", "lat": 47.0001, "lon": 8.0001},
    ]
    r = c.put("/api/location", json={"lat": 46.123456789, "lon": 6.5})
    assert r.status_code == 200, r.text
    assert r.json()["location"] == {"lat": 46.123457, "lon": 6.5}
    data = yaml.safe_load(stations.read_text())
    # The altitude already in the file stays; the stations are untouched.
    assert data["location"] == {"lat": 46.123457, "lon": 6.5, "alt": 410}
    assert data["stations"]["fm"] == {"device": "rtl0", "run": "free"}
    assert list(Path(tmp_path / "backups").glob("stations.yaml.*.bak"))
    # Live: the RF map and new jobs use the new place without a restart.
    assert manager.settings.location == (46.123457, 6.5)
    assert reloaded and reloaded[0].sections["location"]["lat"] == 46.123457
    for bad in ({"lat": 91, "lon": 0}, {"lat": "x", "lon": 0}, {"lat": 1}):
        assert c.put("/api/location", json=bad).status_code == 422, bad
    assert c.put("/api/location", content=b"nope").status_code == 400


def test_position_without_allow_edit_goes_to_the_dashboard_file(tmp_path, monkeypatch):
    own = tmp_path / "lib" / "location.yaml"
    own.parent.mkdir()
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(own))
    c, manager, stations, reloaded = _location_app(tmp_path, allow_edit=False)
    got = c.get("/api/location").json()
    assert got["editable"] and got["source"] == "stations file" and got["alt"] == 410
    assert not got["remotes_editable"] and got["reason"] is None
    r = c.put("/api/location", json={"lat": 45.9, "lon": 6.87})
    assert r.status_code == 200, r.text
    assert r.json()["source"] == "dashboard" and r.json()["location"] == {"lat": 45.9, "lon": 6.87}
    # The stations file is untouched; sdrbox's own file holds the place (and keeps the altitude).
    assert yaml.safe_load(stations.read_text())["location"]["lat"] == 47.0
    saved = yaml.safe_load(own.read_text())
    assert (saved["lat"], saved["lon"]) == (45.9, 6.87)
    assert manager.settings.location == (45.9, 6.87)
    assert reloaded[-1].sections["location"] == {"lat": 45.9, "lon": 6.87, "alt": 410}
    # Everything that reads the stations file sees it (sdrbox and sdrdsp).
    from sdrbox import config as cfg

    assert cfg.load(stations).sections["location"]["lat"] == 45.9
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from sdrdsp import site

    assert site.resolve(stations=stations) == (45.9, 6.87)
    # An edge node still lives in the stations file only.
    assert c.put("/api/location", json={"lat": 1, "lon": 2, "station": "pi3"}).status_code == 403
    assert c.put("/api/location", json={"lat": 95, "lon": 2}).status_code == 422
    # Forget it: the stations file counts again.
    r = c.delete("/api/location")
    assert r.status_code == 200 and r.json()["removed"] and r.json()["source"] == "stations file"
    assert not own.exists() and manager.settings.location == (47.0, 8.0)


def test_position_can_be_locked(tmp_path, monkeypatch):
    own = tmp_path / "location.yaml"
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(own))
    (tmp_path / "nodes.toml").write_text(NODES)
    c, _manager, stations, _ = _location_app(tmp_path, allow_edit=False, lock=True)
    got = c.get("/api/location").json()
    assert not got["editable"] and "--lock-location" in got["reason"]
    assert c.put("/api/location", json={"lat": 1, "lon": 2}).status_code == 403
    assert c.delete("/api/location").status_code == 403
    assert not own.exists() and yaml.safe_load(stations.read_text())["location"]["lat"] == 47.0


def test_allow_edit_writes_the_stations_file_and_drops_the_dashboard_file(tmp_path, monkeypatch):
    own = tmp_path / "location.yaml"
    own.write_text("lat: 40\nlon: 5\n")
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(own))
    c, manager, stations, _ = _location_app(tmp_path)
    assert c.get("/api/location").json()["source"] == "dashboard"
    assert c.put("/api/location", json={"lat": 46.0, "lon": 7.0}).status_code == 200
    assert not own.exists() and yaml.safe_load(stations.read_text())["location"]["lat"] == 46.0
    assert manager.settings.location == (46.0, 7.0)


def test_set_an_edge_node_position(tmp_path):
    c, manager, stations, _ = _location_app(tmp_path)
    r = c.put("/api/location", json={"lat": 46.2, "lon": 6.1, "station": "pi3"})
    assert r.status_code == 200, r.text
    data = yaml.safe_load(stations.read_text())
    # A bare host entry becomes a mapping; the box's own place is untouched.
    assert data["remotes"]["pi3"] == {"host": "192.168.1.42", "location": {"lat": 46.2, "lon": 6.1}}
    assert data["location"]["lat"] == 47.0 and manager.settings.location == (47.0, 8.0)
    pi3 = next(s for s in r.json()["stations"] if s["name"] == "pi3")
    assert (pi3["lat"], pi3["lon"]) == (46.2, 6.1)
    assert c.put("/api/location", json={"lat": 1, "lon": 2, "station": "nope"}).status_code == 422


def test_remote_location_is_checked():
    from sdrbox import remotes

    (r,) = remotes.parse({"pi": {"host": "pi.local", "location": {"lat": 46, "lon": 6}}})
    assert r.location == (46.0, 6.0)
    for bad in ({"lat": 99, "lon": 0}, {"lat": 1}, "here"):
        with pytest.raises(ValueError):
            remotes.parse({"pi": {"host": "pi.local", "location": bad}})

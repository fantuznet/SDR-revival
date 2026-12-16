"""Ham info panel: snapshot API, background refresh, box statistics, passes."""

import re
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.config import Station
from sdrbox.store import Store

from sdrbox import hamwx

ROOT = Path(__file__).resolve().parents[2]
FX = ROOT / "tests" / "fixtures" / "spacewx"
DATA = Path(__file__).parent / "data"


@pytest.fixture(autouse=True)
def sdrdsp_here(monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))


def _ext(tmp_path, location=(46.5, 7.0), sections=None, store=None, stations=None, **args):
    settings = SimpleNamespace(data_dir=tmp_path / "data", location=location, demo=False)
    config = SimpleNamespace(sections=sections or {}, stations=stations or {})
    manager = SimpleNamespace(settings=settings, config=config, message_store=store)
    defaults = {
        "spacewx_dir": str(tmp_path / "swx"),
        "spacewx_from_dir": str(FX),
        "wspr_log": str(tmp_path / "none.txt"),
        "aprs_log": str(tmp_path / "none.log"),
    }
    ext = hamwx.make_extension(SimpleNamespace(**{**defaults, **args}), config, manager)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_band_of():
    assert hamwx.band_of(14.0956e6) == "20 m"
    assert hamwx.band_of(144.8e6) == "2 m"
    assert hamwx.band_of(433.92e6) == "ISM 433"  # narrower than 70 cm
    assert hamwx.band_of(1090e6) == "ADS-B"
    assert hamwx.band_of(162.0e6) == "Marine VHF / AIS"
    assert hamwx.band_of(None) == "other" and hamwx.band_of(3e9) == "other"


def test_snapshot_before_and_after_the_background_work(tmp_path):
    ext, c = _ext(tmp_path)
    t = time.monotonic()
    snap = c.get("/api/hamwx").json()
    assert time.monotonic() - t < 1.0  # never waits for a fetch
    assert snap["spacewx"] is None and snap["has_location"]
    ext.update_spacewx()
    snap = c.get("/api/hamwx").json()
    sw = snap["spacewx"]
    assert snap["spacewx_error"] is None and sw["indices"]["sfi"] == 152.0
    assert sw["lat"] == 46.5 and len(sw["bands"]["rows"]) >= 10
    assert all(v["fetched"] for v in sw["sources"].values())
    assert (tmp_path / "swx" / "kp.json").is_file()


def test_no_location_uses_the_labelled_example_point(tmp_path):
    ext, c = _ext(tmp_path, location=None)
    ext.update_spacewx(offline_now=True)
    ext.update_passes()
    snap = c.get("/api/hamwx").json()
    assert not snap["has_location"] and snap["point"] == list(hamwx.EXAMPLE_POINT)
    assert "location" in snap["passes_note"]


def test_sdrdsp_failure_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", str(tmp_path / "no-python"))
    ext, c = _ext(tmp_path)
    ext.update_spacewx()
    snap = c.get("/api/hamwx").json()
    assert snap["spacewx"] is None and "not found" in snap["spacewx_error"]


def test_refresh_is_rate_limited(tmp_path):
    ext, c = _ext(tmp_path)
    assert c.post("/api/hamwx/refresh").json() == {"queued": True}
    assert ext._force.is_set()
    r = c.post("/api/hamwx/refresh")
    assert r.status_code == 429 and re.search(r"\d+ s", r.json()["detail"])


def test_background_thread_starts_with_the_cache_and_stops(tmp_path):
    ext, _c = _ext(tmp_path)
    ext.update_spacewx()  # fill the cache
    ext2, c2 = _ext(tmp_path, location=None, spacewx_from_dir=None, spacewx_offline=True)
    ext2.start()
    try:
        for _ in range(100):
            if c2.get("/api/hamwx").json()["spacewx"]:
                break
            time.sleep(0.1)
        snap = c2.get("/api/hamwx").json()
        assert snap["spacewx"]["indices"]["ssn"] == 38.0 and snap["offline"]
    finally:
        ext2.stop()
    assert not ext2._thread.is_alive()


def test_box_stats_by_kind_band_and_hour(tmp_path):
    store = Store(":memory:")
    now = time.time()
    hour = int(now // 3600) * 3600
    for i in range(5):
        store.add("adsb", {"hex": f"abc{i}", "flight": "SWR1"}, hour + 10 + i, "readsb")
    store.add("adsb", {"hex": "abc0"}, hour - 3600 + 5, "readsb")
    store.add("aprs", {"src": "N0CALL", "info": "test", "path": "WIDE1-1"}, hour + 20, "direwolf")
    store.add("ism", {"model": "Acurite", "id": 1}, now - 30 * 3600, "rtl_433")  # too old
    stations = {
        "adsb": Station("adsb", "rtl", "decoder", freq=1090_000_000, decoder="readsb"),
        "aprs": Station("aprs", "rtl2", "decoder", freq=144_800_000, decoder="direwolf"),
    }
    s = hamwx.box_stats(store, stations, now)
    assert len(s["hours"]) == 24 and s["hours"][-1] == hour
    assert s["kinds"]["adsb"][-1] == 5 and s["kinds"]["adsb"][-2] == 1
    assert s["kinds"]["aprs"][-1] == 1 and "ism" not in s["kinds"]
    assert s["aircraft_per_hour"][-1] == 5
    assert s["total_24h"] == 7 and s["busiest_hour"] == hour
    assert [b["band"] for b in s["bands"]] == ["ADS-B", "2 m"]
    assert s["bands"][0]["count"] == 6 and s["bands"][0]["stations"] == ["adsb"]
    assert hamwx.box_stats(None, stations, now) is None

    ext, c = _ext(tmp_path, store=store, stations=stations)
    ext.update_stats()
    snap = c.get("/api/hamwx").json()
    assert snap["stats"]["total_24h"] == 7 and snap["stats_at"]


def test_passes_from_a_local_element_file(tmp_path):
    pytest.importorskip("sgp4")
    sections = {
        "location": {"lat": 46.5, "lon": 7.0, "alt": 500},
        "satellites": {"tle_file": str(DATA / "sats.tle")},
    }
    ham = {"satellites": ["ISS", "NOSUCHSAT"], "min_elevation": 5}
    # Inside the element set's epoch (2026-12-10), so SGP4 stays accurate.
    now = 1797033600.0  # 2026-12-11 00:00 UTC
    passes, note = hamwx.predict_passes(SimpleNamespace(sections=sections), (46.5, 7.0), ham, now)
    assert passes and all(p["satellite"] == "ISS" for p in passes)
    assert all(p["max_elevation"] >= 5 and 0 < p["minutes"] < 15 for p in passes)
    assert [p["aos"] for p in passes] == sorted(p["aos"] for p in passes)
    assert "NOSUCHSAT" in note


def test_panel_references_match_the_docs():
    js = (Path(hamwx.__file__).parent / "static" / "hamwx.js").read_text()
    doc = (ROOT / "docs" / "ham-info.md").read_text()
    js_urls = re.findall(r'"(https://[^"]+)"\]', js)
    doc_urls = re.findall(r"\]\((https://[^)]+)\)", doc.split("## References", 1)[1])
    assert len(js_urls) >= 15 and js_urls == doc_urls


def test_magnetic_field_and_weather_in_the_snapshot(tmp_path):
    ext, c = _ext(tmp_path, magnetic_observatory="NGK")
    ext.update_spacewx()
    sw = c.get("/api/hamwx").json()["spacewx"]
    g = sw["geomag"]
    assert g["field"]["model"] == "WMM2025" and g["observatory"]["code"] == "NGK"
    assert g["solar_wind"]["speed"] > 0 and "dst" in g and "hp30" in g
    assert sw["weather"]["now"]["temp_c"] is not None and sw["weather"]["attribution"]


def test_a_move_reaches_the_panel_without_a_restart(tmp_path):
    from sdrbox import location

    manager = SimpleNamespace(settings=SimpleNamespace(location=(46.5, 7.0)))
    ext2 = hamwx.make_extension(
        SimpleNamespace(spacewx_dir=str(tmp_path / "s2"), spacewx_from_dir=str(FX)),
        SimpleNamespace(sections={}, stations={}),
        manager,
    )
    ext2.attach(manager)
    assert ext2.point() == (46.5, 7.0)
    manager.settings.location = (60.2, 24.9)
    for fn in location.listeners(manager):
        fn((60.2, 24.9))
    assert ext2.point() == (60.2, 24.9) and ext2._moved.is_set() and ext2._force.is_set()
    ext2.update_spacewx()
    assert ext2.spacewx["lat"] == 60.2
    assert ext2.spacewx["geomag"]["observatory"]["code"] == "NUR"

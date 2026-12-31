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

from sdrbox import hamwx, invent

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


def test_outlook_covers_the_bands_of_the_licence_country(tmp_path):
    sections = {"licence": {"country": "us"}, "regions": ["CH"]}
    ext, c = _ext(tmp_path, sections=sections, location=(40.71, -74.0))
    ext.update_spacewx()
    bands = c.get("/api/hamwx").json()["spacewx"]["bands"]
    assert bands["rules"] == "United States"
    assert next(r for r in bands["rows"] if r["band"] == "40 m")["edges"] == "7-7.3 MHz"
    # In another country only what both allow; without a position the licence alone.
    ext, c = _ext(tmp_path, sections=sections)
    ext.update_spacewx()
    bands = c.get("/api/hamwx").json()["spacewx"]["bands"]
    assert bands["rules"] == "United States and Switzerland"
    assert next(r for r in bands["rows"] if r["band"] == "40 m")["edges"] == "7-7.2 MHz"
    ext, c = _ext(tmp_path, sections=sections, location=None)
    ext.update_spacewx()
    assert c.get("/api/hamwx").json()["spacewx"]["bands"]["rules"] == "United States"


@pytest.mark.parametrize(
    "licence, classes, forty",
    [
        ({"country": "CH"}, "all licence classes (HB9, HB3)", True),
        ({"country": "CH", "class": "HB3"}, "licence class HB3", False),
        ({"country": "CH", "callsign": "HB3YYY"}, "licence class HB3", False),
        ({"country": "CH", "class": "HB9", "callsign": "HB3YYY"}, "licence class HB9", True),
        ({"country": "CH", "class": "--json"}, "all licence classes (HB9, HB3)", True),
    ],
)
def test_outlook_covers_the_bands_of_the_licence_class(tmp_path, licence, classes, forty):
    ext, c = _ext(tmp_path, sections={"licence": licence})
    ext.update_spacewx()
    snap = c.get("/api/hamwx").json()
    assert snap["spacewx_error"] is None
    bands = snap["spacewx"]["bands"]
    assert bands["classes"] == classes
    assert ("40 m" in {r["band"] for r in bands["rows"]}) == forty


@pytest.mark.parametrize(
    "sections,want",
    [
        ({}, None),
        ({"regions": ["FR"]}, "FR"),
        ({"regions": ["FR"], "licence": {"country": "CH"}}, "CH"),
        ({"regions": ["ITU2"]}, "ITU2"),
        ({"regions": ["ITU2"], "licence": {"country": "BR"}}, "BR"),
        ({"licence": {"country": "Swiss"}}, None),  # `sdrbox check` says so
        ({"regions": ["nowhere"]}, None),
        ({"licence": "CH"}, None),
    ],
)
def test_planner_country(sections, want):
    assert hamwx.planner_country(SimpleNamespace(sections=sections)) == want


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


def test_stop_ends_a_question_that_is_still_waiting_for_its_answer(tmp_path, monkeypatch):
    script = tmp_path / "slow" / "sdrdsp" / "panel.py"
    script.parent.mkdir(parents=True)
    (script.parent / "__init__.py").write_text("")
    script.write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(script.parents[1]))
    started, popen = [], invent.subprocess.Popen

    def kept(*args, **kwargs):
        started.append(popen(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(invent.subprocess, "Popen", kept)
    ext, _c = _ext(tmp_path)
    ext.start()
    try:
        for _ in range(200):
            if started:
                break
            time.sleep(0.05)
        assert started
    finally:
        t0 = time.monotonic()
        ext.stop()
        took = time.monotonic() - t0
        for proc in started:
            if proc.poll() is None:
                proc.kill()
    assert took < 4.5 and not ext._thread.is_alive() and len(started) == 1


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
    assert passes and all(p["satellite"] == "ISS" and p["norad"] == 25544 for p in passes)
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


def test_downlinks_require_explicit_request_and_current_pass(tmp_path, monkeypatch):
    ext, client = _ext(tmp_path, spacewx_from_dir=None)
    requests = []

    def lookup(norad):
        requests.append(norad)
        # Snapshots can still be read while the request is underway.
        assert ext.lock.acquire(blocking=False)
        ext.lock.release()
        if norad != 25544:
            raise LookupError("Catalogue temporarily unavailable.")
        return {"norad": norad, "downlinks": [{"freq": 145825000}]}

    monkeypatch.setattr(ext.catalogue, "lookup", lookup)
    ext.passes = [{"norad": 25544}, {"norad": 57166}]
    url = "/api/hamwx/downlinks/"
    assert client.get("/api/hamwx").json()["can_lookup_downlinks"]
    assert client.post("/api/hamwx/refresh").is_success
    assert client.get(url + "25544").status_code == 405
    assert client.post(url + "25545").status_code == 404
    assert not requests
    assert client.post(url + "25544").json()["downlinks"][0]["freq"] == 145825000
    assert client.post(url + "57166").status_code == 503
    ext.moved(None)
    assert client.post(url + "25544").status_code == 404
    assert requests == [25544, 57166]


@pytest.mark.parametrize(
    "settings",
    [
        {},
        {"spacewx_offline": True, "spacewx_from_dir": None},
        {"simulate": "demo", "spacewx_from_dir": None},
    ],
)
def test_saved_offline_and_simulated_passes_do_not_call_satnogs(tmp_path, monkeypatch, settings):
    ext, client = _ext(tmp_path, **settings)
    ext.passes = [{"norad": 25544}]
    monkeypatch.setattr(ext.catalogue, "lookup", lambda _: pytest.fail("unexpected lookup"))
    assert not client.get("/api/hamwx").json()["can_lookup_downlinks"]
    assert client.post("/api/hamwx/downlinks/25544").status_code == 403


def test_aprs_packets_are_counted_not_listed_by_kind(tmp_path):
    pytest.importorskip("sdrdsp.inventions.aprs")
    log = tmp_path / "packets.log"
    log.write_text(
        "[0.5] N0CALL-9>APRS,WIDE1-1:!4630.00N/00700.00E>Car\n"
        "[0.4] N0CALL-9>APRS,WIDE1-1:!4630.10N/00700.00E>Car\n"
        "[0.4] N0STA>APRS:>On the air\n"
    )
    stats = hamwx.radio_stats(tmp_path / "none", log, time.time())
    assert stats["aprs"] == {"stations": 2, "packets": 3}


def test_directory_snapshot_uses_the_same_recent_wspr_window(tmp_path, monkeypatch):
    from datetime import UTC, datetime

    pytest.importorskip("sdrdsp.inventions.wspr")
    log = tmp_path / "wspr.txt"
    log.write_text(
        "261214 0106  -5  0.0   14.097150  0  K1ABC FN42 37\n"
        "261212 0106  -5  0.0   14.097150  0  K2OLD FN42 37\n"
        "261215 0106  -5  0.0   14.097150  0  K3NEW FN42 37\n"
    )
    calls = set()
    stats = hamwx.radio_stats(
        log, tmp_path / "none", datetime(2026, 12, 14, 2, tzinfo=UTC).timestamp(), wspr_calls=calls
    )
    assert calls == {"K1ABC"} and stats["wspr"]["spots_24h"] == 1
    ext, client = _ext(tmp_path, rfmap_dir=str(tmp_path))
    snapshot = {"sites": [], "total": 0, "note": "No data"}
    monkeypatch.setattr(hamwx.hamlocal, "nearby", lambda *a, **kw: snapshot)
    ext.update_stats()
    assert client.get("/api/hamwx").json()["nearby"] == snapshot
    ext.moved(None)
    assert client.get("/api/hamwx").json()["nearby"] is None


def test_scan_list_download_and_hf_beacons(tmp_path):
    pytest.importorskip("sdrdsp.beacons")
    ext, client = _ext(tmp_path, rfmap_dir=str(tmp_path))
    empty = client.get("/api/hamwx/repeaters.csv")
    assert empty.status_code == 200 and empty.text.count("\n") == 1
    site = '{"name":"TEST-1","lat":46.51,"lon":7.01,"freq":145625000,"mode":"FM","input":145025000}'
    (tmp_path / "repeaters.json").write_text(f"[{site}]")
    ext.update_stats()
    got = client.get("/api/hamwx/repeaters.csv")
    assert got.headers["content-type"].startswith("text/csv")
    assert got.headers["content-disposition"] == 'attachment; filename="repeaters-chirp.csv"'
    assert "1,TEST-1,145.625000,-,0.600000," in got.text
    beacons = client.get("/api/hamwx").json()["beacons"]
    assert len(beacons["now"]) == 5 and beacons["beacons"][0]["call"] == "4U1UN"

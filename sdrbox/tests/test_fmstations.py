"""FM stations heard live: starting the finder on a radio, and the list it fills."""

import ast
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import callprefixes, fmstations, openwebrx
from sdrbox import config as cfg

ROOT = Path(__file__).resolve().parents[2]
NAME = "invent-fm-stations@hackrf"


@pytest.fixture
def box(example_config_path, tmp_path):
    settings = Settings(
        demo=True, data_dir=tmp_path / "data", sdrdsp_dir=str(ROOT), sdrdsp_python=sys.executable
    )
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        settings,
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    ext = fmstations.make_extension(None, m.config, m)
    app = FastAPI()
    ext.routes(app)
    m.message_store = Store(tmp_path / "messages.db")
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()


def _station(hz=97_700_000, name="SWISS A", pi="4001", **more):
    return {
        "frequency_hz": hz, "level_db": 30.0, "stereo": True, "pi": pi, "name": name,
        "type": "Pop music", "blocks_good": 1.0, "countries": ["CH"] if pi else [],
        "transmitter": None, "km": None, "bearing_deg": None, "at_least": False,
        "distant": False, **more,
    }  # fmt: skip


def _store(box, *stations, at=0.0, **more):
    box.manager.message_store.add(
        NAME,
        {"event": "invent", "name": "fm-stations", "freq": 98e6, "rate": 2.4e6,
         "result": {"stations": list(stations)}, **more},
        time.time() - at,
    )  # fmt: skip


def test_heard_stations_become_one_row_each(box):
    _store(box, _station(level_db=20.0), _station(98_300_000, "RNE 1", "E201"), at=30)
    _store(box, _station(name=None, level_db=31.0), at=20)
    res = box.get("/api/fm").json()
    assert res["scans"] == 2 and res["store"] and not res["capped"]
    a, b = res["stations"]
    assert (a["name"], a["heard"], a["level_db"]) == ("SWISS A", 2, 31.0)
    assert a["last"] - a["first"] == pytest.approx(10, abs=1)
    assert (b["name"], b["frequency_hz"]) == ("RNE 1", 98_300_000)
    assert res["latest"][NAME]["low_hz"] == pytest.approx(96.8e6)


def test_the_newest_scan_says_what_is_missing(box):
    def latest():
        got = box.get("/api/fm").json()["latest"][NAME]
        return {k: v for k, v in got.items() if k not in ("time", "low_hz", "high_hz")}

    _store(box, _station(), at=30, overflows=0, blocks_left_out=0)
    assert latest() == {}
    _store(box, _station(), at=20, overflows=3, lost_s=0.8, blocks_left_out=2)
    assert latest() == {"overflows": 3, "lost_s": 0.8, "blocks_left_out": 2}
    _store(box, _station(), at=15, overflows="<b>", lost_s=-1, blocks_left_out=True)
    assert latest() == {}
    # The scan of a recording has them in its result (sdrdsp/fmscan.py).
    _store(box, at=10, result={"stations": [_station()], "lost_s": 0.4})
    assert latest() == {"lost_s": 0.4}


def test_two_stations_can_share_a_frequency_at_different_times(box):
    far = {"countries": ["ES"], "km": 1100, "at_least": True, "distant": True}
    _store(box, _station(pi=None, name=None), at=50)  # same place, no name yet
    _store(box, _station(), at=40)
    _store(box, _station(name="RNE 1", pi="E201", **far), at=30)
    rows = box.get("/api/fm").json()["stations"]
    # The distant one first: it is the one that will be gone in an hour.
    assert [r["name"] for r in rows] == ["RNE 1", "SWISS A"]
    assert rows[0]["km"] == 1100 and rows[0]["distant"]


def test_the_register_that_knows_a_transmitter_is_named(box):
    known = {"transmitter": "Hill", "km": 12, "credit": "Transmitters: somebody, CC BY"}
    _store(box, _station(**known), at=30)
    _store(box, _station(), at=20)  # a later scan without the register
    (row,) = box.get("/api/fm").json()["stations"]
    assert (row["transmitter"], row["credit"]) == ("Hill", known["credit"])


def test_a_station_without_a_name_is_kept_until_it_has_one(box):
    _store(box, _station(pi=None, name=None), at=50)
    rows = box.get("/api/fm").json()["stations"]
    assert [(r["name"], r["pi"], r["heard"]) for r in rows] == [(None, None, 1)]


def test_the_list_has_a_limit(box, monkeypatch):
    monkeypatch.setattr(fmstations, "MAX_STATIONS", 2)
    _store(box, *(_station(90_000_000 + 200_000 * n, pi=f"40{n:02X}") for n in range(4)))
    res = box.get("/api/fm").json()
    assert len(res["stations"]) == 2 and res["capped"]


def test_results_of_another_version_do_not_break_the_list(box):
    _store(box, {"frequency_hz": "x"}, at=20)
    _store(box, _station(), at=10)
    assert len(box.get("/api/fm").json()["stations"]) == 1


def test_listen_starts_the_finder_and_refuses_other_bands(box):
    bad = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "145M"})
    assert bad.status_code == 422 and "87.5" in bad.json()["detail"]
    assert box.post("/api/fm/listen", json={"device": "nope"}).status_code == 404
    ok = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "101.5M"})
    assert ok.status_code == 200, ok.text
    run = box.get("/api/fm").json()["running"]
    assert [(r["station"], r["freq"]) for r in run] == [(NAME, 101_500_000)]
    assert box.ext.status() == {"monitoring": [NAME]}


def test_the_band_follows_the_country(box):
    config = box.manager.config
    config.sections.pop("regions", None)
    config.sections["licence"] = {"country": "JP", "callsign": "JA1XYZ"}
    res = box.get("/api/fm").json()
    assert res["default_hz"] == 82_000_000 and "from 76 to 99 MHz" in res["band"]
    bad = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "104M"})
    assert bad.status_code == 422 and "76 to 99" in bad.json()["detail"]
    config.sections["licence"] = {"country": "AU"}
    assert "from 87 to 108 MHz" in box.get("/api/fm").json()["band"]
    # Nobody said where the box is: every FM band is open, and the text says why.
    del config.sections["licence"]
    assert "Japan and Brazil from 76" in box.get("/api/fm").json()["band"]
    assert fmstations._centre("80M", config) == 80_000_000
    config.sections["licence"] = {"country": "CH"}
    with pytest.raises(ValueError, match=r"87\.5 to 108 MHz here"):
        fmstations._centre("80M", config)


def test_the_finder_is_told_whose_band_it_is(box, places):
    """Alone it would read the settings as they are now, and take the position's country."""
    config = box.manager.config
    config.sections.pop("regions", None)
    config.sections["location"] = {"lat": 46.5, "lon": 7.0}
    assert fmstations._told(config) is None  # nobody knows
    config.sections["licence"] = {"country": "JP"}
    assert fmstations._told(config) == {"country": "JP"}
    ok = box.post("/api/fm/listen", json={"device": "hackrf", "freq": "81M"})
    assert ok.status_code == 200, ok.text
    assert box.manager.quick[NAME].extra["set"] == {"country": "JP"}


def test_the_bands_are_those_of_sdrdsp():
    """Neither package imports the other: read as text, as sdrbox has no numpy."""
    tree = ast.parse((ROOT / "sdrdsp/broadcastbands.py").read_text(encoding="utf-8"))
    said = {
        n.target.id: ast.literal_eval(n.value)
        for n in tree.body
        if isinstance(n, ast.AnnAssign) and n.target.id in ("FM", "FM_REGION")
    }
    assert len(said) == 2 and fmstations.ANYWHERE[0] == min(low for low, _ in said["FM"].values())
    for code in callprefixes.KNOWN:
        config = cfg.Config({}, {}, sections={"licence": {"country": code}})
        want = said["FM"].get(code) or said["FM_REGION"][callprefixes.itu_region(code)]
        assert fmstations.band(config) == want, code
        assert openwebrx.section_for(config).profiles["fm"].high == want[1] * 1e6


def test_without_a_store_the_panel_says_so(box):
    del box.manager.message_store
    res = box.get("/api/fm").json()
    assert res["store"] is False and res["stations"] == []

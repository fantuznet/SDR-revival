"""Whose frequencies count: `regions:`, the position, the licence, and when a change counts."""

import io
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.invent import PanelError
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import openwebrx, regions, rfmap, txguard

ROOT = Path(__file__).resolve().parents[2]
RULE = ROOT / "tests" / "listening.yaml"
BERN, TOKYO, NEW_YORK = (46.95, 7.45), (35.68, 139.69), (40.7, -74.0)


def at(place, **sections):
    return {**sections, "location": {"lat": place[0], "lon": place[1]}}


def conf(**sections):
    return cfg.Config({}, {}, sections=sections)


@pytest.fixture
def world(places):
    places.update({BERN: "CH", TOKYO: "JP", NEW_YORK: "US"})
    return places


# -- the rule ------------------------------------------------------------------


@pytest.mark.checkout
def test_the_dashboard_has_the_rule_of_sdrdsp(places):
    """The same table is read by tests/test_localbands.py for sdrdsp by hand."""
    for case in yaml.safe_load(RULE.read_text(encoding="utf-8")):
        c = cfg.parse({"devices": {}, "stations": {}, **(yaml.safe_load(case["file"]) or {})})
        if place := (c.sections.get("location")):
            places[place["lat"], place["lon"]] = case["there"]
        assert regions.receiving(c)["country"] == case["want"], case["file"]


def test_a_swiss_box_in_tokyo_listens_on_japanese_frequencies(world):
    """It listened on European ones, while sdrdsp by hand took the Japanese."""
    c = conf(**at(TOKYO, licence={"country": "CH", "callsign": "HB9XYZ"}))
    p = regions.plan(c)
    assert (p.country, p.itu_region, p.origin) == ("JP", 3, "position")
    assert regions.aprs_hz(c) == 144_660_000 and regions.fm_band(c) == (76e6, 99e6)
    assert "pmr446" not in openwebrx.section_for(c).profiles
    # What the owner wrote is the first word, and the outlines are not even asked.
    world.clear()
    p = regions.plan(conf(**at(TOKYO, regions=["CH"])))
    assert (p.country, p.itu_region, p.origin) == ("CH", 1, "regions")
    assert regions._countries == {TOKYO: ("JP", "")}


def test_a_country_that_cannot_be_found_out_is_said_and_asked_once(monkeypatch):
    asked = []

    def broken(place):
        asked.append(place)
        raise PanelError("sdrdsp took longer than 30 s and was stopped")

    monkeypatch.setattr(regions, "_ask", broken)
    c = conf(**at(TOKYO, licence={"country": "CH"}))
    for _ in range(3):
        p = regions.plan(c)
        assert (p.country, p.origin) == ("CH", "licence") and "took longer" in p.trouble
    assert asked == [TOKYO]
    assert "position is not known: sdrdsp took longer" in regions.said(c)["now"]


def test_only_so_many_places_are_remembered(monkeypatch):
    asked = []
    monkeypatch.setattr(regions, "_ask", lambda place: asked.append(place) or "CH")
    for i in range(regions.MOST_PLACES + 5):
        assert regions.country_at((46.0, i / 100)) == ("CH", "")
    assert len(regions._countries) == regions.MOST_PLACES
    regions.country_at((46.0, (regions.MOST_PLACES + 4) / 100))
    assert len(asked) == regions.MOST_PLACES + 5


@pytest.mark.checkout
def test_sdrdsp_answers_for_a_place(monkeypatch):
    monkeypatch.undo()  # the real one
    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)
    monkeypatch.setenv("SDRBOX_SDRDSP_DIR", str(ROOT))
    assert regions._ask(TOKYO) == "JP" and regions._ask((43.9, 8.9)) == "IT"  # off Genoa
    assert regions._ask((30.0, -40.0)) is None
    with pytest.raises(PanelError):
        regions._ask((95.0, 0.0))


# -- a running box ---------------------------------------------------------------

RAW = {
    "devices": {"air": {"match": {"driver": "airspy"}}},
    "stations": {"wide": {"device": "air", "run": "openwebrx", "profiles": ["aprs", "fm", "2m"]}},
    "licence": {"country": "CH"},
}


def running(raw):
    return Manager(
        cfg.parse(raw), SimulatedBackend(DEMO_DEVICES), Settings(demo=True),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )  # fmt: skip


def heard(m):
    section = openwebrx.section_for(m.config)
    return (
        m.settings.country, m.settings.deemphasis_us, section.profiles, section.deemphasis_us,
        section.rbds, regions.features(m.config), regions.fm_band(m.config),
        txguard.station_ranges(m.config.stations["wide"], m.config),
    )  # fmt: skip


@pytest.mark.parametrize("start", [at(BERN), {}])
def test_a_new_position_changes_no_frequency_until_the_next_start(world, start):
    m = running({**RAW, **start})
    events = []
    m.subscribe("stopped", lambda station: events.append(station))
    m.start_station("wide")
    before = heard(m)
    assert m.settings.country == "CH" and regions.said(m.config)["after_restart"] == ""
    for place in (TOKYO, NEW_YORK):
        assert m.reload(cfg.parse({**RAW, **at(place)})) == {}
        assert m.settings.location == place and heard(m) == before and not events
    said = regions.said(m.config)
    assert "Switzerland (CH)" in said["now"]
    assert said["after_restart"] == (
        "The receivers stay on the frequencies of Switzerland (CH) until sdrbox restarts. "
        "Then those of USA (US) count."
    )
    # Other edits, and the way back, do not change that either.
    edited = cfg.parse({**RAW, **at(NEW_YORK)})
    m.reload(replace(edited, sections={**edited.sections, "remotes": {}}))
    assert heard(m) == before
    m.reload(cfg.parse({**RAW, **start}))
    assert regions.said(m.config)["after_restart"] == ""
    # The next start.
    m = running({**RAW, **at(NEW_YORK)})
    assert (m.settings.country, m.settings.deemphasis_us) == ("US", 75)
    assert "the position is there" in regions.said(m.config)["now"]


def test_the_clock_setting_keeps_the_country(world):
    c = cfg.parse({**RAW, **at(TOKYO)})
    before = regions.settled(cfg.parse({**RAW, **at(BERN)}))
    assert regions.plan(regions.settled(c, before)).country == "CH"
    assert regions.plan(regions.settled(regions.settled(c, before), before)).country == "CH"


def test_regions_in_the_file_count_at_once_for_the_bands(world):
    """The owner's word, as before: OpenWebRX+ follows the file, with treble and RDS."""
    m = running({**RAW, **at(BERN)})
    bridge = openwebrx.Bridge(m, m.config, replace(openwebrx.section_for(m.config), restart=None))
    m.subscribe("reloaded", bridge._on_reload)
    assert (bridge.bridge.deemphasis_us, bridge.bridge.rbds) == (50, False)
    m.reload(cfg.parse({**RAW, **at(BERN), "regions": ["US"]}))
    assert (bridge.bridge.deemphasis_us, bridge.bridge.rbds) == (75, True)
    assert "pmr446" not in bridge.bridge.profiles and "pmr446" in bridge.bridge.elsewhere


def fm_box():
    def station(device, **more):
        return {"device": device, "run": "sdrdsp", "command": "rx", "freq": "98M", **more}

    raw = {
        "devices": {n: {"match": {"driver": n}} for n in ("airspy", "hackrf", "bladerf", "rtlsdr")},
        "stations": {
            "fm": station("airspy", mode="wbfm"),
            "own": station("hackrf", mode="wbfm", deemphasis=50),
            "voice": station("bladerf", mode="nbfm"),
            "idle": station("rtlsdr", mode="wbfm"),
        },
    }
    m = running(raw)
    for name in ("fm", "own", "voice"):
        m.start_station(name)
    return m, raw


def test_a_running_fm_station_that_keeps_its_treble_is_told():
    """It takes the 50 or 75 µs of the country when it starts, and nothing said so."""
    m, raw = fm_box()
    try:
        job = m.supervisor.get("fm")
        assert m.reload(cfg.parse({**raw, "regions": ["CH"]})) == {}
        got = m.reload(cfg.parse({**raw, "regions": ["US"]}))
        assert got == {"fm": "keeps the treble for 50 µs until its next start, then 75 µs"}
        assert m.supervisor.get("fm") is job
        # One that the same edit starts again has the new one at once.
        raw["stations"]["fm"]["freq"] = "99M"
        assert m.reload(cfg.parse({**raw, "regions": ["CH"]})) == {"fm": "restarted"}
    finally:
        m.shutdown()


# -- what an owner has set ---------------------------------------------------------


def test_a_band_that_a_station_names_is_kept_where_it_does_not_exist(world):
    """After an update a Japanese station with `profiles: [pmr446]` lost its whole radio:
    "unknown profile"."""
    raw = {**RAW, **at(TOKYO)}
    raw["stations"] = {"wide": {**RAW["stations"]["wide"], "profiles": ["2m", "pmr446", "pmr"]}}
    c = cfg.parse(raw)
    bridge = openwebrx.section_for(c)
    st, spec = c.stations["wide"], c.devices["air"]
    entry, warnings = openwebrx.render_device(st, spec, None, bridge)
    assert set(entry["profiles"]) >= {"2m", "pmr446"}
    assert [w for w in warnings if "this country has no PMR446" in w and "'pmr446'" in w]
    assert openwebrx.CATALOGUE["pmr446"] in openwebrx.reachable(st, spec, bridge)
    assert (446_000_000, 446_200_000) in txguard.station_ranges(st, c)
    # A group has only what is there, and a name that nobody knows is still a mistake.
    raw["stations"] = {"wide": {**RAW["stations"]["wide"], "profiles": ["all"]}}
    entry, warnings = openwebrx.render_device(cfg.parse(raw).stations["wide"], spec, None, bridge)
    assert "pmr446" not in entry["profiles"] and "PMR446" not in str(warnings)
    with pytest.raises(openwebrx.RenderError, match="unknown profile 'nope'"):
        openwebrx.render_device(replace(st, profiles=("nope",)), spec, None, bridge)


def test_an_own_profile_changes_a_band_that_does_not_exist_there(world):
    own = {"profiles": {"pmr446": {"start_freq": "446.1M"}}}
    found = openwebrx.section_for(conf(**at(TOKYO, openwebrx=own))).profiles["pmr446"]
    assert (found.start_freq, found.low) == (446_100_000, openwebrx.CATALOGUE["pmr446"].low)


# -- where it is said ----------------------------------------------------------------


def test_the_command_says_whose_frequencies_count(world, tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump({**RAW, **at(TOKYO)}))
    out = io.StringIO()
    assert main(["--config", str(path), "regions"], out) == 0
    assert "Receiving on the frequencies of Japan (JP): the position is there." in out.getvalue()


def test_the_dashboard_says_it_after_a_new_position(world, tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    path = tmp_path / "stations.yaml"
    path.write_text(yaml.safe_dump({**RAW, **at(BERN)}))
    c = cfg.load(path)
    m = Manager(c, SimulatedBackend(DEMO_DEVICES), Settings(demo=True, data_dir=tmp_path))
    args = SimpleNamespace(allow_edit=False, config=str(path), lock_location=False)
    app = FastAPI()
    for module in (rfmap, regions):
        module.make_extension(args, c, m).routes(app)
    client = TestClient(app)
    here = client.get("/api/location").json()["receiving"]
    assert here["now"].startswith("Receiving on the frequencies of Switzerland (CH)")
    assert here["after_restart"] == ""
    r = client.put("/api/location", json={"lat": TOKYO[0], "lon": TOKYO[1]})
    assert r.status_code == 200, r.text
    assert "Then those of Japan (JP) count." in r.json()["receiving"]["after_restart"]
    plan = client.get("/api/regions").json()["plan"]
    assert (plan["country"], plan["origin"]) == ("CH", "position")
    assert "Japan (JP)" in plan["after_restart"]
    assert client.delete("/api/location").json()["receiving"]["after_restart"] == ""

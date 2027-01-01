"""Weather satellites: the list, which signal a recording holds, timetables, the panel.
Orbits and places are made up."""

import io
import json
import math
import sys
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.cli import main as cli
from sdrbox.satpass import Location
from sdrbox.satplan import Choices
from sdrbox.scheduler import ScheduleError, Scheduler, parse_schedules

from sdrbox import config as cfg
from sdrbox import satpass, satpictures, weathersats

HERE = Location(47.0, 8.0, 400)
T0 = datetime(2026, 12, 10, 6, 0, tzinfo=UTC)


def conf(schedule: dict, freq="1691M", run="recorder", **device):
    return cfg.parse({
        "location": {"lat": 47.0, "lon": 8.0, "alt": 400},
        "devices": {"dish": {"match": {"driver": "airspy", "serial": "1"}, **device}},
        "stations": {"geo": {"device": "dish", "run": run, "freq": freq, "rate": "2.5M",
                             "autostart": False}},
        "schedules": {"geo": {"station": "geo", **schedule}},
    })  # fmt: skip


def test_the_list_holds_together():
    sats, checked = weathersats.load()
    assert checked.year >= 2026 and len({s.norad for s in sats}) == len(sats)
    for s in sats:
        assert s.state in weathersats.STATES and s.source.startswith("https://"), s.name
        assert (s.state == "out") != bool(s.downlinks), s.name
        assert s.state != "off" or s.since, s.name
        for d in s.downlinks:
            # A receiver that hears the whole signal needs that many samples a second.
            assert d.service.rate >= 0.9 * d.service.width, d.service.key
            assert (d.freq > 1e9) == bool(d.service.dish), s.name
            assert bool(d.every) == (s.lon is not None), s.name
            assert weathersats.service(d.service.pipeline) == d.service
    assert weathersats.service("other") is None


@pytest.mark.parametrize("raw", ["00:42", "0:42 every 3h", "00:42 every 25h", "00:42 every 0h"])
def test_a_bad_timetable_is_refused(raw):
    with pytest.raises(weathersats.WeatherError):
        weathersats._times(raw)


def test_names():
    find = weathersats.find
    assert find("METEOR-M2 4") is find("Meteor-M N2-4") is find("meteor m2-4")
    assert find("NOAA 19").norad == 33591 and find("ISS") is None
    assert satpass.catalogue_number("METEOR-M2-3") == weathersats.numbers()["METEOR-M2-3"]
    named = weathersats.in_text
    assert named("20261226T034010Z_airspy_1701.3000MHz_metop-b").name == "METOP-B"
    assert named("20261226T034010Z_airspy_137.9000MHz_meteor-m2-4_reduced").name == "METEOR-M2-4"
    assert named("NOAA 19 at 20240601.wav").name == "NOAA-19"
    assert named("meteor-m2-40") is None and named("laws") is None


@pytest.mark.parametrize(
    ("name", "freq", "pipeline"),
    [
        ("METEOR-M2-4", None, "meteor_m2-x_lrpt"),
        ("METEOR-M2-4", 137.1e6, "meteor_m2-x_lrpt"),
        ("METEOR-M2-3", 1700e6, "meteor_hrpt"),
        ("METEOR-M2-3", 1705.2e6, "meteor_hrpt"),
        ("METOP-C", 1701.3e6, "metop_ahrpt"),
        ("METOP-C", 1707e6, "metop_ahrpt"),
        ("METOP-C", 137.9e6, None),
        ("AWS", 1707e6, "aws_pfm"),
        ("NOAA-19", 137.1e6, "noaa_apt"),
        ("NOAA-20, NOAA-21", None, None),
        ("ISS", 145.8e6, None),
    ],
)
def test_the_frequency_says_which_signal_it_is(name, freq, pipeline):
    assert satpictures.pipeline_for(name, freq) == pipeline


def test_the_time_tells_two_broadcasts_on_one_frequency_apart():
    def at(h, m):
        return satpictures.pipeline_for("ELEKTRO-L3", 1691e6, T0.replace(hour=h, minute=m))

    assert at(6, 11) == at(6, 12) == at(6, 20) == "elektro_hrit"
    assert at(6, 41) == at(6, 42) == at(9, 50) == "elektro_lrit"
    how = satpictures.parse(True, "ELEKTRO-L3", 1691e6, T0.replace(minute=41))
    assert how == satpictures.Decode("elektro_lrit", None, 441e3)


def test_where_a_satellite_that_stands_still_is():
    up, az = weathersats.direction(8.0, HERE)
    assert az == pytest.approx(180, abs=0.01) and 35 < up < 37
    up, az = weathersats.direction(-14.5, HERE)
    assert (round(up), round(az)) == (32, 210)
    assert weathersats.direction(-150, HERE)[0] < 0
    # The Point page asks the same of an orbit.
    still = weathersats.Still(weathersats.find("ELEKTRO-L3"))
    for hours in (0, 7.3, 19):
        t = T0 + timedelta(hours=hours)
        got = satpass.look_angles(still.teme(t), HERE, t)
        assert got == pytest.approx((up, az), abs=0.01)


def test_the_point_page_follows_it_and_knows_its_signals():
    from sdrbox import pointing

    still = weathersats.Still(weathersats.find("ELEKTRO-L3"))
    got = pointing.pass_view("ELEKTRO-L3", still, HERE, T0)
    assert got["slow"] and got["track"][0][1] == pytest.approx(209.5, abs=0.5)
    assert abs(got["track"][0][4]) < 0.01  # no Doppler shift
    first, *more = weathersats.signals("ELEKTRO-L3")
    assert first["freq"] == 1693e6 and [g["name"] for g in more] == ["LRIT", "HRIT"]
    assert weathersats.signals("NOAA-19") == [] == weathersats.signals("ISS")


def test_a_dish():
    got = weathersats.dish(80)
    assert got["beam_deg"] == pytest.approx(15.4, abs=0.1) and 20 < got["gain_dbi"] < 21
    assert got["helix"]["inner_mm"] == pytest.approx(56, abs=0.5)
    # 1 dB less at that angle: the beam falls by 12 dB * (off / width)^2.
    assert 12 * (got["off_1db_deg"] / got["beam_deg"]) ** 2 == pytest.approx(1, abs=0.05)
    assert weathersats.dish(160)["gain_dbi"] - got["gain_dbi"] == pytest.approx(6, abs=0.1)
    for bad in ((5, 1.7e9), (80, 137e6), (math.nan, 1.7e9)):
        with pytest.raises(weathersats.WeatherError):
            weathersats.dish(*bad)


# -- schedules -------------------------------------------------------------------------


def planned(config, chosen=None, hours=6):
    sch = Scheduler(config, clock=lambda: T0, tz=UTC, elements=SimpleNamespace(
        orbits=lambda names: {}, errors=[]))  # fmt: skip
    if chosen:
        sch.chosen = chosen
    return sch, [(f"{r.start:%H:%M}", f"{r.end:%H:%M}", r.status) for r in
                 sch.plan(T0, timedelta(hours=hours))]  # fmt: skip


def test_a_satellite_that_stands_still_is_recorded_by_its_timetable():
    sch, runs = planned(conf({"satellites": ["ELEKTRO-L3"]}))
    assert runs == [
        ("06:11", "06:19", "planned"), ("06:41", "06:54", "planned"),
        ("09:11", "09:19", "planned"), ("09:41", "09:54", "planned"),
    ]  # fmt: skip
    assert sch.errors == []
    run = sch.plan(T0)[0]
    assert run.satellite == "ELEKTRO-L3" and run.file_label() == "elektro-l3"
    assert run.max_elevation == pytest.approx(31.7, abs=0.2)
    _, runs = planned(conf({"satellites": ["ELEKTRO-L3"], "services": "lrit"}))
    assert [r[0] for r in runs] == ["06:41", "09:41"]


def test_one_that_is_too_low_says_so():
    sch, runs = planned(conf({"satellites": ["ELEKTRO-L3"], "min_elevation": 40}))
    assert runs == [] and "stands only 31.7° high" in " ".join(sch.errors)


def test_a_dish_turned_by_hand_records_only_chosen_passes():
    config = conf({"satellites": ["ELEKTRO-L3"], "passes": "chosen"})
    assert planned(config)[1] == []
    wanted = T0.replace(hour=9, minute=41)
    sch, runs = planned(config, lambda s, p: True if p.aos == wanted else None)
    assert runs == [("09:41", "09:54", "planned")]
    assert sch.plan(T0)[0].picked
    # And of a schedule that records all, one can be left out.
    _, runs = planned(
        conf({"satellites": ["ELEKTRO-L3"]}), lambda s, p: False if p.aos == wanted else None
    )
    assert [r[0] for r in runs] == ["06:11", "06:41", "09:11"]


def test_a_chosen_pass_goes_to_the_dish_and_not_to_the_schedule_beside_it():
    """Meteor-M sends on 137 MHz and on 1.7 GHz, and one radio cannot take both."""
    doc = {
        "location": {"lat": 47.0, "lon": 8.0},
        "devices": {"dish": {"match": {"driver": "airspy", "serial": "1"}}},
        "stations": {
            n: {"device": "dish", "run": "recorder", "freq": f, "rate": "2.5M", "autostart": False}
            for n, f in (("lrpt", "137.9M"), ("hrpt", "1700M"))
        },
        "schedules": {
            "all": {"station": "lrpt", "satellites": ["METEOR-M2-4"], "priority": 10},
            "dish": {"station": "hrpt", "satellites": ["METEOR-M2-4"], "passes": "chosen"},
        },
    }
    lines = (
        "1 59051U 24039A   26344.25000000  .00000000  00000-0  00000-0 0  9990",
        "2 59051  98.7000  40.0000 0001000  90.0000 270.0000 14.21500000    00",
    )
    orbit = satpass.Orbit.from_tle("METEOR-M2-4", *lines)
    source = SimpleNamespace(orbits=lambda names: {"METEOR-M2-4": orbit}, errors=[])
    sch = Scheduler(cfg.parse(doc), clock=lambda: T0, tz=UTC, elements=source)
    runs = sch.plan(T0, timedelta(hours=12))
    assert len(runs) >= 2 and {(r.schedule, r.status) for r in runs} == {("all", "planned")}
    wanted = runs[1].start
    sch.chosen = lambda s, p: True if abs(p.aos - wanted) < timedelta(minutes=2) else None
    got = [(r.schedule, r.status) for r in sch.plan(T0, timedelta(hours=12))]
    assert got.count(("dish", "planned")) == 1 and got.count(("all", "skipped")) == 1
    watch = weathersats.Watch(None, SimpleNamespace(scheduler=sch))
    assert watch.schedule_of(weathersats.find("METEOR-M2-4"))[0].name == "dish"


@pytest.mark.parametrize(
    ("schedule", "why"),
    [
        ({"satellites": ["ELEKTRO-L3"], "services": ["hrpt"]}, "unknown hrpt"),
        ({"satellites": ["METOP-B"], "services": ["lrit"]}, "stand still"),
        ({"satellites": ["METOP-B"], "passes": "some"}, "all or chosen"),
    ],
)
def test_schedules_that_make_no_sense(schedule, why):
    with pytest.raises(ScheduleError, match=why):
        parse_schedules(conf(schedule))


def test_a_satellite_that_is_switched_off_is_mentioned(caplog):
    parse_schedules(conf({"satellites": ["NOAA-19"]}, freq="137.1M"))
    assert "NOAA-19 is switched off" in caplog.text


# -- the panel ---------------------------------------------------------------------------


@pytest.fixture
def web(tmp_path):
    config = conf({"satellites": ["ELEKTRO-L3"], "passes": "chosen"})
    sch = Scheduler(config, clock=lambda: datetime.now(UTC))
    choices = Choices(tmp_path / "chosen.json", lambda: datetime.now(UTC))
    sch.chosen = lambda s, p: choices.get(p.satellite, p.aos)
    radio = SimpleNamespace(
        spec=SimpleNamespace(match={"driver": "airspy"}, options={}, upconverter=0), device=None
    )
    stick = SimpleNamespace(
        spec=SimpleNamespace(match={"driver": "rtlsdr"}, options={}, upconverter=0), device=None
    )
    manager = SimpleNamespace(
        scheduler=sch, satellite_choices=choices, resolved={"dish": radio, "stick": stick},
        settings=SimpleNamespace(demo=False), subscribe=lambda *a: None,
    )  # fmt: skip
    ext = weathersats.make_extension(None, config, manager)
    ext.attach(manager)
    ext.watch.elements = SimpleNamespace(orbits=lambda names: {}, errors=[])
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, manager=manager, watch=ext.watch)


def test_the_panel_lists_and_chooses(web):
    def elektro():
        got = web.client.get("/api/weathersats").json()
        return got, next(s for s in got["satellites"] if s["name"] == "ELEKTRO-L3")

    got, sat = elektro()
    assert got["place"] and got["error"] is None and not got["pointing"]
    assert sat["schedule"] == "geo" and sat["still"]["azimuth"] == pytest.approx(209.5, abs=0.5)
    assert sat["downlinks"][0]["times"][:2] == ["00:42", "03:42"]
    assert len(sat["passes"]) == 12 and not any(p["record"] for p in sat["passes"])
    metop = next(s for s in got["satellites"] if s["name"] == "METOP-B")
    airspy, rtl = metop["downlinks"][0]["radios"]
    assert airspy["ok"] and "2.4 MS/s at most" in rtl["why"]
    assert metop["passes"] == [] and metop["schedule"] is None

    def ask(record, start=sat["passes"][1]["start"], name="ELEKTRO-L3"):
        body = {"satellite": name, "start": start, "record": record}
        return web.client.post("/api/weathersats/choose", json=body)

    assert ask(True).json() == {"ok": True}
    p = elektro()[1]["passes"][1]
    assert p["record"] and p["status"] == "planned"
    assert ask(False).status_code == 200
    assert not elektro()[1]["passes"][1]["record"]
    assert web.manager.satellite_choices.items == []  # back to what the schedule does
    for bad in (ask(True, "soon"), ask(True, "2020-01-01T00:00:00+00:00"), ask(True, name="ISS"),
                ask(True, name="METOP-B")):  # fmt: skip
        assert bad.status_code == 409


def test_leaving_out_a_pass_of_a_schedule_that_records_all(web):
    web.manager.scheduler.schedules = parse_schedules(conf({"satellites": ["ELEKTRO-L3"]}))
    web.manager.scheduler.by_name = {s.name: s for s in web.manager.scheduler.schedules}
    start = web.watch.rows([])["satellites"][5]["passes"][2]["start"]
    web.watch.choose("ELEKTRO-L3", start, False)
    p = web.watch.rows([])["satellites"][5]["passes"][2]
    assert (p["record"], p["why"]) == (False, "left out by hand")
    web.watch.choose("ELEKTRO-L3", start, True)
    assert web.watch.rows([])["satellites"][5]["passes"][2]["record"]
    assert web.manager.satellite_choices.items == []


def test_without_a_place_the_list_still_shows(web):
    web.watch.reload(cfg.parse({}))
    got = web.client.get("/api/weathersats").json()
    assert not got["place"] and "position" in got["error"]
    assert all(s["passes"] == [] for s in got["satellites"])


def test_passes_come_from_the_orbits(web):
    pytest.importorskip("sgp4")
    # A made-up orbit like MetOp's: 820 km high, over the poles.
    lines = (
        "1 38771U 12049A   26344.25000000  .00000000  00000-0  00000-0 0  9990",
        "2 38771  98.7000  40.0000 0001000  90.0000 270.0000 14.21500000    00",
    )
    orbit = satpass.Orbit.from_tle("METOP-B", *lines)
    web.watch._orbits = {"METOP-B": orbit}
    found = web.watch.passes(weathersats.find("METOP-B"), HERE, T0)
    assert 3 <= len(found) <= 9
    assert all(p["max_elevation"] >= weathersats.MIN_UP and p["end"] > p["start"] for p in found)


# -- the command -----------------------------------------------------------------------------


def run(*argv):
    out = io.StringIO()
    return cli(list(argv), out=out), out.getvalue()


def test_the_command(tmp_path):
    code, text = run("weathersats")
    assert code == 0 and "1701.3" in text and "switched off since 2025-08-13" in text
    code, text = run("weathersats", "dish", "60")
    assert code == 0 and "METOP-B" in text and "too small" in text and "wound to the left" in text
    assert run("weathersats", "dish", "2")[0] == 2
    stations = tmp_path / "stations.yaml"
    stations.write_text(json.dumps({"location": {"lat": 47, "lon": 8}}))
    empty = tmp_path / "orbits.txt"
    empty.write_text("")
    code, text = run(
        "--config", str(stations), "weathersats", "passes", "--tle-file", str(empty), "--utc"
    )
    assert code == 0 and text.count("ELEKTRO-L3") >= 15, text
    stations.write_text("{}")
    assert run("--config", str(stations), "weathersats", "passes")[0] == 2


def test_the_self_test_says_what_is_missing(monkeypatch):
    monkeypatch.setattr(satpictures.shutil, "which", lambda name: None)
    code, text = run("weathersats", "test", "metop")
    assert code == 2 and "not installed" in text
    assert run("weathersats", "test", "gps")[0] == 2


def test_the_self_test_counts_frames(monkeypatch):
    """With a stand-in for SatDump that writes frames without looking at the signal."""
    pytest.importorskip("numpy")
    seen = []

    def decode(self, note):
        meta = self.data / note["recording"]
        seen.append((note["how"]["pipeline"], satpictures.describe(meta)[1]))
        return {**note, "state": "empty", "frames": 7}

    monkeypatch.setenv("SDRBOX_SDRDSP_PYTHON", sys.executable)  # it has numpy
    monkeypatch.setattr(satpictures, "satdump", lambda: "satdump")
    monkeypatch.setattr(satpictures.Decoder, "decode", decode)
    monkeypatch.setitem(weathersats.TESTS, "lrit", ("ELEKTRO-L3", 0.05))
    monkeypatch.setitem(weathersats.TESTS, "hrit", ("ELEKTRO-L3", 0.05))
    code, text = run("weathersats", "test", "lrit", "hrit")
    assert code == 0, text
    assert text.count("7 frames") == 2 and text.count("works") == 2
    assert seen == [("elektro_lrit", 2.5e6), ("elektro_hrit", 2.5e6)]


def test_a_pass_without_a_signal_names_the_second_frequency():
    say = weathersats.elsewhere
    assert "METOP-B sends on 1707 MHz at times" in say("METOP B", "metop_ahrpt", 1701.3e6)
    assert "on 1701.3 MHz" in say("METOP-B", "metop_ahrpt", 1706.5e6)  # tuned beside it
    assert "on 137.1 MHz" in say("METEOR-M2-4", "meteor_m2-x_lrpt", 137.9e6)
    assert say("AWS", "aws_pfm", 1707e6) == ""  # it has one
    assert say("METOP-B", "metop_ahrpt", 0) == say("NOBODY", "metop_ahrpt", 1.7e9) == ""

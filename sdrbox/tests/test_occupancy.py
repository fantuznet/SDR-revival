"""Band occupancy: the lines of the job, what is kept by the hour, and the answers."""

import base64
import dataclasses
import json
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.clocks import Ahead
from sdrbox.commands import Settings
from sdrbox.config import Station
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.occupancy import (
    FULL,
    NOBODY,
    Band,
    History,
    Occupancy,
    OccupancyError,
    answer,
    read_line,
    share,
)  # fmt: skip
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import gain, occupancy, occupancydemo, scheduler, sdrdsp_jobs, txguard

NOW = 1_800_001_800.0  # the middle of an hour, nowhere near a change of the clocks
HOUR = int(NOW // 3600)
BAND = Band("rtl", 144_000_000, 12_500, 5)
LINE = {
    "event": "occupancy", "first": 144_000_000, "step": 12_500, "threshold": 6.0, "look_s": 0.1,
    "gain": 30.0, "t": NOW, "seconds": 60.0, "looked": [100, 100, 100, 0, 100],
    "on": [0, 50, 1, 0, 100], "level": [2, 20, 9, 0, 33], "noise_dbfs_hz": -120.0,
}  # fmt: skip


def sums(**more):
    return read_line({**LINE, **more})[1]


def cells(row):
    return list(base64.b64decode(row))


@pytest.fixture
def history(tmp_path):
    h = History(tmp_path / "occupancy.db")
    yield h
    h.close()


# -- the station ------------------------------------------------------------------------


def station(**more):
    return {"run": "sdrdsp", "command": "occupancy", "span": "144M:146M", **more}


def test_the_station_becomes_a_receive_only_command(tmp_path):
    conf = cfg.parse({
        "devices": {"rtl": {"match": {"driver": "rtlsdr"}}},
        "stations": {"band": {"device": "rtl", "gain": 20, **station(channel="25k", every=120)}},
    })  # fmt: skip
    st = conf.stations["band"]
    dev = next(d for d in SimulatedBackend(DEMO_DEVICES).enumerate() if d.driver == "rtlsdr")
    argv = sdrdsp_jobs.build(st, dev, conf.devices["rtl"], Settings(data_dir=tmp_path))
    at = argv.index("occupancy")
    assert "--leased" in argv and argv[argv.index("--gain") + 1] == "20"
    wanted = ["--span", "144000000:146000000", "--channel", "25000", "--every", "120"]
    assert " ".join(wanted) in " ".join(argv[at:])
    # The guard knows the band and half a sample rate beyond, the gain search its middle.
    ((low, high),) = txguard.station_ranges(st, conf)
    assert low < 143.5e6 and high > 146.5e6
    assert gain.station_freq(st, conf) == 145e6


@pytest.mark.parametrize(
    ("more", "why"),
    [
        ({"span": "146M:144M"}, "span: LOW:HIGH"),
        ({"span": None}, "span: LOW:HIGH"),
        ({"channel": "10"}, "channel is 1k to 10M"),
        ({"every": 1}, "every is 5 to 600"),
        ({"threshold": 90}, "threshold is 3 to 40"),
        ({"freq": "145M"}, "not freq"),
    ],
)
def test_a_station_that_cannot_work_is_refused(more, why):
    with pytest.raises(ValueError, match=why):
        sdrdsp_jobs.validate(station(**more))


def test_both_sides_have_the_same_limits():
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        there = pytest.importorskip("sdrdsp.occupancy")
    finally:
        sys.path.pop(0)
    assert occupancy.MAX_CHANNELS == there.MAX_CHANNELS and occupancy.TOP_DB == there.TOP_DB
    assert sdrdsp_jobs.OCCUPANCY_NUMBERS == {"every": there.EVERY_S, "threshold": there.THRESHOLD}
    assert sdrdsp_jobs.OCCUPANCY_CHANNEL == there.CHANNEL


# -- lines ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        {"looked": []}, {"looked": None}, {"looked": [1] * 801, "on": [0] * 801, "level": [0] * 801},
        {"on": [0]}, {"on": [0, 101, 0, 0, 0]}, {"on": [0, -1, 0, 0, 0]}, {"on": [0, 0.5, 0, 0, 0]},
        {"looked": [True, 1, 1, 1, 1], "on": [0] * 5}, {"looked": [1e9, 1, 1, 1, 1]},
        {"seconds": float("nan")}, {"seconds": -1}, {"first": "144M"}, {"step": 0},
        {"noise_dbfs_hz": None}, {"gain": "high"}, {"threshold": float("inf")},
    ],
)  # fmt: skip
def test_a_broken_line_is_refused(bad):
    with pytest.raises(OccupancyError):
        read_line({**LINE, **bad})


def test_lines_go_to_the_panel_and_not_into_the_message_log(tmp_path):
    store = Store(tmp_path / "messages.db")
    manager = SimpleNamespace(
        takers={}, message_store=store, settings=SimpleNamespace(demo=False), quick={},
        config=SimpleNamespace(stations={"nights": SimpleNamespace(device="rtl")}),
    )  # fmt: skip
    got = []
    fake = SimpleNamespace(takers=manager.takers, publish=lambda *a: got.append(a))
    ext = Occupancy(manager, clock=lambda: NOW)
    ext.attach(manager)
    for msg in (LINE, LINE, {"event": "burst", "freq": 1}):
        Manager._on_message(fake, SimpleNamespace(name="nights"), msg)
    assert [m["event"] for _, m in got] == ["burst"]
    Manager._on_message(fake, SimpleNamespace(name="occupancy@air"), {**LINE, "on": [9]})
    assert ext.refused and "occupancy@air" in ext.refused
    Manager._on_message(fake, SimpleNamespace(name="occupancy@air"), LINE)
    assert ext.refused is None
    ext.stop()  # what waits is written when the box stops
    kept = History(tmp_path / "occupancy.db")
    assert {b.radio for b, _, _ in kept.bands(HOUR + 1)} == {"rtl", "air"}
    ((hour, total),) = kept.hours(BAND, 0, HOUR + 1)
    assert hour == HOUR and total.looked == [200, 200, 200, 0, 200] and total.seconds == 120
    kept.close()
    store.close()


def test_a_full_disk_loses_nothing_that_waits(tmp_path, monkeypatch):
    manager = SimpleNamespace(
        takers={}, message_store=SimpleNamespace(path=tmp_path / "messages.db"), quick={},
        config=SimpleNamespace(stations={}),
    )  # fmt: skip
    ext = Occupancy(manager, clock=lambda: NOW)
    ext.take("occupancy@rtl", LINE)
    full = sqlite3.OperationalError("database or disk is full")
    with monkeypatch.context() as m:
        m.setattr(History, "add", lambda *a: (_ for _ in ()).throw(full))
        with pytest.raises(sqlite3.OperationalError):
            ext.flush()
    ext.flush()
    assert ext.history().hours(BAND, 0, HOUR + 1)[0][1].on[1] == 50
    ext.stop()


# -- what is kept -------------------------------------------------------------------------


def test_an_hour_adds_up_and_survives_a_restart(tmp_path):
    for _ in range(2):
        h = History(tmp_path / "occupancy.db")
        h.add([(BAND, HOUR, sums(level=[1, 40, 9, 0, 3]))])
        h.close()
    h = History(tmp_path / "occupancy.db")
    ((_, total),) = h.hours(BAND, HOUR, HOUR + 1)
    assert (total.looked[1], total.on[1], total.level[1], total.on[2]) == (200, 100, 40, 2)
    assert total.noise / total.seconds == -120 and total.gain == 30
    h._db.execute("UPDATE hours SET looks = x'789c0300'")
    assert h.hours(BAND, HOUR, HOUR + 1) == []  # a damaged row counts as not measured
    h.add([(BAND, HOUR, sums())])  # and does not stand in the way of new ones
    assert h.hours(BAND, HOUR, HOUR + 1)[0][1].looked[0] == 100
    h.close()


def test_old_hours_go_but_a_clock_that_runs_ahead_deletes_nothing(history):
    ahead = Ahead()
    history.add([(BAND, HOUR - 24 * 500, sums()), (BAND, HOUR, sums())])
    history.prune(NOW, ahead)
    assert [h for h, _ in history.hours(BAND, 0, HOUR + 1)] == [HOUR]
    history.prune(NOW + 900 * 86400, ahead)  # a year or two ahead all at once
    assert len(history.hours(BAND, 0, HOUR + 1)) == 1
    history.add([(BAND, HOUR + k, sums()) for k in range(1, 6)])
    history.prune(NOW, ahead, rows=3)  # and by number, the oldest first
    assert [h - HOUR for h, _ in history.hours(BAND, 0, HOUR + 9)] == [3, 4, 5]


# -- answers --------------------------------------------------------------------------------


def test_silent_is_not_the_same_as_nobody_listened(history):
    history.add([(BAND, HOUR, sums()), (BAND, HOUR - 2, sums(on=[0, 0, 0, 0, 100]))])
    found = answer(history, BAND, 1, NOW)
    rows = [cells(r) for r in found["over_days"]["rows"]]
    assert found["step_h"] == 1 and len(rows) == 24 == len(found["starts"])
    assert rows[-1] == [0, FULL // 2, 2, NOBODY, FULL]
    assert rows[-2] == [NOBODY] * 5 and rows[-3] == [0, 0, 0, NOBODY, FULL]
    assert found["over_days"]["listened_s"][-3:] == [60, 0, 60]
    assert share(1, 100_000) == 1  # seen once is not silent


def test_the_hours_of_the_day_are_an_average_over_the_days(history):
    history.add([(BAND, HOUR - 24 * k, sums(on=[0, 0, 0, 0, 25 * k])) for k in range(1, 4)])
    found = answer(history, BAND, 7, NOW)
    clock = time.localtime(HOUR * 3600).tm_hour
    rows = [cells(r) for r in found["by_hour"]["rows"]]
    assert len(rows) == 24 and rows[clock][4] == FULL // 2
    assert all(r == [NOBODY] * 5 for k, r in enumerate(rows) if k != clock)
    (top,) = found["busiest"]
    assert (top["hz"], top["share"], top["hour"]) == (144_050_000, 0.5, clock)
    assert top["last"] == (HOUR - 24) * 3600 and top["level_db"] == 33


@pytest.mark.parametrize(("days", "step", "most"), [(8, 1, 200), (30, 3, 260), (90, 24, 100),
                                                    (400, 168, 60)])  # fmt: skip
def test_long_times_have_wider_rows(history, days, step, most):
    history.add([(BAND, HOUR - 24 * k, sums()) for k in range(0, 400, 7)])
    found = answer(history, BAND, days, NOW)
    assert found["step_h"] == step and len(found["starts"]) == len(found["over_days"]["rows"])
    assert len(found["starts"]) <= most


def test_a_wide_signal_is_one_of_the_busiest_and_not_five(history):
    band = Band("rtl", 88_000_000, 50_000, 40)
    on = [0] * 10 + [60, 90, 100, 95, 70] + [0] * 10 + [30] + [0] * 14
    line = {"first": band.first, "step": band.step, "looked": [100] * 40, "on": on,
            "level": [30] * 40}  # fmt: skip
    history.add([(band, HOUR, sums(**line))])
    found = answer(history, band, 1, NOW)
    assert [r["hz"] for r in found["busiest"]] == [88_600_000, 89_250_000]


def test_a_change_of_the_gain_is_told(history):
    history.add([(BAND, HOUR, sums()), (BAND, HOUR - 1, sums(gain=None)),
                 (BAND, HOUR - 2, sums(gain=20.0))])  # fmt: skip
    assert answer(history, BAND, 1, NOW)["gains"] == [None, 20.0, 30.0]


# -- the panel's address ----------------------------------------------------------------------


@pytest.fixture
def box(example_config_path, tmp_path):
    conf = cfg.load(example_config_path)
    m = Manager(
        conf, SimulatedBackend(DEMO_DEVICES), Settings(demo=True, data_dir=tmp_path / "data"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )  # fmt: skip
    m.message_store = Store(tmp_path / "messages.db")
    ext = occupancy.make_extension(None, conf, m)
    ext.attach(m)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        c.manager, c.ext = m, ext
        yield c
        m.shutdown()
        ext.stop()


def test_the_demo_has_days_to_look_at_and_says_they_are_made_up(box):
    first = box.get("/api/occupancy").json()
    assert first["made_up"] and first["store"] and len(first["bands"]) == 2
    assert first["band"] == first["bands"][0]["id"] and first["step_h"] == 1
    rows = [cells(r) for r in first["over_days"]["rows"]]
    assert any(r[0] == NOBODY for r in rows) and any(r[0] == 0 for r in rows)
    assert first["busiest"][0]["share"] > 0.9
    other = box.get("/api/occupancy", params={"band": first["bands"][1]["id"], "days": 30}).json()
    assert other["band"] == first["bands"][1]["id"] and other["step_h"] == 3
    assert box.get("/api/occupancy?band=nobody:1:2:3").status_code == 404
    assert box.get("/api/occupancy?band=nonsense").status_code == 404
    assert box.get("/api/occupancy?days=nan").status_code == 422
    assert not box.ext.history().path.endswith("occupancy.db")  # made-up days are not kept


def test_it_starts_on_a_radio_and_its_lines_arrive(box, monkeypatch):
    before = box.get("/api/occupancy").json()
    free = next(r["name"] for r in before["radios"] if not r["why"] and r["name"].startswith("rtl"))
    assert before["running"] == [] and any(b["id"] for b in before["choices"])
    r = box.post("/api/occupancy/start", json={"radio": free, "low": 430e6, "high": 432e6})
    assert r.status_code == 200, r.text
    name = f"occupancy@{free}"
    assert box.manager.quick[name].extra["span"] == "430000000:432000000"
    wait_for(lambda: any(k[0].first == 430_000_000 for k in box.ext._waiting))
    now = box.get("/api/occupancy").json()
    assert [(x["station"], x["radio"]) for x in now["running"]] == [(name, free)]
    assert any(b["radio"] == free and b["first_hz"] == 430_000_000 for b in now["bands"])
    assert not [m for m in box.manager.feed if (m.get("data") or {}).get("event") == "occupancy"]


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"radio": "nothing"}, "unknown radio"),
        ({"radio": ["x"]}, "unknown radio"),
        ({"low": 146e6, "high": 144e6}, "LOW:HIGH"),
        ({"low": None}, ""),
        ({"low": 5e9, "high": 5.001e9}, "receives"),
        ({"threshold": 99}, "threshold is 3 to 40"),
        ({"channel": "wide"}, ""),
    ],
)
def test_a_start_that_cannot_work_says_why(box, body, why):
    radio = next(n for n in box.manager.config.devices if n.startswith("rtl"))
    asked = {"radio": radio, "low": 144e6, "high": 146e6, **body}
    r = box.post("/api/occupancy/start", json=asked)
    assert r.status_code == 422 and why in r.json()["detail"]
    assert not box.manager.quick


def test_a_radio_that_is_kept_is_not_taken(box, monkeypatch):
    from sdrbox.manager import StationError

    def kept(st):
        raise StationError("rtl is kept for a recording")

    monkeypatch.setattr(box.manager, "start_quick", kept)
    radio = next(n for n in box.manager.config.devices if n.startswith("rtl"))
    r = box.post("/api/occupancy/start", json={"radio": radio, "low": 144e6, "high": 146e6})
    assert r.status_code == 409 and "kept" in r.json()["detail"]


def test_an_upconverter_is_used_only_below_the_radio(box):
    ext, name = box.ext, next(n for n in box.manager.config.devices if n.startswith("rtl"))
    r = box.manager.resolved[name]
    spec = dataclasses.replace(r.spec, upconverter=125_000_000)
    box.manager.resolved[name] = dataclasses.replace(r, spec=spec)
    ask = {"radio": name, "low": 7e6, "high": 7.2e6}
    assert ext.station(ask).offset == 125_000_000
    assert ext.station({**ask, "low": 144e6, "high": 146e6}).offset == 0


def test_without_a_message_store_nothing_is_kept():
    manager = SimpleNamespace(message_store=None, settings=None)
    ext = Occupancy(manager)
    assert ext.history() is None
    ext.flush()


def test_made_up_lines_are_like_real_ones(capsys, monkeypatch):
    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr(occupancydemo.time, "sleep", stop)
    with pytest.raises(KeyboardInterrupt):
        occupancydemo.run("rtl", {"span": "144M:146M"})
    (first, step, count), _ = read_line(json.loads(capsys.readouterr().out))
    assert (first, step, count) == (144_000_000, 12_500, 161)
    demo = Station(name="x", device="rtl", run="sdrdsp", extra=station())
    assert "occupancydemo.run('rtl', {'span': '144M:146M'})" in sdrdsp_jobs.demo_code(demo, None)


def test_the_nights_in_the_documentation_work():
    page = Path(__file__).resolve().parents[2] / "docs" / "band-occupancy.md"
    example = yaml.safe_load(page.read_text().split("```yaml\n")[1].split("```")[0])
    conf = cfg.parse({"devices": {"rtl-v3": {"match": {"driver": "rtlsdr"}}}, **example})
    (night,) = scheduler.parse_schedules(conf)
    assert night.name == "2m-every-night" and night.duration.total_seconds() == 8 * 3600
    assert conf.stations["2m-nights"].extra["span"] == "144M:146M"

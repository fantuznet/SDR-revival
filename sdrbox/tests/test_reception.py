"""3D reception map: geometry and analysis (reach3d.py), the kept history and
the engine that reads the message store (reception.py), the demo."""

import io
import itertools
import json
import math
import os
import random
import re
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.invent import PanelError
from sdrbox.positions import heard_direct
from sdrbox.store import Store

from sdrbox import cli, coverage, reach3d, reachparts, reception, survey

HOME = (46.5, 7.0)
DAY = 86400.0
FT = 0.3048


# ---------------------------------------------------------------- geometry


def wall(deg=5.0, km=10.0, first=60, last=120):
    """A sight table with a hill of `deg` at `km` between two azimuths."""
    flat = [[8.0, -0.09], [12.0, -0.08]]
    return [[[km, deg]] if first <= a < last else flat for a in range(360)]


def test_elevation_over_the_curved_earth():
    assert reach3d.elevation(100, 0) == pytest.approx(-math.degrees(100 / (2 * 8494.67)), abs=1e-3)
    assert reach3d.elevation(1, 1000) == pytest.approx(45, abs=0.01)
    # At its horizon an aircraft at 10 km is seen at the smooth-earth dip.
    km = coverage.horizon_km(10, 10_000)
    dip = -math.degrees(math.sqrt(2 * 10 / coverage.KR_M))
    assert reach3d.elevation(km, 9990) == pytest.approx(dip, abs=0.01)


def test_knife_edge_reference_values():
    assert reach3d.knife_edge_db(-1) == 0
    assert reach3d.knife_edge_db(0) == pytest.approx(6.0, abs=0.1)  # grazing
    assert reach3d.knife_edge_db(2.4) == pytest.approx(20.5, abs=0.5)


def test_paths_against_a_ridge():
    sight = reach3d.Sight(wall(), 10)
    assert sight.terrain and sight.limit(90) == (5.0, 10.0) and sight.limit(90, 9) == (-90.0, 0.0)
    path = lambda deg, az=90, km=60: reach3d.classify(sight, az, km, deg, 1090e6)  # noqa: E731
    assert path(8) == ("direct", 0.0)
    assert path(5)[0] == "edge" and path(5)[1] == pytest.approx(6, abs=0.2)
    assert path(2)[0] == "beyond" and path(2)[1] > 30
    assert path(2, az=200)[0] == "direct"  # no hill that way
    assert path(2, km=9)[0] == "direct"  # the target is in front of the ridge
    # A longer wave bends further over the same edge.
    assert reach3d.classify(sight, 90, 60, 4, 144.8e6)[1] < path(4)[1] - 5


def test_without_terrain_the_smooth_earth_limits():
    sight = reach3d.Sight(None, 10)
    assert not sight.terrain
    angle, km = sight.limit(123)
    assert angle == pytest.approx(-math.degrees(math.sqrt(2 * 10 / coverage.KR_M)), abs=0.01)
    assert km == pytest.approx(coverage.horizon_km(10, 0), rel=0.01)
    assert len(sight.skyline()) == 360


@given(st.floats(0.05, 800), st.floats(0.05, 800))
def test_range_bins_grow_with_distance(a, b):
    lo, hi = sorted((a, b))
    assert reach3d.range_bin(lo) <= reach3d.range_bin(hi) <= 60


# ---------------------------------------------------------------- receptions


@pytest.mark.parametrize(
    ("kind", "data", "direct"),
    [
        ("adsb", {"hex": "4b1805", "type": "adsb_icao"}, True),
        ("adsb", {"hex": "4b1805"}, True),
        ("adsb", {"hex": "~2a1b2c", "type": "tisb_other"}, False),
        ("adsb", {"hex": "4b1805", "type": "mlat"}, False),
        ("adsb", {"hex": "4b1805", "type": "adsr_icao"}, False),
        ("adsb", {"hex": "4b1805", "mlat": ["lat", "lon"]}, False),
        ("ais", {"mmsi": 1, "repeat": 0}, True),
        ("ais", {"mmsi": 1, "repeat": 1}, False),
        ("aprs", {"path": ["WIDE1-1"], "info": "!4630.00N/00700.00E>"}, True),
        ("aprs", {"path": ["HB9AA*"], "info": "!4630.00N/00700.00E>"}, False),
        ("other", {}, True),
    ],
)
def test_relayed_positions_say_nothing_about_the_antenna(kind, data, direct):
    assert heard_direct(kind, data) is direct


def test_received_needs_a_position_and_a_height():
    ac = {"hex": "4b1805", "lat": 46.9, "lon": 7.3, "alt_baro": 30000, "rssi": -12.5}
    r = reach3d.received("adsb", ac)
    assert r["alt_m"] == pytest.approx(30000 * FT) and r["level"] == -12.5 and r["freq"] is None
    assert reach3d.received("adsb", {k: v for k, v in ac.items() if k != "alt_baro"}) is None
    assert reach3d.received("adsb", {**ac, "type": "mlat"}) is None
    assert reach3d.received("adsb", {"hex": "4b1805"}) is None
    ship = reach3d.received("ais", {"lat": 46.4, "lon": 6.8, "signalpower": -30})
    assert ship["alt_m"] is None and ship["level"] == -30
    sonde = reach3d.received("other", {"lat": 46.4, "lon": 6.8, "alt": 9000, "freq": 403.5})
    assert sonde["freq"] == 403.5e6


def test_distinct_senders_from_a_bitmap():
    mask = 0
    for i in range(20):
        mask |= reach3d.who_bit(f"4b{i:04x}")
        assert abs(reach3d.who_count(mask) - (i + 1)) <= 0.35 * (i + 1) + 1
    assert reach3d.who_count(0) == 0 and reach3d.who_count((1 << 63) - 1) == 250


def place(sight=None, ground=500.0, agl=10.0):
    return reach3d.Place(HOME, ground, {agl: sight or reach3d.Sight(None, agl)}, lambda d: agl)


def test_a_cell_holds_direction_height_and_level():
    at = coverage.destination(*HOME, 92.5, 60)
    r = {"lat": at[0], "lon": at[1], "alt_m": 9000.0, "level": -20.0, "freq": None}
    key, v = place().cell(r, "adsb", "rtl", "4b1805", 1000.0, None)
    assert key[:3] == ("adsb", "rtl", 18) and key[5] == "direct"
    assert v[reach3d.KM] == pytest.approx(60, abs=0.1) and v[reach3d.DEG] == pytest.approx(
        7.9, abs=0.1
    )
    # As if 1 km away: 60 km is 35.6 dB further.
    assert v[reach3d.LEVEL] == pytest.approx(-20 + 20 * math.log10(60.6), abs=0.1)
    assert place().cell({**r, "lat": 46.5, "lon": 7.0}, "adsb", "rtl", "x", 0, None) is None
    assert place().cell({**r, "lat": 10.0}, "adsb", "rtl", "x", 0, None) is None  # 4000 km: wrong


def test_heights_of_senders_on_the_ground():
    p = place()
    assert p.height("aprs", None, 700.0, True) == (702.0, True)
    assert p.height("aprs", 690.0, 700.0, True) == (702.0, True)  # GPS a little low
    assert p.height("aprs", 5000.0, 700.0, True) == (5000.0, True)  # a balloon
    assert p.height("aprs", None, None, True) == (502.0, False)
    assert p.height("ais", None, None, True) == (10.0, True)  # no tile there: the sea
    assert p.height("ais", None, None, False)[1] is False
    assert p.height("ais", None, 372.0, True) == (382.0, True)  # on a lake
    assert p.height("acars", None, None, True)[1] is False
    at = coverage.destination(*HOME, 90, 30)
    r = {"lat": at[0], "lon": at[1], "alt_m": None, "level": None, "freq": None}
    assert p.cell(r, "aprs", "rtl", "HB9AA", 0, None)[0][5] == "unknown"


# ---------------------------------------------------------------- the history


@given(st.integers(0, 40000), st.integers(0, 40000), st.integers(0, 400))
def test_time_blocks_keep_the_order_of_days(a, b, age):
    lo, hi = sorted((a, b))
    today = hi + age
    assert reception.block(lo, today) <= reception.block(hi, today)
    assert 0 <= hi - reception.block(hi, today) < 28
    if today - hi < reception.DAILY_DAYS:
        assert reception.block(hi, today) == hi


def values(km, n=1, level=-10.0, who=1, ts=0.0, alt=9000.0, az=92.5):
    lat, lon = coverage.destination(*HOME, az, km)
    deg = reach3d.elevation(km, alt - 510)
    return [n, who, level * n, n, 0.0, km, lat, lon, alt, deg, ts]


def total(cells):
    return sum(v[reach3d.N] for v in cells.values())


def test_history_adds_up_and_keeps_the_furthest(tmp_path):
    h = reception.History(tmp_path / "r" / "reception.db")
    sid = h.add_setup(0.0, "first", HOME)
    key = (100, "adsb", "rtl", 18, 9, 30, "direct")
    h.add({sid: {key: values(60, 2, who=1)}}, {"cursor": 7})
    h.add({sid: {key: values(61, 3, who=2, ts=5.0)}}, {"cursor": 9})
    h.add({sid: {key: values(59, 1, who=4)}})
    [(k, v)] = h.cells(sid).items()
    assert k == key[1:] and v[reach3d.N] == 6 and v[reach3d.WHO] == 7 and v[reach3d.LEVELS] == 6
    assert v[reach3d.KM] == 61 and v[reach3d.TS] == 5.0
    assert h.fact("cursor") == 9 and h.fact("nothing", 3) == 3
    assert h.cells(sid, since_day=101) == {} and h.cells(sid, kind="ais") == {}
    assert h.setups()[0]["receptions"] == 6
    h.close()
    again = reception.History(tmp_path / "r" / "reception.db")
    assert total(again.cells(sid)) == 6
    ro = reception.History(tmp_path / "r" / "reception.db", read_only=True)
    assert total(ro.cells(sid)) == 6
    with pytest.raises(reception.sqlite3.OperationalError):
        ro.clear()
    ro.close()
    again.close()


def test_a_failed_write_changes_nothing():
    h = reception.History(":memory:")
    sid = h.add_setup(0.0, "first", HOME)
    good = {(1, "adsb", "rtl", 1, 1, 1, "direct"): values(60)}
    with pytest.raises(reception.sqlite3.Error):
        h.add({sid: good, 99: {(1, "adsb"): [1]}}, {"cursor": 5})
    assert h.cells(sid) == {} and h.fact("cursor") is None


def test_old_days_are_merged_without_losing_receptions(monkeypatch):
    h = reception.History(":memory:")
    sid = h.add_setup(0.0, "first", HOME)
    rng = random.Random(3)
    today = 20_000
    for day in range(today - 120, today + 1):
        cells = {
            (day, "adsb", "rtl", rng.randrange(3), 9, 30, "direct"): values(60, 2) for _ in range(3)
        }
        h.add({sid: cells})
    before, n = h.cells(sid), h._db.execute("SELECT count(*) FROM cells").fetchone()[0]
    left = h.compact(today)
    assert total(h.cells(sid)) == total(before) and left < n / 2
    days = {d for (d,) in h._db.execute("SELECT DISTINCT day FROM cells")}
    assert set(range(today - 7, today + 1)) <= days
    # Asking for the last 30 days still finds every one of them.
    since = reception.block(today - 29, today)
    assert total(h.cells(sid, since)) >= 2 * 30
    assert h.compact(today) == left  # nothing more to merge
    monkeypatch.setattr(reception, "MAX_CELLS", 10)
    assert h.compact(today) <= 10
    assert min(d for (d,) in h._db.execute("SELECT DISTINCT day FROM cells")) > today - 60


def test_setups_are_bounded_and_the_oldest_goes():
    h = reception.History(":memory:")
    for i in range(reception.MAX_SETUPS + 3):
        sid = h.add_setup(float(i), f"s{i}", HOME)
        h.add({sid: {(1, "adsb", "rtl", 1, 1, 1, "direct"): values(60)}})
    kept = h.setups()
    assert len(kept) == reception.MAX_SETUPS and kept[0]["label"] == "s3"
    assert h.cells(1) == {} and kept[0]["until"] == kept[1]["started"]


# ---------------------------------------------------------------- the engine


class Terrain:
    """Answers like `python -m sdrdsp.panel reception-…`, without numpy."""

    def __init__(self, folder=None, lines=None):
        self.folder, self.lines = folder, lines or wall()
        self.on = True
        self.calls = []

    def __call__(self, args, timeout=0):
        self.calls.append(args)
        if not self.on:
            raise PanelError("No terrain tiles for this place.")
        opt = dict(itertools.pairwise(args)) | dict(a.split("=", 1) for a in args if "=" in a)
        if args[0] == "reception-heights":
            return {"heights": [600.0 for _ in opt["--points"].split(";")]}
        if args[0] == "reception-path":
            return {"km": 1.0, "asked": opt}
        if args[0] == "reception-land":
            return {
                "radius_km": 200.0,
                "heights": None if "--no-heights" in args else "AAAA",
                "ways": {"agl_m": float(opt["--agl"]), "other_m": float(opt["--other"])},
                "far_missing": 0,
                "dem_dir": "/var/lib/secret",
            }
        if args[0] == "reception-spots":
            lat, lon = float(opt["--lat"]), float(opt["--lon"])
            return {
                "spots": [
                    {"lat": lat + north, "lon": lon, "ground_m": ground, "cover": [0, 0, 9, None],
                     "sight": wall(first=0, last=blocked)}
                    for north, ground, blocked in ((0.01, 510.0, 60), (0.03, 505.0, 0))
                ],
                "missing_tiles": 2,
            }  # fmt: skip
        return {
            "ground_m": 500.0,
            "radius_km": 50.0,
            "sight": {h: self.lines for h in opt["--agl"].split(",")},
            "relief": {"cells": 3, "radius_km": 50.0, "heights": [500] * 9},
            "cover": {h: [None, 9, 0, 0, 0, 300, 0, 0, None] for h in opt["--agl"].split(",")},
            "dem_dir": None if self.folder is None else str(self.folder),
            "missing_tiles": 0,
            "available_tiles": 1,
            "has_voids": False,
        }

    def count(self, what):
        return sum(1 for a in self.calls if a[0] == what)


def box(store=None, home=HOME, demo=False, remote=(), tmp_path=None, **more):
    devices = {
        d: SimpleNamespace(device=SimpleNamespace(remote="pi:1234" if d in remote else None))
        for d in ("rtl", "nesdr", "pi-rtl")
    }
    stations = {
        "adsb": SimpleNamespace(device="rtl", freq=1090e6),
        "aprs": SimpleNamespace(device="nesdr", freq=144.8e6),
        "far": SimpleNamespace(device="pi-rtl", freq=1090e6),
    }
    return SimpleNamespace(
        settings=SimpleNamespace(demo=demo, location=home),
        config=SimpleNamespace(sections={"location": {"alt": 450}}),
        resolved=devices,
        station=stations.get,
        message_store=store,
        **more,
    )


def aircraft(store, n, ts, station="adsb", seed=1, alt=35000, **more):
    rng = random.Random(seed)
    rows = []
    for i in range(n):
        lat, lon = coverage.destination(*HOME, rng.uniform(0, 360), rng.uniform(10, 300))
        data = {"hex": f"4b{i:04x}", "lat": lat, "lon": lon, "alt_baro": alt, "rssi": -15.0, **more}
        rows.append((station, data, ts + i, "readsb"))
    store.add_many(rows)


def test_reads_every_stored_decode_once():
    store = Store(":memory:")
    now = time.time()
    aircraft(store, 120, now - 1000)
    aircraft(store, 30, now - 800, type="tisb_icao")
    store.add("adsb", {"hex": "4b0001"}, now - 700, "readsb")  # no position
    eng = reception.Reception(box(store), panel=Terrain())
    while eng.step(HOME, span=17):
        pass
    [setup] = eng.history().setups()
    assert setup["receptions"] == 120 and setup["started"] == 0
    assert eng.step(HOME) is False and eng.history().setups()[0]["receptions"] == 120
    aircraft(store, 5, now - 500, seed=2)
    eng.tick()
    assert eng.history().setups()[0]["receptions"] == 125 and eng.note is None
    assert eng.answer(1)["collecting"] == {
        "on": True, "note": None, "caught_up": True, "air": None,
    }  # fmt: skip
    eng.note = "a full disk"  # shown at once, although the answer is a kept one
    assert eng.answer(1)["collecting"]["note"] == "a full disk"


def flights(store, now, n=14, minutes=40, deaf=(180, 220)):
    """Airliners that cross the sky, one row a minute; not heard toward `deaf`."""
    rows, missed = [], 0
    for i in range(n):
        course, side = i * 360 / n, 20 + 7 * i
        start = coverage.destination(*HOME, course + 180, 250)
        lat, lon = coverage.destination(*start, course + 90, side)
        for m in range(minutes):
            at = coverage.destination(lat, lon, course, 13.0 * m)
            if deaf[0] <= coverage.bearing_deg(*HOME, *at) < deaf[1]:
                missed += 1
                continue
            data = {"hex": f"4b{i:04x}", "lat": at[0], "lon": at[1], "alt_baro": 36000,
                    "gs": 780 / 1.852, "track": course, "rssi": -15.0}  # fmt: skip
            rows.append(("adsb", data, now - 60 * (minutes - m), "readsb"))
    store.add_many(sorted(rows, key=lambda r: r[2]))
    return len(rows), missed


def test_minutes_in_which_an_aircraft_was_there_and_not_heard(tmp_path):
    store, now = Store(":memory:"), 1_798_200_000.0
    heard, missed = flights(store, now)
    path = tmp_path / "reception.db"

    def engine():
        eng = reception.Reception(box(store), path, panel=Terrain(lines=wall(first=0, last=0)))
        eng.clock = lambda: now
        return eng

    eng = engine()
    while eng.step(HOME, span=50):
        pass
    [setup] = eng.history().setups()
    watched = eng.history().cells(setup["id"], table="watched")
    assert setup["receptions"] == heard == sum(v[reach3d.LEVELS] for v in watched.values())
    # Those between two receptions, not those before the first and after the last one.
    gone = sum(v[reach3d.N] - v[reach3d.LEVELS] for v in watched.values())
    assert 0.6 * missed <= gone <= missed + 3 * 14
    got = eng.space(7)
    way = got["missed"]["directions"]
    assert max(range(36), key=lambda i: way[i]["weak"] + way[i]["chance"]) in (18, 19, 20, 21)
    assert got["judged"] == {"kind": "adsb", "device": "rtl"} | got["judged"]
    assert got["watched"]["minutes"] == heard + gone
    assert eng.space(7) is got  # the same question again costs nothing
    eng.close()
    # A new start reads on, and an older history without this table fills it from the store.
    eng = engine()
    assert not eng.step(HOME) and eng.space(7)["watched"]["minutes"] == heard + gone
    eng.history()._db.execute("DROP TABLE watched")
    eng.history().set_facts(watched=0, watched_ts=0.0)
    eng.close()
    eng = engine()
    while eng.step(HOME, span=50):
        pass
    assert eng.history().setups()[0]["receptions"] == heard
    assert eng.space(7)["watched"]["minutes"] == heard + gone
    eng.close()


class Counting(reachparts.Part):
    """The smallest part: decodes and minutes per setup, in a table of its own."""

    name, tables, kinds = "count", ("counted",), ("adsb",)
    schema = (
        "CREATE TABLE IF NOT EXISTS counted (setup INTEGER, what TEXT, n INTEGER,"
        " PRIMARY KEY (setup, what))"
    )
    broken = False

    def reset(self):
        self.found = {}

    def __init__(self, engine):
        super().__init__(engine)
        self.reset()

    def _one(self, setup, what):
        self.found[setup, what] = self.found.get((setup, what), 0) + 1

    def read(self, decodes, setup_at):
        for d in decodes:
            assert isinstance(d.data, dict) and d.device == "rtl"
            self._one(setup_at(d.ts), "read")

    def minute(self, setup, device, ident, fix, heard, cell):
        self._one(setup, "heard" if heard else "missed")

    def write(self, db):
        for (setup, what), n in self.found.items():
            db.execute(
                "INSERT INTO counted VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET n = n + excluded.n",
                (setup, what, n),
            )
        if self.broken:
            raise RuntimeError("no room")
        self.found = {}

    def told(self, hist):
        return dict(self.rows(hist, "counted", "SELECT what, sum(n) FROM counted GROUP BY what"))


def test_a_part_reads_the_store_once_and_never_stops_the_map(tmp_path):
    """reachparts.py: hours, message counts and the like live in modules of their own."""
    now = 1_780_000_000.0
    store = Store(":memory:")
    flights(store, now, n=4)
    engine = reception.Reception(box(store), tmp_path / "r.db", Terrain(), lambda: now)
    part = Counting(engine)
    engine.parts = reachparts.Clockwork(engine, [part])
    part.broken = True
    while engine.step(HOME):
        pass
    assert part.told(engine.history()) == {}
    assert engine.collecting()["faults"] == ["count: RuntimeError: no room"]
    plain = engine.answer(0)
    assert sum(s["receptions"] for s in plain["sources"]) > 100
    # The decodes are still there for it. The minutes of that time are gone.
    part.broken = False
    engine.catch_up(HOME)
    rows = store.scan(0, 10**6, ("adsb",))[0]
    assert part.told(engine.history()) == {"read": len(rows)}
    assert "faults" not in engine.collecting()
    engine.catch_up(HOME)
    assert part.told(engine.history()) == {"read": len(rows)}
    # Read again from the start: the minutes too, as many as the map itself has.
    engine.restart()
    engine.catch_up(HOME)
    got, watched = part.told(engine.history()), engine.space(0)["watched"]["minutes"]
    assert got["read"] == len(rows)
    assert got["heard"] + got["missed"] == watched
    # An old setup takes its rows with it; an older database has no table.
    hist = engine.history()
    calls = []
    for _ in range(2):
        part.cached(hist, ("x",), lambda: calls.append(1))
    hist.set_facts(more=1)  # the map has read more: worked out again
    part.cached(hist, ("x",), lambda: calls.append(1))
    assert len(calls) == 2
    for k in range(reception.MAX_SETUPS + 1):
        hist.add_setup(now + k, "x", HOME)
    assert part.told(hist) == {}
    old = reception.History(tmp_path / "old.db")
    old.close()
    ro = reception.History(tmp_path / "old.db", read_only=True)
    assert part.told(ro) == {}


def test_the_shape_before_anything_is_known():
    eng = reception.Reception(box(Store(":memory:")), panel=Terrain())
    eng.tick()
    got = eng.space(30)
    assert got["missed"] is None and got["far"] is None and got["sats"] == []
    store = Store(":memory:")
    aircraft(store, 60, time.time() - 1000)
    eng = reception.Reception(box(store), panel=Terrain())
    eng.tick()
    got = eng.space(30)  # without speeds nobody knows what was missed
    assert got["missed"] is None and got["watched"]["enough"] > got["watched"]["minutes"] == 0
    assert got["heights"] and len(got["far"]["outer"]) == len(got["heights"])


def test_aircraft_on_the_ground_are_a_traffic_of_their_own():
    store, now = Store(":memory:"), time.time()
    lat, lon = coverage.destination(*HOME, 40, 8)
    for i in range(3):
        store.add("adsb", {"hex": f"4b000{i}", "lat": lat, "lon": lon, "alt_baro": "ground",
                           "rssi": -20.0}, now - 60 * i, "readsb")  # fmt: skip
    eng = reception.Reception(box(store), panel=Terrain())
    eng.tick()
    [source] = eng.answer(1)["sources"]
    assert (source["kind"], source["receptions"]) == ("ground", 3)
    row = dict(zip(*[eng.answer(1)["points"][k] for k in ("fields",)],
                   eng.answer(1)["points"]["rows"][0], strict=True))  # fmt: skip
    assert row["alt_m"] == pytest.approx(602, abs=1)  # on the terrain, which is 600 m high


def test_a_message_without_a_place_counts_where_its_sender_is():
    store, now = Store(":memory:"), time.time()
    dig = {"src": "HB9BB-1", "path": [], "info": "!4642.00N/00700.00E#", "to": "APRS"}
    far = {"src": "HB9ZZ-9", "path": ["HB9BB-1*"], "info": "!4800.00N/00700.00E>", "to": "APRS"}
    for i, data in enumerate((dig, far, far)):
        store.add("aprs", data, now - 100 + i, "direwolf")
    eng = reception.Reception(box(store), panel=Terrain())
    eng.tick()
    [source] = eng.answer(1)["sources"]
    assert source["receptions"] == 3 and source["furthest_km"] == pytest.approx(22.2, abs=0.3)


def test_a_period_of_one_day_is_not_empty_after_midnight():
    midnight = time.time() // DAY * DAY
    clock = SimpleNamespace(now=midnight + 60)
    store = Store(":memory:")
    aircraft(store, 5, midnight - 1.5 * DAY)
    aircraft(store, 7, midnight - 3600)
    eng = reception.Reception(box(store), panel=Terrain(), clock=lambda: clock.now)
    eng.tick()
    heard = lambda days: eng.answer(days)["sources"][0]["receptions"]  # noqa: E731
    assert (heard(1), heard(2)) == (7, 12)
    clock.now = midnight + DAY - 60  # still "since yesterday" at the end of the day
    assert (heard(1), heard(2)) == (7, 12)


def test_another_message_database_is_not_counted_twice():
    now = time.time()
    first, second = Store(":memory:"), Store(":memory:")
    aircraft(first, 50, now - 1000)
    eng = reception.Reception(box(first), panel=Terrain())
    eng.tick()
    aircraft(second, 10, now - 990)  # already read from the first one
    aircraft(second, 10, now - 100)
    eng.manager.message_store = second
    eng.tick()
    assert eng.history().setups()[0]["receptions"] == 60


def test_radios_on_edge_nodes_and_relays_are_left_out():
    store = Store(":memory:")
    now = time.time()
    aircraft(store, 10, now - 100, station="far")
    aircraft(store, 7, now - 50, station="adsb@nesdr")  # a quick station
    eng = reception.Reception(box(store, remote=("pi-rtl",)), panel=Terrain())
    eng.tick()
    got = eng.answer(1)
    assert [(s["device"], s["receptions"]) for s in got["sources"]] == [("nesdr", 7)]


def test_a_new_setup_splits_by_the_time_of_reception():
    store = Store(":memory:")
    now = time.time()
    clock = SimpleNamespace(now=now - 100)
    aircraft(store, 40, now - 1000)
    eng = reception.Reception(box(store), panel=Terrain(), clock=lambda: clock.now)
    setup = eng.new_setup("  on the \n mast ")  # before anything was read
    assert setup["label"] == "on the mast" and setup["started"] == now - 100
    aircraft(store, 8, now - 50, seed=4)
    clock.now = now
    eng.tick()
    old, new = eng.history().setups()
    assert (old["receptions"], new["receptions"]) == (40, 8)
    assert eng.answer(30)["setup"] == new["id"]
    assert eng.answer(30, setup=old["id"])["sources"][0]["receptions"] == 40
    with pytest.raises(reception.ReceptionError, match="no such"):
        eng.answer(30, setup=77)
    assert eng.new_setup(None)["label"] == "Setup 3"
    assert eng.restart() == {"ok": True}
    eng.tick()
    assert [s["receptions"] for s in eng.history().setups()] == [48]


def test_moving_the_box_starts_a_new_setup():
    store = Store(":memory:")
    now = time.time()
    aircraft(store, 20, now - 1000)
    eng = reception.Reception(box(store), panel=Terrain())
    eng.tick()
    eng.manager.settings.location = (46.51, 7.0)  # 1.1 km north
    eng.tick()
    first, second = eng.history().setups()
    assert first["receptions"] == 20 and second["label"] == "New place"
    old = eng.answer(30, setup=first["id"])
    assert old["home"] == {"lat": 46.5, "lon": 7.0} and not old["terrain"]
    assert eng.answer(30)["change"] is None


def test_terrain_that_arrives_later_judges_again(tmp_path):
    (tmp_path / "dashboard-glo30").mkdir()
    store = Store(":memory:")
    now = time.time()
    at = coverage.destination(*HOME, 90, 60)
    store.add(
        "adsb", {"hex": "4b1", "lat": at[0], "lon": at[1], "alt_baro": 9000}, now - 60, "readsb"
    )
    store.add(
        "aprs",
        {"src": "HB9AA", "path": [], "info": "!4630.00N/00718.00E>car"},
        now - 50,
        "direwolf",
    )
    terrain = Terrain(tmp_path)
    terrain.on = False
    eng = reception.Reception(box(store), panel=terrain)
    eng.tick()
    paths = lambda: {k[0]: k[5] for k in eng.history().cells(1)}  # noqa: E731
    assert paths() == {"adsb": "direct", "aprs": "unknown"}
    assert "No terrain" in eng.terrain_note and eng.site()["relief"] is None
    assert eng._place.ground_m == 450  # location: alt:
    asked = terrain.count("reception-site")
    eng.tick()
    assert terrain.count("reception-site") == asked  # not every minute
    terrain.on = True
    eng._asked = -math.inf  # the panel is opened later on
    assert eng.site()["relief"]["cells"] == 3 and eng.terrain_note is None
    # 2.7 km up at 60 km is 2 degrees, behind a ridge of 5.
    assert paths() == {"adsb": "beyond", "aprs": "beyond"}
    # The same tiles are not read again; new ones are.
    asked = terrain.count("reception-site")
    eng._checked = -math.inf
    eng.tick()
    assert terrain.count("reception-site") == asked
    (tmp_path / "dashboard-glo30" / "new.tif").write_bytes(b"x")
    eng._checked = -math.inf
    eng.tick()
    assert terrain.count("reception-site") == asked + 1


def test_tiles_of_the_country_around_are_new_terrain_too(tmp_path):
    terrain = Terrain(tmp_path)
    eng = reception.Reception(box(Store(":memory:")), panel=terrain)
    eng.tick()
    first = eng.land(9, 10)
    assert eng.site()["sight_km"] == 50  # an older sdrdsp does not say
    (tmp_path / "dashboard-glo90").mkdir()
    (tmp_path / "dashboard-glo90" / "new.tif").write_bytes(b"x")
    asked = terrain.count("reception-site")
    eng.site()
    assert terrain.count("reception-site") == asked  # not at every look
    eng.site(fresh=True)  # the page just downloaded them
    assert terrain.count("reception-site") == asked + 1
    assert eng.land(9, 10)["place"] != first["place"]
    assert terrain.count("reception-land") == 2


def test_the_country_around_is_read_once_for_every_station():
    terrain = Terrain()
    eng = reception.Reception(box(Store(":memory:")), panel=terrain)
    got = eng.land(9, 10)
    assert got["heights"] == "AAAA" and got["home"] == {"lat": HOME[0], "lon": HOME[1]}
    assert "dem_dir" not in got
    assert eng.land(9, 10) == got and terrain.count("reception-land") == 1
    # Another station at the other end: only the ways are new.
    car = eng.land(9, 2)
    assert car["heights"] == "AAAA" and car["ways"]["other_m"] == 2
    assert "--no-heights" in terrain.calls[-1] and "--no-heights" not in terrain.calls[-2]
    assert eng.land(9, 2, relief=False)["heights"] is None
    for other in (1, 3, 4, 5):
        eng.land(9, other)
    assert len(eng._lands) == 4 and terrain.count("reception-land") == 6
    with pytest.raises(reception.ReceptionError, match=r"0\.5 to 200"):
        eng.land(9, 900)
    terrain.on = False
    blind = reception.Reception(box(Store(":memory:")), panel=terrain)
    with pytest.raises(reception.ReceptionError, match="No terrain tiles"):
        blind.land(9, 10)


def test_an_answered_antenna_height_reads_the_sight_lines_again(tmp_path):
    folder = survey.Folder(tmp_path)
    terrain = Terrain()
    store = Store(":memory:")
    aircraft(store, 20, time.time() - 100)
    eng = reception.Reception(
        box(store, antenna_survey=SimpleNamespace(folder=folder)), panel=terrain
    )
    eng.tick()
    assert eng.antenna("rtl")["answered"] is False and set(eng.heights().values()) == {5.0}
    folder.remember({"receivers": [{"device": "rtl", "antenna": {"type": "whip", "height_m": 12}}]})
    assert eng.antenna("rtl")["height_m"] == 12
    eng.tick()
    assert set(eng._place.sights) == {5.0, 12.0} and eng.history().setups()[0]["receptions"] == 20
    assert eng.answer(1)["antenna_m"] == 12


def test_nothing_to_collect_is_explained():
    eng = reception.Reception(box(None), panel=Terrain())
    eng.tick()
    assert "not stored" in eng.note
    eng = reception.Reception(box(Store(":memory:"), home=None), panel=Terrain())
    eng.tick()
    assert "position is not set" in eng.note
    with pytest.raises(reception.ReceptionError, match="position"):
        eng.answer(30)
    assert eng.layer(30) is None


def test_the_worker_starts_reads_and_stops(tmp_path, monkeypatch):
    store = Store(tmp_path / "messages.db")
    aircraft(store, 10, time.time() - 100)
    eng = reception.Reception(box(store), panel=Terrain())
    monkeypatch.setattr(eng._stop, "wait", lambda t=None: eng._stop.is_set())
    eng.start()
    deadline = time.monotonic() + 20
    while not eng._caught_up and time.monotonic() < deadline:
        time.sleep(0.01)
    assert (tmp_path / "reception.db").exists()
    assert eng.answer(1)["sources"][0]["receptions"] == 10
    eng.stop()
    assert eng._thread is None and eng._history is None


# ---------------------------------------------------------------- analysis


def scene(shadow=None, hill=None, level=True, seed=2, n=9000):
    """Aircraft all round an even antenna; `shadow`: (from, to, top deg)."""
    rng = random.Random(seed)
    sight = reach3d.Sight(hill or wall(first=0, last=0), 10)
    p = place(sight)
    cells = {}
    for i in range(n):
        az, km, alt = rng.uniform(0, 360), 330 * math.sqrt(rng.random()), rng.uniform(4000, 12000)
        lat, lon = coverage.destination(*HOME, az, max(km, 3))
        deg = reach3d.elevation(max(km, 3), alt - 510)
        _, lost = reach3d.classify(sight, az, km, deg, 1090e6)
        db = 12 - 20 * math.log10(max(km, 3)) - lost + rng.gauss(0, 1.5)
        if shadow and shadow[0] <= az < shadow[1] and deg < shadow[2]:
            db -= 15
        if db < -38:
            continue
        r = {"lat": lat, "lon": lon, "alt_m": alt, "level": db if level else None, "freq": None}
        got = p.cell(r, "adsb", "rtl", f"4b{i % 900:04x}", float(i), None)
        if got:
            reach3d.merge(cells, *got)
    return reach3d.analyse(cells, p, lambda d: coverage.antenna({"type": "collinear"}))


def test_an_even_antenna_has_nothing_to_fix():
    out = scene()
    assert {s["limit"] for s in out["sectors"]} == {"even"}
    assert out["helper"]["even_pct"] >= 85 and out["helper"]["blocked"] == []
    assert any("No direction stands out" in t for t in out["helper"]["tips"])
    assert out["judged"]["kind"] == "adsb" and len(out["dome"]) == 36
    flat = [v for row in out["dome"] for v in row[1:6] if v is not None]
    assert abs(sum(flat) / len(flat)) < 2 and max(map(abs, flat)) < 6


@pytest.mark.parametrize("level", [True, False])
def test_an_obstacle_next_to_the_antenna_is_found(level):
    out = scene(shadow=(200, 240, 8.0), level=level)
    [run] = out["helper"]["blocked"]
    assert run["from_deg"] == 200 and run["to_deg"] == 240 and run["toward"] == "SW"
    assert out["helper"]["aim"]["heading"] in range(200, 241)
    text = " ".join(out["helper"]["tips"])
    assert "terrain is not the reason" in text and "directional antenna" in text
    if level:  # the levels also show how high the obstacle stands
        assert run["up_to_deg"] == pytest.approx(8, abs=0.1)
        assert "5 m away that stands 0.7 m above" in text
        assert out["dome"][21][4] < -9 and abs(out["dome"][21][5]) < 5
    else:
        assert run["up_to_deg"] is not None and out["dome"][21][5] is None


def test_weak_signals_from_far_enough_do_not_read_as_a_contradiction():
    """The real box said "reaches 85 km where 72 km is possible"."""
    out = scene(shadow=(200, 240, 8.0))
    sectors = [dict(s) for s in out["sectors"]]
    for s in sectors[20:24]:
        s["reach_km"], s["level_db"] = s["ideal_km"] + 13, -23.0
    ant = coverage.antenna({"type": "collinear"})
    [tip] = [t for t in reach3d.helper(sectors, out["dome"], ant, True)["tips"] if "(SW)" in t]
    assert "as far as it should, but signals are 23 dB weaker" in tip and "is possible" not in tip


def test_a_hill_is_not_blamed_on_the_antenna():
    out = scene(hill=wall(5.0, 10.0, 60, 120))
    assert [s["limit"] for s in out["sectors"][6:12]] == ["terrain"] * 6
    assert out["helper"]["blocked"] == []
    assert out["helper"]["terrain"][0]["from_deg"] == 60
    assert any("No position on this roof" in t for t in out["helper"]["tips"])
    assert out["sources"][0]["paths"]["direct"] > 0


def test_a_directional_antenna_is_compared_with_its_heading():
    out = scene(shadow=None)
    sectors = [dict(s) for s in out["sectors"]]
    for i, s in enumerate(sectors):
        off = abs(coverage.angle_diff(i * 10 + 5, 95))
        s["reach_km"] = 300.0 if off < 35 else 40.0
    ant = coverage.antenna({"type": "yagi", "heading": 60}) | {"answered": True}
    got = reach3d.helper(sectors, out["dome"], ant, True)
    assert abs(got["heading"] - 95) <= 5
    assert "35° off: turn it left" in got["tips"][0] or "off: turn it left" in got["tips"][0]
    right = reach3d.helper(sectors, out["dome"], {**ant, "heading": 93.0}, True)
    assert "which matches" in right["tips"][0]


def test_signals_from_behind_a_hill_and_too_strong_for_bending():
    sight = reach3d.Sight(wall(5.0, 10.0, 60, 120), 10)
    p, cells = place(sight), {}
    rng = random.Random(4)
    for i in range(3000):
        az, km = rng.uniform(130, 360), rng.uniform(20, 300)
        lat, lon = coverage.destination(*HOME, az, km)
        db = 12 - 20 * math.log10(km)
        r = {"lat": lat, "lon": lon, "alt_m": 11000.0, "level": db, "freq": None}
        reach3d.merge(cells, *p.cell(r, "adsb", "rtl", f"4b{i:04x}", 0.0, None))
    lat, lon = coverage.destination(*HOME, 90, 80)
    r = {
        "lat": lat,
        "lon": lon,
        "alt_m": 3000.0,
        "level": 12 - 20 * math.log10(80) - 12,
        "freq": None,
    }
    reach3d.merge(cells, *p.cell(r, "adsb", "rtl", "4bffff", 0.0, None))
    out = reach3d.analyse(cells, p, lambda d: coverage.antenna({}))
    f = out["points"]["fields"]
    [row] = [
        r for r in out["points"]["rows"] if r[f.index("path")] == reach3d.PATHS.index("beyond")
    ]
    assert row[f.index("stronger_db")] > reach3d.STRONG_DB and out["points"]["strong"] == 1


def test_change_counts_a_direction_the_old_setup_could_not_hear():
    def side(rows, even):
        return {
            "judged": {"kind": "adsb", "device": "rtl"},
            "sectors": [{"direct_km": km, "targets": n} for km, n in rows],
            "helper": {"even_pct": even},
        }

    now = side([(300.0, 60)] * 36, 90)
    # Half the traffic in all, and next to nothing behind the chimney.
    before = side([(300.0, 30)] * 33 + [(40.0, 1), (None, 0), (290.0, 30)], 80)
    got = reach3d.change(now, before, "Behind the chimney")
    assert (got["better"], got["worse"]) == (2, 0)
    assert got["by_sector_km"][33:] == [260.0, 300.0, 10.0]
    back = reach3d.change(before, now, "On the mast")
    assert (back["better"], back["worse"]) == (0, 2)
    # A setup of an hour with five aircraft says nothing about one direction.
    young = side([(200.0, 1)] * 5 + [(None, 0)] * 31, 10)
    assert reach3d.change(young, now, "On the mast") is None
    assert reach3d.change(side([(None, 0)] * 36, None), now, "x") is None


def test_too_many_points_keep_everything_not_in_direct_sight():
    p, cells = place(reach3d.Sight(wall(5.0, 10.0, 60, 120), 10)), {}
    rng = random.Random(5)
    for i in range(4000):
        az, km = rng.uniform(0, 360), rng.uniform(20, 300)
        lat, lon = coverage.destination(*HOME, az, km)
        r = {"lat": lat, "lon": lon, "alt_m": rng.uniform(2000, 12000), "level": None, "freq": None}
        got = p.cell(r, "adsb", "rtl", str(i), 0.0, None)
        reach3d.merge(cells, *got)
    hidden = sum(1 for k in cells if k[5] != "direct")
    pts = reach3d.points_of(cells, {}, HOME, most=hidden + 100)
    assert len(pts["rows"]) == hidden + 100 and pts["cells"] == len(cells) and pts["strong"] == 0
    where = pts["fields"].index("path")
    assert sum(1 for r in pts["rows"] if r[where]) == hidden


def test_nothing_received_yet_is_an_answer():
    out = reach3d.analyse({}, place(), lambda d: coverage.antenna({}))
    assert out["sources"] == [] and out["judged"] is None and out["points"]["rows"] == []
    few = scene(n=12)
    assert few["helper"]["even_pct"] is None and "Too few directions" in few["helper"]["tips"][0]


def test_gps_satellites_by_patch_of_sky():
    snap = {
        "device": "rtl",
        "sky": [{"prn": 1, "azimuth": 361.0, "elevation": 42.0, "heard": True}],
    }
    miss = {"device": "rtl", "sky": [{"prn": 1, "azimuth": 2.0, "elevation": 43.0, "heard": False}]}
    odd = {"sky": [None, {"azimuth": "x", "elevation": 3}, {"azimuth": 3, "elevation": -4}]}
    got = reach3d.sky_dots([snap, miss, odd, {"sky": "?"}, {}])
    assert got == {"snapshots": 3, "devices": ["?", "rtl"], "dots": [[1.5, 42.5, 1, 2]]}
    assert reach3d.sky_dots([]) is None


def test_gps_results_count_since_the_last_antenna_change(tmp_path):
    now = time.time()
    log = tmp_path / "results.jsonl"
    sky = [{"prn": 1, "azimuth": 10, "elevation": 40, "heard": True}]
    lines = [
        {"time": now - 50 * DAY, "device": "rtl", "sky": sky},
        {"time": now - DAY, "device": "rtl", "sky": sky},
        {"time": now - DAY, "device": "rtl", "sky": sky, "simulated": True},
    ]
    log.write_text("".join(json.dumps(x) + "\n" for x in lines) + "broken\n")
    eng = reception.Reception(
        box(Store(":memory:"), gps=SimpleNamespace(results=log)), panel=Terrain()
    )
    eng.tick()
    assert eng.answer(30)["sky"]["snapshots"] == 1
    eng.new_setup("moved")
    assert eng.answer(30)["sky"] is None


# ---------------------------------------------------------------- true heights


def test_reach_over_edges_at_different_distances():
    # A low hill near by and a high one far away in the same direction.
    lines = [[[5.0, 1.0], [40.0, 4.0]]] * 360
    sight = reach3d.Sight(lines, 10)
    # 1000 m up is over the first edge until 45 km or so, but the second one
    # hides it only from where it stands.
    assert coverage.reach_km(4.0, 1000) < 40 < coverage.reach_km(1.0, 1000)
    assert sight.reach(0, 1000) == 40.0
    assert sight.reach(0, 300) == pytest.approx(coverage.reach_km(1.0, 300), abs=0.1)
    assert sight.reach(0, 9000) == pytest.approx(coverage.reach_km(4.0, 9000), abs=0.1)
    assert sight.reach(359.9, 50) == 5.0  # lower than the first hill: hidden from there on


def test_aircraft_heights_are_brought_to_the_terrain_of_the_map():
    """Pressure altitudes against GPS ones: the day's difference is learned."""
    store, now = Store(":memory:"), time.time()
    feet = lambda m: round(m / FT)  # noqa: E731
    for i in range(30):  # both heights: the air is 250 m "thicker" today
        lat, lon = coverage.destination(*HOME, i * 12, 80)
        store.add("adsb", {"hex": f"4a{i:04x}", "lat": lat, "lon": lon, "rssi": -9.0,
                           "alt_baro": feet(10_000), "alt_geom": feet(10_250)},
                  now - 900 + i, "readsb", )  # fmt: skip
    at = coverage.destination(*HOME, 200, 60)
    store.add("adsb", {"hex": "3c0001", "lat": at[0], "lon": at[1], "rssi": -9.0,
                       "alt_baro": feet(10_000)}, now - 100, "readsb")  # fmt: skip
    eng = reception.Reception(box(store), panel=Terrain())
    assert eng.collecting()["air"] is None
    eng.tick()
    points = eng.answer(1)["points"]
    row = max(points["rows"], key=lambda r: r[points["fields"].index("ts")])
    # The sea is 50 m above the ellipsoid GPS heights count from here.
    assert row[points["fields"].index("alt_m")] == pytest.approx(10_200, abs=8)
    air = eng.collecting()["air"]
    assert air["samples"] == 30 and air["at_10km_m"] == pytest.approx(200, abs=8)


# ---------------------------------------------------------------- another height or place


def filled(n=400, **more):
    store = Store(":memory:")
    aircraft(store, n, time.time() - 900)
    eng = reception.Reception(box(store, **more), panel=Terrain())
    eng.tick()
    return eng


def test_plan_compares_heights_with_one_terrain_run():
    eng = filled()
    before = len(eng.panel.calls)
    out = eng.plan(12)
    [call] = eng.panel.calls[before:]
    assert call[call.index("--agl") + 1] == "2,5,10,12,15,20,30"
    assert out["away_km"] == 0 and out["azimuth"] is None and out["cells"] == 3
    assert [r["height_m"] for r in out["ladder"]] == [2, 5, 10, 12, 15, 20, 30]
    assert out["now"]["height_m"] == 5 and out["then"]["height_m"] == 12
    assert out["then"]["ground_pct"] == pytest.approx(100 * 5 / 7, abs=0.1)
    assert out["high_m"] == pytest.approx(35_000 * FT, abs=60) and out["low_m"] == 1500
    assert 0 < out["share_pct"] <= 100 and out["verdict"]
    assert eng.plan(12) is out and len(eng.panel.calls) == before + 1  # asked before
    # A few steps away is the same place for the terrain.
    assert eng.plan(12, HOME[0] + 0.0001, HOME[1]) is out


def test_starting_over_does_not_break_a_page_that_is_being_worked_out(monkeypatch):
    eng = filled()
    answer = eng.answer

    def and_start_over(*args):
        got = answer(*args)
        eng.restart()
        return got

    monkeypatch.setattr(eng, "answer", and_start_over)
    with pytest.raises(reception.ReceptionError, match="no such antenna setup"):
        eng.plan(12)  # a sentence, no "Internal Server Error"
    asked = len(eng.panel.calls)
    eng.refresh_site(HOME)  # and the terrain is read again after it
    assert len(eng.panel.calls) == asked + 1


def test_plan_for_another_place_uses_the_terrain_there():
    eng = filled()
    there = Terrain(lines=wall(first=0, last=360, deg=12.0))
    eng.panel = there
    lat, lon = coverage.destination(*HOME, 90, 20)
    out = eng.plan(10, lat, lon)
    [call] = there.calls
    assert float(call[call.index("--lat") + 1]) == pytest.approx(lat, abs=1e-5)
    assert out["away_km"] == pytest.approx(20, abs=0.05) and out["azimuth"] == 90
    assert out["verdict"].startswith("Worse in total: from that place")
    assert out["high_pct"] < -50


def test_plan_explains_what_it_cannot_do():
    eng = filled(n=20)
    for args, words in [
        ((0.1,), "0.5 to 200 m"),
        ((500,), "0.5 to 200 m"),
        ((10, 50.0, 7.0), "more than 300 km away"),
    ]:
        with pytest.raises(reception.ReceptionError, match=words):
            eng.plan(*args)
    with eng._planning, pytest.raises(reception.ReceptionError, match="still running"):
        eng.plan(10)
    eng.panel.on = False
    with pytest.raises(PanelError):
        eng.plan(10)
    eng.panel.on = True
    assert eng.plan(10)["now"]  # the failed one does not block the next
    flat = reception.Reception(box(Store(":memory:")), panel=Terrain())
    flat.panel.on = False
    with pytest.raises(reception.ReceptionError, match="No terrain"):
        flat.plan(10)


def test_plan_works_before_anything_was_heard():
    eng = reception.Reception(box(Store(":memory:")), panel=Terrain())
    out = eng.plan(20)
    assert out["high_m"] == 10_700 and out["share_pct"] == 100


def test_the_best_places_nearby_against_the_antenna_as_it_stands():
    eng = filled()
    out = eng.spots(10, 5)
    assert out["now"]["height_m"] == 5 and out["height_m"] == 10 and out["low_m"] == 1500
    best, second = out["spots"]  # the one without a hill in the way first
    assert best["ground_m"] == 505 and best["low_km2"] > second["low_km2"]
    assert best["km"] == pytest.approx(3.34, abs=0.02) and best["azimuth"] == 0
    assert best["low_pct"] > 0 and best["ground_pct"] == pytest.approx(66.7, abs=0.1)
    assert "2 terrain tiles" in out["terrain_note"]
    call = next(c for c in eng.panel.calls if c[0] == "reception-spots")
    assert call[call.index("--within") + 1] == "5" and call[call.index("--alt") + 1] == "1500"
    assert eng.spots(10, 5) is out and eng.panel.count("reception-spots") == 1
    for args, words in [((0, 5), "0.5 to 200 m"), ((10, 50), "0.5 to 20 km"),
                        ((10, math.nan), "0.5 to 20 km")]:  # fmt: skip
        with pytest.raises(reception.ReceptionError, match=words):
            eng.spots(*args)
    with eng._planning, pytest.raises(reception.ReceptionError, match="still running"):
        eng.spots(20, 5)
    flat = reception.Reception(box(Store(":memory:")), panel=Terrain())
    flat.panel.on = False
    with pytest.raises(reception.ReceptionError, match="No terrain"):
        flat.spots(10, 5)


def test_how_often_aircraft_would_be_heard_from_there():
    """reachplan.Heard in the planner: the measured share here, and from elsewhere."""
    store, now = Store(":memory:"), 1_798_200_000.0
    flights(store, now, n=36)
    eng = reception.Reception(box(store), panel=Terrain(lines=wall(first=0, last=0)))
    eng.clock = lambda: now
    eng.catch_up(HOME)
    missed = eng.space(30)["missed"]
    share = 100 * missed["heard"] / missed["there"]
    out = eng.plan(12)
    heard = out["heard"]
    assert out["unsure"] is None and heard["minutes"] == missed["there"]
    assert heard["now_pct"] == pytest.approx(share, abs=0.06)
    assert out["now"]["same_pct"] == heard["now_pct"]  # 5 m: where it stands
    assert out["then"]["same_pct"] == heard["same_pct"] == pytest.approx(share, abs=2)
    assert out["then"]["free_pct"] > heard["same_pct"] + 2  # the south, where it is deaf
    assert all(v["free_pct"] >= v["same_pct"] - 0.1 for v in out["ladder"])
    assert heard["words"].startswith("From 12 m: ") and heard["same_place"]
    south = max(heard["directions"][18:22], key=lambda d: d["there"])
    assert south["now"] < 40 and south["free"] > south["now"] + 20

    # Behind a hill all round nothing is left of it; far away nobody can say.
    eng.panel = Terrain(lines=wall(first=0, last=360, deg=25.0))
    hidden = eng.plan(10, *coverage.destination(*HOME, 90, 20))
    assert hidden["now"]["same_pct"] == heard["now_pct"] and hidden["then"]["same_pct"] < 15
    assert "at that place" in hidden["heard"]["words"] and not hidden["heard"]["same_place"]
    far = eng.plan(10, *coverage.destination(*HOME, 90, 120))
    assert far["heard"] is None and "120 km away" in far["unsure"]
    assert "same_pct" not in far["then"] and far["verdict"]

    # The best places: the one without a hill hears more.
    found = eng.spots(10, 5)
    assert found["heard_pct"] == heard["now_pct"] and found["unsure"] is None
    best, second = found["spots"]
    assert best["same_pct"] > second["same_pct"] and best["free_pct"] > best["same_pct"]

    # What was heard since goes into it, once an hour.
    assert eng.plan(12) is out
    now += 3600
    again = eng.plan(12)
    assert again is not out and again["heard"]["minutes"] == heard["minutes"]


def test_the_planner_without_enough_aircraft_says_why():
    eng = filled(n=50)  # without a speed nobody knows what was missed of them
    out = eng.plan(12)
    assert out["heard"] is None and "it takes 120 from 10 aircraft" in out["unsure"]
    assert "same_pct" not in out["now"] and out["then"]["high_km2"] > 0
    found = eng.spots(10, 5)
    assert found["heard_pct"] is None and "cannot be said yet" in found["unsure"]
    nothing = reception.Reception(box(Store(":memory:")), panel=Terrain()).plan(20)
    assert nothing["heard"] is None and "none were heard yet" in nothing["unsure"]


def test_a_place_south_of_the_equator_and_west_of_greenwich():
    store = Store(":memory:")
    at = (-33.9, -18.4)
    store.add("aprs", {"src": "ZS1AA", "path": [], "info": "!3348.00S/01824.00W>car"},
              time.time() - 50, "direwolf")  # fmt: skip
    eng = reception.Reception(box(store, home=at), panel=Terrain())
    eng.tick()
    # argparse takes a value that starts with a minus for an option.
    for call in eng.panel.calls:
        for a, b in itertools.pairwise(call):
            if a == "--points" or a == "--demo-at":
                raise AssertionError(f"{a} {b} needs the = form")
    assert eng.panel.count("reception-heights") == 1
    assert {k[0]: k[5] for k in eng.history().cells(1)} == {"aprs": "direct"}


# ---------------------------------------------------------------- over time


def test_trend_and_health_over_the_days(tmp_path):
    store, now = Store(":memory:"), (time.time() // DAY - 0.5) * DAY  # noon, not near midnight
    for day in range(8):
        # The last three days arrive 7 dB weaker.
        rssi = -22.0 if day >= 5 else -15.0
        store.add_many([
            ("adsb", {"hex": f"4b{i:04x}", "lat": la, "lon": lo, "alt_baro": 35000, "rssi": rssi},
             now - (7 - day) * DAY - 3600 + i, "readsb")
            for i in range(300)
            for la, lo in [coverage.destination(*HOME, i * 7 % 360, 30 + i % 200)]
        ])  # fmt: skip
    eng = reception.Reception(box(store), panel=Terrain(), clock=lambda: now)
    assert eng.health() == []  # not before everything was read
    eng.tick()
    out = eng.trend()
    assert [b["open"] for b in out["blocks"]][-1] and out["judged"]["device"] == "rtl"
    assert out["warning"]["what"] == "level" and out["warning"]["db"] == pytest.approx(7, abs=0.5)
    assert out["setups"] == [{"id": 1, "label": "First setup", "started": 0.0}]
    assert eng.trend() is out  # kept for a while
    [check] = eng.health()
    assert (check.device, check.check, check.status) == ("rtl", "antenna", "WARN")
    assert "7 dB weaker" in check.detail
    # Marking a change ends the warning: the new antenna has its own history.
    eng.new_setup("new cable")
    assert eng.health() == []  # nothing heard with it yet
    store.add_many([
        ("adsb", {"hex": f"4c{i:04x}", "lat": la, "lon": lo, "alt_baro": 35000, "rssi": -22.0},
         now + 60 + i / 100, "readsb")
        for i in range(300)
        for la, lo in [coverage.destination(*HOME, i * 7 % 360, 30 + i % 200)]
    ])  # fmt: skip
    eng.clock = lambda: now + 120
    eng.tick()
    [check] = eng.health()
    assert check.status == "PASS" and len(eng.trend()["setups"]) == 2


def test_no_trend_without_receptions():
    eng = reception.Reception(box(Store(":memory:")), panel=Terrain())
    eng.tick()
    assert eng.trend() == {"judged": None, "blocks": [], "setups": [], "warning": None}
    assert eng.health() == []


# ---------------------------------------------------------------- right now


def test_live_senders_are_placed_like_the_history(monkeypatch):
    from sdrbox import trafficmap

    eng = filled()
    now = time.time()
    store = eng.manager.message_store
    lat, lon = coverage.destination(*HOME, 90, 60)
    plane = {"hex": "3c1234", "lat": lat, "lon": lon, "rssi": -30.0, "alt_baro": 9000}
    for k in range(5):  # flew from north to east, the last time a minute ago
        la, lo = coverage.destination(*HOME, 60 + 6 * k, 60)
        store.add("adsb", {**plane, "lat": la, "lon": lo}, now - 300 + 50 * k, "readsb")
    store.add("aprs", {"src": "HB9AA", "path": [], "info": "!4630.00N/00718.00E>car"},
              now - 600, "direwolf")  # fmt: skip
    assert {s["kind"]: s["path"] for s in eng.live()["senders"]} == {"aprs": "unknown"}
    eng.tick()  # the ground under a sender is looked up when the history reads it
    item = {"kind": "adsb", "data": plane, "time": now - 2, "ident": "3c1234", "label": "DLH1",
            "station": "adsb"}  # fmt: skip
    monkeypatch.setattr(trafficmap, "live_aircraft", lambda paths, t: [item])
    monkeypatch.setattr(trafficmap, "adsb_paths", lambda manager: [])
    out = eng.live()
    by = {s["kind"]: s for s in out["senders"]}
    assert out["heard"] == 2 and set(by) == {"adsb", "aprs"}
    p = by["adsb"]
    assert p["label"] == "DLH1" and p["path"] == "beyond" and p["trail"] == []  # behind the wall
    assert p["azimuth"] == pytest.approx(90, abs=0.2) and p["km"] == pytest.approx(60, abs=0.5)
    assert p["against_db"] < -15  # that much under this antenna's usual level
    assert out["paths"]["beyond"] == 2
    trail = next(s for s in eng.live(900)["senders"] if s["kind"] == "adsb")["trail"]
    assert len(trail) == 6 and trail[0][0] == pytest.approx(60, abs=0.2)
    assert trail[-1][0] == pytest.approx(90, abs=0.2)


def test_an_aircraft_that_left_is_gone(monkeypatch):
    from sdrbox import trafficmap

    eng = filled(n=60)  # the newest is a quarter of an hour old
    monkeypatch.setattr(trafficmap, "live_aircraft", lambda paths, t: [])
    assert eng.live(3600)["senders"] == []


def test_an_aircraft_stays_five_minutes_and_once(monkeypatch):
    eng = reception.Reception(box(Store(":memory:")), panel=Terrain())
    now = time.time()
    eng.clock = lambda: now
    lat, lon = coverage.destination(*HOME, 0, 40)
    plane = {"lat": lat, "lon": lon, "rssi": -20.0}
    add = eng.manager.message_store.add
    add("adsb", {**plane, "hex": "3c0001", "alt_baro": 9000}, now - 240, "readsb")
    add("adsb", {**plane, "hex": "3c0002", "alt_baro": 9000}, now - 320, "readsb")
    # Landed: the same aircraft, once, as it was heard last.
    add("adsb", {**plane, "hex": "3c0003", "alt_baro": 1500}, now - 200, "readsb")
    add("adsb", {**plane, "hex": "3c0003", "alt_baro": "ground"}, now - 100, "readsb")
    got = {s["ident"]: s for s in eng.live(900)["senders"]}
    assert set(got) == {"3c0001", "3c0003"}
    assert got["3c0001"]["ts"] == pytest.approx(now - 240, abs=1)
    assert got["3c0003"]["ts"] == pytest.approx(now - 100, abs=1)


def test_live_says_why_nothing_is_heard(monkeypatch, tmp_path):
    from sdrbox import trafficmap

    eng = filled(n=60)
    now = time.time()
    monkeypatch.setattr(trafficmap, "adsb_paths", lambda manager: {})
    out = eng.live(900)
    assert out["heard"] == 0 and out["receiving"] is None  # no station for aircraft
    assert out["last"] == pytest.approx(now - 900, abs=120)
    path = tmp_path / "aircraft.json"
    monkeypatch.setattr(trafficmap, "adsb_paths", lambda manager: {"adsb": path})
    assert eng.live()["receiving"] is False  # never started
    path.write_text('{"now": 1, "aircraft": []}')
    assert eng.live()["receiving"] is True  # it runs, the sky is empty
    os.utime(path, (now - 600, now - 600))
    assert eng.live()["receiving"] is False  # stopped ten minutes ago


# ---------------------------------------------------------------- demo and API


@pytest.fixture
def demo():
    eng = reception.Reception(box(None, demo=True, home=None), panel=Terrain())
    yield eng
    eng.close()


def test_demo_shows_both_setups_and_what_changed(demo):
    out = demo.answer(30)
    assert out["demo"] and out["terrain"] and out["home"] == {"lat": 46.5, "lon": 7.0}
    assert [s["label"] for s in out["setups"]] == list(reception_demo().LABELS)
    assert {s["kind"] for s in out["sources"]} == {"adsb", "aprs", "other"}
    [run] = [r for r in out["helper"]["blocked"] if r["from_deg"] <= 200 < r["to_deg"]]
    assert run["toward"] in ("SSW", "S", "SW")
    ch = out["change"]
    assert ch["label"] == "Behind the chimney" and ch["even_now"] > ch["even_before"]
    assert sum(ch["by_sector_km"][29:34]) > 500 and ch["better"] >= 4
    assert out["points"]["strong"] > 5 and out["sky"]["dots"]
    assert demo.answer(30)["points"] is out["points"]  # the same question again costs nothing
    before = demo.answer(30, setup=out["setups"][0]["id"])
    assert any(r["from_deg"] <= 320 < r["to_deg"] for r in before["helper"]["blocked"])
    only = demo.answer(30, kind="aprs")
    assert [s["kind"] for s in only["sources"]] == ["aprs"]


def reception_demo():
    from sdrbox.receptiondemo import Demo

    return Demo


@pytest.fixture
def client(monkeypatch):
    from sdrbox import invent

    monkeypatch.setattr(invent, "sdrdsp_json", Terrain())
    manager = box(None, demo=True, home=None)
    ext = reception.make_extension(SimpleNamespace(), None, manager)
    # How many of the demo's aircraft are heard depends on the moment (#298).
    ext.engine.clock = lambda: 1_798_200_000.0
    ext.attach(manager)
    app = FastAPI()
    ext.routes(app)
    ext.start()
    with TestClient(app) as c:
        yield c
    ext.stop()


def test_api(client):
    got = client.get("/api/reception", params={"days": 7}).json()
    assert got["days"] == 7 and len(got["sectors"]) == 36 and got["points"]["rows"]
    assert client.get("/api/reception", params={"days": -1}).status_code == 422
    assert client.get("/api/reception", params={"kind": "wifi"}).status_code == 400
    assert client.get("/api/reception", params={"setup": 99}).status_code == 409
    r = client.get("/api/reception", params={"survey": "20260101-000000-x"})
    assert r.status_code == 409 and "no antenna surveys" in r.json()["detail"]
    site = client.get("/api/reception/site").json()
    assert site["terrain"] and site["relief"]["cells"] == 3 and len(got["skyline"]) == 360
    layer = client.get("/api/reception/layer").json()
    assert layer["polygon"][0] == layer["polygon"][-1] and layer["points"]["rows"]
    assert [r["alt_m"] for r in layer["limits"]] == [1500, 3000, 10_000]
    wide = [max(coverage.distance_km(*HOME, *p) for p in r["polygon"]) for r in layer["limits"]]
    assert wide[0] < wide[1] < wide[2] < 500 and layer["terrain"]
    assert site["cover"] and all(len(v) == 9 for v in site["cover"].values())
    p = client.get(
        "/api/reception/path", params={"lat": 46.6, "lon": 7.1, "alt": 3000, "kind": "aprs"}
    )
    assert p.json()["asked"]["--freq"] == "144800000" and p.json()["asked"]["--to-alt"] == "3000.0"
    assert client.get("/api/reception/path", params={"lat": 99, "lon": 7}).status_code == 409


def test_api_for_the_shape_of_the_covered_space(client):
    got = client.get("/api/reception/space", params={"days": 7}).json()
    m = got["missed"]
    assert m["there"] > m["heard"] > 0.5 * m["there"] and set(m["shapes"]) == {"most", "half"}
    assert len(got["heights"]) == len(got["possible"]) == len(m["shapes"]["half"]["outer"])
    for name in ("far", "possible"):
        rows = got[name] if name == "possible" else got[name]["outer"]
        assert all(len(row) == 36 for row in rows)
    fields = m["fields"]
    assert all(len(p) == len(fields) and m["why"][p[fields.index("why")]] for p in m["points"])
    assert {o["kind"] for o in got["outlines"]} == {"adsb", "aprs", "other"} and got["low"]["cells"]
    aprs = client.get("/api/reception/space", params={"kind": "aprs"}).json()
    assert aprs["missed"] is None and [o["kind"] for o in aprs["outlines"]] == ["aprs"]
    assert client.get("/api/reception/space", params={"kind": "wifi"}).status_code == 400
    assert client.get("/api/reception/space", params={"setup": 99}).status_code == 409
    # The same surfaces for Google Earth, hidden until they are asked for.
    kml = client.get("/api/reception/kml", params={"days": 7}).text
    for name in ("Heard half of the time", "Heard 9 times of 10"):
        assert f"<name>{name}</name><visibility>0</visibility>" in kml
    assert kml.count("<Polygon>") > 300


def test_api_for_the_land_around_and_a_station_on_it(client):
    land = client.get("/api/reception/land", params={"height": 9, "other": 2}).json()
    assert land["radius_km"] == 200 and land["ways"] == {"agl_m": 9, "other_m": 2}
    lean = client.get("/api/reception/land", params={"height": 9, "relief": False}).json()
    assert lean["heights"] is None and lean["ways"]["other_m"] == 10
    for bad in ({}, {"height": 0}, {"height": 9, "other": 201}, {"height": 9, "other": "x"}):
        assert client.get("/api/reception/land", params=bad).status_code == 422
    at = {"lat": 46.6, "lon": 7.1}
    asked = client.get(
        "/api/reception/path", params={**at, "agl": 10, "freq": 145e6, "bands": "50.3e6,435000000"}
    ).json()["asked"]
    assert asked["--to-agl"] == "10" and asked["--freq"] == "145000000"
    assert asked["--bands"] == "50300000,435000000" and "--to-alt" not in asked
    for bad in ("x", "7e6", ",".join(["145e6"] * 13)):
        assert client.get("/api/reception/path", params={**at, "bands": bad}).status_code == 400
    assert client.get("/api/reception/path", params={**at, "agl": 900}).status_code == 422
    assert client.get("/api/reception/path", params={**at, "freq": 7e6}).status_code == 422
    assert client.get("/api/reception/site?fresh=true").json()["sight_km"] == 50


def test_api_for_plans_trend_and_live(client):
    got = client.get("/api/reception/plan", params={"height": 25})
    assert got.status_code == 200 and got.json()["then"]["height_m"] == 25
    for bad in ({}, {"height": 0}, {"height": 201}, {"height": 10, "lat": 95, "lon": 7}):
        assert client.get("/api/reception/plan", params=bad).status_code == 422
    far = client.get("/api/reception/plan", params={"height": 10, "lat": 40, "lon": 7})
    assert far.status_code == 409 and "300 km" in far.json()["detail"]
    trend = client.get("/api/reception/trend").json()
    assert len(trend["setups"]) == 2 and len(trend["blocks"]) >= 13 and trend["warning"] is None
    live = client.get("/api/reception/live", params={"trail": 900}).json()
    assert live["demo"] and live["heard"] == len(live["senders"]) >= 8
    assert sum(live["paths"].values()) == live["heard"]
    assert all(len(s["trail"]) <= 61 for s in live["senders"])
    assert client.get("/api/reception/live", params={"trail": 9e9}).status_code == 422


def test_api_for_places_nearby_and_the_file_for_google_earth(client):
    got = client.get("/api/reception/spots", params={"height": 15, "within": 10}).json()
    assert got["within_km"] == 10 and len(got["spots"]) == 2
    for bad in ({}, {"height": 0}, {"height": 10, "within": 21}, {"height": 10, "within": "x"}):
        assert client.get("/api/reception/spots", params=bad).status_code == 422
    r = client.get("/api/reception/kml", params={"days": 7, "kind": "adsb"})
    assert r.status_code == 200 and "google-earth.kml" in r.headers["content-type"]
    assert re.search(r'attachment; filename="reception-3d-[\d-]+\.kml"',
                     r.headers["content-disposition"])  # fmt: skip
    assert client.get("/api/reception/kml", params={"kind": "wifi"}).status_code == 400
    assert client.get("/api/reception/kml", params={"setup": 99}).status_code == 409
    assert client.get("/api/reception/kml", params={"days": -1}).status_code == 422


def test_the_antenna_check_joins_the_health_checks():
    manager = box(Store(":memory:"), health_checks=[])
    ext = reception.make_extension(SimpleNamespace(), None, manager)
    ext.attach(manager)
    assert [f() for f in manager.health_checks] == [[]]


def test_a_box_without_a_position_is_told_what_to_do(monkeypatch):
    manager = box(Store(":memory:"), home=None)
    ext = reception.make_extension(SimpleNamespace(), None, manager)
    ext.attach(manager)
    app = FastAPI()
    ext.routes(app)
    client = TestClient(app)
    got = client.get("/api/reception")
    assert got.status_code == 200 and got.json()["home"] is None
    assert "position" in got.json()["note"]
    assert client.get("/api/reception?kind=radar").status_code == 400
    assert client.get("/api/reception/site").status_code == 409


def test_api_marks_antenna_changes(client):
    r = client.post("/api/reception/setup", json={"label": "new mast"})
    assert r.status_code == 200 and r.json()["label"] == "new mast"
    got = client.get("/api/reception").json()
    assert len(got["setups"]) == 3 and got["sources"] == []
    assert client.post("/api/reception/setup", json=["x"]).status_code == 400
    assert client.post("/api/reception/setup", content=b"{").status_code == 400
    assert client.post("/api/reception/restart").json() == {"ok": True}
    assert len(client.get("/api/reception").json()["setups"]) == 2


def test_nothing_received_gives_an_empty_map_layer(monkeypatch):
    from sdrbox import invent

    monkeypatch.setattr(invent, "sdrdsp_json", Terrain())
    manager = box(Store(":memory:"))
    ext = reception.make_extension(SimpleNamespace(), None, manager)
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    assert c.get("/api/reception/layer").status_code == 204
    assert c.get("/api/reception").json()["sources"] == []


def test_a_finished_survey_in_3d(tmp_path):
    now = time.time()
    manager = box(Store(":memory:"))
    aircraft(manager.message_store, 60, now - 900, station="adsb")
    eng = survey.Survey(manager, survey.Folder(tmp_path / "survey"), panel=Terrain())
    manager.antenna_survey = eng
    ant = coverage.antenna({"type": "collinear", "height_m": 8})
    run = {
        "id": eng.folder.new_id(now), "name": "roof", "state": "done", "demo": False,
        "started": now - 1000, "ends": now, "finished": now, "home": list(HOME), "notes": [],
        "stations": {"adsb": "rtl"}, "gps": [], "absent": [], "ground_m": 500.0,
        "setup": {"receivers": [{"device": "rtl", "job": "adsb", "antenna": ant}]},
    }  # fmt: skip
    eng.folder.save(run)
    r3 = reception.Reception(manager, panel=Terrain())
    out = r3.answer(30, survey=run["id"])
    assert out["survey"]["name"] == "roof" and out["sources"][0]["receptions"] == 60
    assert out["judged"]["antenna"]["answered"] and out["judged"]["device"] == "rtl"
    with pytest.raises(reception.ReceptionError):
        r3.answer(30, survey="nope")
    manager.message_store = Store(":memory:")  # the decodes have expired
    with pytest.raises(reception.ReceptionError, match="no longer holds"):
        r3.answer(7, survey=run["id"])


def test_cli_reads_what_the_service_collected(tmp_path, monkeypatch):
    stations = tmp_path / "stations.yaml"
    stations.write_text(
        "location: {lat: 46.5, lon: 7.0}\n"
        "devices: {rtl: {match: {driver: rtlsdr}}}\n"
        "stations: {adsb: {device: rtl, run: decoder, decoder: readsb, freq: 1090M}}\n"
    )
    db = tmp_path / "messages.db"
    monkeypatch.setattr(survey, "default_dir", lambda explicit=None: tmp_path / "survey")

    def run(*argv):
        out = io.StringIO()
        return cli.main(
            ["--config", str(stations), "reception", "--db", str(db), *argv], out=out
        ), (out.getvalue())

    code, text = run()
    assert code == 1 and "Nothing collected yet" in text
    store = Store(db)
    aircraft(store, 2500, time.time() - 5000)
    eng = reception.Reception(box(store), panel=Terrain())
    eng.tick()
    code, text = run("--days", "7")
    assert code == 0 and "Aircraft (ADS-B 1090 MHz) on rtl: 2,500 receptions" in text
    code, text = run("--json")
    assert code == 0 and json.loads(text)["terrain"] is True

    assert json.loads(text)["missed"] is None

    code, text = run("--bands")
    assert code == 0 and "Aircraft, 1090 MHz on rtl" in text and "Nobody listened: " in text
    code, text = run("--bands", "--json")
    assert code == 0 and json.loads(text)["rows"][0]["sources"][0]["id"] == "aircraft"

    # What was missed; and nothing about it from a history that an older version kept.
    flights(store, time.time())
    while eng.step(HOME):
        pass
    code, text = run("--days", "7")
    assert code == 0 and "minutes heard, half of the airliners up to" in text
    assert "Missed: " in text and "6 dB more signal: half up to" in text
    code, text = run("--json")
    assert json.loads(text)["missed"]["reasons"]
    eng.history()._db.execute("ALTER TABLE watched RENAME TO other")
    code, text = run("--days", "7")
    assert code == 0 and "receptions" in text and "Missed" not in text
    eng.history()._db.execute("ALTER TABLE other RENAME TO watched")

    # Another height, another place, the best places and the file: with the
    # terrain read again, by this process.
    monkeypatch.setattr("sdrbox.invent.sdrdsp_json", Terrain())
    code, text = run("--height", "12")
    assert code == 0 and "12 m" in text and "ground in sight" in text
    assert text.startswith("From 12 m: ") and "of the aircraft minutes heard" in text
    assert re.search(r"heard\*.*\n +2 m +\d+ % / \d+ % ", text) and "nothing beside it" in text
    code, text = run("--at", "46.6,7.1", "--json")
    assert code == 0 and json.loads(text)["then"]["height_m"] == 5  # as high as now
    code, text = run("--at", "JN36mo", "--json")
    assert code == 0 and json.loads(text)["lat"] == pytest.approx(46.604, abs=0.001)
    code, text = run("--spots", "5", "--height", "12")
    assert code == 0 and "46.53000, 7.00000" in text and "3.3 km N" in text
    assert re.search(r"Heard as it stands: \d+ %", text)
    kml = tmp_path / "map.kml"
    code, text = run("--kml", str(kml))
    assert code == 0 and "exact position" in text and kml.read_text().startswith("<?xml")
    for argv, words in [
        (["--at", "home"], "not a place"),
        (["--at", "95,7"], "not a place"),
        (["--height", "999"], "0.5 to 200 m"),
        (["--spots", "99"], "0.5 to 20 km"),
        (["--kml", str(tmp_path / "none" / "x.kml")], "No such file"),
    ]:
        code, text = run(*argv)
        assert code == 1 and text.startswith("error: ") and words in text
    assert run("--spots", "5", "--at", "46.6,7.1")[0] == 2
    eng.stop()

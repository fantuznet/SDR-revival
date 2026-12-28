"""Aircraft that are never heard (reachnever.py): the map's own count beside that of an
online service. Everything is made up around a made-up place, and no test asks a
service: `answers` below plays it."""

import json
import math
import time
from types import SimpleNamespace

import pytest
from sdrbox.adsbonline import Comparison, Plane, elevation, watch
from sdrbox.reachnever import KEEP_RUNS, SETTLE_S, Never, both, correct, grouped, spot
from sdrbox.store import Store
from test_reception import HOME, Terrain, box, wall

from sdrbox import adsbonline, coverage, reach3d, reachnever, reception, trafficmap

START = 1_798_200_000.0
KMH = 400.0


def flight(k, ts, alt=11_000.0):
    """Aircraft k at that time: it crosses the sky in 110 minutes, 10 to 90 km beside the
    antenna, and is over the antenna's side in the middle of the hour compared."""
    course, side = 47.0 * k % 360, 10 + 80 * ((k * 0.37) % 1)
    along = (ts - START - 1800) / 3600 * KMH + 30 * ((k * 0.61) % 1)
    lat, lon = coverage.destination(*coverage.destination(*HOME, course, along), course + 90, side)
    return lat, lon, alt, course


def hears(k, ts):
    """The truth: a third is never heard, a third always, a third every other 5 minutes."""
    return k % 3 == 1 or (k % 3 == 2 and int(ts // 300) % 2 == 0)


class World:
    """A made-up sky with its clock, a receiver that stores once a minute, the map that
    reads the store every two minutes, and a service that knows every aircraft."""

    def __init__(self, n=36, tmp_path=None, **more):
        self.now, self.n = START - 1500.0, n
        self.store = Store(":memory:")
        self.engine = reception.Reception(
            box(self.store, **more), tmp_path and tmp_path / "r.db",
            Terrain(lines=wall(first=0, last=0)), lambda: self.now,
        )  # fmt: skip
        self.part = adsbonline.never_heard(SimpleNamespace(reception=self.engine))
        self._stored = self._read = -math.inf
        self.asked = 0
        self.silent = ()

    def clock(self):
        return self.now

    def docs(self):
        rows = [{"hex": f"4b{k:04x}", "seen": 1.0, "seen_pos": 1.5} for k in range(self.n)
                if hears(k, self.now)]  # fmt: skip
        return {"adsb": {"now": self.now, "aircraft": rows}, "far": None}

    def answers(self, place, nm):
        assert place == HOME
        self.asked += 1
        if any(a <= self.now < b for a, b in self.silent):
            raise ValueError("no answer")
        rows = []
        for k in range(self.n):
            lat, lon, alt, _ = flight(k, self.now)
            rows.append({"hex": f"4b{k:04x}", "type": "adsb_icao", "lat": lat, "lon": lon,
                         "alt_geom": alt / 0.3048, "seen_pos": 0.5})  # fmt: skip
        return {"ac": rows}

    def sleep(self, seconds):
        self.now += seconds
        if self.now - self._stored >= 60:
            self._stored = self.now
            self.store.add_many([
                ("adsb", {"hex": f"4b{k:04x}", "lat": lat, "lon": lon, "alt_baro": alt / 0.3048,
                          "gs": KMH / 1.852, "track": course, "rssi": -20.0}, self.now, "readsb")
                for k in range(self.n) if hears(k, self.now)
                for lat, lon, alt, course in [flight(k, self.now)]
            ])  # fmt: skip
        if self.now - self._read >= 120:
            self._read = self.now
            while self.engine.step(HOME):
                pass

    def run_until(self, ts):
        while self.now < ts:
            self.sleep(5.0)

    def compare(self, seconds, part=True):
        comparison = Comparison(HOME)
        if part:
            self.part.begin(comparison)
        watch(comparison, self.docs, seconds, lambda text: None, self.answers, self.clock,
              self.sleep)  # fmt: skip
        if part:
            self.part.end()
        return comparison


def test_both_counts_of_a_sky_whose_truth_is_known(tmp_path):
    world = World(tmp_path=tmp_path)
    world.run_until(START)
    world.compare(3600)
    waiting = world.part.answer(1)
    assert waiting["compared"] == 0 and waiting["total"]["over"] is None
    assert waiting["waits_until"] == pytest.approx(world.now + SETTLE_S, abs=20)
    world.run_until(START + 3600 + SETTLE_S + 60)
    got = world.part.answer(1)
    assert got["compared"] == 1 and got["waits_until"] is None and got["device"] == "rtl"
    [run] = got["runs"]
    assert run["ready"] and run["aircraft"] == 36 and run["heard"] == 24
    assert run["minutes"] == pytest.approx(60, abs=1)
    service, own = got["total"]["service"], got["total"]["own"]
    # Every aircraft in every minute; a third always and a third half of the time.
    assert service["there"] == pytest.approx(36 * 60, rel=0.03)
    assert service["share"] == pytest.approx(1 / 2, abs=0.03)
    # Those of whom nothing was ever heard, and nothing else, are missing from the own count.
    assert service["never"] == pytest.approx(12 * 60, rel=0.03)
    assert own["there"] == pytest.approx(24 * 60, rel=0.05)
    assert own["share"] == pytest.approx(3 / 4, abs=0.04)
    assert got["total"]["over"] == pytest.approx(1 / 4, abs=0.05)
    # The same minutes stand in each way of cutting the sky.
    for cut in ("rings", "ways", "heights"):
        for side in ("own", "service"):
            assert sum(r[side]["there"] for r in got[cut]) == got["total"][side]["there"]
    known = [r for r in got["rings"] if r["over"] is not None]
    assert len(known) >= 3 and all(r["over"] > 0.1 for r in known)
    # The period holds the same sky: corrected it is the truth, the own count is not.
    assert got["period"]["share"] == pytest.approx(3 / 4, abs=0.06)
    assert got["period"]["corrected"] == pytest.approx(1 / 2, abs=0.06)

    # Reading twice counts once, also after a new start of the box.
    while world.engine.step(HOME):
        pass
    assert world.part.answer(1)["total"] == got["total"]
    world.engine.close()
    again = World(tmp_path=tmp_path)
    again.now = world.now
    assert again.part.answer(1)["total"] == got["total"]
    # Nothing of the service is kept but sums: no aircraft, no place, no time of one.
    db = again.engine.history()._db
    names = [c[1] for t in again.part.tables for c in db.execute(f"PRAGMA table_info({t})")]
    assert not {"ident", "hex", "lat", "lon", "address"} & set(names)
    assert "4b00" not in json.dumps(db.execute("SELECT * FROM never_runs").fetchall())


def test_the_map_counts_the_same_with_and_without_a_comparison():
    sums = []
    for part in (True, False):
        world = World(n=12)
        world.run_until(START)
        world.compare(1200, part)
        world.run_until(START + 3600)
        hist = world.engine.history()
        [setup] = hist.setups()
        sums.append([hist.cells(setup["id"], table=t) for t in hist.TABLES])
    assert sums[0] == sums[1] and all(sums[0])


def test_minutes_without_an_answer_count_on_neither_side():
    world = World(n=30)
    world.silent = [(START + 900, START + 2100)]  # 20 of 60 minutes
    world.run_until(START)
    comparison = world.compare(3600)
    assert comparison.answers < world.asked
    world.run_until(START + 3600 + SETTLE_S + 60)
    got = world.part.answer(1)
    assert got["runs"][0]["minutes"] == pytest.approx(40, abs=2)
    assert got["total"]["service"]["there"] == pytest.approx(30 * 40, rel=0.05)
    assert got["total"]["own"]["there"] == pytest.approx(20 * 40, rel=0.07)
    assert got["total"]["over"] == pytest.approx(1 / 4, abs=0.06)


def test_a_radio_that_is_off_misses_nothing():
    tally = reachnever.Tally()
    comparison = Comparison(HOME)

    def minute(k, stations):
        for step in range(4):
            now = START + 60 * k + 15 * step
            doc = {"now": now, "aircraft": [{"hex": "4b0001", "seen": 1, "seen_pos": 1}]}
            comparison.own({s: doc for s in stations}, now)
            planes = [Plane(f"4b000{i}", now, *coverage.destination(*HOME, 90, 30 + i), 9000.0)
                      for i in (1, 2)]  # fmt: skip
            planes.append(Plane("4b0009", now, *coverage.destination(*HOME, 90, 30), 9000.0,
                                sends=False))  # fmt: skip
            comparison.online(planes, now)
            tally.add(comparison, now, 1, {"a": "rtl", "b": "airspy"})

    for k in range(10):
        minute(k, ["a", "b"] if k < 5 else ["a"])
    tally.flush()
    [run], cells = tally.rows()
    per = {}
    for _, _, device, *_, there, heard, never, _ in cells:
        old = per.get(device, (0, 0, 0))
        per[device] = tuple(a + b for a, b in zip(old, (there, heard, never), strict=True))
    # One of two is heard. An aircraft without a position of its own is in neither count.
    assert per["rtl"] == (20, 10, 10)
    there, heard, never = per["airspy"]
    # No file after the fifth minute. A healthy peer cannot extend this run.
    assert (there, heard, never) == (10, 5, 5)
    assert run[3:6] == (10, 2, 1)


@pytest.mark.parametrize(
    "second, expected",
    [
        (None, {"rtl"}),
        ({"now": 29, "aircraft": []}, {"rtl"}),  # stale
        ({"now": 60, "aircraft": [None]}, {"rtl"}),
        ({"now": 60, "aircraft": []}, {"rtl", "airspy"}),  # valid silence
    ],
)
def test_each_radio_needs_its_own_current_feed(second, expected):
    tally, comparison = reachnever.Tally(), Comparison(HOME)
    radios = {"a": "rtl", "b": "airspy"}
    for now in (30, 45, 60):
        fresh = {"now": now, "aircraft": [{"hex": "4b0001", "seen": 0, "seen_pos": 0}]}
        comparison.own({"a": fresh, "b": fresh if now < 60 else second}, now)
        comparison.online([Plane("4b0001", now, *coverage.destination(*HOME, 90, 30), 9000)], now)
        tally.add(comparison, now, 1, radios)
    tally.flush()
    _, cells = tally.rows()
    assert {c[2] for c in cells} == expected
    assert {c[2]: c[-4:-1] for c in cells}["rtl"] == (1, 1, 0)
    if "airspy" in expected:
        assert {c[2]: c[-4:-1] for c in cells}["airspy"] == (1, 0, 1)


def test_first_minute_requires_actual_sightings():
    tally, comparison = reachnever.Tally(), Comparison(HOME)
    for now in (0, 15, 30):
        # A position before time zero must stay outside the first minute.
        doc = {"now": now, "aircraft": [{"hex": "4b0001", "seen": 0, "seen_pos": now + 1}]}
        comparison.own({"a": doc, "quiet": {"now": now, "aircraft": []}}, now)
        planes = [
            Plane(h, now, *coverage.destination(*HOME, 90, 30), 9000) for h in ("4b0001", "4b0002")
        ]
        comparison.online(planes, now)
        tally.add(comparison, now, 1, {"a": "rtl", "quiet": "airspy", "missing": "roof"})
    tally.flush()
    _, cells = tally.rows()
    assert {c[2]: c[-4:-1] for c in cells} == {"rtl": (2, 0, 2)}


def test_shares_worked_out_by_hand():
    crowd = sum(1 << k for k in range(12))
    #        ring way height theirs placed silent own own_heard who
    rows = [(0, 0, 2, 100, 80, 5, 90, 88, crowd), (1, 0, 2, 200, 108, 60, 150, 117, crowd),
            (1, 6, 1, 19, 1, 0, 30, 30, crowd), (2, 6, 1, 50, 20, 0, 40, 30, 0b111)]  # fmt: skip
    near, mid, far, *_ = grouped(rows, 0, adsbonline.DISTANCES)
    assert near["service"]["share"] == 0.8 and near["own"]["share"] == 0.978
    assert near["over"] == 0.178 and near["factor"] == 0.818
    assert mid["service"] == {"there": 219, "heard": 109, "never": 60, "aircraft": 13,
                              "share": 0.498}  # fmt: skip
    assert far["over"] is None and far["service"]["share"] is None  # three aircraft
    assert both(rows[2:3])["over"] is None  # 19 minutes
    assert both([])["service"]["there"] == 0

    # 300 minutes at 10 km of which 270 were heard, 400 at 30 km with 200.
    def cell(km, n, heard):
        v = [0] * 11
        v[reach3d.N], v[reach3d.LEVELS], v[reach3d.KM], v[reach3d.ALT] = n, heard, km, 9000.0
        return v

    watched = {("adsb", "rtl", 0, 9, 1, "direct"): cell(10, 300, 270),
               ("adsb", "rtl", 7, 9, 2, "direct"): cell(30, 400, 200)}  # fmt: skip
    got = correct(watched, grouped(rows, 0, adsbonline.DISTANCES))
    assert [r["share"] for r in got["rings"][:2]] == [0.9, 0.5]
    assert got["rings"][0]["corrected"] == pytest.approx(0.9 * 0.818, abs=1e-3)
    assert got["rings"][1]["corrected"] == pytest.approx(0.5 * mid["factor"], abs=1e-3)
    true = 270 / (0.9 * 0.818) + 200 / (0.5 * mid["factor"])
    assert got["share"] == round(470 / 700, 3)
    assert got["corrected"] == pytest.approx(470 / true, abs=1e-3)
    # Too much of it where nothing was compared: no sum.
    watched["adsb", "rtl", 7, 9, 3, "direct"] = cell(150, 200, 90)
    assert correct(watched, grouped(rows, 0, adsbonline.DISTANCES))["corrected"] is None


def test_only_what_the_comparison_looks_at_counts():
    assert spot(10, 359, 9000) == (0, 11, 2) and spot(20, 0, 1499) == (1, 0, 0)
    assert spot(300, 90, 20_000) == (4, 3, 2)  # a balloon is as high as it gets
    assert spot(150, 90, 300) is None and elevation(150, 300, 5.0) < 0  # below the horizon
    assert spot(500, 90, 12_000) is None


def test_the_setup_before_and_too_little(tmp_path):
    world = World(n=12)
    assert world.part.answer(30)["runs"] == []
    world.run_until(START)
    world.compare(600)
    world.run_until(START + 600 + SETTLE_S + 60)
    got = world.part.answer(30)
    assert got["runs"] and not got["before"]
    known = got["total"]["over"]
    assert known == pytest.approx(1 / 4, abs=0.08)
    world.engine.new_setup("On the mast")
    world.sleep(5)
    world.run_until(world.now + 600)
    got = world.part.answer(30)
    assert got["before"] and got["label"] == "First setup" and got["period"] is None
    assert got["total"]["over"] == known
    # Another radio, and another kind of traffic, have no comparison.
    assert world.part.answer(30, device="nesdr")["runs"] == []
    # Asked for by its number, the old one is no setup before.
    first = world.engine.history().setups()[0]["id"]
    assert not world.part.answer(0, setup=first)["before"]
    # Read again from the start: the comparisons are gone with their setups.
    world.engine.restart()
    world.engine.catch_up(HOME)
    assert world.part.answer(30)["runs"] == []

    few = World(n=3)
    few.run_until(START)
    few.compare(600)
    few.run_until(START + 600 + SETTLE_S + 60)
    got = few.part.answer(30)
    assert got["compared"] == 1 and got["total"]["over"] is None


def test_the_oldest_comparisons_become_one_sum():
    world = World(n=6)
    world.run_until(START)
    part, hist = world.part, world.engine.history()
    [setup] = hist.setups()
    runs, day = KEEP_RUNS + 4, 86400
    for k in range(runs):
        at = round(START) - (runs - k) * day
        hist.save(lambda db, at=at: part._store(
            db, [(setup["id"], at, at + 600.0, 10, 7, 5, 1, "[]")],
            [(setup["id"], at, "rtl", 0, 1, 2, 30, 20, 4, 0b1111111)]))  # fmt: skip
    before = part.answer(30)
    for _ in range(2):  # a second time nothing is left to do
        hist.save(lambda db: part.compact(db, int(START // day)))
    after = part.answer(30)
    assert after["total"] == before["total"] and after["compared"] == before["compared"] == runs
    rows = hist.rows("never_runs", "SELECT run, minutes, aircraft, n FROM never_runs ORDER BY run")
    assert len(rows) == KEEP_RUNS + 1 and rows[0] == (0, 40, 28, 4)


# ---------------------------------------------------------------- the button on the Map page


@pytest.fixture
def pressed(tmp_path, monkeypatch):
    """The dashboard's comparison with a made-up service, and the map beside it."""
    world = World(n=9)
    world.now = time.time()
    manager = SimpleNamespace(
        settings=SimpleNamespace(demo=False, data_dir=tmp_path, location=HOME),
        config=SimpleNamespace(sections={"location": {"lat": HOME[0], "lon": HOME[1]}}),
        backend=None,
        reception=world.engine,
    )
    file = tmp_path / "aircraft.json"
    monkeypatch.setattr(trafficmap, "adsb_paths", lambda m: {"adsb": file})
    monkeypatch.setattr(adsbonline, "ASK_S", 0.02)
    monkeypatch.setattr(adsbonline, "THERE_S", 0.0)
    monkeypatch.setattr(reachnever, "THERE_S", 0.0)
    ext = adsbonline.make_extension(None, manager.config, manager)
    # An untimed feed uses the read time, including across a minute boundary.
    # A snapshot timestamped an hour ahead would fail the receiver clock check.
    rows = [{"hex": f"4b{k:04x}", "seen": 0, "seen_pos": 0} for k in range(6)]
    file.write_text(json.dumps({"aircraft": rows}))
    planes = [{"hex": f"4b{k:04x}", "lat": HOME[0] + 0.2 + k / 50, "lon": HOME[1],
               "alt_geom": 30_000, "type": "adsb_icao"} for k in range(9)]  # fmt: skip
    world.engine.ensure_setup(HOME)
    yield SimpleNamespace(world=world, ext=ext, planes=planes)
    ext.stop()


def stored(world):
    return world.engine.history().rows(
        "never_cells", "SELECT sum(theirs), sum(placed), sum(silent) FROM never_cells"
    )[0]


def test_a_comparison_that_is_stopped_half_way_stays(pressed, monkeypatch):
    monkeypatch.setattr(adsbonline, "ask", lambda place, nm: {"ac": pressed.planes})
    pressed.ext.begin(10)
    end = time.monotonic() + 10
    while pressed.ext.comparison.answers < 3 and time.monotonic() < end:
        time.sleep(0.01)
    pressed.ext.halt()
    assert not pressed.ext.running
    theirs, placed, silent = stored(pressed.world)
    assert theirs in (9, 18) and (placed, silent) == (theirs * 2 // 3, theirs // 3)
    [run] = pressed.ext.runs  # what the Map page keeps is as it was
    assert run["aircraft"] == {"heard": 6, "all": 9}


def test_a_service_that_answers_nothing_leaves_nothing(pressed, monkeypatch):
    def fails(place, nm):
        raise ValueError("no answer from adsb.fi")

    for answer in (fails, lambda place, nm: {"ac": []}):
        monkeypatch.setattr(adsbonline, "ask", answer)
        pressed.ext.begin(10)
        end = time.monotonic() + 10
        while pressed.ext.running and pressed.ext.comparison.answers < 3 and time.monotonic() < end:
            time.sleep(0.01)
        pressed.ext.halt()
        assert stored(pressed.world) == (None, None, None)
        assert pressed.world.part.fault is None and pressed.world.part._tally is None


def test_a_fault_of_the_map_does_not_stop_the_comparison(pressed, monkeypatch):
    monkeypatch.setattr(adsbonline, "ask", lambda place, nm: {"ac": pressed.planes})
    monkeypatch.setattr(reception.History, "setups", lambda self: 1 / 0)
    pressed.ext.begin(10)
    end = time.monotonic() + 10
    while pressed.ext.comparison.answers < 3 and time.monotonic() < end:
        time.sleep(0.01)
    pressed.ext.halt()
    assert pressed.ext.runs and "ZeroDivisionError" in pressed.world.part.fault


def test_the_demo_shows_a_comparison_that_is_made_up():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    engine = reception.Reception(box(demo=True), panel=Terrain(), clock=lambda: START)
    part = next(p for p in engine.parts if isinstance(p, Never))
    app = FastAPI()

    async def ask(work, *a):
        return work(*a)

    part.routes(app, ask)
    web = TestClient(app)
    got = web.get("/api/reception/never?days=30").json()
    assert got["demo"] and got["compared"] == 2 and got["minutes"] == 1800
    assert got["total"]["over"] > 0.05 and got["period"]["corrected"] < got["period"]["share"]
    assert got["total"]["service"]["heard"] == got["total"]["own"]["heard"]
    assert all(r["over"] is not None and r["over"] >= 0 for r in got["rings"])
    assert len(json.dumps(got)) < 12_000
    first = web.get("/api/reception/never?setup=1").json()
    assert first["runs"] == []  # the antenna before was never compared
    assert web.get("/api/reception/never?kind=nonsense").status_code == 400
    assert web.get("/api/reception/never?kind=aprs").json()["runs"] == []

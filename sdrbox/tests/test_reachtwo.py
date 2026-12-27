"""Two antennas in one picture (reachtwo.py): the minutes two radios of the same time
share, the space each of them covers, and the choice between them."""

import json
import math
import random
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.reachtwo import COUNTS, Two
from sdrbox.store import Store

from sdrbox import coverage, reach3d, reachtwo, reception

HOME = (46.5, 7.0)
T0 = 1_798_200_000.0
FLAT = [[[8.0, -0.09], [12.0, -0.08]]] * 360


def terrain(args, timeout=0):
    """Answers like `python -m sdrdsp.panel reception-..`, for a flat country."""
    if args[0] == "reception-heights":
        return {"heights": [500.0 for _ in args[args.index("--points") + 1].split(";")]}
    heights = args[args.index("--agl") + 1].split(",")
    return {
        "ground_m": 500.0, "radius_km": 50.0, "sight": dict.fromkeys(heights, FLAT),
        "relief": {"cells": 3, "radius_km": 50.0, "heights": [500] * 9}, "cover": {},
        "dem_dir": None, "missing_tiles": 0, "available_tiles": 1, "has_voids": False,
    }  # fmt: skip


# ---------------------------------------------------------------- minutes, by hand


class Sky:
    """Minutes of aircraft, told to the part as the map tells them."""

    def __init__(self):
        self.part = Two(SimpleNamespace())
        self.db = sqlite3.connect(":memory:")
        self.db.execute(self.part.schema)
        self.place = reach3d.Place(HOME, 500.0, {10.0: reach3d.Sight(None, 10.0)}, lambda d: 10.0)

    def minute(self, device, ident, minute, heard=True, az=92.5, km=60.0, late=0.0):
        ts = T0 + 60 * minute + late
        at = coverage.destination(*HOME, az, km)
        r = {"lat": at[0], "lon": at[1], "alt_m": 9000.0, "level": -20.0, "freq": None}
        cell = self.place.cell(r, "adsb", device, ident, ts, None)
        self.part.minute(1, device, ident, SimpleNamespace(ts=ts), heard, cell)

    def hears(self, device, ident, minutes, **how):
        for m in minutes:
            self.minute(device, ident, m, **how)

    def counts(self, a="a", b="b"):
        """Everything settled and written: the sums of one pair."""
        self.part.settle(math.inf)
        self.part.write(self.db)
        names = ", ".join(f"sum({c})" for c in COUNTS)
        row = self.db.execute(f"SELECT {names} FROM two_pairs WHERE a = ? AND b = ?", (a, b))
        return dict(zip(COUNTS, (n or 0 for n in row.fetchone()), strict=True))


def test_a_minute_is_heard_by_both_by_one_or_by_neither():
    sky = Sky()
    for radio in "ab":  # both are on before and after
        sky.hears(radio, "always", [-1, 12])
    sky.hears("a", "both", range(12))
    sky.hears("b", "both", range(12), late=20)  # each radio has a second of its own
    sky.hears("a", "first", range(10), az=182)
    sky.hears("b", "second", range(1, 8), az=272, km=160)
    # Heard by A before and after, and by nobody for four minutes in between.
    sky.hears("a", "hole", [0, 1, 2, 3, 8, 9])
    sky.hears("a", "hole", [4, 5, 6, 7], heard=False)
    assert sky.counts() == {"both_a": 14, "only_a": 16, "both_b": 14, "only_b": 7, "neither": 4}
    where = {
        (az, ring): (only_a, only_b)
        for az, ring, only_a, only_b in sky.db.execute(
            "SELECT az, ring, only_a, only_b FROM two_pairs"
        )
    }
    assert where[18, 1] == (10, 0) and where[27, 3] == (0, 7)  # toward S and W, 50 and 150 km


def test_every_other_minute_is_half():
    sky = Sky()
    sky.hears("a", "x", range(20))
    sky.hears("b", "x", range(0, 20, 2))
    sky.hears("b", "x", range(1, 20, 2), heard=False)  # what the map says about B itself
    sky.hears("b", "else", range(-1, 22))
    got = sky.counts()
    assert (got["both_a"], got["only_a"], got["both_b"]) == (10, 10, 10)
    assert (got["only_b"], got["neither"]) == (20, 0)  # while A is on


def test_one_that_is_off_misses_nothing():
    sky = Sky()
    sky.hears("a", "x", range(60))
    sky.hears("b", "y", [*range(10), *range(40, 50)], az=200)  # half an hour with another job
    got = sky.counts()
    # Up to its last aircraft before, and from the first one after: not in between.
    assert got["only_a"] == 20 and got["only_b"] == 20 and got["both_a"] == 0


def test_what_a_third_radio_hears_was_there_for_the_other_two():
    sky = Sky()
    for radio in "abc":
        sky.hears(radio, "all", range(10))
    sky.hears("c", "far", range(3, 7), km=250)
    assert sky.counts("a", "b") == {
        "both_a": 10, "only_a": 0, "both_b": 10, "only_b": 0, "neither": 4,
    }  # fmt: skip
    assert sky.counts("a", "c")["only_b"] == 4
    alone = Sky()
    alone.hears("a", "x", range(10))
    alone.part.settle(math.inf)
    assert not alone.part._found  # one radio is no pair


def test_minutes_settled_one_by_one_give_the_same():
    def fill(sky, step):
        rng = random.Random(4)
        for m in range(90):
            for k in range(6):
                for radio, share in (("a", 0.8), ("b", 0.6)):
                    heard = rng.random() < share
                    sky.minute(radio, f"x{k}", m, heard, az=60 * k, late=rng.uniform(-9, 9))
            if step and m % step == 0:
                sky.part.write(sky.db)  # as the map does after each slice it read
        return sky.counts()

    once = fill(Sky(), 0)
    assert once == fill(Sky(), 1) == fill(Sky(), 7)
    assert once["both_a"] + once["only_a"] == pytest.approx(0.8 * 540, abs=40)


def test_old_days_are_merged_and_the_table_stays_small(monkeypatch):
    sky, today = Sky(), 20_000
    row = "INSERT INTO two_pairs VALUES (1, ?, 'a', 'b', 3, 1, 1, 2, 3, 4, 5)"
    sky.db.executemany(row, [(today - k,) for k in range(400)])
    sky.part.compact(sky.db, today)
    days = [d for (d,) in sky.db.execute("SELECT day FROM two_pairs ORDER BY day")]
    assert len(days) < 60 and days[-1] == today
    assert sky.counts() == dict(zip(COUNTS, (400, 800, 1200, 1600, 2000), strict=True))
    monkeypatch.setattr(reachtwo, "MAX_ROWS", 10)
    sky.part.compact(sky.db, today)
    left = [d for (d,) in sky.db.execute("SELECT day FROM two_pairs ORDER BY day")]
    assert left == days[-10:]  # the oldest go


# ---------------------------------------------------------------- from the message store


def box(store, demo=False):
    devices = {
        d: SimpleNamespace(device=SimpleNamespace(remote=None)) for d in ("rtl", "nesdr", "vhf")
    }
    stations = {
        "adsb": SimpleNamespace(device="rtl", freq=1090e6),
        "adsb-2": SimpleNamespace(device="nesdr", freq=1090e6),
    }
    return SimpleNamespace(
        settings=SimpleNamespace(demo=demo, location=None if demo else HOME),
        config=SimpleNamespace(sections={"location": {"alt": 450}}),
        resolved=devices, station=stations.get, message_store=store,
    )  # fmt: skip


def flights(store, stations, n=16, minutes=40, end=T0):
    """Airliners that cross the sky, and which of the two stations hear them each minute:
    (both, only the first one, only the second one)."""
    rows, truth = [], [0, 0, 0]
    for i in range(n):
        course = i * 360 / n
        start = coverage.destination(*HOME, course + 180, 250)
        lat, lon = coverage.destination(*start, course + 90, 20 + 7 * i)
        for m in range(minutes):
            at = coverage.destination(lat, lon, course, 13.0 * m)
            az = coverage.bearing_deg(*HOME, *at)
            data = {"hex": f"4b{i:04x}", "lat": at[0], "lon": at[1], "alt_baro": 36000,
                    "gs": 780 / 1.852, "track": course, "rssi": -15.0}  # fmt: skip
            hear = [name for name, deaf in stations if not deaf[0] <= az < deaf[1]]
            rows += [(name, data, end - 60 * (minutes - m), "readsb") for name in hear]
            if len(hear) == 2:
                truth[0] += 1
            elif hear:
                truth[1 + (hear[0] == stations[1][0])] += 1
    store.add_many(sorted(rows, key=lambda r: r[2]))
    return truth


def reader(store, path=None, now=T0 + 3000):
    eng = reception.Reception(box(store), path, terrain, lambda: now)
    while eng.step(HOME, span=150):
        pass
    return eng


def two(eng):
    return next(p for p in eng.parts if p.name == "two")


BOTH = (("adsb", (180, 220)), ("adsb-2", (270, 320)))


def test_two_radios_of_the_same_time(tmp_path):
    store = Store(":memory:")
    both, only_a, only_b = flights(store, BOTH)
    assert only_a > 40 and only_b > 30  # the two weak sides are in it
    # Later on both hear another one: what was before is settled.
    late = {
        "hex": "4bffff",
        "lat": 46.9,
        "lon": 7.4,
        "alt_baro": 36000,
        "rssi": -9.0,
        "gs": 400,
        "track": 90,
    }
    store.add_many([(s, late, T0 + 2000, "readsb") for s in ("adsb", "adsb-2")])
    eng = reader(store, tmp_path / "r.db")
    got = two(eng).answer(7)
    assert [c["id"] for c in got["choices"]] == ["1.rtl", "1.nesdr"]
    a, _ = got["sides"]
    assert (got["a"], got["b"]) == ("1.rtl", "1.nesdr") and a["device"] == "rtl"
    pair = got["pair"]
    assert pair["sums"][:3] == [both, only_a, only_b]
    assert pair["minutes"] == sum(pair["sums"]) == sum(map(sum, pair["rings"]))
    assert [sum(d[k] for d in pair["directions"]) for k in (0, 1, 2)] == [both, only_a, only_b]
    # Only the first one hears toward WNW, only the second one toward S.
    first, second = ([d[k] for d in pair["directions"]] for k in (1, 2))
    assert sum(first[27:32]) == only_a and sum(second[18:22]) == only_b
    assert pair["adds_pct"] == [
        pytest.approx(100 * only_a / (both + only_b), abs=0.1),
        pytest.approx(100 * only_b / (both + only_a), abs=0.1),
    ]
    share = f"{100 * only_b / (both + only_a):.0f} %"
    assert f"B adds {share} to the aircraft minutes that A hears" in pair["words"]
    assert "Keeping both is worth it" in pair["verdict"]
    # The space: each of them alone where the other one is deaf.
    half = got["shapes"]["half"]
    top_a, top_b = half["a"]["outer"][-1], half["b"]["outer"][-1]
    assert min(top_a[28:31]) > 2 * max(top_b[28:31]) and min(top_b[19:21]) > 2 * max(top_a[19:21])
    assert half["pct"]["a"] > 5 and half["pct"]["b"] > 5 and got["unsure"] is None
    assert sum(half["pct"].values()) == pytest.approx(100, abs=0.2)
    assert len(json.dumps(got)) < 100_000

    # The names the other way round: the same, seen from the other side.
    turned = two(eng).answer(7, "1.nesdr", "1.rtl")
    assert turned["pair"]["sums"][:3] == [both, only_b, only_a]
    assert turned["shapes"]["half"]["pct"]["a"] == half["pct"]["b"]
    # The same one twice cannot be: the other one takes its place.
    twice = two(eng).answer(7, "1.nesdr", "1.nesdr")
    assert {twice["a"], twice["b"]} == {"1.rtl", "1.nesdr"}

    # Read again from the start, and nothing counts twice.
    eng.restart()
    eng.catch_up(HOME)
    assert two(eng).answer(7)["pair"]["sums"] == pair["sums"]
    eng.close()


def test_one_radio_before_and_after_a_change():
    store = Store(":memory:")
    now = [T0]
    eng = reception.Reception(box(store), None, terrain, lambda: now[0])
    part = two(eng)
    empty = part.answer()
    assert empty["a"] is None and "only one antenna" in empty["why"] and empty["choices"] == []
    flights(store, (("adsb", (180, 220)), ("none", (0, 360))))
    eng.catch_up(HOME)
    assert part.answer()["a"] is None  # one radio, one setup
    now[0] = T0 + 86400
    eng.new_setup("On the ridge")
    assert part.answer()["a"] is None  # nothing heard with it yet
    flights(store, (("adsb", (400, 400)), ("none", (0, 360))), end=T0 + 2 * 86400)
    now[0] = T0 + 2 * 86400
    eng.catch_up(HOME)
    got = part.answer()
    old, new = got["sides"]
    assert got["pair"] is None and new["label"] == "On the ridge" and old["until"] == new["started"]
    half = got["shapes"]["half"]
    assert half["pct"]["b"] > half["pct"]["a"] and "B covers more air" in half["verdict"]
    assert "toward S" in half["where"][1] or "between S and" in half["where"][1]
    # A box at another place: nothing there can be compared with this one.
    eng.manager.settings.location = (46.9, 7.6)
    eng.tick()
    assert part.answer()["a"] is None and part.answer()["choices"] == []


def test_too_little_to_say_how_often():
    store = Store(":memory:")
    flights(store, BOTH, n=2, minutes=20)
    got = two(reader(store)).answer()
    assert set(got["shapes"]) == {"far"} and "A and B watched too few" in got["unsure"]
    assert got["pair"]["sums"] is None and "It takes 120" in got["pair"]["words"]
    assert "verdict" not in got["pair"] and got["sides"][0]["heard_pct"] is None


# ---------------------------------------------------------------- numbers and words


def body(km, inner=0.0, rows=3):
    return {"outer": [[*km] for _ in range(rows)], "inner": [[inner] * 36 for _ in range(rows)]}


def test_the_air_that_only_one_covers():
    even, wide = [100.0] * 36, [100.0] * 18 + [200.0] * 18
    got = reachtwo._compared(body(even), body(wide), [0, 5000, 10_000])
    # A: 36 parts of 1. B: 18 of 1 and 18 of 4, so 18 * 3 of 90 are its own.
    assert got["pct"] == {"both": 40.0, "a": 0.0, "b": 60.0} and got["km"] == [100, 200]
    assert got["a"]["inner"] is None and got["where"][0] == ""
    # Deaf overhead: a hole with half the radius is a quarter of it.
    got = reachtwo._compared(body(even, 50.0), body(even), [5000])
    assert got["pct"] == {"both": 75.0, "a": 0.0, "b": 25.0}
    assert reachtwo._compared(body([0.0] * 36), body([0.0] * 36), [5000])["pct"]["both"] == 0


@pytest.mark.parametrize(
    ("ways", "words"),
    [
        ({}, ""),
        ({18: 5}, "nearly all of it toward S"),
        ({17: 5, 18: 9, 26: 4, 0: 0.5}, "nearly all of it between S and W"),
        ({35: 5, 0: 5, 1: 5}, "nearly all of it between N and NNE"),
        (dict.fromkeys(range(36), 1), "spread over many directions"),
    ],
)
def test_where_most_of_it_lies(ways, words):
    assert reachtwo.where([ways.get(i, 0) for i in range(36)]) == words


@pytest.mark.parametrize(
    ("a", "b", "words"),
    [
        (1, 2, "One of them is enough"),
        (1, 30, "B alone hears nearly everything that A hears, so A is hardly worth keeping"),
        (30, 2.9, "A alone hears nearly everything that B hears"),
        (4, 12, "Keeping both is worth it"),
        (4, 5, "Keeping both brings a little"),
    ],
)
def test_whether_both_are_worth_it(a, b, words):
    assert words in reachtwo._verdict(a, b)


@pytest.mark.parametrize(
    ("a", "b", "words"),
    [(2, 3, "nearly the same air"), (20, 22, "about as much air"), (3, 9, "B covers more air")],
)
def test_which_one_covers_more(a, b, words):
    assert words in reachtwo._body_verdict({"both": 100 - a - b, "a": a, "b": b})


def test_at_what_distance_they_are():
    assert reachtwo._ring_words([0, 1, 2, 4, 5, 0]) == " and beyond 100 km"
    assert reachtwo._ring_words([5, 4, 1, 0, 0, 0]) == " and within 100 km"
    assert reachtwo._ring_words([2, 2, 2, 2, 2, 2]) == ""


# ---------------------------------------------------------------- the demo and the address


@pytest.fixture
def client():
    eng = reception.Reception(box(None, demo=True), None, terrain, lambda: T0)
    app = FastAPI()

    async def ask(fn, *args):
        from fastapi import HTTPException

        try:
            return fn(*args)
        except reception.ReceptionError as e:
            raise HTTPException(409, str(e)) from None

    two(eng).routes(app, ask)
    with TestClient(app) as c:
        c.engine = eng
        yield c
    eng.close()


def test_the_demo_has_two_radios_and_a_change(client):
    def ask(**q):
        r = client.get("/api/reception/two", params=q)
        assert r.status_code == 200 and len(r.content) < 100_000
        return r.json()

    got = ask(days=30)
    assert got["demo"] and (got["a"], got["b"]) == ("2.rtl", "2.nesdr")
    assert [c["id"] for c in got["choices"]] == ["2.rtl", "2.nesdr", "1.rtl"]
    pair = got["pair"]
    # The second one looks toward the roof that is in the way of the first one.
    assert sum(d[2] for d in pair["directions"][18:27]) > 0.6 * pair["sums"][2]
    assert "Keeping both is worth it" in pair["verdict"] and "between S and" in pair["words"]
    assert set(got["shapes"]) == {"far", "half", "most"}
    # Heard by the first one: as many of the minutes there as the map itself says.
    both, only_a, *_ = pair["sums"]
    missed = client.engine.space(3)["missed"]
    assert both + only_a == pytest.approx(missed["heard"], rel=0.25)
    # In the other parts of the map the second one hears no aircraft.
    sources = client.engine.answer(30)["sources"]
    assert {s["device"] for s in sources if s["kind"] == "adsb"} == {"rtl"}

    before = ask(days=30, a="1.rtl", b="2.rtl")
    assert (
        before["pair"] is None and "In half of the directions" in before["shapes"]["half"]["words"]
    )
    assert before["sides"][0]["label"] == "Behind the chimney"


def test_questions_that_have_no_answer(client):
    for bad in ({"a": "9.rtl"}, {"b": "x"}, {"a": "2.rtl", "b": "2.vhf"}):
        r = client.get("/api/reception/two", params=bad)
        assert r.status_code == 409 and r.json()["detail"] == "no such antenna"
    for bad in ({"days": -1}, {"days": "x"}, {"a": "x" * 101}):
        assert client.get("/api/reception/two", params=bad).status_code == 422
    assert client.get("/api/reception/two", params={"a": "", "b": ""}).json()["a"] == "2.rtl"

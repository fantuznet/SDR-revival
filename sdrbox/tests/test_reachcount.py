"""How many of the messages arrive (reachcount.py): against made-up traffic whose
losses are known, by hand, and through the engine of the 3D reception map."""

import json
import math
import os
import random
import time
from types import SimpleNamespace

import pytest
from sdrbox.reachparts import Decode
from sdrbox.store import AircraftPoller, Store
from test_reception import Terrain, box, client  # noqa: F401

from sdrbox import coverage, reachcount, reception

HOME = (46.5, 7.0)
Count = reachcount.Count


def part(home=HOME):
    return reachcount.MessageCount(SimpleNamespace(home=lambda: home))


def plane(ts, es, km=50.0, az=90.0, ident="4b1805", device="rtl", **more):
    lat, lon = coverage.destination(*HOME, az, km)
    data = {"lat": lat, "lon": lon, "alt_baro": 33000, "rssi": -20.0, "es": es, **more}
    return Decode(ts, "adsb", device, "adsb", ident, data)


def ship(ts, speed=9.0, km=12.0, az=200.0, ident="269000001", **more):
    lat, lon = coverage.destination(*HOME, az, km)
    data = {"type": 1, "status": 0, "speed": speed, "course": 90.0, "lat": lat, "lon": lon,
            "channel": "A", **more}  # fmt: skip
    return Decode(ts, "ais", "vhf", "ais", ident, data)


def counted(*decodes, setup_at=lambda ts: 1):
    p = part()
    p.read(list(decodes), setup_at)
    return p.found


def sums(found):
    return reachcount.total(found.values())


def told(found, kind="adsb"):
    cells = {}
    for (_, _, k, device, *cell), c in found.items():
        cells.setdefault((k, device), {}).setdefault(tuple(cell), reachcount.nothing()).add(c)
    return reachcount.judge(cells, kind)


# ---------------------------------------------------------------- traffic with known losses


def flights(n, clear, limit=-38.0, at_1km=8.0, fade=2.5, over=None, seed=1):
    """Every message of `n` aircraft that fly past, each with a level of its own. It
    is lost under `limit`, or in 1 - `clear` of all cases whatever its level is."""
    rng = random.Random(seed)
    out, sent, got, weak = [], 0, 0, 0
    for k in range(n):
        es, level = [0, 0, 0, 0, k], None
        power, turn = rng.gauss(0, 3), rng.uniform(0, 360)
        side, x, t = rng.uniform(-200, 200), -200.0, 7.0 * k
        while x < 200:
            x += 20
            t += 60 + rng.uniform(0, 5)
            km = max(1.0, math.hypot(side, x))
            az = (turn + math.degrees(math.atan2(side, x))) % 360
            mean = at_1km - 20 * math.log10(math.hypot(km, 10)) + power
            chance = clear if over is None or mean < over else clear - 0.25
            before = sum(es[:4])
            for i in range(250):  # 125 positions and 125 velocities
                sent += 1
                now = mean + rng.gauss(0, fade)
                if now < limit:
                    weak += 1
                elif rng.random() < chance:
                    got += 1
                    es[2 * (i % 2)] += 1
                    level = now if level is None else 0.8 * level + 0.2 * now
            if sum(es[:4]) > before:
                out.append(plane(t, list(es), km, az, f"{k:06x}", rssi=min(-1.0, level)))
    out.sort(key=lambda d: d.ts)
    return out, sent, got, weak


@pytest.mark.parametrize("clear", [0.88, 0.6, 1.0])
def test_what_the_strongest_lose_is_found(clear):
    traffic, sent, got, weak = flights(60, clear)
    out = told(counted(*traffic))
    assert out["why"]["state"] == "ok" and out["why"]["over_db"] is None
    assert out["why"]["top"] == pytest.approx(clear, abs=0.03)
    assert abs(out["why"]["top"] - clear) <= out["why"]["error"] + 0.01
    # The share of all, and what became of the rest, as they really were.
    assert out["share"] == pytest.approx(got / sent, abs=0.03)
    parts = out["parts"]
    assert sum(parts.values()) == pytest.approx(1, abs=1e-3)
    assert parts["weak"] == pytest.approx(weak / sent * clear, abs=0.04)
    assert parts["always"] == pytest.approx(1 - clear, abs=0.03)
    rings = [r for r in out["rings"] if r["enough"]]
    assert len(rings) >= 5 and rings[0]["share"] > rings[-1]["share"]
    assert 0.99 < rings[0]["soon"] <= 1 and all(r["share"] <= 1 for r in rings)


def test_an_overdriven_radio_is_found():
    traffic, sent, got, weak = flights(60, 0.9, at_1km=20.0, over=-15.0)
    out = told(counted(*traffic))
    assert abs(out["why"]["over_db"] + 15) <= reachcount.LEVEL_DB
    assert out["why"]["top"] == pytest.approx(0.9, abs=0.03)
    really = (sent - got - weak - 0.1 * (sent - weak)) / sent  # beyond what all of them lose
    assert really > 0.01 and out["parts"]["over"] == pytest.approx(really, rel=0.4)


def test_a_weak_antenna_does_not_know_what_the_strongest_would_lose():
    traffic, *_ = flights(120, 0.88, at_1km=-8.0)
    out = told(counted(*traffic))
    assert out["why"]["state"] == "rising" and out["parts"] is None
    # At most so many are lost at any level: more than the 12 % they were made with.
    assert out["why"]["from_db"] is None and 0.12 < 1 - out["why"]["top"] < 0.6
    few = told(counted(*flights(60, 0.88, at_1km=-4.0)[0]))
    assert few["why"]["state"] == "few" and few["why"]["top"] is None and few["parts"] is None


def shipping(p, speed, every, seed=1, turning=0.0, one=False, ships=25, hours=2, **more):
    """Reports of ships by the table, each of which arrives with the chance `p`."""
    rng = random.Random(seed)
    out, sent = [], 0
    for k in range(ships):
        t = rng.uniform(0, 3000)
        end, km, az, course, quick = t + 3600 * hours, rng.uniform(5, 19), 14.4 * k, 90, 0.0
        while t < end:
            if rng.random() < turning:
                quick = t + rng.uniform(30, 90)
            course = (course + 8) % 360 if t < quick else course
            t += (every / 3 if t < quick else every) * rng.uniform(0.95, 1.05)
            sent += 1
            if rng.random() < p and not (one and sent % 2):
                out.append(ship(t, speed, km, az, str(k), course=course,
                                channel="AB"[sent % 2], **more))  # fmt: skip
    return sorted(out, key=lambda d: d.ts), sent


@pytest.mark.parametrize(
    ("p", "speed", "every", "more"),
    [
        (0.7, 9, 10, {}),
        (0.3, 9, 10, {}),
        (0.1, 9, 10, {}),
        (0.7, 18, 6, {}),
        (0.6, 6, 30, {"type": 18, "cs": True}),
        (0.6, 18, 15, {"type": 18, "cs": False}),
        (0.7, 0.4, 180, {"status": 1, "hours": 10}),
        (0.7, 9, 10, {"turning": 0.02}),
    ],
)
def test_the_share_of_the_ships_is_the_one_they_were_made_with(p, speed, every, more):
    traffic, _ = shipping(p, speed, every, **more)
    out = told(counted(*traffic), "ais")
    assert out["enough"] and out["share"] == pytest.approx(p, abs=0.03)
    assert not out["channels"]["one"]


def test_a_receiver_on_one_channel_gets_half_and_is_told_so():
    traffic, sent = shipping(0.9, 9, 10, one=True)
    out = told(counted(*traffic), "ais")
    assert (out["channels"]["one"] and out["channels"]["b"] == 0) or out["channels"]["a"] == 0
    assert out["share"] == pytest.approx(len(traffic) / sent, abs=0.02) and out["share"] < 0.5


# ---------------------------------------------------------------- by hand: aircraft


def test_two_rows_of_one_aircraft():
    # 60 s: 120 positions and 120 velocities were sent, 90 and 60 arrived.
    found = counted(plane(1000, [10, 0, 20, 3, 7]), plane(1060, [100, 0, 80, 9, 7]))
    [((setup, day, kind, device, way, ring, level), c)] = found.items()
    assert (setup, day, kind, device, way) == (1, 0, "adsb", "rtl", 4)
    assert reachcount.RINGS["adsb"][ring] == 50 and level == -7  # -21 to -18 dB
    assert c[Count.N] == 1 and c[Count.S] == 60 and c[Count.SENT] == 240 and c[Count.GOT] == 150
    assert c.share == 0.625 and c.senders == 1
    assert c[Count.SOON] == pytest.approx(60 * (1 - 0.25**20))


def test_a_long_stretch_is_spread_over_its_way():
    found = counted(plane(0, [0, 0, 0, 0, 7], km=20), plane(180, [180, 0, 180, 0, 7], km=98))
    c = sums(found)
    assert c[Count.N] == 3 and c.share == 0.5 and c[Count.SENT] == pytest.approx(720)
    assert sorted(key[5] for key in found) == [2, 3, 4]  # at 33, 59 and 85 km


def test_an_aircraft_that_sends_no_velocity():
    c = sums(counted(plane(0, [0, 0, 0, 0, 7]), plane(60, [60, 0, 0, 0, 7])))
    assert c[Count.SENT] == 120 and c.share == 0.5
    # So few positions may as well have lost their velocities.
    c = sums(counted(plane(0, [0, 0, 0, 0, 7]), plane(60, [6, 0, 0, 0, 7])))
    assert c[Count.SENT] == 240


@pytest.mark.parametrize(
    "second",
    [
        {"ts": 60, "es": [90, 0, 90, 0, 8]},  # followed anew: the mark differs
        {"ts": 60, "es": [4, 0, 90, 0, 7]},  # fewer than before
        {"ts": 60, "es": [90, 3, 90, 0, 7]},  # it was on the ground in between
        {"ts": 1000, "es": [900, 0, 900, 0, 7]},  # nobody knows where it was
        {"ts": 60, "es": [900, 0, 900, 0, 7]},  # more than it can have sent
        {"ts": 60, "es": [90, 0, 90, 0, 7], "device": "other"},  # another radio
        {"ts": 60, "es": [90, 0, 90, 0, 7], "type": "tisb_icao"},  # sent by a ground station
        {"ts": 60, "es": None},  # another decoder
        {"ts": 60, "es": [90, 0, 90]},
        {"ts": 60, "es": [90, 0, "90", 0, 7]},
        {"ts": 60, "es": [90, 0, 90, 0, 7], "km": 420},  # further than any aircraft is heard
    ],
)
def test_what_cannot_be_compared_is_not_counted(second):
    first = plane(0, [10, 0, 10, 0, 7], km=second.get("km", 50))
    assert counted(first, plane(**second)) == {}


def test_a_restarted_decoder_begins_again():
    rows = [plane(0, [500, 0, 500, 0, 7]), plane(60, [60, 0, 60, 0, 9]),
            plane(120, [120, 0, 120, 0, 9])]  # fmt: skip
    c = sums(counted(*rows))
    assert c[Count.N] == 1 and c.share == 0.5


def test_rows_close_together_wait_for_a_longer_stretch():
    """A new flight number is stored at once, ten seconds after the last row."""
    rows = [plane(0, [0, 0, 0, 0, 7]), plane(10, [10, 0, 10, 0, 7]), plane(60, [60, 0, 60, 0, 7])]
    c = sums(counted(*rows))
    assert c[Count.N] == 1 and c[Count.S] == 60 and c.share == 0.5


def test_a_row_without_a_new_place_does_not_end_the_stretch():
    rows = [plane(0, [0, 0, 0, 0, 7]), plane(60, [0, 0, 60, 0, 7]), plane(120, [60, 0, 120, 0, 7])]
    nowhere = plane(90, [20, 0, 90, 0, 7])
    del nowhere.data["lat"]
    c = sums(counted(*rows[:2], nowhere, rows[2]))
    assert c[Count.S] == 120 and c[Count.GOT] == 180 and c[Count.SENT] == 480


def test_a_stretch_belongs_to_one_antenna_setup():
    rows = [plane(60 * i, [60 * i, 0, 60 * i, 0, 7]) for i in range(4)]
    found = counted(*rows, setup_at=lambda ts: 1 if ts < 90 else 2)
    assert {key[0]: c[Count.N] for key, c in found.items()} == {1: 1, 2: 1}
    assert counted(*rows, setup_at=lambda ts: None) == {}  # from another place


def test_the_chance_of_a_place_within_ten_seconds():
    assert reachcount.soon(0) == 0 and reachcount.soon(1) == 1
    assert reachcount.soon(0.1) == pytest.approx(1 - 0.9**20)
    assert reachcount.level_step(None) == reachcount.NO_LEVEL
    assert [reachcount.level_step(v) for v in (0.4, -0.1, -3, -3.1, -99)] == [-1, -1, -1, -2, -20]


# ---------------------------------------------------------------- by hand: ships


@pytest.mark.parametrize(
    ("said", "every"),
    [
        ({"speed": 9, "status": 0}, 10),
        ({"speed": 18, "status": 0}, 6),
        ({"speed": 30, "status": 0}, 2),
        ({"speed": 0.1, "status": 5}, 180),
        ({"speed": 0.1, "status": 1}, 180),
        ({"speed": 6, "status": 1}, 10),  # the anchor drags
        ({"speed": 0.1, "status": 0}, 10),  # stopped, not at anchor
        ({"speed": 0.1}, None),  # at anchor or not?
        ({"speed": 14.2, "status": 0}, None),  # near the limit
        ({"speed": 102.3, "status": 0}, None),  # "not available"
        ({"status": 0}, None),
        ({"type": 18, "speed": 0.5, "cs": True}, 180),
        ({"type": 18, "speed": 20, "cs": True}, 30),
        ({"type": 18, "speed": 8, "cs": False}, 30),
        ({"type": 18, "speed": 20, "cs": False}, 15),
        ({"type": 18, "speed": 30, "cs": False}, 5),
        ({"type": 18, "speed": 8}, 30),  # the same for both kinds of class B
        ({"type": 18, "speed": 20}, None),
    ],
)
def test_how_often_a_ship_reports(said, every):
    assert reachcount.interval({"type": 1, **said}) == every


def test_a_ship_by_hand():
    # 10 s apart by its speed; 41 s later the fourth one arrives, then the next.
    found = counted(ship(0), ship(41, channel="B"), ship(51))
    [((*_, way, ring, level), c)] = found.items()
    assert way == 9 and reachcount.RINGS["ais"][ring] == 10 and level == reachcount.NO_LEVEL
    assert c[Count.SENT] == 5 and c[Count.GOT] == 2 and c.share == 0.4
    assert (c[Count.A], c[Count.B]) == (1, 1)


@pytest.mark.parametrize(
    "second",
    [
        ship(0.2),  # the same one twice
        ship(3000),  # it left, or it was switched off
        ship(30, repeat=1),  # what a repeater heard
        ship(30, type=5),  # name and voyage
        ship(30, type=4),  # a base station
        ship(30, speed=None),
        ship(30, course=150.0),  # it turns: faster, and nobody knows since when
        ship(3),  # faster than its speed says
    ],
)
def test_ships_that_say_nothing_about_what_was_missed(second):
    assert counted(ship(0), second) == {}


def test_never_more_than_was_sent():
    """Between two intervals the slower one counts, and one report is at least one."""
    found = counted(*(ship(8.0 * i) for i in range(200)))
    assert sums(found).share == 1.0
    fast = counted(ship(0, speed=18), ship(12, speed=9), ship(18, speed=18))
    assert sums(fast).share == 1.0


# ---------------------------------------------------------------- too little


def test_nothing_and_too_little_are_said():
    assert told({}) is None
    few = told(counted(plane(0, [0, 0, 0, 0, 7]), plane(60, [60, 0, 60, 0, 7])))
    assert few["enough"] is False and "share" not in few and few["n"] == 1
    assert reachcount.split({})["state"] == "few"


def test_a_direction_is_compared_at_the_distances_of_its_traffic():
    def cell(got, n=40):
        return Count([n, 2**60 - 1, 60.0 * n, 100.0, got, 0.0, 0.0, 0, 0])

    # Only far traffic in the north: 30 % there is as good as everywhere else.
    patches = {(0, 9): cell(30), (4, 2): cell(90), (4, 9): cell(30), (8, 2): cell(50)}
    whole = {2: cell(140), 9: cell(60)}
    whole[2][Count.SENT] = whole[9][Count.SENT] = 200.0
    ways = reachcount.ways_of(patches, whole, (30, 5))
    assert ways[0]["share"] == ways[0]["usual"] == 0.3
    assert ways[4] == {"share": 0.6, "usual": 0.5, "n": 80, "senders": ways[4]["senders"]}
    assert ways[8]["share"] == 0.5 and ways[8]["usual"] == 0.7
    assert ways[1] is None


# ---------------------------------------------------------------- through the engine


def hour(store, start, share=0.5, planes=12, first=0):
    """An hour of aircraft in the store, one row a minute each."""
    rows = []
    for k in range(planes):
        for i in range(61):
            n = round(120 * share) * i
            d = plane(0, [n, 0, n, 0, k], km=60 + k, az=30 * k)
            rows.append(("adsb", {"hex": f"4b{first + k:04x}", **d.data}, start + 60 * i, "readsb"))
    store.add_many(sorted(rows, key=lambda r: r[2]))


def engine(store):
    return reception.Reception(box(store), panel=Terrain())


def count_of(eng):
    [part] = [p for p in eng.parts if p.name == "count"]
    return part


def test_the_store_is_read_once(tmp_path):
    store = Store(":memory:")
    now = time.time()
    hour(store, now - 7200)
    eng = engine(store)
    while eng.step(HOME, span=17):
        pass
    out = count_of(eng).told(30)
    assert out["aircraft"]["share"] == 0.5 and out["aircraft"]["n"] == 12 * 60
    assert out["aircraft"]["senders"] == pytest.approx(12, abs=1) and out["ships"] is None
    eng.catch_up(HOME)
    assert count_of(eng).told(30)["aircraft"]["n"] == 12 * 60
    # Newer rows count from there on, and all of them again after a restart.
    hour(store, now - 3000, share=1.0, first=100)
    eng.catch_up(HOME)
    assert count_of(eng).told(30)["aircraft"]["share"] == 0.75
    eng.restart()
    eng.catch_up(HOME)
    again = count_of(eng).told(30)["aircraft"]
    assert again["share"] == 0.75 and again["n"] == 24 * 60
    assert eng.collecting().get("faults") is None
    # A new setup of the antenna starts empty and leaves the old one as it was.
    old = eng.history().setups()[0]["id"]
    eng.new_setup("On the mast")
    assert count_of(eng).told(30)["aircraft"] is None
    assert count_of(eng).told(30, setup=old)["aircraft"]["n"] == 24 * 60


def test_from_the_file_of_the_decoder_to_the_answer(tmp_path):
    """What sdrdsp/adsb.py writes: the counts pass the message store as they are."""
    store, path = Store(":memory:"), tmp_path / "aircraft.json"
    poller, start = AircraftPoller(store), time.time() - 7300
    for i in range(0, 7200, 20):
        flying = [plane(0, [i, 0, i, i // 10, k], km=60 + k, az=30 * k).data for k in range(10)]
        rows = [{"hex": f"4b{k:04x}", "seen": 0.1, "messages": 9 * i, **row}
                for k, row in enumerate(flying)]  # fmt: skip
        path.write_text(json.dumps({"now": start + i, "aircraft": rows}))
        os.utime(path, (i, i))
        poller.poll_file("adsb", path, now=start + i)
    assert store.search(kind="adsb")["items"][0]["data"]["es"][4] == 9
    eng = engine(store)
    eng.catch_up(HOME)
    out = count_of(eng).told(30)["aircraft"]
    assert out["share"] == 0.5 and out["minutes"] == 10 * 119


def test_what_another_decoder_stored_counts_nothing():
    store = Store(":memory:")
    now = time.time()
    data = {k: v for k, v in plane(0, None).data.items() if k != "es"}
    store.add_many([("adsb", {"hex": "4b1805", **data}, now - 600 + 60 * i, "readsb")
                    for i in range(9)])  # fmt: skip
    eng = engine(store)
    eng.catch_up(HOME)
    assert count_of(eng).told(30) == {"days": 30, "aircraft": None, "ships": None}


def test_old_days_are_merged_and_the_table_is_bounded(monkeypatch):
    eng = engine(Store(":memory:"))
    eng.step(HOME)  # opens the first setup
    hist, p = eng.history(), count_of(eng)
    setup, today = hist.setups()[0]["id"], int(time.time() // 86400)
    row = [2, 5, 120.0, 480.0, 240.0, 120.0, 100.0, 1, 1]
    for day in range(today - 119, today + 1):
        p.found[setup, day, "adsb", "rtl", 3, 4, -7] = Count(row)
        hist.save(p.write)

    def rows():
        return hist._db.execute(
            "SELECT count(*), sum(n), sum(got), min(day) FROM arrived"
        ).fetchone()

    assert rows()[0] == 120
    hist.save(lambda db: p.compact(db, today))
    n, seen, got, _ = rows()
    assert n < 60 and seen == 240 and got == 240.0 * 120
    [who] = hist._db.execute("SELECT DISTINCT who FROM arrived").fetchone()
    assert who == 5
    assert p.told(30)["aircraft"]["n"] >= 60
    monkeypatch.setattr(reachcount, "MAX_ROWS", 10)
    hist.save(lambda db: p.compact(db, today))
    assert rows()[0] <= 10 and rows()[3] > today - 30


def test_api(client):  # noqa: F811
    r = client.get("/api/reception/count", params={"days": 30})
    out = r.json()
    air, sea = out["aircraft"], out["ships"]
    assert r.status_code == 200 and len(r.content) < 30_000
    # The demo loses 12 % of everything to messages at the same time.
    assert air["why"]["state"] == "ok" and air["why"]["top"] == pytest.approx(0.88, abs=0.03)
    assert air["share"] < air["why"]["top"] and air["rings"][-1]["share"] < 0.6
    # Its chimney stands in the south-south-west.
    behind = min((w for w in air["ways"] if w), key=lambda w: w["share"] - w["usual"])
    assert air["ways"].index(behind) in (8, 9, 10) and behind["usual"] - behind["share"] > 0.2
    assert air["device"] != sea["device"] and 0.3 < sea["share"] < 0.9
    assert client.get("/api/reception/count", params={"kind": "ais"}).json()["aircraft"] is None
    aprs = client.get("/api/reception/count", params={"kind": "aprs"}).json()
    assert aprs["aircraft"] is None and aprs["ships"] is None
    one = client.get("/api/reception/count", params={"device": sea["device"]}).json()
    assert one["aircraft"] is None and one["ships"]["share"] == sea["share"]
    assert client.get("/api/reception/count", params={"kind": "wifi"}).status_code == 400
    assert client.get("/api/reception/count", params={"setup": 99}).status_code == 409
    assert client.get("/api/reception/count", params={"days": -1}).status_code == 422

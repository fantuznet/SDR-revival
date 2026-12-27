"""Reception by the hour of the day, and the days that can be played again
(reachhours.py): the arithmetic against a made-up antenna whose truth is known, and
the part inside the reception map."""

import json
import math
import random
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.reachhours import AROUND, LEAN, SILENT_MIN, Hour, Seen
from sdrbox.store import Store
from test_reception import HOME, Terrain, box, flights, wall

from sdrbox import coverage, invent, reachhours, reachmiss, reception

NOON = 1_798_200_000.0 // 86400 * 86400 + 43200


def cell(km, azimuth=90.0, deg=5.0, path="direct"):
    return ("adsb", "rtl", int(azimuth // 5), 0, 0, path), [
        1, 0, 0.0, 1, 0.0, km, 46.5, 7.0, 10_000.0, deg, 0.0,
    ]  # fmt: skip


# ---------------------------------------------------------------- counting


def test_only_like_aircraft_are_compared():
    one = reachhours.stratum(cell(100))
    assert one == reachhours.stratum(cell(119, azimuth=104, deg=2.0))
    for other in (cell(121), cell(100, azimuth=105), cell(100, deg=1.9), cell(100, path="edge")):
        assert reachhours.stratum(other) != one
    assert reachhours.stratum(cell(9, 0, -1)) == 0
    assert reachhours.stratum(cell(900, 359, 80, "beyond")) == 24 * AROUND - 1
    assert reachhours.stratum(cell(9, path="unknown")) == reachhours.stratum(cell(9, path="beyond"))


@given(st.lists(st.tuples(st.integers(0, 59), st.integers(0, 40), st.booleans()), max_size=80),
       st.integers(0, 80))  # fmt: skip
def test_an_hour_in_two_halves_is_the_same_hour(minutes, cut):
    whole, first, second = Hour(), Hour(), Hour()
    for i, (minute, where, heard) in enumerate(minutes):
        for into in (whole, first if i < cut else second):
            into.add(f"4b{where:04x}", minute, where, heard, -20.0 if heard and where % 2 else None)
    kept = Hour(first.there, first.heard, first.who, first.on, first.packed())
    got = kept.merge(second)
    assert (got.there, got.heard, got.who, got.on) == (
        whole.there,
        whole.heard,
        whole.who,
        whole.on,
    )
    assert got.packed() == whole.packed()
    assert whole.on.bit_count() == len({m for m, *_ in minutes})


@pytest.mark.parametrize("ident", ["4b1f02", "~4b1f02", "000001", "ffffff"])
def test_an_address_is_kept_as_a_number(ident):
    assert reachhours.name_of(reachhours.number_of(ident)) == ident


def test_other_names_are_a_number_too():
    odd = {reachhours.number_of(x) for x in ("demo00001", "demo00002", "HB-XYZ", "", "~")}
    assert len(odd) == 5 == len({reachhours.name_of(n) for n in odd})
    assert all(reachhours.name_of(n).startswith("?") for n in odd)
    assert max(odd) < 2**26


# ---------------------------------------------------------------- by hour of the day


def hour(*strata, aircraft=40, on=(1 << 60) - 1):
    """An hour from {stratum: (there, heard)}; `aircraft` flew in it."""
    h = Hour(sum(n for _, n, _ in strata), sum(a for *_, a in strata), 0, on)
    h.who = sum(1 << k for k in range(min(62, aircraft)))
    h.strata = {s: [n, a, 0, 0.0] for s, n, a in strata}
    return h


def test_an_hour_with_only_distant_aircraft_is_not_worse():
    """Near ones are always heard, distant ones half of the time. At 3 there are only
    distant ones: half of them heard is what was expected, though it is less than usual."""
    near, far = 0, 5 * 9
    rows = [
        Seen(24 * d + h, hour((far, 400, 200)) if h == 3 else hour((near, 400, 400), (far, 400, 200)))
        for d in range(6) for h in range(24)
    ]  # fmt: skip
    got = reachhours.compare(rows, lambda h: h % 24)
    night, day = got["hours"][3], got["hours"][12]
    assert night["share"] == 0.5 and night["expected"] == pytest.approx(0.5, abs=0.001)
    assert day["share"] == 0.75 == pytest.approx(day["expected"], abs=0.001)
    assert got["worse"] == [] and "No hour stands out" in reachhours.verdict(got)[0]
    # 40 of the 63 bits are set: some 63 aircraft, -63 ln(23 / 63).
    assert night["aircraft"] == 6 * 63 and night["at_once"] == round(400 / 60, 1)


def test_expected_leans_on_the_same_distance_where_little_flew():
    """Worked out by hand: two directions at the same distance, one with 10 minutes only."""
    one, two = 5 * 9, AROUND + 5 * 9
    shares = reachhours._shares({one: [90, 45, 0, 0.0], two: [10, 10, 0, 0.0]}, [])
    every = 55 / 100  # one distance and height: the same at each of the three steps
    assert shares[one] == pytest.approx((45 + LEAN * every) / (90 + LEAN))
    assert shares[two] == pytest.approx((10 + LEAN * every) / (10 + LEAN))
    # Without an hour that is looked at itself.
    less = reachhours._shares({one: [90, 45, 0, 0.0]}, [{one: [40, 0, 0, 0.0]}])
    assert less[one] == pytest.approx(45 / 50)
    assert reachhours._shares({one: [4, 4, 0, 0.0]}, [{one: [4, 4, 0, 0.0]}]) is None


def sky(rng, clock, days, rate=14, noise=None, weaker=None, power=0.6):
    """A made-up antenna: near aircraft are nearly always heard, distant ones seldom, a
    weak side less. Aircraft differ, so the minutes of one belong together. `noise` and
    `weaker` say by how much (in log odds) an hour hears less, with or without level."""
    noise, weaker, rows = noise or {}, weaker or {}, {}
    first, n = int(NOON // 3600) - 24 * days, 0
    for h in range(first, first + 24 * days):
        at = clock(h)
        night = at < 6 or at > 21
        for _ in range(
            int(rng.expovariate(1 / (rate / (4 if night else 1)))) + (0 if night else 6)
        ):
            n += 1
            ring = rng.choice((6, 7)) if night else rng.choice((1, 3, 4, 5, 6))
            way, own = rng.randrange(24), rng.gauss(0, power)
            loss = noise.get(at, 0) + weaker.get(at, 0)
            p = 1 / (
                1 + math.exp(-(3.5 - 0.6 * ring - (1.5 if way in (13, 14) else 0) + own - loss))
            )
            start = rng.randrange(60)
            for k in range(rng.randint(4, 18)):
                hh, minute = h + (start + k) // 60, (start + k) % 60
                level = 10.0 + own - 2 * weaker.get(at, 0)
                count = rows.setdefault(hh, Hour())
                count.add(f"{n:06x}", minute, way * AROUND + 9 * ring, rng.random() < p, level)
    return [Seen(h, c) for h, c in sorted(rows.items())]


def utc(h):
    return h % 24


@pytest.mark.parametrize("seed", range(4))
def test_an_even_day_has_no_worse_hour(seed):
    got = reachhours.compare(sky(random.Random(seed), utc, 12), utc)
    assert got["worse"] == []
    known = [t for t in got["hours"] if t["state"] != "little"]
    assert len(known) >= 16
    assert all(t["low"] <= t["expected"] <= t["high"] for t in known)
    # As wide as what is not known, and not wider: near the truth on average.
    assert 0.01 < sum(t["high"] - t["share"] for t in known) / len(known) < 0.2


@pytest.mark.parametrize("seed", range(3))
def test_two_noisy_hours_are_found(seed):
    rows = sky(random.Random(seed), utc, 12, noise={18: 1.5, 19: 1.5})
    got = reachhours.compare(rows, utc)
    [t] = got["worse"]
    assert (t["from"], t["to"]) == (18, 20) and t["days"] == 12 and t["days_worse"] >= 9
    assert t["last"] // 3600 % 24 == 18 and t["last"] >= NOON - 2 * 86400
    assert t["high"] < t["expected"] and abs(t["level_db"]) < 0.5
    # What is expected is what the same hours of the same antenna hear without the noise.
    quiet = [s for s in sky(random.Random(seed), utc, 12) if utc(s.hour) in (18, 19)]
    true = sum(s.count.heard for s in quiet) / sum(s.count.there for s in quiet)
    assert t["expected"] == pytest.approx(true, abs=0.04)
    [text] = reachhours.verdict(got)
    assert text.startswith("Between 18:00 and 20:00 this antenna hears ")
    assert "as strong as usual" in text and "was not measured" in text and "—" not in text


def test_weaker_signals_have_another_reason_than_noise():
    rows = sky(random.Random(1), utc, 12, weaker={9: 1.5, 10: 1.5})
    [t] = reachhours.compare(rows, utc)["worse"]
    assert (t["from"], t["to"]) == (9, 11) and t["level_db"] == pytest.approx(-3.0, abs=0.4)
    text = reachhours.why(t)
    assert "3 dB weaker" in text and "noise: a power supply" not in text


def test_the_hours_with_most_aircraft_may_only_be_full():
    fine = [Seen(24 * d + h, hour((0, 400, 380))) for d in range(6) for h in range(24) if h != 17]
    full = [Seen(24 * d + 17, hour((0, 900, 600))) for d in range(6)]
    got = reachhours.compare(sorted(fine + full), utc)
    [t] = got["worse"]
    assert t["busiest"] and t["at_once"] == 15 and "drown each other" in reachhours.why(t)
    # Another hour as full that loses nothing: then it is not the traffic.
    as_full = [s if utc(s.hour) != 12 else Seen(s.hour, hour((0, 900, 855))) for s in fine]
    [t] = reachhours.compare(sorted(as_full + full), utc)["worse"]
    assert not t["busiest"] and "drown" not in reachhours.why(t)


def test_a_stretch_over_midnight_and_the_change_to_summer_time():
    zone = ZoneInfo("Europe/Zurich")

    def clock(h):
        return datetime.fromtimestamp(h * 3600, zone).hour

    def summer(h):
        return clock(h + int((change - NOON) // 3600))

    change = datetime(2026, 3, 29, 1, tzinfo=UTC).timestamp() + 7 * 86400
    rows = sky(random.Random(3), summer, 14, rate=40, noise={23: 2.5, 0: 2.5})
    shift = int((change - NOON) // 3600)
    rows = [Seen(s.hour + shift, s.count) for s in rows]
    offsets = {datetime.fromtimestamp(s.hour * 3600, zone).utcoffset() for s in rows}
    assert len(offsets) == 2  # the clocks change in the middle of it
    [t] = reachhours.compare(rows, clock)["worse"]
    assert (t["from"], t["to"]) == (23, 1)
    assert reachhours._stretches({23, 0, 1, 5}) == [(5, 1), (23, 3)]
    assert reachhours._stretches(set(range(24))) == [(0, 24)] and reachhours._stretches(set()) == []


@pytest.mark.parametrize(
    ("days", "words"), [(0, "No aircraft was followed"), (1, "Too little"), (2, "Too little")]
)
def test_too_little_says_so(days, words):
    rows = [Seen(24 * d + h, hour((0, 100, 30 if h == 18 else 90))) for d in range(days)
            for h in range(24)]  # fmt: skip
    got = reachhours.compare(rows, utc)
    assert got["worse"] == [] and words in reachhours.verdict(got)[0]
    assert len(got["hours"]) == 24
    few = reachhours.compare(
        [Seen(24 * d + 3, hour((0, 50, 1), aircraft=4)) for d in range(4)], utc
    )
    assert few["hours"][3] == {"hour": 3, "state": "little", "minutes": 200}


def test_a_clock_that_is_half_an_hour_off():
    clock, name = reachhours.clock_of("Asia/Kolkata")
    assert name == "Asia/Kolkata" and clock(0.0).tm_hour == 5 and clock(0.0).tm_min == 30
    fine = [Seen(24 * d + h, hour((0, 400, 200 if h == 12 else 380))) for d in range(5)
            for h in range(24)]  # fmt: skip
    got = reachhours.compare(fine, lambda h: clock(h * 3600.0).tm_hour)
    assert "Between 17:30 and 18:30" in reachhours.verdict(got, 30)[0]
    assert reachhours.clock_of("Mars/Base")[1] is None and reachhours.clock_of(None)[1] is None


# ---------------------------------------------------------------- a day to play


def test_where_nothing_was_recorded():
    full = (1 << 60) - 1
    late, early = full ^ ((1 << 30) - 1), (1 << 30) - 1  # from half past, until half past
    quiet = reachhours.silences([(10, early), (13, late), (14, full)], 36000, 15 * 3600)
    assert quiet == [[10 * 3600 + 1800, 13 * 3600 + 1800]]
    assert reachhours.silences([(10, full)], 36000, 14 * 3600) == [[11 * 3600, 14 * 3600]]
    short = full ^ (((1 << (SILENT_MIN - 1)) - 1) << 5)
    assert reachhours.silences([(10, short)], 36000, 11 * 3600) == []


def test_flights_are_packed_as_steps():
    rows = [(1000, 0x4B1F02, 100, -40, 1000, 1), (1010, 7, 5, 5, 300, 0),
            (1060, 0x4B1F02, 90, -20, 1001, 0), (1121, 0x4B1F02, 80, 0, 1001, 1)]  # fmt: skip
    assert reachhours.tracks(rows) == [
        ["4b1f02", [1000, 60, 61], [100, -10, -10], [-40, 20, 20], [1000, 1, 0], "101"],
        ["000007", [1010], [5], [5], [300], "0"],
    ]
    assert reachhours.tracks([]) == []


def test_play_begins_in_the_morning():
    hours = [[h, 10 if h % 24 < 7 else 90, 5, 60] for h in range(100, 150)]
    # The last whole day: 7 in the morning of it, not the middle of what is still up.
    assert reachhours.start_hour(hours, 150 * 3600) == 127
    assert reachhours.start_hour([[5, 3, 3, 9]], 5 * 3600 + 900) == 5
    assert reachhours.start_hour([], 0) is None


# ---------------------------------------------------------------- inside the map


def engine(store, path, now):
    eng = reception.Reception(box(store), path, panel=Terrain(lines=wall(first=0, last=0)))
    eng.clock = lambda: now
    return eng, next(p for p in eng.parts if p.name == "hours")


def test_every_minute_once_through_the_store(tmp_path):
    store, now = Store(":memory:"), NOON
    heard, _ = flights(store, now)
    eng, part = engine(store, tmp_path / "reception.db", now)
    while eng.step(HOME, span=50):
        pass
    assert eng.collecting().get("faults") is None
    watched = eng.space(7)["watched"]["minutes"]
    got = part.by_hour(7)
    assert got["device"] == "rtl" and got["devices"] == ["rtl"]
    assert got["minutes"] == watched and got["heard"] == heard
    [radio] = part.recorded()["radios"]
    assert sum(h[1] for h in radio["hours"]) == watched
    assert sum(h[2] for h in radio["hours"]) == heard

    def points():
        return [
            (name, *p) for h in radio["hours"]
            for name, *way, flags in part.flights(h[0])["tracks"]
            for p in zip(*(_added(c) for c in way), flags, strict=True)
        ]  # fmt: skip

    flown = points()
    assert len(flown) == watched and sum(p[5] == "1" for p in flown) == heard
    # A place comes back to 50 m, at 11 km height.
    first = min(p for p in flown if p[0] == "4b0000" and p[5] == "1")
    data = next(json.loads(r[5]) for r in store.scan(0, 999, ("adsb",))[0]
                if r[4] == "4b0000")  # fmt: skip
    km = coverage.distance_km(*HOME, data["lat"], data["lon"])
    assert math.hypot(first[2], first[3]) * reachhours.XY_KM == pytest.approx(km, abs=0.08)
    way = coverage.bearing_deg(*HOME, data["lat"], data["lon"])
    assert math.degrees(math.atan2(first[2], first[3])) % 360 == pytest.approx(way, abs=0.1)
    assert first[4] * reachhours.ALT_M == pytest.approx(36000 * 0.3048, abs=60)
    # Levels came with it: -15 dB at that distance, brought to 1 km.
    [(blob,)] = part.rows(eng.history(), "hourly", "SELECT strata FROM hourly LIMIT 1")
    levels = [v[3] / v[2] for v in Hour(packed=blob).strata.values() if v[2]]
    assert levels and all(0 < v < 40 for v in levels)
    # The same store again, after a restart of the box and after "read again".
    eng.close()
    eng, part = engine(store, tmp_path / "reception.db", now)
    assert not eng.step(HOME) and part.by_hour(7)["minutes"] == watched and points() == flown
    eng.restart()
    while eng.step(HOME, span=50):
        pass
    assert part.by_hour(7)["minutes"] == watched and points() == flown
    # From another place none of it says anything.
    eng.manager.settings.location = (46.7, 7.0)
    eng.step(eng.home())
    assert part.recorded()["radios"] == [] and part.by_hour(7)["minutes"] == 0
    old = eng.history().setups()[0]["id"]
    assert part.by_hour(0, setup=old)["minutes"] == watched
    eng.close()


def _added(steps):
    out, at = [], 0
    for s in steps:
        at += s
        out.append(at)
    return out


def test_an_older_database_and_an_empty_one(tmp_path):
    reception.History(tmp_path / "old.db").close()  # without the tables of the part
    eng, part = engine(None, tmp_path / "old.db", NOON)
    eng._history = reception.History(tmp_path / "old.db", read_only=True)
    eng._put_place(HOME, eng.heights(), None)
    assert part.recorded()["radios"] == [] and part.flights(5)["tracks"] == []
    assert part.by_hour()["verdict"] == ["No aircraft was followed in this period yet."]
    eng.close()


def fix(ts, km=100.0, level=-20.0):
    lat, lon = coverage.destination(*HOME, 90, km)
    return reachmiss.Fix((ts, lat, lon, 10_000.0, 800.0, 90.0, 0.0, level))


def test_old_rows_go_and_the_table_is_bounded(monkeypatch):
    eng, part = engine(Store(":memory:"), None, NOON)
    hist = eng.history()
    sid = eng.ensure_setup(HOME)["id"]

    def count(table):
        return hist.rows(table, f"SELECT count(*) FROM {table}")[0][0]

    def put(ts, ident="4b0001"):
        part.minute(sid, "rtl", ident, fix(ts), True, cell(100))

    for day in range(0, 70, 5):  # what the store holds may be older than what is kept
        put(NOON - day * 86400)
    hist.save(part.write)
    assert count("hourly") == 12 and count("flown") == 2
    today = int(NOON // 86400)
    hist.save(lambda db: part.compact(db, today + 6))
    assert count("flown") == 1 and count("hourly") == 11
    hist.save(lambda db: part.compact(db, today + 60))
    assert count("flown") == 0 and count("hourly") == 0
    # More aircraft than there is room for: the oldest minutes go, at once.
    monkeypatch.setattr(reachhours, "MAX_FLOWN", 100)
    monkeypatch.setattr(reachhours, "MAX_HOURS", 3)
    for k in range(250):
        put(NOON - 25_000 + 100 * k, f"4b{k:04x}")
        if k % 10 == 9:
            hist.save(part.write)
            assert count("flown") <= 100
    [(first, last)] = hist.rows("flown", "SELECT min(t), max(t) FROM flown")
    assert last == NOON - 100 and first >= NOON - 100 * 101
    hist.save(lambda db: part.compact(db, today))
    assert count("hourly") == 3


def test_a_minute_twice_is_one_row_and_two_radios_are_two():
    eng, part = engine(Store(":memory:"), None, NOON)
    sid = eng.ensure_setup(HOME)["id"]
    for device in ("rtl", "nesdr", "nesdr"):
        part.minute(sid, device, "4b0001", fix(NOON), True, cell(100))
    part.minute(sid, "nesdr", "4b0002", fix(NOON + 5, level=None), False, cell(80))
    eng.history().save(part.write)
    radios = part.recorded()["radios"]
    assert [r["device"] for r in radios] == ["nesdr", "rtl"]  # the one with more first
    hour = int(NOON // 3600)
    assert [len(t[1]) for t in part.flights(hour)["tracks"]] == [1, 1]
    assert part.flights(hour)["device"] == "nesdr"
    assert len(part.flights(hour, "rtl")["tracks"]) == 1
    assert part.by_hour(device="rtl")["minutes"] == 1


# ---------------------------------------------------------------- demo and addresses


@pytest.fixture(scope="module")
def client():
    patch = pytest.MonkeyPatch()
    patch.setattr(invent, "sdrdsp_json", Terrain())
    ext = reception.make_extension(SimpleNamespace(), None, box(None, demo=True, home=None))
    ext.engine.clock = lambda: NOON
    ext.attach(SimpleNamespace())
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as c:
        yield c
    ext.stop()
    patch.undo()


def test_the_demo_has_two_noisy_hours(client):
    r = client.get("/api/reception/hours", params={"days": 30})
    got = r.json()
    assert len(r.content) < 20_000 and len(got["hours"]) == 24 and got["zone"] is None
    [t] = got["worse"]
    assert (t["from"], t["to"]) == (18, 20)
    assert "hears" in got["verdict"][0] and "a power supply" in got["verdict"][0]
    assert {q["state"] for q in got["hours"]} == {"usual", "worse", "little"}
    # On another clock it is the same evening at another hour.
    here = time.localtime(NOON).tm_gmtoff / 3600
    there = client.get("/api/reception/hours", params={"days": 30, "zone": "Asia/Tokyo"}).json()
    [t] = there["worse"]
    assert there["zone"] == "Asia/Tokyo" and t["from"] == (18 - here + 9) % 24
    assert client.get("/api/reception/hours", params={"zone": "../etc"}).status_code == 422
    assert client.get("/api/reception/hours", params={"zone": "No/Where"}).json()["zone"] is None
    assert client.get("/api/reception/hours", params={"setup": 99}).status_code == 409
    old = client.get("/api/reception/hours", params={"setup": 1}).json()
    assert old["minutes"] == 0 and "No aircraft" in old["verdict"][0]


def test_the_demo_has_days_to_play(client):
    r = client.get("/api/reception/day")
    got = r.json()
    [radio] = got["radios"]
    assert len(r.content) < 10_000 and got["days"] == 7
    assert got["until"] - got["from"] > 5.5 * 86400 and got["until"] <= NOON
    # A night in which the box was off, of three hours at least.
    assert max(b - a for a, b in radio["quiet"]) >= 3 * 3600
    by_hour = {h[0]: h for h in radio["hours"]}
    assert by_hour[radio["start"]][1] > 300
    night = time.localtime(radio["start"] * 3600).tm_hour
    assert 6 <= night <= 12
    r = client.get("/api/reception/day", params={"hour": radio["start"]})
    hour = r.json()
    there = sum(len(t[1]) for t in hour["tracks"])
    assert [there, sum(t[5].count("1") for t in hour["tracks"])] == by_hour[radio["start"]][1:3]
    assert len(r.content) < 24 * there + 200  # a hundred aircraft at once: under 150 kB an hour
    assert client.get("/api/reception/day", params={"hour": 5}).json()["tracks"] == []
    assert client.get("/api/reception/day", params={"hour": -1}).status_code == 422


def test_the_demo_website_records_hours_that_can_be_played(client, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "tools"))
    import site_record

    day = client.get("/api/reception/day").json()
    worse = client.get("/api/reception/hours", params={"days": 30}).json()
    hours = site_record.flown_hours(day, worse)
    start = day["radios"][0]["start"]
    assert set(range(start, start + 5)) <= set(hours) and 5 <= len(hours) <= 9
    # The noisy evening too, with an hour before and one after.
    on_clock = {time.localtime(h * 3600).tm_hour for h in hours}
    assert {17, 18, 19, 20} <= on_clock
    assert site_record.flown_hours(None, None) == []
    assert site_record.flown_hours({"radios": []}, worse) == []

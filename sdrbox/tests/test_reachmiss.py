"""What the antenna misses and why (reachmiss.py), and the senders whose place
another decode tells (positions.Senders). Made-up flights around a made-up place."""

import math
import random

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.positions import Senders, heard_station
from sdrbox.reach3d import LEVELS, LOSS, Place, Sight, merge

from sdrbox import coverage, reachmiss

HOME = (46.5, 7.0)
AGL = 10.0
GROUND = 500.0


def fix(ts, km, azimuth=90.0, alt=11_000.0, kmh=800.0, course=90.0, climb=0.0):
    return reachmiss.Fix((ts, *coverage.destination(*HOME, azimuth, km), alt, kmh, course, climb))


def place(lines=None):
    return Place(HOME, GROUND, {AGL: Sight(lines, AGL)}, lambda device: AGL)


# ---------------------------------------------------------------- who was there


def test_an_aircraft_that_flew_straight_on_was_there_in_between():
    a, b = fix(0, 50), fix(600, 50 + 800 / 6)
    missed = reachmiss.between(a, b)
    assert [round(m.ts) for m in missed] == [60 * k for k in range(1, 10)]
    km = [coverage.distance_km(*HOME, m.lat, m.lon) for m in missed]
    assert km == pytest.approx([50 + 800 / 60 * k for k in range(1, 10)], abs=0.5)


@pytest.mark.parametrize(
    "later",
    [
        fix(90, 70),  # it is stored once a minute anyway
        fix(1200, 50 + 800 / 3),  # it may have landed in between
        fix(600, 60),  # it turned
        fix(600, 50 + 800 / 6, kmh=None),
    ],
)
def test_nothing_is_missed_where_nobody_knows(later):
    kmh = None if later.kmh is None else 800.0
    assert reachmiss.between(fix(0, 50, kmh=kmh), later) == []


def test_only_an_airliner_at_height_is_carried_on():
    ahead = reachmiss._moved(fix(0, 50), 120)
    assert coverage.distance_km(*HOME, ahead.lat, ahead.lon) == pytest.approx(76.7, abs=0.3)
    assert reachmiss._moved(fix(0, 50, alt=2000), 60) is None  # may land
    assert reachmiss._moved(fix(0, 50, kmh=100), 60) is None  # a helicopter, a glider
    assert reachmiss._moved(fix(0, 50, course=None), 60) is None
    assert reachmiss._moved(fix(0, 50, alt=3100, climb=-15), 120) is None  # on its way down


def follow(rows, others=True):
    """The minutes missed and heard of "a" from [(time, fix or None), ...]."""
    watch, out = reachmiss.Watch(), []
    stream = [(ts, "a", f) for ts, f in rows]
    if others:
        stream += [(60.0 * k, "b", None) for k in range(-10, 60)]
    for ts, who, f in sorted(stream, key=lambda r: r[0]):
        out += watch.add(ts, "rtl", who, f)
    missed = [round(f.ts) for f, heard in out if not heard]
    return missed, sum(heard for _, heard in out), list(watch.ended())


def test_a_silence_counts_while_the_radio_hears_another_one():
    rows = [(0, fix(0, 50)), (60, fix(60, 50 + 800 / 60)), (360, fix(360, 50 + 80))]
    missed, heard, ended = follow(rows)
    # Three minutes before the first one, four in the silence.
    assert sorted(missed) == [-180, -120, -60, 120, 180, 240, 300] and heard == 3
    [(device, who, after)] = ended
    assert (device, who) == ("rtl", "a") and [round(f.ts) for f in after] == [420, 480, 540]
    missed, heard, ended = follow(rows, others=False)
    assert missed == [] and heard == 3 and ended == []


def test_heard_without_a_place_is_heard():
    rows = [(0, fix(0, 50)), (180, None), (360, fix(360, 50 + 80))]
    missed, _, _ = follow(rows)
    assert [m for m in missed if m > 0] == [240, 300]


def test_a_minute_counts_once_and_a_long_silence_starts_anew():
    missed, heard, _ = follow([(0, fix(0, 50)), (5, fix(5, 51)), (10, fix(10, 52))])
    assert heard == 1 and [m for m in missed if m > 0] == []
    missed, heard, _ = follow([(0, fix(0, 50)), (1500, fix(1500, 100))])
    assert heard == 2 and sorted(missed) == [-180, -120, -60, 60, 120, 180, 1320, 1380, 1440]


# ---------------------------------------------------------------- how often


def sky(limit_of, n=6000, lines=None, seed=3, top=300):
    """Cells of aircraft everywhere, heard by the law the fit assumes."""
    rng, p, cells = random.Random(seed), place(lines), {}
    for i in range(n):
        az, km, alt = (
            rng.uniform(0, 360),
            top * math.sqrt(rng.random()),
            rng.choice([3e3, 7e3, 11e3]),
        )
        lat, lon = coverage.destination(*HOME, az, km)
        r = {"lat": lat, "lon": lon, "alt_m": alt, "level": None, "freq": None}
        got = p.cell(r, "adsb", "rtl", f"4b{i % 300:04x}", float(i), None)
        if not got:
            continue
        key, v = got
        lost = v[LOSS]
        db = 20 * math.log10(limit_of(az)) - lost
        v[LEVELS] = int(rng.random() < reachmiss.share(db, math.hypot(km, alt / 1000)))
        merge(cells, key, v)
    return p, cells


def test_half_of_the_aircraft_at_the_limit():
    assert reachmiss.share(40, 100) == 0.5
    assert reachmiss.share(40, 50) > 0.9 and reachmiss.share(40, 200) < 0.1
    assert reachmiss.share(40, 1e9) < 1e-9 < reachmiss.share(-40, 0)


def test_an_even_antenna_that_lacks_signal():
    p, cells = sky(lambda az: 100.0)
    got = reachmiss.judge(cells, p, "rtl", 11_000)
    assert got["half"]["km"] == pytest.approx(100, rel=0.12)
    assert got["usual_km"] == pytest.approx(100, rel=0.15)
    reasons = got["reasons"]
    # Aircraft at 3 km and 300 km away are below the horizon, the others too far.
    assert reasons["far"] > 5 * reasons["weak"] and reasons["far"] > 2 * reasons["terrain"] > 0
    assert (
        got["heard"] + sum(reasons.values())
        == got["there"]
        == sum(map(sum, map(dict.values, got["rings"])))
    )
    # Twice the distance with 6 dB more, where the horizon allows it.
    three, six, ten = got["more"]
    assert (
        six["half"]["km"] == pytest.approx(2 * got["half"]["km"], rel=0.06)
        and three["stopped"] == 0
    )
    assert three["minutes"] < six["minutes"] < ten["minutes"] <= got["there"] - got["heard"]
    most, half = got["shapes"]["most"]["outer"], got["shapes"]["half"]["outer"]
    assert all(a <= b for m, h in zip(most, half, strict=True) for a, b in zip(m, h, strict=True))


def test_the_weak_side_is_the_antenna_and_not_the_distance():
    p, cells = sky(lambda az: 40.0 if 180 <= az < 230 else 160.0)
    got = reachmiss.judge(cells, p, "rtl", 11_000)
    weak = [d["weak"] for d in got["directions"]]
    assert sum(weak[18:23]) > 0.7 * sum(weak) and min(weak[18:23]) > 5 * max(weak[0:15])
    line = got["shapes"]["half"]["outer"][-1]
    assert max(line[19:22]) < 65 < 120 < min(line[0:15])
    low = [row[1] for row in got["pattern"]]
    assert low[20] < -7 < -3 < low[5]


def test_behind_a_hill_the_terrain_is_to_blame():
    lines = [[[10.0, 6.0]] if 60 <= a < 120 else [[8.0, -0.09]] for a in range(360)]
    p, cells = sky(lambda az: 200.0, lines=lines)
    got = reachmiss.judge(cells, p, "rtl", 11_000)
    hills = [d["terrain"] for d in got["directions"]]
    assert min(hills[6:12]) > 3 * max(hills[:6] + hills[12:])  # elsewhere only the horizon
    assert max(d["weak"] for d in got["directions"][7:11]) < 15
    # More signal does not see through it.
    assert got["more"][2]["stopped"] >= 6
    outer = got["shapes"]["half"]["outer"]
    assert max(outer[-1][7:11]) < 115 < min(outer[-1][20:30])
    assert max(outer[0][7:11]) <= 10  # low ones only in front of it


def test_too_little_to_say_anything():
    p, cells = sky(lambda az: 100.0, n=60)
    assert reachmiss.judge(cells, p, "rtl", 11_000) is None
    assert reachmiss.judge({}, p, "rtl", 11_000) is None


@pytest.mark.parametrize(
    ("km", "deg", "lost", "why"),
    [(80, 3, 20, "terrain"), (80, 3, 0, "chance"), (150, 3, 0, "weak"), (300, 1, 0, "far"),
     (150, 60, 0, "overhead")],
)  # fmt: skip
def test_reasons(km, deg, lost, why):
    assert reachmiss.reason(km, deg, lost, 40.0, 46.0) == why  # half at 100 and at 200 km


def test_an_antenna_that_is_deaf_overhead_has_a_hole():
    limits = reachmiss.Limits({}, place())
    limits.db = [[40.0] * 6 + [15.0, 10.0] for _ in range(36)]
    shape = reachmiss.body(limits, 0.5, Sight(None, AGL), GROUND + AGL, [3000, 11_000])
    assert all(v > 3 for v in shape["inner"][1]) and min(shape["outer"][1]) > 90


# ---------------------------------------------------------------- the shape


@given(st.floats(-100, 4000), st.floats(0, 20_000))
def test_slices_rise_and_end_at_the_top(ground, top):
    heights = reachmiss.heights_for(ground, top)
    assert heights == sorted(set(heights)) and heights[-1] >= ground + 450
    assert abs(heights[-1] - max(top, ground + 500)) <= 50


def test_the_furthest_ones_without_what_came_around_the_terrain():
    p, cells = place([[[10.0, 6.0]] if a < 20 else [[8.0, -0.09]] for a in range(360)]), {}
    for az, km, alt in ((45, 200, 11e3), (45, 60, 3e3), (5, 40, 11e3), (5, 300, 11e3)):
        for who in ("4b0001", "4b0002", "4b0003"):
            lat, lon = coverage.destination(*HOME, az, km)
            r = {"lat": lat, "lon": lon, "alt_m": alt, "level": None, "freq": None}
            merge(cells, *p.cell(r, "adsb", "rtl", who, 0.0, None))
    got = reachmiss.furthest(cells, p.sight("rtl")[0], 510, [3000, 6500, 11_000])
    assert got["outer"][2][4] == pytest.approx(200, abs=1) and got["known"][2][4]
    assert got["outer"][0][4] == pytest.approx(60, abs=1)
    assert 60 < got["outer"][1][4] < 200 and not got["known"][1][4]  # between the two
    assert got["outer"][2][0] == pytest.approx(40, abs=1)
    assert got["outer"][2][20] == 0 and got["outer"][0][0] < 41
    [all_] = reachmiss.outlines({("adsb", "rtl"): cells}, lambda s: 11_000.4)
    assert all_["alt_m"] == 11_000 and all_["reach_km"][4] == pytest.approx(200, abs=1)
    low = reachmiss.lowest(cells.items())
    assert min(m for _, _, m in low["cells"]) == 3000 and len(low["cells"]) == 4


# ---------------------------------------------------------------- satellites


def test_satellites_of_recorded_passes_along_their_way():
    note = {
        "id": "20260101T100000Z_airspy_x",
        "time": "2026-01-01T10:00:00Z",
        "doppler": {"n": 1},
        "recording": "/x/20260101T100000Z_airspy_437.sigmf-data",
    }
    doc = {
        "seconds": 60,
        "sky": [[t, 100 + t, t / 2 - 5, 900] for t in range(0, 90, 10)],
        "tracks": [
            {
                "satellite": "MADE UP 1",
                "freq": 437e6,
                "expected": True,
                "sure": True,
                "every_s": None,
                "looks": [[20, 0], [25, 0]],
            }
        ],
    }
    [got] = reachmiss.passes_seen([note], lambda i: doc, 0)
    dots = got["dots"]
    assert got["satellite"] == "MADE UP 1" and got["device"] == "airspy"
    assert [d[1] for d in dots] == [0, 5, 10, 15, 20, 25]  # over the horizon, while it recorded
    assert [bool(d[2]) for d in dots] == [True, True, True, True, False, False]
    assert reachmiss.passes_seen([note], lambda i: doc, 4e9) == []  # another antenna then
    unsure = {**doc, "tracks": [{**doc["tracks"][0], "sure": False}]}
    assert reachmiss.passes_seen([note], lambda i: unsure, 0) == []

    def gone(ident):
        raise ValueError(ident)

    assert reachmiss.passes_seen([note, {"id": "x"}], gone, 0) == []


# ---------------------------------------------------------------- where senders are


@pytest.mark.parametrize(
    ("path", "call"),
    [
        ([], "HB9AA-9"),
        (["WIDE1-1", "WIDE2-1"], "HB9AA-9"),
        (["HB9BB-1*", "WIDE2-1"], "HB9BB-1"),
        (["HB9BB-1", "WIDE1*", "WIDE2-1"], "HB9BB-1"),
        (["HB9BB-1*", "HB9CC*", "WIDE2-1"], "HB9CC"),
        (["WIDE1*", "WIDE2-1"], None),
        (["WIDE1", "WIDE2*"], None),
    ],
)
def test_the_station_an_aprs_frame_really_came_from(path, call):
    assert heard_station({"src": "hb9aa-9", "path": path}) == call


def beacon(call, lat="4630.00N", lon="00700.00E", path=()):
    return {"src": call, "path": list(path), "info": f"!{lat}/{lon}#", "to": "APRS"}


def test_a_repeated_frame_comes_from_the_digipeater():
    known = Senders()
    known.learn(1000, "aprs", beacon("HB9BB-1", "4642.00N"))
    far = beacon("HB9ZZ-9", "4800.00N", path=["HB9BB-1*", "WIDE2-1"])
    who, at = known.find(5000, "aprs", far)
    assert who == "HB9BB-1" and at["lat"] == pytest.approx(46.7) and at["lon"] == pytest.approx(7)
    assert known.find(100_000, "aprs", far) is None  # it may be gone since yesterday
    assert known.find(5000, "aprs", beacon("HB9ZZ-9", path=["HB9CC*"])) is None
    # A message without a place, from a car that sent one lately.
    text = {"src": "HB9BB-1", "path": [], "info": ">on the air"}
    assert known.find(1500, "aprs", text)[0] == "HB9BB-1" and known.find(5000, "aprs", text) is None


def test_an_acars_text_comes_from_where_the_aircraft_is():
    known = Senders()
    row = {"hex": "4b1805", "r": "HB-JAA", "lat": 46.9, "lon": 7.0, "alt_baro": 30000,
           "gs": 360, "track": 0}  # fmt: skip
    known.learn(1000, "adsb", row)
    who, at = known.find(1060, "acars", {"tail": ".HB-JAA", "text": "x"})
    assert at["lat"] == pytest.approx(46.9 + 11.1 / 111.2, abs=0.001) and at["alt_baro"] == 30000
    assert known.find(1060, "acars", {"icao": "4B1805"})[1] == at and who == "HBJAA"
    assert known.find(1200, "acars", {"tail": "HB-JAA"}) is None
    assert known.find(1060, "acars", {"tail": "HB-JAB"}) is None
    assert (
        known.find(1060, "acars", {}) is None
        and known.find(1060, "ais", {"icao": "4B1805"}) is None
    )


def test_known_senders_are_bounded(monkeypatch):
    monkeypatch.setattr(Senders, "MOST", 3)
    known = Senders()
    for i in range(9):
        known.learn(i, "aprs", beacon(f"HB9A{'ABCDEFGHI'[i]}"))
    known.learn(0, "aprs", beacon("HB9AI", "4700.00N"))  # older than what is known
    assert len(known._last) == 3
    assert known.find(9, "aprs", {"src": "HB9AI", "path": []})[1]["lat"] == pytest.approx(46.5)
    assert known.find(9, "aprs", {"src": "HB9AA", "path": []}) is None

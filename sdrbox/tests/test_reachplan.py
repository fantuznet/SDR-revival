"""Another height or place for the antenna, and how it did over time (reachplan.py)."""

import math

import pytest
from test_reachmiss import HOME, sky

from sdrbox import coverage, reach3d, reachmiss, reachplan

FLAT = [[[8.0, -0.09], [12.0, -0.08]]] * 360


def hill(deg=5.0, km=10.0, first=60, last=120):
    return [[[km, deg]] if first <= a < last else FLAT[0] for a in range(360)]


def see(lines=FLAT, height=10.0, cover=None, share=1.0):
    return reachplan.view(lines, cover, 500.0, height, 11_000.0, 1500.0, share)


def test_the_heights_asked_and_now_are_worked_out_too():
    assert reachplan.ladder(12.04, 9) == [2.0, 5.0, 9, 10.0, 12.0, 15.0, 20.0, 30.0]
    assert reachplan.ladder(10, 10) == [*reachplan.HEIGHTS]


def test_a_view_counts_airliners_low_aircraft_and_the_ground():
    v = see(cover=[None, 0, 2, 3, 400, 0, None, 0, 0])
    assert v["ground_pct"] == pytest.approx(100 * 5 / 7, abs=0.1)
    far = coverage.reach_km(-0.08, 11_000 - 510)
    assert set(v["high_km"]) == {round(far, 1)}
    assert v["high_km2"] == pytest.approx(math.pi * far**2, rel=0.01)
    assert v["low_km2"] < v["high_km2"] / 5
    # The part of the range this antenna reaches counts on both sides.
    assert see(share=0.5)["high_km"][0] == pytest.approx(far / 2, abs=0.1)
    assert see()["ground_pct"] is None


def test_words_for_a_better_a_worse_and_an_equal_place():
    now, open_ = see(hill()), see(FLAT)
    better = reachplan.compare(now, open_, 3.0, None)
    assert better["verdict"].startswith("That place covers") and better["high_pct"] > 10
    [turn] = better["directions"]
    assert (turn["from_deg"], turn["to_deg"], turn["toward"]) == (60, 120, "E") and turn["km"] > 100
    worse = reachplan.compare(open_, now, 3.0, None)
    assert worse["verdict"].startswith("Worse in total") and "Only toward" not in worse["verdict"]
    turned = reachplan.compare(now, see(hill(first=200, last=280)), 3.0, None)
    assert "Only toward E it opens the view" in turned["verdict"]
    same = reachplan.compare(now, {**now, "height_m": 12.0}, 0.0, None)
    assert "Hardly worth it" in same["verdict"] and same["directions"] == []


def test_raising_the_antenna_is_measured_against_its_shadow():
    now, up = see(height=10.0), see(height=12.0)
    shadow = {"toward": "S", "up_to_deg": 30.0}
    text = reachplan.compare(now, up, 0.0, shadow)["verdict"]
    assert text.endswith("Going up 2 m also clears what blocks S, if that stands within 3 m of the "
                         "antenna.")  # fmt: skip
    assert "within 7 m" in reachplan.compare(now, see(height=14.0), 0.0, shadow)["verdict"]
    assert "blocks" not in reachplan.compare(now, up, 2.0, shadow)["verdict"]  # another place


def test_the_ground_in_sight_is_named_when_it_grows():
    now, up = see(height=10.0, cover=[0, 9, 9, 9]), see(height=30.0, cover=[0, 0, 9, 9])
    assert (
        "It sees 50.0 % of the ground around instead of 25.0 %."
        in (reachplan.compare(now, up, 0.0, None)["verdict"])
    )


def test_a_place_that_covers_less_is_not_called_more():
    assert reachplan._more(5) == "5 % more" and reachplan._more(-3) == "3 % less"
    assert reachplan._more(-0.2) == "0 % more" and reachplan._more(250) == "4 times as much"


# ---------------------------------------------------------------- how often heard


def true_pct(cells, home, base_m, sight, limit_of):
    """The share of these aircraft that an antenna there hears, by the law sky() follows."""
    heard = there = 0.0
    for v in cells.values():
        at, alt, n = (v[reach3d.LAT], v[reach3d.LON]), v[reach3d.ALT], v[reach3d.N]
        km, az = coverage.distance_km(*home, *at), coverage.bearing_deg(*home, *at)
        deg = reach3d.elevation(km, alt - base_m)
        lost = reach3d.classify(sight, az, km, deg, 1090e6)[1]
        limit = 20 * math.log10(limit_of(az)) - lost
        heard += n * reachmiss.share(limit, reach3d.slant_km(km, alt - base_m))
        there += n
    return 100 * heard / there


HOLE = lambda az: 40.0 if 180 <= az < 230 else 160.0  # noqa: E731


def test_the_present_place_gives_what_was_measured():
    place, cells = sky(HOLE)
    h = reachplan.Heard(cells, place, "rtl")
    measured = 100 * sum(v[reach3d.LEVELS] for v in cells.values()) / 6000
    assert h.now_pct == pytest.approx(measured, abs=0.3)
    assert h.share(*h.here)["same_pct"] == pytest.approx(h.now_pct, abs=0.06)
    # And the sum of the chances alone, without what was measured, says about the same.
    assert h.check_pct == pytest.approx(h.now_pct, abs=1.5)


@pytest.mark.parametrize("km", [0.0, 3.0, 20.0])
def test_another_height_or_place_against_the_truth(km):
    """An antenna behind a hill, and with a weak side of its own."""
    place, cells = sky(HOLE, lines=hill(4.0, 12.0))
    h = reachplan.Heard(cells, place, "rtl")
    at = coverage.destination(*HOME, 300, km) if km else HOME
    for lines, height in ((FLAT, 30.0), (hill(9.0, 5.0, 0, 200), 5.0)):
        sight = reach3d.Sight(lines, height)
        got = h.share(at, 500.0 + height, sight)
        same = true_pct(cells, at, 500.0 + height, sight, HOLE)
        free = true_pct(cells, at, 500.0 + height, sight, lambda az: 160.0)
        assert got["same_pct"] == pytest.approx(same, abs=3)
        assert got["free_pct"] == pytest.approx(free, abs=4)
        assert free - same > 2 and abs(same - h.now_pct) > 3  # there is something to say


def test_nothing_beside_it_is_no_question_for_a_beam():
    place, cells = sky(HOLE, n=2000)
    h = reachplan.Heard(cells, place, "rtl", beam=True)
    assert "free_pct" not in h.share(*h.here)
    got = h.report(*h.here, 11_000.0)
    assert got["half_free_km"] is None and got["now_free_pct"] is None
    assert "nothing stands" not in got["words"]


def test_directions_as_good_as_the_others_stay_as_they_are():
    place, cells = sky(lambda az: 160.0 if az > 30 else 125.0)  # 2 dB: nothing to lift
    h = reachplan.Heard(cells, place, "rtl")
    same, free = h.share(*h.here).values()
    assert same <= free < same + 1  # what is left is chance, in directions with few aircraft
    place, cells = sky(HOLE)
    limits = reachmiss.Limits(cells, place)
    free = limits.free()
    assert free.at(205, 3) > limits.at(205, 3) + 6 and free.at(90, 3) == limits.at(90, 3)


def test_the_report_by_distance_and_direction():
    place, cells = sky(HOLE, lines=hill(4.0, 12.0), top=240)
    h = reachplan.Heard(cells, place, "rtl")
    sight = reach3d.Sight(FLAT, 20.0)
    got = h.report(HOME, 520.0, sight, 11_000.0)
    assert got["minutes"] == 6000 == sum(r["there"] for r in got["rings"])
    assert got["minutes"] == sum(d["there"] for d in got["directions"])
    assert got["ring_km"] == reachplan.RINGS_KM[:5] and len(got["rings"]) == 5  # none over 300 km
    behind, weak, good = (got["directions"][i] for i in (9, 20, 30))
    assert behind["same"] > behind["now"] + 10  # over the hill now
    assert abs(good["same"] - good["now"]) <= 5 and weak["free"] > weak["same"] + 20
    # Half of the airliners: no further than anybody flew, and over the hill.
    ends = reachmiss.flown(cells)
    assert all(km <= end + 0.1 for km, end in zip(got["half_km"], ends, strict=True))
    assert got["half_km"][9] > got["half_now_km"][9] + 20
    assert got["half_free_km"][20] > 2 * got["half_km"][20]
    assert got["words"] == reachplan.heard_words(got, "20 m")
    # From another place the end lies where nobody was heard from here any more.
    far = coverage.destination(*HOME, 90, 100)
    there = h.report(far, 520.0, sight, 11_000.0)
    assert there["words"].startswith("From 20 m at that place: ") and not there["same_place"]
    assert there["half_km"][9] < got["half_km"][9]


def test_few_minutes_have_no_share():
    place, cells = sky(lambda az: 30.0, n=300, top=120)
    got = reachplan.Heard(cells, place, "rtl").report(
        HOME, 510.0, reach3d.Sight(FLAT, 10.0), 11_000.0
    )
    few = [d for d in got["directions"] if d["there"] < reachplan.FEW_MIN]
    assert few and all(d["now"] is d["same"] is d["free"] is None for d in few)


@pytest.mark.parametrize(
    ("now", "same", "free", "check", "words"),
    [
        (54.2, 68.1, 80.0, 55.0, "From 15 m: 68 % of the aircraft minutes heard instead of 54 %, "
         "and 80 % if nothing stands beside the antenna there."),
        (54.2, 54.4, 54.4, 54.0, "From 15 m: 54 % of the aircraft minutes heard, as many as now."),
        (54.0, 60.0, None, 70.0, "From 15 m: 60 % of the aircraft minutes heard instead of 54 % (a "
         "rough number: for the antenna as it stands the same sum is 16 points off)."),
    ],
)  # fmt: skip
def test_the_sentence(now, same, free, check, words):
    h = {"now_pct": now, "same_pct": same, "free_pct": free, "check_pct": check}
    assert reachplan.heard_words(h, "15 m") == words


def test_rings_have_no_gap():
    assert [reachplan.ring_of(km) for km in (0, 49.9, 50, 299, 300, 900)] == [0, 0, 1, 4, 5, 5]


# ---------------------------------------------------------------- over time


def day_cells(level=0.0, reach=300.0, n=2, directions=72):
    """A day of an even antenna: far and near aircraft in every direction."""
    out = {}
    for az in range(directions):
        for k, km in enumerate((60.0, 120.0, reach)):
            who = reach3d.who_bit(f"a{az}{k}") | reach3d.who_bit(f"b{az}{k}")
            out[("adsb", "rtl", az, 5, k, "direct")] = [
                n, who, level * n, n, 0.0, km, 46.5, 7.0, 11_000.0, 2.0, 0.0,
            ]  # fmt: skip
    return out


def history(days, setup=1, first=0, **last):
    """`days` good days, then two finished ones with `last`, and today's."""
    rows = [(setup, (first + d) * 86400.0, 1, day_cells()) for d in range(days)]
    rows += [(setup, (first + days + d) * 86400.0, 1, day_cells(**last)) for d in range(3)]
    out = reachplan.trend(rows)
    out[-1]["open"] = True
    return out


def test_a_trend_has_level_and_area_per_block():
    rows = history(5, level=-6.0)
    assert [r["level_db"] for r in rows] == [0.0] * 5 + [-6.0] * 3
    assert rows[0]["km2"] == pytest.approx(math.pi * 300**2, rel=0.01)
    assert rows[0]["directions"] == 36 and rows[0]["receptions"] == 432
    assert reachplan.trend([]) == []
    # A day with next to no traffic says nothing.
    assert reachplan.trend([(1, 0.0, 1, day_cells(n=1, directions=4))]) == []


def test_it_warns_when_the_level_falls_and_stays_down():
    bad = reachplan.warning(history(5, level=-6.0), 1)
    assert bad["what"] == "level" and bad["db"] == 6.0 and bad["since"] == 5 * 86400.0
    assert "6 dB weaker" in bad["text"]
    assert reachplan.warning(history(5, level=-2.0), 1) is None
    assert reachplan.warning(history(5, level=6.0), 1) is None
    assert reachplan.warning(history(2, level=-6.0), 1) is None  # too few days to compare
    one = history(6)
    one[-2]["level_db"] = -9.0  # a single bad day, and the running one does not count
    assert reachplan.warning(one, 1) is None


def test_it_warns_about_a_smaller_area_only_with_as_much_traffic():
    bad = reachplan.warning(history(5, reach=180.0), 1)
    assert bad["what"] == "area" and bad["pct"] == 36
    assert reachplan.warning(history(5, reach=180.0, n=1), 1) is not None  # half of it is enough
    quiet = history(5, reach=180.0)
    for r in quiet[-3:]:
        r["receptions"] = 100
    assert reachplan.warning(quiet, 1) is None
    # Another antenna setup starts its own history.
    assert reachplan.warning(history(5, level=-6.0), 2) is None

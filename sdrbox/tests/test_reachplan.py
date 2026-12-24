"""Another height or place for the antenna, and how it did over time (reachplan.py)."""

import math

import pytest

from sdrbox import coverage, reach3d, reachplan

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

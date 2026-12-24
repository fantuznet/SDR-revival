"""True heights of aircraft: the geoid and the pressure of the day (airheight.py)."""

import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from sdrbox import airheight


@pytest.mark.parametrize(
    ("lat", "lon", "metres"),
    [(46.95, 7.44, 48), (0, 0, 17), (4.7, 78.8, -106), (64.1, -21.9, 66), (-33.9, 18.4, 31),
     (40.7, -74.0, -33)],
)  # fmt: skip
def test_the_sea_level_against_the_ellipsoid(lat, lon, metres):
    assert airheight.undulation(lat, lon) == pytest.approx(metres, abs=4)


@given(st.floats(-90, 90), st.floats(-540, 540))
def test_the_geoid_is_known_everywhere_and_has_no_seam(lat, lon):
    v = airheight.undulation(lat, lon)
    assert -110 < v < 90
    assert airheight.undulation(lat, lon + 360) == pytest.approx(v, abs=1e-6)
    assert airheight.undulation(lat, 179.999999) == pytest.approx(
        airheight.undulation(lat, -179.999999), abs=0.01
    )


def day(air, ts=0.0, low=60.0, high=300.0, n=10):
    """Aircraft that send both heights: `low` off near the ground, `high` at 11 km."""
    for k in range(n):
        for baro in (1000.0, 11_000.0):
            off = low + (high - low) * (baro - 1000) / 10_000
            air.learn(ts + k, baro, baro + off + (-1) ** k * 5)


def test_pressure_altitudes_learn_from_aircraft_that_send_both():
    air = airheight.AirHeights()
    assert air.offset(0, 9000) is None  # nobody told yet: as sent
    assert air.above_sea(0, 46.5, 7.0, 9000.0, None) == 9000.0
    day(air)
    assert air.offset(60, 1000) == pytest.approx(60, abs=5)
    assert air.offset(60, 6000) == pytest.approx(180, abs=5)  # in between
    assert air.offset(60, 14_000) == pytest.approx(300, abs=5)  # above what is known
    sea = airheight.undulation(46.5, 7.0)
    assert air.above_sea(60, 46.5, 7.0, 11_000.0, None) == pytest.approx(11_300 - sea, abs=5)
    # Its own GPS height wins.
    assert air.above_sea(60, 46.5, 7.0, 11_000.0, 11_450.0) == pytest.approx(11_450 - sea)
    assert air.above_sea(60, 46.5, 7.0, None, None) is None


def test_the_weather_changes_and_wrong_values_do_not_count():
    air = airheight.AirHeights()
    day(air)
    for _ in range(20):
        air.learn(5, 11_000, 25_000)  # 14 km off is not weather
        air.learn(5, -2000, -1900)
    assert air.offset(10, 11_000) == pytest.approx(300, abs=5)
    later = 6 * 3600.0
    assert air.offset(later, 11_000) is None  # what it knew is too old
    day(air, later, low=-20, high=-150)
    assert air.offset(later + 60, 11_000) == pytest.approx(-150, abs=5)
    assert math.isfinite(air.newest) and air.samples == 20

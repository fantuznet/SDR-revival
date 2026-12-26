"""Where the antenna is, from made-up flights around a made-up place."""

import math
import random

import pytest
from sdrbox.adsbplace import FEW_FLIGHTS, FOOT_KM, KEPT, KM_DEG, Flight, Whereabouts

HOME = (52.0, -3.0)
EAST = KM_DEG * math.cos(math.radians(HOME[0]))


NOISE = -39.6  # dBFS, as on the real antenna whose hour these flights are made after


def flights(count, seed=1, blocked=lambda bearing: 0.0, home=HOME, minutes=12, power=-8.0):
    """aircraft.json rows of straight flights past the antenna. Each sends with a power of
    its own, and gets weaker with the distance, behind walls, and by chance. What comes near
    the noise is mostly not read, so the levels fall far less with the distance than 6 dB."""
    rng = random.Random(seed)
    for number in range(count):
        low = rng.random() < 0.35
        height = rng.uniform(0.4, 3) if low else rng.uniform(5, 12)
        reach, speed = (40, 0.08) if low else (110, 0.23)
        way, beside = rng.uniform(0, 2 * math.pi), rng.uniform(-reach, reach)
        start, sent = rng.uniform(-reach, reach), rng.gauss(power, 3)
        for t in range(0, 60 * minutes, 5):
            along = start + speed * t
            x = along * math.cos(way) - beside * math.sin(way)
            y = along * math.sin(way) + beside * math.cos(way)
            bearing = math.degrees(math.atan2(x, y)) % 360
            level = sent - 20 * math.log10(math.hypot(x, y, height)) - blocked(bearing)
            level += rng.gauss(0, 2) + 3 * math.sin(bearing / 7 + number)
            if rng.random() * (1 + math.exp((NOISE + 1.5 - level) / 0.8)) > 1:
                continue
            level = 10 * math.log10(10 ** (level / 10) + 10 ** (NOISE / 10))
            yield {
                "hex": f"{number:06x}",
                "lat": home[0] + y / KM_DEG,
                "lon": (home[1] + x / EAST + 180) % 360 - 180,
                "alt_baro": height / FOOT_KM,
                "seen_pos": 1.0,
                "rssi": level,
            }


def listened(rows):
    where = Whereabouts()
    for row in rows:
        where.add([("roof", {"aircraft": [row]})])
    where.work_out()
    return where


def off(place, home=HOME):
    east = ((place.lon - home[1] + 180) % 360 - 180) * EAST
    return math.hypot((place.lat - home[0]) * KM_DEG, east)


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_the_place_comes_out_within_the_area_it_names(seed):
    place = listened(flights(60, seed)).place
    assert off(place) <= place.km <= 20 and place.aircraft >= FEW_FLIGHTS


def test_with_a_wall_on_one_side_it_is_right_or_says_nothing():
    walled = [
        listened(flights(150, seed, lambda b: 0 if 100 < b < 300 else 18)).place
        for seed in (1, 2, 3, 4)
    ]
    found = [place for place in walled if place]
    assert len(found) >= 2 and all(off(place) <= place.km for place in found)


def test_the_distance_may_take_less_than_in_theory():
    """As on a real antenna, where a fixed 6 dB for twice as far led 189 km away."""
    found = [listened(flights(150, seed, power=-14)).place for seed in (1, 2, 3)]
    assert all(place and off(place) <= place.km for place in found)


def test_across_the_date_line():
    home = (52.0, 179.95)
    assert off(listened(flights(60, 2, home=home)).place, home) < 15


def test_few_aircraft_give_no_place():
    where = listened(flights(12))
    assert where.place is None and 0 < where.heard() <= 12


def test_levels_that_say_nothing_give_no_place():
    rng = random.Random(4)
    assert listened({**r, "rssi": rng.uniform(-40, -5)} for r in flights(60)).place is None


def test_rows_that_cannot_help_are_left_out():
    where = Whereabouts()
    good = next(flights(1))
    for wrong in (
        {"lat": None}, {"lon": "8"}, {"rssi": None}, {"seen_pos": 60}, {"alt_baro": None},
        {"rssi": float("nan")}, {"lat": True}, {"hex": 5}, {"lat": 89.9},
    ):  # fmt: skip
        where.add([("roof", {"aircraft": [{**good, **wrong}]})])
    where.add(
        [("roof", None), ("roof", {}), ("roof", {"aircraft": 5}), ("roof", {"aircraft": [5]})]
    )
    assert not where._flights
    where.add([("roof", {"aircraft": [{**good, "alt_baro": "ground"}]})])
    assert len(where._flights) == 1


def test_memory_stays_small():
    flight = Flight()
    for k in range(5000):
        flight.add(2.0 * k, 0, 10, -20)
    assert len(flight.points) <= 16 and flight.points[-1][0] > 5000
    where = Whereabouts()
    row = next(flights(1))
    for k in range(KEPT + 50):
        where.add([("roof", {"aircraft": [{**row, "hex": f"{k:06x}"}]})])
    assert len(where._flights) == KEPT

"""Where a weather balloon will land (sdrbox.landing), from the winds on its way up."""

import json
import math

import pytest
from sdrbox.positions import distance_km

from sdrbox import landing, trafficmap

HOME = (46.8, 7.0)
START = 1_798_000_000.0


def wind(alt):
    """(east, north) m/s: a westerly that peaks at 10 km."""
    return 5 + 25 * math.exp(-(((alt - 10_000) / 4_000) ** 2)), 3.0


def fly(burst=30_000.0, up=5.0, ground_speed=5.0, ground=500.0, step=10.0):
    """A whole flight, one point every `step` seconds: up, burst, down on the parachute."""
    lat, lon, alt, t, out = *HOME, ground, START, []
    rising = True
    while True:
        out.append([t, lat, lon, alt])
        if not rising and alt <= ground:
            return out
        east, north = wind(alt)
        speed = up if rising else -ground_speed / math.sqrt(landing.density(alt))
        alt = max(ground, alt + speed * step)
        lat += north * step / 111_200
        lon += east * step / (111_200 * math.cos(math.radians(lat)))
        t += step
        rising = rising and alt < burst


@pytest.fixture(scope="module")
def flight():
    points = fly()
    top = max(range(len(points)), key=lambda i: points[i][3])
    return points, top


def _miss(guess, points):
    return distance_km((guess["lat"], guess["lon"]), (points[-1][1], points[-1][2]))


def test_on_the_way_up_the_circle_holds_the_landing(flight):
    points, top = flight
    for i in (top // 2, top - 1):
        guess = landing.predict(points[: i + 1])
        assert guess["phase"] == "climbing"
        assert guess["burst_m"] == max(landing.BURST_M, points[i][3] + 500)
        assert _miss(guess, points) < guess["radius_km"]
        assert abs(guess["time"] - points[-1][0]) < 1200


def test_on_the_way_down_it_gets_closer(flight):
    points, top = flight
    guesses = [
        landing.predict(points[: top + (len(points) - top) * part // 10]) for part in (2, 5, 8)
    ]
    assert all(g["phase"] == "falling" and "burst_m" not in g for g in guesses)
    miss = [_miss(g, points) for g in guesses]
    assert all(m < g["radius_km"] for m, g in zip(miss, guesses, strict=True))
    assert miss[2] < 1 and guesses[2]["radius_km"] < guesses[0]["radius_km"] / 2
    assert guesses[2]["time"] == pytest.approx(points[-1][0], abs=60)


def test_a_fast_fall_is_measured_and_not_assumed():
    points = fly(ground_speed=12.0)
    top = max(range(len(points)), key=lambda i: points[i][3])
    guess = landing.predict(points[: top + (len(points) - top) // 2])
    assert _miss(guess, points) < 2
    assert guess["time"] == pytest.approx(points[-1][0], abs=60)


def test_the_path_down_ends_at_the_landing(flight):
    points, top = flight
    guess = landing.predict(points[: top + 30])
    path = guess["path"]
    assert 2 <= len(path) <= landing.MAX_PATH
    assert path[0] == pytest.approx([points[top + 29][1], points[top + 29][2]], abs=1e-4)
    assert path[-1] == [guess["lat"], guess["lon"]]
    json.dumps(guess, allow_nan=False)


def test_no_guess_without_enough_to_go_by(flight):
    points, _ = flight
    assert landing.predict([]) is None
    assert landing.predict(points[:3]) is None  # 100 m of the way up
    assert landing.predict([[t, la, lo, None] for t, la, lo, _ in points]) is None
    still = [[START + i * 10, *HOME, 500.0] for i in range(100)]
    assert landing.predict(still) is None  # on the ground


def test_a_landed_balloon_needs_no_guess(flight):
    points, _ = flight
    end = points[-1]
    assert landing.predict(points + [[end[0] + i * 10, *end[1:]] for i in range(1, 30)]) is None


def test_wild_points_do_not_break_it(flight):
    points, top = flight
    bad = [list(p) for p in points[: top + 60]]
    bad[top - 100][3] = float("nan")
    bad[top - 200][1] = 90.0  # a jump to the pole and back
    bad[top - 300][0] = bad[top - 301][0]  # twice at the same time
    guess = landing.predict(bad)
    assert _miss(guess, points) < guess["radius_km"]


def _row(point, kind="other", **data):
    t, lat, lon, alt = point
    return {
        "time": t,
        "kind": kind,
        "station": "s",
        "ident": "S1234567",
        "data": {"type": "radiosonde", "serial": "S1234567", "lat": lat, "lon": lon, "alt": alt}
        | data,
    }


def test_the_map_shows_the_landing_of_balloons_only(flight):
    points, top = flight
    rows = [_row(p) for p in points[: top + 60]]
    (track,) = trafficmap.build_tracks(rows, HOME)["other"]
    assert track["landing"]["phase"] == "falling"
    assert track["landing"]["km"] == pytest.approx(
        distance_km(HOME, (track["landing"]["lat"], track["landing"]["lon"])), abs=0.1
    )
    others = [_row(p, type="position", serial=None) for p in points[: top + 60]]
    (track,) = trafficmap.build_tracks(others, HOME)["other"]
    assert "landing" not in track

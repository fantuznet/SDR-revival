"""Which satellites a look heard (knownsky.py), with made-up orbits and made-up looks."""

import math
from datetime import UTC, datetime

import pytest

pytest.importorskip("sgp4")
from sdrbox import knownsky, satpass

HERE = satpass.Location(46.95, 7.45, 500.0)
START = datetime(2026, 12, 30, 12, tzinfo=UTC).timestamp()


def orbit(number, node, anomaly, turns=14.342, tilt=86.4):
    """A round orbit; 14.342 turns a day is the height of the Iridium satellites."""
    return satpass.Orbit.from_omm({
        "OBJECT_NAME": f"MADE UP {number}", "OBJECT_ID": "2026-001A", "NORAD_CAT_ID": number,
        "EPOCH": "2026-12-30T00:00:00.000000", "MEAN_MOTION": turns, "ECCENTRICITY": 0.0002,
        "INCLINATION": tilt, "RA_OF_ASC_NODE": node, "ARG_OF_PERICENTER": 90.0,
        "MEAN_ANOMALY": anomaly, "EPHEMERIS_TYPE": 0, "CLASSIFICATION_TYPE": "U",
        "ELEMENT_SET_NO": 999, "REV_AT_EPOCH": 1, "BSTAR": 0.0, "MEAN_MOTION_DOT": 0.0,
        "MEAN_MOTION_DDOT": 0.0,
    })  # fmt: skip


def fleet():
    """Six planes with eleven satellites each, as Iridium has."""
    return [orbit(1000 * p + k, 31.6 * p, 360 / 11 * (k + p % 2 / 2))
            for p in range(6) for k in range(11)]  # fmt: skip


def above(orbits, seconds=20.0, least=0.0):
    return [u for u in knownsky._above(orbits, HERE, START, seconds) if u.el >= least]


def ring(up, error=0.0, noise=()):
    """Bursts of the ring alert, one every 4.32 s from each."""
    out = []
    for i, u in enumerate(up):
        for t in (0.5 + 0.2 * i + 4.32 * k for k in range(4)):
            hz = knownsky.RING_HZ * (1 + u.shift(START + t)) + error
            out.append({"time": round(t, 3), "frequency_hz": round(hz), "level_db": 12.0})
    out += [{"time": t, "frequency_hz": hz, "level_db": 9.0} for t, hz in noise]
    return {"senders": out, "t0": START}


@pytest.mark.parametrize("error", [0.0, 5200.0, -7000.0])
def test_iridium_satellites_are_told_by_their_doppler_shift(error):
    orbits = fleet()
    up = above(orbits)
    high = [u for u in up if u.el >= 6]
    assert len(high) >= 2 and len(up) > len(high)
    got = knownsky.iridium(ring(high, error), orbits, HERE, START, 20.0)
    assert {p.name for p in got} == {u.orbit.name for u in up}
    assert {p.name for p in got if p.heard} == {u.orbit.name for u in high}
    assert all(p.level == 12.0 for p in got if p.heard)


def test_what_fits_no_satellite_is_not_judged():
    orbits = fleet()
    noise = [(k, knownsky.RING_HZ + 9_000 * (k - 2)) for k in range(5)]
    assert knownsky.iridium(ring([], noise=noise), orbits, HERE, START, 20.0) is None
    # Silence is an answer: they were there, and none was heard.
    got = knownsky.iridium(ring([]), orbits, HERE, START, 20.0)
    assert got and not any(p.heard for p in got)


def test_the_spare_satellites_of_iridium_fly_lower():
    low = [orbit(9000 + k, 31.6 * (k // 11), 360 / 11 * k, turns=14.8) for k in range(66)]
    assert above(low) and knownsky.iridium(ring([]), low, HERE, START, 20.0) == []


def carriers(up, error=0.0):
    out = []
    for u in up:
        for hz in knownsky.ORBCOMM[u.orbit.catnr]:
            track = [[t, round(hz * (1 + u.shift(START + t)) + error)] for t in range(1, 20, 2)]
            out.append({"frequency_hz": track[5][1], "level_db": 20.0, "track": track})
    return {"senders": out, "t0": START}


@pytest.mark.parametrize("error", [0.0, 1500.0, -2600.0])
def test_orbcomm_satellites_have_two_frequencies_each(error):
    numbers = list(knownsky.ORBCOMM)
    orbits = [orbit(n, 40.0 * k, 33.0 * k, 14.2, 47.0) for k, n in enumerate(numbers)]
    # Over the station and beside it, on frequencies of their own.
    at = None
    for k in range(0, 360, 5):
        orbits = [orbit(41179, 200, k, 14.2, 47.0), orbit(41184, 215, k - 10, 14.2, 47.0),
                  orbit(41187, 20, k, 14.2, 47.0)]  # fmt: skip
        if len(above(orbits, least=8)) >= 2:
            at = k
            break
    assert at is not None
    up = above(orbits)
    got = knownsky.orbcomm(carriers(up[:1], error), orbits, HERE, START, 20.0)
    assert [p.name for p in got if p.heard] == [up[0].orbit.name] and len(got) == len(up)
    got = knownsky.orbcomm(carriers(up, error), orbits, HERE, START, 20.0)
    assert all(p.heard and p.level == 20.0 for p in got)


def test_carriers_that_no_orbcomm_sends():
    orbits = [orbit(41179, 200, k, 14.2, 47.0) for k in (0,)]
    odd = {"senders": [{"frequency_hz": 137_500_000, "level_db": 30.0,
                        "track": [[t, 137_500_000] for t in range(1, 20, 2)]}]}  # fmt: skip
    assert knownsky.orbcomm(odd, orbits, HERE, START, 20.0) is None


def test_satellites_that_stand_still():
    az, el = knownsky.still(7.45, HERE)  # right in the south
    assert az == pytest.approx(180, abs=0.1) and el == pytest.approx(36.2, abs=0.5)
    az, el = knownsky.still(HERE.lon, satpass.Location(0.0, HERE.lon, 0.0))
    assert el == pytest.approx(90, abs=0.1)
    assert knownsky.still(-54.0, HERE)[0] == pytest.approx(247, abs=3)
    result = {"senders": [{"frequency_hz": 1_541_450_000, "level_db": 11.0}]}
    (east,) = knownsky.inmarsat(result, HERE, 1541.45e6, 48e3)
    assert (east.name, east.heard, east.level) == ("Atlantic Ocean East", True, 11.0)
    (indian,) = knownsky.inmarsat({"senders": []}, HERE, 1537.1e6, 48e3)
    assert indian.name == "Indian Ocean" and not indian.heard and 0 < indian.el < 40
    assert knownsky.inmarsat({"senders": []}, HERE, 1530e6, 48e3) == []


def test_damaged_looks_do_no_harm():
    bad = {"senders": [None, {"track": [[1], ["a", 2]]}, {"time": "x"}, {"frequency_hz": math.nan}]}
    assert knownsky.iridium(bad, fleet(), HERE, START, 20.0)
    assert knownsky.orbcomm(bad, [], HERE, START, 20.0) == []
    assert knownsky.inmarsat({"senders": "no"}, HERE, 1541.45e6, 48e3)[0].heard is False


def test_the_same_numbers_as_the_experiment():
    known = pytest.importorskip("sdrdsp.known")
    from sdrbox import reachbands, reachfixed, surveyturns
    from sdrdsp.known import longwave, sky

    assert knownsky.INMARSAT == sky.INMARSAT and knownsky.RING_HZ == sky.RING_HZ
    assert [k[:3] for k in known.LOOKS] == [(k, a, b) for k, a, b in reachbands.KNOWN_AT]
    assert [(s.name, s.hz, s.lat, s.lon) for s in longwave.SENDERS] == list(
        reachbands.TIME_SENDERS)  # fmt: skip
    assert set(reachfixed.KNOWN) < set(known.KINDS)
    for turn, stops in surveyturns.STOPS.items():
        assert {known.look_at(hz).kind for hz in stops} == {turn}
        least = next(t.least for t in surveyturns.TURNS if t.id == turn)
        assert all(least > known.look_at(hz).seconds for hz in stops)

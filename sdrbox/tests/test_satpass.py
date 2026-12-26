"""Pass prediction against a fixed element set.

tests/data/sats.tle and sats.omm.json hold the same synthetic elements
(epoch 2026-12-10) for METEOR-M2 3, METEOR-M2 4 and the ISS. The expected
times below were cross-checked with Skyfield's find_events (agreement
within one second).
"""

import json
import math
import urllib.error
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from helpers import orbit_elements

pytest.importorskip("sgp4")

from sdrbox import satpass

DATA = Path(__file__).parent / "data"
LOC = satpass.Location(47.0, 8.0, 400)
DAY = datetime(2026, 12, 10, tzinfo=UTC)


def at(hms: str) -> datetime:
    h, m, s = (int(x) for x in hms.split(":"))
    return DAY.replace(hour=h, minute=m, second=s)


@pytest.fixture(scope="module")
def orbits():
    return satpass.parse_elements((DATA / "sats.tle").read_text())


def test_parse_and_find(orbits):
    assert [o.catnr for o in orbits] == [57166, 59051, 25544]
    assert satpass.find(orbits, "METEOR-M2-3").name == "METEOR-M2 3"
    assert satpass.find(orbits, "meteor m2 4").catnr == 59051
    assert satpass.find(orbits, "ISS").catnr == 25544
    assert satpass.find(orbits, "ISS (ZARYA)").catnr == 25544
    assert satpass.find(orbits, "25544").catnr == 25544
    assert satpass.find(orbits, "NOAA 19") is None


def test_omm_json_gives_the_same_orbit(orbits):
    omm = satpass.parse_elements((DATA / "sats.omm.json").read_text())
    assert [o.catnr for o in omm] == [57166, 59051, 25544]
    t = DAY + timedelta(hours=3)
    for a, b in zip(orbits, omm, strict=True):
        assert a.teme(t) == pytest.approx(b.teme(t), abs=1e-3)
    single = satpass.parse_elements(json.dumps(json.loads((DATA / "sats.omm.json").read_text())[2]))
    assert single[0].catnr == 25544


def test_3le_with_zero_prefix_and_bare_2le():
    lines = (DATA / "sats.tle").read_text().splitlines()
    text = "0 " + lines[0] + "\n" + lines[1] + "\n" + lines[2] + "\n" + lines[4] + "\n" + lines[5]
    got = satpass.parse_elements(text)
    assert got[0].name == "METEOR-M2 3" and got[1].name == "59051"


def test_passes_match_reference(orbits):
    meteor3, _, iss = orbits
    p = satpass.passes(meteor3, LOC, DAY, DAY + timedelta(days=1))
    assert len(p) == 9
    big = next(x for x in p if x.max_elevation > 80)
    assert abs((big.aos - at("10:36:43")).total_seconds()) <= 2
    assert abs((big.los - at("10:52:01")).total_seconds()) <= 2
    assert abs((big.max_at - at("10:44:24")).total_seconds()) <= 2
    assert big.max_elevation == pytest.approx(81.2, abs=0.2)
    assert big.duration == big.los - big.aos
    high = satpass.passes(iss, LOC, DAY, DAY + timedelta(days=1), min_elevation=40)
    assert [round(x.max_elevation) for x in high] == [84, 43, 54]


def test_the_direction_of_a_pass(orbits):
    p = satpass.passes(orbits[0], LOC, DAY, DAY + timedelta(days=1))
    assert {x.northbound for x in p} == {True, False}
    for x in p:
        # Rising in the south and setting in the north is a flight to the north.
        azimuths = [satpass.look_angles(orbits[0].teme(t), LOC, t)[1] for t in (x.aos, x.los)]
        rise, set_ = (abs(a - 180) for a in azimuths)  # degrees from the south
        assert x.northbound == (rise < set_), x


def test_pass_in_progress_at_window_edges(orbits):
    meteor3 = orbits[0]
    p = satpass.passes(meteor3, LOC, at("10:40:00"), at("10:45:00"))
    assert len(p) == 1
    assert p[0].aos == at("10:40:00")  # already up at the start
    assert abs((p[0].los - at("10:52:01")).total_seconds()) <= 2  # followed past the end


def test_horizon_mask(orbits):
    p = satpass.passes(orbits[0], LOC, at("10:30:00"), at("11:00:00"), horizon=10)
    assert len(p) == 1 and p[0].aos > at("10:37:30") and p[0].max_elevation > 80


def test_look_angles_and_gmst():
    # A point straight above the observer is at 90° elevation.
    t = DAY
    g = satpass.gmst(t)
    import math

    ox, _oy, _oz = satpass.observer_ecef(satpass.Location(0, 0, 0))
    r = ox + 500
    teme = (math.cos(g) * r, math.sin(g) * r, 0.0)
    el, _ = satpass.look_angles(teme, satpass.Location(0, 0, 0), t)
    assert el == pytest.approx(90, abs=0.01)


def test_location_parse():
    assert satpass.Location.parse({"lat": 1, "lon": 2}) == satpass.Location(1, 2, 0)
    for bad in (None, {"lat": 1}, {"lat": "x", "lon": 1}, {"lat": 91, "lon": 0}):
        with pytest.raises(satpass.SatError):
            satpass.Location.parse(bad)


def test_propagation_error_is_reported(orbits):
    with pytest.raises(satpass.SatError):
        orbits[2].teme(datetime(2090, 1, 1, tzinfo=UTC))  # long decayed


class FakeNet:
    def __init__(self, answer):
        self.answer = answer
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_element_source_fetch_and_cache(tmp_path):
    omm = (DATA / "sats.omm.json").read_text()
    clock = [1_000_000.0]
    net = FakeNet(omm)
    src = satpass.ElementSource(cache_dir=tmp_path, fetch=net, now=lambda: clock[0])
    got = src.orbits(["METEOR-M2-3", "ISS"])
    assert set(got) == {"METEOR-M2-3", "ISS"}
    assert net.urls[0].endswith("gp.php?CATNR=57166&FORMAT=JSON")
    assert (tmp_path / "METEORM23.json").exists()
    # cached: no new downloads while fresh (mtime is real time, clock is fake)
    clock[0] = (tmp_path / "METEORM23.json").stat().st_mtime + 3600
    src.orbits(["METEOR-M2-3"])
    assert len(net.urls) == 2
    # stale and offline: the old copy still works, the error is kept
    clock[0] += 24 * 3600
    net.answer = OSError("offline")
    assert "METEOR-M2-3" in src.orbits(["METEOR-M2-3"])
    assert any("download failed" in e for e in src.errors)


def test_element_source_bad_answers(tmp_path):
    net = FakeNet("No GP data found")
    src = satpass.ElementSource(cache_dir=tmp_path, fetch=net)
    assert src.orbits(["SOME SAT"]) == {}
    assert "NAME=SOME+SAT" in net.urls[0]
    assert not list(tmp_path.iterdir())  # junk is not cached
    net.answer = '[{"OBJECT_NAME": "X"}]'
    assert src.orbits(["99999"]) == {}
    assert any("bad element data" in e for e in src.errors)
    assert satpass.ElementSource(max_age=10).max_age == satpass.MIN_MAX_AGE


def test_element_source_cache_dir_not_writable(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    src = satpass.ElementSource(
        cache_dir=blocker / "sub", fetch=FakeNet((DATA / "sats.omm.json").read_text())
    )
    assert "ISS" in src.orbits(["ISS"])
    assert any("cannot cache" in e for e in src.errors)


def test_element_source_file(tmp_path):
    src = satpass.ElementSource(file=DATA / "sats.tle")
    assert set(src.orbits(["ISS", "NOAA 19"])) == {"ISS"}


def test_element_sources_reject_oversized_files_and_answers(tmp_path):
    huge = tmp_path / "huge.json"
    huge.write_bytes(b"[" + b" " * satpass.ELEMENT_MAX_BYTES + b"]")
    with pytest.raises(satpass.SatError, match="safely read"):
        satpass.ElementSource(file=huge).orbits(["ISS"])

    stale = tmp_path / "ISS.json"
    stale.write_bytes(b"[" + b" " * satpass.ELEMENT_MAX_BYTES + b"]")
    net = FakeNet("[" + " " * satpass.ELEMENT_MAX_BYTES + "]")
    src = satpass.ElementSource(cache_dir=tmp_path, fetch=net)
    assert src.orbits(["ISS"]) == {}
    assert any("exceeds" in error for error in src.errors)


def test_http_element_response_read_has_an_exact_cap(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self, amount):
            assert amount == satpass.ELEMENT_MAX_BYTES + 1
            return b"x" * amount

    monkeypatch.setattr(satpass.urllib.request, "urlopen", lambda *_a, **_kw: Response())
    with pytest.raises(satpass.SatError, match="exceeds"):
        satpass._http_get("https://example.test/gp")


# -- many satellites, and the Doppler shift ---------------------------------------------


def made_up(k, epoch, **more):
    from helpers import orbit_elements

    return satpass.Orbit.from_omm({**orbit_elements(f"SAT-{k}", 70000 + k, k, epoch), **more})


def test_the_search_misses_no_pass():
    """It skips the time a satellite is far away. Compared with a look every 20 seconds."""
    epoch = datetime(2026, 12, 27, tzinfo=UTC)
    here = satpass.Location(46.5, 7.0, 400)
    shapes = [
        {}, {"MEAN_MOTION": 15.8, "INCLINATION": 51.6}, {"MEAN_MOTION": 12.8, "INCLINATION": 82.5},
        {"MEAN_MOTION": 13.7, "ECCENTRICITY": 0.05}, {"INCLINATION": 35.0},
        {"MEAN_MOTION": 2.3, "ECCENTRICITY": 0.7, "INCLINATION": 63.4},
    ]  # fmt: skip
    for k, shape in enumerate(shapes):
        orbit = made_up(k, epoch, **shape)
        found = satpass.passes(orbit, here, epoch, epoch + timedelta(hours=18), 3, 0)
        up = [
            epoch + timedelta(seconds=20 * i)
            for i in range(18 * 180)
            if orbit.elevation(here, epoch + timedelta(seconds=20 * i)) > 3
        ]
        assert up or not found, shape
        for t in up:
            assert any(p.aos <= t <= p.los for p in found), (shape, t)


def test_the_doppler_shift():
    epoch = datetime(2026, 12, 27, tzinfo=UTC)
    here = satpass.Location(46.5, 7.0, 0)
    orbit = made_up(3, epoch)
    p = max(
        satpass.passes(orbit, here, epoch, epoch + timedelta(days=1), 20),
        key=lambda p: p.max_elevation,
    )
    first, middle, last = (orbit.doppler(here, t) for t in (p.aos, p.max_at, p.los))
    assert 1.8e-5 < first < 2.6e-5 and -2.6e-5 < last < -1.8e-5  # 8 to 11 kHz at 437 MHz
    assert abs(middle) < 1.5e-6
    assert orbit.distance(here, p.max_at) < 1000 < orbit.distance(here, p.aos)
    # The shift adds up to the way that it went.
    steps = int(p.duration.total_seconds())
    way = sum(orbit.doppler(here, p.aos + timedelta(seconds=k + 0.5)) for k in range(steps))
    end = p.aos + timedelta(seconds=steps)
    assert way * satpass.LIGHT_KM_S == pytest.approx(
        orbit.distance(here, p.aos) - orbit.distance(here, end), abs=0.5
    )


def group_answer(epoch, count=8):
    from helpers import orbit_elements

    return json.dumps([orbit_elements(f"SAT-{k}", 70000 + k, k, epoch) for k in range(count)])


def test_one_query_for_many_amateur_satellites(tmp_path):
    epoch = datetime(2026, 12, 27, tzinfo=UTC)
    net = FakeNet(group_answer(epoch))
    numbers = {f"NAME {k}": 70000 + k for k in range(9)}
    src = satpass.ElementSource(cache_dir=tmp_path, fetch=net, numbers=numbers)
    got = src.orbits(numbers)
    assert "GROUP=amateur" in net.urls[0]
    # The one that is not in the list is asked for by its number.
    assert len(net.urls) == 2 and "CATNR=70008" in net.urls[1]
    assert set(got) == {f"NAME {k}" for k in range(8)} and got["NAME 3"].catnr == 70003
    assert src.number("name 3") == 70003 and src.number("ISS") == 25544
    # Few satellites: one query each, as before.
    net.urls.clear()
    few = satpass.ElementSource(cache_dir=tmp_path / "x", fetch=net, numbers=numbers)
    few.orbits(["NAME 1", "NAME 2"])
    assert len(net.urls) == 2 and not any("GROUP" in u for u in net.urls)


@pytest.mark.parametrize(
    "error, asked",
    [
        (OSError("timed out"), 2),
        (urllib.error.HTTPError("u", 403, "Forbidden", None, None), 1),
        (urllib.error.HTTPError("u", 429, "Too many", None, None), 1),
        (urllib.error.HTTPError("u", 404, "Not found", None, None), 10),
    ],
)
def test_a_server_that_does_not_answer_is_left_alone(tmp_path, error, asked):
    net = FakeNet(error)
    numbers = {f"NAME {k}": 70000 + k for k in range(9)}
    src = satpass.ElementSource(cache_dir=tmp_path, fetch=net, numbers=numbers)
    assert src.orbits(numbers) == {}
    assert len(net.urls) == asked
    src.orbits(numbers)
    assert len(net.urls) == 2 * asked  # the next time it is asked again


def test_the_highest_point_does_not_depend_on_where_the_search_begins():
    """At 81 degrees the direction turns by 3 degrees a second."""
    meteor = satpass.parse_elements((DATA / "sats.tle").read_text())[0]
    loc = satpass.Location(47.0, 8.0, 400)
    begin = datetime(2026, 12, 10, 10, 0, tzinfo=UTC)
    for k in range(6):
        start = begin + timedelta(seconds=7 * k)
        p = satpass.passes(meteor, loc, start, begin + timedelta(hours=1), 30.0)[0]
        azimuth = satpass.look_angles(meteor.teme(p.max_at), loc, p.max_at)[1]
        assert azimuth == pytest.approx(104.26, abs=0.3)


def test_height_and_the_earths_shadow():
    """A polar orbit over the terminator stays lit; one through noon and midnight does not."""
    epoch = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)  # the sun is over the equator, at 0 h
    row = orbit_elements("A", 1, 3, epoch)
    row.update(INCLINATION=90.0, MEAN_MOTION=15.2, ECCENTRICITY=0.0001)
    share = {}
    for node in (0.0, 90.0):
        orbit = satpass.Orbit.from_omm({**row, "RA_OF_ASC_NODE": node})
        times = [epoch + timedelta(minutes=k) for k in range(95)]
        share[node] = sum(orbit.sunlit(t) for t in times) / len(times)
        assert all(480 < orbit.height(t) < 545 for t in times)
        assert orbit.period_min == pytest.approx(94.7, abs=0.2) and orbit.inclination == 90
    assert share[90.0] == 1 and 0.58 < share[0.0] < 0.68
    x, y, z = satpass.sun_direction(datetime(2026, 6, 21, 8, tzinfo=UTC))
    assert math.degrees(math.asin(z)) == pytest.approx(23.44, abs=0.01)
    assert x * x + y * y + z * z == pytest.approx(1)

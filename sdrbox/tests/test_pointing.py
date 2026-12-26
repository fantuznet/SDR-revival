"""The Point page's side of the box: sweeps of a directional antenna, the sun and
satellite passes. The antenna is a made-up pattern (pointing.demo_yagi)."""

import dataclasses
import io
import json
import math
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import coverage, pointing, satpass, trafficmap

DATA = Path(__file__).parent / "data"
NOISE = -90.0


def _sample(bearing, target, t, snr=30.0, extra=0.0):
    signal = NOISE + snr + pointing.demo_yagi(bearing - target) + extra
    level = 10 * math.log10(10 ** (signal / 10) + 10 ** (NOISE / 10))
    return (float(bearing) % 360, level, NOISE, t)


def _steps(target, step=30, snr=30.0, each=5):
    return [
        _sample(b, target, i * 3 + k * 0.1, snr)
        for i, b in enumerate(range(0, 360, step))
        for k in range(each)
    ]


def _turn(target, seconds=60, snr=30.0, extra=lambda t: 0.0):
    n = seconds * 10
    return [_sample(370 * i / n, target, i / 10, snr, extra(i / 10)) for i in range(n)]


@pytest.mark.parametrize("target", [3, 125, 211.5, 358])
def test_a_slow_turn_gives_the_bearing_the_beam_and_front_to_back(target):
    r = pointing.analyse(_turn(target))
    assert r["ok"] and r["covered_deg"] == 360
    assert abs(coverage.angle_diff(r["bearing"], target)) < 2
    assert 5 <= r["accuracy"] <= 12
    assert r["beam"] == pytest.approx(54, abs=4)
    assert r["front_back_db"] == pytest.approx(14.5, abs=1.5) and not r["front_back_least"]
    assert len(r["curve"]) == 72 and max(r["curve"]) == 0
    # The made-up antenna has a lobe on each side, 13 dB down.
    assert all(x["db"] < -10 for x in r["lobes"])
    assert r["notes"] == []


@pytest.mark.parametrize("step", [15, 30, 45])
def test_a_few_steps_are_enough(step):
    r = pointing.analyse(_steps(125, step))
    assert r["ok"] and r["step"] == step and r["directions"] == 360 // step
    assert abs(coverage.angle_diff(r["bearing"], 125)) < 4
    assert r["covered_deg"] == 360


def test_bearings_hold_against_fading_and_an_unsteady_hand():
    rng, wrong = random.Random(1), []
    for _ in range(60):
        target = rng.uniform(0, 360)
        fades = [rng.gauss(0, 1.5) for _ in range(40)]
        turn = [
            ((b + rng.gauss(0, 3)) % 360, level + fades[int(t // 1.6)], n, t)
            for b, level, n, t in _turn(target)
        ]
        r = pointing.analyse(turn)
        wrong.append(abs(coverage.angle_diff(r["bearing"], target)) / r["accuracy"])
    wrong.sort()
    # "±" is about one standard deviation: two in three inside it, and nearly all in twice.
    assert wrong[40] < 1 and wrong[56] < 2


def test_a_signal_that_pauses_counts_with_what_it_sent():
    turn = [
        (b, NOISE if i // 5 % 2 else level, n, t) for i, (b, level, n, t) in enumerate(_turn(80))
    ]
    r = pointing.analyse(turn)
    assert abs(coverage.angle_diff(r["bearing"], 80)) < 8
    assert any("pauses" in n for n in r["notes"])


def test_no_bearing_without_a_signal_or_with_an_all_round_antenna():
    quiet = pointing.analyse([(float(b), NOISE + b % 2, NOISE, b / 10) for b in range(0, 360, 5)])
    assert not quiet["ok"] and "No signal" in quiet["why"]
    whip = pointing.analyse([(float(b), -60 + b % 2, NOISE, b / 10) for b in range(0, 360, 5)])
    assert not whip["ok"] and "every direction" in whip["why"]
    few = pointing.analyse([(0.0, -50, NOISE, 0), (90.0, -60, NOISE, 1)])
    assert not few["ok"] and "three directions" in few["why"]


def test_part_of_a_turn():
    r = pointing.analyse([_sample(b, 100, b / 6) for b in range(20, 181)])
    assert r["ok"] and abs(r["bearing"] - 100) < 2
    assert 155 <= r["covered_deg"] <= 170 and None in r["curve"]
    assert "front_back_db" not in r  # the back was never measured
    cut = pointing.analyse([_sample(b, 100, b / 6) for b in range(20, 101)])
    assert cut["ok"] and "beam" not in cut and cut["accuracy"] > 15
    assert any("ended inside the beam" in n for n in cut["notes"])


def test_what_a_sweep_says_about_itself():
    fades = pointing.analyse(_turn(125, snr=45, extra=lambda t: -6 if t > 40 else 0))
    # Bearings 0 to 10 are measured twice, at the start and at the end.
    assert fades["drift_db"] == pytest.approx(-6, abs=1)
    assert any("changed by 6 dB" in n for n in fades["notes"])
    fast = pointing.analyse(_turn(125, seconds=12))
    assert any("Turn slower" in n for n in fast["notes"])
    assert any("automatic" in n for n in pointing.analyse(_turn(125), "auto")["notes"])
    weak = pointing.analyse(_turn(125, snr=8))
    assert weak["front_back_least"] and weak["front_back_db"] < 10


def test_a_second_direction_almost_as_strong():
    def both(b, t):
        one, two = _sample(b, 60, t), _sample(b, 200, t, snr=28)
        return (one[0], 10 * math.log10(10 ** (one[1] / 10) + 10 ** (two[1] / 10)), NOISE, t)

    r = pointing.analyse([both(370 * i / 600, i / 10) for i in range(600)])
    assert abs(r["bearing"] - 60) < 4
    assert r["lobes"][0]["bearing"] == 200 and r["lobes"][0]["db"] == pytest.approx(-2, abs=0.5)
    assert any("Almost as strong at 200°" in n for n in r["notes"])


@pytest.fixture
def box(client, tmp_path):
    """The demo box with the traffic map and the Point page."""
    m = client.manager
    m.settings = dataclasses.replace(m.settings, data_dir=tmp_path / "data")
    for feature in (trafficmap, pointing):
        ext = feature.make_extension(SimpleNamespace(), m.config, m)
        ext.attach(m)
        ext.routes(client.app)
    return client


def _body(**more):
    return {"samples": [list(s) for s in _steps(125)], "freq": 145.5e6, **more}


def test_a_sweep_is_checked_and_kept(tmp_path):
    got = pointing.clean_sweep(
        _body(name=" HB9CV ", radio="rtl", gain=20, lat=46.5, lon=7.0, by="hand", evil="x"), 1e9
    )
    assert got["name"] == "HB9CV" and got["gain"] == 20 and "evil" not in got
    assert got["result"]["ok"] and len(got["samples"]) == 60
    for bad in (
        {"samples": []},
        {"samples": "x"},
        {"samples": [[1, 2, 3]]},
        {"samples": [[None, -50, None, 0]] * 3},
        {"samples": [[0, float("nan"), None, 0]] * 3},
        {"samples": [[0, -50, None, 0]] * (pointing.MAX_SAMPLES + 1)},
        {"freq": None},
        {"freq": "x"},
        {"lat": 46.5},
        {"gain": True},
    ):
        with pytest.raises(pointing.PointError):
            pointing.clean_sweep(_body() | bad, 1e9)

    sweeps = pointing.Sweeps(tmp_path / "pointing")
    assert sweeps.all() == []
    first, second = sweeps.save(got), sweeps.save(got)  # in the same second
    assert first["id"] != second["id"] and second["id"].endswith("-1")
    assert sweeps.load(first["id"])["samples"][0][0] == 0
    assert [s["id"] for s in sweeps.all()] == [second["id"], first["id"]]
    assert "samples" not in sweeps.all()[0]
    assert sweeps.delete(first["id"]) and not sweeps.delete(first["id"])
    for bad in ("../../etc/passwd", "", "x"):
        with pytest.raises(pointing.PointError):
            sweeps.load(bad)
    (tmp_path / "pointing" / "notes.json").write_text("{}")  # someone else's file
    (tmp_path / "pointing" / "20260101-000000.json").write_text("{broken")
    assert len(sweeps.all()) == 1


def test_only_the_newest_sweeps_stay(tmp_path, monkeypatch):
    monkeypatch.setattr(pointing, "KEEP", 3)
    sweeps = pointing.Sweeps(tmp_path)
    one = pointing.clean_sweep(_body(), 0)
    ids = [sweeps.save(one | {"time": 1e9 + i})["id"] for i in range(5)]
    assert [s["id"] for s in sweeps.all()] == ids[:1:-1]
    assert len(list(tmp_path.iterdir())) == 3


@pytest.mark.parametrize(
    ("when", "lat", "lon", "az", "el"),
    [  # from PyEphem 4.2, without refraction
        (datetime(2026, 6, 21, 10, 0, tzinfo=UTC), 47.0, 8.0, 134.88, 60.37),
        (datetime(2026, 12, 26, 15, 0, tzinfo=UTC), 47.0, 8.0, 227.28, 5.06),
        (datetime(2027, 3, 1, 6, 0, tzinfo=UTC), -33.9, 18.4, 87.89, 16.94),
    ],
)
def test_the_sun(when, lat, lon, az, el):
    got = pointing.sun(lat, lon, when)
    assert got["az"] == pytest.approx(az, abs=0.1) and got["el"] == pytest.approx(el, abs=0.1)


def test_where_to_point_through_a_pass():
    pytest.importorskip("sgp4")
    meteor = satpass.parse_elements((DATA / "sats.tle").read_text())[0]
    loc = satpass.Location(47.0, 8.0, 400)
    now = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
    got = pointing.pass_view("METEOR-M2 3", meteor, loc, now)
    assert (got["aos_az"], got["max_az"], got["los_az"]) == (15, 104, 194)  # from PyEphem 4.2
    assert got["max_elevation"] == pytest.approx(81.2, abs=0.2) and not got["slow"]
    track = got["track"]
    assert 150 < len(track) <= pointing.PASS_POINTS
    assert track[0][0] == pytest.approx(got["aos"], abs=0.1)
    assert track[-1][0] == pytest.approx(got["los"], abs=0.1)
    middle = track[len(track) // 2]
    assert middle[1:] == [
        pytest.approx(98.27, abs=0.1),
        pytest.approx(81.18, abs=0.1),
        pytest.approx(825.6, abs=1),
        pytest.approx(-0.118, abs=0.01),
    ]
    assert track[0][4] == pytest.approx(-6.66, abs=0.01)  # km/s: it comes closer
    # While it runs, the same pass; after it, the next one.
    during = pointing.next_pass(meteor, loc, now + timedelta(minutes=15))
    assert abs(during.aos.timestamp() - got["aos"]) < 2
    assert pointing.next_pass(meteor, loc, now + timedelta(minutes=30)).aos > during.los


class _Still:
    """A satellite that stays over the equator at 10 degrees east."""

    name, catnr = "GEO", 1

    def teme(self, when):
        a = satpass.gmst(when) + math.radians(10)
        return 42164 * math.cos(a), 42164 * math.sin(a), 0.0

    def elevation(self, loc, when):
        return satpass.look_angles(self.teme(when), loc, when)[0]


def test_a_satellite_that_never_sets_and_one_that_never_rises():
    now = datetime(2026, 12, 10, 10, 30, tzinfo=UTC)
    up = pointing.pass_view("GEO", _Still(), satpass.Location(47.0, 8.0), now)
    assert up["slow"] and 2 <= len(up["track"]) <= pointing.PASS_POINTS
    assert up["track"][0][0] <= now.timestamp() < up["track"][-1][0]
    assert {round(p[1]) for p in up["track"]} == {177} and {round(p[2]) for p in up["track"]} == {
        36
    }
    down = pointing.pass_view("GEO", _Still(), satpass.Location(47.0, -170.0), now)
    assert down["track"] == [] and "does not rise" in down["why"]


def test_point_api(box):
    client = box
    here = {"lat": 46.5, "lon": 7.0}
    got = client.get("/api/point", params=here).json()
    assert got["place"] == here and got["sweeps"] == []
    assert 0 <= got["sun"]["az"] < 360
    assert got["demo"]["bearing"] == pointing.DEMO_BEARING and len(got["demo"]["pattern"]) == 72
    assert client.get("/api/point", params={"lat": 100, "lon": 7}).status_code == 400

    saved = client.post("/api/point/sweep", json=_body(name="Yagi"))
    assert saved.status_code == 200
    sid = saved.json()["id"]
    assert abs(saved.json()["result"]["bearing"] - 125) < 3
    assert client.get("/api/point").json()["sweeps"][0]["name"] == "Yagi"
    assert len(client.get(f"/api/point/sweep/{sid}").json()["samples"]) == 60
    table = client.get(f"/api/point/sweep/{sid}.csv")
    assert table.headers["content-type"].startswith("text/csv")
    assert table.text.splitlines()[0] == "bearing,level_db,noise_db,seconds"
    assert client.post("/api/point/sweep", json={"samples": 3}).status_code == 400
    assert client.delete(f"/api/point/sweep/{sid}").json() == {"deleted": sid}
    assert client.delete(f"/api/point/sweep/{sid}").status_code == 404
    assert client.get(f"/api/point/sweep/{sid}").status_code == 404
    assert client.get("/api/point/sweep/nonsense").status_code == 404


def test_point_page_and_aims_need_no_more_than_the_box_has(box):
    client = box
    assert client.get("/point").status_code == 200
    aims = client.get("/api/point/aims")
    assert aims.status_code == 200 and set(aims.json()) == {"stations", "weak", "skyline"}


def test_satellites_come_from_the_map_and_from_other_features(box):
    pytest.importorskip("sgp4")
    client, m, here = box, box.manager, {"lat": 47.0, "lon": 8.0}
    meteor, _, iss = satpass.parse_elements((DATA / "sats.tle").read_text())
    m.traffic_map.orbits = {"ISS": iss}
    m.satellite_orbits = lambda: {"METEOR": meteor, "ISS": meteor}
    assert m.pointing.orbits() == {"ISS": iss, "METEOR": meteor}  # the map's own first
    rows = client.get("/api/point/passes", params=here).json()
    assert {r["name"] for r in rows["passes"]} <= {"ISS", "METEOR"} and rows["errors"] == []
    one = client.get("/api/point/pass", params={"sat": "ISS (ZARYA)", **here})
    assert one.status_code == 200 and one.json()["name"] == "ISS"
    unknown = client.get("/api/point/pass", params={"sat": "SO-50", **here})
    assert unknown.status_code == 400 and "map: satellites:" in unknown.json()["detail"]

    def broken():
        raise RuntimeError

    m.satellite_orbits = broken
    assert m.pointing.orbits() == {"ISS": iss}


def test_without_a_place_the_page_still_opens(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "nowhere.yaml"))
    config = SimpleNamespace(sections={})
    manager = SimpleNamespace(
        settings=SimpleNamespace(data_dir=tmp_path, demo=False), config=config
    )
    ext = pointing.make_extension(SimpleNamespace(), config, manager)
    ext.attach(manager)
    got = ext.view(None, None)
    assert got["place"] is None and "location:" in got["why"] and got["demo"] is None
    assert got["sweeps"] == [] and got["satellites"] == []
    with pytest.raises(pointing.PointError):
        ext.passes(None, None)
    # The Ham info panel's satellites, from the element file of the stations file.
    pytest.importorskip("sgp4")
    config.sections = {
        "ham": {"satellites": ["ISS", "NOSUCH"]},
        "satellites": {"tle_file": str(DATA / "sats.tle")},
        "location": {"lat": 46.5, "lon": 7.0, "alt": 700},
    }
    ext._ham = (-math.inf, {})
    assert list(ext.orbits()) == ["ISS"]
    assert ext.place(None, None).alt == 700


def test_pointing_command(tmp_path):
    from sdrbox.cli import main

    folder, out = tmp_path / "pointing", io.StringIO()
    assert main(["pointing", "list", "--dir", str(folder)], out=out) == 1
    assert "No sweeps yet" in out.getvalue()
    sweeps = pointing.Sweeps(folder)
    sid = sweeps.save(pointing.clean_sweep(_body(name="Yagi"), 1e9))["id"]
    quiet = [[b, NOISE, NOISE, b] for b in range(0, 360, 30)]
    sweeps.save(pointing.clean_sweep(_body(samples=quiet), 1e9 + 5))
    out = io.StringIO()
    assert main(["pointing", "list", "--dir", str(folder)], out=out) == 0
    assert "Yagi" in out.getvalue() and "no bearing" in out.getvalue()
    out = io.StringIO()
    assert main(["pointing", "show", sid, "--dir", str(folder)], out=out) == 0
    assert "Signal at 12" in out.getvalue() and "Front to back" in out.getvalue()
    assert main(["pointing", "show", "--dir", str(folder)], out=io.StringIO()) == 2
    assert main(["pointing", "show", "nope", "--dir", str(folder)], out=io.StringIO()) == 1


def test_pointing_command_shows_a_pass(tmp_path):
    pytest.importorskip("sgp4")
    from sdrbox.cli import main

    stations = tmp_path / "stations.yaml"
    stations.write_text(
        json.dumps(
            {
                "devices": {},
                "stations": {},
                "location": {"lat": 46.5, "lon": 7.0},
                "satellites": {"tle_file": str(DATA / "sats.tle")},
            }
        )
    )
    out = io.StringIO()
    main(["--config", str(stations), "pointing", "pass", "ISS"], out=out)
    assert "azimuth" in out.getvalue() or "does not rise" in out.getvalue()
    out = io.StringIO()
    assert main(["--config", str(stations), "pointing", "pass", "SO-50"], out=out) == 1
    assert "not in the element file" in out.getvalue()

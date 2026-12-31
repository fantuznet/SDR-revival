"""Transmitters that never move: who stands where and what the way costs
(rfmap/fixed.py). A made-up place and made-up transmitters around it."""

import json
import math

import numpy as np
import pytest

from sdrdsp import panel
from sdrdsp.propagation import loss, terrain
from sdrdsp.propagation.dem import demo_landscape
from sdrdsp.rfmap import fixed

HOME = (46.5, 7.0)


class Flat:
    """Land as high as the sea, with a thin wall at one distance to the north."""

    def __init__(self, wall_km=None, wall_m=0.0):
        self.wall_km, self.wall_m, self.asked = wall_km, wall_m, 0

    def height(self, lat, lon, missing=None):
        self.asked += 1
        km = (np.asarray(lat, float) - HOME[0]) * 111.195
        out = np.zeros(np.shape(km))
        if self.wall_km is not None:
            out[np.argmin(np.abs(km - self.wall_km))] = self.wall_m
        return out


def north(km, east=0.0):
    return HOME[0] + km / 111.195, HOME[1] + east


def write(folder, name, data):
    (folder / name).write_text(json.dumps(data))


def register(folder, *emitters):
    write(folder, "register_ch-broadcast.json",
          {"id": "ch-broadcast", "time": 0, "sites": 1, "emitters": list(emitters)})  # fmt: skip


def mast(km, *stations, name="Hill", dbm=60.0, kind="fm"):
    lat, lon = north(km)
    return {"name": name, "kind": kind, "lat": lat, "lon": lon, "eirp_dbm": dbm,
            "stations": [list(s) for s in stations]}  # fmt: skip


def repeater(km, freq, mode, name="DEMO", **more):
    lat, lon = north(km)
    return {"name": name, "kind": "repeater", "mode": mode, "lat": lat, "lon": lon, "freq": freq,
            **more}  # fmt: skip


def test_registers_and_repeater_lists_say_who_stands_where(tmp_path):
    register(tmp_path, mast(20, [98.1e6, "One", "A123"], [99.5e6, "Two", None]),
             mast(250, [101e6, "Too far", None]))  # fmt: skip
    write(tmp_path, "repeaters.json", [
        repeater(10, 438.5e6, "DMR", "DEMO-1", cc=3), repeater(12, 439.1e6, "FM", "DEMO-2"),
        repeater(14, 430.4e6, "TETRA", "DEMO-3"), repeater(300, 438.7e6, "DMR", "DEMO-4"),
    ])  # fmt: skip
    got = {s["name"]: s for s in fixed.senders(tmp_path, *HOME, 200)}
    assert sorted(got) == ["DEMO-1", "DEMO-3", "One", "Two"]
    one = got["One"]
    assert (one["kind"], one["hz"], one["site"], one["code"]) == ("fm", 98_100_000, "Hill", "A123")
    assert one["power_dbm"] == 60.0 and "opendata.swiss" in one["credit"]
    assert got["DEMO-1"]["code"] == 3 and got["DEMO-1"]["power_dbm"] is None
    assert got["DEMO-3"]["kind"] == "tetra" and got["DEMO-3"]["code"] is None


def test_nothing_from_the_band_of_the_authorities_and_no_damaged_row(tmp_path):
    lost = repeater(5, 438.5e6, "DMR", "DEMO-9")
    del lost["lat"]
    write(tmp_path, "repeaters.json", [
        repeater(10, 380e6, "TETRA"), repeater(10, 392.5e6, "TETRA"), repeater(10, 399.9e6, "DMR"),
        repeater(10, 400e6, "TETRA", "DEMO-5"), lost, "text",
        {**repeater(10, 438.9e6, "DMR"), "kind": "beacon"},
    ])  # fmt: skip
    assert [s["name"] for s in fixed.senders(tmp_path, *HOME, 200)] == ["DEMO-5"]
    assert fixed.senders(tmp_path / "missing", *HOME, 200) == []


def test_on_one_frequency_only_the_strongest(tmp_path):
    # 10 dB less power makes up for less than a third of the distance.
    register(tmp_path, *[mast(km, [98.1e6, f"S{km}", None], name=f"at {km}", dbm=dbm)
                         for km, dbm in ((10, 50), (40, 60), (80, 60), (150, 60), (20, 60))])  # fmt: skip
    got = fixed.senders(tmp_path, *HOME, 200)
    assert [s["name"] for s in got] == ["S20", "S10", "S40"]
    # The same station twice, in the register and in the own list, counts once.
    register(tmp_path, mast(20, [98.1e6, "S20", None]), mast(20.1, [98.1e6, "S20", None]))
    assert len(fixed.senders(tmp_path, *HOME, 200)) == 1


def test_a_country_full_of_fm_does_not_crowd_out_a_repeater(tmp_path, monkeypatch):
    monkeypatch.setattr(fixed, "MOST", 5)
    register(tmp_path, *[mast(20 + n, [(88 + n) * 1e6, f"S{n}", None]) for n in range(9)])
    write(tmp_path, "repeaters.json", [repeater(90, 438.5e6, "DMR", "DEMO-1")])
    assert {s["kind"] for s in fixed.senders(tmp_path, *HOME, 200)} == {"fm"}
    got = fixed.senders(tmp_path, *HOME, 200, ("dmr", "tetra"))
    assert [s["name"] for s in got] == ["DEMO-1"]


def test_free_sight_costs_nothing_and_a_wall_costs_what_the_book_says():
    lat, lon = north(20)
    [free] = fixed.ways(Flat(), (*HOME, 200.0), [(lat, lon, 100e6, 200.0)])
    assert free["km"] == pytest.approx(20.0, abs=0.05) and free["az"] == pytest.approx(0, abs=0.01)
    # 32.45 + 20 log km + 20 log MHz
    assert free["free"] == pytest.approx(32.45 + 26.02 + 40, abs=0.05)
    assert free["direct"] is True and free["scattered"] is None and free["bent"] < 1.0
    [behind] = fixed.ways(Flat(10, 500.0), (*HOME, 200.0), [(lat, lon, 100e6, 200.0)])
    assert behind["direct"] is False and behind["scattered"] > 20
    # One edge in the middle: v = h sqrt(2 (d1 + d2) / (lambda d1 d2)), with the curve of the Earth.
    h = 300 + 10_000**2 / (2 * 4 / 3 * 6_371_000)
    v = h * math.sqrt(2 * 20_000 / (2.998 * 10_000 * 10_000))
    assert behind["bent"] == pytest.approx(float(loss.knife_edge_db(v)), abs=2.0)


def test_the_same_loss_as_the_profile_of_the_map():
    from sdrdsp.propagation import sight

    dem = demo_landscape()
    to = terrain.destination(*HOME, 216.0, 24_800)
    lat, lon = float(to[0]), float(to[1])
    [way] = fixed.ways(dem, (*HOME, 9.0), [(lat, lon, 98.8e6, 50.0)])
    report = sight.path_report(
        dem, (*HOME, 9.0), (lat, lon), None, 98.8e6, reflect=False, agl=50.0, bands=(98.8e6,)
    )
    assert way["direct"] is report["line_of_sight"]
    assert way["bent"] == pytest.approx(report["bands"][0]["bent_db"], abs=1.0)


def test_a_mast_with_many_stations_is_read_once_and_the_neighbour_not_at_all():
    dem, (lat, lon) = Flat(), north(20)
    got = fixed.ways(dem, (*HOME, 9.0), [(lat, lon, hz * 1e6, 50.0) for hz in range(88, 108)])
    assert len(got) == 20 and dem.asked == 1
    lat, lon = north(0.03)
    [next_door] = fixed.ways(dem, (*HOME, 9.0), [(lat, lon, 144.8e6, 10.0)])
    assert dem.asked == 1 and next_door["direct"] and next_door["bent"] == 0.0


def test_the_panel_answers_for_lists_and_for_points(tmp_path, capsys):
    register(tmp_path, mast(20, [98.1e6, "One", None]))

    def run(*more):
        code = panel.main(["reception-fixed", "--lat", "46.5", "--lon", "7.0", "--demo", *more])
        return code, json.loads(capsys.readouterr().out)

    lat, lon = north(30)
    code, out = run("--agl", "9", "--folder", str(tmp_path), f"--points={lat},{lon},144800000,10")
    assert code == 0 and [s["name"] for s in out["senders"] if s["kind"] != "nav"] == ["One"]
    # The VOR come with the program: no register has to be downloaded for them.
    assert any(s["code"] == "FRI" and s["hz"] == 110_850_000 for s in out["senders"])
    assert out["senders"][0]["km"] == pytest.approx(20, abs=0.05) and "bent" in out["senders"][0]
    assert len(out["points"]) == 1 and out["points"][0]["km"] == pytest.approx(30, abs=0.05)
    code, out = run()
    assert code == 0 and out["senders"] == [] and out["points"] == []
    for bad in ("1,2,3", "x,7,1e8,10", "99,7,1e8,10", "46.5,7,1,10", "46.5,7,1e8,-5"):
        code, out = run(f"--points={bad}")
        assert code != 0 and "--points wants" in out["error"], bad


def test_senders_that_are_always_on(tmp_path):
    """DAB+, beacons and FM repeaters: with what tells each of them on the air."""
    block = 227.36e6
    lat, lon = north(30)
    dab = {"kind": "dab", "lat": lat, "lon": lon, "name": "Hill", "eirp_dbm": 70.0,
           "bands": [[block - 768e3, block + 768e3]], "tii": "12-3"}  # fmt: skip
    wide = {**dab, "name": "Any", "bands": [[174e6, 230e6]], "tii": None}  # its block is unknown
    register(tmp_path, dab, wide)
    write(tmp_path, "repeaters.json", [
        repeater(20, 145.7e6, "FM", "R1", tone_out="88.5"), repeater(40, 145.6e6, "FM/DMR", "R2"),
        repeater(50, 432.4e6, "CW", "B1", kind="beacon"), repeater(60, 145.3e6, "D-STAR", "R3"),
    ])  # fmt: skip

    def got(*kinds):
        return [(s["name"], s["hz"], s["code"]) for s in fixed.senders(tmp_path, *HOME, 200, kinds)]

    assert got("dab") == [("Hill", 227_360_000, "12-3")]
    assert sorted(got("repeater")) == [("R1", 145_700_000, "88.5"), ("R2", 145_600_000, None)]
    assert got("beacon") == [("B1", 432_400_000, None)]
    assert got("dmr") == [("R2", 145_600_000, None)]
    assert all(108e6 <= hz <= 118e6 for _, hz, _ in got("nav"))

"""Measured points on the RF map: readings bend the open-data estimate."""

import json

import numpy as np
import pytest

from sdrdsp.rfmap import cli, measured, model, store


def pt(lat, lon, floor, **kw):
    return {
        "lat": lat,
        "lon": lon,
        "freq": 145e6,
        "floor_db": floor,
        "device": "rtl",
        "gain": 30,
        **kw,
    }


def test_clean_keeps_known_fields_and_refuses_nonsense():
    p = measured.clean(
        {**pt(46.5, 7.0, -80.0), "mac": "aa:bb", "acc_m": "12", "signals": "x"}, now=5
    )
    assert p["time"] == 5 and p["acc_m"] == 12.0 and "mac" not in p and "signals" not in p
    for bad in ({"lat": 1}, pt(95, 7, -80), {**pt(46, 7, -80), "freq": 1}, pt(46, 7, float("nan"))):
        with pytest.raises(ValueError):
            measured.clean(bad)


def test_csv_round_trip_and_column_names():
    text = "lat,lon,freq_mhz,noise_dbfs,device\n46.5,7.0,145,-80.5,rtl\nbad,row,,,\n46.6,7.1,145,-70,rtl\n"
    got = measured.parse_csv(text)
    assert [p["floor_db"] for p in got] == [-80.5, -70.0] and got[0]["source"] == "import"
    back = measured.parse_csv(measured.to_csv(got))
    assert [(p["lat"], p["freq"], p["floor_db"]) for p in back] == [
        (p["lat"], p["freq"], p["floor_db"]) for p in got
    ]


def test_relative_is_per_radio_gain_and_band():
    pts = [
        pt(46.5, 7.0, -80),
        pt(46.6, 7.0, -70),
        pt(46.5, 7.1, -60, gain=10),
        {**pt(46.5, 7, -50), "freq": 435e6},
    ]
    assert measured.relative(pts) == [-5.0, 5.0, 0.0, 0.0]  # lone readings say nothing relative
    assert measured.same_band(146e6, 145e6) and not measured.same_band(435e6, 145e6)


def test_airspy_readings_from_before_the_gain_steps_stand_alone():
    """A gain of 15 once left the VGA at 0. Newer readings name their stages."""
    old = [{**pt(46.5, 7.0, -95), "driver": "airspy"}, {**pt(46.6, 7.0, -93), "driver": "airspy"}]
    new = [{**p, "floor_db": p["floor_db"] + 20, "gain_stages": "LNA=9,MIX=6,VGA=11"} for p in old]
    pts = [measured.clean(p) for p in old + new]
    assert measured.relative(pts) == [-1.0, 1.0, -1.0, 1.0]
    back = measured.parse_csv(measured.to_csv(pts))
    assert [p.get("gain_stages") for p in back] == [None, None, *["LNA=9,MIX=6,VGA=11"] * 2]
    rows = measured.profile(pts)["rows"]
    assert {r["gain_stages"] for r in rows} == {None, "LNA=9,MIX=6,VGA=11"}
    for bad in ("LNA=9;rm", "<b>", "x" * 300, 15):
        assert "gain_stages" not in measured.clean({**old[0], "gain_stages": bad})


def test_fuse_follows_readings_near_them_and_the_estimate_far_away():
    m = model.build(model.Scene(), 46.5, 7.0, 145e6, 10_000, 41)
    flat = m.noise_db.copy()
    quiet = [pt(46.5 + d, 7.0, -82.0) for d in (-0.03, -0.02, 0.02, 0.03)]
    loud = pt(46.5, 7.0, -64.0)
    got = measured.fuse(m, [*quiet, loud], model.Scene())
    c = 20  # the centre cell, at the loud reading
    assert m.noise_db[c, c] > flat[c, c] + 5
    assert m.score[c, c] < model.score_of(flat, m.overload_dbm, m.inband_dbm, m.freq)[c, c]
    assert abs(m.noise_db[0, 0] - flat[0, 0]) < 0.5  # a corner, far from all readings
    assert got["used"] == 5 and got["groups"] == 1 and len(got["points"]) == 5
    layer = got["layer"]
    assert np.isnan(layer[0, 0]) and layer[c, c] > 5  # 18 dB over the median, smoothed
    assert {p["rel_db"] for p in got["points"]} == {0.0, 18.0}
    # A single reading is drawn but does not repaint the map.
    m2 = model.build(model.Scene(), 46.5, 7.0, 145e6, 10_000, 41)
    one = measured.fuse(m2, [loud], model.Scene())
    assert one["used"] == 0 and np.allclose(m2.noise_db, flat)


@pytest.mark.parametrize(
    "source",
    [
        {"kind": "power_line", "kv": 20.0, "points": [[46.3, 7.001], [46.7, 7.001]]},
        {"kind": "wind_turbine", "points": [[46.5005, 7.001]]},
        {
            "kind": "substation",
            "kv": 110.0,
            "points": [[46.5, 7.0]],
            "outline": [[[46.499, 6.999], [46.499, 7.002], [46.501, 7.002], [46.499, 6.999]]],
        },
    ],
)
def test_a_reading_beside_a_line_does_not_paint_the_surroundings(source):
    """It is as loud as the estimate says for its place, 20 m from the line. The average
    of its cell of 500 m is far quieter: against that, 700 m around it turned loud."""
    scene = model.Scene(lines=[source])
    m = model.build(scene, 46.5, 7.0, 7e6, 10_000, 41)
    before = m.noise_db.copy()
    places = [(46.5005, 7.0012), (46.47, 7.05), (46.53, 7.05), (46.47, 6.95), (46.53, 6.95)]
    level = model.noise_at(m, scene, *zip(*places, strict=True))
    assert level[0] > before[20, 20] + 4  # beside the line, and the cell it is in
    assert level[1:] == pytest.approx([before[27, 28], before[13, 28], before[27, 12],
                                       before[13, 12]], abs=1.5)  # fmt: skip
    readings = [pt(*at, -100.0 + db, freq=7e6) for at, db in zip(places, level, strict=True)]
    measured.fuse(m, readings, scene)
    assert np.abs(m.noise_db - before).max() < 0.01
    # And one that is 10 dB louder than that still bends the map.
    readings[0]["floor_db"] += 10
    measured.fuse(m, readings, scene)
    assert m.noise_db[20, 20] > before[20, 20] + 5


def test_store_points_merge_cap_import_and_forget(tmp_path, monkeypatch):
    assert store.add_points(tmp_path, [pt(46.5, 7.0, -80, time=1)]) == 1
    assert store.add_points(tmp_path, [pt(46.5, 7.0, -80, time=1), pt(46.6, 7.0, -70, time=2)]) == 2
    monkeypatch.setattr(measured, "MAX_POINTS", 2)
    assert store.add_points(tmp_path, [pt(46.7, 7.0, -75, time=3)]) == 2
    assert [p["time"] for p in store.points(tmp_path)] == [2, 3]  # the oldest went
    box = {"south": 46.65, "west": 6.9, "north": 46.75, "east": 7.1}
    assert len(store.points(tmp_path, box)) == 1
    res = store.import_text(tmp_path, "measurements", "lat,lon,freq_mhz,floor_db\n46.5,7,145,-81\n")
    assert res["file"] == "measurements.json"
    assert store.summary(tmp_path)["measurements"]["count"] == 2
    with pytest.raises(ValueError, match="no measured points"):
        store.import_text(tmp_path, "measurements", "a,b\n1,2\n")
    assert store.remove(tmp_path, "measurements") and store.points(tmp_path) == []


def test_panel_builds_from_readings_alone_then_with_open_data(tmp_path):
    from tests.test_rfmap_store import _panel, overpass

    rng = np.random.default_rng(3)
    pts = [
        pt(46.51 + rng.uniform(-0.04, 0.04), 7.0 + rng.uniform(-0.05, 0.05), -80 + rng.normal(0, 2))
        for _ in range(10)
    ]
    pts += [pt(46.51, 7.0, -60.0), {**pt(46.51, 7.0, -50.0), "freq": 435e6}]
    rc, out = _panel(tmp_path, "rfmap-point", json.dumps(pts))
    assert rc == 0 and out["total"] == 12
    rc, m = _panel(
        tmp_path, "rfmap", "--lat", "46.51", "--lon", "7.0", "--radius", "10k", "--cells", "21"
    )
    assert m["source"] == "measured" and "measured points only" in m["note"] and m["needs_data"]
    assert len(m["measured"]["points"]) == 11 and m["measured"]["other_band"] == 1
    assert m["layers"]["measured_db"][10][10] > 5
    store.import_text(tmp_path, "overpass", json.dumps(overpass()))
    rc, m2 = _panel(
        tmp_path, "rfmap", "--lat", "46.51", "--lon", "7.0", "--radius", "10k", "--cells", "21"
    )
    assert m2["source"] == "store" and m2["measured"]["used"] == 11
    assert len(cli.load_scene(tmp_path).areas) == 3
    rc, csv = _panel(tmp_path, "rfmap-points")
    assert csv["csv"].startswith("time,lat,lon,freq_mhz,floor_db") and csv["csv"].count("\n") == 13
    rc, e = _panel(tmp_path, "rfmap-point", json.dumps({"lat": 1}))
    assert rc != 0 and "needs" in e["error"]

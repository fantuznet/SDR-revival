"""Antenna survey: coverage per antenna from positioned decodes (coverage.py)
and the on-demand survey that collects them (survey.py)."""

import dataclasses
import io
import json
import math
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.commands import Settings
from sdrbox.invent import PanelError
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import coverage, survey

HOME = (47.37, 8.54)


# ---------------------------------------------------------------- geometry


def test_destination_and_bearing_round_trip():
    for brg in (0, 45, 133, 270, 359):
        lat, lon = coverage.destination(*HOME, brg, 120.0)
        assert abs(coverage.distance_km(*HOME, lat, lon) - 120.0) < 0.05
        assert abs(coverage.angle_diff(coverage.bearing_deg(*HOME, lat, lon), brg)) < 0.1


def test_radio_horizon_reference_values():
    # 4/3 earth: 4.12 km * sqrt(h in m) per end.
    assert coverage.horizon_km(10, 0) == pytest.approx(4.12 * math.sqrt(10), rel=0.01)
    assert coverage.horizon_km(10, 10_000) == pytest.approx(4.12 * (math.sqrt(10) + 100), rel=0.01)
    # Over a skyline at the smooth-earth dip the reach is the smooth-earth horizon.
    agl, target = 10.0, 10_000.0
    dip = -math.degrees(math.sqrt(2 * agl / coverage.KR_M))
    assert coverage.reach_km(dip, target - agl) == pytest.approx(
        coverage.horizon_km(agl, target), rel=1e-3
    )
    # A hill 1° up shortens it a lot; a target below a raised skyline is never seen.
    assert coverage.reach_km(1.0, target - agl) < 0.75 * coverage.horizon_km(agl, target)
    assert coverage.reach_km(1.0, -50) == 0.0


def test_compass_and_sector():
    assert (
        coverage.compass(0) == "N"
        and coverage.compass(134) == "SE"
        and coverage.compass(359) == "N"
    )
    assert coverage.sector_of(359.9) == 35 and coverage.sector_of(0) == 0


# ---------------------------------------------------------------- answers


def test_antenna_answers_checked_and_completed():
    a = coverage.antenna({"type": "yagi", "heading": 370 - 10, "height_m": "8"})
    assert a["pattern"] == "directional" and a["beamwidth"] == 50 and a["heading"] == 0
    o = coverage.antenna({"type": "collinear", "heading": 90})
    assert o["heading"] is None and o["beamwidth"] is None and o["height_m"] == 5.0
    with pytest.raises(ValueError, match="heading"):
        coverage.antenna({"type": "lpda"})
    with pytest.raises(ValueError, match="antenna type"):
        coverage.antenna({"type": "slinky"})
    with pytest.raises(ValueError, match="height_m"):
        coverage.antenna({"type": "whip", "height_m": -3})
    assert coverage.antenna(None)["type"] == "other-omni"


def test_setup_answers_checked():
    devs = ["rtl-v3", "airspy"]
    ok = survey.parse_setup({"receivers": [{"device": "rtl-v3", "job": "adsb"}]}, devs)
    assert ok["duration_s"] == 900 and ok["compare"] == "auto" and ok["noise"]
    bad = [
        ({"receivers": []}, "at least one"),
        ({"receivers": [{"device": "nope"}]}, "unknown radio"),
        ({"receivers": [{"device": "airspy", "job": "tx"}]}, "job must be"),
        ({"receivers": [{"device": "airspy"}, {"device": "airspy"}]}, "twice"),
        ({"receivers": [{"device": "airspy"}], "duration_s": 3}, "listen between"),
        ({"receivers": [{"device": "airspy"}], "noise_bands": "abc"}, "not a frequency range"),
        ({"receivers": [{"device": "airspy"}], "noise_presets": ["2m", "5g"]}, "unknown band '5g'"),
        ({"receivers": [{"device": "airspy", "antenna": {"type": "yagi"}}]}, "heading"),
        ({"receivers": [{"device": "airspy"}], "compare": "../etc"}, "compare"),
        ({"receivers": [{"device": "airspy"}], "compare": "20261226-120000\n"}, "compare"),
    ]
    for raw, msg in bad:
        with pytest.raises(survey.SurveyError, match=msg):
            survey.parse_setup(raw, devs)
    assert survey.parse_bands("144M:146M, 430M:440M") == [(144e6, 146e6), (430e6, 440e6)]


# ---------------------------------------------------------------- observations


def _item(station, kind, data, ident="x", t=0.0):
    return {"station": station, "kind": kind, "ident": ident, "time": t, "data": data}


def test_positions_from_stored_decodes():
    items = [
        _item(
            "adsb",
            "adsb",
            {"hex": "4b1", "lat": 47.9, "lon": 8.5, "alt_baro": 35000, "rssi": -20.5},
        ),
        _item("adsb", "adsb", {"hex": "4b2", "lat": 47.4, "lon": 8.5, "alt_baro": "ground"}),
        _item("adsb", "adsb", {"hex": "4b3"}),  # no position yet
        _item("ships", "ais", {"mmsi": 1, "lat": 91, "lon": 181}),  # AIS "not available"
        _item("ships", "ais", {"mmsi": 2, "lat": 47.2, "lon": 8.3}),
        _item(
            "aprs", "aprs", {"src": "HB9X", "lat": 47.0, "lon": 8.0, "path": ["HB9Y*", "WIDE2-1"]}
        ),
        _item("aprs", "aprs", {"src": "HB9Z", "lat": 47.1, "lon": 8.1, "path": ["WIDE1-1"]}),
        _item("ism", "ism", {"lat": 47.0, "lon": 8.0}),  # not a survey kind
    ]
    obs = coverage.observations(items)
    assert [o["kind"] for o in obs] == ["adsb", "adsb", "ais", "aprs", "aprs"]
    assert obs[0]["alt_m"] == pytest.approx(35000 * 0.3048) and obs[0]["rssi"] == -20.5
    assert obs[1]["alt_m"] == 0.0
    assert [o["direct"] for o in obs[3:]] == [False, True]


def _ring(station, kind, ranges, alt_ft=35000, per=5, skip=()):
    """Targets at range r(bearing) in every 10° sector except those in skip."""
    out = []
    for sec in range(36):
        if sec in skip:
            continue
        for k in range(per):
            brg = sec * 10 + 1 + k * 1.7
            lat, lon = coverage.destination(*HOME, brg, ranges(brg) * (0.6 + 0.1 * k))
            data = {"lat": lat, "lon": lon, "alt_baro": alt_ft}
            out.append(_item(station, kind, data, ident=f"{sec}-{k}"))
    return coverage.observations(out)


def test_omni_antenna_with_a_blocked_sector_and_a_silent_one():
    ant = coverage.antenna({"type": "collinear", "height_m": 4})

    def ranges(b):
        return 60.0 if 120 <= b < 170 else 300.0

    obs = _ring("adsb", "adsb", ranges, skip=(30, 31))  # nothing heard 300-320°
    r = coverage.analyse_receiver("rtl-v3", obs, HOME, ant, ground_m=410)
    st = [s["status"] for s in r["sectors"]]
    assert st[12:17] == ["weak"] * 5 and st[30:32] == ["silent"] * 2 and st[0] == "good"
    labels = [g["label"] for g in r["gaps"]]
    assert labels == ["120-170°", "300-320°"]
    assert r["gaps"][0]["toward"] == "SE"
    text = " ".join(r["advice"])
    assert "120-170° (SE): much shorter" in text and "300-320° (NW): nothing heard" in text
    assert "building" in text
    assert r["verdict"] == "fair"
    # Every sector knows how far the horizon is for aircraft at 35000 ft.
    s0 = r["sectors"][0]
    assert s0["expected_km"] == pytest.approx(coverage.horizon_km(4, 35000 * 0.3048 - 410), abs=0.2)
    assert 0 < s0["horizon_pct"] < 100
    assert r["area_km2"] > 0 and r["targets"] == 34 * 5


def test_directional_antenna_pointing_elsewhere():
    ant = coverage.antenna({"type": "yagi", "heading": 90, "height_m": 10})

    def ranges(b):
        off = abs(coverage.angle_diff(b, 130))  # really points 130°
        return 20 + 280 * max(0.0, math.cos(math.radians(min(off, 90)))) ** 4

    r = coverage.analyse_receiver("airspy", _ring("ab", "adsb", ranges), HOME, ant)
    assert abs(coverage.angle_diff(r["pattern"]["heading_deg"], 130)) <= 10
    assert r["pattern"]["offset_deg"] > 25 and r["pattern"]["front_back"] > 3
    assert any("right (clockwise) of the 90°" in t for t in r["advice"])
    # Behind the beam short range is expected: not reported as a gap.
    assert all(abs(coverage.angle_diff(g["from_deg"], 90)) <= 60 for g in r["gaps"])


def test_ships_only_over_water_are_not_a_blocked_antenna():
    ant = coverage.antenna({"type": "discone", "height_m": 12})

    def ranges(b):
        return 25.0

    obs = _ring("ships", "ais", ranges, skip=[s for s in range(36) if not 22 <= s <= 30])
    r = coverage.analyse_receiver("airspy", obs, HOME, ant)
    assert {s["status"] for s in r["sectors"]} <= {"good", "none"}
    assert not r["gaps"]
    text = " ".join(r["advice"])
    assert "directional" not in text and "For AIS, height is range" in text


def test_an_older_mic_e_packet_is_read_again():
    """Stored before sdrbox knew how Dire Wolf prints control characters: 132 degrees, not 9."""
    frame = {"src": "HB9XAA", "dst": "T5PPV0", "path": ["WIDE1-1"], "lat": 45.01, "lon": 132.55}
    frame["info"] = "`<0x7f>\\+l;D>/<0x0a>"
    pos = coverage.position("aprs", frame)
    assert (pos["lat"], round(pos["lon"], 3), pos["direct"]) == (45.01, 9.069, True)


def test_digipeated_aprs_left_out():
    items = [
        _item("aprs", "aprs", {"lat": 46.0, "lon": 7.0, "path": ["HB9W*"]}),
        _item("aprs", "aprs", {"lat": 47.4, "lon": 8.6, "path": []}),
    ]
    r = coverage.analyse_receiver(
        "rtl-3", coverage.observations(items), HOME, coverage.antenna(None)
    )
    assert r["decodes"] == 1 and r["relayed_skipped"] == 1
    assert any("digipeater" in t for t in r["advice"])
    assert all(s["expected_km"] is None for s in r["sectors"])


def test_nothing_heard_says_what_to_check():
    r = coverage.analyse_receiver("x", [], HOME, coverage.antenna(None))
    assert r["verdict"] == "no data" and "Nothing with a position" in r["advice"][0]


def test_repeated_reports_from_one_target_do_not_establish_coverage():
    one = _ring("adsb", "adsb", lambda b: 120, per=1)[0]
    r = coverage.analyse_receiver("rtl", [one] * 30, HOME, coverage.antenna(None))
    assert (r["decodes"], r["targets"]) == (30, 1)
    assert r["sectors"][0]["status"] == "few"
    assert r["verdict"] == "no data" and r["median_km"] is None
    assert r["pattern"] is None
    assert "distinct targets" in r["advice"][0]


def test_terrain_skyline_names_the_hills():
    ant = coverage.antenna({"type": "collinear", "height_m": 5})

    def ranges(b):
        return 40.0 if 180 <= b < 220 else 280.0

    sky = [2.0 if 18 <= i < 22 else -0.1 for i in range(36)]
    r = coverage.analyse_receiver(
        "rtl-v3", _ring("a", "adsb", ranges), HOME, ant, ground_m=400, skyline=sky
    )
    assert r["sectors"][19]["skyline_deg"] == 2.0
    assert r["sectors"][19]["expected_km"] < r["sectors"][0]["expected_km"]
    assert any("terrain rises to 2.0°" in t for t in r["advice"])


# ---------------------------------------------------------------- composite


def test_two_antennas_cover_more_than_either():
    a = coverage.antenna({"type": "collinear"})
    north = _ring("adsb", "adsb", lambda b: 250.0 if b < 90 or b >= 270 else 50.0)
    south = _ring("adsb2", "adsb", lambda b: 250.0 if 90 <= b < 270 else 50.0)
    res = coverage.analyse(
        north + south, HOME, {"rtl-v3": a, "airspy": a}, {"adsb": "rtl-v3", "adsb2": "airspy"}
    )
    comp = res["composite"]
    assert comp["wins"] == {"rtl-v3": 18, "airspy": 18}
    assert comp["area_km2"] > 1.5 * max(r["area_km2"] for r in res["receivers"])
    assert "Together the radios cover" in comp["advice"][0]
    assert any("airspy reaches furthest toward 90-270°" in t for t in comp["advice"])
    layer = coverage.layer({**res, "id": "20261216-120000", "name": "t", "finished": 1.0})
    assert (
        len(layer["receivers"][0]["ranges_km"]) == 36
        and layer["composite"]["polygon"][0] == layer["composite"]["polygon"][-1]
    )
    assert set(layer["status_colours"]) >= {s["status"] for s in layer["composite"]["sectors"]}
    json.dumps(layer, allow_nan=False)


def test_compare_with_an_earlier_survey():
    a, b = (
        coverage.antenna({"type": "collinear", "height_m": 3}),
        coverage.antenna({"type": "collinear", "height_m": 9}),
    )
    before = coverage.analyse(
        _ring("adsb", "adsb", lambda x: 80.0), HOME, {"rtl-v3": a}, {"adsb": "rtl-v3"}
    )
    now = coverage.analyse(
        _ring("adsb", "adsb", lambda x: 200.0), HOME, {"rtl-v3": b}, {"adsb": "rtl-v3"}
    )
    c = coverage.compare(now, {**before, "id": "old"})
    row = c["receivers"][0]
    assert c["with"] == "old" and row["change_pct"] > 400 and row["sectors_better"] == 36
    assert row["antenna_changed"] == ["height_m"]


def test_noise_advice_warns_about_clipping_but_compares_only_clean_radios():
    sample = {"band": [144e6, 146e6], "gain": 30, "driver": "rtlsdr", "clip_pct": 0}
    tips = coverage.noise_advice(
        {
            "overloaded": [{**sample, "floor_db": -40, "clip_pct": 0.01}],
            "rtl-v3": [{**sample, "floor_db": -60, "clip_pct": 0.009}],
            "rtl-3": [{**sample, "floor_db": -72}],
            "airspy": [{"error": "radio busy"}],
        }
    )
    assert any("clip" in t and "overloaded" in t for t in tips)
    comparisons = [t for t in tips if "more noise" in t]
    assert len(comparisons) == 1
    assert "rtl-v3" in comparisons[0] and "12 dB more noise than rtl-3" in comparisons[0]


def test_demo_traffic_shows_the_made_up_faults():
    rx = {
        "rtl-v3": coverage.antenna({"type": "collinear", "height_m": 6}),
        "airspy": coverage.antenna({"type": "yagi", "heading": 90, "height_m": 6}),
    }
    obs = coverage.demo_observations(HOME, rx, {"rtl-v3": "adsb", "airspy": "adsb"}, 0.0, 900)
    res = coverage.analyse(obs, HOME, rx, {"adsb@rtl-v3": "rtl-v3", "adsb@airspy": "airspy"})
    omni, yagi = res["receivers"]
    assert any(110 <= g["from_deg"] <= 130 for g in omni["gaps"])
    assert 15 <= yagi["pattern"]["offset_deg"] <= 35


# ---------------------------------------------------------------- the survey run


class FakeRunner:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        bands = argv[argv.index("--bands") + 1].split(",")
        rows = [
            json.dumps(
                {
                    "event": "noisemap",
                    "band": [float(x) for x in b.split(":")],
                    "gain": 30.0,
                    "floor_db": -70.0,
                    "peak_db": -40.0,
                    "signals": 2,
                    "clip_pct": 0.0,
                    "top_dbfs": -10.0,
                }
            )
            for b in bands
        ]
        return 0, "\n".join(rows) + "\n"


@pytest.fixture
def box(example_config_path, tmp_path):
    def make(demo=True, panel=None):
        conf = cfg.load(example_config_path)
        m = Manager(
            conf,
            SimulatedBackend(DEMO_DEVICES),
            Settings(demo=demo, data_dir=tmp_path / "data", location=HOME),
            supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
        )
        m.message_store = Store(tmp_path / "messages.db")
        made.append(m)
        runner = FakeRunner()
        eng = survey.Survey(m, survey.Folder(tmp_path / "survey"), runner=runner, panel=panel)
        eng.fake_runner = runner
        return m, eng

    made = []
    yield make
    for m in made:
        m.shutdown()


def _wait(eng, state="done", timeout=20.0):
    eng.join(timeout)
    assert eng.run["state"] == state, eng.run["notes"]


def test_demo_survey_starts_listens_and_analyses(box):
    m, eng = box()
    run = eng.start(
        {
            "name": "roof",
            "duration_s": 600,
            "noise_bands": "144M:146M",
            "receivers": [
                {
                    "device": "airspy",
                    "job": "adsb",
                    "antenna": {"type": "collinear", "height_m": 8},
                },
                {"device": "hackrf", "job": "ais", "antenna": {"type": "discone", "height_m": 8}},
                {"device": "rtl-3", "job": "noise"},
            ],
        }
    )
    assert run["state"] == "listening" and set(run["started_here"]) == {"adsb@airspy", "ais@hackrf"}
    assert m.supervisor.jobs()["adsb@airspy"].state in ("starting", "running", "restarting")
    cur = eng.current()
    assert cur["preview"]["receivers"][0]["device"] == "airspy"
    with pytest.raises(survey.SurveyError, match="already running"):
        eng.start({"receivers": [{"device": "rtl-v3"}]})
    eng.finish()
    _wait(eng)
    run = eng.run
    res = run["result"]
    assert [r["device"] for r in res["receivers"]] == ["airspy", "hackrf"]
    assert res["receivers"][0]["decodes"] > 50 and res["composite"]["area_km2"] > 0
    # Noise: the noise-only radio at once, the others after they were stopped.
    swept = [c[c.index("noisemap") + 1] for c in eng.fake_runner.calls]
    assert swept == ["simulate"] * 3
    assert run["noise"]["rtl-3"][0]["band"] == [144e6, 146e6]
    assert len(run["noise"]["airspy"]) == 2  # 1090 MHz and the extra band
    # What the survey started is stopped again.
    assert all(m.supervisor.jobs()[n].state == "stopped" for n in run["started_here"])
    assert "adsb@airspy" not in m.quick
    # Saved, listed, remembered.
    assert eng.folder.load(run["id"])["state"] == "done"
    assert eng.folder.last_setup()["name"] == "roof"
    assert survey.summary(run)["verdicts"]["airspy"] in ("good", "fair", "poor")


def test_second_survey_compares_with_the_first(box):
    _m, eng = box()
    one = {"duration_s": 600, "receivers": [{"device": "airspy", "job": "adsb"}], "noise": False}
    eng.start(one)
    eng.finish()
    _wait(eng)
    first = eng.run["id"]
    eng.start(
        {**one, "receivers": [{"device": "airspy", "job": "adsb", "antenna": {"height_m": 12}}]}
    )
    eng.finish()
    _wait(eng)
    comp = eng.run["result"]["compare"]
    assert comp["with"] == first and comp["receivers"][0]["antenna_changed"] == ["height_m"]


def test_manual_path_follows_the_survey_without_becoming_a_setting(box):
    _m, eng = box()
    first = {
        "input": "SMA A",
        "feed": "roof",
        "filter": "wide",
        "gain_db": "0",
        "calibration": "ref-3",
    }
    for filt in ("wide", "1090 MHz"):
        path = first | {"filter": filt}
        rx = {"device": "airspy", "job": "adsb", "antenna": {"receive_path": path}}
        eng.start({"receivers": [rx]})
        eng.finish()
        _wait(eng)
        saved = eng.folder.load(eng.run["id"])
        expected = path | {"gain_db": 0.0}
        assert eng.folder.last_setup()["receivers"][0]["antenna"]["receive_path"] == expected
        assert saved["result"]["receive_paths"] == {"airspy": expected}
        assert saved["result"]["receivers"][0]["antenna"]["receive_path"] == expected
        assert "ref-3" not in json.dumps(coverage.layer(saved["result"]))
    assert len(eng.fake_runner.calls) == 2 and eng.fake_runner.calls[0] == eng.fake_runner.calls[1]
    assert "ref-3" not in eng.fake_runner.calls[0]
    [diff] = saved["result"]["compare"]["receivers"]
    assert diff["path_changed"] == ["filter"] and diff["antenna_changed"] == []
    out = io.StringIO()
    survey._print(saved["result"], out)
    assert "filter=1090 MHz" in out.getvalue() and "receive path changed: filter" in out.getvalue()


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"input": "a" * 65},
        {"feed": "bad\nname"},
        {"filter": {}},
        {"bias_tee": True},
        {"gain_db": True},
        {"gain_db": "0" * 65},
        {"gain_db": "inf"},
        {"gain_db": -121},
        {"gain_db": 121},
    ],
)
def test_bad_receive_path_never_starts_a_job(box, bad):
    _m, eng = box()
    rx = {"device": "airspy", "job": "adsb", "antenna": {"receive_path": bad}}
    with pytest.raises(survey.SurveyError, match="receive"):
        eng.start({"receivers": [rx]})
    assert not eng.fake_runner.calls and not eng.folder.all()


def test_receive_path_limits_and_missing_fields():
    names = [f"d{i}" for i in range(coverage.MAX_PATHS + 1)]
    rows = [{"device": d, "antenna": {"receive_path": {"feed": "a" * 64}}} for d in names]
    assert survey.parse_setup({"receivers": rows[:-1]}, names)["receivers"]
    with pytest.raises(survey.SurveyError, match="receive paths"):
        survey.parse_setup({"receivers": rows}, names)
    assert coverage.antenna({"receive_path": {"input": "  "}}) == coverage.antenna({})
    noise = {"a": [{"band": [1, 2], "floor_db": -60}], "b": [{"band": [1, 2], "floor_db": -82}]}
    assert coverage.noise_advice(noise)
    assert not coverage.noise_advice(noise, {"a": {"gain_db": 0}})


def test_survey_keeps_initial_location_and_elapsed_time(box):
    m, eng = box()
    eng.clock = lambda: 1_800_000_000.0
    run = eng.start({"receivers": [{"device": "airspy", "job": "adsb"}], "noise": False})
    eng.clock = lambda: run["started"] + 25
    m.settings = dataclasses.replace(m.settings, location=(46.0, 7.0))
    origin = {"lat": HOME[0], "lon": HOME[1]}
    assert eng.current()["preview"]["home"] == origin
    eng.finish()
    _wait(eng)
    saved = eng.folder.load(run["id"])
    assert saved["result"]["home"] == origin
    assert survey.summary(saved)["listened_s"] == 25
    assert saved["result"]["receivers"][0]["decodes"] > 50


def test_comparison_skips_other_sites_modes_and_traffic(box):
    m, eng = box()

    def measure(job, compare="auto"):
        run = eng.start(
            {"receivers": [{"device": "airspy", "job": job}], "noise": False, "compare": compare}
        )
        eng.finish()
        _wait(eng)
        return run

    first = measure("adsb")
    assert measure("ais")["result"]["compare"] is None
    assert measure("adsb")["result"]["compare"]["with"] == first["id"]
    m.settings = dataclasses.replace(m.settings, location=(46.0, 7.0))
    moved = measure("adsb", first["id"])
    assert moved["result"]["compare"] is None
    assert any("same site" in note for note in moved["notes"])
    moved["demo"] = False
    eng.folder.save(moved)
    assert measure("adsb")["result"]["compare"] is None


def test_noise_only_run_does_not_hide_last_map_at_this_site(box):
    m, eng = box()
    coverage_run = eng.start({"receivers": [{"device": "airspy", "job": "adsb"}], "noise": False})
    eng.finish()
    _wait(eng)
    eng.start({"receivers": [{"device": "airspy", "job": "noise"}]})
    eng.finish()
    _wait(eng)
    assert eng.latest_coverage()["id"] == coverage_run["id"]
    m.settings = dataclasses.replace(m.settings, location=(46.0, 7.0))
    assert eng.latest_coverage() is None
    m.settings = dataclasses.replace(m.settings, demo=False, location=HOME)
    assert eng.latest_coverage() is None


def test_done_is_not_advertised_until_result_is_saved(box, monkeypatch):
    _, eng = box()
    save = eng.folder.save
    seen = []

    def observe(run):
        if run["state"] == "done":
            seen.append(eng.current()["state"])
        save(run)

    monkeypatch.setattr(eng.folder, "save", observe)
    run = eng.start({"receivers": [{"device": "airspy", "job": "adsb"}], "noise": False})
    eng.finish()
    _wait(eng)
    assert seen == ["analysing", "done"]  # the second time its bands are added
    assert eng.folder.load(run["id"])["result"]["id"] == run["id"]


@pytest.mark.parametrize("failure", ["listening", "analysing", "done"])
def test_storage_error_stops_survey_jobs_and_allows_retry(box, monkeypatch, failure):
    m, eng = box()
    save = eng.folder.save

    def fail(run):
        if run["state"] == failure:
            raise OSError("disk full")
        save(run)

    monkeypatch.setattr(eng.folder, "save", fail)
    setup = {"receivers": [{"device": "airspy", "job": "adsb"}], "noise": False}
    if failure == "listening":
        with pytest.raises(survey.SurveyError, match="storage"):
            eng.start(setup)
        assert eng.current() is None
    else:
        eng.start(setup)
        eng.finish()
        _wait(eng, "failed")
    assert "adsb@airspy" not in m.quick
    assert m.supervisor.jobs()["adsb@airspy"].state == "stopped"
    monkeypatch.setattr(eng.folder, "save", save)
    eng.start(setup)
    eng.finish()
    _wait(eng)


def test_survey_explains_materialized_message_limit(box, monkeypatch):
    m, eng = box(demo=False)
    monkeypatch.setattr("sdrbox.store.MAX_MATERIALIZED", 2)
    now = time.time()
    for i in range(4):
        m.message_store.add("adsb", {"hex": str(i), "lat": 47.0, "lon": 8.0}, now - i - 1, "readsb")
    run = {"started": now - 10, "demo": False, "notes": []}
    assert len(eng.observations(run, now, live=True)) == 2 and not run["notes"]
    assert len(eng.observations(run, now)) == 2
    assert "latest 2 of 4" in run["notes"][0]


def test_busy_radio_left_alone_unless_taken_over(box):
    m, eng = box()
    m.start_station("adsb")  # rtl-v3 decodes ADS-B already
    m.start_station("aprs")  # rtl-3 decodes APRS
    run = eng.start(
        {
            "duration_s": 600,
            "noise": False,
            "receivers": [
                {"device": "rtl-v3", "job": "adsb"},  # uses the running station
                {"device": "rtl-3", "job": "ais"},  # busy: left alone
            ],
        }
    )
    assert run["stations"] == {"adsb": "rtl-v3"} and not run["started_here"]
    assert any("rtl-3: left alone, it is busy with aprs" in n for n in run["notes"])
    eng.abandon()
    _wait(eng, "abandoned")
    assert eng.run["result"] is None
    run = eng.start(
        {
            "duration_s": 600,
            "noise": False,
            "receivers": [{"device": "rtl-3", "job": "ais", "take_over": True}],
        }
    )
    assert run["started_here"] == ["ais@rtl-3"] and run["replaced"] == ["aprs"]
    eng.finish()
    _wait(eng)
    # The station it took the radio from runs again.
    assert m.supervisor.jobs()["aprs"].state in ("starting", "running", "restarting")


def test_real_survey_reads_the_store_and_terrain(box):
    calls = []

    def panel(argv, timeout):
        calls.append(argv)
        return {"ground_m": 410.0, "step_deg": 10, "skylines": {"6": [0.2] * 36}}

    m, eng = box(demo=False, panel=panel)
    now = time.time()
    run = {
        "id": "20261216-120000",
        "name": "store",
        "state": "analysing",
        "demo": False,
        "setup": survey.parse_setup(
            {
                "receivers": [{"device": "rtl-v3", "job": "running", "antenna": {"height_m": 6}}],
                "noise": False,
            },
            list(m.resolved),
        ),
        "started": now - 600,
        "ends": now,
        "stations": {},
        "started_here": [],
        "replaced": [],
        "noise": {},
        "notes": [],
    }
    for i, brg in enumerate(range(0, 360, 3)):
        lat, lon = coverage.destination(*HOME, brg, 150)
        m.message_store.add(
            "adsb", {"hex": f"a{i}", "lat": lat, "lon": lon, "alt_baro": 30000}, now - 100, "readsb"
        )
    m.message_store.add(
        "aprs", {"src": "X", "lat": 47.4, "lon": 8.6, "path": []}, now - 50, "direwolf"
    )
    res = eng.analyse(run)
    r = res["receivers"][0]
    assert r["decodes"] == 120 and r["kinds"] == {
        "adsb": 120
    }  # aprs ran on rtl-3, not in the survey
    assert res["terrain"] and r["sectors"][0]["skyline_deg"] == 0.2 and res["ground_m"] == 410.0
    assert res["terrain_status"] == "unverified"  # Older panel without coverage metadata.
    assert calls[0][:1] == ["horizon"] and "--agl" in calls[0]


def test_terrain_missing_is_a_note(box):
    def panel(argv, timeout):
        raise PanelError("No terrain tiles for this place: run `sdrdsp prop dem-fetch`")

    _m, eng = box(demo=False, panel=panel)
    run = {
        "setup": {"terrain": True, "receivers": [{"antenna": {"height_m": 5}}]},
        "demo": False,
        "notes": [],
    }
    ground, sky = eng._terrain(run, HOME)
    assert ground == 410 and sky is None and "dem-fetch" in run["notes"][0]


@pytest.mark.parametrize("available", [0, 2])
def test_terrain_coverage_is_explicit_when_a_neighbouring_tile_is_missing(box, available):
    def panel(argv, timeout):
        return {
            "ground_m": 340,
            "skylines": {"5": [0.8] * 36},
            "available_tiles": available,
            "missing_tiles": 1,
        }

    _, eng = box(demo=False, panel=panel)
    run = {
        "setup": {"terrain": True, "receivers": [{"antenna": {"height_m": 5}}]},
        "demo": False,
        "notes": [],
    }
    ground, sky = eng._terrain(run, HOME)
    assert run["terrain_status"] == ("partial" if available else "unavailable")
    assert "50 km" in run["notes"][0]
    assert ground == (340 if available else 410)
    assert sky is None


@pytest.mark.parametrize(
    ("changes", "status", "expected_ground"),
    [
        ({}, "available", 0),
        ({"has_voids": True}, "partial", 0),
        ({"ground_m": float("nan")}, "unavailable", 410),
        ({"skylines": {"5": [0.5] * 35}}, "partial", 0),
        ({"skylines": {"5": [0.5] * 35 + [None]}}, "partial", 0),
    ],
)
def test_survey_skips_incomplete_skylines_and_handles_small_coordinates(
    box, changes, status, expected_ground
):
    def panel(argv, timeout):
        # Negative scientific notation can look like an option to argparse.
        assert argv[argv.index("--lat") + 1] == "-0.000001000"
        assert argv[argv.index("--lon") + 1] == "-0.000002000"
        return {
            "ground_m": 0,
            "skylines": {"5": [0.5] * 36},
            "available_tiles": 4,
            "missing_tiles": 0,
            "has_voids": False,
            **changes,
        }

    _, eng = box(demo=False, panel=panel)
    run = {
        "setup": {"terrain": True, "receivers": [{"antenna": {"height_m": 5}}]},
        "demo": False,
        "notes": [],
    }
    ground, sky = eng._terrain(run, (-1e-6, -2e-6))
    assert ground == expected_ground and run["terrain_status"] == status
    assert sky == ({5: [0.5] * 36} if status == "available" else None)
    if status == "partial":
        assert "without skyline corrections" in run["notes"][0]


def test_no_position_or_store_refused(box):
    m, eng = box(demo=False)
    m.settings = dataclasses.replace(m.settings, location=None)
    with pytest.raises(survey.SurveyError, match="no position"):
        eng.start({"receivers": [{"device": "rtl-v3"}]})
    m.settings = dataclasses.replace(m.settings, location=HOME)
    m.message_store = None
    with pytest.raises(survey.SurveyError, match="store is off"):
        eng.start({"receivers": [{"device": "rtl-v3"}]})


def test_restart_during_a_survey_analyses_what_was_heard(box):
    _m, eng = box()
    eng.start(
        {"duration_s": 600, "noise": False, "receivers": [{"device": "airspy", "job": "adsb"}]}
    )
    run = dict(eng.run, state="listening")
    eng.abandon()
    eng.join(10)
    eng.folder.save(run)  # as if sdrbox died while listening
    _m2, eng2 = box()
    eng2.folder = eng.folder
    eng2.recover()
    again = eng.folder.load(run["id"])
    assert again["state"] == "done" and any("restarted" in n for n in again["notes"])


# ---------------------------------------------------------------- API and CLI


def test_api_round_trip(box, tmp_path):
    m, _ = box()
    args = SimpleNamespace(survey_dir=str(tmp_path / "api"))
    ext = survey.make_extension(args, m.config, m)
    ext.engine.runner = FakeRunner()
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    ov = c.get("/api/survey").json()
    assert ov["demo"] and {r["device"] for r in ov["radios"]} >= {"airspy", "rtl-v3"}
    airspy = next(r for r in ov["radios"] if r["device"] == "airspy")
    assert airspy["can"]["adsb"]["ok"] in (True, False) and "yagi" in ov["antenna_types"]
    assert c.get("/api/survey/layer").status_code == 204
    assert c.post("/api/survey/start", json={"receivers": [{"device": "nope"}]}).status_code == 422
    r = c.post(
        "/api/survey/start",
        json={
            "duration_s": 600,
            "noise": False,
            "receivers": [{"device": "airspy", "job": "adsb"}],
        },
    )
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert ext.status()["state"] == "listening"
    assert c.get("/api/survey").json()["current"]["preview"]["receivers"]
    assert c.delete(f"/api/survey/{sid}").status_code == 409
    assert c.post("/api/survey/finish").status_code == 200
    ext.engine.join(20)
    assert c.post("/api/survey/finish").status_code == 409
    layer = c.get("/api/survey/layer").json()
    assert layer["id"] == sid and layer["receivers"][0]["device"] == "airspy"
    assert c.get(f"/api/survey/layer?id={sid}").status_code == 200
    assert c.get(f"/api/survey/{sid}").json()["result"]["receivers"]
    assert c.get("/api/survey/../../etc").status_code == 404
    assert c.delete(f"/api/survey/{sid}").json() == {"deleted": sid}
    assert c.get(f"/api/survey/{sid}").status_code == 404


def test_cli_list_show_analyse(box, tmp_path, example_config_path):
    m, eng = box()
    eng.start(
        {
            "name": "cli",
            "duration_s": 600,
            "noise": False,
            "receivers": [{"device": "airspy", "job": "adsb"}],
        }
    )
    eng.finish()
    _wait(eng)
    out = io.StringIO()
    base = {
        "survey_dir": str(eng.folder.path),
        "json": False,
        "hours": 24.0,
        "config": str(example_config_path),
    }
    assert survey.cmd_survey(SimpleNamespace(action="list", id=None, db=None, **base), out) == 0
    assert "cli" in out.getvalue()
    out = io.StringIO()
    assert (
        survey.cmd_survey(SimpleNamespace(action="show", id=eng.run["id"], db=None, **base), out)
        == 0
    )
    assert "All radios together" in out.getvalue()
    # analyse: straight from the message store, no wizard.
    now = time.time()
    for i, brg in enumerate(range(0, 360, 5)):
        lat, lon = coverage.destination(47.37, 8.54, brg, 100)
        m.message_store.add(
            "adsb", {"hex": f"b{i}", "lat": lat, "lon": lon, "alt_baro": 30000}, now - 60, "readsb"
        )
    out = io.StringIO()
    db = str(tmp_path / "messages.db")
    assert survey.cmd_survey(SimpleNamespace(action="analyse", id=None, db=db, **base), out) == 0
    assert out.getvalue().startswith("rtl-v3: ") and "72 decodes" in out.getvalue()


# ---------------------------------------------------------------- bands


@pytest.mark.parametrize(
    "text, want",
    [
        ("144:146", [(144, 146)]),  # plain numbers are MHz (they were read as Hz)
        ("144-146", [(144, 146)]),
        ("144 - 146 MHz", [(144, 146)]),
        ("144M:146M,430M:440M", [(144, 146), (430, 440)]),
        ("430m..440m", [(430, 440)]),
        ("137 to 138; 1090", [(137, 138), (1089.9, 1090.1)]),
        ("433920k:434790k", [(433.92, 434.79)]),
        ("2m, GPS", [(144, 146), (1573.42, 1577.42)]),
        ("174:240", [(174, 240)]),  # DAB band III: 66 MHz is fine
    ],
)
def test_extra_bands_as_people_type_them(text, want):
    got = [(round(a / 1e6, 2), round(b / 1e6, 2)) for a, b in survey.parse_bands(text)]
    assert got == want


@pytest.mark.parametrize(
    "text, msg",
    [
        ("146:144", "above the start"),
        ("100:300", "200 MHz wide"),
        ("5990:6010", "outside 9 kHz to 6 GHz"),
        ("two metres", "not a frequency range"),
    ],
)
def test_extra_band_mistakes_say_what_is_wrong(text, msg):
    with pytest.raises(survey.SurveyError, match=msg):
        survey.parse_bands(text)


def test_noise_presets_only_where_the_radio_reaches(box):
    _m, eng = box()
    eng.start(
        {
            "duration_s": 600,
            "noise_presets": ["2m", "wifi24", "wx137"],
            "receivers": [{"device": "rtl-3", "job": "noise"}],
        }
    )
    eng.finish()
    _wait(eng)
    rows = eng.run["noise"]["rtl-3"]
    assert [r["band"] for r in rows if "band" in r] == [[144e6, 146e6], [137e6, 138e6]]
    assert "outside what this radio reaches: 2400-2483.5 MHz" in rows[-1]["error"]
    assert eng.run["setup"]["noise_presets"] == ["2m", "wifi24", "wx137"]


# ---------------------------------------------------------------- GPS sky view


def _snap(sats, t=0.0):
    return {
        "time": t,
        "sky": [
            {"prn": i, "azimuth": az, "elevation": el, "heard": h}
            for i, (az, el, h) in enumerate(sats)
        ],
    }


def test_sky_view_finds_the_blocked_side():
    ant = coverage.antenna({"type": "other-omni", "place": "outdoor-low"})
    snaps = coverage.demo_sky(ant, 0.0, 900)
    v = coverage.sky_view("hackrf", snaps, ant)
    assert v["snapshots"] == len(snaps) and v["sightings"] > 50
    north = [g for g in v["gaps"] if g["from_deg"] >= 270 or g["to_deg"] <= 90]
    assert north and "blocked" in " ".join(v["advice"])
    assert v["verdict"] in ("fair", "poor")
    assert all(0 <= p["az"] < 360 and p["el"] >= 5 for p in v["sky"])


def test_sky_view_does_not_call_the_north_blocked_for_its_low_satellites():
    """In the north of Europe's sky GPS satellites stand low only, and every antenna hears
    low ones worse. An antenna in the open was told of a wall there."""
    ant = coverage.antenna({"type": "discone", "place": "outdoor-high"})

    def view(north):
        snaps = []
        for k in range(60):
            sats = [(az, 8, k % 5 < 2) for az in range(45, 330, 30)]  # 40 % of the low ones
            sats += [(az, 50, True) for az in range(45, 330, 30)]
            sats += [(az, 8, north(k)) for az in (15, 345)]
            snaps.append(_snap(sats))
        return coverage.sky_view("a", snaps, ant)

    v = view(lambda k: k % 5 < 2)
    assert v["gaps"] == [] and "blocked" not in " ".join(v["advice"])
    assert {s["status"] for s in v["sky_sectors"] if s["from_deg"] in (0, 330)} == {"few"}
    v = view(lambda k: False)  # a wall there
    assert [g["label"] for g in v["gaps"]] == ["330-30°"]


def test_sky_view_open_sky_none_heard_and_no_ephemeris():
    ant = coverage.antenna(None)
    open_sky = [_snap([(az, 40, True) for az in range(0, 360, 20)]) for _ in range(3)]
    v = coverage.sky_view("a", open_sky, ant)
    assert v["verdict"] == "good" and v["heard_pct"] == 100 and "Open sky" in v["advice"][-1]
    deaf = coverage.sky_view("a", [_snap([(az, 40, False) for az in range(0, 360, 20)])], ant)
    assert deaf["verdict"] == "poor" and "bias tee" in deaf["advice"][0]
    empty = coverage.sky_view("a", [{"time": 0, "heard": 3}], ant)
    assert empty["verdict"] == "no data" and "ephemeris" in empty["advice"][0]


def test_demo_survey_with_a_gps_sky_view(box):
    _m, eng = box()
    eng.start(
        {
            "duration_s": 600,
            "noise": False,
            "receivers": [
                {"device": "airspy", "job": "adsb"},
                {"device": "hackrf", "job": "gps", "antenna": {"type": "other-omni"}},
            ],
        }
    )
    eng.finish()
    _wait(eng)
    res = eng.run["result"]
    assert [r["device"] for r in res["receivers"]] == ["airspy"]
    assert res["sky"][0]["device"] == "hackrf" and res["sky"][0]["sightings"] > 0
    assert set(survey.summary(eng.run)["verdicts"]) == {"airspy", "hackrf"}
    out = io.StringIO()
    survey._print(res, out)
    assert "hackrf (GPS sky view)" in out.getvalue()


def test_real_gps_sky_view_asks_snapshots_and_reads_them(box, tmp_path):
    m, eng = box(demo=False)
    results = tmp_path / "gps-results.jsonl"

    class FakeGps:
        def __init__(self):
            self.results, self.asked = results, []

        def plan(self, name, fix):
            return "key", ["sdrdsp"]

        def request(self, name, fix=False):
            self.asked.append(name)
            with open(results, "a") as fh:
                for _ in range(3):  # three snapshots' worth
                    entry = _snap([(az, 30, az < 180) for az in range(0, 360, 15)], t=time.time())
                    fh.write(json.dumps({**entry, "device": name}) + "\n")
            return {"queued": name}

    m.gps = FakeGps()
    assert next(r for r in eng.radios() if r["device"] == "hackrf")["can"]["gps"]["ok"]
    m.start_station = lambda name: None  # the radio's own station is not really started again
    run = eng.start(
        {
            "duration_s": 600,
            "noise": False,
            "terrain": False,
            "receivers": [{"device": "hackrf", "job": "gps", "take_over": True}],
        }
    )
    assert run["gps"] == ["hackrf"]
    deadline = time.time() + 10
    while not m.gps.asked and time.time() < deadline:
        time.sleep(0.05)
    eng.finish()
    _wait(eng)
    sky = eng.run["result"]["sky"][0]
    assert m.gps.asked == ["hackrf"] and sky["snapshots"] == 3
    west = [g for g in sky["gaps"] if g["from_deg"] >= 180]
    assert west and west[0]["status"] == "silent"


@pytest.mark.parametrize(
    "name,bias,expected",
    [
        ("airspy", None, "biastee=false"),
        ("airspy", True, "biastee=true"),
        ("hackrf", False, "bias_tx=false"),
        ("nesdr", None, None),
    ],
)
def test_noise_sweep_uses_resolved_driver_and_requested_power(box, name, bias, expected):
    manager, eng = box(demo=False)
    radio = manager.resolved[name]
    # Matching by serial alone should still pick the attached driver's gain and power key.
    spec = dataclasses.replace(radio.spec, match={"serial": radio.device.serial}, bias_tee=bias)
    manager.resolved[name] = dataclasses.replace(radio, spec=spec)
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "144:146"}}
    eng._noise(run, [{"device": name, "job": "noise", "antenna": {"label": "roof"}}])
    (cmd,) = eng.fake_runner.calls
    assert cmd[cmd.index("--gains") + 1] == f"{survey.NOISE_GAIN[radio.device.driver]:g}"
    actual = [arg for arg in cmd if arg.startswith("bias")]
    assert actual == ([expected] if expected else [])
    assert run["noise"][name][0]["bias_tee"] is bool(bias)
    assert manager.leases.all() == {}


def test_survey_noise_ignores_mismatched_receivers_and_releases_lease(box, monkeypatch):
    manager, eng = box(demo=False)
    rx = [{"device": "airspy", "job": "noise", "antenna": {"label": "roof"}}]
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "144:146"}}
    original = manager.device_key("airspy")
    monkeypatch.setattr(manager, "device_key", lambda _: original + "-replacement")
    eng._noise(run, rx)
    assert "changed" in run["noise"]["airspy"][0]["error"]
    assert not manager.leases.all() and not eng.fake_runner.calls
    monkeypatch.setattr(manager, "device_key", lambda _: original)
    eng.runner = lambda *_: (1, 'driver failed\n{"event": "noisemap"}')
    eng._noise(run, rx)
    assert "failed" in run["noise"]["airspy"][0]["error"]
    assert not manager.leases.all()


def test_a_hackrf_checks_the_fm_band_with_less_gain(box):
    """At 68 dB a strong FM station is at the edge of its range (issue 645)."""
    manager, eng = box(demo=False)
    rx = [{"device": "hackrf", "job": "noise", "antenna": {"label": "roof"}}]
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "88:92;144:146;430:440"}}
    eng._noise(run, rx)
    asked = [(c[c.index("--bands") + 1], c[c.index("--gains") + 1]) for c in eng.fake_runner.calls]
    assert asked == [("88000000:92000000", "56"), ("144000000:146000000,430000000:440000000", "68")]
    assert len(run["noise"]["hackrf"]) == 3 and manager.leases.all() == {}
    eng.runner = lambda *_: (1, "gone")
    eng._noise(run, rx)
    assert "failed" in run["noise"]["hackrf"][0]["error"]


def test_survey_noise_keeps_only_checked_readings(box):
    """A partial or malformed helper line (an older sdrdsp, a cut-off line)
    is dropped; it once raised KeyError out of the noise check."""
    manager, eng = box(demo=False)
    rx = [{"device": "airspy", "job": "noise", "antenna": {"label": "roof"}}]
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "144:146"}}
    good = {"event": "noisemap", "band": [144e6, 146e6], "gain": 15, "floor_db": -80.5,
            "peak_db": -40, "signals": 3, "clip_pct": 0.0, "rate": 2.5e6}  # fmt: skip
    lines = [
        json.dumps({k: v for k, v in good.items() if k != "floor_db"}),
        json.dumps({**good, "band": [146e6, 144e6]}),
        json.dumps({**good, "signals": True}),
        json.dumps({**good, "peak_db": float("inf")}),
        '{"event": "noisemap", "band": [1, 2], "gain": NaN}',
        '{"event": "noisemap", "band": ',
        json.dumps({**good, "rate": "fast"}),
    ]
    eng.runner = lambda *_: (0, "\n".join(lines) + "\n")
    eng._noise(run, rx)
    (row,) = run["noise"]["airspy"]
    assert row["floor_db"] == -80.5 and row["rate"] is None and row["driver"] == "airspy"
    assert "gain_stages" not in row
    stages = [json.dumps({**good, "gain_stages": s}) for s in ("LNA=9,MIX=6,VGA=11", "<i>", 7)]
    eng.runner = lambda *_: (0, "\n".join(stages) + "\n")
    eng._noise(run, rx)
    assert [r.get("gain_stages") for r in run["noise"]["airspy"]] == [
        "LNA=9,MIX=6,VGA=11",
        None,
        None,
    ]
    json.dumps(run["noise"], allow_nan=False)
    eng.runner = lambda *_: (0, lines[0] + "\n")
    eng._noise(run, rx)
    assert "No noise readings" in run["noise"]["airspy"][0]["error"]
    assert not manager.leases.all()


def test_survey_compares_noise_only_with_matching_receiver_settings():
    sample = {
        "band": [144e6, 146e6],
        "driver": "airspy",
        "gain": 15,
        "gain_stages": "LNA=9,MIX=6,VGA=11",
        "bias_tee": False,
        "rate": 2.5e6,
        "bins": 1024,
        "floor_db": -80,
    }
    other = {**sample, "floor_db": -65}
    assert coverage.noise_advice({"one": [sample], "two": [other]})
    for change in (
        {"bias_tee": True},
        {"rate": 3e6},
        {"gain": 10},
        {"gain_stages": "LNA=8,MIX=7,VGA=11"},
        {"gain_stages": None},
        {"bins": 4096},
        {"bins": None},
    ):
        assert not coverage.noise_advice({"one": [sample], "two": [{**other, **change}]})


def test_survey_noise_requires_serial_and_does_not_translate_external_lo(box):
    from sdrbox.inventory import Device

    manager, eng = box(demo=False)
    rx = [{"device": "airspy", "job": "noise", "antenna": {"label": "roof"}}]
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "10:11"}}
    old = manager.resolved["airspy"]
    manager.resolved["airspy"] = dataclasses.replace(
        old, spec=dataclasses.replace(old.spec, upconverter=120_000_000)
    )
    eng._noise(run, rx)
    assert "outside" in run["noise"]["airspy"][0]["error"]
    manager.resolved["airspy"] = dataclasses.replace(
        old, device=Device.from_kwargs({"driver": "airspy", "label": "Airspy R2"})
    )
    run["setup"]["noise_bands"] = "144:146"
    eng._noise(run, rx)
    assert "serial" in run["noise"]["airspy"][0]["error"]
    assert not manager.leases.all() and not eng.fake_runner.calls


def _unplug(manager, *names):
    for name in names:
        r = manager.resolved[name]
        manager.resolved[name] = dataclasses.replace(r, device=None, problem="not plugged in")


def test_survey_says_which_radios_are_not_plugged_in(box):
    """They were described as having nothing running, with advice to pick a job."""
    manager, eng = box()
    _unplug(manager, "nesdr", "bladerf")
    eng.start(
        {
            "duration_s": 10,
            "noise": False,
            "receivers": [
                {"device": "nesdr", "job": "running", "antenna": {}},
                {"device": "bladerf", "job": "adsb", "antenna": {}},
                {"device": "rtl-v3", "job": "adsb", "antenna": {}},
            ],
        }
    )
    eng.finish()
    _wait(eng)
    notes = eng.run["notes"]
    assert "nesdr: not plugged in, so it took no part in this survey." in notes
    assert "bladerf: not plugged in, so it took no part in this survey." in notes
    assert not any("nothing with positions" in n or "could not start" in n for n in notes)
    assert [r["device"] for r in eng.run["result"]["receivers"]] == ["rtl-v3"]


@pytest.mark.parametrize(
    "noise,bands,reason", [(True, "", "no band is chosen"), (False, "144:146", "is switched off")]
)
def test_noise_only_radio_without_anything_to_measure_is_explained(box, noise, bands, reason):
    _, eng = box()
    eng.start(
        {
            "duration_s": 10,
            "noise": noise,
            "noise_bands": bands,
            "receivers": [{"device": "hackrf", "job": "noise", "antenna": {}}],
        }
    )
    eng.finish()
    _wait(eng)
    assert any(n.startswith("hackrf: ") and reason in n for n in eng.run["notes"])


def test_noise_check_runs_on_a_radio_marked_in_use_during_the_survey(box):
    """The 5-minute check during the survey's own station once blocked the noise check."""
    from sdrbox.inventory import UsbRadio, add_busy

    manager, eng = box(demo=False)
    key, seen = manager.device_key("hackrf"), {}
    listing = manager.backend.enumerate

    def busy_listing():
        found = listing()
        usb = [UsbRadio("hackrf", d.serial, "1-4") for d in found if d.key == key]
        return add_busy([d for d in found if d.key != key], usb, seen | {key: free})

    free = manager.resolved["hackrf"].device
    lease = manager.leases.acquire(key, "adsb@hackrf")
    manager.backend.enumerate = busy_listing
    manager.refresh()
    manager.leases.release(key, "adsb@hackrf", lease)
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": ""}}
    eng._noise(run, [{"device": "hackrf", "job": "adsb", "antenna": {"label": "roof"}}])
    (row,) = run["noise"]["hackrf"]
    assert "error" not in row and row["floor_db"] == -70.0


def test_noise_reading_of_the_radio_itself_is_explained_and_not_compared(box):
    _, eng = box(demo=False)
    row = {"event": "noisemap", "band": [144e6, 146e6], "gain": 48, "floor_db": -77.6,
           "peak_db": -70, "signals": 0, "clip_pct": 0.0, "rate": 8e6, "adc_limited": True}  # fmt: skip
    eng.runner = lambda *_: (0, json.dumps(row) + "\n")
    run = {"demo": False, "noise": {}, "setup": {"noise_bands": "144:146"}}
    eng._noise(run, [{"device": "hackrf", "job": "noise", "antenna": {"label": "roof"}}])
    (kept,) = run["noise"]["hackrf"]
    assert kept["adc_limited"] is True
    loud = {**kept, "floor_db": -60.0, "adc_limited": False}
    (tip,) = coverage.noise_advice({"hackrf": [kept], "other": [loud]})
    assert "hackrf" in tip and "the radio itself" in tip
    assert "adc_limited" not in survey.noise_row(json.dumps({**row, "adc_limited": "yes"}))


def test_only_a_survey_id_names_a_file(tmp_path):
    folder = survey.Folder(tmp_path)
    assert folder._file("20261226-120000-2").parent == tmp_path
    for sid in ("", "..", "/etc", "last-setup", "20261226-120000/../x", "20261226-120000\n"):
        with pytest.raises(survey.SurveyError):
            folder._file(sid)

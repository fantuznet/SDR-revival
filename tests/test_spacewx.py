"""sdrdsp spacewx: SWPC parsers, the offline cache, sun times, aurora odds, the summary."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sdrdsp import spacewx as sw

FX = Path(__file__).parent / "fixtures" / "spacewx"
NOW = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
LAT, LON = 46.5, 7.0  # the project's made-up example point


def _get():
    return sw.fixture_getter(FX)


def test_every_source_has_a_fixture():
    for name, (_url, kind, refresh) in sw.SOURCES.items():
        assert (FX / f"{name}.{'json' if kind == 'json' else 'txt'}").is_file(), name
        assert refresh >= 300  # never hammer SWPC


def test_parse_scales():
    s = sw.parse_scales(json.loads((FX / "scales.json").read_text()))
    assert s["now"] == {"time": "2026-12-15T12:18:00Z", "R": 1, "S": 0, "G": 0}
    assert [d["date"] for d in s["days"]] == ["2026-12-15", "2026-12-16", "2026-12-17"]
    assert s["days"][0]["r_minor_pct"] == 35 and s["days"][0]["G"] == 1
    assert sw.parse_scales(None) == {"now": None, "days": []}


def test_parse_alerts_keeps_72h_newest_first():
    a = sw.parse_alerts(json.loads((FX / "alerts.json").read_text()), NOW)
    assert [x["id"] for x in a] == ["XM5A", "K05W", "EF3A"]  # Dec 1 is too old
    assert a[0]["kind"] == "alert" and a[0]["title"] == "X-Ray Flux exceeded M5"
    assert a[0]["scale"] == "R2"
    assert a[1]["kind"] == "warning" and a[1]["scale"] == "G1"
    assert a[2]["kind"] == "continued" and "Electron" in a[2]["title"]
    assert "\r" not in a[0]["text"]


def test_parse_daily_solar_and_geomag():
    rows = sw.parse_daily_solar((FX / "solar.txt").read_text())
    assert len(rows) == 6
    assert rows[-1] == {
        "date": "2026-12-15",
        "sfi": 93.0,
        "ssn": 38.0,
        "area": 50.0,
        "new_regions": 1.0,
        "flares": {"C": 0, "M": 1, "X": 0},
    }
    g = sw.parse_daily_geomag((FX / "geomag.txt").read_text())
    assert [r["date"] for r in g] == ["2026-12-12", "2026-12-13", "2026-12-14"]
    assert g[1]["a_planetary"] == 2 and g[1]["kp_max"] == 2.0
    # The day in progress: Fredericksburg not yet (-1), K digits run together.
    assert g[2]["a_fredericksburg"] is None and g[2]["a_planetary"] == 8
    assert g[2]["kp_max"] == 2.67


def test_parse_forecast():
    f = sw.parse_forecast((FX / "forecast.txt").read_text())
    assert f["issued"] == "2026-12-16T00:30:00+00:00"
    assert f["days"] == ["Dec 16", "Dec 17", "Dec 18"]
    assert len(f["kp"]) == 8 and f["kp"][0] == {"slot": "00-03UT", "values": [2.67, 4.0, 2.67]}
    # "5.33 (G1)" is read as 5.33, the G1 note does not become a fourth value.
    assert f["kp"][5]["values"] == [1.67, 5.33, 2.33]
    assert f["kp_max"] == [2.67, 5.33, 2.67]
    assert f["s1_pct"] == [1, 1, 1] and f["r12_pct"] == [5, 5, 10] and f["r3_pct"] == [1, 1, 1]
    assert f["rationale"][0].startswith("G1 (Minor) geomagnetic storms are likely")


def test_protons_xray_flares():
    p = sw.parse_protons(json.loads((FX / "protons.json").read_text()))
    assert p["pfu"] == 14.0 and p["S"] == 1
    assert [sw.proton_level(v) for v in (None, 5, 10, 150, 2e3, 5e4, 2e5)] == [0, 0, 1, 2, 3, 4, 5]
    x = sw.parse_xray_now(json.loads((FX / "xray.json").read_text()))
    assert x["class"] == "B8.0" and x["peak_class"].startswith("M5")
    assert x["series"] and all(v > 0 for _, v in x["series"])
    f = sw.parse_flares(json.loads((FX / "flares.json").read_text()), NOW)
    assert [e["class"] for e in f["events"]] == ["C3.3", "M5.4", "C1.2"]  # B7.0 is below C1
    assert f["events"][0]["ongoing"] and not f["events"][1]["ongoing"]
    assert f["count_24h"] == 2 and f["biggest_24h"] == "M5.4" and f["biggest_7d"] == "M5.4"


def test_sun_times_at_the_example_point():
    s = sw.sun_times(LAT, LON, NOW)
    today = {e["event"]: e["time"] for e in s["today"]}
    # Mid-December at 46.5 N, 7 E: sunrise near 07:10 UTC, sunset near 15:45 UTC.
    assert "07:00" < today["sunrise"][11:16] < "07:20"
    assert "15:35" < today["sunset"][11:16] < "15:55"
    assert today["dawn"] < today["sunrise"] < today["sunset"] < today["dusk"]
    assert 8.3 < s["day_length_h"] < 8.9
    assert s["state"] == "day" and 15 < s["elevation"] < 21
    assert s["grey_line"][0]["kind"] == "evening"
    for g in s["grey_line"]:
        assert g["from"] < g["to"]
    # Near the December solstice the Sun stands over the Tropic of Capricorn.
    assert -23.6 < s["subsolar"]["lat"] < -23.0


def test_equinox_day_is_twelve_hours():
    s = sw.sun_times(0.0, 0.0, datetime(2026, 3, 20, 12, tzinfo=UTC))
    assert 11.9 < s["day_length_h"] < 12.3


def test_aurora_rule_of_thumb():
    a = sw.aurora(LAT, LON, 2.0, 5.3)
    assert 46 < a["geomagnetic_lat"] < 49
    assert a["kp_radio"] < a["kp_visible"]
    assert a["now"] == "unlikely"
    assert sw.aurora(LAT, LON, 7.0, None)["now"].startswith("radio aurora possible")
    assert sw.aurora(LAT, LON, None, None)["now"] == "unknown"
    # Northern Norway sees it at quiet Kp.
    assert sw.aurora(69.6, 18.9, 1.0, 1.0)["now"].startswith("likely")


def test_build_from_fixtures_then_offline(tmp_path):
    s = sw.build(LAT, LON, tmp_path, get=_get(), now=NOW)
    i = s["indices"]
    assert i["sfi"] == 152.0 and i["ssn"] == 38.0 and i["a_index"] == 8
    assert i["kp"] == 2.0 and i["kp_level"] == "quiet"
    assert i["scales"]["now"]["R"] == 1
    texts = " ".join(w["text"] for w in s["warnings"])
    assert "Radio blackout R1" in texts and "S1" in texts and "M5.4 flare" in texts
    b = s["bands"]
    assert len(b["hours"]) == 24 and len(b["sun"]) == 24
    names = [r["band"] for r in b["rows"]]
    assert "20 m" in names and "2 m" in names
    assert all(len(r["scores"]) == 24 for r in b["rows"])
    assert [m["km"] for m in b["muf"]] == [500, 1500, 3000]
    assert b["muf"][0]["muf_mhz"] < b["muf"][2]["muf_mhz"]
    assert all(v["error"] is None and v["fetched"] for v in s["sources"].values())
    assert "Space weather at" in sw.text_report(s)

    # Another country: its bands and edges, and a note when there is no file for it.
    assert "country" not in b and "Bands as in" not in sw.text_report(s)
    us = sw.build(LAT, LON, tmp_path, offline=True, now=NOW, country="US")
    rows = {r["band"]: r for r in us["bands"]["rows"]}
    assert rows["2 m"]["edges"] == "144-148 MHz" and rows["33 cm"]["kind"] == "vhf"
    assert rows["60 m"]["edges"].startswith("5.3306-5.3334, ")
    assert us["bands"]["country"] == "US" and "Bands as in United States" in sw.text_report(us)
    mx = sw.build(LAT, LON, tmp_path, offline=True, now=NOW, country="MX")
    assert "No band data for MX" in sw.text_report(mx)

    # The network goes away: every source keeps its cached copy and says so.
    def down(url):
        raise OSError("network unreachable")

    later = NOW.replace(hour=18)
    s2 = sw.build(LAT, LON, tmp_path, get=down, now=later)
    assert s2["indices"]["sfi"] == 152.0
    assert all("unreachable" in v["error"] for v in s2["sources"].values())
    assert all(v["fetched"] == NOW.timestamp() for v in s2["sources"].values())
    assert "Not updated" in sw.text_report(s2)
    # --offline touches nothing.
    s3 = sw.build(LAT, LON, tmp_path, offline=True, get=down, now=later)
    assert s3["offline"] and s3["indices"]["ssn"] == 38.0


def test_refresh_only_fetches_what_is_due(tmp_path):
    cache = sw.Cache(tmp_path)
    calls = []

    def get(url):
        calls.append(url)
        return _get()(url)

    t0 = NOW.timestamp()
    sw.refresh(cache, get=get, now=t0)
    assert len(calls) == len(sw.SOURCES)
    calls.clear()
    sw.refresh(cache, get=get, now=t0 + 400)  # only the 5-minute sources are due
    assert sorted(calls) == sorted(sw.SOURCES[n][0] for n in ("xray", "sw_mag", "sw_wind"))
    calls.clear()
    sw.refresh(cache, get=get, now=t0 + 401, force=True)
    assert len(calls) == len(sw.SOURCES)


def test_html_error_page_is_not_data(tmp_path):
    cache = sw.Cache(tmp_path)
    sw.refresh(cache, ["kp"], get=_get(), now=1000.0)
    st = sw.refresh(cache, ["kp"], get=lambda u: "<html>proxy error</html>", force=True, now=2000.0)
    assert st["kp"]["error"].startswith("JSONDecodeError") and st["kp"]["fetched"] == 1000.0
    assert sw.load(cache)["kp"][1] == 1000.0


def test_tidy_keeps_small_fluxes_and_big_times():
    out = sw.tidy({"flux": 8.123456e-7, "t": 1797393670.998123, "x": [0.123456, float("nan")]})
    assert out == {"flux": 8.123e-7, "t": 1797393670.998, "x": [0.1235, None]}


def test_cli_and_panel_json(tmp_path, capsys):
    from sdrdsp import __main__ as cli
    from sdrdsp import panel

    args = [
        "spacewx",
        "--lat",
        "46.5",
        "--lon",
        "7.0",
        "--cache",
        str(tmp_path),
        "--from-dir",
        str(FX),
    ]
    assert not cli.main(args)
    assert "Space weather at" in capsys.readouterr().out
    assert (
        panel.main(
            ["hamwx", "--lat", "46.5", "--lon", "7.0", "--cache", str(tmp_path), "--offline"]
        )
        == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["indices"]["sfi"] == 152.0 and out["offline"]


@pytest.mark.parametrize("cls,flux", [("M5.4", 5.4e-5), ("X1", 1e-4), ("", 0.0), ("Z3", 0.0)])
def test_class_flux(cls, flux):
    assert sw._class_flux(cls) == pytest.approx(flux)


def test_a_station_that_moves_asks_for_the_weather_of_the_region(monkeypatch):
    url, _ = sw._url_weather(46.5312, 7.4711, None, None)
    assert "46.53" in url
    monkeypatch.setattr(sw, "COARSE", 0.5)
    url, key = sw._url_weather(46.5312, 7.4711, None, None)
    assert "46.53" not in url and key == "46.50,7.50"

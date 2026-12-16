"""sdrdsp geomag (WMM2025, observatory, Hp30, Dst, solar wind) and localwx (Open-Meteo)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from sdrdsp import geomag as gm
from sdrdsp import localwx as wx
from sdrdsp import spacewx as sw

FX = Path(__file__).parent / "fixtures" / "spacewx"
NOW = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
LAT, LON = 46.5, 7.0  # the project's made-up example point


# ------------------------------------------------------------------ WMM2025

# Reference values from an independent implementation (pygeomag 1.1.0 with the
# same WMM2025 coefficients): lat, lon, alt km, year -> D, I, H, F, Z.
WMM_CASES = [
    ((46.5, 7.0, 0.5, 2026.5), (3.2278, 62.5752, 22113.0, 48010.7, 42615.0)),
    ((80, 0, 0, 2025.0), (1.2815, 83.2106, 6523.2, 55178.5, 54791.5)),
    ((0, 120, 0, 2025.0), (-0.1583, -14.9306, 39677.9, 41064.3, -10580.2)),
    ((-80, 240, 100, 2027.5), (67.9316, -72.1023, 15927.0, 51825.7, -49317.7)),
    ((40, -105, 1.6, 2028.0), (7.4226, 65.9824, 20736.5, 50947.5, 46536.5)),
]


@pytest.mark.parametrize("where,want", WMM_CASES)
def test_wmm_matches_the_reference(where, want):
    lat, lon, alt, year = where
    e = gm._elements(*gm._xyz(lat, lon, alt, year))
    d, i, h, f, z = want
    assert e["declination"] == pytest.approx(d, abs=1e-3)
    assert e["inclination"] == pytest.approx(i, abs=1e-3)
    assert e["h_nt"] == pytest.approx(h, abs=0.2)
    assert e["f_nt"] == pytest.approx(f, abs=0.2)
    assert e["z_nt"] == pytest.approx(z, abs=0.2)


def test_field_summary_and_yearly_change():
    f = gm.field(LAT, LON, 500, NOW)
    assert f["model"] == "WMM2025" and f["valid"]
    assert f["compass"] == "3.3° E"
    # Declination grows eastward by a few arc minutes a year in central Europe.
    assert 0.05 < f["per_year"]["declination"] < 0.2
    assert abs(f["per_year"]["f_nt"]) < 100
    assert not gm.field(LAT, LON, 0, datetime(2031, 6, 1, tzinfo=UTC))["valid"]
    assert gm.decimal_year(datetime(2026, 7, 2, 12, tzinfo=UTC)) == pytest.approx(2026.5, abs=0.002)


def test_nearest_observatory_and_k9():
    o = gm.nearest_observatory(LAT, LON)
    assert o["code"] == "FUR" and 300 < o["distance_km"] < 450 and o["k9_nt"] == 500
    assert gm.nearest_observatory(LAT, LON, "ler")["code"] == "LER"
    assert gm.nearest_observatory(69.6, 18.9)["code"] == "ABK"
    with pytest.raises(ValueError):
        gm.nearest_observatory(LAT, LON, "XXX")
    assert gm.k9_limit(20) == 300 and gm.k9_limit(-50) == 500 and gm.k9_limit(70) == 2500
    assert [gm.k_from_range(r, 500) for r in (0, 4.9, 5, 39, 40, 500, 900)] == [0, 0, 1, 3, 4, 9, 9]
    assert gm.k_from_range(10, 1000) == 1  # limits scale with K9
    assert "observatoryIagaCode=FUR" in gm.url_observatory("FUR", NOW)
    assert "dataStartDate=2026-12-14" in gm.url_observatory("FUR", NOW)
    assert "index=Hp30" in gm.url_hp30(NOW)


def test_iaga2002_and_local_k():
    data = gm.parse_iaga2002((FX / "magobs.txt").read_text())
    assert data["code"] == "FUR" and len(data["times"]) == len(data["X"]) > 1000
    assert None in data["X"]  # 99999 = missing
    s = gm.observatory_summary(data, gm.nearest_observatory(LAT, LON), NOW)
    assert s["age_min"] == 8 and 21000 < s["h_nt"] < 21500
    ks = {b["t"][:16]: b["k"] for b in s["k_blocks"]}
    # The made-up disturbance at 18-21 UTC: about 200 nT, K 6-7; the rest quiet.
    assert ks["2026-12-14T18:00"] >= 6 and ks["2026-12-14T15:00"] <= 1
    assert s["k_max_24h"] >= 6 and s["k_now"] <= 1
    # 12:00-15:00 has only 22 minutes so far: too short for a K, not shown yet.
    assert s["k_blocks"][-1]["t"].startswith("2026-12-15T09:00") and s["k_blocks"][-1]["complete"]
    assert s["h_series"] and s["rate_nt_min"] < 5
    empty = gm.observatory_summary({"times": []}, gm.nearest_observatory(LAT, LON), NOW)
    assert "no data" in empty["error"]


def test_dst_hp30_and_solar_wind():
    d = gm.parse_dst(json.loads((FX / "dst.json").read_text()), NOW)
    assert d["min_24h"] <= -50 and d["dst"] > d["min_24h"] and d["series"]
    # The old SWPC layout (header row, values as strings) reads the same.
    old = [["time_tag", "dst"], ["2026-12-15 11:00:00", "-62"]]
    assert (
        gm.parse_dst(old, NOW)["dst"] == -62 and gm.parse_dst(old, NOW)["level"] == "moderate storm"
    )
    h = gm.parse_hp30(json.loads((FX / "hp30.json").read_text()), NOW)
    assert h["hp30"] >= 1 and h["max_24h"] >= 4
    assert gm.parse_hp30({"datetime": [], "Hp30": []}, NOW) == {}
    w = gm.parse_solar_wind(
        json.loads((FX / "sw_mag.json").read_text()),
        json.loads((FX / "sw_wind.json").read_text()),
        NOW,
    )
    # Only the active spacecraft counts (the other one has Bz mirrored and 300 km/s).
    assert w["bz"] < -8 and w["bz_mean_1h"] < -10 and w["speed"] > 500
    assert w["outlook"].startswith("strong southward Bz")
    assert gm.solar_wind_outlook({"bz": 3.0, "speed": 380.0}).startswith("quiet")
    assert gm.solar_wind_outlook({"bz": -6.0, "speed": 380.0}).startswith("Bz moderately")
    assert gm.parse_solar_wind(None, None, NOW) == {}


# ------------------------------------------------------------------ weather


def test_weather_url_and_words():
    u = wx.url(LAT, LON)
    assert u.startswith(wx.URL) and "current=" in u and "geopotential_height_850hPa" in u
    assert "latitude=46.500" in u
    assert wx.tendency(None) == "unknown" and wx.tendency(0.05) == "steady"
    assert wx.tendency(-1.0) == "falling slowly" and wx.tendency(2.0) == "rising"
    assert wx.tendency(-5) == "falling quickly" and wx.tendency(7) == "rising very rapidly"
    assert wx.code_text(95) == "thunderstorm" and wx.code_text(None) == "—"
    assert wx.compass(235) == "SW" and wx.compass(359) == "N"


def test_weather_summary_from_fixture():
    s = wx.summary(json.loads((FX / "weather.json").read_text()), NOW)
    n = s["now"]
    assert n["temp_c"] == 4.6 and n["wind_from"] == "SW" and n["text"] == "overcast"
    assert n["tendency"] != "unknown" and n["pressure_hpa"] == 1020.4
    assert len(s["hours"]) == 25 and [d["date"] for d in s["days"]] == [
        "2026-12-15",
        "2026-12-16",
        "2026-12-17",
    ]
    texts = " ".join(h["text"] for h in s["hints"])
    assert "Gusts up to 58 km/h" in texts and "Icing possible" in texts
    assert s["tropo"]["hours"] and s["tropo"]["best"]["state"] in ("super-refractive", "ducting")
    assert "Open-Meteo" in s["attribution"]
    assert wx.summary({}, NOW) == {}


def test_weather_hints_storm_and_rain():
    t0 = NOW
    rows = [
        {"t": t0 + timedelta(hours=i), "weather_code": 95 if i == 2 else 61, "cape": 1500,
         "wind_gusts_10m": 80, "precipitation": 8.0, "temperature_2m": 15, "relative_humidity_2m": 80}
        for i in range(6)
    ]  # fmt: skip
    texts = " ".join(h["text"] for h in wx.hints(rows[0], rows, []))
    assert "Thunderstorm" in texts and "lower masts" in texts and "rain scatter" in texts
    assert wx.hints(rows[0], rows, [])[0]["level"] == "fail"  # within 3 hours


# ------------------------------------------------------------------ in the summary


def test_spacewx_summary_has_field_observatory_and_weather(tmp_path):
    s = sw.build(LAT, LON, tmp_path, get=sw.fixture_getter(FX), now=NOW)
    g = s["geomag"]
    assert g["field"]["compass"] == "3.3° E"
    assert g["observatory"]["code"] == "FUR" and "error" not in g["observatory"]
    assert g["dst"]["min_24h"] <= -50 and g["hp30"]["hp30"] >= 1 and g["solar_wind"]["speed"] > 500
    assert s["weather"]["now"]["temp_c"] == 4.6
    assert "Solar wind Bz" in " ".join(w["text"] for w in s["warnings"])
    rep = sw.text_report(s)
    assert "Magnetic field (WMM2025)" in rep and "Observatory FUR" in rep and "Weather:" in rep
    for name in sw.LOCAL_SOURCES:
        assert s["sources"][name]["fetched"] == NOW.timestamp(), name


def test_every_local_source_has_a_fixture():
    for name, (_build, kind, refresh, prefix) in sw.LOCAL_SOURCES.items():
        assert (FX / f"{name}.{'json' if kind == 'json' else 'txt'}").is_file(), name
        assert refresh >= 600 and prefix.startswith("https://")


def test_moving_fetches_the_local_sources_again(tmp_path):
    cache = sw.Cache(tmp_path)
    calls = []

    def get(url):
        calls.append(url)
        return sw.fixture_getter(FX)(url)

    t0 = NOW.timestamp()
    sw.refresh(cache, get=get, now=t0, lat=LAT, lon=LON)
    calls.clear()
    # A new place a minute later: the weather and the observatory are due at
    # once (another observatory is nearer); the global sources are not.
    sw.refresh(cache, get=get, now=t0 + 60, lat=60.2, lon=24.9)
    assert (
        len(calls) == 2 and any("NUR" in c for c in calls) and any("open-meteo" in c for c in calls)
    )

    # The network is gone and the box moves again: the old place's weather is
    # not shown for the new one.
    def down(url):
        raise OSError("network unreachable")

    st = sw.refresh(cache, get=down, now=t0 + 120, lat=-33.9, lon=18.4)
    assert st["weather"]["fetched"] is None and "unreachable" in st["weather"]["error"]
    assert "weather" not in sw.load(cache, -33.9, 18.4)
    assert "weather" not in sw.load(cache, 60.2, 24.9)  # that copy is gone
    assert "kp" in sw.load(cache, -33.9, 18.4)


def test_observatory_choice(tmp_path, monkeypatch):
    s = sw.build(LAT, LON, tmp_path, get=sw.fixture_getter(FX), now=NOW, observatory="CLF")
    # The saved reply is FUR's, but the panel names the observatory it asked for.
    assert s["geomag"]["observatory"]["code"] == "CLF"
    monkeypatch.setenv("SDRDSP_MAGOBS", "WNG")
    assert sw.default_observatory() == "WNG" and sw.default_observatory("NGK") == "NGK"
    bad = sw.build(LAT, LON, tmp_path / "b", get=sw.fixture_getter(FX), now=NOW, observatory="ZZZ")
    assert "unknown observatory" in bad["geomag"]["observatory"]["error"]


def test_dashboard_position_wins(tmp_path, monkeypatch):
    from sdrdsp import site

    st = tmp_path / "stations.yaml"
    st.write_text("location: {lat: 46.5, lon: 7.0}\n")
    own = tmp_path / "location.yaml"
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(own))
    monkeypatch.delenv("SDRBOX_LAT", raising=False)
    monkeypatch.delenv("SDRBOX_LON", raising=False)
    assert site.resolve(stations=st) == (46.5, 7.0)
    own.write_text("lat: 47.1\nlon: 8.2\nalt: 400\n")
    assert site.resolve(stations=st) == (47.1, 8.2)
    own.write_text("not: [valid\n")
    assert site.resolve(stations=st) == (46.5, 7.0)

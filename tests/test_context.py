"""Environment context: parsers on saved responses, the store, honest correlation tests."""

import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import site
from sdrdsp.context import analyse, cli, sources
from sdrdsp.context.store import Store, default_dir

FIX = Path(__file__).resolve().parent / "fixtures" / "context"


def load(name):
    return json.loads((FIX / name).read_text())


def test_quake_parsers():
    usgs = sources.parse_usgs(load("usgs.geojson"))
    assert [q["mag"] for q in usgs] == [4.1, 2.8, 5.0]
    assert usgs[0]["t"] == "2026-12-10T03:12:45Z" and usgs[0]["lat"] == 46.3
    emsc = sources.parse_emsc(load("emsc.json"))
    assert emsc[0]["place"] == "MADE-UP REGION" and emsc[1]["depth_km"] == 3.0
    near = analyse.near(usgs + emsc, 46.5, 7.0, 100, min_mag=2.0)
    assert {round(q["mag"], 1) for q in near} == {4.1, 2.8, 4.0}


def test_space_weather_parsers():
    kp = sources.parse_kp(load("kp.json"))
    assert len(kp) == 56 and max(r["value"] for r in kp) == pytest.approx(6.67)
    fc = sources.parse_kp(load("kp-forecast.json"), forecast=True)
    assert {r["kind"] for r in fc} == {"kp", "kp_forecast"}
    # The newer SWPC layout (objects instead of rows) parses the same.
    objs = sources.parse_kp([{"time_tag": "2026-12-14T00:00:00", "Kp": 4.33}, {"time_tag": None}])
    assert objs == [{"kind": "kp", "t": "2026-12-14T00:00:00Z", "value": 4.33, "source": "swpc"}]
    f107 = sources.parse_f107(load("f107.json"))
    assert f107[-1]["value"] == 152.0
    xr = sources.parse_xray(load("xrays.json"))
    assert len(xr) == 144
    fl = sources.flares(xr)
    assert len(fl) == 1 and fl[0]["class"].startswith("M2") and fl[0]["t"] == "2026-12-13T10:20:00Z"
    assert sources.flares([{"t": "a", "value": 2e-5}])[0]["end"] == "a"
    assert [sources.flare_class(v) for v in (2e-4, 3e-6, 5e-8)] == ["X2.0", "C3.0", "A"]


def test_weather_and_ionosonde_parsers():
    w = sources.parse_weather(load("open-meteo.json"))
    storms = [r for r in w if r["kind"] == "storm"]
    assert len(storms) == 2 and storms[0]["what"] == "thunderstorm"
    assert {r["kind"] for r in w} >= {"cape", "rain_mm", "gust_kmh", "pressure_hpa", "temp_c"}
    iono = sources.parse_kc2g(load("kc2g.json"), 46.5, 7.0)
    assert [r["station"] for r in iono] == ["Made-up Ionosonde North", "Made-up Ionosonde South"]
    assert iono[1]["distance_km"] < 1500  # longitude 372.5 wraps to 12.5


def test_strikes_from_your_own_file():
    s = sources.parse_strikes((FIX / "strikes.csv").read_text())
    assert len(s) == 4 and s[0]["kind"] == "lightning"
    j = sources.parse_strikes(
        '{"time": "2026-12-13T14:05:00Z", "lat": 46.5, "lon": 7.0}\n{"lat": 1}\n'
    )
    assert len(j) == 1


def test_urls_and_time_parsing():
    t0 = datetime(2026, 12, 7, tzinfo=UTC)
    t1 = t0 + timedelta(days=7)
    assert "maxradiuskm=500" in sources.url_usgs(46.5, 7.0, t0, t1)
    assert "maxradius=4.496" in sources.url_emsc(46.5, 7.0, t0, t1)
    assert "geopotential_height_850hPa" in sources.url_weather(46.5, 7.0)
    assert sources.parse_time(1796872365000) == sources.parse_time("2026-12-10T03:12:45Z")
    assert sources.parse_time("2026-12-10 03:12:45").tzinfo is not None


class FakeOpener:
    """Serves fixture files by URL, records what was asked."""

    def __init__(self):
        self.urls = []

    def __call__(self, req, timeout=0):
        url = req.full_url
        self.urls.append(url)
        name = (
            "open-meteo.json" if "open-meteo" in url
            else "usgs.geojson" if "usgs" in url else "emsc.json" if "seismicportal" in url
            else "kp-forecast.json" if "forecast" in url else "kp.json" if "k-index" in url
            else "f107.json" if "f107" in url else "xrays.json" if "xrays" in url
            else "kc2g.json"
        )  # fmt: skip

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return R((FIX / name).read_bytes())


def test_fetch_every_source_through_an_opener():
    op = FakeOpener()
    now = datetime(2026, 12, 14, tzinfo=UTC)
    counts = {s: len(sources.fetch(s, 46.5, 7.0, opener=op, now=now)) for s in sources.SOURCES}
    assert counts["kp"] == 72 and counts["xray"] == 145 and counts["ionosonde"] == 2
    assert all(u.startswith("https://") for u in op.urls)
    with pytest.raises(ValueError):
        sources.fetch("nope", 0, 0, opener=op)


def test_store_merges_and_filters(tmp_path, monkeypatch):
    s = Store(tmp_path)
    assert s.records() == [] and s.raw("kp") is None
    assert s.add([{"kind": "kp", "t": "2026-01-01T00:00:00Z", "value": 1, "source": "a"}]) == 1
    assert s.add([{"kind": "kp", "t": "2026-01-01T00:00:00Z", "value": 2, "source": "a"},
                  {"kind": "f107", "t": "2025-01-01T00:00:00Z", "value": 70, "source": "a"}]) == 1  # fmt: skip
    assert [r["value"] for r in s.records(kinds={"kp"})] == [2]
    assert len(s.records(since="2026")) == 1
    s.records_path.write_text(s.records_path.read_text() + "garbage\n")
    assert len(s.records()) == 2
    s.save_raw("kp", [1, 2])
    assert s.raw("kp") == [1, 2]
    monkeypatch.setenv("SDRDSP_CONTEXT", str(tmp_path / "env"))
    assert default_dir() == tmp_path / "env"
    monkeypatch.delenv("SDRDSP_CONTEXT")
    assert default_dir().name == "context"


# ------------------------------------------------------------------ analysis


def test_to_grid_modes_and_fill():
    t0 = 1_700_000_000.0
    times = [t0, t0 + 10, t0 + 3700, "bad" if False else t0 + 7300]
    vals = [1.0, 3.0, 5.0, 7.0]
    assert analyse.to_grid(times, vals, t0, t0 + 3 * 3600).tolist() == [2.0, 5.0, 7.0]
    assert analyse.to_grid(times, vals, t0, t0 + 3 * 3600, how="max").tolist() == [3.0, 5.0, 7.0]
    assert analyse.to_grid(times, vals, t0, t0 + 3 * 3600, how="sum").tolist() == [4.0, 5.0, 7.0]
    assert analyse.to_grid(times, None, t0, t0 + 4 * 3600, how="count").tolist() == [2, 1, 1, 0]
    assert analyse.fill(np.array([np.nan, 1, np.nan, 3])).tolist() == [1, 1, 1, 3]
    assert analyse.fill(np.array([np.nan])).tolist() == [0.0]


def test_lagged_correlation_finds_a_real_lead_and_rejects_noise():
    r = np.random.default_rng(1)
    driver = np.convolve(r.normal(size=600), np.ones(6) / 6, "same")
    follower = np.roll(driver, 3) + 0.3 * r.normal(size=600)
    c = analyse.lagged_correlation(follower, driver, max_lag=8, shuffles=200)
    assert c.best_lag == 3 and c.r > 0.7 and c.p_value < 0.01
    unrelated = np.convolve(r.normal(size=600), np.ones(6) / 6, "same")
    c2 = analyse.lagged_correlation(unrelated, driver, max_lag=8, shuffles=200)
    assert c2.p_value > 0.05
    assert analyse._pearson(np.ones(5), np.arange(5.0)) == 0.0
    assert analyse._pearson(np.array([1.0, np.nan]), np.array([1.0, 2.0])) == 0.0


def test_short_correlation_counts_each_rotation_once():
    a, b = np.random.default_rng(0).normal(size=(2, 24))
    # One day's hourly bins with the CLI defaults. All 24 rotations,
    # including the observed alignment, have the same weight.
    maxima = [
        max(abs(analyse._lagged(a, np.roll(b, k), lag)) for lag in range(-12, 13))
        for k in range(24)
    ]
    expected = sum(m >= maxima[0] for m in maxima) / 24
    assert 0.05 < expected < 1
    assert analyse.lagged_correlation(a, b, max_lag=12).p_value == pytest.approx(expected)


def test_superposed_epoch_sees_a_response():
    r = np.random.default_rng(2)
    x = r.normal(size=2000)
    events = np.sort(r.choice(np.arange(50, 1900), 40, replace=False))
    for e in events:
        x[e + 2 : e + 6] += 3.0  # response 2-5 steps after each event
    ep = analyse.superposed_epoch(x, events, 10, 10, shuffles=200)
    assert ep.events == 40 and {2, 3, 4, 5} <= set(ep.outside)
    assert analyse.superposed_epoch(x, [0], 10, 10).events == 0


def test_coincidence_after():
    ctx = [0.0, 1000.0, 2000.0]
    obs = [5.0, 1010.0, 2003.0, 1500.0]
    a = analyse.coincidence_after(obs, ctx, 30.0, 0.0, 3000.0)
    assert a.hits == 3 and a.expected == pytest.approx(4 * 90 / 3000) and a.p_value < 1e-3
    assert analyse.coincidence_after([], ctx, 30).p_value == 1.0
    overlap = analyse.coincidence_after([1.0], [0.0, 10.0, 15.0], 10.0, 0.0, 100.0)
    assert overlap.coverage == pytest.approx(0.25)


def test_read_observations(tmp_path):
    p = tmp_path / "noise.jsonl"
    p.write_text(
        '{"t": "2026-12-13T10:00:00Z", "level_db": -90}\n{"ts": 1765620000, "level_db": -80}\n'
        '{"time": "2026-12-13T12:00:00Z"}\n# comment\nbad\n'
    )
    t, v = analyse.read_observations(p, "level_db")
    assert v == [-90.0, -80.0] and len(t) == 2
    t, v = analyse.read_observations(p)
    assert v is None and len(t) == 3
    c = tmp_path / "x.csv"
    c.write_text("time,value\n2026-12-13T10:00:00Z,1.5\n2026-12-13T11:00:00Z,2.5\n")
    t, v = analyse.read_observations(c)
    assert v == [1.5, 2.5]


# ------------------------------------------------------------------ CLI


class Args:
    def __init__(self, **kw):
        d = dict(
            action="show", observations=None, lat=46.5, lon=7.0, dir=None, source=None, from_dir=None,
            days=7, radius=300, min_mag=0.0, with_="kp", field=None, step=3600.0, max_lag=6,
            shuffles=100, window=0.0, epoch=False, threshold=None, before=3, after=6,
        )  # fmt: skip
        d.update(kw)
        self.__dict__.update(d)


def test_cli_fetch_show_import_correlate(tmp_path, capsys):
    store = str(tmp_path / "ctx")
    assert cli.cmd_context(Args(action="fetch", dir=store, from_dir=str(FIX))) == 0
    assert cli.cmd_context(Args(action="fetch", dir=store, from_dir=str(FIX), source=["kp"])) == 0
    capsys.readouterr()
    s = cli.summary(Store(store), 46.5, 7.0, 300, 30, now=datetime(2026, 12, 14, 3, tzinfo=UTC))
    assert s["kp"]["value"] == 3.0 and s["kp_forecast_max"] == pytest.approx(5.67)
    assert s["flares"][0]["class"].startswith("M2") and s["storm_hours"] == 2
    assert s["ionosonde"]["station"] == "Made-up Ionosonde North"
    assert cli.cmd_context(Args(action="show", dir=store)) == 0
    capsys.readouterr()
    assert (
        cli.cmd_context(
            Args(action="import-strikes", dir=store, observations=str(FIX / "strikes.csv"))
        )
        == 0
    )
    assert cli.cmd_context(Args(action="import-strikes", dir=store)) == 2

    # Your side: a noise floor that rises with Kp, and events right after the flare.
    kp = sources.parse_kp(load("kp.json"))
    noise = tmp_path / "noise.jsonl"
    noise.write_text(
        "".join(json.dumps({"t": r["t"], "level_db": -100 + 3 * r["value"]}) + "\n" for r in kp)
    )
    assert cli.cmd_context(Args(action="correlate", dir=store, observations=str(noise), field="level_db",
                                step=10800.0, epoch=True, threshold=5)) == 0  # fmt: skip
    res = json.loads(capsys.readouterr().out)
    assert res["correlation"]["r"] > 0.9 and res["correlation"]["best_lag_steps"] == 0
    assert res["epoch"]["events"] >= 1
    ev = tmp_path / "ev.jsonl"
    ev.write_text(
        '{"t": "2026-12-13T10:25:00Z"}\n{"t": "2026-12-13T10:40:00Z"}\n{"t": "2026-12-13T18:00:00Z"}\n'
    )
    assert cli.cmd_context(Args(action="correlate", dir=store, observations=str(ev), with_="flare",
                                window=3600, epoch=True)) == 0  # fmt: skip
    res = json.loads(capsys.readouterr().out)
    assert res["coincidence"]["hits"] == 2
    assert cli.cmd_context(Args(action="correlate", dir=store, observations=str(ev), with_="quake",
                                window=86400 * 5, radius=100)) == 0  # fmt: skip
    capsys.readouterr()
    assert (
        cli.cmd_context(
            Args(action="correlate", dir=store, observations=str(ev), with_="lightning")
        )
        == 0
    )
    capsys.readouterr()
    assert cli.cmd_context(Args(action="correlate", dir=store)) == 2
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    assert cli.cmd_context(Args(action="correlate", dir=store, observations=str(empty))) == 2
    assert (
        cli.cmd_context(Args(action="correlate", dir=str(tmp_path / "none"), observations=str(ev)))
        == 2
    )


def test_cli_fetch_live_path_reports_failures(tmp_path, monkeypatch, capsys):
    op = FakeOpener()
    monkeypatch.setattr(sources.urllib.request, "urlopen", op)

    def boom(*a, **k):
        raise OSError("offline")

    monkeypatch.setattr(sources, "fetch", lambda src, *a, **k: boom() if src == "emsc" else [])
    assert (
        cli.cmd_context(Args(action="fetch", dir=str(tmp_path), source=["weather", "emsc", "kp"]))
        == 0
    )
    assert "emsc: offline" in capsys.readouterr().err
    assert Store(tmp_path).raw("weather")["elevation"] == 470.0


def test_site_resolution(tmp_path, monkeypatch):
    assert site.resolve(1, 2) == (1.0, 2.0)
    monkeypatch.setenv("SDRBOX_LAT", "46.5")
    monkeypatch.setenv("SDRBOX_LON", "7.0")
    assert site.resolve() == (46.5, 7.0)
    monkeypatch.delenv("SDRBOX_LAT")
    st = tmp_path / "stations.yaml"
    st.write_text("location: {lat: 46.5, lon: 7.0}\n")
    pytest.importorskip("yaml")
    assert site.resolve(stations=st) == (46.5, 7.0)
    st.write_text("location: nope\n")
    with pytest.raises(SystemExit):
        site.resolve(stations=st)
    assert site.from_stations(tmp_path / "missing.yaml") is None

"""RF-pollution map: open-data parsers, noise layers, quiet sites, TDOA layouts."""

import argparse
import contextlib
import io
import json
import math
from dataclasses import fields
from pathlib import Path

import numpy as np
import pytest

from sdrdsp.propagation.dem import demo_landscape, read_geotiff
from sdrdsp.rfmap import cli, model, sources

FIX = Path(__file__).resolve().parent / "fixtures" / "rfmap"


def scene():
    return cli.fixture_scene(FIX)


def test_a_transformer_kiosk_without_a_voltage_is_a_small_substation():
    def kv(**tags):
        node = {"type": "node", "lat": 46.5, "lon": 7.0, "tags": {"power": "substation", **tags}}
        return sources.parse_overpass({"elements": [node]})["lines"][0]["kv"]

    assert kv(substation="minor_distribution") == 20.0
    assert kv(substation="minor_distribution", voltage="60000") == 60.0
    assert kv() == kv(substation="distribution") == 110.0


def test_overpass_parser_sorts_features():
    p = sources.parse_overpass(json.loads((FIX / "overpass.json").read_text()))
    kinds = sorted(e["kind"] for e in p["emitters"])
    assert kinds == ["airport", "comms", "fm", "mobile", "navaid", "radar"]
    lines = {ln["kind"]: ln for ln in p["lines"]}
    assert (
        lines["power_line"]["kv"] in (380.0, 16.0) and "railway" in lines and "substation" in lines
    )
    assert not any(
        ln.get("kv") == 110.0 and len(ln["points"]) == 2 and ln["kind"] == "power_line"
        for ln in p["lines"]
    )  # fmt: skip  (the underground cable is skipped)
    assert {a["kind"] for a in p["areas"]} == {"residential", "industrial", "commercial"}
    assert sources._kv({"voltage": "abc"}) is None
    assert sources._centre({"bounds": {"minlat": 1, "maxlat": 3, "minlon": 2, "maxlon": 4}}) == (
        2,
        3,
    )
    assert sources._centre({"center": {"lat": 1, "lon": 2}}) == (1.0, 2.0)
    assert sources._mast_kind({"communication:television": "yes"}) == "tv"
    assert sources._mast_kind({"communication:dab": "yes"}) == "dab"
    assert sources._mast_kind({"communication:paging": "yes"}) == "paging"
    assert "aeroway" in sources.overpass_query(46.4, 6.9, 46.6, 7.1)


def test_lists_cells_and_wifi_counts_only():
    tx = sources.parse_transmitters((FIX / "transmitters.csv").read_text())
    assert [t["kind"] for t in tx] == ["fm", "dab", "comms"]
    assert tx[0]["eirp_dbm"] == pytest.approx(10 * math.log10(10e6) + 2.15)
    assert tx[0]["bands"][0][0] == pytest.approx(98.95e6)
    cells = sources.parse_opencellid((FIX / "opencellid.csv").read_text())
    assert len(cells) == 2 and max(c["cells"] for c in cells) == 2
    pts = sources.parse_wigle_csv((FIX / "wigle.csv").read_text())
    assert len(pts) == 120 and all(len(p) == 2 for p in pts)  # positions only


def test_wigle_api_keeps_only_totals():
    asked = []

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=0):
        asked.append(req)
        return R(
            json.dumps({"totalResults": 42, "results": [{"netid": "00:00:5e:00:00:01"}]}).encode()
        )

    out = sources.wigle_counts((46.4, 6.9, 46.6, 7.1), 2, "me", "secret", opener)
    assert len(out) == 4 and all(
        o["count"] == 42 and set(o) == {"lat", "lon", "count", "area_km2"} for o in out
    )
    assert asked[0].get_header("Authorization").startswith("Basic ")


def test_overpass_fetch_posts_the_query():
    seen = {}

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=0):
        seen["data"] = req.data
        return R(b'{"elements": []}')

    assert sources.fetch_overpass((46.4, 6.9, 46.6, 7.1), opener) == {"elements": []}
    assert b"power" in seen["data"]


def test_line_noise_ends_at_thermal_noise():
    assert model.line_noise_db("power_line", 380, 30.0, 1e9) == -200


def test_power_line_noise_follows_the_published_corona_formula():
    """CISPR TR 18-3, 5.3: E = 3.5 g + 12 r - 30 dBuV/m quasi-peak in 9 kHz, at
    0.5 MHz and 20 m, in fair weather. 15.5 kV/cm on 1.6 cm conductors: 43."""

    def field(kv, dist, freq):  # back from dB above thermal to quasi-peak dBuV/m
        fa = float(model.line_noise_db("power_line", kv, dist, freq))
        return fa + 20 * np.log10(freq / 1e6) + 10 * np.log10(9e3) - 95.5 + 10

    assert field(380, 20, 0.5e6) == pytest.approx(43.5, abs=0.5)
    assert field(380, 20, 1e6) == pytest.approx(43.5 - 5, abs=0.5)
    # The formula for the television bands (LWA memo 168) gives -7 dBuV/m at 30 MHz
    # in 120 kHz at 61 m in fair weather: -8 to +1 at 20 m in 9 kHz.
    assert -8 <= field(380, 20, 30e6) <= 1
    assert field(380, 200, 0.5e6) == pytest.approx(43.5 - 33, abs=0.5)
    assert field(380, 20, 0.5e6) > field(220, 20, 0.5e6)


def test_a_high_voltage_line_drowns_low_bands_and_nothing_else():
    rural = model.fam_db("rural", 1.8e6)
    assert model.line_noise_db("power_line", 380, 30, 1.8e6) > rural + 5
    assert model.line_noise_db("power_line", 380, 1000, 1.8e6) < rural - 20
    assert model.line_noise_db("power_line", 380, 30, 145e6) < 6
    assert model.line_noise_db("power_line", 380, 30, 1090e6) == -200


def test_polygon_and_blur_helpers():
    ring = np.array([[0, 0], [10, 0], [10, 10], [0, 10]], float)
    px, py = np.array([5.0, 15.0]), np.array([5.0, 5.0])
    assert model._inside(px, py, ring).tolist() == [True, False]
    a = np.zeros((5, 5))
    a[2, 2] = 9
    assert model._blur(a, 1)[2, 2] == pytest.approx(1.0)
    assert model._blur(a, 0) is a


def test_map_layers_tell_town_line_and_country_apart():
    m = model.build(scene(), 46.5, 7.0, 7.1e6, dem=demo_landscape(), cells=41)

    def at(lat, lon):
        return np.unravel_index(np.argmin(np.abs(m.lat - lat) + np.abs(m.lon - lon)), m.lat.shape)

    town, line, field = at(46.53, 6.97), at(46.5, 7.065), at(46.38, 7.0)
    assert m.category[town] >= 2 and m.category[field] <= 1
    assert m.noise_db[town] > m.noise_db[field] + 5
    assert m.lines_db[line] > 5 and m.lines_db[field] < m.lines_db[line]
    assert m.score[field] > m.score[town] and m.score[field] > m.score[line]
    assert m.overload_dbm.max() > -20  # under the FM tower


def test_inband_layers():
    sc = scene()
    fm = model.build(sc, 46.5, 7.0, 99.1e6, cells=21)
    assert fm.inband_dbm.max() > -40
    wifi = model.build(sc, 46.5, 7.0, 2.45e9, cells=21)
    assert wifi.wifi_per_km2.max() > 0 and wifi.inband_dbm.max() > -200


def test_suggest_and_tdoa_layout():
    m = model.build(scene(), 46.5, 7.0, 1090e6, dem=demo_landscape(), cells=41)
    sites = model.suggest(m, 4, 3000)
    assert len(sites) == 4 and sites[0]["score"] >= sites[-1]["score"]
    for a in sites:
        for b in sites:
            if a is not b:
                d = math.hypot((a["lat"] - b["lat"]) * 111e3, (a["lon"] - b["lon"]) * 76e3)
                assert d >= 2900
    lay = model.tdoa_layout(m, 3, 3000, candidates=12)
    assert len(lay["nodes"]) == 3 and lay["median_error_m"] < 500
    with pytest.raises(ValueError):
        model.tdoa_layout(m, 3, 1e6)


def test_equal_quiet_places_come_the_nearest_first(monkeypatch):
    monkeypatch.setattr(model, "at_middle", lambda m: (m.score, m.noise_db))
    m = model.build(scene(), 46.5, 7.0, 1090e6, cells=41)
    m.score[:], m.lines_high_db[:] = 1.0, 0.0
    here = np.unravel_index(np.argmin(np.hypot(m.lat - 46.5, (m.lon - 7.0) * 0.69)), m.lat.shape)
    (first,) = model.suggest(m, 1)
    assert (first["lat"], first["lon"]) == (m.lat[here], m.lon[here])
    m.lines_high_db[here] = 30.0  # a line passes there
    assert model.suggest(m, 1)[0]["lines_high_db"] == 0.0


def test_demo_with_and_without_fixtures(monkeypatch):
    assert cli.demo()["ok"]
    monkeypatch.setattr(cli, "DEMO_FIXTURES", Path("/nonexistent"))
    assert cli.demo()["ok"]


class Args:
    def __init__(self, **kw):
        d = dict(
            action="demo", inputs=[], lat=46.5, lon=7.0, dir=None, freq="145M", radius="12k", cells=25,
            terrain=False, dem=None, fetch=False, count=3, min_sep=2000.0, layer="score", svg=None,
            tif=None, tiles=2, nodes=3, sigma_ns=30.0, toml=None, replace=False,
        )  # fmt: skip
        d.update(kw)
        self.__dict__.update(d)


def test_cli_exports_all_rf_layers_including_inband(tmp_path):
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers())
    layers = {f.name for f in fields(model.RFMap)} - {
        "lat",
        "lon",
        "freq",
        "category",
        "cell_m",
        "centre",
        "around",  # a part of noise_db, for the readings
    }
    for layer in layers:
        assert parser.parse_args(["rfmap", "map", "--layer", layer]).layer == layer

    folder = str(tmp_path / "ctx")
    inputs = ["transmitters", str(FIX / "transmitters.csv")]
    assert cli.cmd_rfmap(Args(action="import", dir=folder, inputs=inputs)) == 0
    svg, tif = tmp_path / "fm.svg", tmp_path / "fm.tif"
    args = parser.parse_args(
        [
            "rfmap",
            "map",
            "--dir",
            folder,
            "--lat",
            "46.5",
            "--lon",
            "7",
            "--freq",
            "99.1M",
            "--cells",
            "21",
            "--layer",
            "inband_dbm",
            "--svg",
            str(svg),
            "--tif",
            str(tif),
        ]
    )
    assert cli.cmd_rfmap(args) == 0
    assert "inband_dbm:" in svg.read_text()
    grid = read_geotiff(tif).data
    expected = model.build(cli.load_scene(Path(folder) / "rfmap"), 46.5, 7.0, 99.1e6, cells=21)
    assert expected.inband_dbm.max() > -40
    np.testing.assert_allclose(grid, expected.inband_dbm, rtol=1e-6)


def test_cli_import_map_sites_tdoa(tmp_path, capsys, monkeypatch):
    d = str(tmp_path / "ctx")
    assert cli.cmd_rfmap(Args(action="map", dir=d)) == 2  # nothing imported yet
    for kind, name in (("overpass", "overpass.json"), ("transmitters", "transmitters.csv"),
                       ("opencellid", "opencellid.csv"), ("wigle", "wigle.csv")):  # fmt: skip
        assert cli.cmd_rfmap(Args(action="import", dir=d, inputs=[kind, str(FIX / name)])) == 0
    wifi = json.loads((tmp_path / "ctx" / "rfmap" / "wifi.json").read_text())
    assert (
        all(set(w) == {"lat", "lon", "count"} for w in wifi)
        and sum(w["count"] for w in wifi) == 120
    )
    assert cli.cmd_rfmap(Args(action="import", dir=d, inputs=["nope", str(FIX / "wigle.csv")])) == 2
    assert cli.cmd_rfmap(Args(action="import", dir=d, inputs=["wigle"])) == 2
    svg, tif = tmp_path / "m.svg", tmp_path / "m.tif"
    assert (
        cli.cmd_rfmap(Args(action="map", dir=d, svg=str(svg), tif=str(tif), layer="noise_db")) == 0
    )
    out = json.loads(capsys.readouterr().out)
    g = read_geotiff(tif)
    assert svg.read_text().startswith("<svg") and g.data.shape == (25, 25)
    # The 12 km map radius gives 1 km cells in both directions at the site.
    assert g.lat0 - 12 * g.dlat == pytest.approx(46.5)
    assert g.lon0 + 12 * g.dlon == pytest.approx(7.0)
    assert g.dlat * 111_200 == pytest.approx(1000)
    assert g.dlon * 111_200 * math.cos(math.radians(46.5)) == pytest.approx(1000)
    assert out["environment_cells"]["residential"] > 0
    assert cli.cmd_rfmap(Args(action="sites", dir=d)) == 0
    assert len(json.loads(capsys.readouterr().out)["sites"]) == 3
    toml = tmp_path / "nodes.toml"
    assert cli.cmd_rfmap(Args(action="tdoa", dir=d, toml=str(toml), min_sep=3000)) == 0
    capsys.readouterr()
    import tomllib

    nodes = tomllib.loads(toml.read_text())["nodes"]
    assert len(nodes) == 3 and all({"lat", "lon", "alt"} <= set(n) for n in nodes.values())
    monkeypatch.setenv("SDRDSP_DEM", str(tmp_path / "dem"))
    assert cli.cmd_rfmap(Args(action="sites", dir=d, terrain=True)) == 0
    capsys.readouterr()


def test_cli_fetch_and_wigle_api(tmp_path, capsys, monkeypatch):
    d = str(tmp_path / "ctx")
    monkeypatch.setattr(
        cli.sources, "fetch_overpass", lambda bbox: json.loads((FIX / "overpass.json").read_text())
    )
    assert cli.cmd_rfmap(Args(action="fetch", dir=d)) == 0
    assert json.loads(capsys.readouterr().out)["emitters"] == 6
    monkeypatch.delenv("WIGLE_API_NAME", raising=False)
    assert cli.cmd_rfmap(Args(action="wigle-api", dir=d)) == 2
    monkeypatch.setenv("WIGLE_API_NAME", "me")
    monkeypatch.setenv("WIGLE_API_TOKEN", "t")
    monkeypatch.setattr(
        cli.sources.urllib.request,
        "urlopen",
        lambda req, timeout: contextlib.nullcontext(io.BytesIO(b'{"totalResults": 9}')),
    )
    assert cli.cmd_rfmap(Args(action="wigle-api", dir=d)) == 0
    assert json.loads(capsys.readouterr().out)["networks"] == 4 * 9
    assert cli.cmd_rfmap(Args(action="demo")) == 0


def test_overpass_retries_when_busy(monkeypatch):
    import urllib.error

    calls = []

    class R(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout=0):
        calls.append(req.full_url)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 502, "Bad Gateway", {}, None)
        return R(b'{"elements": [1]}')

    monkeypatch.setenv("SDRDSP_OVERPASS", "https://overpass.example/api/interpreter")
    assert sources.fetch_overpass((0, 0, 1, 1), opener, pause=0)["elements"] == [1]
    assert calls == ["https://overpass.example/api/interpreter"] * 2

    def forbidden(req, timeout=0):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    with pytest.raises(urllib.error.HTTPError):
        sources.fetch_overpass((0, 0, 1, 1), forbidden, pause=0)

"""Terrain, path loss, refractivity, ionosphere and the TX-window planner."""

import argparse
import io
import json
import math
import struct
import tomllib
import zlib
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import site
from sdrdsp.context.store import Store
from sdrdsp.propagation import cli, countrybands, dem, hf, loss, terrain, tropo, windows

COUNTRY_FILES = sorted((countrybands.COUNTRIES / "data").glob("*.toml"))
FIX = Path(__file__).resolve().parent / "fixtures" / "context"


# ------------------------------------------------------------------ DEM files


def write_hgt(folder: Path, lat: int, lon: int, fn, n: int = 121) -> Path:
    lats = lat + 1 - np.arange(n) / (n - 1)
    lons = lon + np.arange(n) / (n - 1)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    h = fn(LA, LO).astype(">i2")
    h[0, 0] = -32768  # a void
    p = folder / dem.hgt_name(lat, lon)
    h.tofile(p)
    return p


def write_tiled_tiff(path: Path, data: np.ndarray, north: float, west: float, step: float, tile=16):
    """Big-endian, tiled, int16, Deflate with horizontal predictor 2, pixel-is-area."""
    h, w = data.shape
    tiles = []
    for r0 in range(0, h, tile):
        for c0 in range(0, w, tile):
            t = np.zeros((tile, tile), ">i2")
            blk = data[r0 : r0 + tile, c0 : c0 + tile]
            t[: blk.shape[0], : blk.shape[1]] = blk
            d = np.diff(t.astype(np.int32), axis=1, prepend=0).astype(">i2")
            tiles.append(zlib.compress(d.tobytes()))
    entries = [
        (256, 3, [w]), (257, 3, [h]), (258, 3, [16]), (259, 3, [8]), (277, 3, [1]),
        (317, 3, [2]), (322, 3, [tile]), (323, 3, [tile]), (324, 4, [0] * len(tiles)),
        (325, 4, [len(t) for t in tiles]), (339, 3, [2]),
        (33550, 12, [step, step, 0.0]), (33922, 12, [0.0, 0.0, 0.0, west, north, 0.0]),
        (34735, 3, [1, 1, 0, 1, 1025, 0, 1, 1]), (42113, 2, "-32768"),
    ]  # fmt: skip
    fmt = {3: "H", 4: "I", 12: "d"}
    base = 8 + 2 + 12 * len(entries) + 4
    extra = io.BytesIO()
    payloads = []
    for _tag, typ, vals in entries:
        payloads.append(
            vals.encode() + b"\0" if typ == 2 else struct.pack(">" + fmt[typ] * len(vals), *vals)
        )
    extra_size = sum((len(p) + 1) & ~1 for p in payloads if len(p) > 4)
    pos = base + extra_size
    offsets = []
    for t in tiles:
        offsets.append(pos)
        pos += len(t)
    ifd = io.BytesIO()
    ifd.write(struct.pack(">H", len(entries)))
    for (tag, typ, vals), payload in zip(entries, payloads, strict=True):
        if tag == 324:
            payload = struct.pack(">" + "I" * len(offsets), *offsets)
        count = len(payload) if typ == 2 else len(vals)
        if len(payload) <= 4:
            ifd.write(struct.pack(">HHI", tag, typ, count) + payload.ljust(4, b"\0"))
        else:
            ifd.write(struct.pack(">HHII", tag, typ, count, base + extra.tell()))
            extra.write(payload)
            if extra.tell() % 2:
                extra.write(b"\0")
    ifd.write(b"\0\0\0\0")
    path.write_bytes(
        b"MM\0*" + struct.pack(">I", 8) + ifd.getvalue() + extra.getvalue() + b"".join(tiles)
    )
    return path


def slope(LA, LO):
    return 400 + (LA - 46) * 1000 + (LO - 7) * 500


def test_hgt_reader_and_dem_lookup(tmp_path):
    write_hgt(tmp_path, 46, 7, slope)
    g = dem.read_hgt(tmp_path / "N46E007.hgt")
    assert g.lat0 == 47.0 and g.lon0 == 7.0
    assert np.isnan(g.data[0, 0])
    d = dem.DEM(tmp_path)
    h = d.height([46.5, 46.25], [7.5, 7.75])
    assert h == pytest.approx([400 + 500 + 250, 400 + 250 + 375], abs=1)
    # No tile and no fetch: sea level.
    assert d.height(10.5, 10.5)[0] == 0.0
    with pytest.raises(ValueError):
        bad = tmp_path / "N01E001.hgt"
        np.zeros(10, ">i2").tofile(bad)
        dem.read_hgt(bad)


def test_geotiff_roundtrip_and_tiled_bigendian(tmp_path):
    data = (np.arange(30 * 40, dtype=np.float32).reshape(30, 40) % 97) * 3.5
    p = dem.write_geotiff(tmp_path / "a.tif", data, 47.0, 7.0, 0.01)
    g = dem.read_geotiff(p)
    assert (
        np.allclose(g.data, data)
        and g.lat0 == pytest.approx(46.995)
        and g.lon0 == pytest.approx(7.005)
    )
    ints = (np.arange(37 * 45).reshape(37, 45) % 300 + 200).astype(np.int16)
    ints[3, 4] = -32768
    q = write_tiled_tiff(tmp_path / "b.tif", ints, 47.0, 7.0, 0.01)
    g2 = dem.read_geotiff(q)
    assert np.isnan(g2.data[3, 4])
    good = ~np.isnan(g2.data)
    assert np.array_equal(g2.data[good], ints.astype(np.float32)[good])
    assert g2.sample(np.array([47.0 - 0.005]), np.array([7.005]))[0] == pytest.approx(200, abs=1e-3)


def test_geotiff_rejects_what_it_cannot_read(tmp_path):
    p = tmp_path / "x.tif"
    p.write_bytes(b"GIF89a....")
    with pytest.raises(ValueError):
        dem.read_geotiff(p)


def test_dem_downloads_copernicus_tiles_once(tmp_path):
    tile = dem.write_geotiff(
        tmp_path / "src.tif", np.full((11, 11), 1234.0, np.float32), 47.0, 7.0, 0.1
    )
    calls = []

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(url, timeout=0):
        calls.append(url)
        if "N46_00_E007" in url:
            return Resp(tile.read_bytes())
        raise OSError("404")

    d = dem.DEM(tmp_path / "dem", fetch=True, opener=opener, cache=1)
    assert d.height(46.5, 7.5)[0] == pytest.approx(1234.0)
    assert d.height(46.6, 7.4)[0] == pytest.approx(1234.0)
    assert d.height(45.5, 7.5)[0] == 0.0  # 404: sea or missing tile
    assert d.height(46.5, 7.5)[0] == pytest.approx(1234.0)  # re-read from disk, not downloaded
    assert sum("N46_00_E007" in c for c in calls) == 1
    assert dem.copernicus_name(-1, -10, 90) == "Copernicus_DSM_COG_30_S01_00_W010_00_DEM"
    assert dem.hgt_name(-1, -10) == "S01W010.hgt"


# ------------------------------------------------------------------ terrain and loss


def test_great_circle_helpers():
    d = terrain.distance_m(46.5, 7.0, 46.5, 8.0)
    assert d == pytest.approx(76_630, rel=0.01)
    assert terrain.bearing_deg(46.5, 7.0, 47.5, 7.0) == pytest.approx(0.0, abs=1e-6)
    lat, lon = terrain.destination(46.5, 7.0, 90.0, 10_000.0)
    assert terrain.distance_m(46.5, 7.0, lat, lon) == pytest.approx(10_000, rel=1e-6)
    la, _lo = terrain.gc_points((46.5, 7.0), (46.5, 7.0), 3)
    assert np.all(la == 46.5)


def test_free_space_and_knife_edge_reference_values():
    assert float(loss.fspl_db(1000, 100e6)) == pytest.approx(72.45, abs=0.05)
    assert float(loss.knife_edge_db(0.0)) == pytest.approx(6.0, abs=0.1)  # grazing: -6 dB
    assert float(loss.knife_edge_db(-0.8)) == 0.0
    assert float(loss.knife_edge_db(2.4)) == pytest.approx(20.5, abs=0.3)


def test_two_ray_and_troposcatter():
    assert loss.two_ray_db(10_000, 10, 10, 145e6, gamma=0) == pytest.approx(0.0, abs=1e-9)
    # Very low antennas over flat ground cancel strongly.
    assert loss.two_ray_db(10_000, 2, 2, 145e6) > 20
    near = loss.troposcatter_db(100e3, 1e9)
    far = loss.troposcatter_db(300e3, 1e9)
    assert far > near > 150
    assert loss.troposcatter_db(200e3, 1e9, p=1.0) < loss.troposcatter_db(200e3, 1e9, p=50.0)


def test_paths_over_the_demo_landscape():
    d = dem.demo_landscape()
    a = (46.5, 7.0, 10.0)
    clear = terrain.profile(d, a, (46.52, 7.02, 30.0))
    c = terrain.clearance(clear, 145e6)
    assert c.line_of_sight and c.fresnel_ratio > 0
    ridge = terrain.profile(d, a, (46.5, 7.25, 10.0))
    lr = loss.path_loss(ridge, 145e6)
    assert not lr.line_of_sight and lr.mode == "diffraction" and lr.edges
    # Super-refraction (larger k) lowers the bulge and the loss.
    assert loss.path_loss(ridge, 145e6, k=4.0).diffraction_db <= lr.diffraction_db
    assert terrain.clearance(ridge, 145e6).worst_m < 0


def test_viewshed_horizon_and_reflectors():
    d = dem.demo_landscape()
    _LA, _LO, vis = terrain.viewshed(d, (46.5, 7.0, 10.0), radius=12_000, cells=31)
    assert vis[15, 15] and 0.05 < vis.mean() < 0.95
    # Behind the ridge to the east is hidden.
    assert not vis[15, -1]
    _az, el = terrain.horizon(d, (46.5, 7.0, 10.0), azimuths=[90, 270], radius=20_000)
    assert el[0] > 3 > el[1]
    refl = loss.reflectors(
        d, (46.5, 7.0, 10.0), (46.53, 7.05, 10.0), 145e6, radius=10_000, cells=31
    )
    assert refl and all(r.excess_delay_us > 1 for r in refl)
    assert refl == sorted(refl, key=lambda r: -r.relative_db)


# ------------------------------------------------------------------ troposphere


def test_refractivity_reference_and_classes():
    assert tropo.refractivity(1013.25, 15.0, 60.0) == pytest.approx(318.7, abs=1.0)
    assert tropo.k_factor(-39.2) == pytest.approx(1.333, abs=0.01)
    assert tropo.k_factor(-157) == math.inf
    assert [tropo.classify(g) for g in (10, -40, -100, -200)] == [
        "sub-refractive", "normal", "super-refractive", "ducting",
    ]  # fmt: skip


def test_ducts_from_a_sounding():
    h = [0, 100, 200, 300, 500]
    n = [330, 320, 280, 278, 270]  # a sharp drop between 100 and 200 m
    ducts = tropo.ducts(h, n)
    assert len(ducts) == 1
    d = ducts[0]
    assert d.top_m == 200 and d.thickness_m > 100 and 100e6 < d.min_freq_hz < 3e9


def test_open_meteo_fixture_has_a_night_duct():
    rows = tropo.from_open_meteo(json.loads((FIX / "open-meteo.json").read_text()))
    assert len(rows) == 48
    night = [r for r in rows if r["time"].startswith("2026-12-14T0")]
    assert all(r["state"] == "ducting" for r in night[:8])
    assert night[2]["ducts"] and night[2]["ducts"][0]["min_freq_hz"] < 435e6
    assert rows[0]["state"] == "normal"
    assert tropo.from_open_meteo({"hourly": {"time": ["2026-01-01T00:00"]}}) == []


# ------------------------------------------------------------------ ionosphere


def test_ionosphere_model_shape():
    assert hf.ssn_from_flux(63.7) == pytest.approx(0.0, abs=1e-6)
    assert hf.ssn_from_flux(150) == pytest.approx(108, abs=5)
    noon = datetime(2026, 3, 20, 12, 0, tzinfo=UTC)
    assert hf.solar_cos_zenith(0.0, 0.0, noon) > 0.99
    night = datetime(2026, 12, 14, 0, 0, tzinfo=UTC)
    day = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
    assert hf.fof2(46.5, 7.0, day, 100) > hf.fof2(46.5, 7.0, night, 100)
    assert hf.fof2(46.5, 7.0, day, 100, kp=8) < hf.fof2(46.5, 7.0, day, 100)
    assert hf.hops(500) == 1 and hf.hops(8000) >= 2
    assert hf.muf(8.0, 3000) > hf.muf(8.0, 500) > 8.0
    assert hf.luf(-0.5, 100, 1500) == 0.5
    assert hf.luf(0.9, 100, 1500, xray_wm2=1e-4) > hf.luf(0.9, 100, 1500)
    measured = hf.path_ionosphere(46.5, 7.0, 1500, day, 150, measured_fof2=5.0)
    assert measured.fof2_mhz == 5.0
    summer = datetime(2026, 6, 21, 12, tzinfo=UTC)
    assert hf.fof2(-30, 150, summer, 100) > 0


# ------------------------------------------------------------------ planner


def test_planner_modes_and_reasons():
    bands = windows.load_bands()
    names = [b.name for b in bands]
    assert "2 m" in names and "20 m" in names and bands[0].centre_mhz < 2
    t = datetime(2026, 6, 20, 10, tzinfo=UTC)
    cond = windows.Conditions(
        f107=180,
        kp=[(datetime(2026, 6, 20, tzinfo=UTC), 7.3)],
        xray=[(datetime(2026, 6, 20, 9, tzinfo=UTC), 2e-4)],
        tropo=[
            {
                "time": "2026-06-20T10:00",
                "state": "ducting",
                "gradient_per_km": -200,
                "steepest_per_km": -220,
                "ducts": [],
                "pressure_hpa": 1030,
            }
        ],
    )
    rows = {w.band: w for w in windows.plan(46.5, 7.0, t, 1, cond)}
    assert any("X-ray flare X2.0" in r for r in rows["20 m"].reasons)
    assert any("geomagnetic storm" in r for r in rows["20 m"].reasons)
    assert "sporadic E" in rows["6 m"].modes
    assert "aurora" in rows["2 m"].modes
    south = {w.band: w for w in windows.plan(-41.3, 174.8, t, 1, cond)}  # aurora australis
    for found, pole in ((rows, "north"), (south, "south")):
        assert any(f"scatter to the {pole}" in r for r in found["2 m"].reasons)
    assert "tropo" in rows["70 cm"].modes
    # Quiet winter night: no Es, a meteor shower, super-refraction, high pressure.
    t2 = datetime(2026, 12, 14, 3, tzinfo=UTC)
    tro = [
        {
            "time": "2026-12-14T03:00",
            "state": "super-refractive",
            "gradient_per_km": -90,
            "ducts": [],
        },
        {
            "time": "2026-12-14T09:00",
            "state": "normal",
            "gradient_per_km": -40,
            "ducts": [],
            "pressure_hpa": 1032,
        },
    ]
    rows = {
        w.band: w for w in windows.plan(46.5, 7.0, t2, 1, windows.Conditions(f107=70, tropo=tro))
    }
    assert "meteor scatter" in rows["2 m"].modes and "tropo" in rows["2 m"].modes
    assert rows["23 cm"].modes == ["tropo"]
    later = {w.band: w for w in windows.plan(46.5, 7.0, datetime(2026, 12, 14, 9, tzinfo=UTC), 1,
                                             windows.Conditions(tropo=tro))}  # fmt: skip
    assert any("high pressure" in r for r in later["23 cm"].reasons)
    lone = {w.band: w for w in windows.plan(46.5, 7.0, datetime(2026, 3, 1, 3, tzinfo=UTC), 1)}
    assert lone["23 cm"].reasons == ["line of sight and diffraction only"]
    assert any(r.startswith("closed") for r in lone["10 m"].reasons)


def test_shower_calendar_and_es_prior():
    assert windows.shower_activity(datetime(2026, 8, 12).date())[0] == "Perseids"
    assert windows.shower_activity(datetime(2027, 1, 2).date())[0] == "Quadrantids"
    assert windows.shower_activity(datetime(2026, 3, 10).date()) == (None, 0.0)
    june = datetime(2026, 6, 15, 10, tzinfo=UTC)
    assert windows.es_prior(june, 46.5, 7.0) > windows.es_prior(
        datetime(2026, 3, 15, 10, tzinfo=UTC), 46.5, 7.0
    )
    assert windows.es_prior(datetime(2026, 12, 15, 10, tzinfo=UTC), -33, 151) > 0.5
    assert windows._flare_class(3e-6) == "C3.0" and windows._flare_class(1e-9) == "A"


def test_best_merges_contiguous_hours():
    t = datetime(2026, 12, 14, tzinfo=UTC)
    rows = windows.plan(46.5, 7.0, t, 24, windows.Conditions(f107=150))
    spans = windows.best(rows, 0.5)
    assert spans and all(s["peak"] >= 0.5 for s in spans)
    assert spans == sorted(spans, key=lambda s: (-s["peak"], s["from"]))


# --------------------------------------------------------- bands by country


def _edges(country) -> dict:
    return {b.name: b.edges_mhz for b in windows.country_bands(country).bands}


def test_swiss_bands_are_the_planners_own_list():
    """A Swiss box gets the same advice as before there were country files, and 4 m."""
    own = {b.name: (b.low, b.high, b.kind) for b in windows.load_bands()}
    swiss = {b.name: (b.low, b.high, b.kind) for b in windows.country_bands("CH").bands}
    assert swiss.pop("4 m") == (70e6, 70.5e6, "vhf")
    assert swiss == own and list(swiss) == list(own)
    assert not {"1.25 m", "33 cm", "4 m"} & set(own)
    nobody = windows.country_bands(None)
    assert nobody.bands == windows.load_bands() and nobody.as_dict() == {}


def test_country_edges():
    us, fr, it = _edges("us"), _edges("FR"), _edges("IT")
    assert us["80 m"] == [[3.5, 4.0]] and us["40 m"] == [[7.0, 7.3]] and us["2 m"] == [[144, 148]]
    assert len(us["60 m"]) == 5 and us["1.25 m"] == [[222, 225]] and us["33 cm"] == [[902, 928]]
    assert fr["160 m"] == [[1.81, 1.85]] and "33 cm" not in fr
    assert it["70 cm"] == [[430, 434], [435, 438]]
    assert _edges("PR") == us and _edges("JE") == _edges("GB")  # places a file covers


def test_two_countries_give_what_both_allow():
    both = windows.country_bands("US, IT")
    edges = {b.name: b.edges_mhz for b in both.bands}
    assert edges["2 m"] == [[144, 145.8]] and edges["160 m"] == [[1.83, 1.85]]
    assert edges["60 m"] == [[5.3515, 5.3665]] and "33 cm" not in edges
    assert both.as_dict()["rules"] == "United States and Italy"
    assert countrybands.common([(1, 3), (5, 9)], [(2, 6), (8, 10)]) == ((2, 3), (5, 6), (8, 9))


def test_unknown_country_uses_its_itu_region_and_says_so():
    mexico, japan, poland = (windows.country_bands(c) for c in ("MX", "JP", "PL"))
    assert "No band data for MX" in mexico.notes[0] and "ITU Region 2" in mexico.notes[0]
    assert _edges("MX")["2 m"] == [[144, 148]] and _edges("MX")["33 cm"] == [[902, 928]]
    assert japan.names == ["ITU Region 3"] and _edges("JP")["80 m"] == [[3.5, 3.9]]
    assert poland.names == ["ITU Region 1"] and poland.notes
    assert windows.country_bands("ITU3").notes == [] and _edges("ITU3") == _edges("JP")
    for bad in ("Swiss", "C1", "ITU4", "../x"):
        with pytest.raises(ValueError, match="ISO code"):
            windows.country_bands(bad)


@pytest.mark.parametrize("path", COUNTRY_FILES, ids=lambda p: p.stem)
def test_every_country_file_gives_the_planner_bands(path):
    code = path.stem.upper()
    here = windows.country_bands(code)
    assert {"80 m", "40 m", "20 m", "2 m", "70 cm"} <= {b.name for b in here.bands}
    assert here.country == code and not here.notes
    own = {b.name: b for b in windows.load_bands(elsewhere=True)}
    for b in here.bands:
        assert b.low == b.segments[0][0] and b.high == b.segments[-1][1]
        assert b.kind == own[b.name].kind and b.low < own[b.name].high and b.high > own[b.name].low
    itu = tomllib.loads(path.read_text(encoding="utf-8"))["itu_region"]
    assert itu == countrybands.region_of(code)


def _names(country) -> set:
    return {b.name for b in windows.country_bands(country).bands}


def test_four_metres_where_a_country_opens_it():
    assert _edges("CH")["4 m"] == [[70.0, 70.0375], [70.1125, 70.5]]  # in two pieces
    assert _edges("GB")["4 m"] == [[70.0, 70.5]] and _edges("ES")["4 m"] == [[70.15, 70.25]]
    for country in ("FR", "US", "AT", "IT", "JP", None):
        assert "4 m" not in _names(country)
    poland = windows.country_bands("PL")  # no file: the table of the region has it, and a note
    assert "4 m" in {b.name for b in poland.bands} and "may allow less" in poland.notes[0]
    band = [b for b in windows.country_bands("GB").bands if b.name in ("6 m", "4 m", "2 m")]

    def look(when, **cond):
        rows = windows.plan(51.5, 0.0, when, 1, windows.Conditions(**cond), band)
        return {w.band: w for w in rows}

    june = datetime(2026, 6, 20, 10, tzinfo=UTC)  # sporadic E: less often than on 6 m
    got = look(june)
    assert got["6 m"].score > got["4 m"].score > got["2 m"].score > 0
    assert "4 m opens less often than 6 m" in " ".join(got["4 m"].reasons)
    assert not any("6 m" in r and "4 m" not in r for r in got["4 m"].reasons)
    november = datetime(2026, 11, 5, 10, tzinfo=UTC)
    assert look(november)["4 m"].modes == []
    storm = look(november, kp=[(november, 6.3)])
    assert storm["4 m"].modes == ["aurora"] and storm["2 m"].modes == []


def test_only_the_bands_of_the_licence_class():
    """HB3 has no 40 m; every class of the country counts only where none is named."""
    novice, full, unnamed = (windows.country_bands(c) for c in ("CH-HB3", "ch-hb9", "CH"))
    assert _names("CH-HB3") == {"160 m", "80 m", "15 m", "10 m", "2 m", "70 cm"}
    assert {"40 m", "6 m", "4 m"} <= _names("CH-HB9")
    assert novice.as_dict()["classes"] == "licence class HB3"
    assert full.as_dict()["classes"] == "licence class HB9" and full.country == "CH-HB9"
    assert unnamed.as_dict()["classes"] == "all licence classes (HB9, HB3)"
    assert _edges("US-TECHNICIAN")["10 m"] == [[28.0, 28.5]]
    wrong = windows.country_bands("CH-HB2")  # a slip in the stations file: said, and all count
    assert wrong.bands == unnamed.bands and "HB2 is no licence class" in wrong.notes[0]
    assert windows.country_bands("MX-BASIC").classes == "licence classes not known"


def test_a_visitor_has_the_class_the_country_gives():
    guest = windows.country_bands("CH-HB3,DE")
    assert guest.classes == "licence class HB3, in Germany as class E" and guest.bands
    refused = windows.country_bands("CH-HB3,FR")  # France takes no novices
    assert refused.bands == [] and "France does not recognise CH-HB3" in refused.notes[0]
    assert windows.country_bands("CH-HB9,FR").classes.endswith("in France as class HAREC")
    assert windows.country_bands("CH,FR").classes == "all licence classes"


@pytest.mark.parametrize(
    "country, cls, call, want",
    [
        ("CH", "HB3", None, "CH-HB3"),
        ("ch", "ch-hb9", "HB3YYY", "CH-HB9"),  # what is written wins over the call
        ("CH", None, "HB3YYY", "CH-HB3"),
        ("GB", "", "M7ABC", "GB-FOUNDATION"),
        ("JE", None, "MJ7ABC", "JE-FOUNDATION"),
        ("AT", 4, "OE1ABC", "AT-4"),  # YAML reads a bare 4 as a number
        ("AT", None, "OE1ABC", "AT"),  # the call does not show the class
        ("US", None, "W1AW", "US"),
        ("CH", None, "DO1ABC", "CH"),  # a German call says nothing about a Swiss class
        ("NL", None, "PA1ABC", "NL-F"),
        (None, "HB9", "HB9XYZ", None),
    ],
)
def test_class_of_the_licence(country, cls, call, want):
    assert countrybands.licence(country, cls, call) == want


def test_a_typed_country_or_class_must_exist():
    assert countrybands.check("ch-hb3,FR") and countrybands.check("ITU2")
    for bad, why in (("CH-HB2", "HB9, HB3"), ("DK-FULL", "no licence classes"), ("XYZ", "ISO")):
        with pytest.raises(ValueError, match=why):
            countrybands.check(bad)


def test_a_band_that_is_not_allowed_drops_out_of_the_advice():
    t = datetime(2026, 6, 21, tzinfo=UTC)
    only = [b for b in windows.country_bands("CH").bands if b.name == "20 m"]
    assert {w.band for w in windows.plan(46.5, 7.0, t, 2, bands=only)} == {"20 m"}
    assert windows.plan(46.5, 7.0, t, 2, bands=[]) == []  # nothing in common: no advice


def test_country_comes_from_the_licence_in_the_stations_file(tmp_path):
    f = tmp_path / "stations.yaml"
    assert site.country(f) is None
    for text, want in (
        ("licence: {country: fr, callsign: F4ABC}", "FR"),
        ("licence: {country: NO}", "NO"),  # YAML reads it as false
        ("licence: {callsign: X}", None),
        ("licence: [", None),
        ("regions: [CH]", None),
    ):
        f.write_text(text)
        assert site.country(f) == want
    for text, want in (
        ("licence: {country: CH, class: HB3}", "CH-HB3"),
        ("licence: {country: CH, callsign: HB3YYY}", "CH-HB3"),
        ("licence: {country: CH}", "CH"),
        ("licence: {class: HB3}", None),
        ("licence: [", None),
    ):
        f.write_text(text)
        assert site.licence(f) == want


def test_units_of_the_stations_file(tmp_path):
    f = tmp_path / "stations.yaml"
    assert site.units(f) == "km"
    for text, want in (
        ("licence: {country: us, callsign: W1XYZ}", "miles"),
        ("licence: {country: JE}", "miles"),
        ("licence: {country: FR}", "km"),
        ("units: miles", "miles"),
        ("units: km\nlicence: {country: GB}", "km"),
        ("units: furlongs\nlicence: {country: GB}", "miles"),  # sdrbox check refuses it
        ("units: [", "km"),
    ):
        f.write_text(text)
        assert site.units(f) == want


def test_the_stations_file_that_sdrbox_runs_with(tmp_path, monkeypatch):
    f = tmp_path / "other.yaml"
    f.write_text("location: {lat: 46.5, lon: 7.0}\nlicence: {country: GB, callsign: M7ABC}\n")
    assert site.saved() is None and site.country() is None  # not of the computer it runs on
    monkeypatch.setenv("SDRBOX_STATIONS", str(f))
    assert site.saved() == site.from_stations() == site.resolve() == (46.5, 7.0)
    assert (site.country(), site.licence(), site.units()) == ("GB", "GB-FOUNDATION", "miles")
    assert site.listening() == "CH"  # where it stands


def test_place_by_locator(capsys):
    import argparse

    p = argparse.ArgumentParser()
    site.add_arguments(p)
    at = p.parse_args(["--locator", "JN37"])
    assert (at.lat, at.lon) == pytest.approx((47.5, 7.0))
    at = p.parse_args(["--locator", "jn36bf"])
    assert (at.lat, at.lon) == pytest.approx((46.2292, 6.125), abs=1e-3)
    assert p.parse_args([]).lat is None
    for bad, why in (
        (["--locator", "JN3"], "bad locator"),
        (["--locator", "JN36zz"], "bad locator"),
        (["--locator", "JN37", "--lat", "46"], "not both"),
        (["--lat", "46", "--lon", "7", "--locator", "JN37"], "not both"),
    ):
        with pytest.raises(SystemExit):
            p.parse_args(bad)
        assert why in capsys.readouterr().err


# ------------------------------------------------------------------ CLI


class Args:
    def __init__(self, **kw):
        d = dict(
            action="demo", points=[], lat=46.5, lon=7.0, freq="145M", agl=10.0, target_agl=2.0,
            dem=None, fetch=False, res=30, demo_terrain=True, k=4 / 3, time_pct=50.0, step=60.0,
            radius=None, cells=21, svg=None, tif=None, context=None, hours=12,
            start="2026-12-14T00:00Z", f107=None, kp=None, use_ionosonde=False, min_score=0.5, all=False,
            country="CH",
        )  # fmt: skip
        d.update(kw)
        self.__dict__.update(d)


def test_cli_demo_profile_svg(tmp_path, capsys):
    assert cli.cmd_prop(Args()) == 0
    assert json.loads(capsys.readouterr().out)["ok"]
    svg = tmp_path / "p.svg"
    assert (
        cli.cmd_prop(Args(action="profile", points=["46.5,7.0,10", "46.5,7.25"], svg=str(svg))) == 0
    )
    out = json.loads(capsys.readouterr().out)
    assert out["mode"] == "diffraction" and svg.read_text().startswith("<svg")
    assert cli.cmd_prop(Args(action="profile", points=["46.5,7.0"])) == 2
    with pytest.raises(ValueError):
        cli.parse_point("46.5")


def test_cli_horizon_viewshed_reflectors(tmp_path, capsys):
    assert cli.cmd_prop(Args(action="horizon", radius="10k")) == 0
    assert len(json.loads(capsys.readouterr().out)["azimuth_deg"]) == 72
    tif = tmp_path / "v.tif"
    assert cli.cmd_prop(Args(action="viewshed", radius="8000", tif=str(tif))) == 0
    capsys.readouterr()
    g = dem.read_geotiff(tif)
    assert g.data.shape == (21, 21) and g.lat0 == pytest.approx(46.5 + 8000 / 111_200, abs=1e-6)
    lat, lon = terrain.grid_around(46.5, 7.0, 8000, 21)
    np.testing.assert_allclose(g.lat0 - np.arange(21) * g.dlat, lat[:, 0], atol=1e-10, rtol=0)
    np.testing.assert_allclose(g.lon0 + np.arange(21) * g.dlon, lon[0], atol=1e-10, rtol=0)
    assert (
        cli.cmd_prop(Args(action="reflectors", points=["46.5,7.0", "46.53,7.05"], radius="10k"))
        == 0
    )
    assert "reflectors" in json.loads(capsys.readouterr().out)


def test_latest_ionosonde_used_for_summary_and_windows(tmp_path):
    from sdrdsp.context.cli import summary

    store = Store(tmp_path)
    observation = {"kind": "ionosonde", "t": "2026-12-14T00:00:00Z"}
    store.add([
        {**observation, "station": "old", "t": "2026-12-13T00:00:00Z", "distance_km": 5, "fof2": 3.0},
        {**observation, "station": "far", "distance_km": 600, "fof2": 5.0},
        {**observation, "station": "near", "distance_km": 20, "fof2": 4.0},
    ])  # fmt: skip
    obs = summary(store, 46.5, 7.0, now=datetime(2026, 12, 14, tzinfo=UTC))
    assert obs["ionosonde"]["station"] == "near"
    assert cli._conditions(Args(context=tmp_path, use_ionosonde=True)).fof2 == 4.0


def test_cli_tropo_and_windows_from_store(tmp_path, capsys):
    store = Store(tmp_path / "ctx")
    store.save_raw("weather", json.loads((FIX / "open-meteo.json").read_text()))
    store.add([
        {"kind": "f107", "t": "2026-12-13T20:00:00Z", "value": 150.0, "source": "x"},
        {"kind": "kp", "t": "2026-12-14T00:00:00Z", "value": 3.0, "source": "x"},
        {"kind": "xray", "t": "2026-12-14T00:00:00Z", "value": 1e-6, "source": "x"},
        {"kind": "ionosonde", "t": "2026-12-14T00:00:00Z", "fof2": 4.5, "station": "s", "source": "x"},
    ])  # fmt: skip
    ctx = str(tmp_path / "ctx")
    assert cli.cmd_prop(Args(action="tropo", context=ctx)) == 0
    assert len(json.loads(capsys.readouterr().out)) == 48
    assert cli.cmd_prop(Args(action="tropo", points=[str(FIX / "open-meteo.json")])) == 0
    capsys.readouterr()
    assert cli.cmd_prop(Args(action="tropo", context=str(tmp_path / "empty"))) == 2
    assert cli.cmd_prop(Args(action="windows", context=ctx, use_ionosonde=True)) == 0
    best = json.loads(capsys.readouterr().out)["best"]
    assert any(b["band"] == "70 cm" and "tropo duct" in b["modes"] for b in best)
    assert cli.cmd_prop(Args(action="windows", context=ctx, all=True, hours=2, kp=5, f107=90)) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2 * len(windows.country_bands("CH").bands)


def test_cli_windows_by_country(tmp_path, capsys, monkeypatch):
    ctx = str(tmp_path / "ctx")

    def run(**kw):
        rc = cli.cmd_prop(Args(action="windows", context=ctx, f107=150, hours=3, **kw))
        out, err = capsys.readouterr()
        return rc, json.loads(out) if out else None, err

    rc, us, err = run(country="US")
    assert rc == 0 and us["country"] == "US" and us["rules"] == "United States"
    assert "note:" not in err and "all licence classes (NOVICE," in err
    rc, novice, err = run(country="CH-HB3")
    assert rc == 0 and "40 m" not in novice["bands_mhz"] and novice["classes"].endswith("HB3")
    assert "Bands of Switzerland, licence class HB3" in err
    assert run(country="CH-HB2")[0] == 2
    assert us["bands_mhz"]["60 m"][0] == [5.3306, 5.3334] and us["advice_only"]
    monkeypatch.setattr(site, "licence", lambda: "MX")
    rc, mx, err = run(country="MX")
    assert rc == 0 and mx["rules"] == "ITU Region 2" and "note: No band data for MX" in err
    # Not told which: the licence's country, and the one the station stands in.
    rc, mx, err = run(country=None)
    assert rc == 0 and mx["country"] == "MX,CH" and "note: No band data for MX" in err
    monkeypatch.setattr(site, "licence", lambda: None)
    rc, none, _ = run(country=None)
    assert rc == 0 and "country" not in none and none["bands_mhz"]["2 m"] == [[144.0, 146.0]]
    assert run(country="XYZ")[0] == 2


@pytest.mark.parametrize(
    "licence,place,want",
    [
        (None, (46.2, 6.14), None),
        ("CH", None, "CH"),
        ("CH", (46.2, 6.14), "CH"),
        ("CH", (46.194, 6.235), "CH,FR"),
        ("CH-HB3", (46.2, 6.14), "CH-HB3"),
        ("CH-HB3", (46.194, 6.235), "CH-HB3,FR"),
        ("GB-FULL", (49.19, -2.11), "GB-FULL"),
        ("GB", (49.19, -2.11), "GB"),  # Jersey has the British rules
        ("CH", (40.0, -40.0), "CH"),  # at sea
        ("CH,FR", (45.8, 9.08), "CH,FR"),
        ("BR", (-15.8, -47.9), "BR"),
    ],
)
def test_whose_bands_the_planner_takes(licence, place, want):
    assert countrybands.planning(licence, *(place or ())) == want


@pytest.mark.parametrize(
    "lat,lon,radius,columns",
    [
        ("46.5", "7", "50k", [6, 7]),
        ("70.5", "7", "50000", [5, 6, 7, 8]),
        ("46.5", "179.9", "50k", [179, -180]),
    ],
)
def test_cli_dem_fetch_radius(tmp_path, monkeypatch, lat, lon, radius, columns):
    calls = []

    def download(self, la, lo):
        calls.append((la, lo))
        return self.folder / dem.copernicus_name(la, lo)

    monkeypatch.setattr(dem.DEM, "download", download)
    parser = argparse.ArgumentParser()
    cli.add_parser(parser.add_subparsers())
    args = parser.parse_args([
        "prop", "dem-fetch", "--lat", lat, "--lon", lon, "--radius", radius, "--dem", str(tmp_path),
    ])  # fmt: skip
    assert cli.cmd_prop(args) == 0
    assert calls == [(math.floor(float(lat)), c) for c in columns]


def test_dem_wraps_longitudes_at_dateline(tmp_path):
    write_hgt(tmp_path, 46, -180, lambda la, lo: np.full_like(la, 1234), n=11)
    assert dem.DEM(tmp_path).height(46.5, 180.1)[0] == pytest.approx(1234)


def test_cli_dem_fetch_uses_existing_tiles(tmp_path, capsys):
    write_hgt(tmp_path, 46, 7, slope, n=11)
    assert cli.cmd_prop(Args(action="dem-fetch", dem=str(tmp_path), demo_terrain=False)) == 0
    assert json.loads(capsys.readouterr().out)["tiles"][0].endswith("N46E007.hgt")
    a = Args(
        action="profile", points=["46.5,7.0", "46.6,7.1"], dem=str(tmp_path), demo_terrain=False
    )
    assert cli.cmd_prop(a) == 0
    assert json.loads(capsys.readouterr().out)["line_of_sight"]


def test_dem_dir_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SDRDSP_DEM", str(tmp_path))
    assert cli.dem_dir() == tmp_path
    monkeypatch.delenv("SDRDSP_DEM")
    assert cli.dem_dir().name == "dem"

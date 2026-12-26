"""RF map: noise of lines, railways and plants against the published points it rests on.

The numbers in the tests are the ones printed in the sources (docs/rf-map.md,
"Power lines, railways and plants"), converted here on their own.
"""

import json
import math
from pathlib import Path

import numpy as np
import pytest

from sdrdsp.rfmap import cli, linenoise, model

FIX = Path(__file__).resolve().parent / "fixtures" / "rfmap"


def level(kind, kv, dist, freq):
    source, db = linenoise.estimate(kind, kv, dist, freq)
    return source, float(db)


def field(fa, freq, bandwidth):
    """dBuV/m of a noise figure: P.372, E = Fa + 20 log f + 10 log b - 95.5."""
    return fa + 20 * math.log10(freq / 1e6) + 10 * math.log10(bandwidth) - 95.5


def dbua(value):
    return value + 51.5  # 377 ohm


def test_conversion_is_the_one_of_p372():
    assert linenoise.fa_db(field(40.0, 7e6, 9e3), 7e6, 9e3) == pytest.approx(40.0)


@pytest.mark.parametrize(
    "surroundings, metres", [("city", 130), ("residential", 180), ("rural", 240)]
)
def test_a_115_kv_line_drops_into_its_surroundings_where_it_was_measured(surroundings, metres):
    """OT Report 74-38, 4.1.2: at 102 MHz the line equals the surroundings there."""
    source, db = level("power_line", 115, metres, 102e6)
    assert source.basis == "measured"
    assert abs(db - model.fam_db(surroundings, 102e6)) <= source.down


def test_lines_below_200_kv_spark_on_every_band():
    """NTIA Report 96-330: about 0 dB at 1 GHz under a 115 kV line; 27.7 dB per decade."""
    assert level("power_line", 115, 16, 1e9)[1] == pytest.approx(0, abs=1)
    drop = level("power_line", 115, 16, 1e6)[1] - level("power_line", 115, 16, 10e6)[1]
    assert drop == pytest.approx(27.7)
    # Its table 3, peak in 1 MHz at 1 GHz: 4.16 kV at 50 ft, 69 kV at 200 ft.
    for kv, metres, peak in ((4.16, 15.2, 30), (69, 61, 40)):
        source, db = level("power_line", kv, metres, 1e9)
        assert abs(field(db, 1e9, 1e6) + linenoise.PEAK_DB - peak) <= source.up
    # Louder than a big line where that one has no corona noise left.
    assert level("power_line", 20, 30, 14e6)[1] > level("power_line", 380, 30, 14e6)[1] + 10
    # House voltage makes no sparks through air.
    source, silent = linenoise.estimate("power_line", 0.4, np.array([5.0, 500.0]), 7e6)
    assert source is None and (silent == linenoise.SILENT).all()


@pytest.mark.parametrize(
    "mhz, above, within", [(1, 10, 3), (2, 10, 1), (3, 10, 3), (4, 5, 2), (7, 5, 2), (14, 0, 2)]
)
def test_a_passing_train_stands_above_the_ambient_as_measured(mhz, above, within):
    """NBSIR 82-1669: 10 dB from 1 to 3 MHz and 5 dB from 4 to 7 MHz at 16 m,
    no steady rise above 8 MHz. The ambient is taken as rural."""
    source, db = level("railway", 0.75, 16, mhz * 1e6)
    assert source.basis == "measured"
    assert db - model.fam_db("rural", mhz * 1e6) == pytest.approx(above, abs=within)


def test_train_peaks_stay_under_the_railway_limit():
    # Electronics 2022, 11, 2554: a 3 kV train at 50 km/h, peaks at 10 m in 9 kHz.
    for freq, peak in ((0.34e6, 44.6), (1.76e6, 41.3)):
        most = linenoise.rail_peak_limit_db(10, freq)
        assert field(most, freq, 9e3) > dbua(peak)
        assert most > level("railway", 3, 16, freq)[1] + 20
    # EN 50121-2:2017: n x 20 log D with n = 1.8, 1.65, 1.2.
    for freq, n in ((0.3e6, 1.8), (1e6, 1.65), (7e6, 1.2)):
        fall = level("railway", 15, 16, freq)[1] - level("railway", 15, 32, freq)[1]
        assert fall == pytest.approx(n * 20 * math.log10(2))
    assert linenoise.rail_peak_limit_db(10, 145e6) is None


def test_substations_end_at_the_canadian_limit():
    """ICES-004, issue 5, table 2 (quasi-peak, 9 kHz, 15 m) and table 3 (distance)."""

    def most(kv, metres, freq):  # the upper end of the estimate, as quasi-peak dBuA/m
        source, db = level("substation", kv, metres, freq)
        assert source.basis == "limit"
        return field(db + source.up, freq, 9e3) + linenoise.QUASI_PEAK_DB - 51.5

    for kv, freq, limit in (
        (110, 0.5e6, -2.53), (110, 10e6, -14.35), (110, 30e6, -26.23), (220, 1e6, -0.58),
        (380, 10e6, -7.35), (500, 1e6, 6.42), (735, 0.5e6, 11.47),
    ):  # fmt: skip
        assert most(kv, 15, freq) == pytest.approx(limit, abs=0.05)
    for metres, less in ((20, 3.3), (30, 8.52), (40, 12.3), (50, 15.6), (60, 18.25)):
        assert most(110, 15, 1e6) - most(110, metres, 1e6) == pytest.approx(less, abs=0.6)
    # Frontiers in Electronics 2023, 1249007: a 500 kV station had at most
    # 50 dBuV/m quasi-peak at 20 m.
    source, db = level("substation", 500, 20, 0.5e6)
    read = 50 - linenoise.QUASI_PEAK_DB
    assert abs(field(db, 0.5e6, 9e3) - read) <= source.up


@pytest.mark.parametrize("kind", ["wind_turbine", "solar_plant"])
def test_converters_end_at_the_on_site_limit(kind):
    """CISPR 11:2024, table 20, at 30 m: dBuA/m below 30 MHz, dBuV/m above."""
    for freq, limit in (
        (0.3e6, dbua(13.5)), (2e6, dbua(3.5)), (7e6, dbua(-11.5)), (25e6, dbua(-21.5)),
        (145e6, 30), (435e6, 37),
    ):  # fmt: skip
        source, db = level(kind, 0, 30, freq)
        assert source.basis == "limit"
        bandwidth = 9e3 if freq < 30e6 else 120e3
        assert field(db + source.up, freq, bandwidth) == pytest.approx(limit, abs=0.1)


def test_distance_law_matches_the_two_ray_table():
    """Hoefsloot 2023 (TNO), table 1: 156 to 162 MHz, antenna at 6 m."""
    for metres, dbuv in ((10, 50), (30, 40), (100, 31), (300, 12), (1000, -8)):
        assert 50 - linenoise._fall(metres, 10.0, 159e6, 20.0) == pytest.approx(dbuv, abs=2)


def test_wind_turbines_are_silent_on_uhf():
    """ECC Report 321: at most -147 dBW/Hz at 610 MHz, -150 at 1413 MHz."""
    for freq, eirp in ((611e6, -147), (1413e6, -150)):
        source, db = level("wind_turbine", 0, 30, freq)
        assert source.basis == "measured"
        loss = 20 * math.log10(4 * math.pi * 30 * freq / 299_792_458)
        assert db == pytest.approx(eirp + 204 - loss, abs=0.1)
        assert db < 0


@pytest.mark.parametrize(
    "mhz, factor, before, after",
    [(21.2, -11.5, (-90, -80), (-100, -92)), (18.1, -5.5, (-90, -77), (-98, -90)),
     (28.5, -9.0, (-94, -86), (-100, -94))],
)  # fmt: skip
def test_a_measured_roof_lies_within_the_spread_of_a_solar_plant(mhz, factor, before, after):
    """HB9AZO, HBradio 5/2017: a roof with optimisers at 75 m, dBm in 1.8 kHz at a
    beam with a known antenna factor, before and after its repair."""
    source, db = level("solar_plant", 0, 75, mhz * 1e6)
    middle = field(db, mhz * 1e6, 1.8e3)
    for reading in (before, after):
        dbuv_m = sum(reading) / 2 + 107 + factor
        assert middle - source.down <= dbuv_m <= middle + source.up
    # The worst peak at 21 MHz was 35.5 dBuV/m: far outside, so no layer can promise.
    if mhz == 21.2:
        assert middle + source.up < 35.5


def test_every_level_says_what_it_rests_on():
    kinds = [("power_line", kv) for kv in (380, 110, 20)] + [("substation", kv) for kv in (110, 20)]
    kinds += [(k, 0) for k in ("railway", "wind_turbine", "solar_plant")]
    for kind, kv in kinds:
        for freq in (0.1e6, 7e6, 145e6, 1090e6):
            source, db = level(kind, kv, 30, freq)
            assert source.basis in ("formula", "measured", "limit", "guess")
            assert source.down >= 5 and source.up >= 5 and source.note
            assert math.isfinite(db)
            # Never louder far away.
            d = np.geomspace(1, 30_000, 60)
            assert (np.diff(linenoise.estimate(kind, kv, d, freq)[1]) <= 1e-9).all()
    assert level("substation", 20, 30, 7e6)[0].basis == "guess"


def test_the_map_carries_the_upper_end():
    line = {"kind": "power_line", "kv": 110.0, "points": [[46.45, 7.0], [46.55, 7.0]]}
    m = model.build(model.Scene(lines=[line]), 46.5, 7.0, 7.1e6, 4000, 41)
    assert (m.lines_high_db >= m.lines_db).all()
    on = m.lines_db[20, 20]
    # At the loudest spot of the cell, which is the line itself.
    under = level("power_line", 110, 0, 7.1e6)[1]
    assert m.lines_high_db[20, 20] == pytest.approx(under + linenoise.SPARKING.up, abs=0.01)
    # The upper end is told, not mixed into the noise.
    assert m.noise_db[20, 20] == pytest.approx(
        10 * math.log10(10 ** (on / 10) + 10 ** (m.manmade_db[20, 20] / 10) + 1), abs=0.5
    )
    empty = model.build(model.Scene(), 46.5, 7.0, 7.1e6, 4000, 11)
    assert (empty.lines_db == 0).all() and (empty.lines_high_db == 0).all()


def test_table_of_sources():
    scene = cli.fixture_scene(FIX)
    rows = linenoise.table(scene.lines, 7.1e6)
    assert sum(r["count"] for r in rows) == len(scene.lines)
    assert [r["db"] for r in rows] == sorted((r["db"] for r in rows), reverse=True)
    for r in rows:
        assert r["low_db"] < r["db"] < r["high_db"] and r["at_m"] == 30
    json.dumps(rows)
    rail = next(r for r in rows if r["label"].startswith("Railways"))
    assert rail["peak_limit_db"] > rail["high_db"]
    # Two voltages of one kind make one row, with the louder one.
    two = [{"kind": "substation", "kv": kv} for kv in (110.0, 380.0)]
    (row,) = linenoise.table(two, 7.1e6)
    assert row["count"] == 2 and row["db"] == pytest.approx(level("substation", 380, 30, 7.1e6)[1])
    assert linenoise.table([{"kind": "power_line", "kv": 0.4}], 7.1e6) == []

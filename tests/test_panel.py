"""sdrdsp.panel: the JSON behind the dashboard's Invent, RF map and Pagers panels."""

import json

from sdrdsp import panel
from sdrdsp.inventions import registry


def test_catalogue_matches_the_registry():
    cat = panel.catalogue()["inventions"]
    assert [i["name"] for i in cat] == list(registry())
    for i in cat:
        assert 1 <= i["inventiveness"] <= 5 and i["title"] and i["doc"]
        json.dumps(i)


def test_demo_is_json_and_self_checked():
    res = panel.demo("clocks", 1)
    assert res["ok"] and res["how"] == "demo"
    json.dumps(res, allow_nan=False)


def test_rfmap_demo_layers_and_strip():
    m = panel.rfmap(145e6, None, None, 10_000.0, 31, 3, 2000.0, None, True)
    assert m["source"] == "demo" and m["cells"] == 31
    for name in panel.LAYERS:
        assert len(m["layers"][name]) == 31 and len(m["layers"][name][0]) == 31
    assert len(m["sites"]) == 3 and len(m["strip"]) == len(panel.STRIP)
    # Every line and plant on the map comes with its range and its origin.
    assert sum(r["count"] for r in m["line_sources"]) == len(m["lines"])
    assert all(r["low_db"] < r["db"] < r["high_db"] and r["basis"] for r in m["line_sources"])
    b = m["bounds"]
    assert b["north"] > m["centre"][0] > b["south"] and b["west"] < m["centre"][1] < b["east"]
    json.dumps(m, allow_nan=False)


def test_cli_prints_one_document(capsys):
    assert panel.main(["rfmap", "--demo", "--cells", "12", "--radius", "5k"]) == 0
    m = json.loads(capsys.readouterr().out)
    assert m["cells"] == 13  # odd, so the box is the centre cell


def test_pocsag_demo_reads_back_every_page(capsys):
    assert panel.main(["pocsag-demo"]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["ok"] and len(res["sent"]) == len(panel.DEMO_PAGES)
    assert {(p["ric"], p["text"], p["baud"]) for p in res["pages"]} == {
        (ric, text, baud) for ric, _kind, text, baud in panel.DEMO_PAGES
    }


def test_pocsag_file_errors_are_json(tmp_path, capsys):
    assert panel.main(["pocsag", str(tmp_path / "missing.sigmf-meta")]) == 1
    assert "error" in json.loads(capsys.readouterr().out)


def test_horizon_per_sector_sees_the_ridge(tmp_path):
    """Antenna survey: a ridge 300 m high 5 km east of the antenna stands out
    in the eastern sectors, and a higher antenna sees it lower."""
    import math

    import numpy as np
    from test_propagation import write_hgt

    def ridge(lat, lon):
        x_km = (lon - 7.5) * 111.2 * math.cos(math.radians(46.5))
        return 500 + 300 * np.exp(-(((x_km - 5) / 0.8) ** 2))

    write_hgt(tmp_path, 46, 7, ridge)
    res = panel.horizon(46.5, 7.5, [5.0, 60.0], 10, str(tmp_path))
    assert res["available_tiles"] == 1 and res["missing_tiles"] > 0
    assert res["has_voids"] is False
    assert res["step_deg"] == 10 and abs(res["ground_m"] - 500) < 2
    low, high = res["skylines"]["5"], res["skylines"]["60"]
    assert len(low) == 36
    east, west = low[8], low[26]  # 80-90° and 260-270°
    assert east > 2.5 > west
    assert high[8] < east
    json.dumps(res, allow_nan=False)


def test_horizon_without_tiles_says_how_to_get_them(tmp_path, capsys):
    assert panel.main(["horizon", "--lat", "46.5", "--lon", "7.5", "--dem", str(tmp_path)]) == 1
    message = json.loads(capsys.readouterr().out)["error"]
    assert "dem-fetch" in message and "Terrain tiles" in message


def test_horizon_rejects_an_unknown_antenna_height(tmp_path, capsys):
    from test_propagation import write_hgt

    write_hgt(tmp_path, 0, 7, lambda lat, lon: lat * 0 - 32768)
    assert panel.main(["horizon", "--lat", "0.5", "--lon", "7.5", "--dem", str(tmp_path)]) == 1
    assert "no ground height" in json.loads(capsys.readouterr().out)["error"]


def test_horizon_reports_sampled_voids_with_all_tiles_present(tmp_path):
    import numpy as np
    from test_propagation import write_hgt

    # Near the equator all the 50 km rays stay in this one tile.
    write_hgt(tmp_path, 0, 7, lambda lat, lon: np.where(lon > 7.6, -32768, 0))
    res = panel.horizon(0.5, 7.5, [5.0], 10, str(tmp_path))
    assert res["available_tiles"] == 1 and res["missing_tiles"] == 0
    assert res["ground_m"] == 0 and res["has_voids"] is True
    json.dumps(res, allow_nan=False)


def test_elevation_independent_of_rf_data_and_sea_level(tmp_path):
    from test_propagation import write_hgt

    write_hgt(tmp_path, 46, 7, lambda lat, lon: lat * 0)
    result = panel.rfmap(
        145e6,
        46.5,
        7.0,
        10_000,
        21,
        3,
        2000,
        tmp_path,
        False,
        dem_dir=str(tmp_path),
        elevation=True,
    )
    assert result["source"] == "none"
    assert result["terrain"] == {
        "available_tiles": 1,
        "missing_tiles": 1,
        "missing_cells": 210,
        "has_voids": False,
    }
    row = result["layers"]["elevation_m"][10]
    assert row[:10] == [None] * 10 and row[10:] == [0] * 11
    json.dumps(result, allow_nan=False)


def test_rfmap_reports_voids_between_otherwise_valid_cells(tmp_path):
    import numpy as np

    mast = {"lat": 46.5, "lon": 7.5, "bands": [[100e6, 200e6]], "kind": "comms"}
    (tmp_path / "transmitters.json").write_text(json.dumps([mast]))
    grid = np.full((601, 601), 500, dtype=">i2")
    grid[:, 303] = -32768  # East of the mast, before the first 1 km grid point.
    grid.tofile(tmp_path / "N46E007.hgt")
    res = panel.rfmap(145e6, 46.5, 7.5, 10_000, 21, 3, 250, tmp_path, False, True, str(tmp_path))
    assert res["terrain"] == {
        "available_tiles": 1,
        "missing_tiles": 0,
        "missing_cells": 0,
        "has_voids": True,
    }
    json.dumps(res, allow_nan=False)


def test_pagers_reads_pocsag_flex_and_5_tone_in_one_list(tmp_path, capsys):
    import numpy as np

    from sdrdsp import sigmf_io
    from sdrdsp.gadgets import flex, pocsag, selcall

    rate = 48000
    tone = selcall.encode("12245", "CCIR", rate)
    tone_iq = np.exp(2j * np.pi * 3000 * np.cumsum(tone / selcall.AMPLITUDE) / rate)
    gap = np.zeros(rate // 2, np.complex64)
    iq = np.concatenate(
        [gap, pocsag.page_iq(8, "POCSAG one", "alpha", 1200, rate), gap,
         flex.page_iq([{"capcode": 77, "kind": "alpha", "text": "FLEX two"}]), gap,
         0.7 * tone_iq, gap]
    ).astype(np.complex64)  # fmt: skip
    sigmf_io.write_samples(tmp_path / "mix", iq, rate, 439.9875e6)
    base = str(tmp_path / "mix.sigmf-meta")
    assert panel.main(["pagers", base, "--decoders", "pocsag,flex,selcall"]) == 0
    res = json.loads(capsys.readouterr().out)
    got = [(p["protocol"], str(p["ric"]), p["text"]) for p in res["pages"]]
    assert got == [("POCSAG1200", "8", "POCSAG one"), ("FLEX1600", "77", "FLEX two"),
                   ("CCIR", "12245", "")]  # fmt: skip
    assert res["decoders"] == ["pocsag", "flex", "selcall"]
    assert panel.main(["pagers", base, "--decoders", "morse"]) == 1
    assert "decoders" in json.loads(capsys.readouterr().out)["error"]

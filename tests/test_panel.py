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
    assert result["terrain"] == {"available_tiles": 1, "missing_tiles": 1, "missing_cells": 210}
    row = result["layers"]["elevation_m"][10]
    assert row[:10] == [None] * 10 and row[10:] == [0] * 11
    json.dumps(result, allow_nan=False)

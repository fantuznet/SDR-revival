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

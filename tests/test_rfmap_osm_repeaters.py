"""Synthetic OpenStreetMap repeater listings, including incomplete mast tags."""

import json

import pytest

from sdrdsp import panel
from sdrdsp.rfmap import sources, store

REPEATER = "communication:amateur_radio:repeater"
OUTPUT = REPEATER + ":frequency_out"


def node(tags):
    return {"type": "node", "id": 1, "lat": 46.51, "lon": 7.01, "tags": tags}


def test_explicit_osm_output_reaches_map_without_a_csv(tmp_path):
    query = sources.overpass_query(46, 7, 47, 8)
    assert f'nwr["{REPEATER}"]' in query and f'nwr["{OUTPUT}"]' in query
    tags = {
        REPEATER: "yes",
        "communication:amateur_radio:callsign": "TEST-1",
        "name": "Tower",
        OUTPUT: "145625000",
        REPEATER + ":frequency_in": "145025000",
        REPEATER + ":modulation": "11K2F3E",
    }
    store.import_text(tmp_path, "overpass", json.dumps({"elements": [node(tags)]}))
    result = panel.rfmap(145e6, 46.5, 7, 15_000, 21, 3, 1000, tmp_path, False)
    (site,) = result["repeaters"]["sites"]
    assert site["source"] == "osm" and site["name"] == "TEST-1"
    assert site["freq"] == 145625000 and site["mode"] == "11K2F3E"
    assert not result["emitters"] and result["source"] == "none"


def test_shared_osm_site_has_distinct_outputs_and_no_guessed_mode():
    tags = {
        REPEATER: "TEST-2",
        OUTPUT: "145.625 MHz; 439,5 MHz; 145625 kHz; 1.29 GHz; 439500000 Hz",
        REPEATER + ":modulation": "FM;DMR",
    }
    data = {"elements": [node(tags)]}
    sites = sources.parse_overpass(data)["repeaters"]
    assert [s["freq"] for s in sites] == [145625000, 439500000, 1290000000]
    assert all(s["name"] == "TEST-2" and "mode" not in s for s in sites)


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "yes",
        "145.625",
        "145625",
        "145.625e6",
        "145,625,000",
        "-438 MHz",
        "1.001 Hz",
        "145.6250001 MHz",
        "7 GHz",
        ["145 MHz"],
        "1" * 256,
        ";".join(["145 MHz"] * (sources.MAX_OSM_OUTPUTS + 1)),
    ],
)
def test_unknown_outputs_remain_site_only(raw):
    tags = {
        "communication:amateur_radio": "repeater",
        "frequency": "439500000",
        REPEATER + ":frequency_in": "145025000",
        OUTPUT: raw,
    }
    (site,) = sources.parse_overpass({"elements": [node(tags)]})["repeaters"]
    assert site["source"] == "osm" and "freq" not in site


def test_negative_tags_and_aggregate_budget(monkeypatch):
    monkeypatch.setattr(sources, "MAX_OSM_LISTINGS", 2)
    data = {
        "elements": [
            node({REPEATER: "no", OUTPUT: "145 MHz"}),
            node({"communication:amateur_radio": "no", OUTPUT: "146 MHz"}),
            node({OUTPUT: "147 MHz"}),
            node({OUTPUT: "148 MHz;149 MHz"}),
        ]
    }
    assert [s["freq"] for s in sources.parse_overpass(data)["repeaters"]] == [147000000, 148000000]


def test_the_ham_page_gets_the_outputs_of_every_area(tmp_path):
    here = {REPEATER: "TEST-1", OUTPUT: "145625000"}
    data = {"elements": [node(here), {**node({REPEATER: "TEST-2"}), "id": 2}]}
    store.import_text(tmp_path, "overpass", json.dumps(data))
    (area,) = store.areas(tmp_path)
    kept = tmp_path / "areas" / f"{area['id']}.repeaters.json"
    (site,) = json.loads(kept.read_text())  # an unknown output helps nobody there
    assert site["name"] == "TEST-1" and site["freq"] == 145625000
    # An area from before has none: the next look at the map writes it.
    kept.unlink()
    panel.rfmap(145e6, 46.5, 7, 15_000, 21, 3, 1000, tmp_path, False)
    assert json.loads(kept.read_text()) == [site]
    assert store.remove(tmp_path, area["id"]) and not kept.exists()

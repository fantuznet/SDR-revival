"""Regional directories and measured spectrum profiles stay separate from estimated RF."""

import json

import pytest

from sdrdsp import panel
from sdrdsp.rfmap import measured, repeaters, sources, store

HEADER = "callsign,lat,lon,freq_mhz,mode\n"
ROW = "TEST-1,46.51,7.01,145.625,FM\n"


def view(folder, demo=False):
    return panel.rfmap(145e6, 46.5, 7, 15_000, 21, 3, 1000, folder, demo)


def test_repeater_directory_is_local_and_does_not_create_rf_data(tmp_path):
    before = view(tmp_path)
    store.import_text(tmp_path, "repeaters", HEADER + ROW + "FAR,42,10,439,FM\n")
    second = "Call,Latitude,Longitude,Frequency,Mode\nTEST-1,46.51,7.01,439.500,DMR\n"
    for _ in range(2):
        assert store.import_text(tmp_path, "repeaters", second)["total"] == 3
    result = view(tmp_path)
    assert result["repeaters"]["total"] == 2
    assert [r["freq"] for r in result["repeaters"]["sites"]] == [145625000, 439500000]
    assert result["source"] == "none" and result["layers"] == before["layers"]
    assert not view(tmp_path, True)["repeaters"]["sites"]
    assert store.summary(tmp_path)["imports"]["repeaters"] == 3
    assert store.remove(tmp_path, "repeaters")


def test_tagged_amateur_site_is_not_a_measured_signal(tmp_path):
    assert '["communication:amateur_radio"' in sources.overpass_query(46, 7, 47, 8)
    data = {
        "elements": [
            {
                "id": 1,
                "type": "node",
                "lat": 46.55,
                "lon": 7,
                "tags": {"communication:amateur_radio": "yes", "ref": "TEST"},
            }
        ]
    }
    store.import_text(tmp_path, "overpass", json.dumps(data))
    result = view(tmp_path)
    (site,) = result["repeaters"]["sites"]
    assert site["source"] == "osm" and "freq" not in site and site["km"] > 5
    assert result["emitters"] == []


@pytest.mark.parametrize(
    "row",
    [
        "bad",
        "A,90,181,145,FM",
        "A,nan,1,145,FM",
        "A,1,1,inf,FM",
        "A,1,1,145000000,FM",
        "A,1,1,145,FM,extra",
    ],
)
def test_bad_directory_does_not_replace_good_records(tmp_path, row):
    store.import_text(tmp_path, "repeaters", HEADER + ROW)
    with pytest.raises(ValueError):
        store.import_text(tmp_path, "repeaters", HEADER + ROW + row, replace=True)
    assert store.summary(tmp_path)["imports"]["repeaters"] == 1


def test_repeater_limits_apply_to_file_import_merge_and_display(tmp_path, monkeypatch):
    monkeypatch.setattr(repeaters, "MAX_ROWS", 2)
    monkeypatch.setattr(repeaters, "MAX_MARKERS", 1)
    other = "TEST-2,46.5,7,439.000,FM\n"
    store.import_text(tmp_path, "repeaters", HEADER + ROW + other)
    result = view(tmp_path)["repeaters"]
    assert result["total"] == 2 and len(result["sites"]) == 1
    assert result["sites"][0]["name"] == "TEST-2"
    with pytest.raises(ValueError):
        store.import_text(tmp_path, "repeaters", HEADER + ROW.replace("TEST-1", "THREE"))
    with pytest.raises(ValueError):
        repeaters.parse(HEADER + ROW * 3)
    monkeypatch.setattr(repeaters, "MAX_BYTES", 12)
    csv_path = tmp_path / "sites.csv"
    csv_path.write_text(HEADER + ROW)
    with pytest.raises(ValueError):
        repeaters.read_csv(csv_path)


def test_profile_separates_settings_and_preserves_simulated_provenance(tmp_path, monkeypatch):
    a = dict(
        lat=46.5,
        lon=7,
        device="rx",
        freq=145e6,
        gain=20,
        antenna="A, B",
        time=1,
        floor_db=-78,
        bias_tee=False,
    )
    points = [
        a,
        dict(a, time=2, floor_db=-68),
        dict(a, simulated=True),
        dict(a, bias_tee=True),
        dict(a, antenna="C"),
        dict(a, freq=439e6),
        dict(a, gain=30),
    ]
    back = measured.parse_csv(measured.to_csv(points))
    assert back[0]["antenna"] == "A, B" and back[0]["bias_tee"] is False
    assert back[2]["simulated"] is True
    assert store.add_points(tmp_path, back) == 7
    result = view(tmp_path)
    assert result["measured"]["used"] == 2
    assert result["measured"]["omitted_simulated"] == 1
    assert len(result["measured"]["points"]) == 5
    profile = result["profile"]
    assert profile["total"] == 6
    first = profile["rows"][0]
    assert first["median_db"] == -73 and first["latest_db"] == -68
    assert first["count"] == 2
    monkeypatch.setattr(measured, "MAX_PROFILE_ROWS", 1)
    assert measured.profile(back) == {"total": 6, "rows": [first]}

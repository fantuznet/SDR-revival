"""Austria's list, from made-up rows shaped like the two published tables."""

import io
import json

import pytest

from sdrdsp import panel
from sdrdsp.rfmap import cli, hearham, oevsv

PLACES = [
    {"site_name": "Testberg", "latitude": 47.5, "longitude": 13.5, "city": "Test"},
    {"site_name": "Testberg", "latitude": 1.0, "longitude": 1.0},
    {"site_name": "Nowhere", "latitude": None, "longitude": None},
]


def trx(**changes):
    return {
        "type_of_station": "repeater_voice",
        "status": "active",
        "callsign": "OE0XTS",
        "site_name": "Testberg",
        "frequency_tx": 438.875,
        "frequency_rx": 431.275,
        "ctcss_tx": None,
        "ctcss_rx": None,
        "fm": True,
        "dmr": False,
        "cc": None,
        "sysop": "OE0PRIVATE",
        "comment": "a person's remark",
        **changes,
    }


def test_repeaters_and_beacons():
    rows = [
        trx(ctcss_rx=88.5, ctcss_tx=77.0),
        trx(frequency_tx=145.6375, frequency_rx=145.0375, dmr=True, c4fm=True, fm=None, cc=1),
        trx(
            type_of_station="beacon",
            callsign="OE0XTB",
            frequency_tx=10368.875,
            frequency_rx=None,
            fm=None,
            other_mode_name="CW",
        ),
        trx(status="planned"),
        trx(status="historic"),
        trx(type_of_station="digipeater"),
        trx(site_name="Nowhere"),
        trx(site_name="Missing"),
        trx(site_name=["Testberg"]),
        trx(frequency_tx=None),
        trx(frequency_tx=True),
        trx(callsign=None),
    ]
    fm, dmr, beacon = oevsv.parse(rows, PLACES)
    assert fm == dict(
        name="OE0XTS",
        lat=47.5,
        lon=13.5,
        freq=438_875_000,
        mode="FM",
        input=431_275_000,
        tone="88.5",
        tone_out="77.0",
    )
    assert dmr["freq"] == 145_637_500 and dmr["mode"] == "DMR/C4FM" and dmr["cc"] == 1
    assert beacon["kind"] == "beacon" and beacon["mode"] == "CW" and "input" not in beacon
    assert beacon["freq"] == 10_368_875_000
    kept = json.dumps([fm, dmr, beacon])
    assert "PRIVATE" not in kept and "remark" not in kept
    with pytest.raises(ValueError, match="no usable"):
        oevsv.parse([trx(status="planned")], PLACES)


def test_all_modes_fit_the_label():
    (site,) = oevsv.parse([trx(dmr=True, dstar=True, c4fm=True, tetra=True)], PLACES)
    assert site["mode"] == "FM/DMR/D-STAR/C4FM/TETRA"


def test_download_and_snapshot(tmp_path, monkeypatch):
    asked = []

    def fetch(url, parse, name, limit):
        asked.append(url)
        data = json.dumps(PLACES if url == oevsv.SITES else [trx()]).encode()
        assert name == "ÖVSV" and limit == oevsv.MAX_BYTES
        return parse(io.BytesIO(data), len(data))

    monkeypatch.setattr(hearham, "fetch", fetch)
    sites = panel._answer(type("Request", (), {"what": "rfmap-oevsv"})())["sites"]
    # Whole lists: nothing about the box is in the address.
    assert asked == ["https://repeater.oevsv.at/api/site", "https://repeater.oevsv.at/api/trx"]
    (tmp_path / "oevsv.json").write_text(json.dumps(sites))
    (site,) = panel.rfmap(438e6, 47.5, 13.5, 15_000, 21, 3, 1000, tmp_path, False)["repeaters"][
        "sites"
    ]
    assert site["source"] == "oevsv" and site["input"] == 431_275_000


@pytest.mark.parametrize("body", [b"{}", b"[]", b"[1]", b"\xff", b"[{}", b"[" * 100_000])
def test_refuses_anything_but_a_table(body):
    with pytest.raises(ValueError):
        oevsv._rows(io.BytesIO(body))


def test_limits(monkeypatch):
    data = json.dumps([{}, {}]).encode()
    assert len(oevsv._rows(io.BytesIO(data), len(data))) == 2
    with pytest.raises(ValueError, match="incomplete"):
        oevsv._rows(io.BytesIO(data), len(data) + 1)
    monkeypatch.setattr(oevsv, "MAX_ROWS", 1)
    with pytest.raises(ValueError, match="invalid"):
        oevsv._rows(io.BytesIO(data))
    monkeypatch.setattr(oevsv, "MAX_BYTES", 5)
    with pytest.raises(ValueError, match="oversized"):
        oevsv._rows(io.BytesIO(data))


def test_national_list_replaces_the_world_lists_copy(tmp_path):
    site = dict(name="OE0TST", lat=48.2, lon=16.3, freq=438_950_000, mode="FM")
    own = {**site, "input": 431_350_000, "tone": "88.5"}
    copies = [{**site, "name": "oe0tst", "lat": 48.25}, {**site, "lat": 47.9}, {**site, "freq": 1}]
    (tmp_path / "oevsv.json").write_text(json.dumps([own]))
    (tmp_path / "hearham.json").write_text(json.dumps([*copies, {**site, "name": "OTHER"}]))
    found = {(r["name"], r["lat"]): r for r in cli.load_scene(tmp_path).repeaters}
    # The one 33 km away is another site. The one on 1 Hz is no listing.
    assert set(found) == {("OE0TST", 48.2), ("OE0TST", 47.9), ("OTHER", 48.2)}
    assert found["OE0TST", 48.2] == {**own, "source": "oevsv"}

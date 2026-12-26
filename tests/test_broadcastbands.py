"""FM, TV and base station bands by country, and how far a country is at least.

Positions are towns and well-known places, never a real station's.
"""

import json

import pytest

from sdrdsp import broadcastbands as bb
from sdrdsp.countries.reach import at_least_km, country_at, in_square, whole
from sdrdsp.rfmap import cli, model, sources

BERN, NEW_YORK = (46.95, 7.44), (40.7, -74.0)
SAO_PAULO, TOKYO, SYDNEY = (-23.55, -46.63), (35.68, 139.69), (-33.87, 151.21)
NAIROBI, AUCKLAND, LIMA, KATHMANDU = (
    (-1.29, 36.82),
    (-36.85, 174.76),
    (-12.05, -77.04),
    (27.7, 85.3),
)
MID_ATLANTIC, ANTARCTICA = (30.0, -40.0), (-77.85, 166.67)


def _mast(place, **tags):
    el = {"type": "node", "id": 1, "lat": place[0], "lon": place[1], "tags": {"man_made": "mast"}}
    el["tags"] |= {k.replace("__", ":"): v for k, v in tags.items()}
    return sources.parse_overpass({"elements": [el]})["emitters"][0]


def _phone(place):
    return _mast(place, communication__mobile_phone="yes")


def _tv(place, **tags):
    return _mast(place, communication__television="yes", **tags)


def _on(e, mhz):
    return any(lo <= mhz * 1e6 <= hi for lo, hi in e["bands"])


@pytest.mark.parametrize(
    "country, low, high",
    [("CH", 87.5, 108), (None, 87.5, 108), ("US", 87.5, 108), ("JP", 76, 99), ("BR", 76, 108),
     ("AU", 87, 108), ("NZ", 87, 108), ("IC", 87.5, 108), ("RE", 87.5, 108),
     ("GU", 87, 108), ("NC", 87, 108), ("PR", 87.5, 108),  # Guam and New Caledonia: Region 3
     ("ITU2", 87.5, 108), ("ITU3", 87, 108)],
)  # fmt: skip
def test_the_fm_band_of_a_country(country, low, high):
    assert bb.fm_band(country) == (low * 1e6, high * 1e6)


def test_every_band_is_in_order_and_inside_what_a_radio_can_tune():
    tables = [*bb.MOBILE.values(), *bb.MOBILE_REGION.values()]
    tables += [bands for bands, _ in (*bb.TV.values(), *bb.TV_REGION.values())]
    for bands in tables:
        edges = [hz for band in bands for hz in band]
        assert edges == sorted(set(edges)) and edges[0] >= 54 and edges[-1] <= 6000, bands
        # Bluetooth and WiFi share no band with base stations.
        assert not any(lo < 2450 < hi for lo, hi in bands), bands


def test_masts_outside_europe_are_on_their_countrys_bands():
    """They were drawn on the European bands: a Brazilian mast on 791 to 821 MHz, which
    phones there do not hear, and none on 869 MHz, which they do."""
    assert _phone(BERN)["bands"] == sources.BANDS["mobile"]
    brazil, japan = _phone(SAO_PAULO), _phone(TOKYO)
    assert _on(brazil, 880) and not _on(brazil, 815) and not _on(brazil, 3700)
    assert _on(japan, 1500) and not _on(japan, 930) and not _on(japan, 2670)
    assert _on(_phone(SYDNEY), 880) and not _on(_phone(SYDNEY), 815)
    # A TV channel is 6 MHz wide in Brazil and Japan, 7 in Australia, 8 in Kenya.
    for place, half in ((SAO_PAULO, 3e6), (TOKYO, 3e6), (SYDNEY, 3.5e6), (NAIROBI, 4e6)):
        assert _tv(place, frequency="545 MHz")["bands"] == [[545e6 - half, 545e6 + half]]
    assert _on(_tv(SAO_PAULO), 180) and not _on(_tv(TOKYO), 180) and not _on(_tv(BERN), 180)
    assert _mast(TOKYO, communication__radio="yes")["bands"] == [[76e6, 99e6]]


def test_parts_overseas_have_their_countrys_bands():
    """They have a code of their own: the Canary Islands, Guadeloupe, Guam."""
    for place in ((28.47, -16.25), (16.24, -61.53)):
        assert _phone(place)["bands"] == sources.BANDS["mobile"], place
        assert _tv(place, frequency="546 MHz")["bands"] == [[542e6, 550e6]], place
    assert _phone((13.45, 144.78))["bands"] == bb.mobile("US")


def test_a_country_nobody_has_a_source_for_gets_what_its_region_shares():
    """Fewer bands, and none that is Europe's alone."""
    kenya, nepal, peru = _phone(NAIROBI), _phone(KATHMANDU), _phone(LIMA)
    assert _on(kenya, 940) and _on(nepal, 1850) and _on(peru, 880)
    for mast in (kenya, nepal, peru):
        assert not _on(mast, 800) and not _on(mast, 3600)
    assert not _on(peru, 940)


@pytest.mark.parametrize("place", [MID_ATLANTIC, ANTARCTICA])
def test_a_mast_nobody_knows_the_bands_of_has_none(place):
    mast = _phone(place)
    assert mast["bands"] == [] and mast["info"] == sources.UNKNOWN_BANDS
    assert _tv(place)["bands"] == [] and _tv(place, frequency="545 MHz")["bands"] == []
    assert _mast(place, communication__radio="yes")["bands"]  # FM is nearly the same everywhere


def test_the_map_copes_with_a_mast_without_bands():
    mast = {**_phone(MID_ATLANTIC), "lat": NAIROBI[0], "lon": NAIROBI[1]}
    known = _phone(NAIROBI)

    def noise(*emitters):
        m = model.build(model.Scene(emitters=list(emitters)), *NAIROBI, 936e6, 4000.0, 5)
        return float(m.inband_dbm.max())

    assert noise(mast) == noise() < noise(known)


def test_imports_of_older_versions_are_put_right(tmp_path):
    """They stay as the file says, with the European bands: today's come when they are read."""
    old = {"kind": "mobile", "lat": SAO_PAULO[0], "lon": SAO_PAULO[1], "name": "", "cells": 2,
           "eirp_dbm": 60.0, "bands": sources.BANDS["mobile"], "source": "opencellid"}  # fmt: skip
    (tmp_path / "opencellid.json").write_text(json.dumps([old]))
    own = {**old, "kind": "fm", "bands": [[97.55e6, 97.85e6]], "name": "Mine", "source": "list"}
    (tmp_path / "transmitters.json").write_text(json.dumps([own]))
    box = {"south": -24, "north": -23, "west": -47, "east": -46}
    cell, mine = cli.load_scene(tmp_path, box).emitters
    assert cell["bands"] == bb.mobile("BR") and cell["cells"] == 2
    assert mine["bands"] == [[97.55e6, 97.85e6]]  # what you wrote stays


def test_which_country_a_place_is_in():
    places = {
        BERN: "CH", SAO_PAULO: "BR", TOKYO: "JP", SYDNEY: "AU", AUCKLAND: "NZ", NAIROBI: "KE",
        (28.47, -16.25): "ES", (37.74, -25.67): "PT", (-20.88, 55.45): "FR", (21.31, -157.86): "US",
        (32.72, -117.16): "US", (32.51, -117.03): "MX",  # San Diego and Tijuana
        (52.8, 4.2): "NL",  # at sea: the nearest
    }  # fmt: skip
    assert {place: whole(country_at(*place)) for place in places} == places
    assert country_at(*MID_ATLANTIC) is None and in_square(*MID_ATLANTIC) == ()
    assert "CH" in in_square(46.2, 6.14) and "FR" in in_square(46.2, 6.14)  # Geneva


def test_how_far_a_country_is_at_least():
    assert at_least_km(BERN, "CH") == at_least_km((47.55, 7.6), "DE") == 0
    assert at_least_km(BERN, "XX") is None
    # Lisbon to Morocco is some 390 km, and across the date line from Fiji to Samoa some 750.
    assert 300 < at_least_km((38.72, -9.14), "MA") < 420
    assert at_least_km((-17.7, 178.0), "WS") < 1200

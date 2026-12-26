"""Shift, tone and colour code: one spelling from CSV files, OpenStreetMap and stored lists."""

import pytest

from sdrdsp.rfmap import repeaters, sources

HEAD = "callsign,lat,lon,freq_mhz,mode,shift_mhz,tone,tone_out,cc,kind\n"
REPEATER = "communication:amateur_radio:repeater"


@pytest.mark.parametrize(
    "raw,tone",
    [
        ("88.5", "88.5"),
        ("88,5 Hz", "88.5"),
        (123, "123.0"),
        (71.9, "71.9"),
        ("1750", "1750"),
        ("1750.0 Hz", "1750"),
        ("D023", "D023N"),
        ("DCS 023 I", "D023I"),
        ("dcs023r", "D023I"),
        ("023 DPL", "D023N"),
        ("0", ""),
        ("0.00", ""),
        ("023", ""),  # 23 Hz is no tone, and bare digits are no code
        ("D089", ""),
        ("1000", ""),
        ("88.5/123.0", ""),
        (True, ""),
        (float("nan"), ""),
        (None, ""),
    ],
)
def test_access_tone(raw, tone):
    assert repeaters.access_tone(raw) == tone


def test_csv_details_and_beacons():
    text = HEAD + (
        "A,46.5,7,145.625,FM,-0.6,88.5,,,\n"
        "B,46.5,7,439.5,DMR,-7.6,,,0,repeater\n"
        "C,46.5,7,438.95,FM,,DCS 023,D023,,\n"
        "D,46.5,7,10368.9,CW,,,,,beacon\n"
        "E,46.5,7,51.85,FM,0,none,-,,\n"
    )
    a, b, c, d, e = repeaters.parse(text)
    assert a["input"] == 145_025_000 and a["tone"] == "88.5"
    assert b["input"] == 431_900_000 and b["cc"] == 0 and "kind" not in b
    assert c["tone"] == c["tone_out"] == "D023N" and "input" not in c
    assert d["kind"] == "beacon" and d["freq"] == 10_368_900_000
    assert set(e) == {"name", "lat", "lon", "freq", "mode"}
    # The names of a list that says what the repeater sends and hears.
    (f,) = repeaters.parse("CALL,txMHz,rxMHz,CTCSS,lat,lon\nF,439.35,430.35,71.9,52.9,-1.5\n")
    assert (f["freq"], f["input"], f["tone"]) == (439_350_000, 430_350_000, "71.9")


@pytest.mark.parametrize(
    "row",
    [
        "A,46.5,7,145.625,FM,-0.6,88.5.1,,,",
        "A,46.5,7,145.625,FM,minus,,,,",
        "A,46.5,7,145.625,FM,-200,,,,",
        "A,46.5,7,145.625,FM,inf,,,,",
        "A,46.5,7,145.625,FM,nan,,,,",
        "A,46.5,7,439.5,DMR,,,,16,",
        "A,46.5,7,439.5,FM,,,,,tower",
        "A,46.5,7,10368.9,CW,,,,,",  # above 6 GHz only for a beacon
        "A,46.5,7,250001,CW,,,,,beacon",
    ],
)
def test_csv_refuses_a_detail_it_cannot_read(row):
    with pytest.raises(ValueError, match=r"line 2.*shift and tone"):
        repeaters.parse(HEAD + row + "\n")


def osm(**tags):
    tags = {f"{REPEATER}:{k}": v for k, v in tags.items()}
    node = {"type": "node", "id": 1, "lat": 46.5, "lon": 7, "tags": {REPEATER: "TEST", **tags}}
    return sources.parse_overpass({"elements": [node]})["repeaters"]


def test_openstreetmap_shift_and_tone():
    (site,) = osm(frequency_out="145625000", shift="-600000", ctcss="88.5")
    assert site["input"] == 145_025_000 and site["tone"] == "88.5"
    for text, shift in (("-7.6 MHz", -7_600_000), ("600 kHz", 600_000), ("1.2 GHz", 1_200_000_000)):
        (site,) = osm(frequency_out="438.95 MHz", shift=text, dcs="023")
        assert site["input"] - site["freq"] == shift and site["tone"] == "D023N"
    (site,) = osm(frequency_out="438.95 MHz", shift="-7.6", toneburst="1750.0")
    assert "input" not in site and site["tone"] == "1750"
    # One set of tags for two outputs: which one the tone belongs to is unknown.
    assert all("tone" not in s for s in osm(frequency_out="145 MHz;439 MHz", ctcss="88.5"))


def test_openstreetmap_beacon_has_a_place_only():
    assert f'nwr["{sources.OSM_BEACON}"]' in sources.overpass_query(46, 7, 47, 8)
    tags = {sources.OSM_BEACON: "yes", "ref": "TEST/B", "frequency": "144400000"}
    node = {"type": "node", "id": 1, "lat": 46.5, "lon": 7, "tags": tags}
    (site,) = sources.parse_overpass({"elements": [node]})["repeaters"]
    assert site["kind"] == "beacon" and site["name"] == "TEST/B" and "freq" not in site

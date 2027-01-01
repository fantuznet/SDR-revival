"""Shift, tone and colour code: one spelling from CSV files, OpenStreetMap and stored lists."""

import pytest

from sdrdsp.rfmap import repeaters, sources, store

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


UK = (
    '"CALL","BAND","CHAN","txMHz","rxMHz","CTCSS","QTHR","WHERE","lat","lon",'
    '"ANALOG","DMR","DSTAR","FUSION"\n'
)


@pytest.mark.parametrize("yes,no", [("Y", "N"), ("1", "0"), ("YES", "no"), ("X", "")])
def test_the_download_of_ukrepeater_net(yes, no, tmp_path):
    """Its columns as described by others who read it: the yes and no were not seen."""
    text = UK + (
        f'"TT0AA","2M","RV53","145.6625","145.0625","88.5","","TOWN",51.5,-0.1,{yes},{no},{no},{yes}\n'
        f'"TT0BB","70CM","","439.35","430.35","","","TOWN",51.6,-0.2,{no},{yes},{yes},{no}\n'
        f'"TT0CC","70CM","","430.9","438.5","not applicable","","",51.7,-0.3,{no},{no},{no},{no}\n'
        f'"TT0DD","2M","","145.7","145.1","77.0","","","","",{yes},{no},{no},{no}\n'
        f'"TT0EE","2M","","","145.1","77.0","","",51.7,-0.3,{yes},{no},{no},{no}\n'
    )
    (a, b, c), left_out = repeaters.read(text)
    assert left_out == 2  # no place, no output
    assert (a["freq"], a["input"], a["tone"]) == (145_662_500, 145_062_500, "88.5")
    assert (a["mode"], b["mode"], c["mode"]) == ("FM/C4FM", "DMR/D-STAR", "")
    assert "tone" not in c
    done = store.import_text(tmp_path, "repeaters", text)
    assert done["added"] == 3 and done["left_out"] == 2


def test_only_a_row_without_a_place_may_be_missing_from_your_own_list():
    good = "A,46.5,7,145.625,FM,,,,,\n"
    assert repeaters.read(HEAD + good + "B,,,145.6,FM,,,,,\n")[1] == 1
    for bad in ("B,46.5,,145.6,FM,,,,,", "B,46.5,7,,FM,,,,,"):
        with pytest.raises(ValueError, match="line 3"):
            repeaters.parse(HEAD + good + bad + "\n")
    with pytest.raises(ValueError, match="with a position"):
        repeaters.parse(HEAD + "B,,,145.6,FM,,,,,\n")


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

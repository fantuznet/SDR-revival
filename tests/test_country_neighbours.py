"""Liechtenstein, Belgium, the Netherlands, Luxembourg, Canada and Australia.

The ranges are typed here a second time, from the texts that the country files
name, so that a slip in a file does not pass. Places are towns.
"""

import pytest

from sdrdsp import bands, countries, site, txplan
from sdrdsp.countries.where import locate

K, M, G = 10**3, 10**6, 10**9
DATA = countries.HERE / "data"

RANGES = {
    # Frequency allocation plan of 1 January 2026 up to 2450 MHz, RIR1101-25 for 70 MHz
    "LI-GENERAL": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (1810 * K, 2000 * K), (3500 * K, 3800 * K),
        (5351.5 * K, 5366.5 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M),
        (18.068 * M, 18.168 * M), (21 * M, 21.45 * M), (24.89 * M, 24.99 * M), (28 * M, 29.7 * M),
        (50 * M, 52 * M), (70 * M, 70.0375 * M), (70.1125 * M, 70.5 * M), (144 * M, 146 * M),
        (430 * M, 440 * M), (1240 * M, 1300 * M), (2300 * M, 2450 * M),
    ],
    "LI-LIMITED": [(144 * M, 146 * M), (430 * M, 440 * M)],  # FFV, article 46
    # BIPT decision of 24 May 2019, classes A (ON4 to ON9, ON1), B (ON2), C (ON3)
    "BE-A": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (1810 * K, 2000 * K), (3500 * K, 3800 * K),
        (5351.5 * K, 5366.5 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M),
        (18.068 * M, 18.168 * M), (21 * M, 21.45 * M), (24.89 * M, 24.99 * M), (28 * M, 29.7 * M),
        (50 * M, 52 * M), (70.1125 * M, 70.4125 * M), (144 * M, 146 * M), (430 * M, 440 * M),
        (1240 * M, 1300 * M), (2300 * M, 2450 * M), (5650 * M, 5850 * M), (10 * G, 10.5 * G),
        (24 * G, 24.25 * G), (47 * G, 47.2 * G), (76 * G, 81 * G), (122.25 * G, 123 * G),
        (241 * G, 250 * G),
    ],
    "BE-B": [
        (1810 * K, 2000 * K), (3500 * K, 3800 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M),
        (14 * M, 14.35 * M), (18.068 * M, 18.168 * M), (21 * M, 21.45 * M),
        (24.89 * M, 24.99 * M), (28 * M, 29.7 * M), (50 * M, 52 * M), (144 * M, 146 * M),
        (430 * M, 440 * M),
    ],
    "BE-C": [
        (3500 * K, 3800 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M),
        (21 * M, 21.45 * M), (28 * M, 29.7 * M), (144 * M, 146 * M), (430 * M, 440 * M),
    ],
    # Staatscourant 2015, 44086 with the changes 2017, 17502; 2021, 31799; 2023, 31710; 2024, 18998
    "NL-F": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (1810 * K, 1880 * K), (3500 * K, 3800 * K),
        (5351.5 * K, 5366.5 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M),
        (18.068 * M, 18.168 * M), (21 * M, 21.45 * M), (24.89 * M, 24.99 * M), (28 * M, 29.7 * M),
        (50 * M, 52 * M), (70 * M, 70.5 * M), (144 * M, 146 * M), (430 * M, 440 * M),
        (1240 * M, 1300 * M), (2320 * M, 2400 * M), (3400 * M, 3410 * M), (5650 * M, 5850 * M),
        (10 * G, 10.5 * G), (24 * G, 24.25 * G), (47 * G, 47.2 * G), (76 * G, 81.5 * G),
        (122.25 * G, 123 * G), (134 * G, 141 * G), (241 * G, 250 * G),
    ],
    "NL-N": [
        (7 * M, 7.2 * M), (14 * M, 14.35 * M), (28 * M, 29.7 * M), (144 * M, 146 * M),
        (430 * M, 440 * M),
    ],
    # ILR, Guide du radioamateur 2024, annex 5.1.4
    "LU-HAREC": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (1810 * K, 2000 * K), (3500 * K, 3800 * K),
        (5351.5 * K, 5366.5 * K), (7 * M, 7.2 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M),
        (18.068 * M, 18.168 * M), (21 * M, 21.45 * M), (24.89 * M, 24.99 * M), (28 * M, 29.7 * M),
        (50 * M, 52 * M), (70.15 * M, 70.25 * M), (144 * M, 146 * M), (430 * M, 440 * M),
        (1240 * M, 1270 * M), (2300 * M, 2450 * M), (3400 * M, 3410 * M), (5650 * M, 5850 * M),
        (10 * G, 10.5 * G), (24 * G, 24.25 * G), (47 * G, 47.2 * G), (76 * G, 81 * G),
        (134 * G, 141 * G), (241 * G, 250 * G),
    ],
    "LU-BASE": [(28 * M, 29.7 * M), (144 * M, 146 * M), (430 * M, 440 * M)],
    # RBR-4 issue 3, schedule I
    "CA-ADVANCED": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (1800 * K, 2000 * K), (3500 * K, 4000 * K),
        (5330.6 * K, 5333.4 * K), (5346.6 * K, 5349.4 * K), (5351.5 * K, 5366.5 * K),
        (5371.6 * K, 5374.4 * K), (5403.6 * K, 5406.4 * K), (7 * M, 7.3 * M),
        (10.1 * M, 10.15 * M), (14 * M, 14.35 * M), (18.068 * M, 18.168 * M), (21 * M, 21.45 * M),
        (24.89 * M, 24.99 * M), (28 * M, 29.7 * M), (50 * M, 54 * M), (144 * M, 148 * M),
        (222 * M, 225 * M), (430 * M, 450 * M), (902 * M, 928 * M), (1240 * M, 1300 * M),
        (2300 * M, 2450 * M), (3300 * M, 3500 * M), (5650 * M, 5925 * M), (10 * G, 10.5 * G),
        (24 * G, 24.25 * G), (47 * G, 47.2 * G), (76 * G, 81.5 * G), (122.25 * G, 123 * G),
        (134 * G, 141 * G), (241 * G, 250 * G),
    ],
    # Class Licence 2023, tables C, B and A
    "AU-ADVANCED": [
        (135.7 * K, 137.8 * K), (472 * K, 479 * K), (3500 * K, 3700 * K), (3776 * K, 3800 * K),
        (7 * M, 7.3 * M), (10.1 * M, 10.15 * M), (14 * M, 14.35 * M), (18.068 * M, 18.168 * M),
        (21 * M, 21.45 * M), (24.89 * M, 24.99 * M), (28 * M, 29.7 * M), (50 * M, 54 * M),
        (144 * M, 148 * M), (430 * M, 450 * M), (1240 * M, 1300 * M), (2300 * M, 2302 * M),
        (2400 * M, 2450 * M), (3300 * M, 3400 * M), (5650 * M, 5850 * M), (10 * G, 10.5 * G),
    ],
    "AU-STANDARD": [
        (3500 * K, 3700 * K), (7 * M, 7.3 * M), (14 * M, 14.35 * M), (21 * M, 21.45 * M),
        (28 * M, 29.7 * M), (50 * M, 54 * M), (144 * M, 148 * M), (430 * M, 450 * M),
        (1240 * M, 1300 * M), (2400 * M, 2450 * M), (5650 * M, 5850 * M),
    ],
    "AU-FOUNDATION": [
        (3500 * K, 3700 * K), (7 * M, 7.3 * M), (21 * M, 21.45 * M), (28 * M, 29.7 * M),
        (144 * M, 148 * M), (430 * M, 450 * M),
    ],
}  # fmt: skip


@pytest.fixture(autouse=True)
def no_settings(monkeypatch, tmp_path):
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRDSP_TX_BANDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRDSP_COUNTRIES_DIR", str(tmp_path / "countries"))
    monkeypatch.setattr(site, "STATIONS", tmp_path / "stations.yaml")
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", tmp_path / "none.toml")
    monkeypatch.setattr(bands, "REPO_BANDS_FILE", tmp_path / "none.toml")


@pytest.mark.parametrize("licence", RANGES)
def test_ranges(licence):
    assert list(bands.ceiling(licence)) == [(round(a), round(b)) for a, b in RANGES[licence]]


@pytest.mark.parametrize(
    ("code", "low", "power"),
    [
        ("LI", 145 * M, {"GENERAL": "1000 W PEP", "LIMITED": "50 W PEP"}),
        ("LI", 70.2 * M, {"GENERAL": "25 W ERP"}),
        ("BE", 1.9 * M, {"A": "150 W unstated", "B": "100 W unstated"}),
        ("BE", 14.1 * M, {"A": "1500 W unstated", "B": "100 W unstated", "C": "25 W unstated"}),
        ("BE", 434 * M, {"A": "200 W unstated", "B": "50 W unstated", "C": "50 W unstated"}),
        ("BE", 1260 * M, {"A": "0.0199 W EIRP"}),  # ECC/DEC/(25)01, ahead of the Belgian text
        ("NL", 7.1 * M, {"F": "400 W PEP", "N": "100 W PEP"}),
        ("NL", 50.2 * M, {"F": "120 W PEP"}),
        ("NL", 51 * M, {"F": "30 W PEP"}),
        ("NL", 433 * M, {"F": "400 W PEP", "N": "25 W PEP"}),
        ("LU", 1.82 * M, {"HAREC": "10 W ERP", "NOVICE": "10 W ERP"}),
        ("LU", 145 * M, {"HAREC": "100 W PEP", "NOVICE": "100 W PEP", "BASE": "25 W PEP"}),
        ("LU", 14.1 * M, {"HAREC": "100 W PEP"}),
        ("CA", 5.36 * M, {"ADVANCED": "100 W ERP", "HONOURS": "100 W ERP"}),
        ("CA", 146 * M, {"ADVANCED": "750 W PEP", "HONOURS": "190 W PEP", "BASIC": "190 W PEP"}),
        ("AU", 145 * M, {"ADVANCED": "120 W PEP", "STANDARD": "30 W PEP", "FOUNDATION": "10 W PEP"}),
    ],
)  # fmt: skip
def test_power(code, low, power):
    row = next(b for b in countries.load(code).bands if b.low <= low < b.high)
    assert row.power == power


def test_the_basic_qualification_starts_at_30_mhz():
    """RBR-4: everything above 30 MHz as the others, nothing below."""
    all_bands = countries.load("CA").ranges("HONOURS")
    assert countries.load("CA").ranges("ADVANCED") == all_bands
    assert countries.load("CA").ranges("BASIC") == tuple(s for s in all_bands if s[0] > 30 * M)


def test_kinds_and_widths():
    def why(licence, centre, width, needs):
        return bands.limits(licence).unsuited(centre, width, needs) or ""

    assert "not open to voice" in why("NL-F", 475 * K, 200, ("voice",))
    assert "not open to data" in why("NL-F", 137 * K, 200, ("data",))
    assert why("NL-F", 475 * K, 200, ("cw",)) == ""
    assert "up to 500" in why("NL-F", 10.145 * M, 2.7 * K, ("data",))
    assert "up to 100" in why("CA-ADVANCED", 137 * K, 200, ("cw",))
    assert "up to 2.8" in why("CA-ADVANCED", 5332 * K, 6 * K, ("voice",))
    assert "up to 8" in why("AU-FOUNDATION", 7.2 * M, 16 * K, ("voice",))


@pytest.mark.parametrize(
    ("place", "licence", "air"),
    [
        ((47.141, 9.521), "CH-HB9", "HB0/HB9XYZ"),  # Vaduz
        ((47.141, 9.521), "CH-HB3", "HB0Y/HB3XYZ"),
        ((50.85, 4.35), "CH-HB9", "ON/HB9XYZ"),  # Brussels
        ((50.85, 4.35), "CH-HB3", "ON/HB3XYZ"),
        ((52.37, 4.9), "CH-HB9", "PA/HB9XYZ"),  # Amsterdam
        ((52.37, 4.9), "CH-HB3", "PD/HB3XYZ"),
        ((49.61, 6.13), "CH-HB9", "LX/HB9XYZ"),  # Luxembourg
        ((49.61, 6.13), "CH-HB3", "LX6/HB3XYZ"),
        ((-33.87, 151.21), "CH-HB9", "VK/HB9XYZ"),  # Sydney
        ((43.65, -79.38), "CH-HB9", "VE3/HB9XYZ"),  # Toronto
        ((45.50, -73.57), "CH-HB9", "VE2/HB9XYZ"),  # Montreal
        ((44.65, -63.58), "CH-HB9", "VE1/HB9XYZ"),  # Halifax
        ((49.90, -97.14), "CH-HB9", "VE4/HB9XYZ"),  # Winnipeg
        ((50.45, -104.61), "CH-HB9", "VE5/HB9XYZ"),  # Regina
        ((51.05, -114.07), "CH-HB9", "VE6/HB9XYZ"),  # Calgary
        ((49.28, -123.12), "CH-HB9", "VE7/HB9XYZ"),  # Vancouver
        ((62.45, -114.37), "CH-HB9", "VE8/HB9XYZ"),  # Yellowknife
        ((45.96, -66.64), "CH-HB9", "VE9/HB9XYZ"),  # Fredericton
        ((47.56, -52.71), "CH-HB9", "VO1/HB9XYZ"),  # St. John's, Newfoundland
        ((53.30, -60.33), "CH-HB9", "VO2/HB9XYZ"),  # Goose Bay, Labrador
        ((63.75, -68.52), "CH-HB9", "VY0/HB9XYZ"),  # Iqaluit
        ((60.72, -135.06), "CH-HB9", "VY1/HB9XYZ"),  # Whitehorse
        ((46.24, -63.13), "CH-HB9", "VY2/HB9XYZ"),  # Charlottetown
        ((49.15, -125.9), "CH-HB9", "VE7/HB9XYZ"),  # Tofino, outside the thinned coast line
    ],
)
def test_visitors(place, licence, air):
    held = bands.limits(licence, locate(*place))
    assert held.visitor and held.segments
    assert txplan.on_air(air.rpartition("/")[2], held) == air


def test_two_provinces_at_the_ottawa_river():
    held = bands.limits("CH-HB9", locate(45.42, -75.70))
    assert held.prefixes == ("VE3", "VE2")
    assert txplan.on_air("HB9XYZ", held, "VE2") == "VE2/HB9XYZ"
    with pytest.raises(txplan.PlanError, match="VE3/HB9XYZ or VE2/HB9XYZ"):
        txplan.on_air("VE7/HB9XYZ", held)


def test_a_foreign_novice_is_silent_where_the_country_takes_none():
    for place in ((43.65, -79.38), (-33.87, 151.21)):
        with pytest.raises(bands.TxNotAllowed, match="does not accept"):
            bands.limits("CH-HB3", locate(*place))


@pytest.mark.parametrize(
    ("call", "licences"),
    [
        ("HB0XYZ", ("LI-GENERAL",)),
        ("HB0YAB", ("LI-LIMITED",)),
        ("ON4XYZ", ("BE-A",)),
        ("ON3XYZ", ("BE-C",)),
        ("PD1XYZ", ("NL-N",)),
        ("PA1XYZ", ("NL-F",)),
        ("PI4XYZ", ()),  # clubs and relays: the form of the RDI names PA to PH
        ("LX1XYZ", ("LU-HAREC",)),
        ("LX6XYZ", ("LU-NOVICE",)),
        ("VE3XYZ", ("CA-ADVANCED", "CA-HONOURS", "CA-BASIC")),
        ("VK2XYZ", ("AU-ADVANCED", "AU-STANDARD", "AU-FOUNDATION")),
        ("VP9XYZ", ()),  # Bermuda
        ("VR2XYZ", ()),  # Hong Kong
    ],
)
def test_calls(call, licences):
    assert countries.licences_of(call) == licences


@pytest.mark.parametrize("path", sorted(DATA.glob("*.toml")), ids=lambda p: p.stem)
def test_every_file_says_where_its_numbers_come_from(path):
    text = path.read_text(encoding="utf-8")
    c = countries.load(path.stem)
    assert len(text) < countries.MAX_FILE_BYTES / 4
    assert "\u2014" not in text and "\u2192" not in text
    assert all(s.get("about") and s.get("date") for s in c.sources)
    assert all(countries.watts(p)[0] > 0 for b in c.bands for p in b.power.values())
    assert c.unattended.get("url", "").startswith("https://")

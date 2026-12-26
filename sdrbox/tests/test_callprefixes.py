"""The worldwide prefix table, visitor calls, and agreement with sdrdsp's country files."""

import re
import tomllib
from pathlib import Path

import pytest

from sdrbox import callprefixes, callsigns

REPO = Path(__file__).resolve().parents[2]
COUNTRY_FILES = sorted((REPO / "sdrdsp/countries/data").glob("*.toml"))


def test_every_iso_code_is_well_formed_and_named():
    codes = {iso for iso, _ in callprefixes.AREAS.values()} | set(callprefixes.NAMES)
    assert all(re.fullmatch("[A-Z]{2}", iso) for iso in codes)
    assert set(callprefixes._BY_SERIES.values()) == set(callprefixes.NAMES)
    assert not callprefixes.REGION_2 & callprefixes.REGION_3
    assert set(callprefixes.LICENSED_BY.values()) <= set(callprefixes.NAMES)


@pytest.mark.parametrize("text", ["XX: AA-AC AB", "XX: K\nYY: K"])
def test_a_series_listed_twice_is_an_error(text):
    with pytest.raises(ValueError, match="listed twice"):
        callprefixes._series(text)


@pytest.mark.parametrize(
    "call,iso,name",
    [
        ("HB9XYZ", "CH", "Switzerland"),
        ("HB0XYZ", "LI", "Liechtenstein"),
        ("TK1ABC", "FR", "Corsica"),
        ("IS0ABC", "IT", "Sardinia"),
        ("GM0ABC", "GB", "Scotland"),
        ("2W0ABC", "GB", "Wales"),
        ("M7ABC", "GB", "England"),
        ("MJ0ABC", "JE", "Jersey"),
        ("EA8ABC", "ES", "Spain"),
        ("NH6AB", "US", "Hawaii"),
        ("AL7AB", "US", "Alaska"),
        ("WP4ABC", "PR", "Puerto Rico"),
        ("KH2AB", "GU", "Guam"),
        ("FM5AB", "MQ", "Martinique"),
        ("VK2ABC", "AU", "Australia"),
        ("ZL1ABC", "NZ", "New Zealand"),
        ("7N1ABC", "JP", "Japan"),
        ("BV2AB", "TW", "Taiwan"),
        ("BG4ABC", "CN", "China"),
        ("9M2ABC", "MY", "Malaysia"),
        ("LU1ABC", "AR", "Argentina"),
        ("3D2AB", "FJ", "Fiji"),
        ("3DA0AB", "SZ", "Eswatini"),
        ("VP2EAB", "AI", "Anguilla"),
        ("SU1AB", "EG", "Egypt"),
        ("ST2AB", "SD", "Sudan"),
        ("D2AB", "AO", "Angola"),  # not Germany
    ],
)
def test_calls_worldwide(call, iso, name):
    assert callsigns.is_ham(call)
    assert callsigns.country(call) == name
    assert callsigns.station_in(call) == callsigns.licensed_in(call) == iso


@pytest.mark.parametrize(
    "call,place,licence",
    [
        ("F/HB9XYZ", "FR", "CH"),
        ("F/HB9XYZ/P", "FR", "CH"),
        ("W6/HB9XYZ", "US", "CH"),
        ("MM/HB9XYZ", "GB", "CH"),  # Scotland, not maritime mobile
        ("M/HB9XYZ", "GB", "CH"),
        ("MD/HB9XYZ", "IM", "CH"),
        ("HB9XYZ/VE3", "CA", "CH"),
        ("HB9XYZ/P", "CH", "CH"),
        ("HB9XYZ/M", "CH", "CH"),
        ("HB9XYZ/4", "CH", "CH"),
        ("HB9XYZ/MM", None, "CH"),  # at sea
        ("HB9XYZ/AM", None, "CH"),
        ("HB9XYZ-9", "CH", "CH"),
        ("VP2E/W1A", "AI", "US"),
        ("QQ9ZZ", None, None),
        ("/", None, None),
        ("", None, None),
    ],
)
def test_where_a_station_is_and_who_licensed_it(call, place, licence):
    assert callsigns.station_in(call) == place
    assert callsigns.licensed_in(call) == licence


def test_names_shown_for_visitors():
    assert callsigns.country("MM/HB9XYZ") == "Scotland"
    assert callsigns.country("HB9XYZ/MM") == "Switzerland"
    assert callsigns.country("TK/F4ABC") == "Corsica"
    assert callsigns.is_ham("VP2E/HB9XYZ")


def test_licence_country_suggestion():
    want = {"KP4ABC": "US", "GM0ABC": "GB", "MU0ABC": "GB", "W6/HB9XYZ": "CH", "JA1ABC": "JP"}
    assert {c: callsigns.licence_country(c) for c in want} == want
    # Guam is in ITU Region 3, so the band plan of the mainland is no help there.
    assert callsigns.licence_country("KH2AB") == "GU"
    assert callsigns.licence_country("WIDE") == "US" and not callsigns.is_ham("WIDE")
    assert callsigns.licence_country("QRP") is None


def test_itu_regions():
    want = {"CH": 1, "US": 2, "GL": 2, "JP": 3, "IR": 3, "RU": 1, "au": 3, "ZZ": None, "": None}
    assert {c: callprefixes.itu_region(c) for c in want} == want


def _prefixes(calls: str) -> set[str]:
    """The prefixes in a `calls` text such as "EA, EB, EC" or "DB to DM"."""
    return set(re.findall(r"\b(?:[A-Z]{1,2}[0-9]?|2[A-Z][0-9])\b", calls))


@pytest.mark.checkout
@pytest.mark.parametrize("path", COUNTRY_FILES, ids=lambda p: p.stem)
def test_prefixes_agree_with_the_country_files(path):
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    code = data["code"]
    assert callprefixes.itu_region(code) == data["itu_region"]

    def rules_of(prefix: str) -> str | None:
        return callsigns.licence_country(prefix)

    for lic in data["licence"]:
        for prefix in _prefixes(lic.get("calls", "")):
            assert rules_of(prefix) == code, prefix
    for visitor in data.get("visitor", []):
        assert callprefixes.lookup(visitor["prefix"])[0] == code
        for area, prefix in visitor.get("areas", {}).items():
            iso = callprefixes.lookup(prefix)[0]
            # ES has its own area codes (IC, EA) that are no countries.
            assert iso == area.split("-")[0] or (code == "ES" and iso == "ES"), prefix
            assert rules_of(prefix) == code
    covered = {c for c in data["covers"] if c in callprefixes.KNOWN and code != "ES"}
    assert covered <= {code, *(k for k, v in callprefixes.LICENSED_BY.items() if v == code)}


@pytest.mark.checkout
def test_sdrdsp_has_the_same_itu_regions():
    text = (REPO / "sdrdsp/propagation/countrybands.py").read_text(encoding="utf-8")
    for name in ("REGION_2", "REGION_3"):
        codes = re.search(rf'^_{name} = """(.*?)"""', text, re.S | re.M).group(1).split()
        assert len(codes) == len(set(codes)) and set(codes) == getattr(callprefixes, name)


@pytest.mark.checkout
def test_there_are_country_files_to_compare():
    assert COUNTRY_FILES

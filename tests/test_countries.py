"""Country files, border lookup and the transmit limits made from them.

Positions are towns and well-known places, never a real station's.
"""

import datetime
import json
from pathlib import Path

import pytest

from sdrdsp import bands, countries, site, txplan
from sdrdsp.countries import report
from sdrdsp.countries.where import Where, locate

ROOT = Path(__file__).resolve().parents[1]

K, M, G = 10**3, 10**6, 10**9
GENEVA = (46.204, 6.143)
ANNEMASSE = (46.194, 6.235)  # France, a kilometre from Geneva
COMO = (45.808, 9.085)
SAN_FRANCISCO = (37.77, -122.42)
COLDSTREAM = (55.652, -2.25)  # Scotland, on the river that is the border
CARHAM = (55.639, -2.323)  # England, on its other bank

# OFCOM, "Art. 6 VVNF Frequency bands allocated to the radio amateur service",
# 27.10.2025, as it was typed into sdrdsp/bands.py before the country files.
SWISS = {
    "HB9": [
        (135_700, 137_800), (472 * K, 479 * K), (1810 * K, 2000 * K), (3500 * K, 3800 * K),
        (5_351_500, 5_366_500), (7000 * K, 7200 * K), (10_100 * K, 10_150 * K),
        (14_000 * K, 14_350 * K), (18_068 * K, 18_168 * K), (21_000 * K, 21_450 * K),
        (24_890 * K, 24_990 * K), (28_000 * K, 29_700 * K), (50 * M, 52 * M),
        (70_000 * K, 70_037_500), (70_112_500, 70_500 * K), (144 * M, 146 * M),
        (430 * M, 440 * M), (1240 * M, 1300 * M), (2300 * M, 2450 * M), (5650 * M, 5850 * M),
        (10_000 * M, 10_500 * M), (24_000 * M, 24_250 * M), (47_000 * M, 47_200 * M),
        (76_000 * M, 81_500 * M), (122_250 * M, 123_000 * M), (134 * G, 141 * G),
        (241 * G, 250 * G),
    ],
    "HB3": [
        (1810 * K, 2000 * K), (3500 * K, 3800 * K), (21_000 * K, 21_450 * K),
        (28_000 * K, 29_700 * K), (144 * M, 146 * M), (430 * M, 440 * M),
    ],
}  # fmt: skip


@pytest.fixture(autouse=True)
def no_settings(monkeypatch, tmp_path):
    """No position, band file or country files of the computer the tests run on."""
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRDSP_TX_BANDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRDSP_COUNTRIES_DIR", str(tmp_path / "countries"))
    monkeypatch.setattr(site, "STATIONS", tmp_path / "stations.yaml")
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", tmp_path / "none.toml")
    monkeypatch.setattr(bands, "REPO_BANDS_FILE", tmp_path / "none.toml")


@pytest.fixture
def stand(monkeypatch):
    def at(position):
        monkeypatch.setenv("SDRBOX_LAT", str(position[0]))
        monkeypatch.setenv("SDRBOX_LON", str(position[1]))

    return at


# -- the files -------------------------------------------------------------------


def test_built_in_countries():
    assert set(countries.known()) == {"AT", "CH", "DE", "ES", "FR", "GB", "IT", "US"}
    assert countries.problems() == {}


def test_swiss_limits_did_not_change():
    ch = countries.load("CH")
    for cls, ranges in SWISS.items():
        assert list(ch.ranges(cls)) == ranges
        assert list(bands.ceiling(f"CH-{cls}")) == ranges


@pytest.mark.parametrize("code", ["AT", "CH", "DE", "ES", "FR", "GB", "IT", "US"])
def test_country_file(code):
    c = countries.load(code)
    assert code in c.covers and c.regulator and c.sources
    assert datetime.date(2026, 1, 1) <= datetime.date.fromisoformat(c.checked)
    assert all(str(s["url"]).startswith("https://") and s["title"] for s in c.sources)
    assert c.unattended.get("rule") and c.visitor("full")
    # Outside its ITU region's bands only where the file says so (GB and US extras).
    fence = countries.itu_bands(c.itu_region)
    outside = [b for b in c.bands if not any(a <= b.low and b.high <= z for a, z in fence)]
    assert not outside or code in ("GB", "US")
    for v in c.visitors:
        assert set(v.areas) <= {
            "FR-20R",
            "ES-IB",
            "GB-SCT",
            "GB-WLS",
            "GB-NIR",
            "US-HI",
            "US-AK",
        } | (set(c.covers) - {code})


def test_places_with_the_rules_of_another_country():
    assert countries.load("JE").code == "GB"
    assert countries.load("pr").code == "US"
    assert countries.covering("LI") is None
    with pytest.raises(countries.CountryError, match="no rules for country 'LI'"):
        countries.load("LI")


OWN = """
code = "NL"
name = "Netherlands"
itu_region = 1
checked = 2026-12-26
[[source]]
title = "made up for a test"
url = "https://example.org/bands"
[[licence]]
id = "F"
name = "Full"
cept = "full"
[[visitor]]
cept = "full"
as = "F"
prefix = "PA"
[[band]]
name = "2 m"
low = "144M"
high = "146M"
status = "primary"
power = {F = "400 W PEP"}
"""


@pytest.fixture
def own(tmp_path):
    folder = tmp_path / "countries"
    folder.mkdir()

    def write(text, name="nl.toml"):
        (folder / name).write_text(text, encoding="utf-8")

    return write


def test_a_country_of_ones_own(own, stand):
    own(OWN)
    assert "NL-F" in bands.licences() and not countries.load("NL").builtin
    stand((52.37, 4.9))  # Amsterdam
    assert [(b.name, b.low, b.high) for b in bands.load_tx_bands()] == [("2 m", 144e6, 146e6)]
    assert txplan.summary("hackrf", 145.5e6, "cw", "HB9XYZ")["on_air"] == "PA/HB9XYZ"


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ('high = "146M"', 'high = "148M"', "outside the amateur bands of ITU Region 1"),
        ('low = "144M"\nhigh = "146M"', 'low = "88M"\nhigh = "108M"', "outside the amateur"),
        ('code = "NL"', 'code = "CH"', "CH already has a file"),
        ('itu_region = 1', 'itu_region = 1\ncovers = ["NL", "FR"]', "FR already has a file"),
        ("[[source]]", "[[other]]", "at least one"),
        ("checked = 2026-12-26", 'checked = "today"', "checked must be"),
        ("400 W PEP", "lots", "want e.g."),
        ("itu_region = 1", "itu_region = 2", "NL lies in ITU Region 1"),
        ("itu_region = 1", 'itu_region = 1\ncovers = ["NL", "BE"]', "speaks for NL alone"),
        ('as = "F"', 'as = ["F"]', "visitor"),
        ('as = "F"', 'as = "X"', "visitor"),
        ("{F =", "{G =", "declared licence classes"),
        ("itu_region = 1", "itu_region = 9", "itu_region"),
        ('code = "NL"', "code = ", "Invalid value"),
    ],
)  # fmt: skip
def test_own_file_that_cannot_be_used(own, old, new, why):
    assert old in OWN
    own(OWN.replace(old, new))
    assert set(countries.known()) == {"AT", "CH", "DE", "ES", "FR", "GB", "IT", "US"}
    assert why in countries.problems()["nl.toml"]
    assert list(countries.load("CH").ranges("HB9")) == SWISS["HB9"]


def test_own_file_too_large(own):
    own(OWN + "#" * countries.MAX_FILE_BYTES)
    assert "larger than" in countries.problems()["nl.toml"]


# -- where ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "code", "area"),
    [
        (GENEVA, "CH", None),
        (ANNEMASSE, "FR", None),
        (COMO, "IT", None),
        ((45.968, 8.971), "IT", None),  # Campione d'Italia, inside Switzerland
        ((47.697, 8.690), "DE", None),  # Büsingen, inside Switzerland
        ((42.464, 1.982), "ES", None),  # Llívia, inside France
        ((41.9029, 12.4534), "VA", None),
        ((55.95, -3.19), "GB", "GB-SCT"),
        ((41.92, 8.74), "FR", "FR-20R"),  # Ajaccio
        ((39.57, 2.65), "ES", "ES-IB"),  # Palma
        ((28.46, -16.25), "IC", None),  # Tenerife
        ((49.43, -2.36), "GG", None),  # Sark, with an outline of its own
        ((54.3932, -4.899), "IM", None),  # off the Isle of Man, nearer than Great Britain
        ((21.31, -157.86), "US", "US-HI"),
        ((18.46, -66.10), "PR", None),
        ((35.68, 139.69), "JP", None),
        ((-16.8, 179.99), "FJ", None),
        ((40.0, -40.0), None, None),  # the Atlantic
    ],
)
def test_locate(position, code, area):
    where = locate(*position)
    assert (where.code, where.area) == (code, area)
    assert where.also == ()


def test_locate_near_a_border():
    where = locate(*GENEVA)
    assert where.borders[0].code == "FR" and 3 < where.borders[0].km < 6
    vatican = locate(41.9029, 12.4534)  # no holes in the outlines: Italy starts at its edge
    assert vatican.borders[0].code == "IT" and vatican.borders[0].km < 1
    # On the line itself both sides count.
    lat, lon = GENEVA
    b = where.borders[0]
    import math

    lat += b.km / 111.195 * math.cos(math.radians(b.bearing))
    lon += b.km / 111.195 / math.cos(math.radians(lat)) * math.sin(math.radians(b.bearing))
    assert set(locate(lat, lon).codes) == {"CH", "FR"}


@pytest.mark.parametrize("bad", [(91, 0), (0, 999), (float("nan"), 0), ("x", 1), (None, None)])
def test_locate_refuses_no_position(bad):
    with pytest.raises(ValueError, match="not a position"):
        locate(*bad)


# -- limits -----------------------------------------------------------------------


def test_without_a_position_the_rules_of_home():
    held = bands.limits("CH-HB9")
    assert held.where is None and list(held.segments) == SWISS["HB9"]
    assert "no position saved" in held.text


def test_a_visitor_gets_what_both_countries_allow(stand):
    stand(ANNEMASSE)
    held = bands.limits("CH-HB9")
    assert (1810 * K, 1850 * K) in held.segments  # France stops at 1850 kHz
    assert not any(a < 71 * M and b > 70 * M for a, b in held.segments)  # no 4 m in France
    for a, b in held.segments:
        assert bands.within_ceiling(a, b, "CH-HB9")
    assert "as a visitor in France" in held.text


@pytest.mark.parametrize("licence", ["CH-HB9", "CH-HB3", "FR-HAREC", "DE-E", "US-EXTRA", "GB-FULL"])
@pytest.mark.parametrize("position", [GENEVA, ANNEMASSE, COMO, SAN_FRANCISCO, (51.5, -0.12)])
def test_abroad_never_more_than_at_home(licence, position):
    try:
        held = bands.limits(licence, locate(*position))
    except bands.TxNotAllowed:
        return
    home = bands.ceiling(licence)
    assert held.segments
    assert all(any(a <= low and high <= b for a, b in home) for low, high in held.segments)


@pytest.mark.parametrize(
    ("licence", "position", "why"),
    [
        ("CH-HB3", ANNEMASSE, "France does not accept the licence CH-HB3"),
        ("CH-HB3", COMO, "Italy does not accept"),
        ("DE-N", GENEVA, "Switzerland does not accept"),
        ("CH-HB9", (35.68, 139.69), "in or next to JP"),
        ("CH-HB9", (47.141, 9.521), "in or next to LI"),
        ("CH-HB9", (40.0, -40.0), "at sea"),
    ],
)
def test_places_where_a_licence_may_not_transmit(licence, position, why):
    with pytest.raises(bands.TxNotAllowed, match=why):
        bands.limits(licence, locate(*position))


def test_on_the_border_both_countries_must_allow_it():
    from sdrdsp.countries.where import Where

    held = bands.limits("CH-HB9", Where("CH", "Switzerland", None, ("FR",), ()))
    assert held.visitor is None  # the call stays the one of home
    assert (1810 * K, 1850 * K) in held.segments
    with pytest.raises(bands.TxNotAllowed, match="at its border"):
        bands.limits("CH-HB3", Where("CH", "Switzerland", None, ("FR",), ()))


def test_check_tx_follows_the_position(stand):
    stand(GENEVA)
    assert bands.check_tx(434.5e6, 434.4e6, 500).name == "70 cm"
    stand(COMO)  # Italy: 434 to 435 MHz is not for amateurs
    with pytest.raises(bands.TxNotAllowed, match="visitor in Italy"):
        bands.check_tx(434.5e6, 434.4e6, 500)
    # A list handed straight to check_tx meets the country as well.
    wide = (bands.Band("70 cm", 430e6, 440e6),)
    with pytest.raises(bands.TxNotAllowed, match="IT-A amateur allocations"):
        bands.check_tx(434.5e6, 434.4e6, 500, wide)
    with pytest.raises(bands.TxNotAllowed, match="IT-A amateur allocations"):
        bands.check_tx(434.5e6, 434.4e6, 500, bands.TxBands(wide, "CH-HB9"))


def test_a_position_that_cannot_be_read_stops_transmitting(tmp_path):
    (tmp_path / "location.yaml").write_text("lat: [", encoding="utf-8")
    with pytest.raises(bands.TxNotAllowed, match="cannot tell which country"):
        bands.load_tx_bands()
    (tmp_path / "location.yaml").write_text("lat: 146\nlon: 6\n", encoding="utf-8")
    with pytest.raises(bands.TxNotAllowed, match="is not `lat` and `lon`"):
        bands.load_tx_bands()
    (tmp_path / "location.yaml").unlink()
    (tmp_path / "stations.yaml").write_text("location: {lat: 45.808, lon: 9.085}\n")
    assert bands.load_tx_bands().limits.where.code == "IT"
    # The dashboard's position wins, as everywhere else.
    (tmp_path / "location.yaml").write_text("lat: 46.204\nlon: 6.143\n", encoding="utf-8")
    assert bands.load_tx_bands().limits.where.code == "CH"
    (tmp_path / "location.yaml").write_text("lat: .nan\nlon: 6\n", encoding="utf-8")
    with pytest.raises(bands.TxNotAllowed):
        bands.load_tx_bands()


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("location.yaml", "latitude: 48.85\nlongitude: 2.35\n"),
        ("location.yaml", "position: {lat: 48.85, lon: 2.35}\n"),
        ("location.yaml", "lat: 48.85\n"),
        ("location.yaml", "48.85, 2.35\n"),
        ("stations.yaml", "location: {latitude: 48.85, longitude: 2.35}\n"),
        ("stations.yaml", "location: 48.85 2.35\n"),
        ("stations.yaml", "Location: {lat: 48.85, lon: 2.35}\n"),
        ("stations.yaml", "devices: {}\nlat: 48.85\nlon: 2.35\n"),
    ],
)
def test_a_position_written_another_way_is_not_taken_for_none(tmp_path, file, text):
    (tmp_path / file).write_text(text, encoding="utf-8")
    with pytest.raises(bands.TxNotAllowed, match="cannot tell which country"):
        bands.load_tx_bands()


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("location.yaml", ""),
        ("location.yaml", "lat: null\nlon: null\n"),
        ("stations.yaml", "devices: {}\n"),
        ("stations.yaml", "location: {alt: 400}\n"),
        ("stations.yaml", "location:\n"),
    ],
)
def test_no_position_means_the_rules_of_home(tmp_path, file, text):
    (tmp_path / file).write_text(text, encoding="utf-8")
    assert bands.load_tx_bands().limits.where is None


def test_band_file_with_only_a_licence(tmp_path):
    f = tmp_path / "tx.toml"
    f.write_text('licence = "fr-3"\n')
    assert [(b.name, b.low, b.high) for b in bands.load_tx_bands(f)] == [("2 m", 144e6, 146e6)]
    f.write_text('licence = "US-GENERAL"\n')
    assert bands.load_tx_bands(f)[0] == bands.Band("2 m", 144e6, 148e6)
    f.write_text("")
    with pytest.raises(bands.TxNotAllowed, match="expected 1 to"):
        bands.load_tx_bands(f)


def test_nothing_of_the_band_file_is_open_there(tmp_path, stand):
    f = tmp_path / "tx.toml"
    f.write_text('[[band]]\nname="4 m"\nlow="70.2M"\nhigh="70.4M"\n')
    assert len(bands.load_tx_bands(f)) == 1
    stand(ANNEMASSE)
    with pytest.raises(bands.TxNotAllowed, match=r"no band of .* is open to CH-HB9 as a visitor"):
        bands.load_tx_bands(f)


def test_a_row_open_in_part_of_the_country_is_left_out():
    gb = countries.load("GB")
    assert any(b.partly and b.low == 431 * M for b in gb.bands)  # not around London
    assert not any(a < 431_500 * K < b for a, b in gb.ranges("FULL"))


def test_kinds_and_width_of_signals(tmp_path, monkeypatch):
    f = tmp_path / "tx.toml"
    f.write_text(
        'licence="US-GENERAL"\n[[band]]\nname="2 m"\nlow="144M"\nhigh="148M"\n'
        '[[band]]\nname="30 m"\nlow="10.1M"\nhigh="10.15M"\n'
    )
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(f))
    plan = txplan.summary
    assert plan("hackrf", 144.05e6, "cw", "W1ABC")["band"] == "2 m"
    with pytest.raises(bands.TxNotAllowed, match="not open to voice for US-GENERAL"):
        plan("hackrf", 144.05e6, "nbfm", "W1ABC")
    assert plan("hackrf", 146.5e6, "nbfm", "W1ABC")["band"] == "2 m"
    held = bands.load_tx_bands()
    with pytest.raises(bands.TxNotAllowed, match="not open to voice"):  # not said what it is
        bands.check_tx(10.12e6, 10.12e6, 500, held)
    assert bands.check_tx(10.12e6, 10.12e6, 500, held, ("cw",)).name == "30 m"
    f.write_text('licence="DE-A"\n[[band]]\nname="40 m"\nlow="7M"\nhigh="7.2M"\n')
    with pytest.raises(bands.TxNotAllowed, match=r"up to 2\.700 kHz wide"):
        bands.check_tx(7.1e6, 7.1e6, 9e3)


# -- the callsign on the air --------------------------------------------------------


@pytest.mark.parametrize(
    ("position", "given", "abroad_as", "air"),
    [
        (None, "HB9XYZ", None, "HB9XYZ"),
        (GENEVA, "hb9xyz", "W6", "HB9XYZ"),  # the setting counts abroad only
        (ANNEMASSE, "HB9XYZ", None, "F/HB9XYZ"),
        (ANNEMASSE, "F/HB9XYZ", None, "F/HB9XYZ"),
        ((41.92, 8.74), "HB9XYZ", None, "TK/HB9XYZ"),
        (COMO, "HB9XYZ", None, "I/HB9XYZ"),
        ((40.42, -3.7), "HB9XYZ", None, "EA/HB9XYZ"),
        ((40.42, -3.7), "HB9XYZ", "EA4", "EA4/HB9XYZ"),
        ((40.42, -3.7), "HB9XYZ", "EA8", "EA/HB9XYZ"),  # a setting left over from the islands
        (COLDSTREAM, "HB9XYZ", "MM", "MM/HB9XYZ"),  # the outline puts it in England
        (CARHAM, "M/HB9XYZ", None, "M/HB9XYZ"),  # and this one in Scotland
        ((55.95, -3.19), "HB9XYZ", None, "MM/HB9XYZ"),
        ((49.19, -2.11), "HB9XYZ", None, "MJ/HB9XYZ"),  # Jersey
        ((21.31, -157.86), "HB9XYZ", None, "KH6/HB9XYZ"),
        (SAN_FRANCISCO, "HB9XYZ", "w6", "W6/HB9XYZ"),
        (SAN_FRANCISCO, "W6/HB9XYZ-7", None, "W6/HB9XYZ-7"),
    ],
)
def test_call_on_the_air(position, given, abroad_as, air):
    held = bands.limits("CH-HB9", locate(*position) if position else None)
    assert txplan.on_air(given, held, abroad_as) == air


@pytest.mark.parametrize(
    ("position", "given", "why"),
    [
        (None, "F/HB9XYZ", "no position is saved"),
        (GENEVA, "F/HB9XYZ", "at home in Switzerland"),
        (ANNEMASSE, "I/HB9XYZ", "in France the call is F/HB9XYZ"),
        (SAN_FRANCISCO, "HB9XYZ", "W6/HB9XYZ"),
        (SAN_FRANCISCO, "W/HB9XYZ", "W6/HB9XYZ"),
        (SAN_FRANCISCO, "W\u00b2/HB9XYZ", "W6/HB9XYZ"),
        ((21.31, -157.86), "W6/HB9XYZ", "KH6/HB9XYZ"),
        ((40.42, -3.7), "EA8/HB9XYZ", "the call is EA/HB9XYZ"),
        ((51.5, -0.12), "M6/HB9XYZ", "the call is M/HB9XYZ"),  # M6 is a Foundation call
        (COLDSTREAM, "MW/HB9XYZ", "M/HB9XYZ or MM/HB9XYZ"),
        (COMO, "I2/HB9XYZ", "the call is I/HB9XYZ"),
        (ANNEMASSE, "F/HB9XYZ/P", "not a callsign|the call is"),
        (ANNEMASSE, "", "not a callsign"),
    ],
)
def test_call_that_does_not_fit_the_place(position, given, why):
    held = bands.limits("CH-HB9", locate(*position) if position else None)
    with pytest.raises(txplan.PlanError, match=why):
        txplan.on_air(given, held)


@pytest.mark.parametrize(
    ("licence", "call", "whose"),
    [
        ("CH-HB9", "HB3XYZ", "CH-HB3"),
        ("CH-HB9", "HB3XYZ-7", "CH-HB3"),
        ("CH-HB3", "HB9XYZ", "CH-HB9"),
        ("CH-HB9", "DL1XYZ", "DE-A"),
        ("DE-A", "DO1XYZ", "DE-E"),
        ("DE-E", "DN9XYZ", "DE-N"),
        ("FR-HAREC", "F0XYZ", "FR-3"),
        ("GB-FULL", "MM7XYZ", "GB-FOUNDATION"),
        ("GB-FULL", "2E0XYZ", "GB-INTERMEDIATE"),
        ("US-EXTRA", "HB9XYZ", "CH-HB9"),
        ("CH-HB9", "K6XYZ", "US"),  # the call does not show the class
    ],
)
def test_call_of_another_licence(licence, call, whose):
    with pytest.raises(txplan.PlanError, match=f"is a {whose} call"):
        txplan.on_air(call, bands.limits(licence, None))


@pytest.mark.parametrize(
    ("licence", "call"),
    [
        ("DE-A", "DL1XYZ"),
        ("DE-E", "DO1XYZ"),
        ("FR-HAREC", "TK5XYZ"),
        ("GB-FULL", "GM4XYZ"),
        ("GB-FOUNDATION", "MW7XYZ"),
        ("AT-4", "OE1XYZ"),
        ("US-TECHNICIAN", "KJ6XYZ"),
        ("CH-HB9", "HB4XYZ"),  # in no file: nothing to compare with
    ],
)
def test_call_of_the_licence(licence, call):
    assert txplan.on_air(call, bands.limits(licence, None)) == call


def test_the_flowgraphs_send_the_visitors_call():
    """They plan with GNU Radio's own variables, not with txplan.summary()."""
    for name in ("tx_bladerf_cw_test", "tx_hackrf_nbfm_test"):
        text = (ROOT / "gnuradio" / "flowgraphs" / f"{name}.grc").read_text(encoding="utf-8")
        assert "sdrdsp_tx.on_air(callsign, tx_bands.limits)" in text
        assert "samp_rate, tx_bands)" in text and ", on_air, carrier_s)" in text


def test_fm_on_the_american_short_wave_bands():
    """97.307(f): below 29 MHz no usual FM, and Technicians have SSB alone."""
    held = bands.TxBands(
        bands.default_bands("US-GENERAL"), "US-GENERAL", bands.limits("US-GENERAL", None)
    )
    wide = bands.TxBands((bands.Band("HF", 14.225e6, 14.35e6), bands.Band("10 m", 28.3e6, 29.7e6)),
                         "US-GENERAL", held.limits)  # fmt: skip
    for freq in (14.3e6, 28.4e6, 28.7e6):
        with pytest.raises(bands.SignalNotAllowed, match="wide"):
            bands.check_tx(freq, freq, 9e3, wide, ("voice",))
        assert bands.check_tx(freq, freq, 2.8e3, wide, ("voice",))
    assert bands.check_tx(29.6e6, 29.6e6, 9e3, wide, ("voice",))


def test_at_the_border_the_power_shown_is_that_of_the_country(stand):
    kehl = Where("FR", "France", None, ("DE",), ())  # both tables count
    held = bands.limits("FR-HAREC", kehl)
    assert [x.country.code for x in held.layers] == [
        "FR",
        "DE",
    ] and held.stands.country.code == "FR"
    doc = report.limits_json(held)
    assert doc["layers"][doc["stands"]]["country"] == "FR"
    assert doc["unattended"] == countries.load("FR").unattended
    two = next(r for r in report.compare(held, None) if r["name"] == "2 m")
    assert two["here"]["power"] == "120 W PEP"


def test_visitor_identifies_with_the_prefix(stand):
    stand(ANNEMASSE)
    cw = txplan.summary("hackrf", 145.5e6, "cw", "HB9XYZ")
    assert cw["callsign"] == "HB9XYZ" and cw["on_air"] == "F/HB9XYZ"
    assert "ID F/HB9XYZ" in cw["what"]
    assert [p["power"] for p in cw["power"]] == ["1000 W PEP", "120 W PEP"]
    stand(GENEVA)
    assert cw["seconds"] > txplan.summary("hackrf", 145.5e6, "cw", "HB9XYZ")["seconds"]
    stand(ANNEMASSE)
    aprs = txplan.summary("hackrf", 144.8e6, "aprs", "HB9XYZ-7", aprs_text=">hello")
    # An AX.25 address has no room for the prefix, so the text carries it.
    assert "HB9XYZ-7>APZSDR" in aprs["what"] and aprs["aprs_info"] == ">hello F/HB9XYZ"
    with pytest.raises(txplan.PlanError, match=r"200 characters with F/HB9XYZ"):
        txplan.summary("hackrf", 144.8e6, "aprs", "HB9XYZ-7", aprs_text=">" * 195)


def test_gadget_identifies_with_the_prefix(stand, tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np

    from sdrdsp.gadgets import txpath

    sent = []
    monkeypatch.setattr(txpath, "with_id", lambda iq, call, fm: sent.append(call) or iq)
    args = SimpleNamespace(callsign="HB9XYZ", freq_hz=433.4e6, out=str(tmp_path / "x"), tx=None)
    iq = np.zeros(4800, np.complex64)
    stand(ANNEMASSE)
    txpath.send(args, iq, 10e3, True, "test")
    assert sent == ["F/HB9XYZ"]
    args.freq_hz = 434.5e6
    stand(COMO)
    with pytest.raises(txpath.GadgetError, match=r"refused: .*Italy"):
        txpath.send(args, iq, 10e3, True, "test")


# -- the report ---------------------------------------------------------------------


def test_report_across_the_border(stand):
    stand(GENEVA)
    doc = report.here_json()
    assert doc["allowed"] and doc["licence"] == "CH-HB9" and not doc["visiting"]
    france = doc["across"][0]
    assert france["country"] == "FR" and france["prefix"] == "F" and france["allowed"]
    kinds = {(d["low"], d["high"]): d["kind"] for d in france["bands"]}
    assert kinds[(1850 * K, 2000 * K)] == "only here"
    assert kinds[(144 * M, 146 * M)] == "less there"  # 1000 W against 120 W
    assert kinds[(50 * M, 52 * M)] == "more there"
    assert kinds[(135_700, 137_800)] == "less there"  # 1 W ERP is more than 1 W EIRP
    json.dumps(doc)
    text = report.as_text(doc)
    assert "allowed here, not there" in text and "5351.5 - 5366.5 kHz" in text
    assert "less power there (1 W ERP (1.64 W EIRP) / 1 W EIRP)" in text
    assert doc["locator"] == "JN36be" and "in Switzerland, JN36be" in text
    miles = report.as_text(doc, "miles")
    assert "km away" in text and "mi away" in miles and " km " not in miles


def test_erp_and_eirp_side_by_side():
    here, there = bands.limits("CH-HB9", None), bands.limits("CH-HB9", locate(*ANNEMASSE))
    rows = {r["low"]: r for r in report.compare(here, there)}
    lf = rows[135_700]  # 1 W ERP in Switzerland, 1 W EIRP in France
    assert lf["here"]["power"] == "1 W ERP" and lf["here"]["as_eirp"] == "1.64 W EIRP"
    assert lf["there"]["power"] == "1 W EIRP" and "as_eirp" not in lf["there"]
    # Never for the transmitter's own power, nor where both sides say it the same way.
    for r in rows.values():
        kinds = {s["power"].split()[-1] for s in (r["here"], r["there"]) if s}
        for s in filter(None, (r["here"], r["there"])):
            assert ("as_eirp" in s) == (kinds == {"ERP", "EIRP"} and s["power"].endswith(" ERP"))
    assert all("as_eirp" not in (r["here"] or {}) for r in report.compare(here, here))


@pytest.mark.parametrize(
    "erp, eirp",
    [("1 W ERP", "1.64 W EIRP"), ("5 W ERP", "8.2 W EIRP"), ("1000 W ERP", "1640 W EIRP")],
)
def test_as_eirp(erp, eirp):
    assert report.as_eirp(erp) == eirp


def test_report_where_transmitting_is_not_allowed():
    doc = report.here_json(*ANNEMASSE, licence="ch-hb3")
    assert not doc["allowed"] and "does not accept" in doc["why"]
    assert doc["across"][0]["country"] == "CH" and doc["across"][0]["allowed"]
    assert "No transmitting here" in report.as_text(doc)
    sea = report.here_json(40.0, -40.0)
    assert not sea["allowed"] and sea["across"] == [] and "rules" not in sea
    tokyo = report.here_json(35.68, 139.69)
    assert not tokyo["allowed"] and "JP" in tokyo["why"]
    with pytest.raises(ValueError, match="both"):
        report.here_json(46.2)


def test_report_compares_with_a_country_far_away_and_sees_a_gps_elsewhere():
    doc = report.here_json(*GENEVA, to="US", fix=COMO)
    assert doc["to"]["country"] == "US" and doc["to"]["needs_district"]
    assert {b["kind"] for b in doc["to"]["bands"]} >= {"only here", "more there"}
    assert doc["fix"] == {"country": "IT", "name": "Italy", "elsewhere": True}
    assert not report.here_json(*GENEVA, fix=GENEVA)["fix"]["elsewhere"]
    with pytest.raises(countries.CountryError):
        report.here_json(*GENEVA, to="JP")


def test_country_command_with_a_locator_and_units(capsys, monkeypatch):
    from sdrdsp.__main__ import main

    main(["country", "--locator", "JN36be", "--licence", "CH-HB9", "--json"])
    doc = json.loads(capsys.readouterr().out)
    assert doc["where"]["country"] == "CH" and doc["locator"] == "JN36be"
    at = ["country", "--locator", "JN36be", "--licence", "CH-HB9"]
    main([*at, "--units", "miles"])
    miles = capsys.readouterr().out
    assert " mi away" in miles
    monkeypatch.setattr(site, "units", lambda: "miles")
    main(at)
    assert capsys.readouterr().out == miles


def test_no_position_no_locator(monkeypatch):
    monkeypatch.setattr(site, "saved", lambda: None)
    doc = report.here_json(licence="CH-HB9")
    assert "locator" not in doc and "no position saved" in report.as_text(doc)


def test_country_command(capsys, stand):
    from sdrdsp.__main__ import main

    main(["country", "fr"])
    out = capsys.readouterr().out
    assert "France (FR)" in out and "F/<call>" in out and "https://" in out
    stand(COMO)
    main(["country", "--json"])
    assert json.loads(capsys.readouterr().out)["prefix"] == "I"
    with pytest.raises(SystemExit, match="no rules for country"):
        main(["country", "XX"])
    main(["tx-bands"])
    out = json.loads(capsys.readouterr().out)
    assert out["visiting"] and out["prefix"] == "I" and out["where"]["country"] == "IT"
    assert [434 * M, 435 * M] not in out["ceiling"] and out["layers"][1]["country"] == "IT"
    assert all(any(a <= b["low"] < b["high"] <= z for a, z in out["ceiling"]) for b in out["bands"])


# -- calling and emergency frequencies --------------------------------------------------

BUILT_IN = ["AT", "CH", "DE", "ES", "FR", "GB", "IT", "US"]
SAFETY = [2182 * K, 2187_500, 121_500 * K, 156_525 * K, 156_800 * K, 243 * M, 406 * M]
CHANNEL = """
[[channel]]
freq = ["145.5M", "145.55M"]
name = "FM calling"
mode = "fm"
kind = "calling"
source = "plan"
"""


def own_channel(old="", new=""):
    assert old in CHANNEL
    text = OWN.replace("[[source]]", '[[source]]\nid = "plan"')
    return text + CHANNEL.replace(old, new)


def of_kind(rows, *kinds):
    return {(r.freq, r.mode) for r in rows if r.kind in kinds}


@pytest.mark.parametrize("code", BUILT_IN)
def test_channels_of_a_country(code):
    c = countries.load(code)
    rows = countries.channels_of(c)
    assert [r.freq for r in rows] == sorted(r.freq for r in rows)
    assert len({(r.freq, r.kind) for r in rows}) == len(rows)
    for r in rows:
        assert r.low < r.freq < r.high and r.source["url"].startswith("https://") and r.read
        inside = any(b.low <= r.freq <= b.high for b in c.bands)
        assert inside == (r.kind != "distress"), r
    # Every country has these, whatever its own file adds.
    freqs = {r.freq for r in rows if r.kind == "distress"}
    assert set(SAFETY) <= freqs
    assert {14_300 * K, 18_160 * K, 21_360 * K} <= {f for f, _ in of_kind(rows, "emergency")}


@pytest.mark.parametrize("region", [1, 2, 3])
def test_channels_of_a_region(region):
    rows = countries.region_channels(region)
    fence = countries.itu_bands(region)
    for r in rows:
        inside = any(a <= r.freq <= z for a, z in fence)
        assert inside == (r.kind != "distress"), r
    assert set(SAFETY) == {r.freq for r in rows if r.kind == "distress"}
    first = {1: 3760 * K, 2: 3750 * K, 3: 3600 * K}
    assert min(f for f, _ in of_kind(rows, "emergency")) == first[region]


def test_well_known_channels():
    ch = countries.channels_of(countries.load("CH"))
    assert (161_300 * K, "fm") in of_kind(ch, "distress")
    # 145.500 MHz is both: the FM calling channel, and where emergency traffic starts.
    assert (145_500 * K, "fm") in of_kind(ch, "calling") & of_kind(ch, "emergency")
    assert {(432_200 * K, "ssb"), (144_050 * K, "cw")} <= of_kind(ch, "calling")
    us = of_kind(countries.channels_of(countries.load("US")), "calling")
    assert {(146_520 * K, "fm"), (446 * M, "fm"), (52_525 * K, "fm")} <= us
    assert (145_500 * K, "fm") not in us
    assert (27_065 * K, "am") in of_kind(countries.channels_of(countries.load("US")), "distress")
    # APRS is not a calling frequency: a beacon may use its channel.
    for code in BUILT_IN:
        assert not any(
            r.low < 144_800 * K < r.high for r in countries.channels_of(countries.load(code))
        )


def test_a_country_leaves_out_what_its_bands_do_not_have():
    assert not any(70 * M < r.freq < 71 * M for r in countries.channels_of(countries.load("FR")))
    assert any(70 * M < r.freq < 71 * M for r in countries.channels_of(countries.load("GB")))


@pytest.mark.parametrize("licence", bands.licences())
def test_distress_frequencies_are_never_open(licence):
    """The licence limits refuse them, whatever the band file says."""
    code = licence.partition("-")[0]
    region = countries.load(code).itu_region
    rows = {*countries.channels_of(countries.load(code)), *countries.region_channels(region)}
    held = bands.limits(licence, None)
    anything = bands.TxBands((bands.Band("all", 1e3, 1e9),), licence, held)
    distress = [r for r in rows if r.kind == "distress"]
    assert len(distress) >= len(SAFETY)
    for r in distress:
        assert held.outside(r.freq, r.freq) and held.outside(r.low, r.high)
        for needs in (("cw",), ("voice",), ("data",)):
            with pytest.raises(bands.TxNotAllowed, match="outside the"):
                bands.check_tx(r.freq, r.freq, 500, anything, needs)


@pytest.mark.parametrize("region", [1, 2, 3])
def test_distress_frequencies_lie_outside_a_regions_amateur_bands(region):
    """So no country file of one's own can open them either."""
    for r in countries.region_channels(region):
        if r.kind == "distress":
            assert not countries.common([(r.low, r.high)], countries.itu_bands(region))


def test_own_file_with_channels(own):
    own(own_channel())
    assert countries.problems() == {}
    rows = countries.channels_of(countries.load("NL"))
    mine = [r for r in rows if r.source["title"] == "made up for a test"]
    assert [r.freq for r in mine] == [145_500 * K, 145_550 * K]
    assert (mine[0].low, mine[0].high) == (145_493_750, 145_506_250)
    # The same frequency of the region's plan is not said twice, the others stay.
    assert [r.freq for r in rows].count(145_500 * K) == 1
    assert {144_050 * K, 144_300 * K, 156_800 * K} <= {r.freq for r in rows}
    assert not any(r.freq > 430 * M for r in rows)  # this country has 2 m only


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ('"145.55M"', '"146.55M"', "146.550 MHz: a calling frequency must lie in an amateur band"),
        ('kind = "calling"', 'kind = "distress"', "145.500 MHz: distress is for other services"),
        ('kind = "calling"', 'kind = "chat"', "kind must be one of calling, emergency, distress"),
        ('mode = "fm"', 'mode = "vhf"', "mode must be one of"),
        ('source = "plan"', 'source = "elsewhere"', "source must be the id of a"),
        ('source = "plan"', 'source = ["plan"]', "source must be the id of a"),
        ('name = "FM calling"', 'name = " "', "needs a name"),
        ('name = "FM calling"', 'name = "a\\nb"', "'name' must be a text"),
        ('["145.5M", "145.55M"]', "[]", "freq must be"),
        ('["145.5M", "145.55M"]', "{a = 1}", "freq must be"),
        ('["145.5M", "145.55M"]', '"loud"', "loud"),
        ('["145.5M", "145.55M"]', '["145.5M", "145.5M"]', "is there twice"),
        ("[[channel]]", "[channel]", r"[[channel]]: at most"),
    ],
)  # fmt: skip
def test_own_channel_that_cannot_be_used(own, old, new, why):
    own(own_channel(old, new))
    assert "NL" not in countries.known()
    assert why in countries.problems()["nl.toml"]


def test_two_sources_need_two_ids(own):
    text = own_channel().replace(
        "[[licence]]", '[[source]]\nid = "plan"\nurl = "https://example.org/2"\n[[licence]]'
    )
    own(text)
    assert "'plan' is there twice" in countries.problems()["nl.toml"]


def test_tx_bands_carries_the_channels_of_the_place(capsys, stand):
    from sdrdsp.__main__ import main

    def rows():
        main(["tx-bands"])
        return json.loads(capsys.readouterr().out)["channels"]

    home = rows()  # no position: at home
    assert {"freq", "low", "high", "name", "mode", "kind", "country"} == set(home[0])
    calling = next(r for r in home if r["freq"] == 145_500 * K and r["kind"] == "calling")
    assert (calling["low"], calling["high"], calling["country"]) == (
        145_493_750, 145_506_250, "Switzerland",
    )  # fmt: skip
    stand(COMO)
    assert not any(r["freq"] == 145_500 * K and r["kind"] == "emergency" for r in rows())
    stand(ANNEMASSE)
    assert any(r["freq"] == 145_450 * K and r["kind"] == "emergency" for r in rows())


def test_at_the_border_the_channels_of_both_sides_count():
    held = bands.limits("CH-HB9", Where("CH", "Switzerland", None, ("FR",), ()))
    rows = report.channels_near(held)
    assert {(r["freq"], r["country"]) for r in rows} >= {
        (145_500 * K, "Switzerland"),
        (145_450 * K, "France"),
    }


def test_the_report_shows_the_channels():
    doc = report.here_json(*GENEVA, to="US")
    here = doc["channels"]
    assert here["country"] == "CH" and here["name"] == "Switzerland"
    assert "Aeronautical" in here["listening"]
    row = next(r for r in here["rows"] if r["freq"] == 161_300 * K)
    assert row["kind"] == "distress" and row["mode"] == "fm"
    assert here["sources"][row["source"]]["url"].startswith("https://www.bakom.admin.ch/")
    assert doc["across"][0]["channels"]["country"] == "FR"
    assert doc["to"]["channels"]["country"] == "US"
    text = report.as_text(doc)
    for words in ("Calling and emergency frequencies in Switzerland", "145.500, 433.500", "FM calling",
                  "listen only, never transmit", "(fm): 161.300"):  # fmt: skip
        assert words in text
    # Where no licence may transmit, they are still good to know.
    refused = report.here_json(*ANNEMASSE, licence="CH-HB3")
    assert not refused["allowed"] and refused["channels"]["country"] == "FR"
    # Without a country file: the plan of the region alone.
    tokyo = report.here_json(35.68, 139.69)["channels"]
    assert tokyo["country"] == "JP" and any(r["freq"] == 3600 * K for r in tokyo["rows"])
    assert "channels" not in report.here_json(40.0, -40.0)  # at sea
    doc = report.country_json("CH")
    assert doc["channels"]["rows"] == here["rows"]
    assert "Calling and emergency frequencies" in report.as_text(doc)


def test_listening_is_said_only_where_the_receive_notes_say_it():
    """A country's `listening` line repeats sdrbox's receive notes, never more."""
    yaml = pytest.importorskip("yaml")
    folder = ROOT / "sdrbox" / "src" / "sdrbox" / "regions"
    words = {"CH": ["aeronautical radio"], "GB": ["CB radio"],
             "US": ["distress calls", "marine", "aeronautical", "CB"]}  # fmt: skip
    for code in BUILT_IN:
        said = countries.load(code).listening
        assert bool(said) == (code in words)
        notes = " ".join(
            yaml.safe_load((folder / f"{code.lower()}.yaml").read_text("utf-8"))["notes"]
        )
        for word in words.get(code, ()):
            assert word.lower() in said.lower() and word.lower() in notes.lower()

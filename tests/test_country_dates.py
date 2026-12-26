"""Limits of a country file that begin or end on a date, and clocks that are wrong."""

import datetime
import subprocess
import tomllib
from types import SimpleNamespace

import pytest

from sdrdsp import bands, countries, site
from sdrdsp.countries import dates, report
from sdrdsp.propagation import countrybands

M = 10**6
FLOOR = datetime.date(2027, 1, 1)
AHEAD = "2100-01-01"

FILE = """
code = "PT"
name = "Portugal"
itu_region = 1
checked = 2026-12-01
[[source]]
title = "made up for the test"
url = "https://example.org/law"
[[licence]]
id = "1"
name = "Class 1"
cept = "full"
"""
# Made-up changes: 2 m loses its upper half, 70 cm gets one more, 23 cm gets a new kind of limit.
ROWS = """
[[band]]
name = "2 m"
low = "144M"
high = "146M"
until = 2027-06-30
status = "primary"
power = {1 = "100 W PEP"}
[[band]]
name = "2 m"
low = "144M"
high = "145M"
from = 2027-07-01
status = "secondary"
power = {1 = "10 W ERP"}
width = "12k"
note = "Half of it."
[[band]]
name = "70 cm"
low = "430M"
high = "435M"
status = "primary"
power = {1 = "100 W PEP"}
[[band]]
name = "70 cm"
low = "435M"
high = "440M"
from = 2027-07-01
status = "primary"
power = {1 = "100 W PEP"}
"""


@pytest.fixture(autouse=True)
def no_settings(monkeypatch, tmp_path):
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRDSP_TX_BANDS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(tmp_path / "location.yaml"))
    monkeypatch.setenv("SDRDSP_COUNTRIES_DIR", str(tmp_path / "countries"))
    monkeypatch.setenv("SDRBOX_STATIONS", str(tmp_path / "stations.yaml"))
    monkeypatch.setattr(bands, "SYSTEM_BANDS_FILE", tmp_path / "none.toml")
    monkeypatch.setattr(bands, "REPO_BANDS_FILE", tmp_path / "none.toml")
    monkeypatch.setattr(countries, "floor", lambda: FLOOR)


@pytest.fixture
def clock(monkeypatch):
    def at(day, synchronised=True):
        when = datetime.datetime.fromisoformat(day if "T" in day else f"{day}T12:00")
        when = when.replace(tzinfo=datetime.UTC).timestamp()
        monkeypatch.setattr(dates, "time", SimpleNamespace(time=lambda: when))
        monkeypatch.setattr(dates, "synchronised", lambda: synchronised)

    return at


def a_country(rows=ROWS):
    return countries.parse(tomllib.loads(FILE + rows))


def seen(country):
    return [(b.low // M, b.high // M, b.power["1"]) for b in country.rows("1")]


BEFORE = [(144, 146, "100 W PEP"), (430, 435, "100 W PEP")]
AFTER = [(144, 145, "10 W ERP"), (430, 435, "100 W PEP"), (435, 440, "100 W PEP")]
BOTH = [(144, 145, "10 W ERP"), (430, 435, "100 W PEP")]


@pytest.mark.parametrize(
    ("day", "synchronised", "rows"),
    [
        ("2027-03-01", True, BEFORE),
        ("2027-06-29T09:59", True, BEFORE),
        ("2027-06-30T10:01", True, BOTH),  # the change has come in the first time zone
        ("2027-07-01T11:59", True, BOTH),  # and not yet in the last one
        ("2027-07-01T12:01", True, AFTER),
        ("2035-01-01", True, AFTER),
        # Clocks that cannot be believed: only what both states allow.
        ("1970-01-01", True, BOTH),
        ("1970-01-01", False, BOTH),
        ("2020-06-01", True, BOTH),
        ("2027-03-01", False, BOTH),  # the day a Raspberry Pi was last switched off
        ("2035-01-01", False, BOTH),
        (AHEAD, True, BOTH),
    ],
)
def test_the_clock_picks_the_state_of_the_law(clock, day, synchronised, rows):
    country = a_country()
    clock(day, synchronised)
    assert seen(country) == rows
    assert bool(country.doubt) == (rows is BOTH and day[:7] not in ("2027-06", "2027-07"))


def test_a_wrong_clock_never_opens_more_than_the_right_one(clock):
    """Whatever the clock says, nothing beyond what is open on the real day."""
    country = a_country()
    for real in ("2027-03-01", "2027-06-30", "2027-07-01", "2030-01-01"):
        clock(real)
        right = country.ranges("1")
        for wrong in ("1970-01-01", "1999-12-31", "2020-01-01", "2026-12-30", AHEAD, real):
            for synchronised in (True, False):
                if wrong == real and synchronised:
                    continue
                clock(wrong, synchronised)
                assert all(
                    any(a <= low and high <= b for a, b in right)
                    for low, high in country.ranges("1")
                ), (real, wrong, synchronised)


def test_a_state_that_ended_before_the_files_were_read_is_gone(clock):
    country = a_country(ROWS.replace("2027-0", "2026-0"))
    clock("2020-01-01")
    assert seen(country) == AFTER
    assert countries.joined([(144 * M, 145 * M), (430 * M, 440 * M)]) == country.ever("1")


def test_what_two_states_share(clock):
    clock("1970-01-01")
    two_m = a_country().rows("1")[0]
    assert (two_m.status, two_m.width, two_m.note) == ("secondary", 12_000, "Half of it.")
    rows = ROWS.replace('power = {1 = "100 W PEP"}', 'power = {1 = "100 W PEP"}\nmodes = ["cw"]', 1)
    assert a_country(rows).rows("1")[0].modes_for("1") == ("cw",)
    rows = rows.replace('width = "12k"', 'modes = ["voice"]')
    assert [b.name for b in a_country(rows).rows("1")] == ["70 cm"]  # nothing in common on 2 m


@pytest.mark.parametrize(
    ("a", "b", "lower"),
    [
        ("100 W PEP", "50 W PEP", "50 W PEP"),
        ("10 W ERP", "15 W EIRP", "15 W EIRP"),  # 10 W ERP are 16.4 W EIRP
        ("10 W ERP", "17 W EIRP", "10 W ERP"),
        ("1 W PEP", "5 W EIRP", "1 W PEP"),
    ],
)
def test_the_lower_power(a, b, lower):
    assert countries.less(a, b) == countries.less(b, a) == lower


@pytest.mark.parametrize(
    ("old", "new", "why"),
    [
        ("from = 2027-07-01", "from = 2027-06-30", "without overlap"),  # both on one day
        ("from = 2027-07-01", "", "without overlap"),
        ("until = 2027-06-30", "until = 2027-06-30T10:00:00", "until must be a date"),
        ("until = 2027-06-30", 'until = "2027-06-30"', "until must be a date"),
        ("until = 2027-06-30", "from = 2027-07-02\nuntil = 2027-07-01", "not be before"),
    ],
)
def test_dates_that_cannot_be_used(old, new, why):
    assert old in ROWS
    with pytest.raises(countries.CountryError, match=why):
        a_country(ROWS.replace(old, new, 1))


# -- the transmit check ------------------------------------------------------------


@pytest.fixture
def portugal(tmp_path, monkeypatch):
    (tmp_path / "countries").mkdir()
    (tmp_path / "countries" / "pt.toml").write_text(FILE + ROWS, encoding="utf-8")
    band_file = tmp_path / "tx-bands.toml"
    monkeypatch.setenv("SDRDSP_TX_BANDS", str(band_file))
    band_file.write_text(
        'licence = "PT-1"\n[[band]]\nname = "2 m"\nlow = "144M"\nhigh = "146M"\n'
        '[[band]]\nname = "70 cm"\nlow = "433M"\nhigh = "440M"\n',
        encoding="utf-8",
    )


def test_the_check_follows_the_day(portugal, clock):
    clock("2027-06-01")
    held = bands.load_tx_bands()  # a program that keeps running over the change
    assert [(b.low, b.high) for b in held] == [(144 * M, 146 * M), (433 * M, 435 * M)]
    assert bands.check_tx(145.5e6, 145.5e6, 10e3, held).name == "2 m"
    clock("2027-07-02")
    with pytest.raises(bands.TxNotAllowed, match="is not open to PT-1 today"):
        bands.check_tx(145.5e6, 145.5e6, 10e3, held)
    # The band file still names all of 2 m. It is cut, and the rest goes on.
    held = bands.load_tx_bands()
    assert [(b.low, b.high) for b in held] == [(144 * M, 145 * M), (433 * M, 440 * M)]
    with pytest.raises(bands.SignalNotAllowed, match=r"up to 12\.000 kHz"):
        bands.check_tx(144.5e6, 144.5e6, 16e3)
    clock("1970-01-01", False)
    assert [(b.low, b.high) for b in bands.load_tx_bands()] == [
        (144 * M, 145 * M),
        (433 * M, 435 * M),
    ]
    with pytest.raises(bands.TxNotAllowed, match="not set by a time source"):
        bands.check_tx(438e6, 438e6, 10e3, held)


def test_a_band_never_open_still_refuses_the_file(portugal, tmp_path, clock):
    clock("2027-06-01")
    file = tmp_path / "tx-bands.toml"
    file.write_text(file.read_text().replace('"440M"', '"441M"'), encoding="utf-8")
    with pytest.raises(bands.TxNotAllowed, match="never widen"):
        bands.load_tx_bands()


def test_the_report_names_the_day(portugal, clock):
    clock("2027-06-01")
    doc = report.here_json()
    assert doc["layers"][0]["rows"][0]["until"] == "2027-06-30"
    assert [(c["from"], c["low"], c["power"]) for c in doc["coming"]] == [
        ("2027-07-01", 144 * M, "10 W ERP"),
        ("2027-07-01", 435 * M, "100 W PEP"),
    ]
    assert doc["clock"] == ""
    assert "until 2027-06-30" in "\n".join(report._here_text(doc, "km"))
    text = report.as_text(report.country_json("PT"))
    assert "from 2027-07-01" in text and "until 2027-06-30" in text
    clock("1970-01-01")
    doubt = report.here_json()
    assert "Portugal change on a date" in doubt["clock"]
    assert doubt["coming"] == doc["coming"] and "until" not in doubt["layers"][0]["rows"][0]

    assert countrybands.rules("PT").segments == ((144 * M, 145 * M), (430 * M, 435 * M))


# -- the clock itself --------------------------------------------------------------

TIMEDATED = dates._timedated  # before a test puts something else there


@pytest.fixture
def linux(monkeypatch, tmp_path):
    """A Linux with a clock that nothing has set, whatever the tests run on."""
    monkeypatch.setattr(dates, "STAMP", tmp_path / "synchronized")
    monkeypatch.setattr(dates, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(dates, "_kernel", lambda: 5)
    monkeypatch.setattr(dates, "_timedated", lambda: pytest.fail("the kernel has answered"))
    monkeypatch.setattr(dates._Clock, "was_set", False)
    monkeypatch.setattr(dates._Clock, "asked", float("-inf"))


@pytest.mark.parametrize(("answer", "believed"), [(0, True), (4, True), (5, False)])
def test_the_kernels_word_on_the_clock(linux, monkeypatch, answer, believed):
    monkeypatch.setattr(dates, "_kernel", lambda: answer)
    assert dates.synchronised() is believed


@pytest.mark.parametrize(
    ("ran", "believed"),
    [
        (SimpleNamespace(returncode=0, stdout=b"yes\n"), True),
        (SimpleNamespace(returncode=0, stdout=b"no\n"), False),
        (SimpleNamespace(returncode=1, stdout=b"yes\n"), False),
        (FileNotFoundError("timedatectl"), False),
        (subprocess.TimeoutExpired("timedatectl", 3), False),
    ],
)
def test_a_service_that_may_not_ask_the_kernel_asks_systemd(linux, monkeypatch, ran, believed):
    """sdrbox.service has ProtectClock=yes: adjtimex is refused there, also for reading."""

    def run(argv, **kw):
        assert argv[0] == "timedatectl" and kw["timeout"] <= 5
        if isinstance(ran, Exception):
            raise ran
        return ran

    monkeypatch.setattr(dates, "_kernel", lambda: -1)
    monkeypatch.setattr(dates, "_timedated", TIMEDATED)
    monkeypatch.setattr(dates.subprocess, "run", run)
    assert dates.synchronised() is believed


def test_a_clock_that_was_set_once_stays_believed(linux, monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(dates, "_kernel", lambda: asked.append(1) or 5)
    assert not dates.synchronised() and not dates.synchronised()
    assert len(asked) == 1  # a no is kept for a moment
    dates.STAMP.touch()  # timesyncd has set it, the network may go again
    monkeypatch.setattr(dates._Clock, "asked", float("-inf"))
    assert dates.synchronised()
    dates.STAMP.unlink()
    assert dates.synchronised()


def test_other_systems_keep_their_time(linux, monkeypatch):
    monkeypatch.setattr(dates, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(dates, "_kernel", lambda: pytest.fail("asked"))
    assert dates.synchronised()


def test_the_question_to_the_kernel_changes_nothing():
    """Asked for real: some answer on Linux, none (-1) elsewhere."""
    assert -1 <= dates._kernel() <= 5


# -- the built-in files ------------------------------------------------------------


def test_france_on_23_cm(clock, monkeypatch):
    """TNRBF note F53b: annex 1 of ECC/DEC/(25)01 from 27 June 2028 on."""
    monkeypatch.setattr(countries, "floor", lambda: datetime.date(2026, 12, 26))
    france = countries.load("FR")

    def rows():
        return [
            (b.low // M, b.high // M, b.power["HAREC"])
            for b in france.rows("HAREC")
            if b.name == "23 cm"
        ]

    after = [
        (1240, 1258, "120 W PEP"),
        (1258, 1296, "0.0199 W EIRP"),
        (1296, 1298, "50 W PEP"),
        (1298, 1300, "120 W PEP"),
    ]
    clock("2028-06-25")
    assert rows() == [(1240, 1258, "120 W PEP"), (1258, 1300, "120 W PEP")]
    for day in ("2028-06-27", "2028-06-29", "2035-01-01", "1970-01-01"):
        clock(day)
        assert rows() == after
    clock("2027-05-01", synchronised=False)
    assert rows() == after


@pytest.mark.parametrize("country", countries._builtin().values(), ids=lambda c: c.code)
def test_dated_rows_of_the_built_in_files(country):
    checked = datetime.date.fromisoformat(country.checked)
    for b in country.bands:
        assert b.until is None or b.until >= checked, "over when the file was read: drop the row"
        assert b.since is None or b.since > checked, "in force when the file was read: no date"

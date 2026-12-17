import pytest
from sdrbox.units import format_hz, parse_hz


@pytest.mark.parametrize(
    "text,hz",
    [
        ("1090M", 1_090_000_000),
        ("2.4M", 2_400_000),
        ("433.92M", 433_920_000),
        ("120MHz", 120_000_000),
        ("12.5k", 12_500),
        ("1.2G", 1_200_000_000),
        (144800000, 144_800_000),
        ("7_074_000", 7_074_000),
    ],
)
def test_parse(text, hz):
    assert parse_hz(text) == hz


@pytest.mark.parametrize("bad", ["", "fast", "M", True])
def test_parse_rejects(bad):
    with pytest.raises(ValueError):
        parse_hz(bad)


def test_format():
    assert format_hz(1_090_000_000) == "1.09 GHz"
    assert format_hz(433_920_000) == "433.92 MHz"
    assert format_hz(500) == "500 Hz"


def test_parse_suffix_is_case_blind():
    # 'm' is MHz: no radio tunes millihertz, and the dashboard boxes take either.
    assert parse_hz("145.5m") == parse_hz("145.5M") == 145_500_000
    assert parse_hz("1.09g") == 1_090_000_000
    assert parse_hz("144.8 mhz") == 144_800_000


@pytest.mark.parametrize(
    "text,hz",
    [
        ("144.8", 144_800_000),  # a plain number below 100 000 is MHz
        ("1296", 1_296_000_000),
        (" 439.9875 ", 439_987_500),
        (144.8, 144_800_000),
        ("144800000", 144_800_000),  # a big plain number is Hz
        (144_800_000, 144_800_000),
        ("144.8M", 144_800_000),
        ("144.8m", 144_800_000),
        ("144.8 MHz", 144_800_000),
        ("433920k", 433_920_000),  # a suffix is taken as typed
        ("50k", 50_000),
    ],
)
def test_parse_freq_reads_what_people_type(text, hz):
    from sdrbox.units import parse_freq

    assert parse_freq(text) == hz


def test_parse_freq_unit_hint():
    from sdrbox.units import parse_freq

    assert parse_freq("433920", "k") == 433_920_000
    assert parse_freq("144", "M") == 144_000_000


@pytest.mark.parametrize("bad", ["", "fast", "nan", "inf", True, "M"])
def test_parse_freq_rejects(bad):
    from sdrbox.units import parse_freq

    with pytest.raises(ValueError):
        parse_freq(bad)


def test_every_frequency_box_reads_the_same_text_the_same_way():
    """The pager channel, the gain tuner, the TX console and the survey used
    to read '144.8' as 144.8 Hz, 144.8 MHz or refuse it, box by box."""
    from sdrbox import pagers, survey, txconsole

    assert pagers.parse_freq("439.9875") == 439_987_500
    assert pagers.parse_freq("439.9875m") == 439_987_500
    assert txconsole.parse_freq("144.8m") == 144_800_000
    assert survey._freq("144.8") == 144_800_000
    assert survey._freq("144800000") == 144_800_000

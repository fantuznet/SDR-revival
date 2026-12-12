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

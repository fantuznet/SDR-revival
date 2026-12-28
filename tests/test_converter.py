"""Receive-only frequency plans run without hardware or GNU Radio."""

import json

import pytest

from sdrdsp.__main__ import main
from sdrdsp.converter import plan


def test_dish_example_includes_both_clocks_and_radio_scale(capsys):
    main(
        [
            "converter",
            "--rf",
            "10489.75M",
            "--preset",
            "ku-9750",
            "--lo-ppm",
            "1",
            "--radio-ppm",
            "20",
            "--receiver",
            "24M",
            "1766M",
            "--json",
        ]
    )
    result = json.loads(capsys.readouterr().out)
    assert result["if_hz"] == 739_750_000
    assert not result["inverted"]
    assert result["budget_hz"] == 24_546
    assert result["tune_low_hz"] == pytest.approx(739_740_250 / 1.00002, abs=1e-6)
    assert result["tune_high_hz"] == pytest.approx(739_759_750 / 0.99998, abs=1e-6)


@pytest.mark.parametrize(
    "args,expected,inverted",
    [
        ("--rf 7.1M --preset spyverter", 127_100_000, False),
        ("--rf 7.1M --preset ham-it-up", 132_100_000, False),
        ("--rf 12G --preset ku-10600", 1_400_000_000, False),
        ("--rf 145M --lo 155M", 10_000_000, True),
        ("--rf 145M --lo 155M --mix sum", 300_000_000, False),
    ],
)
def test_mixer_examples(args, expected, inverted, capsys):
    main(["converter", *args.split()])
    text = capsys.readouterr().out
    assert f"IF {expected}.000 Hz" in text
    assert ("inverted" if inverted else "normal") in text


def test_receiver_edges_include_clock_errors():
    assert plan(200e6, 100e6, receiver=(100e6, 101e6))["budget_hz"] == 0
    with pytest.raises(ValueError, match="exceeds receiver"):
        plan(200e6, 100e6, receiver=(100e6, 101e6), lo_ppm=1)
    with pytest.raises(ValueError, match="exceeds receiver"):
        plan(200e6, 100e6, receiver=(99e6, 100e6), radio_ppm=1)


@pytest.mark.parametrize("rf", [99_999_900, 100_000_000, 100_000_100])
def test_lo_can_cross_the_signal(rf):
    with pytest.raises(ValueError, match="reach zero"):
        plan(rf, 100e6, lo_ppm=1)


@pytest.mark.parametrize(
    "options",
    [
        {"rf": 0},
        {"lo": -1},
        {"rf": float("inf")},
        {"lo_ppm": float("nan")},
        {"radio_ppm": -1},
        {"radio_ppm": 1e6},
        {"receiver": (2, 1)},
        {"mix": "other"},
    ],
)
def test_invalid_inputs(options):
    with pytest.raises(ValueError):
        plan(**{"rf": 2e6, "lo": 1e6, **options})


def test_preset_fixes_both_lo_and_mix():
    with pytest.raises(SystemExit, match="custom --lo"):
        main(["converter", "--preset", "ku-9750", "--mix", "sum", "--rf", "10G"])

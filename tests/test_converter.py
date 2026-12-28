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


def test_qo100_input_and_channel_edges(capsys):
    main(
        [
            "converter",
            "--rf",
            "10489.75M",
            "--preset",
            "ku-9750",
            "--bandwidth",
            "3k",
            "--input",
            "rspdx-r2-a",
            "--lo-ppm",
            "1",
            "--radio-ppm",
            "20",
            "--json",
        ]
    )
    data = json.loads(capsys.readouterr().out)
    assert data["input"] == "rspdx-r2-a" and data["bandwidth_hz"] == 3000
    assert data["tune_low_hz"] == pytest.approx(739_738_750 / 1.00002, abs=1e-6)
    assert data["tune_high_hz"] == pytest.approx(739_761_250 / 0.99998, abs=1e-6)
    assert data["budget_hz"] == 24546
    for port in ("rspdx-r2-c", "airspy-hf-discovery"):
        with pytest.raises(ValueError, match="cannot cover"):
            plan(10_489_750_000, 9_750_000_000, input_id=port)


def test_discovery_direct_and_gap(capsys):
    port = "airspy-hf-discovery"
    main(["converter", "--rf", "7.1M", "--input", port, "--bandwidth", "3k"])
    assert "7098500.000 to 7101500.000 Hz" in capsys.readouterr().out
    for rf in (500, 31e6, 64e6, 260e6):
        assert plan(rf, None, input_id=port)["mix"] == "direct"
    for centre in (31e6, 64e6):
        with pytest.raises(ValueError, match="cannot cover"):
            plan(centre, None, input_id=port, bandwidth=2)
        with pytest.raises(ValueError, match="cannot cover"):
            plan(centre, None, input_id=port, radio_ppm=1)
    with pytest.raises(ValueError, match="cannot cover"):
        plan(50e6, None, input_id=port, bandwidth=40e6)


@pytest.mark.parametrize("port", ["airspy-r2", "airspy-mini"])
def test_airspy_hf_with_spyverter(port, capsys):
    with pytest.raises(ValueError, match="cannot cover"):
        plan(7.1e6, None, input_id=port)
    main(["converter", "--rf", "7.1M", "--preset", "spyverter", "--input", port, "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["input"] == port and data["if_hz"] == 127_100_000


def test_ranger_covers_six_metres_but_keeps_inputs_separate(capsys):
    port = "airspy-ranger"
    main(["converter", "--rf", "50M", "--input", port, "--bandwidth", "3k", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert data["input"] == port and data["if_hz"] == 50_000_000
    with pytest.raises(ValueError, match="cannot cover"):
        plan(31e6, None, input_id=port, radio_ppm=1)


def test_receiver_limits_apply_together():
    assert plan(2e9, None, input_id="rspdx-r2-b")["if_hz"] == 2e9
    assert plan(200e6, None, input_id="rspdx-r2-c")["if_hz"] == 200e6
    with pytest.raises(ValueError, match="exceeds receiver"):
        plan(200e6, None, input_id="rspdx-r2-b", receiver=(1e6, 190e6))
    with pytest.raises(ValueError, match="reach zero"):
        plan(145e6, 146e6, bandwidth=2e6)
    for width in (-1, float("nan"), float("inf"), 4e6):
        with pytest.raises(ValueError, match="bandwidth"):
            plan(1e6, 2e6, bandwidth=width)
    with pytest.raises(ValueError, match="without LO options"):
        plan(1e6, None, input_id="rspdx-r2-b", lo_ppm=1)


@pytest.mark.parametrize(
    "port,low,high",
    [
        ("rtl-blog-v4", 500_000, 1_766_000_000),
        ("airspy-hf-dual-port", 9_000, 31_000_000),
        ("airspy-hf-dual-port", 64_000_000, 260_000_000),
        ("airspy-r2", 24_000_000, 1_700_000_000),
        ("airspy-mini", 24_000_000, 1_700_000_000),
        ("airspy-ranger", 500, 31_000_000),
        ("airspy-ranger", 31_000_000, 2_600_000_000),
    ],
)
def test_direct_receive_limits_cover_the_whole_channel(port, low, high):
    for edge in (low, high):
        assert plan(edge, None, input_id=port)["if_hz"] == edge
        with pytest.raises(ValueError, match="cannot cover"):
            plan(edge, None, input_id=port, bandwidth=2)

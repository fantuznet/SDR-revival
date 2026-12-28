"""Synthetic setup comparisons, with no attached receivers."""

import argparse
import json

import pytest

from sdrdsp import bearing
from sdrdsp.geo import C


def run(capsys, *options):
    parser = argparse.ArgumentParser()
    bearing.add_parser(parser.add_subparsers())
    args = parser.parse_args(["bearing", "configure", "--json", *options])
    args.fn(args)
    return json.loads(capsys.readouterr().out)


def test_compare_same_array_at_two_frequencies(capsys):
    result = run(
        capsys,
        "--freq",
        "145M",
        "--freq",
        "433MHz",
        "--spacing",
        "0.8",
        "--clock",
        "verified",
        "--channels",
        "3",
    )
    low, high = result["plans"]
    assert low["method"] == high["method"] == "triangle"
    assert low["mode"] == "carrier" and low["antenna"] == "omni"
    assert low["frequency_hz"] == 145e6 and high["frequency_hz"] == 433e6
    assert low["suggested_spacing_m"] == pytest.approx(0.4 * C / 145e6)
    assert high["half_wave_m"] == pytest.approx(C / 433e6 / 2)
    assert low["ready"] and not low["alias_risk"] and low["suitability"] == "preferred"
    assert high["ready"] and high["alias_risk"] and high["suitability"] == "conditional"
    assert any("aliases" in msg for msg in high["reasons"])


def test_clock_reference_does_not_imply_phase(capsys):
    result = run(
        capsys, "--freq", "145M", "--mode", "fm", "--clock", "reference", "--antenna", "omni"
    )
    assert any("10 MHz" in msg for msg in result["qualification"])
    (trial,) = result["plans"]
    assert trial["method"] == "switched" and not trial["ready"]
    assert any("directional" in msg for msg in trial["reasons"])
    assert any("bandwidth" in msg for msg in trial["reasons"])


def test_single_receiver_and_manual_method(capsys):
    settings = ("--freq", "145M", "--equipment", "single")
    (trial,) = run(capsys, *settings)["plans"]
    assert trial["ready"] and trial["method"] == "switched" and trial["antenna"] == "yagi"
    (forced,) = run(capsys, *settings, "--method", "pair", "--clock", "verified")["plans"]
    assert forced["method"] == "pair" and forced["suitability"] == "unsuitable"
    assert not forced["ready"]


@pytest.mark.parametrize("mode", ["ssb", "digital", "burst"])
@pytest.mark.parametrize("method", ["switched", "triangle"])
def test_changing_signals_need_a_different_trial(capsys, mode, method):
    (trial,) = run(
        capsys,
        "--freq",
        "145M",
        "--clock",
        "verified",
        "--channels",
        "3",
        "--method",
        method,
        "--mode",
        mode,
    )["plans"]
    assert trial["mode"] == mode and trial["method"] == method and not trial["ready"]


def test_kraken_checks_all_channels_and_tuning(capsys):
    setup = ("--equipment", "kraken", "--clock", "verified", "--spacing", "0.8", "--freq", "145M")
    result = run(capsys, *setup, "--freq", "2.4G")
    vhf, microwave = result["plans"]
    assert vhf["method"] == "array" and vhf["ready"]
    assert any("ten baselines" in msg for msg in result["qualification"])
    assert not microwave["ready"] and any("tuning range" in msg for msg in microwave["reasons"])
    (partial,) = run(capsys, *setup, "--method", "array", "--channels", "4")["plans"]
    assert not partial["ready"]
    (unverified,) = run(capsys, "--equipment", "kraken", "--freq", "145M")["plans"]
    assert unverified["method"] == "switched"


def test_phase_trial_limits_and_mirror(capsys):
    setup = ("--freq", str(C), "--clock", "verified", "--mode", "am", "--method", "pair")
    (edge,) = run(capsys, *setup, "--spacing", "0.5")["plans"]
    assert edge["ready"] and edge["alias_risk"]
    assert any("Mirror" in msg for msg in edge["reasons"])
    assert any("sidebands" in msg for msg in edge["reasons"])
    (wide,) = run(capsys, *setup, "--spacing", "16.01")["plans"]
    assert not wide["ready"]


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["--freq", "inf"],
        ["--freq", "7.1G"],
        ["--freq", "0" * 33],
        ["--freq", "145M", "--spacing", "nan"],
        ["--freq", "145M", "--channels", "6"],
        ["--freq", "145M"] * 17,
    ],
)
def test_reject_invalid_and_over_budget(capsys, options):
    with pytest.raises(SystemExit) as error:
        run(capsys, *options)
    assert error.value.code
    assert not capsys.readouterr().out


def test_one_layout_may_be_too_short_for_the_low_band(capsys):
    trial = run(
        capsys, "--freq", "900M", "--freq", "145M", "--clock", "verified", "--channels", "3"
    )
    assert all(p["alias_risk"] for p in trial["plans"])
    assert any("0.1332 m" in s for s in trial["qualification"])
    assert any("separate layouts" in s for s in trial["qualification"])


@pytest.mark.parametrize(
    ("channels", "method", "baselines"),
    [(2, "pair", "1 baseline"), (3, "triangle", "3 baselines"), (4, "triangle", "3 baselines")],
)
def test_kraken_subset_check(capsys, channels, method, baselines):
    (trial,) = run(
        capsys,
        "--equipment",
        "kraken",
        "--clock",
        "verified",
        "--channels",
        str(channels),
        "--freq",
        "145M",
        "--spacing",
        "0.8",
    )["plans"]
    assert trial["ready"] and trial["method"] == method
    assert trial["suitability"] == "conditional"
    assert any("subset" in msg and baselines in msg for msg in trial["reasons"])


def test_alternative_uses_only_qualified_inputs(capsys):
    setup = (
        "--equipment",
        "mixed",
        "--channels",
        "3",
        "--antenna",
        "omni",
        "--freq",
        "145M",
        "--freq",
        "433M",
        "--spacing",
        "0.8",
    )
    unaligned = run(capsys, *setup, "--clock", "reference")
    assert all(
        "switched" in p["alternative"] and "Yagi" in p["alternative"] for p in unaligned["plans"]
    )
    aligned = run(capsys, *setup, "--clock", "verified")
    assert any("145.000 MHz first" in msg for msg in aligned["qualification"])
    assert "0.2769 m" in aligned["plans"][1]["alternative"]


def test_long_wavelength_does_not_suggest_an_unusable_baseline(capsys):
    args = ("--freq", "1k", "--freq", "2k", "--clock", "verified", "--channels", "3")
    trial = run(capsys, *args)
    assert all(p["suggested_spacing_m"] is None for p in trial["plans"])
    assert all("1000 m limit" in " ".join(p["reasons"]) for p in trial["plans"])
    assert not any("one phase layout" in s for s in trial["qualification"])
    mixed = run(capsys, *args, "--freq", "145M")
    assert any("0.827 m" in s for s in mixed["qualification"])


def test_partial_kraken_qualification_excludes_full_array_instructions(capsys):
    result = run(capsys, "--equipment", "kraken", "--freq", "145M", "--channels", "3")
    assert not any("ten baselines" in s for s in result["qualification"])

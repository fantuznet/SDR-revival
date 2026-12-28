"""Synthetic off-centre RF pilot at an HF+ sample rate. No driver, clock or RF output."""

import pytest
from sdrbox.bench import Outcome, judge

from sdrdsp import bench

CENTRE, RATE, PILOT = 9.9e6, 768e3, 10e6


def measure(*, ppm=0.0, carrier=PILOT, overflows=0):
    stats, samples = bench.stream_simulated(
        CENTRE, RATE, 1, carrier=carrier, clock_ppm=ppm, overflows=overflows
    )
    result = bench.summarize("simulate", "simulate", CENTRE, RATE, None, stats, samples, PILOT)
    trial = Outcome("hf", "simulate", 0, result, "")
    judge(trial, None, PILOT)
    return trial


@pytest.mark.parametrize("ppm", [-0.5, 0.0, 0.5])
def test_known_pilot_measures_drift_without_asserting_lock(ppm):
    trial = measure(ppm=ppm)
    assert trial.status == "PASS"
    assert trial.result["ppm"] == pytest.approx(ppm, abs=0.03)
    # A fast clock puts a 10 MHz signal 5 Hz lower for every +0.5 ppm.
    assert trial.result["carrier_offset_hz"] == pytest.approx(100_000 - 10 * ppm, abs=0.3)
    assert not any("locked" in detail for _, _, detail in trial.checks)


def test_missing_pilot_is_not_an_accurate_clock():
    trial = measure(carrier=None)
    assert trial.result["ppm"] is None
    assert trial.status == "WARN"


def test_accurate_pilot_cannot_override_lost_samples():
    trial = measure(overflows=1)
    assert trial.result["ppm"] == pytest.approx(0, abs=0.03)
    assert trial.status == "FAIL"

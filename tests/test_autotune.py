"""sdrdsp autotune: measuring a gain ladder and picking the step (docs/gain.md),
and the per-stage gains sdrbox hands to sdrdsp ($SDRDSP_GAIN_ELEMENTS)."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import autotune, gainenv

ROOT = Path(__file__).resolve().parents[1]
LADDER = autotune.default_ladder("simulate")  # 0..60 dB in 3 dB steps


def _run(scenario, mode="full", **kw):
    radio = autotune.SimRadio(1e6, scenario, seed=3)
    return autotune.run(radio, LADDER, [144.8e6], mode=mode, dwell=0.05, **kw)


def test_quiet_band_stops_just_past_the_knee():
    res = _run("quiet")
    steps = {s["index"]: s for s in res["steps"]}
    best = res["best_index"]
    # past the knee: the antenna noise lifts the floor at least knee_db over the ADC floor ...
    assert res["rise_db"] >= 4.0
    # ... and stays well under the overload that starts at the top of the ladder
    assert steps[best]["usable"] and res["headroom_db"] >= 3
    assert any(not s["usable"] for s in res["steps"][best + 1 :])
    assert 30 <= LADDER[best]["total"] <= 48


def test_strong_neighbours_cap_the_gain_before_anything_clips():
    quiet, busy = _run("quiet"), _run("busy")
    assert busy["best"]["total"] < quiet["best"]["total"] - 10
    first_bad = next(s for s in busy["steps"] if not s["usable"])
    assert first_bad["why"] == "intermodulation" and first_bad["clip_pct"] == 0
    assert busy["best_index"] < first_bad["index"]


def test_quick_mode_agrees_with_the_full_sweep_and_measures_less():
    for scenario in ("quiet", "busy"):
        full, quick = _run(scenario), _run(scenario, mode="quick")
        assert len(quick["steps"]) < len(full["steps"]) / 1.5
        assert abs(quick["best"]["total"] - full["best"]["total"]) <= 6


def test_quick_mode_rechecks_around_an_old_best():
    res = _run("quiet", mode="quick", around=12)
    measured = [s["index"] for s in res["steps"]]
    assert 0 in measured  # the floor reference
    assert set(range(9, 16)) <= set(measured)


def test_everything_overloaded_picks_the_lowest_step_with_a_warning():
    steps = [
        {"index": i, "floor_db": -90 + i, "top_dbfs": 0.0, "clip_pct": 5.0, "snr_db": 20}
        for i in range(4)
    ]
    pos, reason, warnings, rows = autotune.decide(steps)
    assert pos == 0 and "overload" in reason and warnings
    assert not any(r["usable"] for r in rows)


def test_no_signals_and_no_knee_takes_the_highest_usable_step():
    steps = [
        {"index": i, "floor_db": -110.0, "top_dbfs": -50 + 3 * i, "clip_pct": 0.0, "snr_db": None}
        for i in range(6)
    ]
    pos, reason, _, _ = autotune.decide(steps)
    assert pos == 5 and "ADC" in reason


class BladeRf1:
    """The noise of a bladeRF x115 at 1090 MHz, from the numbers in issue 266.

    2.5 converter steps rms at rxvga1 25 / rxvga2 0 and 12.7 at 30 / 15, 20 dB
    more gain: so about 2.2 steps are the radio's own and do not grow with the
    gain. The board's DC offset is in there too, and samples are whole steps.
    """

    rate = 1e6

    def __init__(self, at_lowest=2.16):
        self.at_lowest, self.rng, self.total = at_lowest, np.random.default_rng(4), 0.0

    def set(self, cand):
        self.total = cand["gain_db"]

    def grab(self, seconds):
        n = int(self.rate * seconds)
        own = self.at_lowest if self.total <= 5 else 2.16
        front = 12.5 * 10 ** ((self.total - 51) / 20)
        z = self.rng.normal(0, 1, n) + 1j * self.rng.normal(0, 1, n)
        x = z * np.hypot(own, front) / np.sqrt(2) + (50 + 98j)
        return ((np.round(x.real) + 1j * np.round(x.imag)) / 2048).astype(np.complex64)


def test_a_hackrf_is_tuned_with_its_amplifier_off():
    """Issue 428: over 51 dB SoapyHackRF switches it on, and the tuner took that on ten of
    eleven bands of a radio whose amplifier was broken."""
    ladder = autotune.default_ladder("hackrf")
    assert all(step["elements"]["AMP"] == 0 and "gain" not in step for step in ladder)
    totals = [step["total"] for step in ladder]
    assert totals == sorted(set(totals)) and (totals[0], totals[-1]) == (16, 102)


def test_the_hackrf_ladder_is_the_dashboards():
    gainmodel = pytest.importorskip("sdrbox.gainmodel")
    ours = [step["elements"] for step in autotune.default_ladder("hackrf")]
    assert ours == [step["stages"] for step in gainmodel.ladder("hackrf")]


def test_the_rtl_ladder_is_the_dashboards():
    gainmodel = pytest.importorskip("sdrbox.gainmodel")
    ours = [step["gain"] for step in autotune.default_ladder("rtlsdr")]
    assert ours == [step["stages"]["TUNER"] for step in gainmodel.ladder("rtlsdr")]


@pytest.mark.parametrize("mode", ["quick", "full"])
@pytest.mark.parametrize("at_lowest", [2.16, 1.5])
def test_a_bladerf1_gets_enough_gain_for_ads_b(mode, at_lowest):
    """Issue 266: the tune stopped at 25/0 or 30/3, 30/15 decoded two to three times as much."""
    steps = [(0, 5, 0), (3, 5, 0)] + [(6, v, 0) for v in range(5, 31, 5)]
    steps += [(6, 30, v) for v in range(3, 31, 3)]
    ladder = [
        {"label": f"{a}/{b}/{c}", "total": a + b + c, "gain_db": a + b + c} for a, b, c in steps
    ]
    res = autotune.run(BladeRf1(at_lowest), ladder, [1090e6], mode=mode, dwell=0.1)
    assert res["best"]["label"] in ("6/30/9", "6/30/12", "6/30/15"), res["reason"]
    assert "tenth" in res["reason"]


def test_more_gain_until_the_radios_own_noise_is_a_tenth_of_the_floor():
    def steps(**kw):
        # Own noise at -80 dB, the antenna's at -110 dB plus the gain.
        for i, g in enumerate(range(0, 61, 5)):
            floor = 10 * np.log10(10**-8 + 10 ** ((g - 110) / 10))
            yield {
                "index": i,
                "floor_db": floor,
                "top_dbfs": -20,
                "clip_pct": 0,
                "snr_db": None,
            } | {k: v(g) for k, v in kw.items()}

    # 35 dB lifts the floor by 6 dB, but a quarter of it is still the radio's own noise.
    known, _, _, rows = autotune.decide(list(steps(gain_db=float)))
    assert rows[known]["gain_db"] == 40
    # Steps without dB and without a reading of the radio's own noise: the rise decides.
    assert autotune.decide(list(steps()))[0] == 7
    # A radio that can only use lower steps takes the best of those.
    pos, *_ = autotune.decide(list(steps(gain_db=float, clip_pct=lambda g: float(g > 35))))
    assert rows[pos]["gain_db"] == 35


class AirspyR2:
    """The noise of an Airspy R2 on 144.8 and 433.92 MHz, from the sweeps in issue 358.

    The floor climbs 5 dB up to step 6, stays there to step 12 and only then
    follows the antenna: what climbs first is the noise behind the LNA and the
    mixer, which grows with the VGA.
    """

    rate = 1e6

    def __init__(self, antenna=-131.0):
        self.antenna, self.rng, self.stages = antenna, np.random.default_rng(5), {}
        self.asked = []

    def set(self, cand):
        self.stages = cand["elements"]
        self.asked.append(dict(self.stages))

    def grab(self, seconds):
        lna, mix, vga = (self.stages[k] for k in ("LNA", "MIX", "VGA"))
        behind = 3.4 * (vga - 10)
        power = 10**-7.0 + 10 ** ((-65.7 + behind) / 10)
        power += 10 ** ((self.antenna + 34 + 2.2 * lna + mix + behind) / 10)
        n = int(self.rate * seconds)
        z = self.rng.normal(0, 1, n) + 1j * self.rng.normal(0, 1, n)
        return (z * np.sqrt(power / 2)).astype(np.complex64)


def _airspy(mode="quick", **kw):
    radio = AirspyR2(**{k: kw.pop(k) for k in ("antenna",) if k in kw})
    ladder = autotune.default_ladder("airspy")
    own = autotune.own_noise_step("airspy")
    return radio, autotune.run(radio, ladder, [144.8e6], mode=mode, dwell=0.1, own=own, **kw)


@pytest.mark.parametrize("mode", ["quick", "full"])
def test_an_airspy_gets_past_the_noise_of_its_own_vga(mode):
    """At step 6 an R2 heard no APRS in 8 minutes, at step 17 as much as a HackRF beside it."""
    radio, res = _airspy(mode)
    steps = {s["index"]: s for s in res["steps"]}
    assert 4 <= steps[7]["floor_db"] - steps[0]["floor_db"] <= 7  # the first climb is there
    assert 15 <= res["best_index"] <= 19, res["reason"]
    assert "tenth" in res["reason"]
    assert steps[res["best_index"]]["floor_db"] - res["own_db"] >= autotune.OWN_DB
    # One extra capture for each VGA value, not for each step.
    own = [s for s in radio.asked if s["LNA"] == s["MIX"] == 0]
    assert len(own) <= len({s["VGA"] for s in radio.asked}) + 2


def test_an_airspy_with_a_deaf_antenna_takes_the_highest_usable_step():
    _, res = _airspy(antenna=-170.0)
    assert res["best_index"] == 21 and "own noise" in res["reason"]


def test_a_recheck_leaves_an_old_best_that_is_far_too_low():
    _, res = _airspy(around=6)
    assert 15 <= res["best_index"] <= 19, res["reason"]


class AirspyOnFm(AirspyR2):
    """An Airspy R2 on FM broadcast, after 98.5 MHz on 2026-12-26.

    The stations keep their power, but music moves it: a bin of the spectrum is
    10 to 20 dB up or down from one capture to the next. From step 19 on the
    radio is overloaded, and the floor rises by 14 dB where the gain adds 4.
    """

    rate = 2.5e6
    OFFSETS, LEVELS = (-0.8e6, -0.3e6, 0.2e6, 0.7e6), (-115, -102, -108, -118)

    def __init__(self, seed, overload=True):
        super().__init__()
        self.rng, self.overload = np.random.default_rng(seed), overload
        # One second on the air. In a pause a station is a carrier, in loud music
        # 150 kHz wide. The loudness and the notes change 40 times a second.
        t = np.arange(int(self.rate)) / self.rate
        part = np.arange(len(t)) * 40 // len(t)
        self.air = np.zeros(len(t), np.complex64)
        for off, level in zip(self.OFFSETS, self.LEVELS, strict=True):
            loud = self.rng.choice([0.0, 0.05, 0.3, 1.0], 40)[part] * 75e3
            notes = self.rng.uniform(100, 5000, (3, 40))
            music = sum(np.cos(2 * np.pi * f[part] * t) for f in notes) / 3
            phase = 2 * np.pi * (off * t + np.cumsum(loud * music) / self.rate)
            self.air += (10 ** (level / 20) * np.exp(1j * phase)).astype(np.complex64)

    def gain(self):
        lna, mix, vga = (self.stages[k] for k in ("LNA", "MIX", "VGA"))
        return 34 + 2.2 * lna + mix + 3.4 * (vga - 10)

    def grab(self, seconds):
        x = super().grab(seconds)
        n = len(x)
        start = self.rng.integers(len(self.air) - n)
        x += self.air[start : start + n] * np.float32(10 ** (self.gain() / 20))
        if self.overload and self.stages["LNA"] and self.gain() > 76:
            z = self.rng.normal(0, 1, n) + 1j * self.rng.normal(0, 1, n)
            x += (z * 10 ** ((1.3 * self.gain() - 141) / 20)).astype(np.complex64)
        return x * np.minimum(1, 0.6 / np.abs(x))  # it stays under full scale


def _fm(seed, **kw):
    radio = AirspyOnFm(seed, **kw)
    ladder, own = autotune.default_ladder("airspy"), autotune.own_noise_step("airspy")
    return autotune.run(radio, ladder, [98.5e6], dwell=0.1, own=own)


def test_music_on_fm_is_no_overload():
    """The box picked step 4 of 21 in one run and 16 in the next."""
    picks = [_fm(seed, overload=False)["best_index"] for seed in range(6)]
    assert min(picks) >= 14, picks


def test_a_floor_that_outruns_the_signals_is_overload():
    for seed in range(6):
        res = _fm(seed)
        steps = {s["index"]: s for s in res["steps"]}
        assert 14 <= res["best_index"] <= 18, (seed, res["best_index"], res["reason"])
        assert steps[21]["why"] == "intermodulation"


class HackRfOnFm:
    """A HackRF on FM broadcast: 8 bits, eight stations 300 kHz apart, no overload before
    the converter is full. The strongest sample is at -24 dBFS with a gain of 24 dB."""

    rate = 2.4e6

    def __init__(self, seed):
        self.rng = np.random.default_rng(seed)
        t = np.arange(int(self.rate)) / self.rate
        part = np.arange(len(t)) * 40 // len(t)
        self.air, self.total = np.zeros(len(t), np.complex64), 0
        for off in np.arange(-1.1e6, 1.1e6, 0.3e6):
            loud = self.rng.choice([0.0, 0.05, 0.3, 1.0], 40)[part] * 75e3
            notes = self.rng.uniform(100, 5000, (3, 40))
            music = sum(np.cos(2 * np.pi * f[part] * t) for f in notes) / 3
            phase = 2 * np.pi * (off * t + np.cumsum(loud * music) / self.rate)
            level = 10 ** (self.rng.uniform(-35, 0) / 20)
            self.air += (level * np.exp(1j * phase)).astype(np.complex64)
        self.air *= np.float32(10 ** (-48 / 20) / np.abs(self.air).max())

    def set(self, cand):
        self.total = cand["total"]

    def grab(self, seconds):
        n = int(self.rate * seconds)
        start = self.rng.integers(len(self.air) - n)
        x = self.air[start : start + n] * np.float32(10 ** (self.total / 20))
        x = x + 0.003 * (self.rng.normal(0, 1, n) + 1j * self.rng.normal(0, 1, n))
        steps = [np.clip(np.round(part * 128), -128, 127) for part in (x.real, x.imag)]
        return ((steps[0] + 1j * steps[1]) / 128).astype(np.complex64)


def test_music_on_a_hackrf_is_no_overload():
    """A real one stopped at LNA 8, VGA 16 on 98.5 MHz, 24 dB below full scale."""
    ladder, picks = autotune.default_ladder("hackrf")[:5], []
    for seed in (2, 5, 15, 17, 20):  # with two more captures: 32, 32, 24, 24, 32 dB
        res = autotune.run(HackRfOnFm(seed), ladder, [98.5e6], mode="full", dwell=0.1)
        picks.append(res["best"]["total"])
    assert picks == [40] * len(picks)  # the next step fills the converter


class R820tStick:
    """An RTL-SDR whose steps give what they gave on a real one on 2026-12-27, not what
    its table says: 1.3 dB from 8.7 to 12.5, and 45.9 dB over all. full_at: where the
    tuner is full (dBFS), however far the gain goes up."""

    rate = 2.4e6
    kind = "rtlsdr"
    TABLE = (0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
             28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6)  # fmt: skip
    GIVES = (0, 0.3, 0.9, 2.7, 4.4, 7.2, 8.6, 9.9, 11.5, 13.0, 14.3, 17.3, 18.8, 21.9, 23.2,
             26.6, 28.1, 31.5, 32.9, 35.1, 36.7, 38.1, 39.5, 39.8, 41.0, 41.0, 43.1, 45.3, 45.9)  # fmt: skip
    LADDER = tuple({"gain": g, "total": g, "gain_db": g, "label": f"{g} dB"} for g in TABLE)

    def __init__(self, full_at=None):
        self.rng, self.full_at, self.gain = np.random.default_rng(1), full_at, 0.0

    def set(self, cand):
        self.gain = self.GIVES[self.TABLE.index(cand["total"])]

    def noise(self, n, level):
        z = self.rng.normal(0, 1, n) + 1j * self.rng.normal(0, 1, n)
        return z * 10 ** (level / 20) / np.sqrt(2)

    def grab(self, seconds):
        n = int(self.rate * seconds)
        x = self.noise(n, -104) + 10 ** (-57 / 20) * np.exp(2j * np.pi * 0.13 * np.arange(n))
        x *= 10 ** (self.gain / 20)
        if self.full_at is not None:
            full, size = 10 ** (self.full_at / 20), np.abs(x)
            x *= full * np.tanh(size / full) / size
        x += self.noise(n, -46)
        return (np.round(x * 128) / 128).astype(np.complex64)


@pytest.mark.parametrize("mode", ["quick", "full"])
def test_a_small_step_of_the_table_is_no_compression(mode):
    """The full search stopped at 8.7 dB, 37 dB below the best signal to noise."""
    stick = R820tStick()
    ladder = autotune.default_ladder("rtlsdr")
    assert tuple(s["gain_db"] for s in ladder) == stick.TABLE
    res = autotune.run(stick, ladder, [100e6], mode=mode, dwell=0.05)
    assert res["best"]["total"] == 49.6, res["reason"]


@pytest.mark.parametrize("mode", ["quick", "full"])
@pytest.mark.parametrize("full_at, most", [(-25, 38.6), (-35, 28.0)])
def test_a_full_tuner_is_still_compression(mode, full_at, most):
    stick = R820tStick(full_at)
    res = autotune.run(stick, stick.LADDER, [100e6], mode=mode, dwell=0.05)
    assert most - 11 <= res["best"]["total"] <= most, res["reason"]
    above = next(s for s in res["steps"] if not s["usable"])
    assert above["why"] == "compression" and above["top_dbfs"] < -15


class AircraftBand:
    """A steady carrier and the stick's own clock at the last tuning point (#522)."""

    rate = 2.4e6
    kind = "rtlsdr"
    centres = (1086e6, 1090e6, 1094.1e6)

    def __init__(self, clock_hz=1094.4e6, carrier_db=None, noise_rise=0):
        self.clock_hz, self.carrier_db, self.noise_rise = clock_hz, carrier_db, noise_rise
        self.rng = np.random.default_rng(522)
        self.freq = self.centres[-1]
        self.captures = 0

    def tune(self, freq):
        self.freq = freq

    def set(self, cand):
        self.gain = cand["gain_db"]

    def grab(self, seconds):
        self.captures += 1
        n = int(self.rate * seconds)
        t = np.arange(n) / self.rate
        x = 0.001 * (self.rng.normal(size=n) + 1j * self.rng.normal(size=n))
        if self.gain >= 48:
            x *= 10 ** (self.noise_rise / 20)
        if self.freq == self.centres[-1]:
            x += 0.01 * np.exp(2j * np.pi * (self.clock_hz - self.freq) * t)
        if self.carrier_db:
            x += 10 ** (self.carrier_db[self.gain] / 20) * np.exp(-2j * np.pi * 300e3 * t)
        return x.astype(np.complex64)


@pytest.mark.parametrize("offset", [-109e3, 0, 109e3])
def test_only_an_rtl_leaves_its_own_clock_out_of_the_signal_measurements(offset):
    radio = AircraftBand(1094.4e6 + offset)
    ladder = R820tStick.LADDER[-3:]
    rtl = autotune.run(radio, ladder, radio.centres, mode="full", dwell=0.02)
    assert rtl["best_index"] == 2
    assert all(s["snr_db"] is None and s["signal_rise_db"] is None for s in rtl["steps"])
    # The raw spectral peak still includes the line.
    assert rtl["peak_dbfs"] == pytest.approx(-40, abs=2)
    radio.kind = "hackrf"
    other = autotune.run(radio, ladder, radio.centres, mode="full", dwell=0.02)
    assert other["steps"][1]["compressed"] and other["snr_db"] > 30


def test_a_signal_outside_the_clock_window_still_counts():
    radio = AircraftBand(1094.4e6 + 125e3)
    out = autotune.run(radio, R820tStick.LADDER[-3:], [radio.freq], dwell=0.02)
    assert out["steps"][1]["compressed"] and out["snr_db"] > 30


@pytest.mark.parametrize("rise, noise, best", [(1.4, 0, 2), (0.2, 0, 0), (1.4, 1, 0)])
def test_a_short_step_near_the_top_needs_a_confirmed_snr_improvement(rise, noise, best):
    carrier = {44.5: -45, 48.0: -45 + rise, 49.6: -45 + rise + 0.2}
    radio = AircraftBand(carrier_db=carrier, noise_rise=noise)
    out = autotune.run(radio, R820tStick.LADDER[-3:], [radio.freq], dwell=0.02)
    assert out["steps"][1]["signal_rise_db"] == pytest.approx(rise, abs=0.1)
    assert out["best_index"] == best
    assert radio.captures == 3 + 2 * autotune.CONFIRM


def test_the_clock_cannot_hide_a_clipped_or_nearly_full_converter():
    class LoudClock(AircraftBand):
        def grab(self, seconds):
            x = super().grab(seconds)
            t = np.arange(len(x)) / self.rate
            amplitude = {44.5: 0, 48.0: 0.8, 49.6: 1.0}[self.gain]
            return x + amplitude * np.exp(2j * np.pi * (self.clock_hz - self.freq) * t)

    radio = LoudClock()
    out = autotune.run(radio, R820tStick.LADDER[-3:], [radio.freq], dwell=0.02)
    assert out["best_index"] == 0
    assert "headroom" in out["steps"][1]["why"]
    assert "clips" in out["steps"][2]["why"]


def test_the_stored_airspy_sweep_of_issue_358():
    # floor_db of steps 0, 4, 5, 6, 7, 8, 9, 10, 14, 18, 21 at 433.92 MHz
    floors = {0: -99.97, 4: -98.86, 5: -96.73, 6: -94.19, 7: -94.35, 8: -94.42, 9: -94.11,
              10: -94.06, 14: -92.69, 18: -83.9, 21: -71.53}  # fmt: skip
    rows = [
        {"index": i, "floor_db": f, "top_dbfs": -30.0, "clip_pct": 0.0, "snr_db": None}
        for i, f in floors.items()
    ]
    assert rows[autotune.decide(rows)[0]]["index"] == 6  # what the box did
    # Steps 6 to 14 share one VGA value, so step 6 is their own noise. Above: an estimate.
    own = {0: -99.97, 4: -98.9, 5: -96.8, 18: -91.0, 21: -84.5}
    rows = [r | {"own_db": own.get(r["index"], -94.2)} for r in rows]
    assert rows[autotune.decide(rows)[0]]["index"] == 21


def test_measure_reads_floor_clipping_and_ignores_bursts():
    rng = np.random.default_rng(1)
    n = 1 << 16
    x = (rng.normal(0, 1e-3, n) + 1j * rng.normal(0, 1e-3, n)).astype(np.complex64)
    quiet = autotune.measure(x)
    burst = x.copy()
    burst[: n // 5] += 0.5  # on for a fifth of the capture
    m = autotune.measure(burst)
    assert abs(m["floor_db"] - quiet["floor_db"]) < 1.0  # the median ignores it
    clipped = np.clip(x * 2000, -1, 1)
    assert autotune.measure(clipped.astype(np.complex64))["clip_pct"] > 1


def test_coarse_plan():
    assert autotune.coarse_plan(5) == [0, 1, 2, 3, 4]
    plan = autotune.coarse_plan(29)
    assert plan[0] == 0 and plan[-1] == 28 and len(plan) == 7
    assert autotune.coarse_plan(29, around=20) == [0, 17, 18, 19, 20, 21, 22, 23]


@pytest.mark.parametrize("requested,expected", [(None, 3e6), ("6M", 6e6), ("2.5M", None)])
def test_autotune_uses_the_attached_airspy_rates(monkeypatch, capsys, requested, expected):
    from sdrdsp.__main__ import build_parser

    writes = []
    radio = SimpleNamespace(
        listSampleRates=lambda *_: [6e6, 3e6],
        writeSetting=lambda key, value: writes.append((key, value)),
        setSampleRate=lambda rx, ch, rate: setattr(radio, "rate", rate),
        getSampleRate=lambda *_: radio.rate,
        setFrequency=lambda *_: None,
        hasGainMode=lambda *_: False,
        listGains=lambda *_: [],
        setupStream=lambda *_: "stream",
        getStreamMTU=lambda *_: 1024,
        activateStream=lambda *_: None,
        readStream=lambda *_, **__: SimpleNamespace(ret=0, flags=0),
        deactivateStream=lambda *_: None,
        closeStream=lambda *_: None,
    )
    mod = SimpleNamespace(Device=lambda _: radio, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    monkeypatch.setattr(autotune, "run", lambda *_args, **_kw: {"event": "autotune"})
    argv = ["autotune", "airspy:serial=42", "145M", "--setting", "biastee=true"]
    if requested:
        argv += ["--rate", requested]
    code = autotune.cmd_autotune(build_parser().parse_args(argv))
    result = json.loads(capsys.readouterr().out)
    if expected:
        assert code == 0 and result["rate"] == radio.rate == expected
        assert writes == [("biastee", "true")]
    else:
        assert code == 1 and "3 or 6 MS/s" in result["error"]
        assert not writes


def test_cli_on_the_simulator_prints_steps_and_a_result():
    cands = [{"setting": {"stages": {"TUNER": g}}, "label": f"{g} dB", "total": g,
              "elements": {"TUNER": g}} for g in (0, 10, 20, 30, 40, 50)]  # fmt: skip
    out = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "autotune", "simulate", "433.92M", "--rate", "1M",
         "--candidates", json.dumps(cands), "--steps", "--dwell", "0.05"],
        capture_output=True, text=True, cwd=ROOT, timeout=120, check=True,
    ).stdout.splitlines()  # fmt: skip
    events = [json.loads(ln) for ln in out]
    assert {e["event"] for e in events} == {"autotune-step", "autotune"}
    final = events[-1]
    assert final["best"]["setting"]["stages"]["TUNER"] in (20, 30, 40)
    assert final["freq"] == 433_920_000
    assert final["bins"] == 1024 and final["enbw_bins"] == pytest.approx(1.5015)
    assert final["floor_ref_dbfs_hz"] == events[0]["floor_dbfs_hz"]
    chosen = next(s for s in final["steps"] if s["index"] == final["best_index"])
    assert final["floor_dbfs_hz"] == chosen["floor_dbfs_hz"] < chosen["floor_db"]
    assert final["peak_dbfs"] == chosen["peak_dbfs"] > chosen["floor_db"]


def test_gain_elements_from_the_environment():
    assert gainenv.parse("LNA=32, VGA=24,AMP=0,bad,X=y") == {"LNA": 32.0, "VGA": 24.0, "AMP": 0.0}
    seen = []
    done = gainenv.apply(
        lambda n, v: seen.append((n, v)), {"lna": 8, "IF": 3}, known=lambda: ["LNA", "VGA"]
    )
    assert seen == [("LNA", 8.0)] and done == {"LNA": 8.0}
    assert gainenv.apply(lambda n, v: pytest.fail("nothing to set"), {}, known=lambda: 1 / 0) == {}
    assert gainenv.from_env({"SDRDSP_GAIN_ELEMENTS": "TUNER=33.8"}) == {"TUNER": 33.8}


def test_cli_rejects_empty_ladder_with_failure_status():
    result = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "autotune", "simulate", "145M", "--candidates", "[]"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=20,
        check=False,
    )
    assert result.returncode == 2
    assert "non-empty" in result.stderr


class LateSoapy:
    """A radio on a clock of its own. Like SoapyHackRF it hands out whole transfers, keeps those
    that nobody fetched, and a gain change shows only in samples taken after it."""

    MTU = 20_000  # 20 ms at 1 MS/s, as 55 ms of a HackRF at 2.4 MS/s
    now = 0.0

    def __init__(self, args):
        self.gains = [(0.0, 0.0)]  # (since when, dB)
        self.fetched, self.rate = 0, 0.0
        LateSoapy.now = 0.0

    def __getattr__(self, name):
        return lambda *a: None

    def hasGainMode(self, d, c):
        return False

    def listGains(self, d, c):
        return ["LNA"]

    def setSampleRate(self, d, c, rate):
        self.rate = rate

    def getSampleRate(self, d, c):
        return self.rate

    def getStreamMTU(self, stream):
        return self.MTU

    def setGain(self, d, c, name, db):
        self.gains.append((LateSoapy.now, db))

    def readStream(self, stream, buffs, n, timeoutUs=0):
        transfer = self.fetched // self.MTU
        LateSoapy.now = max(LateSoapy.now, (transfer + 1) * self.MTU / self.rate)
        n = min(n, (transfer + 1) * self.MTU - self.fetched)
        at = (self.fetched + np.arange(n)) / self.rate
        since, db = np.array(self.gains).T
        buffs[0][:n] = 10 ** (db[np.searchsorted(since, at, side="right") - 1] / 20)
        self.fetched += n
        return SimpleNamespace(ret=n, flags=0)


@pytest.mark.parametrize("kind", ["rtlsdr", "hackrf"])  # the second one runs faster (hackrf.py)
@pytest.mark.parametrize("busy_s", [0.0, 0.013, 0.2])
def test_a_capture_holds_nothing_from_before_the_gain_change(monkeypatch, busy_s, kind):
    """On a real HackRF the search chose 24, 40, 52 and 68 dB for one station: the loud end of
    the step before was still in the capture, and the new gain seemed to overload."""
    monkeypatch.setattr(autotune.time, "monotonic", lambda: LateSoapy.now)
    soapy = SimpleNamespace(Device=LateSoapy, SOAPY_SDR_RX=1, SOAPY_SDR_CF32="CF32")
    radio = autotune.SoapyCapture(kind, 98.5e6, 1e6, {}, soapy=soapy)
    assert radio.kind == kind
    for db in (-3.0, -40.0, -10.0, -60.0):
        want = pytest.approx(10 ** (db / 20), rel=1e-3)
        LateSoapy.now += busy_s  # the last capture is looked at, and samples go on coming
        radio.set({"elements": {"LNA": db}})
        x = radio.grab(0.05)
        assert len(x) == 50_000
        assert np.abs(x).max() == want and np.abs(x).min() == want, db


def test_default_hackrf_gain_requires_a_controllable_amplifier():
    soapy = SimpleNamespace(Device=LateSoapy, SOAPY_SDR_RX=1, SOAPY_SDR_CF32="CF32")
    radio = autotune.SoapyCapture("hackrf", 98.5e6, 1e6, {}, soapy=soapy)
    with pytest.raises(ValueError, match="AMP"):
        radio.set(autotune.default_ladder("hackrf")[0])


def test_no_gain_change_before_the_first_samples(monkeypatch):
    """A real HackRF went deaf in 1 of 10 to 50 starts when its gain was set right after the
    start, and stayed so for the next programs on that frequency."""
    log = []

    class Logged(LateSoapy):
        def activateStream(self, stream):
            log.append("start")

        def setGain(self, *a):
            log.append("gain")
            super().setGain(*a)

        def readStream(self, *a, **kw):
            log.append("samples")
            return super().readStream(*a, **kw)

    monkeypatch.setattr(autotune.time, "monotonic", lambda: LateSoapy.now)
    soapy = SimpleNamespace(Device=Logged, SOAPY_SDR_RX=1, SOAPY_SDR_CF32="CF32")
    radio = autotune.SoapyCapture("hackrf", 98.5e6, 1e6, {}, soapy=soapy)
    radio.set({"elements": {"LNA": 8}})
    assert log.index("samples") < log.index("gain") and log[0] == "start"

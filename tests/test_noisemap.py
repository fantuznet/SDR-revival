"""Receiver rates, burst quality and bounded work for the noise sweep."""

import json
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import bench, devices, gainenv, noisemap
from sdrdsp.__main__ import main


@pytest.fixture
def captures(monkeypatch):
    monkeypatch.delenv(gainenv.ENV, raising=False)
    seen = []

    def grab(args, f, rate, gain, settings, secs, keep):
        seen.append((args, f, rate, gain, settings))
        assert keep == int(secs * rate)
        samples = np.full(keep, 0.01, dtype=np.complex64)
        samples[::4] *= -1
        return bench.StreamStats(samples=keep, elapsed=secs, rate_configured=rate), samples

    monkeypatch.setattr(bench, "stream_soapy", grab)
    return seen


def fake_airspy(monkeypatch, rates):
    def radio(args):
        assert args == "driver=airspy,serial=42"
        return SimpleNamespace(listSampleRates=lambda rx, channel: rates)

    monkeypatch.setitem(sys.modules, "SoapySDR", SimpleNamespace(Device=radio, SOAPY_SDR_RX=0))


@pytest.mark.parametrize("rates,expected", [([10e6, 2.5e6], 2.5e6), ([6e6, 3e6], 3e6)])
def test_airspy_uses_attached_model_and_safe_gains(monkeypatch, captures, capsys, rates, expected):
    fake_airspy(monkeypatch, rates)
    main(["noisemap", "airspy:serial=42", "--bands", "144M:146M", "--dwell", "0.01"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["gain"] for r in rows] == [0, 5, 10, 15, 20]
    assert len(captures) == 5
    assert all(r["rate"] == expected and r["steps"] == 1 for r in rows)
    assert all(
        arg == "driver=airspy,serial=42" and rate == expected for arg, _, rate, _, _ in captures
    )


@pytest.mark.parametrize("rates", [[], [2.4e6], [None]])
def test_airspy_unknown_rates_fail_with_manual_hint(monkeypatch, captures, rates):
    fake_airspy(monkeypatch, rates)
    with pytest.raises(SystemExit, match="--rate 3M"):
        main(["noisemap", "airspy:serial=42", "--bands", "144M:146M"])
    assert not captures


def test_explicit_rate_skips_separate_probe_and_keeps_settings(monkeypatch, captures):
    monkeypatch.setattr(devices, "airspy_rate", lambda _: pytest.fail("unexpected rate probe"))
    main([
        "noisemap", "airspy", "--bands", "144M:146M", "--rate", "3M", "--gains", "15",
        "--setting", "biastee=true",
    ])  # fmt: skip
    assert len(captures) == 1 and captures[0][2:] == (3e6, 15, {"biastee": "true"})


@pytest.mark.parametrize("args", [[], ["--rate", "3M"]])
def test_noisemap_checks_the_open_airspy_before_power_even_after_a_probe(monkeypatch, args):
    # The optional discovery sees a Mini. The opened radio is an R2 whose
    # getSampleRate would echo any request, even an unsupported one.
    monkeypatch.delenv(gainenv.ENV, raising=False)
    opened = []

    def radio(target):
        opened.append(target)
        rates = [3e6, 6e6] if not args and len(opened) == 1 else [2.5e6, 10e6]
        return SimpleNamespace(
            listSampleRates=lambda *_: rates,
            getSampleRate=lambda *_: 3e6,
            writeSetting=lambda *_: pytest.fail("applied power before checking the rate"),
        )

    monkeypatch.setitem(sys.modules, "SoapySDR", SimpleNamespace(Device=radio, SOAPY_SDR_RX=0))
    with pytest.raises(SystemExit, match=r"2\.5 or 10 MS/s, not 3"):
        main([
            "noisemap", "airspy:serial=42", "--bands", "144M:146M", *args,
            "--gains", "15", "--setting", "biastee=true",
        ])  # fmt: skip
    assert opened == ["driver=airspy,serial=42"] * (1 if args else 2)


@pytest.mark.parametrize("device,rate", [("rtlsdr", 2.4e6), ("bladerf", 5e6), ("hackrf", 8e6)])
def test_hardware_defaults_keep_narrow_survey_inside_band(device, rate, captures):
    main(["noisemap", device, "--bands", "439.9M:440M", "--gains", "20", "--dwell", "0.01"])
    assert len(captures) == 1
    assert captures[0][2] == rate and 439.9e6 < captures[0][1] < 440e6


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--rate", "2.4M"], "--rate 3M"),
        (["--rate", "3M", "--gains", "22"], "gains"),
        (["--rate", "3M", "--gains", "nan"], "gains"),
        (["--rate", "3M", "--dwell", "2"], "samples per step"),
        (["--rate", "3M", "--setting", "bad"], "key=value"),
    ],
)
def test_invalid_requests_never_stream(args, message, captures):
    with pytest.raises(SystemExit, match=message):
        main(["noisemap", "airspy", "--bands", "144M:146M", *args])
    assert not captures


@pytest.mark.parametrize(
    "failure",
    ["no-rate", "rate-mismatch", "overflows", "timeouts", "errors", "short", "silent", "nan"],
)
def test_bad_capture_never_emits_a_partial_map(monkeypatch, captures, capsys, failure):
    original = bench.stream_soapy

    def grab(*args, **kwargs):
        stats, data = original(*args, **kwargs)
        if len(captures) == 2:
            if failure == "no-rate":
                stats.rate_configured = None
            elif failure == "rate-mismatch":
                stats.rate_configured = 2.5e6
            elif failure == "short":
                data = data[:1024]
            elif failure == "silent":
                data.fill(0)
            elif failure == "nan":
                data[0] = np.nan
            else:
                setattr(stats, failure, 1)
        return stats, data

    monkeypatch.setattr(bench, "stream_soapy", grab)
    with pytest.raises(SystemExit, match="--rate 3M" if "rate" in failure else "capture"):
        main(["noisemap", "airspy", "--bands", "144M:146M", "--rate", "3M", "--gains", "5,10"])
    assert len(captures) == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize(
    ("bands", "gains", "rate", "dwell"),
    [
        ([(1, 6e9)], [1], 1000, 2),
        ([(1e6, 2e6)] * 64, [1] * 17, 2e6, 0.01),
        ([(1e6, 2e6)] * 64, [1, 2], 40e6, 0.1),
        ([(1e6, 1.01e6)] * 64, [1], 100e3, 5),
        ([(1e6, 2e6)], [1], 1e6, float("inf")),
    ],
)
def test_rejects_oversized_sweeps_before_first_capture(bands, gains, rate, dwell):
    with pytest.raises(ValueError):
        noisemap.sweep(lambda *_: pytest.fail("attempted capture"), bands, gains, rate, dwell)


def test_narrow_map_uses_only_requested_spectrum_but_detects_adc_clipping():
    rate = 8e6
    n = 65536
    t = np.arange(n) / rate
    noise = np.random.default_rng(13).normal(0, 0.001, n)

    def grab(centre, *_):
        # A large signal 1 MHz away must not dominate this 200 kHz band.
        tone = np.exp(2j * np.pi * (145e6 - centre) * t)
        return noise + tone * (0.01 + np.exp(2j * np.pi * 1e6 * t))

    row = noisemap.sweep(grab, [(144.9e6, 145.1e6)], [10], rate, n / rate)[0]
    assert row["peak_db"] < -35 and row["signals"] == 1
    assert row["bins"] == 1024 and row["enbw_bins"] == pytest.approx(1.5015)
    assert row["rate"] == rate
    assert row["peak_dbfs"] - row["peak_db"] == pytest.approx(1.76, abs=0.1)
    assert row["floor_db"] - row["floor_dbfs_hz"] == pytest.approx(
        10 * np.log10(rate / 1024), abs=0.15
    )
    assert row["clip_pct"] > 0.01 and row["suggested_gain"] is None


def test_readings_at_the_converter_steps_are_marked():
    """A HackRF at low gain measures its own 8-bit steps, not the antenna."""
    rng = np.random.default_rng(4)

    def grab(level):
        def capture(f, gain, secs):
            n = int(8e6 * secs)
            x = rng.normal(0, level, n) + 1j * rng.normal(0, level, n)
            return (np.round(x.real * 128) / 128 + 1j * np.round(x.imag * 128) / 128).astype(
                np.complex64
            )

        return capture

    bands = [(144e6, 146e6)]
    (quiet,) = noisemap.sweep(grab(0.002), bands, [30], 8e6, 0.01, bits=8)
    (loud,) = noisemap.sweep(grab(0.04), bands, [72], 8e6, 0.01, bits=8)
    (unknown,) = noisemap.sweep(grab(0.002), bands, [30], 8e6, 0.01)
    assert quiet["adc_limited"] is True and loud["adc_limited"] is False
    assert "adc_limited" not in unknown


def test_hackrf_sweep_reaches_the_highest_gain_without_the_amplifier(captures, capsys):
    main(["noisemap", "hackrf", "--bands", "144M:146M", "--dwell", "0.01"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["gain"] for r in rows] == [0, 10, 20, 30, 40, 48]
    assert all("adc_limited" in r for r in rows)


def test_bandcheck_counts_groups_on_each_band_above_the_local_floor():
    # Same receiver settings and dwell as the survey, two quiet artificial bands.
    rate = 2_048_000
    bands = [(144e6, 145e6), (435e6, 436e6)]
    rng = np.random.default_rng(472)

    def grab(freq, gain, dwell):
        n = int(rate * dwell)
        x = 0.001 * (rng.normal(size=n) + 1j * rng.normal(size=n))
        # A strong signal at receiver DC must not count. Only the second band
        # carries the two separated tones, each spread over several FFT bins.
        x += 0.05
        if freq > 400e6:
            for offset in (-192e3, 96e3):
                x += 0.01 * np.exp(2j * np.pi * offset * np.arange(n) / rate)
        return x

    result = noisemap.sweep(grab, bands, [48], rate, 0.1)
    assert [r["signals"] for r in result] == [0, 2]
    assert all(r["clip_pct"] == 0 for r in result)

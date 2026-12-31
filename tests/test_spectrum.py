"""sdrdsp spectrum: the live rows behind the dashboard's spectrum view (numpy only)."""

import base64
import json
import subprocess
import sys
from pathlib import Path
from typing import ClassVar

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp import spectrum as sp

ROOT = Path(__file__).resolve().parent.parent


def decode(row):
    q = np.frombuffer(base64.b64decode(row["data"]), dtype=np.uint8)
    return row["min_db"] + q / 255.0 * (row["max_db"] - row["min_db"])


def write_tone(tmp_path, datatype="ci16_le", rate=1e6, freq=144.8e6, offset=200e3, seconds=0.5):
    n = int(rate * seconds)
    k = np.arange(n)
    rng = np.random.default_rng(3)
    iq = 0.3 * np.exp(2j * np.pi * offset / rate * k) + 0.001 * (
        rng.standard_normal(n) + 1j * rng.standard_normal(n)
    )
    base = tmp_path / "tone"
    data, _ = sigmf_io.paths(base)
    if datatype == "cf32_le":
        iq.astype(np.complex64).tofile(data)
    else:
        inter = np.empty(2 * n, dtype=np.float64)
        inter[0::2], inter[1::2] = iq.real, iq.imag
        if datatype == "ci16_le":
            (inter * 32767).astype("<i2").tofile(data)
        elif datatype == "ci8":
            (inter * 127).astype("i1").tofile(data)
        else:
            (inter * 127.5 + 127.5).astype("u1").tofile(data)
    sigmf_io.write_meta(base, datatype, rate, freq)
    return str(base) + ".sigmf-meta"


def peak_offset(row, rate):
    db = decode(row)
    return (np.argmax(db) / len(db) - 0.5) * rate


def test_power_db_puts_a_tone_in_its_bin():
    rate, bins = 1e6, 512
    k = np.arange(bins * 4)
    iq = np.exp(2j * np.pi * -250e3 / rate * k).astype(np.complex64)
    db = sp.power_db(iq, bins, 4, np.hanning(bins).astype(np.float32))
    assert db.shape == (bins,)
    assert (np.argmax(db) / bins - 0.5) * rate == pytest.approx(-250e3, abs=rate / bins)
    assert db.max() == pytest.approx(0.0, abs=1.5)  # a full-scale tone reads ~0 dBFS


def test_enbw_turns_bins_into_channel_power():
    """A band of noise reads its true power once the window's ENBW is divided out,
    as the dashboard's channel-power readout does with the header's enbw_bins."""
    bins = 1024
    win = np.hanning(bins).astype(np.float32)
    enbw = sp.enbw_bins(win)
    assert enbw == pytest.approx(1.5, abs=0.01)
    rng = np.random.default_rng(7)
    sigma2 = 1e-4  # total noise power, spread evenly over the whole span
    n = bins * 64
    iq = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * np.sqrt(sigma2 / 2)
    db = sp.power_db(iq.astype(np.complex64), bins, 64, win)
    total = np.sum(10 ** (db / 10)) / enbw
    assert 10 * np.log10(total) == pytest.approx(10 * np.log10(sigma2), abs=0.3)
    # A quarter of the span holds a quarter of the power.
    quarter = np.sum(10 ** (db[: bins // 4] / 10)) / enbw
    assert 10 * np.log10(quarter / sigma2) == pytest.approx(-6.02, abs=0.4)


@pytest.mark.parametrize("rate", [256e3, 2.048e6])
def test_same_recording_has_one_density_and_one_tone_power(tmp_path, rate):
    """White-noise power scales with bandwidth. A bin-centred tone stays fixed."""
    from sdrdsp import autotune, noisemap, waterfall

    n = 16384
    rng = np.random.default_rng(999)
    noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * np.sqrt(rate * 1e-11 / 2)
    iq = noise + 0.25 * np.exp(2j * np.pi * 32e3 / rate * np.arange(n))
    meta = sigmf_io.write_samples(tmp_path / "density", iq, rate, 145e6)
    for bins in (256, 1024, 4096):
        frames = n // bins
        source = sp.recording(meta, n, fps=10)
        _, samples = next(source)
        row = next(sp.rows(iter([(0, samples)]), bins, frames, rate=rate))
        wf = waterfall.compute(meta, rows=1, bins=bins, ffts_per_row=frames, accel="off")
        tuned = autotune.measure(samples, rate, bins=bins)
        mapped = noisemap.analyse(samples, rate=rate, bins=bins)
        for result in (row, wf, tuned, mapped):
            assert result["floor_dbfs_hz"] == pytest.approx(-110, abs=0.25)
            assert result["peak_dbfs"] == pytest.approx(20 * np.log10(0.25), abs=0.05)
        assert wf["units"] == "dBFS"
        assert wf["enbw_bins"] == pytest.approx(sp.enbw_bins(np.hanning(bins)), abs=0.0001)
        assert mapped["peak_db"] == pytest.approx(
            mapped["peak_dbfs"] - 10 * np.log10(wf["enbw_bins"]), abs=0.001
        )
        assert tuned["floor_db"] == autotune.measure(samples, bins=bins)["floor_db"]
        source.close()


def test_density_corrects_single_fft_median_and_rejects_bad_rate():
    bins = 4096
    rate = 1e6
    rng = np.random.default_rng(24)
    iq = (rng.standard_normal(bins) + 1j * rng.standard_normal(bins)) * np.sqrt(1e-5 / 2)
    row = next(sp.rows(iter([(0, iq)]), bins, 1, rate=rate))
    assert row["floor_dbfs_hz"] == pytest.approx(-110, abs=0.35)
    silent = next(sp.rows(iter([(0, np.zeros_like(iq))]), bins, 1, rate=rate))
    assert silent["floor_dbfs_hz"] is None and silent["peak_dbfs"] is None
    with pytest.raises(sp.SpectrumError, match="sample rate"):
        next(sp.rows(iter([(0, iq)]), bins, 1, rate=0))


def test_ranger_follows_slowly_but_rises_fast():
    r = sp.Ranger(alpha=0.1)
    lo, hi = r.update(np.full(100, -80.0))
    assert lo == pytest.approx(-86) and hi == pytest.approx(-50)
    lo2, _ = r.update(np.full(100, -40.0))
    assert -86 < lo2 < -80  # the floor moves a little per row
    loud = np.full(100, -80.0)
    loud[5] = 0.0
    _, hi3 = r.update(loud)
    assert hi3 > -30  # a strong signal is not clipped for long


def test_quantise_clips():
    q = sp.quantise(np.array([-200.0, -50.0, 100.0]), -100.0, 0.0)
    assert list(q) == [0, 127, 255]


@pytest.mark.parametrize("datatype", ["ci16_le", "cf32_le", "ci8", "cu8"])
def test_recording_rows_show_the_tone(tmp_path, datatype):
    base = write_tone(tmp_path, datatype)
    freq, rate = sp.recording_info(base)
    assert (freq, rate) == (144.8e6, 1e6)
    rows = list(sp.rows(sp.recording(base, 1024 * 2, fps=10), 1024, 2))
    assert len(rows) == 5  # 0.5 s at 10 rows/s
    assert [r["t"] for r in rows] == pytest.approx([0, 0.1, 0.2, 0.3, 0.4])
    for r in rows:
        assert peak_offset(r, rate) == pytest.approx(200e3, abs=2 * rate / 1024)


def test_recording_waterfall_and_live_rows_agree_on_dbfs(tmp_path):
    """The capture browser's waterfall and the live view read the same level
    for the same tone (a 0.3 amplitude tone is -10.5 dBFS); the waterfall
    once divided by the FFT size instead and read about 21 dB high."""
    from sdrdsp import waterfall

    base = write_tone(tmp_path, "cf32_le")
    live = max(decode(r).max() for r in sp.rows(sp.recording(base, 512 * 4, fps=10), 512, 4))
    wf = waterfall.compute(base, rows=20, bins=512, accel="off")
    assert live == pytest.approx(20 * np.log10(0.3), abs=1.6)
    assert wf["max_db"] == pytest.approx(live, abs=2.0)


def test_recording_loops_and_rejects_short_files(tmp_path):
    base = write_tone(tmp_path, seconds=0.2)
    src = sp.recording(base, 1024, fps=10, loop=True)
    ts = [next(src)[0] for _ in range(5)]
    assert ts == pytest.approx([0, 0.1, 0, 0.1, 0])
    del src  # Windows cannot rewrite a file that is still memory-mapped
    (tmp_path / "tiny").mkdir()
    tiny = write_tone(tmp_path / "tiny", seconds=0.0005)
    with pytest.raises(sp.SpectrumError, match="too short"):
        next(sp.recording(tiny, 1024, fps=10))


def test_made_up_radios_differ_on_the_same_band():
    """What the Side by side panel shows with --simulate: one hears more, one is off."""
    rate, bins = 2.4e6, 2048
    win = np.hanning(bins).astype(np.float32)

    def heard(vary):
        _, iq = next(sp.simulated(433.92e6, rate, bins * 8, fps=10, vary=vary))
        db = sp.power_db(iq, bins, 8, win)
        floor = float(np.median(db))
        low = slice(0, bins // 3)
        weak = slice(round(0.86 * bins), round(0.9 * bins))
        return db[low].max() - floor, int(np.argmax(db[low])), db[weak].max() - floor

    first, second, third = heard(0), heard(1), heard(2)
    assert second[0] < first[0] - 3 < third[0] - 5
    assert second[1] == first[1] + 1  # 1.2 kHz higher
    assert first[2] > 20 and third[2] > 20 and second[2] < 6


def test_simulated_band_has_its_signals():
    rate, bins = 2.4e6, 1024
    src = sp.simulated(433.92e6, rate, bins * 4, fps=10)
    t, iq = next(src)
    assert t == 0 and iq.dtype == np.complex64 and len(iq) == bins * 4
    db = sp.power_db(iq, bins, 4, np.hanning(bins).astype(np.float32))
    floor = np.median(db)
    assert -95 < floor < -65  # per 2.3 kHz bin, like a radio with sensible gain
    for off in (-0.31, -0.08, 0.38):  # carrier, FM voice (on at t=0), weak carrier
        i = int((off + 0.5) * bins)
        assert db[i - 3 : i + 4].max() > floor + 10, off
    # It moves: the sweeping carrier is elsewhere 10 s later.
    later = [next(src) for _ in range(100)][-1]
    assert later[0] == pytest.approx(10.0)


def test_stream_paces_and_frames():
    lines, sleeps, now = [], [], [0.0]

    def clock():
        return now[0]

    def sleep(s):
        sleeps.append(s)
        now[0] += s

    src = sp.simulated(100e6, 1e6, 256, fps=5)
    n = sp.stream(src, {"frequency": 100e6}, 256, 5, 1, lines.append, frames=3,
                  clock=clock, sleep=sleep)  # fmt: skip
    msgs = [json.loads(x) for x in lines]
    assert n == 3 and [m["type"] for m in msgs] == ["start", "row", "row", "row", "end"]
    assert msgs[0]["frequency"] == 100e6 and msgs[-1]["reason"] == "frames"
    assert sleeps == pytest.approx([0.2, 0.2])
    assert len(base64.b64decode(msgs[1]["data"])) == 256


def run(*args):
    return subprocess.run(
        [sys.executable, "-m", "sdrdsp", "spectrum", *args],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )  # fmt: skip


def test_cli_simulate_and_recording(tmp_path):
    p = run("--simulate", "--freq", "144.8M", "--rate", "1M", "--bins", "256", "--fps", "25",
            "--frames", "2")  # fmt: skip
    msgs = [json.loads(x) for x in p.stdout.splitlines()]
    assert p.returncode == 0, p.stderr
    assert msgs[0] == {"type": "start", "frequency": 144.8e6, "sample_rate": 1e6, "bins": 256,
                       "fps": 25.0, "average": 4, "source": "simulated", "units": "dBFS",
                       "window": "hann", "enbw_bins": 1.5059}  # fmt: skip
    assert [m["type"] for m in msgs[1:]] == ["row", "row", "end"]
    base = write_tone(tmp_path, seconds=0.2)
    p = run("--source", f"file:{base}", "--bins", "512", "--fps", "25")
    msgs = [json.loads(x) for x in p.stdout.splitlines()]
    assert msgs[0]["source"] == "recording" and msgs[-1] == {"type": "end",
                                                             "reason": "end of recording"}  # fmt: skip
    assert len(msgs) == 2 + 5


def test_cli_rejects_bad_input():
    assert "power of two" in run("--simulate", "--bins", "1000").stderr
    assert "--fps" in run("--simulate", "--fps", "0").stderr
    p = run("--source", "rtlsdr", "--freq", "5G")
    assert p.returncode != 0 and "outside" in p.stderr
    assert json.loads(p.stdout.splitlines()[-1])["type"] == "error"
    assert "needs --freq" in run("--source", "airspy").stderr


def test_long_fft_averages_warn_without_changing_settings():
    p = run("--simulate", "--rate", "100k", "--bins", "4096", "--average", "32", "--frames", "1")
    header, row, _ = map(json.loads, p.stdout.splitlines())
    assert header["average"] == 32 and header["fps"] == 10
    assert "1.311 s" in header["warning"] and "0.76 rows/s" in header["warning"]
    assert row["floor_dbfs_hz"] < -90 and -25 < row["peak_dbfs"] < -20


def test_radio_needs_soapy(monkeypatch):
    monkeypatch.setitem(sys.modules, "SoapySDR", None)
    with pytest.raises(sp.SpectrumError, match="python3-soapysdr"):
        next(sp.radio("rtlsdr", 100e6, 2.4e6, None, 1024, 10))


class FakeStream:
    def __init__(self, ret):
        self.ret = ret


class FakeSoapy:
    """Enough of SoapySDR.Device: a tone at +100 kHz, 4096 samples per read."""

    log: ClassVar[list] = []

    def __init__(self, args):
        self.log.append(("open", args))
        self.k = 0

    def writeSetting(self, k, v):
        self.log.append(("setting", k, v))

    def setSampleRate(self, d, c, r):
        self.rate = r

    def getSampleRate(self, d, c):
        return self.rate

    def setFrequency(self, d, c, f):
        self.log.append(("freq", f))

    def setGainMode(self, d, c, auto):
        self.log.append(("agc", auto))

    def setGain(self, d, c, *gain):
        self.log.append(("gain", *gain))

    def listGains(self, d, c):
        return ["LNA", "MIX", "VGA"]

    def setupStream(self, d, fmt):
        return "s"

    def activateStream(self, s):
        pass

    def deactivateStream(self, s):
        self.log.append(("deactivate",))

    def closeStream(self, s):
        pass

    def readStream(self, s, bufs, n, timeoutUs=0):
        n = min(n, 4096)
        k = np.arange(self.k, self.k + n)
        bufs[0][:n] = np.exp(2j * np.pi * 100e3 / self.rate * k)
        self.k += n
        return FakeStream(n)


def test_radio_reads_through_soapy(monkeypatch):
    import types

    mod = types.SimpleNamespace(Device=FakeSoapy, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    FakeSoapy.log = []
    src = sp.radio("rtlsdr:serial=1", 144.8e6, 1e6, 20, 2048, 10, [("biastee", "true")])
    _t, iq = next(src)
    assert len(iq) == 2048
    db = sp.power_db(iq, 1024, 2, np.hanning(1024).astype(np.float32))
    assert (np.argmax(db) / 1024 - 0.5) * 1e6 == pytest.approx(100e3, abs=2e3)
    src.close()
    assert FakeSoapy.log[0] == ("open", "driver=rtlsdr,serial=1")
    assert ("setting", "biastee", "true") in FakeSoapy.log and ("gain", 20) in FakeSoapy.log
    assert FakeSoapy.log[-1] == ("deactivate",)


@pytest.mark.parametrize("actual", [None, np.nan, 2e6])
def test_unconfirmed_rate_never_produces_a_density(monkeypatch, actual):
    import types

    from sdrdsp import autotune

    class WrongRate(FakeSoapy):
        def getSampleRate(self, d, c):
            return actual

    mod = types.SimpleNamespace(Device=WrongRate, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    with pytest.raises(sp.SpectrumError, match=r"sample rate|driver reported"):
        next(sp.radio("rtlsdr", 100e6, 1e6, None, 1024, 10))
    with pytest.raises(sp.SpectrumError, match=r"sample rate|driver reported"):
        autotune.SoapyCapture("rtlsdr", 100e6, 1e6, {})


def test_cli_refuses_rates_the_radio_would_silently_ignore():
    # libairspy keeps its old rate when asked for 2.4 MS/s: the axis would be 4x off.
    p = run("--source", "airspy", "--freq", "100M", "--rate", "2.4M")
    assert p.returncode != 0 and "2.5 or 10 MS/s" in p.stderr
    p = run("--source", "rtlsdr", "--freq", "100M", "--rate", "8M")
    assert p.returncode != 0 and "0.900001-3.2" in p.stderr


def test_cli_converters_widen_the_range():
    # 144 MHz on a bladeRF needs the XB-200; 7 MHz on an Airspy the SpyVerter.
    p = run("--source", "bladerf", "--freq", "144M")
    assert p.returncode != 0 and "outside" in p.stderr
    for argv in (
        ("--source", "bladerf", "--freq", "144M", "--setting", "xb200=auto"),
        ("--source", "airspy", "--freq", "7.1M", "--upconverter", "120M"),
        ("--source", "rtlsdr", "--freq", "7.1M", "--setting", "direct_samp=2"),
    ):
        p = run(*argv, "--frames", "1")
        assert "outside" not in p.stderr, argv  # past the check: fails later without Soapy


def test_radio_busy_or_missing_is_a_message_not_a_traceback(monkeypatch):
    import types

    def refuse(args):
        raise RuntimeError("SoapySDR::Device::make() no match")

    mod = types.SimpleNamespace(Device=refuse, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    with pytest.raises(sp.SpectrumError, match="held by"):
        next(sp.radio("hackrf", 100e6, 8e6, None, 1024, 10))


def test_radio_applies_ppm(monkeypatch):
    import types

    class Corr(FakeSoapy):
        def hasFrequencyCorrection(self, d, c):
            return True

        def setFrequencyCorrection(self, d, c, ppm):
            self.log.append(("ppm", ppm))

    mod = types.SimpleNamespace(Device=Corr, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    FakeSoapy.log = []
    src = sp.radio("rtlsdr", 144.8e6, 2.4e6, 20, 1024, 10, [], 1.5)
    next(src)
    src.close()
    assert ("ppm", 1.5) in FakeSoapy.log


def test_rate_problem_per_driver():
    from sdrdsp.devices import rate_problem, rx_ranges

    assert rate_problem("airspy", 2.5e6) == "" and rate_problem("airspy", 10e6) == ""
    assert rate_problem("airspy", 2.4e6) and rate_problem("airspy", 2.048e6)
    assert rate_problem("rtlsdr", 2.4e6) == "" and rate_problem("rtlsdr", 250e3) == ""
    assert rate_problem("rtlsdr", 500e3) and rate_problem("rtlsdr", 3.2e6 + 1)
    assert rate_problem("hackrf", 20e6) == "" and rate_problem("hackrf", 40e6)
    assert rate_problem("bladerf", 40e6) == ""
    assert rx_ranges("bladerf", {"xb200": "auto"}) == [(60e3, 3800e6)]
    assert (0.5e6, 28.8e6) in rx_ranges("rtlsdr", {"direct_samp": "2"})


def test_airspy_mini_rate_on_an_r2_is_refused(monkeypatch):
    import types

    class R2(FakeSoapy):
        def listSampleRates(self, d, c):
            return [10e6, 2.5e6]

    mod = types.SimpleNamespace(Device=R2, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    with pytest.raises(sp.SpectrumError, match=r"2\.5 or 10 MS/s, not 3"):
        next(sp.radio("airspy", 100e6, 3e6, None, 1024, 10))


@pytest.mark.parametrize("rates,expected", [([10e6, 2.5e6], 2.5e6), ([6e6, 3e6], 3e6)])
def test_spectrum_auto_selects_native_airspy_rate(monkeypatch, rates, expected):
    import types

    from sdrdsp.__main__ import build_parser

    class Airspy(FakeSoapy):
        def listSampleRates(self, d, c):
            return rates

    mod = types.SimpleNamespace(Device=Airspy, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    args = build_parser().parse_args(["spectrum", "--source", "airspy:serial=42", "--freq", "100M"])
    source, header, _loss = sp.open_stream(args)
    assert header["sample_rate"] == expected
    assert len(next(source)[1]) == args.bins * args.average
    source.close()


def test_missing_airspy_rates_fail_before_settings(monkeypatch):
    import types

    mod = types.SimpleNamespace(Device=FakeSoapy, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    FakeSoapy.log = []
    with pytest.raises(sp.SpectrumError, match="did not advertise"):
        next(sp.radio("airspy", 100e6, 2.5e6, None, 1024, 10, [("biastee", "true")]))
    assert FakeSoapy.log == [("open", "driver=airspy")]


# -- the rows of a signal meter (--near) ------------------------------------------


def _noise(rng, n, power=1e-8):
    return np.sqrt(power / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))


def test_near_measures_all_samples_and_finds_a_short_pulse():
    rate, bins = 2.4e6, 2048
    frames = sp.Near.frames(rate, 10, bins)
    assert frames == 117 and sp.Near.frames(20e6, 10, bins) == int(sp.NEAR_RATE / 10) // bins
    near = sp.Near(145.75e6, rate, bins, 145.5e6, 100e3)
    n = frames * bins
    rng = np.random.default_rng(3)
    k = np.arange(n)
    tone = 0.1 * np.exp(2j * np.pi * (-250e3 / rate) * k)
    steady = near.row((tone + _noise(rng, n)).astype(np.complex64))
    freqs = steady["near"]["hz"] + steady["near"]["step"] * np.arange(len(steady["near"]["mean"]))
    top = int(np.argmax(steady["near"]["mean"]))
    assert freqs[0] == pytest.approx(145.45e6, abs=1200)
    assert freqs[-1] == pytest.approx(145.55e6, abs=1200)
    assert freqs[top] == pytest.approx(145.5e6, abs=600)
    # -20 dBFS, less what a Hann window loses between two bins (at most 1.4 dB).
    assert -21.5 < steady["near"]["mean"][top] / 100 <= -19.9
    assert steady["near"]["peak"][top] == pytest.approx(steady["near"]["mean"][top], abs=5)
    assert steady["full_scale"] == 0
    # The noise is that of one bin: its density times the window's bandwidth.
    per_bin = 10 * np.log10(1e-8 / bins * 1.5)
    assert steady["noise"] == pytest.approx(per_bin, abs=0.3)
    assert steady["noise"] < steady["noise_peak"] < steady["noise"] + 4
    # 10 ms of the tone in 100 ms: a tenth of the power, but the peak has it all.
    where = (k > 0.043 * rate) & (k < 0.053 * rate)
    pulse = near.row((tone * where + _noise(rng, n)).astype(np.complex64))
    assert pulse["near"]["mean"][top] == pytest.approx(steady["near"]["mean"][top] - 1000, abs=60)
    assert pulse["near"]["peak"][top] > steady["near"]["mean"][top] - 300
    # Overdriven: the converter's ends show up in the samples.
    loud = 20 * tone
    loud = np.clip(loud.real, -0.99, 0.99) + 1j * np.clip(loud.imag, -0.99, 0.99)
    assert near.row(loud.astype(np.complex64))["full_scale"] > 0.5


def test_near_refuses_what_it_cannot_measure():
    for freq, span, why in (
        (146.9e6, 200e3, "beyond"),
        (145.5e6, 1e3, "below"),
        (145.75e6, 2.2e6, "too little"),
    ):
        with pytest.raises(sp.SpectrumError, match=why):
            sp.Near(145.75e6, 2.4e6, 2048, freq, span)
    for text in ("145.5M", "145.5M:", "x:100k", "145.5M:-5", "nan:1k"):
        with pytest.raises(sp.SpectrumError, match="near"):
            sp.parse_near(text)
    assert sp.parse_near("145.5M:100k") == (145.5e6, 100e3)


def test_near_rows_on_the_command_line(tmp_path):
    done = run("--simulate", "--freq", "145.75M", "--near", "145.5M:100k", "--bins", "2048",
               "--frames", "3")  # fmt: skip
    msgs = [json.loads(x) for x in done.stdout.splitlines()]
    assert [m["type"] for m in msgs] == ["start", "row", "row", "row", "end"], done.stderr
    row = msgs[1]
    assert "data" not in row and len(row["near"]["mean"]) == len(row["near"]["peak"]) == 86
    # The middle of the samples: a made-up row starts at its time.
    assert row["at"] - row["t"] == pytest.approx(msgs[0]["average"] * 2048 / 2.4e6 / 2, abs=1e-3)
    assert len(done.stdout.splitlines()[1]) < 1600  # half of a picture's row
    bad = run("--simulate", "--freq", "145.75M", "--near", "150M:100k")
    assert bad.returncode and "beyond" in bad.stderr


def test_near_reads_every_sample_of_a_radio(monkeypatch, capsys):
    import types

    mod = types.SimpleNamespace(Device=FakeSoapy, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    FakeSoapy.log = []
    args = types.SimpleNamespace(
        simulate=False, source="rtlsdr", freq="144.8M", rate="1M", gain=20, setting=[],
        upconverter=None, ppm=0.0, bins=1024, fps=10.0, average=4, loop=False, frames=2,
        near="144.9M:50k",
    )  # fmt: skip
    sp.cmd_spectrum(args)
    head, row, *_ = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert head["average"] == 97  # of the 100 000 samples of a row all but the last few
    top = int(np.argmax(row["near"]["mean"]))
    assert row["near"]["hz"] + top * row["near"]["step"] == pytest.approx(144.9e6, abs=1000)
    # Read before its time was taken: the middle is half a row earlier.
    assert row["at"] - row["t"] == pytest.approx(-0.05, abs=0.002)
    assert row["overflows"] == 0


def test_a_growing_recording_shows_its_newest_samples(tmp_path):
    rate, n = 1e6, 4096
    base = write_tone(tmp_path, "ci16_le", rate=rate, seconds=0.05)
    data, _ = sigmf_io.paths(base)
    whole = data.read_bytes()
    data.write_bytes(whole[: 4 * 1000])  # not a row's worth yet
    now = [0.0]

    def sleep(s):
        now[0] += s
        if now[0] < 1:
            size = data.stat().st_size
            with open(data, "ab") as f:
                f.write(
                    whole[size : size + 4 * 5000 + 2]
                )  # half a sample too: a block ends anywhere

    got = list(sp.growing(base, n, clock=lambda: now[0], sleep=sleep))
    assert len(got) > 5 and all(len(iq) == n for _, iq in got)
    times = [t for t, _ in got]
    assert times == sorted(times) and len(set(times)) == len(times)
    assert times[-1] == pytest.approx((len(whole) // 4 - n) / rate)
    assert 5 < now[0] < 8  # it ended some seconds after the last samples
    spectrum = np.abs(np.fft.fft(got[-1][1]))
    assert np.argmax(spectrum) / n * rate == pytest.approx(200e3, abs=rate / n)


def test_the_command_reads_a_growing_recording(tmp_path):
    base = write_tone(tmp_path, "ci8", rate=1e6, seconds=0.3)
    argv = [
        sys.executable,
        "-m",
        "sdrdsp",
        "spectrum",
        "--source",
        f"growing:{base}",
        "--frames",
        "1",
    ]
    argv += ["--bins", "1024", "--near", "145M:100k"]
    out = subprocess.run(argv, cwd=ROOT, capture_output=True, text=True, timeout=60, check=True)
    head, row, end = map(json.loads, out.stdout.splitlines())
    assert head["source"] == "growing" and end["reason"] == "frames"
    top = int(np.argmax(row["near"]["mean"]))
    assert row["near"]["hz"] + top * row["near"]["step"] == pytest.approx(145e6, abs=1e3)

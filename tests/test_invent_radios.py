"""Every invention on the Airspy R2 and the HackRF One: which can run live,
why the others cannot, and the live paths at those radios' sample rates.

The radio paths are exercised with synthetic recordings at the rates the
radios really run at (Airspy R2 2.5 MS/s as 16-bit, HackRF 2 MS/s as 8-bit)
through the same code a radio goes through: the channelizer and block
collector (`live.iq_blocks`), the decoder pipes (`sdrdsp rx | direwolf`,
`sdrdsp iq | rtl_433`) and the power sweep (a fake SoapySDR device).
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from conftest import sensor_iq

from sdrdsp import sigmf_io
from sdrdsp.inventions import aprs, feeds, guide, live, pmr446, registry, spectrum_watch, wspr

ROOT = Path(__file__).resolve().parents[1]
REG = registry()
RADIOS = {"airspy": (2.5e6, "ci16_le"), "hackrf": (2e6, "ci8")}

# What Max's two radios can run live, with no converter fitted.
BOTH = {
    "meteors", "hydrogen", "presence", "navaids", "trunk-id", "sync-id", "tetra", "dmr",
    "radiosonde", "fm-stations", "known-senders",
    "doppler-pass", "aprs", "ism-census", "pmr446", "coax-light",
    "gps-tof", "echo-tof", "moon-echo", "faraday", "radio-check", "talk-o-meter", "band-music",
}  # fmt: skip
HACKRF_ONLY = {"clocks", "wspr", "spectrum-watch"}  # HF / 2.4 GHz
NEITHER = {
    "sid", "sferics",  # VLF: an upconverter is needed
    "passive-radar", "remote-id", "wifi-census", "inmarsat", "trunk-stats",
    "aircraft-weather", "crystal-tempco", "sidereal", "refraction",
    "sky-bingo", "gps-watch",  # reads the ADS-B decoder's aircraft.json
    "johnson-noise", "gain-linearity",  # a table of runs at several settings
    "fuzz",  # tests the box's own software, no radio
}  # fmt: skip


def test_the_feasibility_table_covers_every_invention():
    assert set(REG) == BOTH | HACKRF_ONLY | NEITHER
    for name in REG:
        a, h = live.radio_check(name, "airspy"), live.radio_check(name, "hackrf")
        assert (a is None) == (name in BOTH), (name, a)
        assert (h is None) == (name in BOTH | HACKRF_ONLY), (name, h)
        for why in (a, h):
            assert why is None or len(why) > 20, (name, why)  # a reason a person can act on


def test_converters_widen_what_runs():
    # A SpyVerter brings HF and VLF to the Airspy; the message says so.
    assert "SpyVerter" in live.radio_check("wspr", "airspy")
    assert live.radio_check("wspr", "airspy", upconverter=120e6) is None
    assert live.radio_check("sid", "airspy", upconverter=120e6) is None
    assert "upconverter" in live.radio_check("sid", "hackrf")
    # The Airspy measures the reference at a harmonic it reaches.
    assert live.radio_check("clocks", "airspy", freq=30e6) is None
    # A sweep the radio reaches only in part runs over that part.
    assert live.radio_check("coax-light", "airspy") is None
    assert live.radio_check("spectrum-watch", "airspy", span=(863e6, 870e6)) is None


def test_rates_are_ones_the_radio_supports():
    assert live.pick_rate("airspy", 2.4e6) == 2.5e6  # the R2 does 2.5 or 10 MS/s, not 2.4
    assert live.pick_rate("airspy", 0) == 2.5e6
    assert live.pick_rate("hackrf", 2.4e6) == 4e6
    assert live.pick_rate("airspy", 50e6) == 10e6


def test_every_iq_invention_has_a_default_frequency():
    for name, lv in live.LIVE.items():
        if lv.kind == "iq":
            assert lv.freq, name
        if lv.kind == "lines" and lv.feed:
            assert lv.span if lv.feed == "sweep" else lv.freq, name


def test_guide_lists_the_radios_and_a_runnable_example():
    g = guide.guide("aprs", REG["aprs"])
    assert g["radios"]["airspy"] is None and g["radios"]["hackrf"] is None
    assert any(e.endswith("invent live aprs airspy -v") for e in g["examples"])
    assert any("invent live wspr hackrf" in e for e in guide.examples("wspr"))
    text = guide.describe("spectrum-watch", REG["spectrum-watch"])
    assert "airspy   no:" in text and "hackrf   yes" in text


def _args(**kw):
    base = dict(
        action="live", name="aprs", input=None, freq=None, rate=None, seconds=None, blocks=0,
        every=30.0, updates=0, gain=None, setting=None, upconverter=None, ppm=0.0,
        realtime=False, sdrbox="http://127.0.0.1:9", leased=True, set=None, verbose=False,
        span=None, json=False,
    )  # fmt: skip
    base.update(kw)
    return SimpleNamespace(**base)


def test_cli_refuses_with_the_reason(capsys):
    from sdrdsp.inventions.cli import cmd_invent

    assert cmd_invent(_args(name="wifi-census", input="hackrf")) == 2
    assert "monitor mode" in capsys.readouterr().err
    assert cmd_invent(_args(name="wspr", input="airspy")) == 2
    assert "SpyVerter" in capsys.readouterr().err


# -- APRS from sdrbox's feed (JSON) and from Dire Wolf (TNC2) ------------------


def test_aprs_reads_sdrbox_feed_json(tmp_path):
    frame = {"src": "N0CALL-9", "dst": "APRS", "path": ["WIDE2-1"], "info": "!4630.00N/00700.00E>"}
    p = tmp_path / "w.txt"
    p.write_text(json.dumps(frame) + "\n[0.4] N0CALL-7>APRS:!4631.00N/00701.00E>\n")
    res = aprs.run(str(p), {})
    assert res["stations"] == 2, res
    assert aprs.tnc2(json.dumps(frame)) == "N0CALL-9>APRS,WIDE2-1:!4630.00N/00700.00E>"


# -- the power sweep -------------------------------------------------------------


class FakeSoapy:
    """Just enough of SoapySDR: a radio that sees carriers at fixed RF frequencies."""

    SOAPY_SDR_RX = 0
    SOAPY_SDR_CF32 = "CF32"

    def __init__(self, carriers, seed=1):
        self.carriers = carriers  # [(Hz, dBFS)]
        self.rng = np.random.default_rng(seed)
        fake = self

        class Device:
            def __init__(self, args):
                self.args, self.rate, self.freq, self.t = args, 2e6, 100e6, 0

            def writeSetting(self, k, v): ...
            def setSampleRate(self, d, c, r):
                self.rate = r

            def hasGainMode(self, d, c):
                return True

            def setGainMode(self, d, c, on): ...
            def setGain(self, d, c, *gain): ...
            def listGains(self, d, c):
                return ["LNA", "MIX", "VGA"]

            def hasFrequencyCorrection(self, d, c):
                return False

            def setFrequency(self, d, c, f):
                self.freq = f

            def setupStream(self, d, fmt):
                return "s"

            def getStreamMTU(self, s):
                return 65536

            def activateStream(self, s): ...
            def deactivateStream(self, s): ...
            def closeStream(self, s): ...

            def readStream(self, s, bufs, n, timeoutUs=0):
                t = (self.t + np.arange(n)) / self.rate
                self.t += n
                x = fake.rng.normal(0, 1e-3, n) + 1j * fake.rng.normal(0, 1e-3, n)
                for f, db in fake.carriers:
                    if abs(f - self.freq) < self.rate / 2:
                        x = x + 10 ** (db / 20) * np.exp(2j * np.pi * (f - self.freq) * t)
                bufs[0][:n] = x
                return SimpleNamespace(ret=n)  # fmt: skip

        self.Device = Device  # fmt: skip


@pytest.mark.parametrize("driver", ["airspy", "hackrf"])
def test_pmr446_sweep_on_each_radio_finds_the_busy_channel(driver):
    ch3 = pmr446.channel_freq(3)
    soapy = FakeSoapy([(ch3, -30)])
    spec = SimpleNamespace(kind=driver, args="", soapy_args=lambda: f"driver={driver}")
    lo, hi, bin_hz = live.LIVE["pmr446"].span
    rows = list(feeds.soapy_sweep_lines(spec, lo, hi, bin_hz, {}, soapy=soapy, passes=40))
    assert rows and all(len(r.split(",")) > 7 for r in rows)
    freqs, grid = spectrum_watch.parse("\n".join(rows))
    assert freqs.min() <= lo + bin_hz and freqs.max() >= hi - bin_hz
    res = pmr446.census(freqs, grid)
    busy = [c["channel"] for c in res["channels"] if c["occupancy"] > 0.5]
    assert busy == [3], res["channels"]


def test_a_sweep_keeps_the_correction_of_an_rtl_sdr():
    """Its driver sets the correction back to 0 at every `setFrequency`."""
    soapy, seen, ppm = FakeSoapy([(446e6, -30)]), [], [0.0]

    class Device(soapy.Device):
        def hasFrequencyCorrection(self, d, c):
            return True

        def setFrequency(self, d, c, f):
            super().setFrequency(d, c, f)
            ppm[0] = 0.0

        def setFrequencyCorrection(self, d, c, value):
            ppm[0] = value

        def readStream(self, *a, **k):
            seen.append(ppm[0])
            return super().readStream(*a, **k)

    soapy.Device = Device
    spec = SimpleNamespace(kind="rtlsdr", args="", soapy_args=lambda: "driver=rtlsdr")
    assert list(
        feeds.soapy_sweep_lines(spec, 440e6, 450e6, 50e3, {"ppm": 67}, soapy=soapy, passes=1)
    )
    assert seen and set(seen) == {67.0}


def test_wide_sweep_on_the_airspy_steps_across_the_band():
    soapy = FakeSoapy([(30e6, -30), (480e6, -30)])
    spec = SimpleNamespace(kind="airspy", args="", soapy_args=lambda: "driver=airspy")
    rows = list(feeds.soapy_sweep_lines(spec, 24e6, 500e6, 100e3, {}, soapy=soapy, passes=2))
    freqs, grid = spectrum_watch.parse("\n".join(rows))
    assert len(grid) == 2 and freqs.min() < 25e6 and freqs.max() > 499e6
    peak = freqs[np.nanargmax(grid[0])]
    assert abs(peak - 30e6) < 200e3 or abs(peak - 480e6) < 200e3


def test_hackrf_sweep_command_for_wide_spans():
    spec = SimpleNamespace(kind="hackrf", args="serial=abc")
    if not shutil.which("hackrf_sweep"):
        with pytest.raises(feeds.FeedError, match="hackrf_sweep is not installed"):
            feeds.hackrf_sweep_command(spec, 2400e6, 2500e6, 500e3, {"gain": 40})
        return
    cmd = feeds.hackrf_sweep_command(spec, 2400e6, 2500e6, 500e3, {"gain": 40})
    assert cmd[:5] == ["hackrf_sweep", "-f", "2400:2500", "-w", "500000"]
    assert cmd[cmd.index("-d") + 1] == "abc"


def _wide_recording(path, baseband, bb_rate, rf, rate, centre, datatype):
    """A narrow baseband signal placed at `rf` in a recording at a radio's rate."""
    n = int(len(baseband) * rate / bb_rate)
    t = np.arange(n) / rate
    tb = np.arange(len(baseband)) / bb_rate
    x = np.interp(t, tb, baseband.real) + 1j * np.interp(t, tb, baseband.imag)
    x = (x * np.exp(2j * np.pi * (rf - centre) * t)).astype(np.complex64)
    x += (np.random.default_rng(3).normal(0, 0.003, (n, 2)) @ [1, 1j]).astype(np.complex64)
    return sigmf_io.write_samples(path, x * 0.5, rate, centre, datatype=datatype)


@pytest.mark.parametrize("driver", list(RADIOS))
def test_pmr446_from_a_recording_at_the_radio_rate(tmp_path, driver):
    rate, dtype = RADIOS[driver]
    ch5 = pmr446.channel_freq(5)
    centre = 446.1e6 + (0 if driver == "airspy" else 250e3)
    t = np.arange(int(rate * 4)) / rate
    x = 0.05 * np.exp(2j * np.pi * (ch5 + 300 - centre) * t)
    x += np.random.default_rng(3).normal(0, 0.003, (len(t), 2)) @ [1, 1j]
    meta = sigmf_io.write_samples(
        tmp_path / driver, x.astype(np.complex64), rate, centre, datatype=dtype
    )
    lo, hi, bin_hz = live.LIVE["pmr446"].span
    rows = list(feeds.file_sweep_lines(str(meta), lo, hi, bin_hz))
    freqs, grid = spectrum_watch.parse("\n".join(rows))
    busy = [c["channel"] for c in pmr446.census(freqs, grid)["channels"] if c["occupancy"] > 0.5]
    assert busy == [5]


# -- WSPR through wsprd --------------------------------------------------------------


def test_wspr_c2_puts_the_signal_where_wsprd_looks(tmp_path):
    dial, rate = 14.0956e6, 12000.0
    t = np.arange(int(rate * 120)) / rate
    f_sig = dial + 1500 + 40  # 40 Hz above the middle of the WSPR window
    iq = np.exp(2j * np.pi * (f_sig - dial) * t).astype(np.complex64)
    z = wspr.to_c2(iq, rate, dial, dial)
    assert len(z) == wspr.C2_SAMPLES
    spec = np.abs(np.fft.fftshift(np.fft.fft(z)))
    f = np.fft.fftshift(np.fft.fftfreq(len(z), 1 / wspr.C2_RATE))
    assert abs(f[np.argmax(spec)] - 40) < 1
    p = wspr.write_c2(tmp_path / "261216_0400.c2", z, dial)
    raw = p.read_bytes()
    assert len(raw) == 14 + 4 + 8 + 8 * wspr.C2_SAMPLES
    assert np.frombuffer(raw[14:18], "<i4")[0] == 2
    assert abs(np.frombuffer(raw[18:26], "<f8")[0] - 14.0956) < 1e-9
    q = np.frombuffer(raw[26:], "<f4")
    assert np.allclose(q[1::2][:100], -z.imag[:100], atol=1e-6)  # wsprd negates Q back


@pytest.mark.skipif(sys.platform == "win32", reason="the stand-in wsprd is a #! shell script")
def test_wspr_live_block_runs_wsprd_and_reads_its_spots(tmp_path):
    fake = tmp_path / "wsprd"
    fake.write_text(
        "#!/bin/sh\n"
        'dir="$2"; case "$3" in *261216_0400.c2) ;; *) exit 3;; esac\n'
        'echo "261216 0400 -21  0.31  14.0970620  N0CALL AA00 30  0  0.20  1  1  0  0  12  1  -1"'
        ' > "$dir/ALL_WSPR.TXT"\n'
    )
    fake.chmod(0o755)
    x = np.zeros(12000 * 120, np.complex64)
    meta = sigmf_io.write_samples(tmp_path / "w", x, 12000.0, 14.0956e6)
    spots = wspr.decode_iq(str(meta), {"t0": 1797393600.0}, wsprd=str(fake))
    assert [s["tx_call"] for s in spots] == ["N0CALL"]


# -- through GNU Radio: the radio path with a recording in place of the radio -----


@pytest.mark.parametrize("driver", list(RADIOS))
def test_meteors_through_the_live_channelizer_at_the_radio_rate(tmp_path, driver):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp.devices import parse_spec
    from sdrdsp.inventions import meteors
    from sdrdsp.sources import open_source

    rate, dtype = RADIOS[driver]
    # Four GRAVES pings near 1 kHz in 6 s of noise, at the analysis rate.
    r = np.random.default_rng(2)
    t = np.arange(6 * 8000) / 8000
    bb = r.normal(0, 1, (len(t), 2)) @ [1, 1j]
    truth = [0.8, 1.9, 3.9, 5.0]
    for t0 in truth:
        env = np.exp(-np.clip(t - t0, 0, None) / 0.15) * (t >= t0)
        bb = bb + 16 * env * np.exp(2j * np.pi * 1000 * t)
    bb = (bb / 40).astype(np.complex64)
    lv = live.LIVE["meteors"]
    # The radio is tuned 250 kHz off on a zero-IF radio, on the line on the Airspy.
    centre = lv.freq + (0 if driver == "airspy" else live.DC_OFFSET_HZ)
    meta = _wide_recording(tmp_path / driver, bb, 8000, lv.freq, rate, centre, dtype)
    src = open_source(parse_spec(f"file:{meta}"))
    blocks = live.iq_blocks(src, lv.freq, lv.rate, 3.0, drop=False)
    out = []
    n = live.run_iq("meteors", meteors, blocks, {}, emit=out.append)
    assert n == 2 and all(o["rate"] == 8000 and o["freq"] == lv.freq for o in out)
    found = sum(o["result"]["count"] for o in out)
    assert abs(found - len(truth)) <= 1, (found, truth)


def test_wideband_blocks_keep_at_most_max_samples(tmp_path):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp.devices import parse_spec
    from sdrdsp.sources import open_source

    x = (np.random.default_rng(1).normal(0, 0.1, (5_000_000, 2)) @ [1, 1j]).astype(np.complex64)
    meta = sigmf_io.write_samples(tmp_path / "h", x, 2.5e6, 1420.0e6, datatype="ci16_le")
    src = open_source(parse_spec(f"file:{meta}"))
    got = list(live.iq_blocks(src, 1420.4e6, None, 1.0, max_samples=500_000, drop=False))
    assert len(got) == 2
    assert all(len(b) == 500_000 and r == 2.5e6 and c == 1420.0e6 for b, r, c in got)


def _live_cli(*argv, timeout=300):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    return subprocess.run(
        [sys.executable, "-m", "sdrdsp", "invent", "live", *argv, "--sdrbox", "http://127.0.0.1:9"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


@pytest.mark.parametrize("driver", list(RADIOS))
def test_aprs_live_through_direwolf_at_the_radio_rate(tmp_path, driver):
    """`sdrdsp invent live aprs file:<rec>`: the same sdrdsp rx | direwolf pipe a
    radio feeds, on 8 APRS frames recorded at the radio's own rate."""
    pytest.importorskip("gnuradio.gr")
    if not shutil.which("direwolf"):
        pytest.skip("direwolf not installed")
    if sys.platform == "win32":
        pytest.skip("Dire Wolf on Windows needs a sound card; CI runners have none")
    from sdrdsp.testsignal import write_test_recording

    rate, dtype = RADIOS[driver]
    offset = 0 if driver == "airspy" else -250e3
    meta = write_test_recording(
        tmp_path / driver, "nbfm", rate=rate, center=144.8e6 - offset, offset=offset,
        snr_db=25, aprs=8, datatype=dtype,
    )  # fmt: skip
    p = _live_cli("aprs", f"file:{meta}", "--every", "3600")
    assert p.returncode == 0, p.stderr[-2000:]
    res = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    assert res and sum(res[-1]["result"]["packets"].values()) == 8, (
        p.stdout[-1500:] + p.stderr[-1500:]
    )


@pytest.mark.parametrize("driver", list(RADIOS))
def test_ism_census_live_reads_a_weak_sensor(tmp_path, driver):
    """The slice sdrdsp cuts out and rtl_433 behind it, on a sensor at 3 % of
    full scale and 20 dB above the noise in the slice: rtl_433's fixed level
    starts at 6 %, so this one shows only when it follows the noise."""
    pytest.importorskip("gnuradio.gr")
    if not shutil.which("rtl_433"):
        pytest.skip("rtl_433 not installed")
    rate, dtype = RADIOS[driver]
    noise = 0.03 / 10 ** (20 / 20) / np.sqrt(2) * np.sqrt(rate / 250e3)
    x = sensor_iq(rate, 0.03, noise)
    meta = sigmf_io.write_samples(tmp_path / driver, x, rate, 433.92e6, datatype=dtype)
    p = _live_cli("ism-census", f"file:{meta}", "--every", "3600")
    assert p.returncode == 0, p.stderr[-2000:]
    assert "Nexus" in p.stdout, p.stdout[-1500:] + p.stderr[-1500:]


@pytest.mark.parametrize("windows", [True, False])
def test_a_sensor_feed_names_its_samples_on_windows(tmp_path, monkeypatch, windows):
    """rtl_433 for Windows reads standard input as text: a named pipe there."""
    monkeypatch.setattr(feeds, "WINDOWS", windows)
    monkeypatch.setattr(feeds, "need", lambda tool: None)
    line = feeds.pipe_command("rtl_433", "hackrf", "hackrf", 433.92e6, {}, tmp_path, "python")
    reader = line.rsplit(" | ", 1)[1]
    if windows:
        assert reader.startswith("python -m sdrdsp.winpipe rtl_433 -r cs16:@samples@ ")
    else:
        assert reader.startswith("rtl_433 -r cs16:- ")


def test_aprs_audio_is_as_loud_for_direwolf_as_from_the_dashboard(tmp_path, monkeypatch):
    commands = pytest.importorskip("sdrbox.commands")
    monkeypatch.setattr(feeds, "need", lambda tool: None)
    cmd = feeds.pipe_command("direwolf", "hackrf", "hackrf", 144.8e6, {}, tmp_path)
    assert f" nbfm {' '.join(commands.DIREWOLF_VOLUME)} --out " in cmd


def test_feed_pipes_are_receive_only_sdrdsp_commands(tmp_path, monkeypatch):
    monkeypatch.setattr(feeds, "WINDOWS", False)
    for feed, sub in (("direwolf", " rx "), ("rtl_433", " iq ")):
        if not shutil.which(feed):
            continue
        cmd = feeds.pipe_command(feed, "hackrf", "hackrf", 144.8e6, {"gain": 20}, tmp_path)
        assert sub in cmd and "--center 145050000" in cmd and "--rate 2000000" in cmd
        assert "tx" not in cmd.split()
        cmd = feeds.pipe_command(feed, "airspy", "airspy", 144.8e6, {}, tmp_path)
        assert "--center" not in cmd and "--rate 2500000" in cmd

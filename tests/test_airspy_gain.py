"""An Airspy's gain is a step of libairspy's linearity preset, in every sdrdsp tool.

SoapyAirspy spreads one overall number over LNA, mixer and VGA in that order,
so 15 becomes LNA 15, mixer 0, VGA 0. With the VGA at 0 (-12 dB) an Airspy R2
heard only noise on a DAB+ channel it received well with the VGA up.
"""

import sys
import types

import pytest

from sdrdsp import gainenv
from sdrdsp import spectrum as sp


@pytest.fixture(autouse=True)
def no_tuned_gain(monkeypatch):
    monkeypatch.delenv(gainenv.ENV, raising=False)


class Calls:
    def __init__(self):
        self.total, self.named = [], {}

    def set_named(self, name, value):
        self.named[name] = value


def set_overall(kind, gain, **kw):
    c = Calls()
    gainenv.set_overall(kind, gain, c.total.append, c.set_named, **kw)
    return c.total, c.named


def test_a_step_sets_all_three_airspy_stages():
    assert set_overall("airspy", 15) == ([], {"LNA": 9, "MIX": 6, "VGA": 11})
    assert set_overall("airspy", 0) == ([], {"LNA": 0, "MIX": 0, "VGA": 4})
    assert set_overall("airspy", 21) == ([], {"LNA": 14, "MIX": 12, "VGA": 13})


def test_more_than_the_preset_has_stays_a_sum_of_stages():
    assert set_overall("airspy", 45) == ([45.0], {})


@pytest.mark.parametrize("kind", ["rtlsdr", "hackrf", "bladerf"])
def test_other_radios_take_the_number_in_db(kind):
    assert set_overall(kind, 15) == ([15.0], {})


def test_tuned_stages_win_over_the_number(monkeypatch):
    monkeypatch.setenv(gainenv.ENV, "LNA=3,MIX=2,VGA=1")
    assert set_overall("airspy", 15) == ([], {"LNA": 3, "MIX": 2, "VGA": 1})


def test_steps_match_libairspy_as_sdrbox_has_it():
    gainmodel = pytest.importorskip("sdrbox.gainmodel")
    for step in range(22):
        assert gainenv.airspy_stages(step) == gainmodel.airspy_stages("linearity", step)


class FakeAirspy:
    """What the spectrum and the feeds call on a SoapySDR device."""

    def __init__(self, args):
        FakeAirspy.stages = {}
        self.rate = 2.5e6

    def __getattr__(self, name):  # settings, tuning, streams: not what is tested
        return lambda *a, **k: None

    def listSampleRates(self, d, c):
        return [2.5e6, 10e6]

    def setSampleRate(self, d, c, r):
        self.rate = r

    def getSampleRate(self, d, c):
        return self.rate

    def listGains(self, d, c):
        return ["LNA", "MIX", "VGA"]

    def setGain(self, d, c, name, value=None):
        if value is None:
            left = name
            for stage in ("LNA", "MIX", "VGA"):  # SoapySDR's own way to spread a number
                FakeAirspy.stages[stage] = min(left, 15)
                left -= FakeAirspy.stages[stage]
        else:
            FakeAirspy.stages[name] = value

    def getStreamMTU(self, s):
        return 4096

    def readStream(self, s, bufs, n, timeoutUs=0):
        bufs[0][:n] = 0
        return types.SimpleNamespace(ret=min(n, len(bufs[0])))


@pytest.fixture
def airspy(monkeypatch):
    mod = types.SimpleNamespace(Device=FakeAirspy, SOAPY_SDR_RX=0, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", mod)
    return FakeAirspy


def test_the_spectrum_uses_the_step(airspy):
    src = sp.radio("airspy", 144.8e6, 2.5e6, 15, 2048, 10, [])
    next(src)
    src.close()
    assert airspy.stages == {"LNA": 9, "MIX": 6, "VGA": 11}


def test_the_spectrum_with_agc_still_sets_the_vga(airspy):
    # The AGC covers LNA and mixer. The VGA keeps what the last program left,
    # 0 after power-up.
    src = sp.radio("airspy", 144.8e6, 2.5e6, None, 2048, 10, [])
    next(src)
    src.close()
    assert airspy.stages == {"VGA": 11}


def test_gadgets_use_the_step(airspy):
    from sdrdsp.gadgets import common

    blocks = common.radio_blocks("airspy", 144.8e6, 2.5e6, 15, 1024, {})
    next(blocks)
    blocks.close()
    assert airspy.stages == {"LNA": 9, "MIX": 6, "VGA": 11}


@pytest.mark.parametrize(
    ("tuned", "want"),
    [("", {"LNA": 9, "MIX": 6, "VGA": 11}), ("LNA=3,MIX=2,VGA=1", {"LNA": 3, "MIX": 2, "VGA": 1})],
)
def test_sweeping_experiments_use_the_step_or_the_tuned_stages(airspy, monkeypatch, tuned, want):
    from sdrdsp.devices import parse_spec
    from sdrdsp.inventions import feeds

    monkeypatch.setenv(gainenv.ENV, tuned)
    list(feeds.soapy_sweep_lines(parse_spec("airspy"), 100e6, 101e6, 10e3, {}, passes=1))
    assert airspy.stages == want


def test_autotune_walks_the_airspy_steps_not_the_lna_alone():
    from sdrdsp import autotune

    ladder = autotune.default_ladder("airspy")
    assert [c["elements"] for c in ladder] == [gainenv.airspy_stages(n) for n in range(22)]
    assert all("gain" not in c and "gain_db" not in c for c in ladder)  # steps, not dB
    assert ladder[15]["label"] == "linearity 15" and ladder[15]["total"] == 26


@pytest.mark.parametrize(
    ("agc", "tuned", "stages", "text"),
    [
        (False, "", {"LNA": 9, "MIX": 6, "VGA": 11}, "gain step 15 (LNA 9, MIX 6, VGA 11)"),
        # Stages from sdrbox's tuner: the log does not name a step that is not in use.
        (False, "LNA=14,MIX=11,VGA=11", {"LNA": 14, "MIX": 11, "VGA": 11},
         "MS/s, gain LNA 14, MIX 11, VGA 11"),
        (True, "", {"VGA": 11}, "gain AGC"),
    ],
)  # fmt: skip
def test_receivers_start_an_airspy_with_its_vga_up(monkeypatch, agc, tuned, stages, text):
    pytest.importorskip("gnuradio.gr")
    from gnuradio import soapy
    from sdrdsp import sources
    from sdrdsp.devices import parse_spec

    got = {}

    class Source:
        def __getattr__(self, name):
            return lambda *a, **k: None

        def has_gain_mode(self, channel):
            return True

        def set_gain(self, channel, name, value=None):
            got[name] = value

    monkeypatch.setenv(gainenv.ENV, tuned)
    monkeypatch.setattr(soapy, "source", lambda *a: Source())
    monkeypatch.setattr(sources, "widen", lambda *a: None)
    info = sources.open_source(parse_spec("airspy"), freq=144.8e6, agc=agc)
    assert got == stages
    assert info.description.endswith(text)


class FakeSoapy(FakeAirspy):
    """The SoapySDR module and one radio of it, for the measuring tools."""

    SOAPY_SDR_RX, SOAPY_SDR_CF32 = 1, "CF32"
    SOAPY_SDR_TIMEOUT, SOAPY_SDR_OVERFLOW = -1, -4

    def __init__(self, stages=("LNA", "MIX", "VGA")):
        self.rate, self.total, self.named, self.names = 2.5e6, [], {}, list(stages)

    def Device(self, args):
        return self

    def hasGainMode(self, d, c):
        return True

    def listGains(self, d, c):
        return self.names

    def setGain(self, d, c, *gain):
        if len(gain) == 1:
            self.total.append(gain[0])
        else:
            self.named[gain[0]] = gain[1]

    def getStreamMTU(self, stream):
        return 4096

    def readStream(self, stream, bufs, n, timeoutUs=0):
        n = min(n, 4096)
        bufs[0][:n] = 0.01
        return types.SimpleNamespace(ret=n)


STEP_15 = {"LNA": 9, "MIX": 6, "VGA": 11}


def test_bench_and_what_builds_on_it_take_a_step(monkeypatch):
    from sdrdsp import bench

    monkeypatch.setattr(bench, "WARMUP_S", 0.0)
    radio = FakeSoapy()
    stats, _ = bench.stream_soapy("driver=airspy", 145e6, 2.5e6, 15, {}, 0.01, soapy=radio)
    assert (radio.total, radio.named) == ([], STEP_15)
    assert stats.gain_stages == "LNA=9,MIX=6,VGA=11"  # stored with every result
    radio = FakeSoapy(["TUNER"])
    stats, _ = bench.stream_soapy("driver=rtlsdr", 145e6, 2.5e6, 30, {}, 0.01, soapy=radio)
    assert (radio.total, radio.named, stats.gain_stages) == ([30.0], {}, None)


def test_a_noise_map_names_the_stages_of_each_gain(monkeypatch, capsys):
    import json

    import numpy as np

    from sdrdsp import __main__ as cli
    from sdrdsp import bench, devices

    def stream(args, freq, rate, gain, settings, seconds, keep=0):
        stages = gainenv.text(gainenv.airspy_stages(gain))
        rng = np.random.default_rng(1)
        x = (rng.normal(0, 0.01, (keep, 2)) @ [1, 1j]).astype(np.complex64)
        return bench.StreamStats(rate_configured=rate, gain_stages=stages), x

    monkeypatch.setattr(bench, "stream_soapy", stream)
    monkeypatch.setattr(devices, "airspy_rate", lambda args: 2.5e6)
    monkeypatch.setattr(
        sys, "argv", ["sdrdsp", "noisemap", "airspy", "--bands", "144M:146M", "--gains", "0,15"]
    )
    assert not cli.main()
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["gain_stages"] for r in rows] == ["LNA=0,MIX=0,VGA=4", "LNA=9,MIX=6,VGA=11"]


@pytest.mark.parametrize("gain", [15, None])
def test_direction_finding_nodes_take_a_step(monkeypatch, gain):
    """Without a number an Airspy would keep what the last program left."""
    from sdrdsp import tdoa

    radio = FakeSoapy()
    tdoa.capture_all({"a": "driver=airspy"}, 145e6, 2.5e6, 0.001, gain, soapy=radio)
    assert (radio.total, radio.named) == ([], STEP_15)
    other = FakeSoapy(["TUNER"])
    tdoa.capture_all({"a": "driver=rtlsdr"}, 145e6, 2.4e6, 0.001, None, soapy=other)
    assert (other.total, other.named) == ([], {})


def test_the_dab_check_keeps_the_gain_that_worked_and_adds_steps():
    from sdrdsp import dabcal

    # 45 dB is every stage at its end, which received a weak ensemble best.
    top, *steps = dabcal.PROBE_GAINS["airspy"]
    assert top == 45.0
    assert [sum(gainenv.airspy_stages(s).values()) for s in steps] == [31, 15]

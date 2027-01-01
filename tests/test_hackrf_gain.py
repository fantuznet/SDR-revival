"""A HackRF's amplifier is off when its stages say so, whatever the overall gain is.

On a real HackRF One an overall gain of 56 with AMP=0 by name left the amplifier on. Its
amplifier was broken, so three satellite passes were recorded without any signal.
"""

import sys
from types import SimpleNamespace

import pytest

from sdrdsp import devices, gainenv


class Radio:
    """The amplifier follows the overall gain. A name alone is noted, no more."""

    def __init__(self, amp_on=False):
        self.amp_on, self.named = amp_on, {}

    def set_total(self, db):
        self.amp_on = db > 51

    def set_named(self, name, db):
        self.named[name] = db


def start(monkeypatch, gain, stages, amp_on=False):
    monkeypatch.setenv(gainenv.ENV, stages)
    radio = Radio(amp_on)
    gainenv.set_overall("hackrf", gain, radio.set_total, radio.set_named)
    return radio


@pytest.mark.parametrize("gain", [0, 30, 48, 52, 56, 90])
@pytest.mark.parametrize("left_on", [False, True])
def test_amp_0_switches_the_amplifier_off(monkeypatch, gain, left_on):
    radio = start(monkeypatch, gain, "LNA=40,VGA=30,AMP=0", left_on)
    assert not radio.amp_on
    assert radio.named == {"LNA": 40, "VGA": 30, "AMP": 0}


def test_amp_by_name_switches_it_on_at_a_low_gain_too(monkeypatch):
    assert start(monkeypatch, 20, "LNA=8,VGA=16,amp=14").amp_on


@pytest.mark.parametrize(
    ("gain", "lna", "vga"),
    [(-5, 0, 0), (7, 0, 6), (30, 24, 6), (48, 40, 8), (56, 40, 16), (68, 40, 28), (116, 40, 62)],
)
def test_a_number_fills_the_lna_then_the_vga_and_never_the_amplifier(monkeypatch, gain, lna, vga):
    """Issue 645: SoapyHackRF gave 48 dB as LNA 32, VGA 16, and its amplifier from 52 dB on."""
    radio = start(monkeypatch, gain, "", amp_on=True)
    assert radio.named == {"AMP": 0, "LNA": lna, "VGA": vga} and not radio.amp_on


def test_stages_by_name_win_over_the_shares_of_the_number(monkeypatch):
    radio = start(monkeypatch, 68, "vga=16")
    assert radio.named == {"AMP": 0, "LNA": 40, "VGA": 16}


def test_the_start_gain_is_lower_on_the_fm_band():
    assert devices.start_gain("hackrf", 433e6, 435e6) == 68
    assert devices.start_gain("hackrf", 96e6, 104e6) == 56
    assert devices.start_gain("hackrf", 104e6, 112e6) == 56  # it sees a part of the band
    assert devices.start_gain("hackrf", 108e6, 116e6) == 68
    assert devices.start_gain("rtlsdr", 96e6, 104e6) == 30


def test_sdrbox_has_the_same_numbers():
    gainmodel = pytest.importorskip("sdrbox.gainmodel")
    for gain in range(-2, 120):
        assert gainenv.hackrf_stages(gain) == gainmodel.hackrf_stages(gain)
    for mhz in range(60, 130):
        view = mhz * 1e6, (mhz + 2) * 1e6
        assert devices.start_gain("hackrf", *view) == gainmodel.hackrf_start(*view)


class Started(Exception):
    pass


@pytest.mark.parametrize(
    ("freq", "gain", "vga"), [(433.92e6, None, 28), (98e6, None, 16), (98e6, 68.0, 28)]
)
def test_the_live_view_starts_a_hackrf_at_the_default(monkeypatch, freq, gain, vga):
    """It has no automatic gain, so the driver's own LNA 16, VGA 16 was left."""
    from sdrdsp import spectrum

    monkeypatch.delenv(gainenv.ENV, raising=False)
    named = {}

    class Device:
        def __getattr__(self, name):
            return lambda *a: None

        def getSampleRate(self, *a):
            return 8e6

        def listGains(self, *a):
            return ["LNA", "AMP", "VGA"]

        def setGain(self, *a):
            if len(a) == 4:
                named[a[2]] = a[3]

        def setGainMode(self, *a):
            pytest.fail("a HackRF has no automatic gain")

        def setupStream(self, *a):
            raise Started

    soapy = SimpleNamespace(Device=lambda args: Device(), SOAPY_SDR_RX=1, SOAPY_SDR_CF32="CF32")
    monkeypatch.setitem(sys.modules, "SoapySDR", soapy)
    with pytest.raises(Started):
        list(spectrum.radio("hackrf", freq, 8e6, gain, 4096, 10.0))
    assert named == {"AMP": 0, "LNA": 40, "VGA": vga}

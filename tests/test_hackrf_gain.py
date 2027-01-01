"""A HackRF's amplifier is off when its stages say so, whatever the overall gain is.

On a real HackRF One an overall gain of 56 with AMP=0 by name left the amplifier on. Its
amplifier was broken, so three satellite passes were recorded without any signal.
"""

import pytest

from sdrdsp import gainenv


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


def test_without_an_amp_stage_the_number_counts(monkeypatch):
    assert start(monkeypatch, 56, "LNA=40").amp_on
    assert not start(monkeypatch, 48, "").amp_on

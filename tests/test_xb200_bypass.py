"""A bladeRF whose XB-200 was used by an earlier program must hear 300 MHz and up again."""

import pytest
from test_bench import FakeSoapy

from sdrdsp import bench
from sdrdsp.devices import XB200_PINS, bypass_unused_xb200, soapy_driver


class Radio:
    """The two SoapySDR calls the helper needs."""

    def __init__(self, pins=XB200_PINS, fail=False):
        self.pins, self.fail, self.log = pins, fail, []

    def readGPIODir(self, bank):
        assert bank == "EXPANSION"
        if self.fail:
            raise RuntimeError("no such bank")
        return self.pins

    def writeSetting(self, key, value):
        self.log.append((key, value))


class GnuRadioSource:
    """gr-soapy spells the same calls differently."""

    def __init__(self):
        self.log = []

    def read_gpio_dir(self, bank):
        return XB200_PINS

    def write_setting(self, key, value):
        self.log.append((key, value))


def test_board_left_in_use_is_bypassed():
    for radio in (Radio(), Radio(pins=XB200_PINS - (1 << 32)), GnuRadioSource()):
        assert bypass_unused_xb200(radio, "bladerf", 424.6e6, {})
        assert radio.log == [("xb200", "auto")]


@pytest.mark.parametrize("value", ["disabled", "bypass", ""])
def test_disabled_means_bypassed(value):
    radio = Radio()
    assert bypass_unused_xb200(radio, "bladerf", 300e6, {"xb200": value})


@pytest.mark.parametrize(
    ("radio", "kind", "tuned", "settings"),
    [
        (Radio(pins=0), "bladerf", 424.6e6, {}),  # not used since power-up, or no board
        (Radio(pins=0xFF), "bladerf", 424.6e6, {}),  # another expansion board
        (Radio(fail=True), "bladerf", 424.6e6, {}),
        (Radio(), "bladerf", 424.6e6, {"xb200": "auto"}),  # the caller chose already
        (Radio(), "bladerf", 145e6, {}),
        (Radio(), "hackrf", 424.6e6, {}),
        (object(), "bladerf", 424.6e6, {}),
    ],
)
def test_everything_else_is_left_alone(radio, kind, tuned, settings):
    assert not bypass_unused_xb200(radio, kind, tuned, settings)
    assert getattr(radio, "log", []) == []


def test_soapy_driver():
    assert soapy_driver("driver=bladerf,serial=e479") == "bladerf"
    assert soapy_driver("driver=remote,remote:driver=bladerf,remote=tcp://pi:55132") == "bladerf"
    assert soapy_driver("serial=1") == ""


def test_stream_bypasses_the_board_before_tuning(monkeypatch):
    monkeypatch.setattr(bench, "WARMUP_S", 0.0)
    fake = FakeSoapy([], rate=1_024_000)
    fake.readGPIODir = lambda bank: XB200_PINS
    bench.stream_soapy("driver=bladerf", 424.6e6, 1_024_000, 30.0, {}, 0.02, soapy=fake)
    names = [c[0] for c in fake.calls]
    assert ("setting", "xb200", "auto") in fake.calls
    assert names.index("setting") < names.index("freq")

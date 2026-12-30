"""Models that share a driver with a plainer one and tune lower: RTL-SDR Blog V4, HackRF Pro."""

from types import SimpleNamespace

import pytest
from sdrbox.inventory import Device
from sdrbox.spectrum import SpectrumExtension

from sdrbox import capabilities as caps

V4 = Device.from_kwargs(
    {"driver": "rtlsdr", "serial": "4", "manufacturer": "RTLSDRBlog", "product": "Blog V4"}
)
PRO = Device.from_kwargs({"driver": "hackrf", "serial": "aa", "device": "HackRF Pro"})
ONE = Device.from_kwargs({"driver": "hackrf", "serial": "bb", "device": "HackRF One"})


def _radio(dev, **options):
    spec = SimpleNamespace(match={"driver": dev.driver}, options=options, upconverter=0)
    return SimpleNamespace(spec=spec, device=dev)


@pytest.mark.parametrize(
    ("dev", "low"), [(V4, 500e3), (PRO, 100e3), (ONE, 1e6), (Device("rtlsdr", "3"), 24e6)]
)
def test_the_range_is_that_of_the_model(dev, low):
    ((lo, _),) = caps.ranges(dev.driver, {}, radio=dev)
    assert lo == low
    assert SpectrumExtension._ranges(_radio(dev))[0][0] == low


def test_short_wave_is_offered_on_a_v4():
    wspr = next(f for f in caps.FEATURES if f.id == "invent-wspr")
    for dev, ok in ((V4, True), (Device("rtlsdr", "3"), False)):
        rs = caps.ranges("rtlsdr", {}, radio=dev)
        assert (caps._why(wspr, "rtlsdr", rs, "", True) is None) == ok


def test_the_menu_names_the_model_and_its_range():
    (first, *rest) = caps.hardware_lines("rtlsdr", caps.ranges("rtlsdr", {}, radio=V4), radio=V4)
    assert first.startswith("RTL-SDR Blog V4: 500 kHz-1.766 GHz")
    assert not any("direct sampling" in line and "Possible" in line for line in rest)
    (first, *_) = caps.hardware_lines("hackrf", caps.ranges("hackrf", {}, radio=PRO), radio=PRO)
    assert first.startswith("HackRF Pro: 100 kHz-6 GHz")

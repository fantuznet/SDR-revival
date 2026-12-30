"""Models that share a driver with a plainer one and tune lower: RTL-SDR Blog V4, HackRF Pro."""

import sys
from types import SimpleNamespace

import pytest

from sdrdsp import devices
from sdrdsp.devices import check_tuning, parse_spec
from sdrdsp.inventions.live import radio_check

V4 = {"driver": "rtlsdr", "manufacturer": "RTLSDRBlog", "product": "Blog V4", "serial": "00000004"}
V3 = {**V4, "product": "Blog V3", "serial": "00000003"}
PRO = {"driver": "hackrf", "device": "HackRF Pro", "serial": "aa"}
ONE = {"driver": "hackrf", "device": "HackRF One", "serial": "bb"}


@pytest.fixture
def usb(monkeypatch):
    """The radios SoapySDR lists. `asked` counts how often it looks."""
    asked = []

    def enumerate_(args):
        asked.append(args)
        fields = dict(p.split("=", 1) for p in args.split(","))
        return [
            r for r in (V3, V4, PRO, ONE)
            if all(r.get(k) == v for k, v in fields.items() if k in ("driver", "serial"))
        ]  # fmt: skip

    fake = SimpleNamespace(Device=SimpleNamespace(enumerate=enumerate_))
    monkeypatch.setitem(sys.modules, "SoapySDR", fake)
    devices.lowest.cache_clear()
    yield asked
    devices.lowest.cache_clear()


def test_a_blog_v4_tunes_short_wave_without_direct_sampling(usb):
    check_tuning(parse_spec("rtlsdr:serial=00000004"), 7.1e6, 2.4e6)
    with pytest.raises(ValueError, match=r"0\.5-1766 MHz; 0\.300 MHz is outside"):
        check_tuning(parse_spec("rtlsdr:serial=00000004"), 0.3e6, 2.4e6)


def test_another_stick_does_not(usb):
    with pytest.raises(ValueError, match=r"24-1766 MHz; 7\.100 MHz is outside"):
        check_tuning(parse_spec("rtlsdr:serial=00000003"), 7.1e6, 2.4e6)


def test_a_hackrf_pro_tunes_from_100_khz(usb):
    check_tuning(parse_spec("hackrf:serial=aa"), 198e3, 2e6)
    with pytest.raises(ValueError, match="outside"):
        check_tuning(parse_spec("hackrf:serial=bb"), 198e3, 2e6)


def test_two_different_sticks_and_no_serial_is_no_v4(usb):
    with pytest.raises(ValueError, match="outside"):
        check_tuning(parse_spec("rtlsdr"), 7.1e6, 2.4e6)


def test_usb_is_not_asked_for_a_frequency_that_every_model_has(usb):
    check_tuning(parse_spec("rtlsdr:serial=00000004"), 145e6, 2.4e6)
    check_tuning(parse_spec("hackrf:serial=aa"), 14e6, 2e6)
    assert usb == []


def test_without_soapysdr_the_plain_range_counts(monkeypatch):
    devices.lowest.cache_clear()
    monkeypatch.setitem(sys.modules, "SoapySDR", None)
    with pytest.raises(ValueError, match="outside"):
        check_tuning(parse_spec("rtlsdr:serial=00000004"), 7.1e6, 2.4e6)
    devices.lowest.cache_clear()


def test_experiments_on_short_wave_run_on_a_v4(usb):
    assert radio_check("wspr", parse_spec("rtlsdr:serial=00000004")) is None
    assert "outside" in radio_check("wspr", parse_spec("rtlsdr:serial=00000003"))


def test_a_box_that_does_not_answer_gives_a_sentence(monkeypatch):
    """SoapyRemote's own error came out as a traceback."""
    from sdrdsp import __main__ as cli

    def refused(args):
        raise RuntimeError("SoapyRemoteDevice(tcp://pi:55132) -- connect FAIL: Connection refused")

    monkeypatch.setattr(cli, "cmd_record", refused)
    with pytest.raises(SystemExit, match=r"error: .*tcp://pi:55132.*does not answer"):
        cli.main(["record", "rtlsdr:remote=tcp://pi:55132", "100M"])

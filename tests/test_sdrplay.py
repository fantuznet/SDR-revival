"""The SDRplay RSP in sdrdsp: its own list of rates, gain the other way round, automatic gain."""

from types import SimpleNamespace

import pytest

from sdrdsp import __main__ as cli
from sdrdsp import adsb, gainenv, multi
from sdrdsp.devices import DEVICES, OWN_RATES, beside, check_tuning, native_rate, parse_spec
from sdrdsp.inventions import live

# SoapySDRPlay3, listSampleRates: any model alone, and an RSPduo whose tuners are shared.
ALONE = (62500, 96e3, 125e3, 192e3, 250e3, 384e3, 500e3, 768e3, 1e6, 2e6, 2.048e6,
         3e6, 4e6, 5e6, 6e6, 7e6, 8e6, 9e6, 10e6)  # fmt: skip
SHARED = (62500, 125e3, 250e3, 500e3, 1e6, 2e6)


def radio(rates):
    return SimpleNamespace(listSampleRates=lambda rx, channel: list(rates))


def test_it_is_a_receiver_from_1_khz_to_2_ghz():
    spec = parse_spec("sdrplay:serial=1234,mode=ST")
    assert spec.soapy_args() == "driver=sdrplay,serial=1234,mode=ST"
    assert not spec.device.tx
    check_tuning(spec, 60e3, 2e6)
    check_tuning(spec, 1090e6, 3e6)
    with pytest.raises(ValueError, match="outside"):
        check_tuning(spec, 2.4e9, 2e6)


def test_only_the_rates_of_its_driver_are_taken():
    """SoapySDRPlay3 warns and keeps the old rate for any other."""
    assert set(OWN_RATES["sdrplay"]) == set(ALONE)
    assert set(DEVICES["sdrplay"].rates) <= set(ALONE)
    with pytest.raises(ValueError, match=r"not 2\.4 MS/s"):
        check_tuning("sdrplay", 100e6, 2.4e6)
    assert native_rate("sdrplay", radio(ALONE), 0) == 2e6
    assert native_rate("sdrplay", radio(SHARED), 0) == 2e6
    with pytest.raises(ValueError, match=r"SDRplay RSP samples at .* not 6"):
        native_rate("sdrplay", radio(SHARED), 0, 6e6)


@pytest.mark.parametrize("gain,reduction", [(0, 59), (20, 39), (39, 20), (60, 20)])
def test_more_gain_is_less_reduction(gain, reduction):
    """IFGR and RFGR are gain reductions: SoapySDR's overall gain would work backwards."""
    got = {}
    gainenv.set_overall("sdrplay", gain, lambda db: pytest.fail("overall gain"), got.__setitem__)
    assert got == {"IFGR": reduction}


def test_its_gain_is_automatic_unless_named():
    assert DEVICES["sdrplay"].own_agc and DEVICES["sdrplay"].gain_range == (0, 39)


def test_it_mixes_down_to_zero_so_channels_are_tuned_beside():
    assert beside("sdrplay", 144.8e6, 2e6, 12.5e3) != 144.8e6


def test_aircraft_at_a_rate_it_has():
    rate = adsb.RADIO_RATE["sdrplay"]
    assert rate in ALONE and adsb.grid_step(round(rate))


def test_experiments():
    assert live.radio_check("wspr", "sdrplay") is None
    assert live.radio_check("tetra", "sdrplay") is None


def test_its_bias_tee_is_known_and_help_names_it(capsys):
    assert multi.BIAS_KEYS["sdrplay"] == "biasT_ctrl"
    with pytest.raises(SystemExit):
        cli.main(["bench", "--help"])
    assert "sdrplay" in capsys.readouterr().out

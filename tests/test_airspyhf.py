"""The Airspy HF+ in sdrdsp: two tuning ranges, its own rates, automatic gain."""

from types import SimpleNamespace

import pytest

from sdrdsp import __main__ as cli
from sdrdsp import bench, gainenv
from sdrdsp.devices import (
    DEVICES,
    check_tuning,
    native_rate,
    parse_spec,
    rx_ranges,
)
from sdrdsp.inventions import live

# What airspyhf_get_samplerates answers, by firmware (Airspy's change log).
FIRMWARE = {
    "R3.0.7": (912e3, 768e3, 456e3, 384e3, 256e3, 192e3),
    "R6.0.1": (1475e3, 1024e3, 768e3, 650e3, 512e3, 384e3, 256e3, 192e3),
}


def radio(rates):
    return SimpleNamespace(listSampleRates=lambda rx, channel: list(rates))


def test_it_is_a_radio_with_a_gap_between_its_two_ranges():
    assert parse_spec("airspyhf:serial=1234").soapy_args() == "driver=airspyhf,serial=1234"
    assert rx_ranges("airspyhf") == [(9e3, 31e6), (64e6, 260e6)]
    check_tuning("airspyhf", 7.1e6, 768e3)
    check_tuning("airspyhf", 145e6, 768e3)
    with pytest.raises(ValueError, match=r"0\.009-31 or 64-260 MHz; 50\.000 MHz is outside"):
        check_tuning("airspyhf", 50e6, 768e3)


def test_rates_no_firmware_has_are_refused_before_the_radio_opens():
    with pytest.raises(ValueError, match=r"not 2\.4 MS/s"):
        check_tuning("airspyhf", 7.1e6, 2.4e6)


@pytest.mark.parametrize("firmware", FIRMWARE)
def test_every_firmware_has_the_usual_rate(firmware):
    assert native_rate("airspyhf", radio(FIRMWARE[firmware]), 0) == 768e3


def test_a_rate_of_another_firmware_is_refused():
    """SoapyAirspyHF would go on at the old rate without a word."""
    new = radio(FIRMWARE["R6.0.1"])
    assert native_rate("airspyhf", new, 0, 1024e3) == 1024e3
    with pytest.raises(ValueError, match=r"samples at .*0\.768.* MS/s, not 0\.912"):
        native_rate("airspyhf", new, 0, 912e3)


def test_every_listed_rate_works_on_every_firmware():
    assert DEVICES["airspyhf"].default_rate == 768e3
    for rates in FIRMWARE.values():
        assert set(DEVICES["airspyhf"].rates) <= set(rates)


@pytest.mark.parametrize(
    ("gain", "stages"),
    [(6, (6, 0)), (0, (0, 0)), (-10, (0, -12)), (-48, (0, -48)), (-90, (0, -48)), (4, (6, 0))],
)
def test_a_fixed_gain_is_the_attenuator_and_the_preamplifier(gain, stages):
    done = {}
    gainenv.set_overall("airspyhf", gain, None, done.__setitem__, known=["LNA", "RF"])
    assert (done["LNA"], done["RF"]) == stages


def test_the_stream_test_asks_the_radio_for_its_rates():
    soapy = SimpleNamespace(SOAPY_SDR_RX=1, Device=lambda args: radio(FIRMWARE["R6.0.1"]))
    with pytest.raises(ValueError, match=r"MS/s, not 0\.912"):
        bench.stream_soapy("driver=airspyhf,serial=1", 7.1e6, 912e3, 0, {}, 1, soapy=soapy)


def test_an_experiment_that_needs_a_wide_band_is_refused():
    assert live.radio_check("wspr", "airspyhf") is None
    assert "768 kS/s" in live.radio_check("band-music", "airspyhf")
    assert live.radio_check("band-music", "rtlsdr") is None


def test_noise_and_autotune_step_through_its_own_attenuator(monkeypatch):
    from sdrdsp import autotune, noisemap, steady

    gains = [c["gain"] for c in autotune.default_ladder("airspyhf")]
    assert gains == [-48, -42, -36, -30, -24, -18, -12, -6, 0, 6]
    assert noisemap.default_gains("airspyhf") == [-24, -18, -12, -6, 0]
    assert noisemap.default_gains("hackrf")[-1] == 48
    assert steady.GAINS["airspyhf"] == 0


def test_autotune_starts_at_a_rate_it_has(monkeypatch, capsys):
    from sdrdsp import autotune

    asked = []

    def capture(device, freq, rate, settings):
        asked.append(rate)
        raise RuntimeError("no radio here")

    monkeypatch.setattr(autotune, "SoapyCapture", capture)
    with pytest.raises(SystemExit):
        cli.main(["autotune", "airspyhf", "7.1M"])
    assert asked == [768e3] and "no radio here" in capsys.readouterr().out

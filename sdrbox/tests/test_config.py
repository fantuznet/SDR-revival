import pytest
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend

from sdrbox import config as cfg


def test_example_loads(example_config_path):
    conf = cfg.load(example_config_path)
    assert set(conf.devices) == {"rtl-v3", "nesdr", "rtl-3", "airspy", "bladerf", "hackrf"}
    adsb = conf.stations["adsb"]
    assert adsb.freq == 1_090_000_000 and adsb.rate == 2_400_000 and adsb.decoder == "readsb"
    # No SpyVerter assumed: the Airspy gets every band it reaches, no offset.
    assert conf.devices["airspy"].upconverter == 0
    assert conf.stations["wide"].profiles == ("all",) and conf.stations["wide"].offset == 0
    assert conf.autostart_station("nesdr").name == "ism"
    assert conf.autostart_station("airspy").name == "wide"


def base():
    return {"devices": {"rtl": {"match": {"driver": "rtlsdr"}}}, "stations": {}}


@pytest.mark.parametrize(
    "station,message",
    [
        ({"device": "nope", "run": "free"}, "unknown device"),
        ({"device": "rtl", "run": "transmit"}, "run must be one of"),
        ({"device": "rtl", "run": "decoder", "freq": "1090M"}, "needs a 'decoder'"),
        ({"device": "rtl", "run": "recorder"}, "needs 'freq'"),
        ({"device": "rtl", "run": "openwebrx"}, "at least one profile"),
        ({"device": "rtl", "run": "recorder", "freq": "lots"}, "not a frequency"),
    ],
)
def test_station_errors(station, message):
    data = base()
    data["stations"]["s"] = station
    with pytest.raises(cfg.ConfigError, match=message):
        cfg.parse(data)


def test_two_autostarts_on_one_device_rejected():
    data = base()
    data["stations"] = {
        "a": {"device": "rtl", "run": "free"},
        "b": {"device": "rtl", "run": "free"},
    }
    with pytest.raises(cfg.ConfigError, match="only one station may autostart"):
        cfg.parse(data)


def test_device_needs_match():
    with pytest.raises(cfg.ConfigError, match="match"):
        cfg.parse({"devices": {"x": {}}})


def test_missing_file(tmp_path):
    with pytest.raises(cfg.ConfigError, match="not found"):
        cfg.load(tmp_path / "none.yaml")


def test_resolve_demo(example_config_path):
    conf = cfg.load(example_config_path)
    found = SimulatedBackend(DEMO_DEVICES).enumerate()
    resolved = cfg.resolve(conf, found)
    assert all(r.device for r in resolved.values())
    assert resolved["nesdr"].device.serial == "00000002"
    assert cfg.unconfigured(conf, found) == []


def test_resolve_ambiguous_and_missing():
    conf = cfg.parse(
        {
            "devices": {
                "rtl": {"match": {"driver": "rtlsdr"}},
                "hack": {"match": {"driver": "hackrf"}},
            }
        }
    )
    found = [Device("rtlsdr", "1"), Device("rtlsdr", "2")]
    resolved = cfg.resolve(conf, found)
    assert "add a serial" in resolved["rtl"].problem
    assert resolved["hack"].problem == "not plugged in"


def test_resolve_same_device_twice():
    conf = cfg.parse(
        {
            "devices": {
                "a": {"match": {"driver": "airspy"}},
                "b": {"match": {"driver": "airspy", "serial": "x"}},
            }
        }
    )
    resolved = cfg.resolve(conf, [Device("airspy", "x")])
    assert resolved["a"].device is not None
    assert "same device" in resolved["b"].problem


def test_clock_external_only_for_radios_with_a_reference_input():
    c = cfg.parse({"devices": {"h": {"match": {"driver": "hackrf"}, "clock": "external"}}})
    assert c.devices["h"].clock == "external"
    assert cfg.parse({"devices": {"r": {"match": {"driver": "rtlsdr"}}}}).devices["r"].clock == (
        "internal"
    )
    with pytest.raises(cfg.ConfigError, match="no supported external clock probe"):
        cfg.parse({"devices": {"hf": {"match": {"driver": "airspyhf"}, "clock": "external"}}})
    with pytest.raises(cfg.ConfigError, match="no 10 MHz reference input"):
        cfg.parse({"devices": {"r": {"match": {"driver": "rtlsdr"}, "clock": "external"}}})
    with pytest.raises(cfg.ConfigError, match="needs no ppm"):
        cfg.parse(
            {"devices": {"a": {"match": {"driver": "airspy"}, "clock": "external", "ppm": 1}}}
        )
    with pytest.raises(cfg.ConfigError, match="internal or external"):
        cfg.parse({"devices": {"a": {"match": {"driver": "airspy"}, "clock": "gps"}}})


def test_a_yes_or_no_option_is_spelt_as_soapysdr_reads_it():
    """SoapyAirspy compares with "true" and takes Python's "True" for no."""
    conf = cfg.parse(
        {"devices": {"air": {"match": {"driver": "airspy"}, "options": {"bitpack": True}}}}
    )
    assert conf.devices["air"].options == {"bitpack": "true"}

"""The Airspy HF+ in sdrbox: what it may do, how its jobs start, what setup proposes."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sdrbox.commands import CommandError, Settings, build
from sdrbox.inventory import Device

from sdrbox import board, capabilities, components, config, doctor, openwebrx, wizard
from sdrbox import spectrum as spectrum_view

HF = Device("airspyhf", "a74068c82f531693")


def one_station(**fields):
    conf = config.parse(
        {
            "devices": {"hf": {"match": {"driver": "airspyhf", "serial": HF.serial}}},
            "stations": {"job": {"device": "hf", **fields}},
        }
    )
    return conf.stations["job"], conf.devices["hf"]


def command(**fields) -> str:
    st, spec = one_station(**fields)
    return " ".join(build(st, HF, spec, Settings(sdrdsp_python="python3")))


def jobs():
    conf = config.parse({"devices": {"hf": {"match": {"driver": "airspyhf"}}}})
    menu = capabilities.menu(
        SimpleNamespace(
            config=conf, resolved=config.resolve(conf, [HF]), settings=SimpleNamespace(demo=True)
        )
    )
    return menu["hf"]


def test_the_menu_offers_what_fits_its_range_and_its_narrow_view():
    menu = jobs()
    features = {f["id"]: f for f in menu["features"]}
    for fits in ("spectrum", "aprs", "ais", "acars", "watch-2m", "airband", "meteor-iq"):
        assert features[fits]["ok"], features[fits]
    for wspr in ("invent-wspr", "invent-sid", "invent-clocks", "try-ft8"):
        assert features[wspr]["ok"], features[wspr]
    for high in ("adsb", "ism", "pager", "tx"):
        assert not features[high]["ok"], high
    for wide in ("invent-band-music", "invent-fm-stations", "invent-echo-tof", "try-dab"):
        assert not features[wide]["ok"] and "768" in features[wide]["why"], features[wide]
    assert any("receive only" in line for line in menu["hardware"])
    assert any("10 MHz reference input: no" in line for line in menu["hardware"])
    assert "Bias tee: none" in menu["hardware"]


@pytest.mark.parametrize(
    "decoder,freq,reads",
    [
        ("direwolf", "144.8M", "direwolf"),
        ("ais-catcher", "162M", "AIS-catcher -r CS16"),
        ("acarsdec", "131.725M", "acarsdec"),
    ],
)
def test_decoders_read_it_through_sdrdsp_at_a_rate_every_firmware_has(decoder, freq, reads):
    line = command(run="decoder", decoder=decoder, freq=freq)
    assert f"airspyhf:serial={HF.serial}" in line and reads in line
    # libairspyhf takes the spike in the middle out: nothing to tune beside.
    assert "--center" not in line and "--rate" not in line


@pytest.mark.parametrize("own", [{}, {"own_decoder": True}])
def test_aircraft_need_another_radio(own):
    """Also with the decoder of sdrdsp, which is the one on Windows."""
    with pytest.raises(CommandError, match="airspyhf"):
        command(run="decoder", decoder="readsb", freq="1090M", **own)


def test_a_recording_goes_through_sdrdsp():
    line = command(run="recorder", freq="7.1M", seconds=10)
    assert "sdrdsp record" in line and "--rate 768000" in line
    assert "--rate 384000" in command(run="recorder", freq="7.1M", rate="384k", seconds=10)


def test_the_view_says_both_parts_of_its_range():
    conf = config.parse({"devices": {"hf": {"match": {"driver": "airspyhf"}}}})
    manager = SimpleNamespace(
        config=conf,
        resolved=config.resolve(conf, [HF]),
        supervisor=SimpleNamespace(active_on=lambda key: []),
        leases=SimpleNamespace(holder=lambda key: None),
        settings=Settings(),
    )
    view = spectrum_view.SpectrumExtension(manager, catalog=object(), simulate=False)
    with pytest.raises(spectrum_view.SpectrumError, match=r"0\.009-31 or 64-260 MHz"):
        view.plan("device:hf", {"freq": "50M"})
    assert spectrum_view.view_rates("airspyhf") == [192e3, 384e3, 768e3]
    _, argv, _ = view.plan("device:hf", {"freq": "7.1M"})
    assert argv[argv.index("--rate") + 1] == "768000"


def rendered(**fields):
    st, spec = one_station(run="openwebrx", **fields)
    return openwebrx.render_device(st, spec, HF, openwebrx.BridgeConfig())


def test_openwebrx_uses_the_rates_of_every_firmware_and_others_when_asked():
    entry, warnings = rendered(profiles=["40m", "2m"])
    assert not warnings
    assert {p["samp_rate"] for p in entry["profiles"].values()} <= {192_000, 384_000, 768_000}
    entry, warnings = rendered(profiles=["2m"], rate="912k", one_rate=True)
    assert not warnings and entry["profiles"]["2m"]["samp_rate"] == 912_000


@pytest.mark.parametrize(
    "gain,stages", [(6, "LNA=6,RF=0"), (0, "LNA=0,RF=0"), (-20, "LNA=0,RF=-18")]
)
def test_a_gain_in_openwebrx_is_the_same_as_in_the_toolkit(gain, stages):
    """SoapySDR alone would give a negative number to the wrong stage."""
    entry, _ = rendered(profiles=["40m"], gain=gain)
    assert entry["rf_gain"] == stages
    assert "rf_gain" not in rendered(profiles=["40m"])[0]


def proposal(**options):
    p = wizard.Proposal()
    wizard.propose([HF], wizard.Prompter(io.StringIO(), assume_yes=True), start=p, **options)
    return config.parse(yaml.safe_load(wizard.render(p)))


def test_setup_on_windows_offers_the_decoders_it_reaches():
    conf = proposal(windows=True, board=board.PC)
    assert {s.decoder for s in conf.stations.values()} == {"ais-catcher", "direwolf"}
    assert not any(s.autostart for s in conf.stations.values())


def test_setup_on_a_pi_lends_it_to_the_main_box():
    conf = proposal(windows=False, board=board.BOARDS["pi4"])
    assert list(conf.stations) == ["airspyhf-shared"]
    assert board.BOARDS["pi3"].cap("airspyhf") == 768_000


def test_a_radio_without_its_driver_is_named_with_the_command(tmp_path, monkeypatch):
    port = tmp_path / "1-4"
    port.mkdir()
    for name, text in {"idVendor": "03eb", "idProduct": "800c", "speed": "480"}.items():
        (port / name).write_text(text)
    monkeypatch.setattr(components, "installed", lambda cid: False)
    text = doctor.usb_links(tmp_path)
    assert "Airspy HF+" in text and "sudo sdrbox extras install airspy-hf" in text
    monkeypatch.setattr(components, "installed", lambda cid: True)
    assert "WARN" not in doctor.usb_links(tmp_path)


def test_its_udev_rule_and_the_list_of_usb_ids_agree():
    rules = Path(__file__).resolve().parents[2] / "system/udev-60-sdr-box.rules"
    if not rules.is_file():
        pytest.skip("needs the repository")
    lines = [ln for ln in rules.read_text().splitlines() if '"800c"' in ln]
    assert any('MODE="0660", GROUP="plugdev"' in ln for ln in lines)
    assert any('ATTR{power/control}="on"' in ln for ln in lines)

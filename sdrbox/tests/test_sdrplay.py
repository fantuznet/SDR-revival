"""The SDRplay RSP in sdrbox: jobs through sdrdsp, its driver that needs the maker's program."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from sdrbox.commands import CommandError, Settings, build
from sdrbox.inventory import Device

from sdrbox import (
    biastee,
    capabilities,
    components,
    config,
    decoderpins,
    doctor,
    netplan,
    openwebrx,
    radioplan,
    sdrdsp_jobs,
    usbload,
)
from sdrbox import spectrum as spectrum_view

ROOT = Path(__file__).resolve().parents[2]
RSP = Device("sdrplay", "2305012345")
DUO = Device("sdrplay", "DUO1", extra=(("mode", "ST"),))
LISTEN = {"run": "sdrdsp", "command": "rx", "mode": "wbfm", "freq": "100M"}


def one_station(options=None, **fields):
    conf = config.parse(
        {
            "devices": {"rsp": {"match": {"driver": "sdrplay"}, "options": options or {}}},
            "stations": {"job": {"device": "rsp", **fields}},
        }
    )
    return conf.stations["job"], conf.devices["rsp"]


def command(dev=RSP, options=None, **fields) -> str:
    st, spec = one_station(options, **fields)
    return " ".join(build(st, dev, spec, Settings(sdrdsp_python="python3")))


@pytest.mark.parametrize(
    "decoder,freq,reads",
    [
        ("direwolf", "144.8M", "direwolf"),
        ("ais-catcher", "162M", "AIS-catcher -r CS16"),
        ("acarsdec", "131.725M", "acarsdec"),
        ("rtl_433", "433.92M", "rtl_433"),
    ],
)
def test_decoders_read_it_through_sdrdsp(decoder, freq, reads):
    line = command(run="decoder", decoder=decoder, freq=freq)
    assert "sdrplay:serial=2305012345" in line and reads in line


def test_aircraft_with_the_decoder_of_sdrdsp():
    line = command(run="decoder", decoder="readsb", freq="1090M")
    assert "sdrdsp adsb sdrplay:serial=2305012345" in line


def test_a_recording_goes_through_sdrdsp():
    line = command(run="recorder", freq="137.9M", seconds=10)
    assert "sdrdsp record" in line and "--rate 2000000" in line


def test_the_input_and_the_mode_choose_the_radio_and_are_no_settings():
    """SoapySDRPlay3 takes both when it opens the radio."""
    options = {"mode": "ST", "antenna": "Tuner 1 50 ohm", "rfnotch_ctrl": True}
    line = command(DUO, options, run="sdrdsp", freq="100M", command="rx", mode="wbfm")
    assert "mode=ST" in line and "antenna=Tuner 1 50 ohm" in line
    assert "--setting rfnotch_ctrl=true" in line
    assert "--setting mode" not in line and "--setting antenna" not in line


@pytest.mark.parametrize("value", ["B,driver=file", "A=B", "x" * 80])
def test_a_strange_input_is_refused(value):
    with pytest.raises((CommandError, ValueError), match="antenna"):
        command(RSP, {"antenna": value}, run="sdrdsp", freq="100M", command="rx", mode="wbfm")


def test_views_and_measurements_listen_at_the_chosen_input_too():
    """Without it they would measure input A of an RSPdx whose antenna is at B."""
    options = {"antenna": "Antenna B"}
    assert sdrdsp_jobs.target(RSP, options) == "sdrplay:serial=2305012345,antenna=Antenna B"
    assert sdrdsp_jobs.target(DUO, {}) == "sdrplay:serial=DUO1,mode=ST"
    assert sdrdsp_jobs.target(Device("airspy", "1"), options) == "airspy:serial=1"
    conf = config.parse(
        {"devices": {"rsp": {"match": {"driver": "sdrplay"}, "options": options}}, "stations": {}}
    )
    resolved = config.resolve(conf, [RSP])
    manager = SimpleNamespace(
        config=conf,
        resolved=resolved,
        supervisor=SimpleNamespace(active_on=lambda key: []),
        leases=SimpleNamespace(holder=lambda key: None),
        settings=Settings(),
    )
    view = spectrum_view.SpectrumExtension(manager, catalog=object(), simulate=False)
    _, argv, _ = view.plan("device:rsp", {"freq": "100M"})
    assert "sdrplay:serial=2305012345,antenna=Antenna B" in argv


def test_the_bias_tee_is_spelt_for_its_driver():
    st, spec = one_station(**LISTEN, bias_tee=True)
    assert biastee.radio_settings(st, spec, "sdrplay") == {"biasT_ctrl": "true"}
    st, spec = one_station({"biasT_ctrl": "true"}, **LISTEN, bias_tee=False)
    assert biastee.radio_settings(st, spec, "sdrplay").get("biasT_ctrl") != "true"
    assert biastee.support("sdrplay").can == "some"


def test_the_menu():
    conf = config.parse({"devices": {"rsp": {"match": {"driver": "sdrplay"}}}})
    menu = capabilities.menu(
        SimpleNamespace(
            config=conf, resolved=config.resolve(conf, [RSP]), settings=SimpleNamespace(demo=True)
        )
    )["rsp"]
    features = {f["id"]: f for f in menu["features"]}
    for fits in ("spectrum", "adsb", "ism", "aprs", "ais", "acars", "pager", "airband",
                 "meteor-iq", "invent-wspr", "invent-sid", "invent-tetra", "try-ft8"):  # fmt: skip
        assert features[fits]["ok"], features[fits]
    assert not features["tx"]["ok"]
    assert any(line.startswith("SDRplay RSP: 1 kHz-2 GHz") for line in menu["hardware"])


def test_the_view_offers_its_rates():
    assert 2e6 in spectrum_view.view_rates("sdrplay")
    assert 2.4e6 not in spectrum_view.view_rates("sdrplay")
    assert netplan.RATES["sdrplay"] == usbload.USUAL_RATE["sdrplay"] == 2e6
    assert radioplan.USB_IDS["1df7", "3000"] == usbload.IDS["1df7", "3000"] == "sdrplay"


def test_a_gain_in_openwebrx_is_the_same_as_in_the_toolkit():
    st, spec = one_station(run="openwebrx", profiles=["2m"], gain=20)
    entry, _ = openwebrx.render_device(st, spec, RSP, openwebrx.BridgeConfig())
    assert entry["rf_gain"] == "IFGR=39"
    st, spec = one_station(run="openwebrx", profiles=["2m"])
    assert "rf_gain" not in openwebrx.render_device(st, spec, RSP, openwebrx.BridgeConfig())[0]


def test_a_radio_without_its_driver_is_named_with_the_command(tmp_path, monkeypatch):
    port = tmp_path / "1-4"
    port.mkdir()
    for name, text in {"idVendor": "1df7", "idProduct": "3050", "speed": "480"}.items():
        (port / name).write_text(text)
    monkeypatch.setattr(components, "installed", lambda cid: False)
    lines = doctor.usb_links(tmp_path)
    assert "SDRplay RSP" in lines and "extras install sdrplay" in lines


@pytest.mark.checkout
def test_the_kernel_keeps_off_the_first_model():
    """Linux has a TV driver, msi2500, that takes an RSP1."""
    text = (ROOT / "system/modprobe-sdr-box-blacklist.conf").read_text(encoding="utf-8")
    assert "\nblacklist msi2500\n" in text
    assert "msi2500" in doctor.KERNEL_SDR_DRIVERS


def test_the_component_is_an_option_that_needs_the_makers_program():
    c = components.by_id("sdrplay")
    assert [c.level(p) for p in ("pc", "live", "pi", "win")] == ["opt", "opt", "opt", "no"]
    assert c.proves == ("soapy:sdrPlay",)
    assert decoderpins.pin("SoapySDRPlay3").component == "sdrplay"


@pytest.mark.checkout
@pytest.mark.skipif(os.name == "nt", reason="a script for Linux")
@pytest.mark.skipif(Path("/usr/local/include/sdrplay_api.h").exists(), reason="has the program")
@pytest.mark.parametrize("args,code", [([], 1), (["--dry-run"], 0)])
def test_the_installer_says_what_to_do_by_hand(args, code):
    """The program has a licence that a person has to read: no script accepts it."""
    run = subprocess.run(
        ["bash", str(ROOT / "scripts/15-sdrplay.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    said = run.stdout + run.stderr
    assert run.returncode == code, said
    assert "https://www.sdrplay.com/api/" in said and "licence" in said

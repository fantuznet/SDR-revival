"""CLI calibration discovery with a fake Soapy registry and USB inventory."""

import io
import sys
from types import SimpleNamespace

import pytest

from sdrbox import cli, inventory
from sdrbox import config as cfg


@pytest.fixture
def discovery(monkeypatch):
    calls = []

    def find(query=None):
        calls.append(query)
        # Include stray results to ensure a lenient plugin cannot create
        # duplicates when another driver is enumerated.
        return [
            {"driver": "rtlsdr", "serial": "1"},
            {"driver": "rtlsdr", "serial": "2"},
            {"driver": "airspy", "serial": "1"},
            {"driver": "audio", "serial": "0"},
            {"driver": "remote", "serial": "3"},
        ]

    fake = SimpleNamespace(Device=SimpleNamespace(enumerate=find))
    monkeypatch.setitem(sys.modules, "SoapySDR", fake)
    usb = [inventory.UsbRadio("hackrf", "busy", "1-4")]
    monkeypatch.setattr(inventory, "usb_radios", lambda root: usb)
    return calls


@pytest.mark.parametrize(
    "command", [["ppm", "--dab", "scan"], ["noise", "rtl", "--antenna", "roof"]]
)
def test_calibration_skips_audio_and_preserves_ambiguity(tmp_path, discovery, command):
    config = tmp_path / "stations.yaml"
    config.write_text(
        "devices:\n"
        "  rtl: {match: {driver: rtlsdr}}\n"
        "  second: {match: {driver: rtlsdr, serial: absent}}\n"
        "stations: {}\n"
    )
    out = io.StringIO()
    assert cli.main(["--config", str(config), "calibrate", *command], out) == 1
    assert "matches 2 devices" in out.getvalue()
    assert discovery == [{"driver": "rtlsdr"}]


def test_calibration_keeps_claim_conflicts_and_busy_usb_radios(discovery):
    conf = cfg.parse(
        {
            "devices": {
                "first": {"match": {"driver": "airspy"}},
                "alias": {"match": {"driver": "airspy", "serial": "1"}},
                "busy": {"match": {"driver": "hackrf"}},
            }
        }
    )
    backend = inventory.SoapyBackend()
    found = inventory.calibration_radios(backend, conf)
    assert discovery == [{"driver": "airspy"}, {"driver": "hackrf"}]
    assert [d.key for d in found] == ["airspy:1", "hackrf:busy"]
    resolved = cfg.resolve(conf, found)
    assert resolved["alias"].problem == "same device as 'first'"
    assert resolved["busy"].device.get("in_use") == "1"
    only = cfg.parse({"devices": {"first": {"match": {"driver": "airspy"}}}})
    assert [d.key for d in inventory.calibration_radios(backend, only)] == ["airspy:1"]


def test_driverless_match_falls_back_to_normal_discovery(discovery):
    backend = inventory.SoapyBackend()
    full = backend.enumerate()
    assert {d.key for d in full} == {"rtlsdr:1", "rtlsdr:2", "airspy:1", "hackrf:busy"}
    conf = cfg.parse(
        {
            "devices": {
                "first": {"match": {"serial": "1"}},
                "second": {"match": {"driver": "rtlsdr", "serial": "2"}},
            }
        }
    )
    found = inventory.calibration_radios(backend, conf)
    assert discovery == [None, None]
    assert found == full
    assert "matches 2 devices" in cfg.resolve(conf, found)["first"].problem


def test_scoped_discovery_propagates_driver_errors(monkeypatch, discovery):
    def broken(query):
        assert query == {"driver": "hackrf"}
        raise RuntimeError("USB driver failed")

    monkeypatch.setattr(sys.modules["SoapySDR"].Device, "enumerate", broken)
    conf = cfg.parse({"devices": {"radio": {"match": {"driver": "hackrf"}}}})
    with pytest.raises(RuntimeError, match="USB driver failed"):
        inventory.calibration_radios(inventory.SoapyBackend(), conf)

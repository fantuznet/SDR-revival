"""Dashboard, CLI and calibration discovery with a fake Soapy registry and USB inventory."""

import io
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from sdrbox.manager import Manager

from sdrbox import cli, inventory
from sdrbox import config as cfg

SUPPORTED = ["airspy", "airspyhf", "bladerf", "hackrf", "rtlsdr", "sdrplay"]
NORMAL_QUERIES = [{"driver": d} for d in SUPPORTED]


@pytest.fixture
def discovery(monkeypatch, as_linux):  # Windows has a device list of its own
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
            {"driver": "airspy", "remote": "tcp://unconfigured", "serial": "4"},
            {"driver": "lime", "serial": "5"},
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
    assert discovery == NORMAL_QUERIES * 2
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


def test_periodic_refresh_avoids_desktop_and_network_plugins(discovery):
    conf = cfg.parse(
        {
            "devices": {
                "busy": {"match": {"driver": "hackrf"}},
                "custom": {"match": {"driver": "lime"}},
                "far": {"match": {"driver": "uhd", "node": "pi4"}},
                "audio": {"match": {"driver": "audio"}},
                "remote": {"match": {"driver": "remote"}},
            }
        }
    )
    mgr = Manager(conf, inventory.SoapyBackend())
    assert mgr.refresh()["busy"].device.get("in_use") == "1"
    assert mgr.resolved["custom"].device.key == "lime:5"
    expected = [{"driver": d} for d in sorted([*SUPPORTED, "lime"])]
    assert discovery == expected * 2
    discovery.clear()
    mgr.reload(cfg.parse({}))
    assert discovery == NORMAL_QUERIES


@pytest.mark.parametrize("command", ["devices", "status"])
def test_cli_discovers_configured_custom_drivers(tmp_path, discovery, command):
    path = tmp_path / "stations.yaml"
    path.write_text("devices: {extra: {match: {driver: lime}}}")
    out = io.StringIO()
    assert cli.main(["--config", str(path), command], out) == 0
    assert "lime" in out.getvalue()
    assert discovery == [{"driver": d} for d in sorted([*SUPPORTED, "lime"])]


def test_first_setup_uses_only_supported_local_drivers(tmp_path, discovery):
    out = io.StringIO()
    assert cli.main(["--config", str(tmp_path / "missing.yaml"), "devices"], out) == 0
    assert "airspy" in out.getvalue()
    assert discovery == NORMAL_QUERIES


def test_discovery_budgets():
    extra = {str(i): {"match": {"driver": f"custom{i}"}} for i in range(32)}
    cfg.parse({"devices": extra})
    with pytest.raises(cfg.ConfigError, match="driver"):
        cfg.parse({"devices": {**extra, "one_more": {"match": {"driver": "extra"}}}})
    with pytest.raises(cfg.ConfigError, match="driver"):
        cfg.parse({"devices": {"long": {"match": {"driver": "x" * 65}}}})


def test_openwebrx_render_queries_configured_custom_drivers(discovery):
    from sdrbox import openwebrx

    conf = cfg.parse({"devices": {"extra": {"match": {"driver": "lime"}}}})
    found = openwebrx._devices(None, conf)
    assert "lime:5" in {d.key for d in found}
    assert discovery == [{"driver": d} for d in sorted([*SUPPORTED, "lime"])]


@pytest.mark.parametrize(
    "command", [["gain", "tune", "nosuch", "145M"], ["bench", "--seconds", "0.01", "nosuch"]]
)
def test_one_shot_commands_query_configured_custom_drivers(tmp_path, discovery, command):
    path = tmp_path / "stations.yaml"
    path.write_text("devices: {extra: {match: {driver: lime}}}\nstations: {}\n")
    cli.main(["--config", str(path), *command], io.StringIO())
    assert discovery == [{"driver": d} for d in sorted([*SUPPORTED, "lime"])]
    assert None not in discovery


def test_two_listings_never_overlap(monkeypatch, discovery):
    """SoapyHackRF opens each HackRF to list it, so overlapping listings hide it."""
    soapy = sys.modules["SoapySDR"].Device
    inside = threading.Lock()
    overlaps = []

    def find(query):
        if not inside.acquire(blocking=False):
            overlaps.append(query)
            return []
        try:
            time.sleep(0.005)
            return [{"driver": "hackrf", "serial": "busy"}]
        finally:
            inside.release()

    monkeypatch.setattr(soapy, "enumerate", find)
    found = []

    def listing():
        # A view and the health check can use backends of their own.
        found.extend(inventory.SoapyBackend().enumerate(local_drivers=("hackrf",)))

    threads = [threading.Thread(target=listing) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert not overlaps
    assert len(found) == 4 and not any(d.get("in_use") for d in found)

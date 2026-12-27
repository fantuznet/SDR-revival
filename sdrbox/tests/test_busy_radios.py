"""A HackRF that another program streams from is still plugged in.

SoapyHackRF claims each HackRF to list it, so a busy one is missing from
SoapySDR's list. sdrbox used to take that as "not plugged in": stations on
it could not start, health said FAIL, and --auto-power-cycle cut its power.
"""

import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from sdrbox.config import parse
from sdrbox.health import check
from sdrbox.inventory import (
    Device,
    SimulatedBackend,
    SoapyBackend,
    UsbRadio,
    add_busy,
    usb_radios,
)
from sdrbox.manager import Manager
from sdrbox.winusb import UsbNode, WinError

from sdrbox import oscompat, winusb

SERIAL = "0000000000000000909864c8338c31cf"


def fake_sysfs(root: Path, name: str, vid: str, pid: str, serial: str | None) -> None:
    d = root / name
    d.mkdir(parents=True)
    (d / "idVendor").write_text(vid + "\n")
    (d / "idProduct").write_text(pid + "\n")
    if serial is not None:
        (d / "serial").write_text(serial + "\n")


def test_usb_radios_reads_hackrfs_only(tmp_path):
    fake_sysfs(tmp_path, "1-4", "1d50", "6089", SERIAL.upper())
    fake_sysfs(tmp_path, "1-5", "1d50", "60a1", "AIRSPY")  # Airspy: Soapy lists it busy or not
    fake_sysfs(tmp_path, "1-6", "1fc9", "000c", None)  # HackRF in DFU: not a radio yet
    (tmp_path / "usb1").mkdir()  # a hub without the files
    assert usb_radios(tmp_path) == [UsbRadio("hackrf", SERIAL, "1-4")]
    assert usb_radios(tmp_path / "missing") == []


def test_busy_hackrf_comes_back_as_it_was_seen():
    free = Device.from_kwargs(
        {
            "driver": "hackrf",
            "serial": SERIAL,
            "label": "HackRF One #0 909864c8338c31cf",
            "device": "HackRF One",
            "version": "2024.02.1",
        }
    )
    seen: dict = {}
    usb = [UsbRadio("hackrf", SERIAL, "1-4")]
    assert add_busy([free], usb, seen) == [free]  # listed: nothing added
    busy = add_busy([], usb, seen)
    assert [d.key for d in busy] == [free.key]
    assert busy[0].label == free.label and busy[0].get("device") == "HackRF One"
    assert busy[0].get("in_use") == "1"


def test_busy_hackrf_never_seen_free_gets_its_usb_serial():
    (dev,) = add_busy([], [UsbRadio("hackrf", SERIAL, "1-4")], {})
    assert dev.key == f"hackrf:{SERIAL}"
    assert dev.soapy_args() == f"driver=hackrf,serial={SERIAL}"


def test_old_firmware_without_usb_serial():
    a = Device("hackrf", "a" * 32, "A")
    b = Device("hackrf", "b" * 32, "B")
    seen: dict = {}
    add_busy([a], [UsbRadio("hackrf", "", "1-4")], seen)
    # One HackRF on the bus, the one seen before is missing: it is that one.
    assert [d.key for d in add_busy([], [UsbRadio("hackrf", "", "1-4")], seen)] == [a.key]
    # Two seen, one listed, one serial-less on the bus and missing: still one choice.
    add_busy([a, b], [], seen)
    usb = [UsbRadio("hackrf", "", "1-4"), UsbRadio("hackrf", "", "1-5")]
    assert [d.key for d in add_busy([b], usb, seen)] == [b.key, a.key]
    # Two missing and nothing to tell them apart: add neither, rather than guess.
    assert add_busy([], usb, seen) == []
    # Never seen and no serial: nothing to name it by.
    assert add_busy([], [UsbRadio("hackrf", "", "1-4")], {}) == []


STATIONS = """
devices:
  hackrf: {match: {driver: hackrf}}
stations:
  explore: {device: hackrf, run: free}
"""


class BusyAwareBackend(SimulatedBackend):
    """SoapySDR's view (drops the HackRF while busy) plus the USB bus."""

    def __init__(self):
        super().__init__([{"driver": "hackrf", "serial": SERIAL, "label": "HackRF One"}])
        self.busy = False
        self.seen: dict = {}

    def enumerate(self):
        listed = [] if self.busy else super().enumerate()
        return add_busy(listed, [UsbRadio("hackrf", SERIAL, "1-4")], self.seen)


def test_manager_keeps_a_busy_hackrf(tmp_path):
    from sdrbox import health

    backend = BusyAwareBackend()
    m = Manager(parse(yaml.safe_load(STATIONS)), backend)
    key = m.device_key("hackrf")
    backend.busy = True  # OpenWebRX+ (or a station's sdrdsp) opened it
    m.refresh()
    assert m.device_key("hackrf") == key
    (dev,) = m.snapshot()["devices"]
    assert dev["present"] and dev["in_use"]
    (present,) = [r for r in health.check(m) if r.check == "present"]
    assert present.status == "PASS" and "in use by another program" in present.detail


def test_taking_a_radio_over_starts_with_a_handover():
    from helpers import py

    backend = BusyAwareBackend()
    conf = parse(
        yaml.safe_load(
            """
devices:
  hackrf: {match: {driver: hackrf}}
stations:
  a: {device: hackrf, run: free}
  b: {device: hackrf, run: free, autostart: false}
"""
        )
    )
    m = Manager(conf, backend)
    try:
        key = m.device_key("hackrf")
        first = m.supervisor.start("x", key, py("import time; time.sleep(30)"))
        assert first.handover_until == 0
        m.start_station("a")  # takes the radio from x
        assert m.supervisor.get("x").state == "stopped"
        # held jobs have no process; the handover window is set all the same
        assert m.supervisor.get("a").handover_until > 0
        m.stop_station("a")
        m.start_station("b")  # radio free and listed: no handover
        assert m.supervisor.get("b").handover_until == 0
        m.stop_station("b")
        backend.busy = True  # OpenWebRX+ still has it open
        m.refresh()
        m.start_station("a")
        assert m.supervisor.get("a").handover_until > 0
    finally:
        m.shutdown()


def test_own_use_is_not_another_program():
    """A station running during the 5-minute check left "in use" behind after it stopped."""
    backend = BusyAwareBackend()
    m = Manager(parse(yaml.safe_load(STATIONS)), backend)
    key = m.device_key("hackrf")
    free = m.resolved["hackrf"].device
    lease = m.leases.acquire(key, "adsb@hackrf")
    backend.busy = True  # the station's own program has it open
    m.refresh()
    m.leases.release(key, "adsb@hackrf", lease)
    assert m.resolved["hackrf"].device == free
    assert not m.snapshot()["devices"][0]["in_use"]


@pytest.mark.parametrize("ends", [True, False])
def test_own_use_that_starts_or_ends_during_the_check(ends):
    backend = BusyAwareBackend()
    m = Manager(parse(yaml.safe_load(STATIONS)), backend)
    key = m.device_key("hackrf")
    if ends:
        m.leases.acquire(key, "survey")
    listing = backend.enumerate

    def enumerate_during_change():
        backend.busy = True
        found = listing()
        if ends:
            m.leases.release(key, "survey")
        else:
            m.leases.acquire(key, "survey")
        return found

    backend.enumerate = enumerate_during_change
    m.refresh()
    assert not m.resolved["hackrf"].device.get("in_use")


def test_held_station_still_shows_the_other_program():
    """`run: free` only reserves the radio; SDR++ is the program that has it open."""
    backend = BusyAwareBackend()
    m = Manager(parse(yaml.safe_load(STATIONS)), backend)
    try:
        m.start_station("explore")
        assert m.supervisor.get("explore").state == "held"
        backend.busy = True
        m.refresh()
        assert m.resolved["hackrf"].device.get("in_use") == "1"
    finally:
        m.shutdown()


# -- Windows: one program at a time can open a radio, so any kind can be missing --


@pytest.fixture
def pc(monkeypatch):
    """Windows' device list, with SoapySDR finding none of the radios."""
    monkeypatch.setitem(
        sys.modules,
        "SoapySDR",
        SimpleNamespace(Device=SimpleNamespace(enumerate=lambda query: [])),
    )
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    nodes = [
        UsbNode(
            "USB\\VID_0BDA&PID_2838&MI_00\\6&2A&0&0000",
            ("USB\\VID_0BDA&PID_2838&MI_00",),
            service="WINUSB",
            has_guid=True,
            parent="USB\\VID_0BDA&PID_2838\\00000001",
        ),
        UsbNode(
            "USB\\VID_1D50&PID_60A1\\AIRSPY_SN:A74068C82F531693",
            ("USB\\VID_1D50&PID_60A1",),
            service="WinUSB",
            has_guid=True,
        ),
        UsbNode("USB\\VID_2CF0&PID_5246\\0123ABCD", ("USB\\VID_2CF0&PID_5246",), problem=28),
    ]
    monkeypatch.setattr(winusb, "usb_nodes", lambda: nodes)
    return nodes


def test_a_radio_in_use_on_windows_is_plugged_in(pc):
    found = SoapyBackend().enumerate()
    # The bladeRF has no driver yet: that is what `sdrbox drivers` is for.
    assert {d.key for d in found} == {"rtlsdr:00000001", "airspy:a74068c82f531693"}
    assert all(d.get("in_use") == "1" for d in found)
    config = parse({"devices": {"stick": {"match": {"driver": "rtlsdr", "serial": "00000001"}}}})
    (first, *_) = check(Manager(config, SoapyBackend()))
    assert first.status == "PASS" and "in use by another program" in first.detail


def test_a_radio_in_use_is_no_error_in_the_log_on_windows(pc, monkeypatch):
    levels = []
    monkeypatch.setattr(sys.modules["SoapySDR"], "SOAPY_SDR_CRITICAL", 2, raising=False)
    monkeypatch.setattr(sys.modules["SoapySDR"], "setLogLevel", levels.append, raising=False)
    monkeypatch.delenv("SOAPY_SDR_LOG_LEVEL", raising=False)
    SoapyBackend()
    assert levels == [2]
    monkeypatch.setenv("SOAPY_SDR_LOG_LEVEL", "DEBUG")  # somebody looks for a fault
    SoapyBackend()
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    monkeypatch.delenv("SOAPY_SDR_LOG_LEVEL")
    SoapyBackend()
    assert levels == [2]


def test_a_serial_number_in_small_letters_is_found_again(pc):
    pc[0] = replace(pc[0], parent="USB\\VID_0BDA&PID_2838\\ROOF")
    backend = SoapyBackend()
    seen = Device("rtlsdr", "Roof", "Generic RTL2832U OEM :: Roof")
    backend._seen[seen.key] = seen
    assert "rtlsdr:Roof" in [d.key for d in backend.enumerate()]


def test_without_windows_device_list_nothing_is_added(pc, monkeypatch):
    def broken():
        raise WinError(5, "list the devices")

    monkeypatch.setattr(winusb, "usb_nodes", broken)
    assert SoapyBackend().enumerate() == []

"""Receiver cards, diagnostics and station ownership use the same inventory match."""

import io
import json

import pytest
from sdrbox.config import parse, resolve
from sdrbox.inventory import Device, SimulatedBackend, from_remote
from sdrbox.manager import Manager, StationError

from sdrbox import cli, qualification


@pytest.mark.parametrize("fallback", ["label", "device_id"])
def test_inventory_identifier_cannot_confirm_an_expected_serial(fallback):
    backend = SimulatedBackend([{"driver": "rtlsdr", fallback: "001"}])
    spec = {"driver": "rtlsdr", "serial": "001"}
    config = parse(
        {
            "devices": {"stick": {"match": spec}},
            "stations": {"explore": {"device": "stick", "run": "free"}},
        }
    )
    manager = Manager(config, backend)
    try:
        (stick,) = manager.snapshot()["devices"]
        assert stick["serial_unverified"] and not stick["present"] and stick["key"] is None
        assert "sdrbox devices" in stick["problem"]
        (view,) = json.loads(qualification.diagnostics(manager, True))["radios"]
        assert not view["present"] and view["availability"] == "unavailable"
        with pytest.raises(StationError, match="required serial"):
            manager.start_station("explore")
        assert "required serial" in manager.autostart()["explore"]
        assert not manager.leases.all()
        # A driver, label or device ID still works when requested explicitly.
        for match in ({"driver": "rtlsdr"}, {"driver": "rtlsdr", fallback: "001"}):
            manager.reload(parse({"devices": {"stick": {"match": match}}}))
            (stick,) = manager.snapshot()["devices"]
            assert stick["present"] and not stick["serial_unverified"]
    finally:
        manager.shutdown()


def test_remote_serial_match_is_scoped_to_the_node_and_recovers_on_rescan():
    fields = {"remote:driver": "rtlsdr", "remote": "tcp://roof:55132", "device_id": "001"}
    dev = from_remote(fields, "roof")
    local = Device("rtlsdr", "001")
    spec = {"driver": "rtlsdr", "node": "roof", "serial": "001"}
    config = parse({"devices": {"remote": {"match": spec}}})
    assert not resolve(config, [local])["remote"].serial_unverified
    assert resolve(config, [local, dev])["remote"].serial_unverified
    reported = from_remote({**fields, "serial": "001"}, "roof")
    assert resolve(config, [local, reported])["remote"].device == reported


def test_cli_distinguishes_device_ids_and_labels_from_serials(monkeypatch):
    found = SimulatedBackend(
        [{"driver": "rtlsdr", "label": "stick"}, {"driver": "airspy", "device_id": "001"}]
    ).enumerate()
    monkeypatch.setattr(cli, "discover", lambda args: found)
    out = io.StringIO()
    assert cli.cmd_devices(None, out) == 0
    header, rtl, airspy = out.getvalue().splitlines()
    assert "DEVICE_ID" in header
    assert rtl.split()[1] == airspy.split()[1] == "-"
    assert "stick" in rtl and "001" in airspy


def test_rescan_matches_driver_and_full_serial_and_rejects_ambiguity():
    backend = SimulatedBackend(
        [{"driver": "airspy", "serial": "001"}, {"driver": "rtlsdr", "serial": "1"}]
    )
    spec = {"driver": "rtlsdr", "serial": "001"}
    manager = Manager(parse({"devices": {"stick": {"match": spec}}}), backend)

    def scan():
        manager.refresh()
        (stick,) = manager.snapshot()["devices"]
        return stick

    try:
        assert not scan()["present"]
        backend.plug(**spec)
        stick = scan()
        assert stick["present"] and not stick["serial_unverified"]
        assert stick["key"] == "rtlsdr:001"
        backend.plug(**spec)
        duplicate = scan()
        assert not duplicate["present"] and "matches 2 devices" in duplicate["problem"]
        backend.unplug("rtlsdr:001")
        assert not scan()["present"]
    finally:
        manager.shutdown()

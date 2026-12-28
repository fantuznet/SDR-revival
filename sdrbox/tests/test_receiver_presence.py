"""The Overview uses the manager's current match without binding radios itself."""

import pytest
from sdrbox.config import parse
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager


@pytest.mark.parametrize("fallback", ["label", "device_id"])
def test_inventory_identifier_cannot_confirm_an_expected_serial(fallback):
    backend = SimulatedBackend([{"driver": "rtlsdr", fallback: "001"}])
    spec = {"driver": "rtlsdr", "serial": "001"}
    manager = Manager(parse({"devices": {"stick": {"match": spec}}}), backend)
    try:
        (stick,) = manager.snapshot()["devices"]
        assert stick["serial_unverified"]
        # Devices that don't require a serial can still match by driver.
        manager.reload(parse({"devices": {"stick": {"match": {"driver": "rtlsdr"}}}}))
        (stick,) = manager.snapshot()["devices"]
        assert stick["present"] and not stick["serial_unverified"]
    finally:
        manager.shutdown()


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

import threading

import pytest
from sdrbox.inventory import DEMO_DEVICES, Device, SimulatedBackend
from sdrbox.leases import DeviceBusy, LeaseManager


def test_simulated_plug_unplug():
    sim = SimulatedBackend(DEMO_DEVICES)
    assert len(sim.enumerate()) == 6
    sim.unplug("hackrf:0000000000000000457863c82f3a2b4f")
    assert {d.driver for d in sim.enumerate()} == {"rtlsdr", "airspy", "bladerf"}
    dev = sim.plug(driver="hackrf", serial="abc")
    assert dev in sim.enumerate()


def test_device_from_soapy_kwargs():
    dev = Device.from_kwargs(
        {"driver": "rtlsdr", "serial": "00000001", "label": "x", "tuner": "R820T"}
    )
    assert dev.key == "rtlsdr:00000001"
    assert dev.get("tuner") == "R820T"
    assert dev.soapy_args() == "driver=rtlsdr,serial=00000001"


def test_inventory_fallback_does_not_imply_a_hardware_serial():
    assert Device.from_kwargs({"driver": "airspy", "serial": "123"}).selectable_by_serial
    for key in ("label", "device_id"):
        dev = Device.from_kwargs({"driver": "airspy", key: "radio"})
        assert dev.key == "airspy:radio" and not dev.selectable_by_serial
    assert not Device("airspy", " ").selectable_by_serial


def test_lease_one_owner():
    leases = LeaseManager()
    leases.acquire("rtlsdr:1", "adsb")
    assert leases.acquire("rtlsdr:1", "adsb").owner == "adsb"  # re-entrant
    with pytest.raises(DeviceBusy) as exc:
        leases.acquire("rtlsdr:1", "openwebrx")
    assert exc.value.holder == "adsb"
    assert not leases.release("rtlsdr:1", "openwebrx")
    assert leases.release("rtlsdr:1", "adsb")
    leases.acquire("rtlsdr:1", "openwebrx")
    assert leases.holder("rtlsdr:1") == "openwebrx"


def test_lease_tokens_give_back_only_their_own_hold():
    leases = LeaseManager()
    first = leases.acquire("rtlsdr:1", "spectrum view")
    second = leases.acquire("rtlsdr:1", "spectrum view")  # re-entrant: a second hold
    assert first.token != second.token and first == second  # same public lease
    assert leases.holds("rtlsdr:1") == 2
    assert leases.release("rtlsdr:1", "spectrum view", first)
    assert leases.holder("rtlsdr:1") == "spectrum view"  # the second hold keeps it
    assert not leases.release("rtlsdr:1", "spectrum view", first)  # already given back
    assert leases.holder("rtlsdr:1") == "spectrum view"
    assert leases.release("rtlsdr:1", "spectrum view", second)
    assert leases.holder("rtlsdr:1") is None and leases.holds("rtlsdr:1") == 0
    # A stale hold from an earlier owner of the same name frees nothing new.
    newer = leases.acquire("rtlsdr:1", "spectrum view")
    assert not leases.release("rtlsdr:1", "spectrum view", second)
    assert leases.holder("rtlsdr:1") == "spectrum view"
    # A lease for another device or owner is refused.
    assert not leases.release("rtlsdr:2", "spectrum view", newer)
    assert not leases.release("rtlsdr:1", "other", newer)
    # Without a lease, the owner gives back every hold (the older form).
    leases.acquire("rtlsdr:1", "spectrum view")
    assert leases.release("rtlsdr:1", "spectrum view")
    assert leases.all() == {}


def test_lease_race_has_one_winner():
    leases = LeaseManager()
    winners = []
    barrier = threading.Barrier(16)

    def grab(i):
        barrier.wait()
        try:
            leases.acquire("hackrf:1", f"job{i}")
            winners.append(i)
        except DeviceBusy:
            pass

    threads = [threading.Thread(target=grab, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(winners) == 1

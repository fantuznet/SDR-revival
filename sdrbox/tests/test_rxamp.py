"""Which stations receive on a HackRF with its amplifier on, and what the TX guard does (#431)."""

import pytest
from helpers import wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import gainstore, rxamp, txguard

FAR = 1_296_000_000  # nothing here listens near it


@pytest.mark.parametrize(
    ("gain", "on"),
    [
        ("AMP=14,LNA=16,VGA=20", True), ("LNA=16, amp=14", True), ({"AMP": 14, "LNA": 8}, True),
        ({"amp": 14}, True), (52, True), ("60", True),
        ("AMP=0,LNA=40", False), ("LNA=40,VGA=62", False), ({"LNA": 40}, False), (51, False),
        (None, False), ("auto", False), ("", False), ("AMP=x", False), ({"AMP": None}, False),
    ],
)  # fmt: skip
def test_what_switches_the_amplifier_on(gain, on):
    assert rxamp.has_amp(gain) is on


def station(run="decoder", gain=None, **extra):
    return cfg.Station("s", "hackrf", run, freq=1_090_000_000, gain=gain, extra=extra)


def test_the_amplifier_of_a_station():
    on = rxamp.switched_on
    assert on(station(amp=True), {}) and not on(station(), {})
    assert on(station(gain_stages={"AMP": 14}), {})
    assert not on(station(gain_stages={"AMP": 0}, amp=True), {})
    # Overall dB reaches the driver in sdrdsp only; elsewhere the number is the LNA's.
    assert on(station("sdrdsp", gain=60, command="rx"), {})
    assert not on(station("sdrdsp", gain=30, command="rx"), {})
    assert not on(station("decoder", gain=60), {})
    assert not on(station("free", amp=True), {})
    # What the launcher set counts before what the file says.
    tuned = {"applied": {"s": {"setting": {"stages": {"AMP": 14, "LNA": 24, "VGA": 20}}}}}
    assert on(station(), tuned)
    off = {"applied": {"s": {"setting": {"stages": {"AMP": 0, "LNA": 24, "VGA": 20}}}}}
    assert not on(station(amp=True), off)
    # An edge-iq station of the same name uses the default gain, whatever ran before it.
    assert not on(station("sdrdsp", command="edge-iq"), tuned)


def test_the_amplifier_in_openwebrx():
    on, owrx = rxamp.switched_on, station("openwebrx")
    device = "sdrbox-hackrf"
    assert not on(owrx, {}) and on(station("openwebrx", gain=60), {})
    ours = {"openwebrx": {device: {"ours": {"70cm": ["AMP=14,LNA=8", "AMP=0,LNA=8"]}}}}
    assert not on(owrx, ours)  # the last one counts
    ours["openwebrx"][device]["ours"]["2m"] = ["AMP=14,LNA=8"]
    assert on(owrx, ours)
    assert on(owrx, {"openwebrx": {device: {"hand": {"70cm": 60.0}}}})
    band = type("Band", (), {"extra": {"rf_gain": "AMP=14"}})
    assert on(owrx, {}, [band])


RAW = {
    "devices": {
        "hackrf": {"match": {"driver": "hackrf"}},
        "blade": {"match": {"driver": "bladerf"}},
        "rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
    },
    "stations": {
        "planes": {"device": "hackrf", "run": "decoder", "decoder": "readsb", "freq": "1090M",
                   "amp": True},
        "listen": {"device": "hackrf", "run": "openwebrx", "profiles": ["70cm"],
                   "autostart": False},
        "ships": {"device": "rtl", "run": "decoder", "decoder": "ais-catcher", "freq": "162M",
                  "amp": True},
    },
}


@pytest.fixture
def box(tmp_path):
    m = Manager(cfg.parse(RAW), SimulatedBackend(DEMO_DEVICES), Settings(demo=True),
                Supervisor(LeaseManager(), backoff=(0.01,)))  # fmt: skip
    m.gain_store = gainstore.Store(tmp_path / "tuning.json")
    yield m
    m.shutdown()


def test_a_transmission_far_away_pauses_a_hackrf_with_its_amplifier_on(box):
    guard = txguard.TxGuard(box, txguard.GuardConfig(guard=5_000_000))
    box.start_station("planes")
    box.start_station("ships")
    out = guard.begin(145_500_000, device="blade", seconds=30)
    assert out["paused"] == {"planes": rxamp.WHY}  # an RTL-SDR has no such amplifier
    assert box.supervisor.get("planes").state == "stopped"
    assert guard.end()["resumed"] == ["planes"]
    assert wait_for(lambda: box.supervisor.get("planes").state in txguard.RUNNING)


def test_a_gain_set_by_hand_in_openwebrx_counts_too(box):
    guard = txguard.TxGuard(box, txguard.GuardConfig(guard=5_000_000))
    box.start_station("listen")
    assert guard.begin(FAR, device="blade", seconds=30)["paused"] == {}
    guard.end()
    with box.gain_store.edit() as data:
        data["openwebrx"] = {"sdrbox-hackrf": {"ours": {}, "hand": {"70cm": "AMP=14,LNA=8"}}}
    assert guard.begin(FAR, device="blade", seconds=30)["paused"] == {"listen": rxamp.WHY}


def test_a_station_near_the_frequency_keeps_its_own_reason(box):
    risk = txguard.at_risk(box, txguard.GuardConfig(), 1_090_000_000)
    assert risk["planes"].startswith("listens ")


def test_a_box_without_the_gain_page_reads_the_file_alone(box):
    del box.gain_store
    assert rxamp.listening(box, box.config.stations.values()) == {"planes": rxamp.WHY}

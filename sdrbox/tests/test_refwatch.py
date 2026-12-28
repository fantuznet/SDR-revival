"""A radio on USB that answers nothing (refwatch.py), with a made-up USB bus.

No real radio is involved: what an Airspy R2 does without its 10 MHz is taken from its
firmware's source, and the answers of Linux from its documentation.
"""

import errno
import io
import itertools
import os
from dataclasses import replace
from types import SimpleNamespace

import pytest
from sdrbox.autopilot import (
    EXTRA_TRIES,
    RETRY,
    TRIES,
    Autopilot,
    AutopilotExtension,
    RuleError,
    Settings,
    parse_settings,
)
from sdrbox.commands import Settings as CmdSettings
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.refwatch import OWNER, RESET_WAITS, WELL, RefWatch, cmd_usb_reset, make_extension
from sdrbox.supervisor import Job, Supervisor
from sdrbox.txguard import GuardConfig, TxGuard
from sdrbox.web import create_app

from sdrbox import bodnar, health, origin, oscompat, usbport
from sdrbox import config as cfg

pytestmark = pytest.mark.skipif(oscompat.WINDOWS, reason="Linux only: other systems do not ask")

AIRSPY = "a74068c82f531693"
HACKRF = "0000000000000000457863c82f3a2b4f"
IDS = {"airspy": ("1d50", "60a1"), "hackrf": ("1d50", "6089"), "rtlsdr": ("0bda", "2838")}
BASE = {
    "devices": {
        "airspy": {"match": {"driver": "airspy"}, "clock": "external"},
        "hackrf": {"match": {"driver": "hackrf"}, "clock": "external"},
        "rtl": {"match": {"driver": "rtlsdr"}},
    },
    "stations": {
        "band-2m": {"device": "airspy", "run": "free"},
        "sonde": {"device": "airspy", "run": "free", "autostart": False},
        "sweep": {"device": "hackrf", "run": "free"},
        "watch": {"device": "rtl", "run": "free"},
    },
}


class Clock:
    def __init__(self, t=1_790_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Bus:
    """The USB bus: what sysfs shows, what answers, and what SoapySDR would list."""

    def __init__(self, root, clock):
        self.sys, self.dev, self.proc = root / "sys", root / "dev", root / "proc"
        self.clock = clock
        for d in (self.sys, self.dev, self.proc, root / "drivers" / "usbfs"):
            d.mkdir(parents=True)
        self.usbfs = root / "drivers" / "usbfs"
        self.radios: dict[str, dict] = {}
        self.count = 0
        self.asked: list[str] = []
        self.resets: list[str] = []
        self.reset_helps = False
        self.drops = False  # a reset without an answer takes the radio off the bus

    def plug(self, kind, serial, port):
        self.count += 1
        self.radios[kind] = {
            "port": port, "serial": serial, "num": self.count, "at": self.clock(), "alive": True,
        }  # fmt: skip
        d = self.sys / port
        d.mkdir()
        vid, pid = IDS[kind]
        said = f"AIRSPY SN:{serial.upper()}" if kind == "airspy" else serial
        for name, text in {
            "idVendor": vid, "idProduct": pid, "serial": said, "busnum": "1",
            "devnum": str(self.count),
        }.items():  # fmt: skip
            (d / name).write_text(text + "\n")
        (d / "power").mkdir()
        (self.sys / f"{port}:1.0").mkdir()
        self.tick()

    def unplug(self, kind):
        r = self.radios.pop(kind)
        self.close(kind, r["port"])
        for p in sorted((self.sys / r["port"]).rglob("*"), reverse=True):
            p.rmdir() if p.is_dir() else p.unlink()
        (self.sys / r["port"]).rmdir()
        (self.sys / f"{r['port']}:1.0").rmdir()

    def tick(self):
        for r in self.radios.values():
            ms = str(round((self.clock() - r["at"]) * 1000))
            (self.sys / r["port"] / "power" / "connected_duration").write_text(ms)

    def open(self, kind, program="sdrpp", pid=4242):
        """A program takes the radio, as Linux shows it."""
        r = self.radios[kind]
        (self.sys / f"{r['port']}:1.0" / "driver").symlink_to(self.usbfs)
        fds = self.proc / str(pid) / "fd"
        fds.mkdir(parents=True, exist_ok=True)
        (self.proc / str(pid) / "comm").write_text(program + "\n")
        (fds / "7").symlink_to(f"/dev/bus/usb/001/{r['num']:03d}")

    def close(self, kind, port=None, pid=4242):
        port = port or self.radios[kind]["port"]
        (self.sys / f"{port}:1.0" / "driver").unlink(missing_ok=True)
        (self.proc / str(pid) / "fd" / "7").unlink(missing_ok=True)

    def _of(self, path):
        return next((r for r in self.radios.values() if path.name == f"{r['num']:03d}"), None)

    def ask(self, path):
        r = self._of(path)
        self.asked.append(path.name)
        return None if r is None else r["alive"]

    def reset(self, path):
        r = self._of(path)
        self.resets.append(r["port"])
        if self.reset_helps:
            r["alive"] = True
            return ""
        if self.drops:
            self.unplug(next(k for k, v in self.radios.items() if v is r))
        return "the device did not come back after the reset (No such device)"


class Backend(SimulatedBackend):
    """SoapySDR lists an Airspy only when it answers."""

    def __init__(self, bus):
        super().__init__()
        self.bus = bus
        self.looks = 0

    def enumerate(self):
        self.looks += 1
        return [
            Device(kind, r["serial"], kind)
            for kind, r in self.bus.radios.items()
            if r["alive"] or kind != "airspy"
        ]


class ClockRef:
    """What refwatch needs of clockref.ClockExtension."""

    def __init__(self):
        self.gpsdo_conf = bodnar.parse_conf(None)
        self.reading = None
        self.rows = []
        self.cache = SimpleNamespace(find=lambda kind, serial: self.reading)

    def gnss(self):
        return {"bodnar": self.rows}


class Box:
    def __init__(self, tmp_path, settings=None, extra=None, power=False):
        self.clock = Clock()
        self.bus = Bus(tmp_path, self.clock)
        self.bus.plug("airspy", AIRSPY, "1-4")
        self.bus.plug("hackrf", HACKRF, "1-3.1")
        self.bus.plug("rtlsdr", "00000001", "1-3.2")
        self.backend = Backend(self.bus)
        self.m = Manager(
            cfg.parse({**BASE, **(extra or {})}),
            self.backend,
            CmdSettings(demo=True),
            supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
        )
        self.m.clock_reference = self.ref = ClockRef()
        self.pilot = Autopilot(self.m, settings or Settings(), clock=self.clock)
        AutopilotExtension(self.pilot).attach(self.m)
        self.w = RefWatch(
            self.m, power=power, sysfs=self.bus.sys, dev=self.bus.dev, proc=self.bus.proc,
            now=self.clock, ask=self.bus.ask, reset=self.bus.reset, settle=0,
        )  # fmt: skip
        self.w.attach(self.m)
        self.m.autostart()
        self.go(10)

    def go(self, seconds=10, step=None):
        """Time passes: a look every ten seconds (every minute or two in a long time,
        to keep the test short), and the recovery after each."""
        step = step or (10 if seconds <= 600 else 60 if seconds <= 12 * 3600 else 120)
        for _ in range(max(1, round(seconds / step))):
            self.clock.t += step
            self.bus.tick()
            self.w.look()
            self.pilot.recover()

    def fail(self, station, last="airspy_open() failed"):
        """The supervisor gave this station up."""
        self.m.supervisor.stop(station)
        st = self.m.station(station)
        key = self.w.seen[st.device].key
        job = Job(name=station, device=key, argv=["decoder"], state="failed")
        job.log.extend([last, "exited with 1; restart 5 in 30s", "gave up after 5 restarts"])
        self.m.supervisor._jobs[station] = job
        return job

    def lose_10_mhz(self):
        self.bus.radios["airspy"]["alive"] = False
        return self.fail("band-2m", "no samples from the radio")

    def dev(self, name="airspy"):
        return next(d for d in self.m.snapshot()["devices"] if d["name"] == name)

    def rows(self):
        return {(r.device, r.check): r for r in health.check(self.m)}

    def events(self):
        return [e["data"]["event"] for e in self.m.feed if "event" in e["data"]]


@pytest.fixture
def box(tmp_path):
    b = Box(tmp_path)
    yield b
    b.m.shutdown()


@pytest.fixture
def make(tmp_path):
    made = []

    def build(**kw):
        made.append(Box(tmp_path, **kw))
        return made[-1]

    yield build
    for b in made:
        b.m.shutdown()


# -- it notices, and says why ------------------------------------------------------


def test_radios_that_answer_are_left_alone(box):
    box.go(60)
    assert box.m.silent == {} and box.m.holders == {} and box.bus.resets == []
    assert box.dev()["present"] and not box.dev()["silent"] and box.dev()["trouble"] is None
    looks = box.backend.looks
    box.go(600)
    assert box.backend.looks == looks  # no radio is opened to find out (issue 117)
    assert box.events() == []


def test_airspy_without_its_10_mhz_is_named_with_reason_and_remedy(box):
    since = box.clock.t
    box.ref.reading = {"state": "external", "checked": since}
    job = box.lose_10_mhz()
    box.go(10)
    assert not box.m.silent  # one look without an answer can be chance
    box.go(10)
    text = box.m.silent["airspy"]
    assert text.startswith("On USB, but no answer since ")
    assert "runs from its 10 MHz input and stands still without it" in text
    assert "unplug the radio's USB cable and plug it in again" in text
    assert "On the same clock: hackrf." in text
    dev = box.dev()
    assert not dev["present"] and dev["silent"] and dev["problem"] == text
    row = box.rows()["airspy", "answers"]
    assert row.status == "FAIL" and row.detail == text
    assert box.m.health_due.is_set()  # the alert goes out now
    # the same line stands in the log of the station that failed, once
    box.go(300)
    assert sum("On USB, but no answer" in line for line in job.log) == 1
    # the other radio on this clock goes on, with other frequencies
    other = box.rows()["hackrf", "10 MHz"]
    assert other.status == "WARN" and "runs without it too" in other.detail
    assert box.events().count("radio-silent") == 1


@pytest.mark.parametrize(
    "reading, clock, words",
    [
        (None, "external", "Most likely its 10 MHz is gone"),
        ({"state": "crystal"}, "internal", "If it started on a 10 MHz input"),
        ({"state": "external", "checked": 1.0}, "external", "Most likely"),  # an old reading
    ],
)
def test_how_sure_the_reason_is(make, reading, clock, words):
    devices = {**BASE["devices"], "airspy": {"match": {"driver": "airspy"}, "clock": clock}}
    box = make(extra={"devices": devices})
    box.ref.reading = reading and {"checked": box.clock.t, **reading}
    box.lose_10_mhz()
    box.go(20)
    assert words in box.m.silent["airspy"]


def test_another_radio_that_hangs_gets_no_talk_of_10_mhz(box):
    box.bus.radios["rtlsdr"]["alive"] = False
    box.fail("watch")
    box.go(20)
    text = box.m.silent["rtl"]
    assert "10 MHz" not in text and "clock" not in text and "plug it in again" in text


def gps_clock(enabled=True, hz=10_000_000, n=1):
    outputs = [{"n": n, "enabled": enabled, "hz": hz, "text": ""}]
    return {"serial": "0C7B", "settings": {"outputs": outputs}, "status": {}}


@pytest.mark.parametrize(
    "rows, state, words",
    [
        ([], "", "not on this box's USB"),  # it runs from a power bank
        ([gps_clock()], "on", "look at the cable"),
        ([gps_clock(enabled=False)], "off", "does not give 10 MHz"),
        ([gps_clock(hz=20_000_000)], "off", "does not give 10 MHz"),
        ([gps_clock(enabled=None)], "", "Check the GPS clock"),
        ([gps_clock(), gps_clock()], "", "Check the GPS clock"),
    ],
)
def test_what_the_gps_clock_says(box, rows, state, words):
    box.ref.gpsdo_conf = bodnar.parse_conf({"feeds": {1: ["airspy", "hackrf"]}})
    box.ref.rows = rows
    assert box.w.reference("airspy")[0] == state
    box.lose_10_mhz()
    box.go(20)
    assert words in box.m.silent["airspy"]


def test_a_planned_pass_is_named_and_warned_of(box):
    from datetime import UTC, datetime

    def run(at, device="airspy"):
        start = datetime.fromtimestamp(at, UTC).isoformat()
        return {"device": device, "start": start, "satellite": "METEOR-M2 4",
                "label": "", "schedule": "meteor"}  # fmt: skip

    at = box.clock.t + 3 * 3600
    runs = [run(box.clock.t + 600, "hackrf"), run(at), run(at + 6000)]
    box.m.scheduler = SimpleNamespace(
        upcoming=lambda hours: {"runs": runs}, held=list, holds=lambda device: None
    )
    assert box.w.next_pass("airspy") == ("METEOR-M2 4", at)
    box.lose_10_mhz()
    box.go(20)
    assert "Planned on it: METEOR-M2 4 at " in box.m.silent["airspy"]
    assert ("airspy", "next pass") not in box.rows()
    box.clock.t = at - 1800
    row = box.rows()["airspy", "next pass"]
    assert row.status == "FAIL" and "will be missed" in row.detail


def test_nothing_is_asked_during_a_transmission(box):
    guard = TxGuard(box.m, GuardConfig())
    guard.session = object()
    box.bus.asked.clear()
    box.lose_10_mhz()
    box.go(60)
    assert box.bus.asked == [] and box.m.silent == {}
    guard.session = None
    box.go(20)
    assert "airspy" in box.m.silent


def test_no_access_is_no_verdict(box, monkeypatch):
    monkeypatch.setattr(box.w, "ask", lambda path: None)
    box.fail("band-2m")
    box.go(100)
    assert box.m.silent == {}


# -- a radio another program has ---------------------------------------------------


def test_a_radio_open_elsewhere_names_the_program_and_is_not_asked(box):
    box.fail("band-2m", "airspy_open() failed: AIRSPY_ERROR_BUSY")
    box.bus.open("airspy")
    box.bus.asked.clear()
    box.go(10)
    assert box.m.holders == {}  # SoapySDR looks for a moment too
    box.go(10)
    assert box.m.holders == {"airspy": "sdrpp (pid 4242)"}
    trouble = "band-2m failed: airspy_open() failed: AIRSPY_ERROR_BUSY. sdrpp (pid 4242) has the radio open"
    assert box.dev()["trouble"] == trouble and box.dev()["present"]
    assert box.rows()["airspy", "job"].detail == trouble
    assert "001" not in box.bus.asked
    # its tries are not used up as long as the program has it
    box.go(24 * 3600)
    assert box.pilot.recovering["band-2m"].attempts == 0
    assert box.m.supervisor.get("band-2m").state == "failed"
    box.bus.close("airspy")
    box.go(20)
    assert box.m.holders == {} and box.m.supervisor.get("band-2m").state != "failed"


def test_a_program_of_another_user_has_no_name(box):
    box.fail("band-2m")
    box.bus.open("airspy", pid=77)
    (box.bus.proc / "77" / "fd" / "7").unlink()  # not visible to us
    box.go(20)
    assert box.dev()["trouble"].endswith("Another program has the radio open")


# -- back again --------------------------------------------------------------------


def test_stations_go_on_when_the_radio_is_plugged_in_again(box):
    box.lose_10_mhz()
    box.go(7 * 3600)  # a night: no try is wasted on it
    assert box.pilot.recovering["band-2m"].starts == 0
    assert box.m.supervisor.get("band-2m").state == "failed"
    box.bus.unplug("airspy")
    box.go(20)
    assert box.m.silent == {} and not box.dev()["present"] and not box.dev()["silent"]
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(20)
    assert box.dev()["active"] == "band-2m" and box.m.silent == {}
    assert "radio-back" in box.events()


def test_a_job_from_a_radios_menu_and_a_network_watch_go_on_too(box):
    """They are no stations of the file: netwatch.py starts netwatch@airspy this way."""
    st = replace(box.m.station("sonde"), name="netwatch@airspy")
    box.m.stop_station("band-2m")
    box.m.start_quick(st)
    box.bus.radios["airspy"]["alive"] = False
    box.fail("netwatch@airspy")
    box.go(1800)
    box.bus.unplug("airspy")
    box.go(10)
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(20)
    assert box.dev()["active"] == "netwatch@airspy"


def test_a_quick_replug_between_two_looks_is_seen(box):
    box.lose_10_mhz()
    box.go(3600)
    box.bus.unplug("airspy")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(20)
    assert box.dev()["active"] == "band-2m"


def test_a_station_stopped_by_hand_stays_stopped(box):
    box.m.stop_station("band-2m")
    box.bus.radios["airspy"]["alive"] = False
    box.go(600)
    assert "airspy" in box.m.silent
    box.bus.unplug("airspy")
    box.go(10)
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(600)
    assert box.m.silent == {} and box.dev()["present"] and box.dev()["active"] is None


def test_plugged_in_again_and_taken_by_another_program(box):
    box.lose_10_mhz()
    box.go(600)
    box.bus.unplug("airspy")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.bus.open("airspy")
    box.go(600)
    assert box.m.supervisor.get("band-2m").state == "failed"
    assert "sdrpp (pid 4242)" in box.dev()["trouble"]


def test_a_radio_missing_at_boot_starts_when_it_comes(box):
    box.bus.unplug("hackrf")
    box.fail("sweep")
    box.go(3 * 3600)
    assert box.pilot.recovering["sweep"].attempts > 2
    assert box.pilot.recovering["sweep"].starts == 0  # a look is no start
    box.bus.plug("hackrf", HACKRF, "1-3.1")
    box.go(20)
    assert box.dev("hackrf")["active"] == "sweep"


# -- a limited number of tries (Max, 26 December 2026) -------------------------------


def test_settings_for_the_tries():
    s = parse_settings({"tries": 4, "usb_reset": True})
    assert s.tries == 4 and s.usb_reset == 3
    assert parse_settings({}).usb_reset == 0 and parse_settings({}).tries == TRIES == 10
    assert parse_settings({"usb_reset": 5}).usb_reset == 5
    for bad in (
        {"tries": 0},
        {"tries": True},
        {"tries": "3"},
        {"usb_reset": -1},
        {"usb_reset": 11},
    ):
        with pytest.raises(RuleError, match="a number from"):
            parse_settings(bad)


def dies_at_once(box, monkeypatch):
    """Every start of band-2m fails within the supervisor's quick tries."""
    starts = []

    def start(name, device):
        starts.append(box.clock.t)
        box.fail(name, "decoder crashed")
        return True

    monkeypatch.setattr(box.m, "recover_station", start)
    return starts


def test_a_station_that_keeps_failing_is_given_up(box, monkeypatch):
    starts = dies_at_once(box, monkeypatch)
    box.fail("band-2m")
    box.go(3 * 24 * 3600)
    assert len(starts) == TRIES
    waits = [b - a for a, b in itertools.pairwise(starts)]
    assert waits == sorted(waits) and max(waits) <= RETRY[-1] + 240
    (rec,) = box.pilot.status()["recovering"]
    assert rec["gave_up"] and rec["next_at"] is None
    row = box.rows()["airspy", "recovery"]
    assert row.status == "FAIL" and "gave up after 10 tries" in row.detail
    assert box.events().count("recovery-gave-up") == 1  # one alert, not one per hour
    # a person says so: all tries again
    box.pilot.retry_now("band-2m")
    box.go(24 * 3600)
    assert len(starts) == 2 * TRIES


def test_a_radio_that_comes_and_goes_is_not_started_for_ever(box, monkeypatch):
    starts = dies_at_once(box, monkeypatch)
    box.fail("band-2m")
    box.go(10)
    for _ in range(6 * 24):  # a day, off and on every ten minutes
        box.bus.unplug("airspy")
        box.go(60, step=60)
        box.bus.plug("airspy", AIRSPY, "1-4")
        box.go(540, step=60)
    assert len(starts) == TRIES + EXTRA_TRIES
    assert box.pilot.recovering["band-2m"].gave_up


def test_a_station_that_lives_ten_minutes_keeps_its_count(box, monkeypatch):
    real = box.m.recover_station
    starts = []

    def start(name, device):
        starts.append(name)
        return real(name, device)

    monkeypatch.setattr(box.m, "recover_station", start)
    for _ in range(3 * 24 * 4):
        if box.dev()["active"]:
            box.fail("band-2m")
        box.go(900)
    assert len(starts) == TRIES and box.pilot.recovering["band-2m"].gave_up


def test_half_an_hour_on_the_air_gives_all_tries_back(box):
    box.fail("band-2m")
    box.go(70)
    assert box.dev()["active"] == "band-2m"
    box.go(2000)
    box.fail("band-2m")
    box.go(10)
    assert box.pilot.recovering["band-2m"].starts == 0


# -- the USB reset -------------------------------------------------------------------


def test_no_reset_unless_it_is_switched_on(box):
    box.lose_10_mhz()
    box.go(48 * 3600)
    assert box.bus.resets == [] and box.w.limit == 0


def test_resets_grow_apart_stop_after_three_and_alert_once(make):
    box = make(settings=Settings(usb_reset=3))
    at = []
    real = box.w.reset
    box.w.reset = lambda path: at.append(box.clock.t) or real(path)
    box.lose_10_mhz()
    box.go(48 * 3600)
    assert len(at) == 3
    assert at[1] - at[0] >= RESET_WAITS[1] and at[2] - at[1] >= RESET_WAITS[2]
    row = box.rows()["airspy", "usb reset"]
    assert row.status == "FAIL" and row.detail.startswith("gave up after 3 tries")
    assert "3 USB resets did not help, no more will follow." in box.dev()["problem"]
    assert box.events().count("usb-reset-gave-up") == 1
    assert box.m.leases.holder(box.w.seen["airspy"].key) is None
    # Plugged in again it works, but the count stands until it has done so for a while.
    box.bus.unplug("airspy")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(60)
    assert box.dev()["active"] == "band-2m"
    assert box.w.seen["airspy"].resets == 3
    box.lose_10_mhz()
    box.go(48 * 3600)
    assert len(at) == 3
    box.bus.radios["airspy"]["alive"] = True
    box.go(WELL + 120)
    assert box.w.seen["airspy"].resets == 0 and ("airspy", "usb reset") not in box.rows()


def test_a_reset_that_helps_brings_the_station_back(make):
    box = make(settings=Settings(usb_reset=3))
    box.bus.reset_helps = True
    box.lose_10_mhz()
    box.go(120)
    assert len(box.bus.resets) == 1 and box.m.silent == {}
    assert box.dev()["active"] == "band-2m"


def test_no_reset_while_the_gps_clock_says_there_is_no_10_mhz(make):
    box = make(settings=Settings(usb_reset=3))
    box.ref.gpsdo_conf = bodnar.parse_conf({"feeds": {1: ["airspy"]}})
    box.ref.rows = [gps_clock(enabled=False)]
    box.lose_10_mhz()
    box.go(3600)
    assert box.bus.resets == []
    box.ref.rows = [gps_clock()]  # and it is back
    box.bus.reset_helps = True
    box.go(60)
    assert box.dev()["active"] == "band-2m"


def test_a_switched_port_is_better_than_a_reset(make):
    devices = {
        **BASE["devices"],
        "airspy": {"match": {"driver": "airspy"}, "power": {"hub": "1-1", "port": 2}},
    }
    box = make(settings=Settings(usb_reset=3), extra={"devices": devices}, power=True)
    box.lose_10_mhz()
    box.go(3600)
    assert box.bus.resets == []


def test_a_radio_that_leaves_the_bus_after_a_reset(make):
    box = make(settings=Settings(usb_reset=3))
    box.bus.drops = True
    box.lose_10_mhz()
    box.go(3600)
    assert len(box.bus.resets) == 1
    assert box.dev()["silent"] and box.dev()["problem"].startswith("Left the USB after a reset")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(30)
    assert box.dev()["active"] == "band-2m"


def test_the_switch_and_the_button(tmp_path, box):
    # Not at the top: tests_ui takes the box above, and the browser job has no httpx.
    from fastapi.testclient import TestClient

    pilot = box.pilot
    pilot.state_file = tmp_path / "autopilot.json"
    app = create_app(
        box.m, autostart=False, health_interval=3600, extensions=[AutopilotExtension(pilot), box.w]
    )
    h = {"X-Sdrbox": "1"}
    with TestClient(app) as c:
        assert c.get("/api/autopilot").json()["usb_reset"] == 0
        assert c.post("/api/autopilot", json={"usb_reset": 3}, headers=h).status_code == 400
        assert (
            c.post("/api/autopilot", json={"usb_reset": True}, headers=h).json()["usb_reset"] == 3
        )
        assert Autopilot(box.m, state_file=pilot.state_file).usb_resets == 3
        assert (
            c.post("/api/autopilot", json={"usb_reset": False}, headers=h).json()["usb_reset"] == 0
        )
        url = "/api/devices/{}/usb-reset"
        assert c.post(url.format("nothing"), headers=h).status_code == 404
        box.lose_10_mhz()
        box.go(20)
        r = c.post(url.format("airspy"), headers=h).json()
        assert not r["ok"] and "unplug the radio's USB cable" in r["text"]
        assert "1 USB reset did not help." in box.m.silent["airspy"]
        box.bus.reset_helps = True
        assert c.post(url.format("airspy"), headers=h).json()["ok"]
        box.go(10)
        assert box.dev()["active"] == "band-2m"
        # Never under a program that has it, nor during a transmission.
        box.bus.open("airspy", "airspy_rx")
        r = c.post(url.format("airspy"), headers=h)
        assert r.status_code == 409 and "airspy_rx (pid 4242)" in r.json()["detail"]
        box.bus.close("airspy")
        r = c.post(url.format("airspy"), headers=h)
        assert r.status_code == 409 and "band-2m" in r.json()["detail"]
        guard = TxGuard(box.m, GuardConfig())
        guard.session = object()
        assert c.post(url.format("rtl"), headers=h).status_code == 409
        guard.session = None
        box.bus.unplug("hackrf")
        assert "plug it in" in c.post(url.format("hackrf"), headers=h).json()["detail"]
    assert len(box.bus.resets) == 2
    assert OWNER not in {x.owner for x in box.m.leases.all().values()}


def test_a_hung_radio_cannot_be_started_and_says_why(box):
    box.lose_10_mhz()
    box.m.refresh()
    box.go(20)
    from sdrbox.manager import StationError

    with pytest.raises(StationError, match="no answer since"):
        box.m.start_station("band-2m")


def test_radios_that_cannot_be_told_apart_are_left_alone(box):
    box.bus.radios["other"] = None
    del box.bus.radios["other"]
    d = box.bus.sys / "1-9"
    d.mkdir()
    for name, text in {"idVendor": "1d50", "idProduct": "60a1", "serial": "AIRSPY SN:" + "0" * 16,
                       "busnum": "1", "devnum": "99"}.items():  # fmt: skip
        (d / name).write_text(text)
    box.lose_10_mhz()
    box.go(20)
    assert "airspy" in box.m.silent  # its serial is known from before
    box.w.seen["airspy"].serial = ""
    box.m.refresh()
    assert box.w._entry("airspy", box.m.resolved["airspy"], []) is None
    from sdrbox import firmware as fw

    assert box.w._entry("airspy", box.m.resolved["airspy"], fw.usb_devices(box.bus.sys)) is False


def test_only_real_radios_are_watched(box):
    args = SimpleNamespace(auto_power_cycle=True)
    assert make_extension(args, None, box.m) is None  # the demo
    real = SimpleNamespace(settings=SimpleNamespace(demo=False), backend=None)
    assert make_extension(args, None, real).power is True


def test_the_clock_panel_and_the_fleet_show_it(tmp_path, box):
    from sdrbox.clockref import Cache, ClockExtension
    from sdrbox.fleet import tidy
    from sdrbox.fleetnode import Reporter
    from sdrbox.gpsdo import GpsdTarget

    clock = ClockExtension(
        box.m, GpsdTarget(enabled=False), cache=Cache([tmp_path / "c.json"]), simulated=False,
        watch=False, sysfs=box.bus.sys, pps_root=tmp_path, now=box.clock, bodnar_reader=list,
    )  # fmt: skip
    box.lose_10_mhz()
    box.fail("sweep", "hackrf_open() failed")
    box.bus.open("hackrf")
    box.go(20)
    row = {d["name"]: d for d in clock.view()["devices"]}["airspy"]
    assert row["watch"]["silent"].startswith("On USB, but no answer")
    assert (
        row["watch"]["reset_limit"] == 0 and row["reading"]["why_old"] == "does not answer on USB"
    )
    assert "airspy" not in clock._unread()  # no vendor tool is run on it
    radios = tidy(Reporter(box.m, lambda: {}).report())["radios"]
    airspy, hackrf, _ = radios
    assert airspy["silent"] and "plug it in again" in airspy["problem"]
    assert not hackrf["silent"] and "sdrpp (pid 4242) has the radio open" in hackrf["trouble"]


@pytest.mark.parametrize("kind", ["airspy", "hackrf"])
def test_sdrbox_clock_notes_a_radio_that_does_not_answer(tmp_path, box, kind):
    from sdrbox.clockref import Cache, cmd_clock

    box.bus.radios[kind]["alive"] = False
    out = io.StringIO()
    cmd_clock(
        SimpleNamespace(cached=True, json=False, no_gpsd=True, config=str(tmp_path / "none")),
        out,
        sysfs=box.bus.sys,
        pps_root=tmp_path,
        cache=Cache([tmp_path / "c.json"]),
        now=box.clock,
        bodnar_reader=list,
        ask=box.bus.ask,
    )
    text = out.getvalue()
    assert f"note: {kind}" in text and "is on USB but does not answer" in text
    assert "unplug" not in text
    assert ("loaded 10 MHz level" in text) == (kind == "airspy")
    if kind == "airspy":
        assert "note: airspy 2F531693" in text


# -- by hand, and the questions to Linux ------------------------------------------------


def test_command_line(tmp_path, box):
    conf = tmp_path / "stations.yaml"
    conf.write_text(
        "devices: {airspy: {match: {driver: airspy}}, sdr: {match: {driver: hackrf}}}\n"
    )

    def run(device="airspy"):
        out = io.StringIO()
        code = cmd_usb_reset(
            SimpleNamespace(config=str(conf), device=device), out, sysfs=box.bus.sys,
            dev=box.bus.dev, ask=box.bus.ask, reset=box.bus.reset, settle=0,
        )  # fmt: skip
        return code, out.getvalue()

    box.bus.radios["airspy"]["alive"] = False
    code, text = run()
    assert code == 1 and "did not answer before the reset, and did not answer after" in text
    assert "unplug the radio's USB cable" in text
    box.bus.reset_helps = True
    assert run() == (0, "airspy: did not answer before the reset, and answered after it\n")
    box.bus.open("airspy")
    code, text = run()
    assert code == 1 and "has airspy open" in text
    assert run("nothing")[0] == 2
    box.bus.unplug("hackrf")
    assert "not on USB" in run("sdr")[1]


@pytest.mark.parametrize(
    "error, answer",
    [
        (None, True),
        (errno.EPIPE, True),  # it refuses the question: alive
        (errno.ETIMEDOUT, False),
        (errno.EPROTO, False),
        (errno.ENODEV, None),
        (errno.EPERM, None),
    ],
)
def test_the_question_to_the_radio(tmp_path, error, answer):
    path = tmp_path / "007"
    path.write_bytes(b"")
    asked = []

    def ioctl(fd, request, arg):
        asked.append((request, arg.bRequestType, arg.bRequest, arg.wValue, arg.wLength))
        if error:
            raise OSError(error, os.strerror(error))

    assert usbport.answers(path, ioctl=ioctl) is answer
    # GET_DESCRIPTOR(device), as usb_control_msg sends it: _IOWR('U', 0, 24 bytes)
    assert asked == [(0xC0185500, 0x80, 6, 0x0100, 18)]
    assert usbport.answers(tmp_path / "gone", ioctl=ioctl) is None


def test_the_reset_ioctl(tmp_path):
    path = tmp_path / "007"
    path.write_bytes(b"")
    asked = []
    assert usbport.reset(path, ioctl=lambda fd, req, arg: asked.append(req)) == ""
    assert asked == [0x5514]

    def refused(fd, req, arg):
        raise OSError(errno.ENODEV, "No such device")

    assert "did not come back" in usbport.reset(path, ioctl=refused)
    assert "cannot open" in usbport.reset(tmp_path / "gone")
    with pytest.raises(ValueError):
        usbport.node("../1", "2")


# -- a radio that was away when a station should have got it back ----------------------


def lent(box, station="band-2m"):
    """Another station has the Airspy for a while; the radio is unplugged meanwhile."""
    box.m.start_station("sonde")
    assert box.m.supervisor.get(station).state == "stopped"
    box.bus.unplug("airspy")
    box.fail("sonde", "no samples from the radio")
    box.m.refresh()


def runs(box, station="band-2m"):
    job = box.m.supervisor.get(station)
    return job is not None and job.state == "held"


def test_after_a_planned_run_the_station_comes_back_with_the_radio(box):
    lent(box)
    said = box.m.finish_timed("sonde", "airspy", "band-2m")
    assert "failed with exit code" in said and "band-2m waits for airspy" in said
    assert box.m.owed == {"band-2m"} and not runs(box)
    box.go(120)
    assert "band-2m" in box.pilot.recovering and not runs(box)
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.go(40)
    assert runs(box) and box.m.owed == set()


@pytest.mark.parametrize("who", ["stop", "free", "start"])
def test_a_person_who_decided_otherwise_is_not_overruled(box, who):
    lent(box)
    box.m.finish_timed("sonde", "airspy", "band-2m")
    if who == "stop":
        box.m.stop_station("band-2m")
    box.bus.plug("airspy", AIRSPY, "1-4")
    box.m.refresh()
    if who == "free":
        box.m.free_device("airspy")
    if who == "start":
        with origin.by("person"):
            box.m.start_station("sonde")
        box.m.supervisor.stop("sonde")
    assert box.m.owed == set()
    box.go(120)
    assert not runs(box)

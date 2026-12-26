"""The beacon: one armed signal, sent again at set minutes, with a limit on everything.

No radio and no wait: the transmitter is a fake process and the test moves the clock.
"""

import json
import os
import signal
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.web import create_app
from test_txconsole import GOOD, RAW, FakeProc, audit, make, sdrdsp_env  # noqa: F401

from sdrbox import config as cfg
from sdrbox import gpsplace, txbeacon, txconsole

pytestmark = pytest.mark.checkout  # runs sdrdsp from the repository
pytest.importorskip("numpy")  # sdrdsp's --check needs it

T0 = datetime(2027, 1, 20, 12, 3, 20, tzinfo=UTC).timestamp()
MIN = 60.0
NOTICE = "OFCOM notification of 20 January 2027"


def at(hhmm, day=20):
    h, m = hhmm.split(":")
    return datetime(2027, 1, day, int(h), int(m), tzinfo=UTC).timestamp()


class Box:
    """A console with a clock that the test moves and transmitters that it ends."""

    def __init__(self, tmp_path, monkeypatch, beacon=None, raw=RAW, **kw):
        self.now, self.procs = T0, []
        monkeypatch.setattr(txbeacon, "local", lambda t: datetime.fromtimestamp(t, UTC))
        monkeypatch.setattr(txbeacon, "monotonic", lambda: self.now)
        monkeypatch.setattr(txbeacon.Beacon, "run", lambda self: None)  # step() by hand
        self.path = tmp_path
        self.m, self.guard, self.c = make(
            tmp_path,
            raw,
            {"audit_log": str(tmp_path / "audit.jsonl"), "beacon": beacon or {}},
            simulate=False,
            popen=lambda argv, **k: self.procs.append(FakeProc(argv, **k)) or self.procs[-1],
            clock=lambda: self.now,
            **kw,
        )
        real, seen = self.c._control, {}  # sdrdsp gives the same answer each time

        def control(argv, *rest):
            key = (*argv, self.c._place(), gpsplace.stamp())
            if key not in seen:
                seen[key] = real(argv, *rest)
            return seen[key]

        monkeypatch.setattr(self.c, "_control", control)

    def ask(self, request=GOOD, **plan):
        plan = {"present": True, "every": 10, **plan}
        armed = self.c.arm({**request, "beacon": plan}, "x")
        return self.c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")["beacon"]

    def step(self, when=None):
        if when is not None:
            self.now = when
        self.c.beacon.step()

    def finish(self, code=0):
        """The transmitter ends; wait until the console has written it down."""
        tx = self.c.current
        self.procs[-1].code = code
        assert wait_for(lambda: self.c.current is None and tx.ended is not None)

    def events(self, name):
        return [e for e in audit(self.path) if e["event"] == name]


def wait_for(cond):
    from helpers import wait_for as wait

    return wait(cond)


@pytest.fixture
def box(tmp_path, monkeypatch, sdrdsp_env):  # noqa: F811
    boxes = []

    def make_box(*a, **kw):
        boxes.append(Box(tmp_path, monkeypatch, *a, **kw))
        return boxes[-1]

    yield make_box
    for b in boxes:
        b.c.shutdown()


# -- the settings --------------------------------------------------------------


def test_off_without_a_section():
    assert txconsole.parse_section(None).beacon is None
    assert txconsole.parse_section({"beacon": False}).beacon is None
    b = txconsole.parse_section({"beacon": {}}).beacon
    assert b.hours == 2 and b.unattended == ""
    assert txconsole.parse_section({"beacon": True}).beacon == b
    b = txconsole.parse_section({"beacon": {"hours": 4, "unattended": NOTICE}}).beacon
    assert b.hours == 4 and b.unattended == NOTICE


@pytest.mark.parametrize(
    "raw,why",
    [
        ("yes please", "mapping"),
        ({"day": 1}, "unknown keys"),
        ({"hours": 5}, "0.5..4"),
        ({"hours": 0}, "0.5..4"),
        ({"hours": "x"}, "beacon"),
        ({"unattended": True}, "reference or the date"),
        ({"unattended": "  "}, "reference or the date"),
        ({"unattended": "a\nb"}, "reference or the date"),
    ],
)
def test_bad_settings(raw, why):
    with pytest.raises(cfg.ConfigError, match=why):
        txconsole.parse_section({"beacon": raw})


def test_a_beacon_is_refused_until_the_stations_file_allows_it(tmp_path, sdrdsp_env):  # noqa: F811
    _, _, c = make(tmp_path)
    with pytest.raises(txconsole.ConsoleError, match="tx_console: beacon") as exc:
        c.arm({**GOOD, "beacon": {"present": True, "every": 10}}, "x")
    assert exc.value.status == 403 and not c.armed
    assert audit(tmp_path)[-1]["event"] == "refused"
    st = c.state()
    assert st["beacon"] is None and st["beacon_rules"]["on"] is False
    c.arm(GOOD, "x")  # sending once is not affected
    assert c.state()["armed"]["beacon"] is None


# -- the minutes ---------------------------------------------------------------


def slot(now, every, minute=0, window=None):
    return txbeacon.next_slot(now, every, minute, window, lambda t: datetime.fromtimestamp(t, UTC))


def test_slots_follow_the_clock():
    assert slot(T0, 10) == at("12:10")
    assert slot(at("12:10"), 10) == at("12:10")
    assert slot(at("12:10") + 1, 10) == at("12:20")
    assert slot(T0, 10, 4) == at("12:04")
    assert slot(T0, 60, 2) == at("13:02")
    assert slot(T0, 1440) == at("00:00", 21)


def test_slots_keep_to_the_daily_hours():
    day = (8 * 60, 20 * 60)
    assert slot(T0, 30, 0, day) == at("12:30")
    assert slot(at("19:59"), 30, 0, day) == at("08:00", 21)
    night = (22 * 60, 6 * 60)
    assert slot(T0, 30, 0, night) == at("22:00")
    assert slot(at("23:40"), 30, 0, night) == at("00:00", 21)
    assert slot(at("05:31"), 30, 0, night) == at("22:00")
    # Hours that no slot of this beacon falls into.
    assert slot(T0, 360, 0, (60, 120)) is None


@pytest.mark.parametrize(
    "request_,plan,status,why",
    [
        (GOOD, {"every": 7}, 422, "every"),
        (GOOD, {"every": True}, 422, "every"),
        (GOOD, {"every": "x"}, 422, "every"),
        (GOOD, {"minute": 10}, 422, "minute"),
        (GOOD, {"minute": -1}, 422, "minute"),
        (GOOD, {"present": False}, 422, "stay at the station"),
        (GOOD, {"present": "yes"}, 422, "stay at the station"),
        (GOOD, {"hours": 3}, 422, "2 hours"),
        (GOOD, {"hours": float("nan")}, 422, "2 hours"),
        (GOOD, {"hours": 0.5, "every": 60}, 422, "before it ends"),
        (GOOD, {"unattended": True}, 403, "OFCOM"),
        ({**GOOD, "mode": "aprs", "freq": "144.8M"}, {"every": 5}, 422, "10 minutes"),
        ({**GOOD, "mode": "nbfm"}, {}, 422, "cw, aprs"),
        (
            {**GOOD, "text": "THE QUICK BROWN FOX JUMPS OVER THE DOG 0"},
            {"every": 2},
            422,
            "quarter",
        ),
    ],
)
def test_what_a_beacon_refuses(box, request_, plan, status, why):
    b = box()
    with pytest.raises(txconsole.ConsoleError, match=why) as exc:
        b.ask(request_, **plan)
    assert exc.value.status == status
    assert b.c.beacon is None and not b.procs
    assert b.events("refused") and not b.events("beacon")


def test_the_amplifier_stays_off(tmp_path, monkeypatch, sdrdsp_env):  # noqa: F811
    b = Box(tmp_path, monkeypatch)
    b.c.conf = txconsole.ConsoleConfig(
        allow_amp=True, audit_log=tmp_path / "audit.jsonl", beacon=txbeacon.BeaconConfig()
    )
    with pytest.raises(txconsole.ConsoleError, match="amplifier"):
        b.ask({**GOOD, "amp": True})


# -- calling and emergency frequencies -------------------------------------------


@pytest.mark.parametrize("who", [{}, {"present": False, "unattended": True}])
@pytest.mark.parametrize(
    "freq,mode,why",
    [
        ("432.2M", "cw", r"432\.2 MHz is a calling frequency in Switzerland \(SSB centre"),
        ("432.0505M", "cw", r"432\.05 MHz is a calling"),  # half of it on the CW centre
        ("432.298M", "cw", r"LO\) at 432\.198 MHz .* 432\.2 MHz is a calling"),
        ("145.5M", "cw", r"145\.5 MHz is an emergency"),  # and a calling one
        ("145.51M", "aprs", r"145\.5 MHz is an emerg"),  # beside it, too near for FM
        ("433.45M", "aprs", r"433\.45 MHz is a calling"),
        ("1297.5M", "cw", r"1297\.5 MHz is a calling"),
    ],
)
def test_a_beacon_keeps_off_calling_and_emergency_frequencies(box, freq, mode, why, who):
    b = box({"unattended": NOTICE})
    with pytest.raises(txconsole.ConsoleError, match=why) as exc:
        b.ask({**GOOD, "freq": freq, "mode": mode}, **who)
    assert exc.value.status == 422 and not b.c.armed and b.c.beacon is None
    assert "keeps off" in b.events("refused")[0]["reason"]


def test_an_emergency_frequency_of_the_country_alone(box):
    # 145.450 MHz is one in France and none in Switzerland.
    quiet = {**GOOD, "freq": "145.45M"}
    assert box().ask(quiet)["on"]
    raw = {**RAW, "location": {"lat": 46.194, "lon": 6.235}}  # Annemasse
    b = box(raw=raw)
    with pytest.raises(
        txconsole.ConsoleError, match=r"145\.45 MHz is an emergency frequency in Fra"
    ):
        b.ask(quiet)


@pytest.mark.parametrize(
    "freq,mode", [("144.8M", "aprs"), ("145.4875M", "aprs"), ("144.41M", "cw")]
)
def test_a_beacon_may_use_the_rest(box, freq, mode):
    """APRS on its own channel, the FM channel next to the calling one, a beacon segment."""
    assert box().ask({**GOOD, "freq": freq, "mode": mode})["on"]


def altered(b, change):
    """sdrdsp tx-bands with another list of channels from now on."""
    real = b.c._control

    def control(argv, *rest):
        res = real(argv, *rest)
        if argv[-1] != "tx-bands":
            return res
        data = json.loads(res.stdout)
        change(data)
        return txconsole.ProcessOutput(0, json.dumps(data), "")

    b.c._control = control


def test_a_frequency_that_becomes_a_calling_one_ends_the_beacon(box):
    b = box()
    b.ask()
    b.step(at("12:10"))
    b.finish()
    row = {"freq": 432_500_000, "low": 432_493_750, "high": 432_506_250, "name": "New channel",
           "mode": "fm", "kind": "emergency", "country": "Switzerland"}  # fmt: skip
    altered(b, lambda data: data["channels"].append(row))
    b.step(at("12:20"))
    st = b.c.state()["beacon"]
    assert len(b.procs) == 1 and not st["on"] and st["sent"] == 1
    assert "432.5 MHz is an emergency frequency in Switzerland (New channel)" in st["ended_why"]
    assert [r.status for check in b.m.health_checks for r in check()] == ["WARN"]


GOOD_ROW = {"freq": 145_500_000, "low": 145_493_750, "high": 145_506_250, "name": "FM calling",
            "mode": "fm", "kind": "calling", "country": "Switzerland"}  # fmt: skip


@pytest.mark.parametrize(
    "channels",
    [
        None,  # an older sdrdsp says nothing
        [],
        {},
        "145.5M",
        [GOOD_ROW, None],
        [{**GOOD_ROW, "freq": "145.5M"}],
        [{**GOOD_ROW, "freq": True}],
        [{**GOOD_ROW, "low": 145_600_000}],
        [{**GOOD_ROW, "high": 145_400_000}],
        [{**GOOD_ROW, "kind": "chat"}],
        [{**GOOD_ROW, "kind": ["calling"]}],
        [{**GOOD_ROW, "name": ""}],
        [{**GOOD_ROW, "name": "x" * 1000}],
        [{**GOOD_ROW, "country": None}],
        [GOOD_ROW] * (txbeacon.CHANNELS_MAX + 1),
    ],
)
def test_without_a_sound_list_no_beacon(box, channels):
    def change(data):
        data.pop("channels") if channels is None else data.update(channels=channels)

    b = box({"unattended": NOTICE})
    running = b.ask()
    assert running["on"]
    altered(b, change)
    b.step(at("12:10"))  # before a firing
    assert not b.procs and "update sdrdsp" in b.c.state()["beacon"]["ended_why"]
    for who in ({}, {"present": False, "unattended": True}):  # and when arming
        with pytest.raises(txconsole.ConsoleError, match="update sdrdsp"):
            b.ask(**who)
    # A person at the radio may still send once, and is told what cannot be checked.
    armed = b.c.arm(GOOD, "x")
    assert armed["beacon"] is None and "check it yourself" in armed["warning"]


def test_a_person_may_call_on_a_calling_frequency(box):
    b = box()
    assert b.c.arm({**GOOD, "freq": "432.2M"}, "x")["warning"] is None
    assert b.c.state()["armed"]["warning"] is None


def test_a_person_is_warned_on_an_emergency_frequency(box):
    b = box()
    armed = b.c.arm({**GOOD, "freq": "145.5M", "mode": "nbfm"}, "x")
    assert "145.5 MHz is an emergency frequency in Switzerland" in armed["warning"]
    assert b.c.state()["armed"]["warning"] == armed["warning"]
    assert b.events("armed")[0]["warning"] == armed["warning"]
    b.c.fire({"arm_id": armed["arm_id"], "confirm": armed["confirm"]}, "x")
    assert len(b.procs) == 1


@pytest.mark.parametrize("freq", ["121.5M", "156.8M", "161.3M", "243M", "406M", "2182k"])
def test_frequencies_of_other_services_are_refused_to_everybody(box, freq):
    b = box()
    with pytest.raises(txconsole.ConsoleError, match="not inside one allowed band") as exc:
        b.c.arm({**GOOD, "freq": freq}, "x")
    assert exc.value.status == 422 and not b.c.armed
    with pytest.raises(txconsole.ConsoleError, match="not inside one allowed band"):
        b.ask({**GOOD, "freq": freq})


# -- a run ---------------------------------------------------------------------


def test_it_sends_at_each_slot_and_ends_by_itself(box):
    b = box()
    view = b.ask(minute=1, hours=1)
    assert view["next"] == at("12:11") and view["until"] == T0 + 3600
    assert view["on"] and view["sent"] == 0 and not b.procs  # nothing goes out at once
    b.step(at("12:11") - 0.5)
    assert not b.procs
    b.step(at("12:11"))
    assert len(b.procs) == 1 and b.c.current is not None
    assert "432500000" in b.procs[0].argv and "HB9GUS" in b.procs[0].argv
    b.step(at("12:11") + 5)  # still on air: nothing starts beside it
    assert len(b.procs) == 1
    b.finish()
    b.step(at("12:12"))
    assert b.c.state()["beacon"]["next"] == at("12:21")
    for when in ("12:21", "12:31", "12:41", "12:51", "13:01"):
        b.step(at(when))
        b.finish()
    b.step(T0 + 3601)
    st = b.c.state()["beacon"]
    assert not st["on"] and st["sent"] == 6 and "time is up" in st["ended_why"]
    b.step(at("13:11"))
    assert len(b.procs) == 6 and b.guard.session is None
    fires = b.events("fire")
    assert len(fires) == 6 and {f["client"] for f in fires} == {"beacon"}
    assert b.events("beacon")[0]["every"] == 10
    assert b.events("beacon-ended")[0]["sent"] == 6


def test_stop_ends_the_beacon_and_what_is_on_air(box):
    b = box()
    b.ask()
    b.step(at("12:10"))
    assert b.c.stop("x")["beacon"] is False
    assert b.procs[0].signals[0] == signal.SIGINT
    b.finish(-2)
    b.step(at("12:20"))
    assert len(b.procs) == 1 and not b.c.state()["beacon"]["on"]
    assert "stopped by hand" in b.events("beacon-ended")[0]["reason"]


def test_stop_between_two_transmissions(box):
    b = box()
    b.ask()
    got = b.c.stop("x")
    assert got == {"on_air": False, "beacon": False}
    b.step(at("12:10"))
    assert not b.procs


def test_stop_while_the_next_transmission_is_checked(box, monkeypatch):
    b = box()
    b.ask()
    real = b.c._check

    def check(*a, **k):
        b.c.stop("x")
        return real(*a, **k)

    monkeypatch.setattr(b.c, "_check", check)
    b.step(at("12:10"))
    assert not b.procs and b.guard.session is None


def test_sdrbox_stopping_ends_it(box):
    b = box()
    b.ask()
    b.guard.stop()
    assert not b.c.state()["beacon"]["on"]
    assert "sdrbox" in b.events("beacon-ended")[0]["reason"]


def test_turning_tx_off_ends_it(box, tmp_path):
    b = box(allow_tx=False)
    b.c.switch.write_text("")
    b.ask()
    b.c.switch.unlink()  # sudo sdrbox tx off
    b.step(at("12:10"))
    st = b.c.state()["beacon"]
    assert not b.procs and not st["on"] and "TX is off" in st["ended_why"]
    # Somebody wanted this: nothing to warn about.
    assert [r for check in b.m.health_checks for r in check()] == []


def test_turning_tx_off_stops_a_beacon_on_the_air(box):
    b = box(allow_tx=False)
    b.c.switch.write_text("")
    first = datetime.fromtimestamp(b.ask()["next"], UTC)
    b.step(first.timestamp())
    tx = b.c.current
    assert tx and tx.stop_reason is None
    b.c.switch.unlink()
    assert wait_for(lambda: b.c.current is None)
    st = b.c.state()["beacon"]
    assert "switched off" in tx.stop_reason and not st["on"] and "switched off" in st["ended_why"]
    assert [r for check in b.m.health_checks for r in check()] == []


def test_another_callsign_than_the_confirmed_one_ends_it(box):
    b = box()
    b.ask()
    b.m.config.sections["licence"] = {"country": "CH", "callsign": "HB9XYZ"}
    assert b.c.callsign() == "HB9XYZ"
    b.step(at("12:10"))
    assert not b.procs and "HB9XYZ" in b.c.state()["beacon"]["ended_why"]


def test_the_last_transmission_is_finished_and_counted(box):
    b = box()
    b.ask(hours=0.5, minute=3)
    b.now = b.c.beacon.until = at("12:33") + 2
    b.c.beacon.next, b.c.beacon.until = at("12:33"), at("12:33") + 5
    b.step()
    b.step(at("12:33") + 10)  # over, but still on air
    assert b.c.state()["beacon"]["on"] and b.c.current is not None
    b.finish()
    b.step()
    st = b.c.state()["beacon"]
    assert not st["on"] and st["sent"] == 1 and b.events("beacon-ended")[0]["sent"] == 1


def test_limits_that_shrink_end_it(box):
    b = box()
    b.ask()
    b.c.conf = txconsole.ConsoleConfig(
        max_gain={"hackrf": 0.0, "bladerf": -20.0}, audit_log=b.c.conf.audit_log
    )
    b.step(at("12:10"))
    assert not b.procs and "0..0 dB" in b.c.state()["beacon"]["ended_why"]


def test_a_recording_or_a_scheduled_run_goes_first(box):
    raw = {**RAW, "stations": {**RAW["stations"], "tape": {
        "device": "nesdr", "run": "recorder", "freq": "432.6M", "rate": "1M",
        "autostart": False}}}  # fmt: skip
    b = box(raw=raw)
    b.ask()
    b.m.start_station("tape")
    b.step(at("12:10"))
    st = b.c.state()["beacon"]
    assert not b.procs and st["skipped"] == 1 and "tape" in st["last_skip"] and st["on"]
    b.m.stop_station("tape")
    b.step(at("12:20"))
    assert len(b.procs) == 1
    b.finish()
    b.m.start_station("uhf")
    b.m.scheduler = SimpleNamespace(active={"blade": SimpleNamespace(station="uhf")})
    b.step(at("12:30"))
    assert len(b.procs) == 1 and "uhf" in b.c.state()["beacon"]["last_skip"]
    assert "tape" in b.events("beacon-skipped")[0]["reason"]


class Ears:
    """Stands in for `sdrdsp listen`: what each check of the channel hears."""

    def __init__(self, b, monkeypatch, *answers):
        self.answers, self.calls = list(answers), []
        real = b.c._control

        def control(argv, *rest):
            if "listen" not in argv:
                return real(argv, *rest)
            self.calls.append(argv)

            b.now += 4
            answer = self.answers.pop(0) if self.answers else False
            if isinstance(answer, str):
                return SimpleNamespace(returncode=1, stdout="", stderr=f"error: {answer}")
            line = json.dumps({"event": "listen", "busy": answer, "over_db": 14.2 if answer else 0})
            return SimpleNamespace(returncode=0, stdout=line + "\n", stderr="")

        monkeypatch.setattr(b.c, "_control", control)


def test_it_listens_first_and_waits_for_a_free_channel(box, monkeypatch):
    b = box()
    ears = Ears(b, monkeypatch, False, True, True, False)  # the first answer is for arming
    assert b.ask(listen="nesdr")["listen"] == "nesdr"
    argv = ears.calls[0]
    assert argv[argv.index("listen") + 1 :][:2] == ["rtlsdr:serial=00000002", "432500000"]
    assert argv[argv.index("--width") + 1] == "1000"
    assert b.events("beacon")[0]["listen"] == "nesdr"
    b.step(at("12:10"))
    assert len(b.procs) == 1 and len(ears.calls) == 4
    assert b.c.state()["beacon"]["skipped"] == 0
    assert b.m.leases.holder(b.m.device_key("nesdr")) is None  # the receiver is free again
    b.finish()
    b.step(at("12:11"))
    assert b.c.state()["beacon"]["next"] == at("12:20")


def test_a_channel_in_use_leaves_the_turn_out(box, monkeypatch):
    b = box()
    ears = Ears(b, monkeypatch, False, *[True] * 20)
    b.ask(listen="nesdr")
    b.step(at("12:10"))
    assert len(ears.calls) == 1 + 8  # every 4 s until 30 s are over
    st = b.c.state()["beacon"]
    assert not b.procs and st["on"] and st["skipped"] == 1 and st["failed"] == 0
    assert "in use" in st["last_skip"] and "14" in st["last_skip"] and st["next"] == at("12:20")


def test_no_ears_no_transmission(box, monkeypatch):
    """A receiver that is busy leaves the turn out, one that fails ends the beacon."""
    b = box()
    Ears(b, monkeypatch, False, *["cannot listen on 432.5 MHz: usb"] * 3)
    b.ask(listen="nesdr", hours=2)
    b.m.start_station("aprs")  # far from 432.5 MHz: the TX guard leaves it alone
    b.step(at("12:10"))
    st = b.c.state()["beacon"]
    assert not b.procs and st["skipped"] == 1 and "aprs" in st["last_skip"]
    b.m.stop_station("aprs")
    for when in ("12:20", "12:30", "12:40"):
        b.step(at(when))
    b.step(at("12:41"))
    st = b.c.state()["beacon"]
    assert not b.procs and not st["on"] and st["failed"] == 3
    assert "usb" in b.events("beacon-skipped")[-1]["reason"]


def test_a_receiver_that_loses_samples_cannot_tell(box, monkeypatch):
    """The real `sdrdsp listen` with a made-up radio: a gap never counts as a free channel."""
    fixtures = Path(__file__).resolve().parents[2] / "tests/fixtures/lossy_radio"
    b = box()
    repeated = b.c._control

    def control(argv, *rest):
        if "listen" not in argv:
            return repeated(argv, *rest)
        argv = [f"{x}{os.pathsep}{fixtures}" if x.startswith("PYTHONPATH=") else x for x in argv]
        return txconsole.TxConsole._control(b.c, argv, *rest)

    monkeypatch.setattr(b.c, "_control", control)
    monkeypatch.setenv("LOSSY_RADIO", "20:2:silent")  # 14 ms after every 0.14 s, unreported
    with pytest.raises(txconsole.ConsoleError, match="nesdr: error: the radio lost samples"):
        b.ask(listen="nesdr")
    assert not b.c.armed
    monkeypatch.setenv("LOSSY_RADIO", "0:0")
    b.ask(listen="nesdr")
    b.step(at("12:10"))
    assert len(b.procs) == 1
    b.finish()
    monkeypatch.setenv("LOSSY_RADIO", "20:2")
    b.step(at("12:20"))
    st = b.c.state()["beacon"]
    assert len(b.procs) == 1 and st["failed"] == 1 and "lost samples" in st["last_skip"]


def test_a_radio_whose_station_pauses_anyway_can_listen(box, monkeypatch):
    """The transmitter's own station, or a receiver near the frequency."""
    b = box()
    ears = Ears(b, monkeypatch, True, False)
    b.m.start_station("explore")  # holds the HackRF
    b.m.start_station("uhf")  # bladeRF, 70 cm
    b.m.start_station("aprs")

    def running():
        jobs = b.m.supervisor.jobs().items()
        return {n for n, j in jobs if j.state in ("running", "held")}

    before = {"explore", "uhf", "aprs"}
    assert wait_for(lambda: running() == before)
    assert b.ask(listen="hackrf")["listen"] == "hackrf"
    assert not ears.calls and running() == before  # arming interrupts nobody
    b.step(at("12:10"))
    assert len(ears.calls) == 2 and len(b.procs) == 1
    assert "aprs" in running() and not {"explore", "uhf"} & running()
    b.finish()
    assert wait_for(lambda: running() == before) and b.guard.session is None
    # Nobody answers: everything runs again, and nothing was sent.
    ears.answers = [True] * 20
    b.step(at("12:20"))
    assert len(b.procs) == 1 and b.c.state()["beacon"]["skipped"] == 1
    assert running() == before and b.guard.session is None


def test_stop_while_a_paused_radio_listens(box, monkeypatch):
    b = box()
    Ears(b, monkeypatch)
    b.m.start_station("explore")
    b.ask(listen="hackrf")
    real = b.c._listen
    monkeypatch.setattr(b.c, "_listen", lambda *a: (real(*a), b.c.stop("x")))
    b.step(at("12:10"))
    assert not b.procs and not b.c.state()["beacon"]["on"] and b.guard.session is None
    assert b.m.supervisor.active_on(b.m.device_key("hackrf"))


def test_stop_while_it_listens(box, monkeypatch):
    b = box()
    Ears(b, monkeypatch)
    b.ask(listen="nesdr")
    real = b.c._listen

    def listen(*a):
        real(*a)
        b.c.stop("x")

    monkeypatch.setattr(b.c, "_listen", listen)
    b.step(at("12:10"))
    assert not b.procs and not b.c.state()["beacon"]["on"]


def test_what_can_listen(box, monkeypatch):
    b = box()
    Ears(b, monkeypatch, "rtlsdr cannot tune 432.5 MHz")
    rules = {r["name"]: r for r in b.c.state()["beacon_rules"]["listeners"]}
    assert rules["nesdr"]["ok"] and rules["hackrf"]["ok"]  # the transmitter's own receiver too
    for name, why, status in (
        ("tv", "not a receiver of this box", 422),
        (7, "not a receiver of this box", 422),
        ("nesdr", "cannot tune", 422),  # refused before anything is armed
    ):
        with pytest.raises(txconsole.ConsoleError, match=why) as exc:
            b.ask(listen=name)
        assert exc.value.status == status
    b.m.start_station("aprs")
    rules = {r["name"]: r for r in b.c.state()["beacon_rules"]["listeners"]}
    assert rules["nesdr"]["busy"] == "aprs"
    with pytest.raises(txconsole.ConsoleError, match="aprs") as exc:
        b.ask(listen="nesdr")
    assert exc.value.status == 409 and "does not pause" in str(exc.value)
    b.m.stop_station("aprs")
    assert b.ask(listen="")["listen"] is None


def test_another_transmission_goes_first(box):
    b = box()
    b.ask()
    b.guard.begin(432_500_000, "hackrf", 60)
    b.step(at("12:10"))
    assert not b.procs and b.c.state()["beacon"]["skipped"] == 1
    b.guard.end()
    b.step(at("12:20"))
    assert len(b.procs) == 1


def test_a_slot_that_was_slept_through_is_not_made_up(box):
    b = box()
    b.ask()
    b.step(at("12:44"))  # the computer was asleep
    st = b.c.state()["beacon"]
    assert not b.procs and st["next"] == at("12:50") and "late" in st["last_skip"]


def test_a_broken_transmitter_ends_it(box):
    b = box()
    b.ask()
    for i, when in enumerate(("12:10", "12:20", "12:30")):
        assert b.c.state()["beacon"]["on"], i
        b.step(at(when))
        b.finish(1)
        b.step(at(when) + 60)
    st = b.c.state()["beacon"]
    assert not st["on"] and "3 times in a row" in st["ended_why"] and st["sent"] == 0
    [result] = [r for check in b.m.health_checks for r in check()]
    assert result.status == "WARN" and "3 times in a row" in result.detail


def test_one_failure_is_forgiven(box):
    b = box()
    b.ask()
    for when, code in (("12:10", 1), ("12:20", 1), ("12:30", 0), ("12:40", 1), ("12:50", 1)):
        b.step(at(when))
        b.finish(code)
    b.step(at("12:51"))
    st = b.c.state()["beacon"]
    assert st["on"] and st["sent"] == 1 and st["failed"] == 4
    assert [r for check in b.m.health_checks for r in check()] == []


def test_a_clock_that_steps_back_does_not_make_it_longer(box, monkeypatch):
    b = box()
    b.ask(hours=1)
    monkeypatch.setattr(txbeacon, "monotonic", lambda: T0 + 3601)
    b.step(T0 + 60)
    assert not b.c.state()["beacon"]["on"]


def test_only_one_beacon_and_no_log_no_beacon(box):
    b = box()
    b.ask()
    with pytest.raises(txconsole.ConsoleError, match="already runs"):
        b.ask()
    b.c.stop("x")
    armed = b.c.arm({**GOOD, "beacon": {"present": True, "every": 10}}, "x")
    first = b.c.beacon
    b.c.conf = replace(b.c.conf, audit_log=b.path)  # a directory: cannot be written
    with pytest.raises(txconsole.ConsoleError, match="audit log"):
        b.c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS"}, "x")
    assert b.c.beacon is first and not first.on


def test_the_callsign_confirms_what_was_armed(box):
    b = box()
    armed = b.c.arm({**GOOD, "beacon": {"present": True, "every": 10, "hours": 1}}, "x")
    assert armed["beacon"]["next"] == at("12:10")
    assert b.c.state()["armed"]["beacon"]["every"] == 10
    with pytest.raises(txconsole.ConsoleError, match="callsign"):
        b.c.fire({"arm_id": armed["arm_id"], "confirm": "HB9XYZ"}, "x")
    assert b.c.beacon is None
    b.c.fire({"arm_id": armed["arm_id"], "confirm": "HB9GUS", "every": 2}, "x")
    assert b.c.beacon.plan.every == 10 and not b.c.armed


# -- unattended ------------------------------------------------------------------


def test_unattended_needs_the_notification_and_may_run_for_days(box):
    b = box({"unattended": NOTICE})
    plan = {"unattended": True, "present": False, "every": 30}
    for bad, why in (({"days": 31}, "30 days"), ({"days": 0}, "30 days"), ({"from": "8", "to": "20:00"}, "HH:MM"),
                     ({"from": "08:00"}, "both"), ({"from": "08:00", "to": "08:00"}, "differ")):  # fmt: skip
        with pytest.raises(txconsole.ConsoleError, match=why):
            b.ask(**{**plan, "days": 2, **bad})
    view = b.ask(**plan, days=2, **{"from": "08:00", "to": "20:00"})
    assert view["until"] == T0 + 2 * 86400 and view["unattended"] == NOTICE
    assert b.events("beacon")[0]["unattended"] == NOTICE
    b.step(at("19:30"))  # slept through until now: 19:30 itself is on time
    b.step(at("20:00"))
    assert b.c.state()["beacon"]["next"] == at("08:00", 21)


ANNEMASSE = {"lat": 46.194, "lon": 6.235}  # France, a kilometre from Geneva


def test_a_visitor_stays_with_the_beacon(box):
    b = box({"unattended": NOTICE}, raw={**RAW, "location": ANNEMASSE})
    plan = {"unattended": True, "present": False}
    asked = b.c.bands

    def bands(**kw):  # what the page knows does not count, the checked plan does
        found = asked(**kw)
        b.c._bands_rules = None
        return found

    b.c.bands = bands
    with pytest.raises(txconsole.ConsoleError, match="unattended") as exc:
        b.ask(**plan)
    assert exc.value.status == 403 and not b.procs
    assert b.ask()["on"]  # with somebody present it may run


def test_a_plan_that_does_not_say_where_it_is_checked_runs_nothing_unattended():
    for plan in ({}, {"visiting": None}, {"visiting": True}):
        with pytest.raises(txbeacon.Refused):
            txconsole.TxConsole._unattended_at_home(plan)
    txconsole.TxConsole._unattended_at_home({"visiting": False})


@pytest.mark.parametrize(
    "settings,plan,why",
    [
        ({"unattended": NOTICE}, {"unattended": True, "present": False}, "visitor's licence"),
        ({}, {}, "now F/HB9GUS, which nobody confirmed"),
    ],
)
def test_a_beacon_that_crosses_the_border_ends(box, settings, plan, why):
    b = box(settings)
    b.ask(**plan)
    b.step(at("12:10"))
    b.finish()
    b.m.reload(cfg.parse({**RAW, "location": ANNEMASSE}))
    b.step(at("12:20"))
    assert not b.c.beacon.on and len(b.procs) == 1 and why in b.c.state()["beacon"]["ended_why"]


def test_api(box):
    b = box()
    app = create_app(b.m, autostart=False, extensions=[b.guard])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as client:
        rules = client.get("/api/tx/console").json()["beacon_rules"]
        assert rules["on"] and rules["hours"] == 2 and rules["unattended"] is False
        assert rules["every"]["cw"][0] == 2 and rules["every"]["aprs"][0] == 10
        assert client.post("/api/tx/arm", json={**GOOD, "beacon": [10]}).status_code == 400
        r = client.post("/api/tx/arm", json={**GOOD, "beacon": {"every": 10, "present": True}})
        body = {"arm_id": r.json()["arm_id"], "confirm": "HB9GUS"}
        r = client.post("/api/tx/fire", json=body)
        assert r.status_code == 200 and r.json()["beacon"]["on"]
        assert client.get("/api/tx").json()["console"]["beacon"] is True
        assert client.post("/api/tx/stop").json()["beacon"] is False
        shown = client.get("/api/tx/console").json()["beacon"]
        assert shown["on"] is False
        rows = {e["event"]: e for e in b.c.audit_tail(20)}
        assert {"beacon", "beacon-ended"} <= set(rows) and rows["beacon"]["every"] == 10


def test_the_thread_sends_without_a_push(tmp_path, monkeypatch, sdrdsp_env):  # noqa: F811
    """The real loop, on simulated radios, with a slot a moment away."""
    monkeypatch.setattr(txbeacon, "POLL", 0.02)
    _, _, c = make(tmp_path, console={"audit_log": str(tmp_path / "audit.jsonl"), "beacon": True})
    a = c.arm({**GOOD, "beacon": {"present": True, "every": 10}}, "x")
    soon = (datetime.now(UTC) + timedelta(seconds=1)).timestamp()
    monkeypatch.setattr(txbeacon, "next_slot", lambda now, *a: soon if now <= soon else soon + 600)
    c.fire({"arm_id": a["arm_id"], "confirm": "HB9GUS"}, "x")
    assert wait_for(lambda: c.current is not None)
    c.stop("x")
    assert wait_for(lambda: c.current is None) and not c.beacon.on

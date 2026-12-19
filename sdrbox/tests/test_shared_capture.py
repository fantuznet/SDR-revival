"""A named group is one station, one tuner and one supervisor lease."""

import json
import os
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import wait_for
from sdrbox.inventory import Device, SimulatedBackend
from sdrbox.leases import DeviceBusy
from sdrbox.manager import Manager, StationError

from sdrbox import commands, config, oscompat, supervisor

CHANNELS = [
    {"name": "local", "freq": "144.8M", "events": "aprs"},
    {"name": "beacon", "freq": "144.41M", "mode": "am", "events": "morse", "threshold": -47},
]


def station(**kwargs):
    group = dict(
        device="radio", run="sdrdsp", command="multi", freq="145M", rate="2.5M", channels=CHANNELS
    )
    return config.parse(
        {
            "devices": {"radio": {"match": {"driver": "airspy"}, "ppm": 2.5}},
            "stations": {
                "watch": {**group, **kwargs},
                "single": {
                    "device": "radio",
                    "run": "sdrdsp",
                    "command": "rx",
                    "mode": "am",
                    "freq": "125M",
                    "autostart": False,
                },
            },
        }
    )


def build(conf, dev=None):
    return commands.build(
        conf.stations["watch"],
        dev or Device("airspy", "7"),
        conf.devices["radio"],
        commands.Settings(),
    )


def test_one_radio_and_independent_channels():
    argv = build(station(bias_tee=False, gain=22, offset="120M"))
    assert argv[4:7] == ["sdrdsp", "multi", "--shared"]
    assert len(argv) == 8
    plan = json.loads(argv[7])
    assert plan == {
        "device": "airspy:serial=7",
        "center": 145000000,
        "rate": 2500000,
        "gain": 22,
        "upconverter": 120000000,
        "ppm": 2.5,
        "settings": {"biastee": "false"},
        "channel": [
            {
                "name": "local",
                "freq": 144800000,
                "mode": "nbfm",
                "events": "aprs",
                "threshold": -40,
            },
            {
                "name": "beacon",
                "freq": 144410000,
                "mode": "am",
                "events": "morse",
                "threshold": -47,
            },
        ],
    }
    replay = station(source="file:cw.sigmf-meta")
    plan = json.loads(build(replay)[7])
    assert plan["device"].startswith("file:")
    assert Path(plan["device"].removeprefix("file:")).name == "cw.sigmf-meta"
    assert "settings" not in plan
    assert not commands.restarts(replay.stations["watch"])


def test_native_windows_station_preserves_inline_json_and_environment(monkeypatch):
    monkeypatch.setenv("PYTHONPATH", "parent")
    monkeypatch.setenv("SDRDSP_ACCEL", "cpu")
    root = r"C:\Radio tools\SDR"
    payload = json.dumps({"device": r"file:C:\IQ recordings\both.sigmf-meta"})
    native = [root + r"\python.exe", "-m", "sdrdsp", "multi", "--shared", payload]
    command = ["env", f"PYTHONPATH={root}", *native]
    monkeypatch.setattr(oscompat, "WINDOWS", True)
    argv, options = oscompat.station_process(command)
    assert argv == native
    assert options["env"]["PYTHONPATH"] == root
    assert options["env"]["SDRDSP_ACCEL"] == "cpu"
    assert os.environ["PYTHONPATH"] == "parent"
    assert options == {**oscompat.GROUP, "env": options["env"]}
    assert command == ["env", f"PYTHONPATH={root}", *native]
    for other in (["sh", "-c", "echo pipeline"], ["env", "X=1", *native], ["env"]):
        assert oscompat.station_process(other) == (other, oscompat.GROUP)
    monkeypatch.setattr(oscompat, "WINDOWS", False)
    assert oscompat.station_process(command) == (command, oscompat.GROUP)


def test_shared_requires_exact_identity_even_without_explicit_power():
    for dev in (
        Device("airspy", ""),
        Device("airspy", "fallback", serial_fallback=True),
        Device("airspy", "a,remote=b"),
    ):
        with pytest.raises(commands.CommandError, match="unambiguous"):
            build(station(), dev)
    with pytest.raises(commands.CommandError, match="8 KiB"):
        build(station(source="file:" + "x" * 8200))


@pytest.mark.parametrize(
    "update",
    [
        {"channels": []},
        {"channels": CHANNELS * 5},
        {"channels": ["x", "y"]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], name="Local")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], name="line\nfeed")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], device="hackrf")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], out="udp:example.org:9")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], freq="143.75M")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], threshold=float("nan"))]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], threshold=True)]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], mode="wbfm")]},
        {"channels": [CHANNELS[0], dict(CHANNELS[1], events="aprs")]},
        {"channels": [dict(CHANNELS[0], name=str(i)) for i in range(3)]},
        {"seconds": 0},
        {"seconds": True},
        {"seconds": 86401},
        {"source": "file:"},
        {"freq": 0},
        {"rate": None},
        {"rate": "11M"},
        {"rate": 2},
        {"channels": [dict(CHANNELS[1], name=str(i)) for i in range(5)], "rate": "10M"},
        {"receivers": "r.toml"},
        {"args": ["--receiver-bias", "airspy:serial=7", "on"]},
        {"settings": {"biastee": True}},
        {"out": "wav:content.wav"},
    ],
)
def test_bad_plans_are_refused_before_start(update):
    with pytest.raises(config.ConfigError):
        station(**update)


def test_exact_aggregate_limit_and_validation_at_launch():
    conf = station(channels=[dict(CHANNELS[1], name=str(i)) for i in range(4)], rate="10M")
    assert len(json.loads(build(conf)[7])["channel"]) == 4
    st = conf.stations["watch"]
    conf.stations["watch"] = replace(st, extra={**st.extra, "channels": [CHANNELS[0]]})
    with pytest.raises(commands.CommandError, match="channels"):
        build(conf)


def test_one_exclusive_lease_and_clean_handover():
    backend = SimulatedBackend([{"driver": "airspy", "serial": "7"}])
    mgr = Manager(station(), backend, commands.Settings(demo=True))
    try:
        job = mgr.start_station("watch")
        key = mgr.device_key("radio")
        assert mgr.leases.holds(key) == 1
        assert wait_for(lambda: len(mgr.feed) >= 2, timeout=8)
        assert {(m["data"]["channel"], m["data"]["event"]) for m in mgr.feed} == {
            ("local", "aprs"),
            ("beacon", "morse"),
        }
        assert all(m["station"] == "watch" for m in mgr.feed)
        with pytest.raises(StationError, match="channel"):
            mgr.start_station("watch", extra={"channels": []})
        assert mgr.leases.holder(key) == "watch"
        mgr.start_station("single")
        assert job.state == "stopped"
        assert mgr.leases.holder(key) == "single"
        mgr.stop_station("single")
        assert mgr.leases.holds(key) == 0
    finally:
        mgr.shutdown()


def test_timed_group_never_restarts_and_legacy_args_cannot_select_a_group():
    conf = station(seconds=60)
    assert not commands.restarts(conf.stations["watch"])
    assert build(conf)[-2:] == ["--seconds", "60"]
    with pytest.raises(config.ConfigError, match="use channels"):
        config.parse(
            {
                "devices": {"a": {"match": {"driver": "rtlsdr"}}},
                "stations": {
                    "s": {
                        "device": "a",
                        "run": "sdrdsp",
                        "command": "multi",
                        "receivers": "x",
                        "args": ["--sha"],
                    }
                },
            }
        )


def test_shared_capacity_reserved_before_preemption_and_released(monkeypatch):
    monkeypatch.setattr(supervisor, "MAX_SHARED_CAPTURES", 1)
    radios = [{"driver": "airspy", "serial": str(i)} for i in (1, 2)]
    conf = config.parse(
        {
            "devices": {"a": {"match": radios[0]}, "b": {"match": radios[1]}},
            "stations": {
                **{
                    name: {
                        "device": name,
                        "run": "sdrdsp",
                        "command": "multi",
                        "freq": "145M",
                        "rate": "2.5M",
                        "channels": CHANNELS,
                    }
                    for name in ("a", "b")
                },
                "other": {
                    "device": "b",
                    "run": "sdrdsp",
                    "command": "rx",
                    "mode": "am",
                    "freq": "125M",
                    "autostart": False,
                },
            },
        }
    )
    mgr = Manager(conf, SimulatedBackend(radios), commands.Settings(demo=True))
    try:
        first = mgr.start_station("a")
        other = mgr.start_station("other")
        assert mgr.start_station("a") is first
        with pytest.raises(DeviceBusy):
            mgr.start_station("b")
        assert mgr.leases.holder(other.device) == "other"
        mgr.stop_station("a")
        assert mgr.start_station("b").shared_capture
        assert mgr.leases.holder(other.device) == "b"
    finally:
        mgr.shutdown()

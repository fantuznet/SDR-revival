"""Edge IQ has exactly one operator-selected input and an existing station lease."""

import sys
from dataclasses import replace

import pytest
from sdrbox.inventory import Device

from sdrbox import commands, config, sdrdsp_jobs

RTL = Device("rtlsdr", "007")
STATION = dict(
    device="radio",
    run="sdrdsp",
    command="edge-iq",
    autostart=False,
    freq="162M",
    channel="288k",
    reader_uid=3021,
    seconds=30,
)
DEVICE = {"match": {"driver": "rtlsdr", "serial": "007"}, "ppm": 2.5}


def station(device=DEVICE, **extra):
    cfg = config.parse({"devices": {"radio": device}, "stations": {"ais": {**STATION, **extra}}})
    return cfg.stations["ais"], cfg.devices["radio"]


@pytest.mark.parametrize(
    "extra",
    [
        {"autostart": True},
        {"reader_uid": True},
        {"reader_uid": 0},
        {"reader_uid": 65534},
        {"reader_uid": -1},
        {"reader_uid": "3021"},
        {"seconds": 1.5},
        {"seconds": False},
        {"seconds": 301},
        {"seconds": 300, "channel": "576k"},
        {"channel": "2M"},
        {"freq": -1},
        {"freq": "7G"},
        {"rate": "4M"},
        {"settings": {"biastee": True}},
        {"bias_tee": True},
        {"source": "file:test"},
        {"args": ["--reader-uid", "0"]},
        {"gain": 10},
        {"offset": "120M"},
        {"command": " edge-iq "},
    ],
)
def test_rejects_unbounded_or_override_controls(extra):
    with pytest.raises(config.ConfigError, match="edge-iq"):
        station(**extra)


@pytest.mark.parametrize(
    "device",
    [
        {"match": {"driver": "rtlsdr"}},
        {"match": {"driver": "rtlsdr", "serial": "x,remote=bad"}},
        {"match": {"driver": "rtlsdr", "serial": "007", "remote": "host"}},
        {**DEVICE, "options": {"custom": "arg"}},
        {**DEVICE, "bias_tee": True},
    ],
)
def test_no_implicit_power_or_remote_device(device):
    with pytest.raises(config.ConfigError, match="edge-iq"):
        station(device)


@pytest.mark.skipif(sys.platform != "linux" or sys.byteorder != "little", reason="Linux edge nodes")
def test_station_build_and_demo():
    st, spec = station()
    argv = commands.build(st, RTL, spec)
    assert argv[argv.index("sdrdsp") :] == [
        "sdrdsp",
        "edge-iq",
        "serve",
        "ais",
        "--device",
        "rtlsdr:serial=007",
        "--ppm",
        "2.5",
        "--freq",
        "162000000",
        "--channel",
        "288000",
        "--reader-uid",
        "3021",
        "--seconds",
        "30",
    ]
    assert sdrdsp_jobs.assert_receive_only(argv) == argv
    assert not commands.restarts(st)
    demo = commands.build(st, RTL, spec, commands.Settings(demo=True))
    assert "--simulate" in demo and "--device" not in demo
    for dev in (
        replace(RTL, serial="008"),
        replace(RTL, serial_fallback=True),
        replace(RTL, extra=(("node", "other"),)),
        replace(RTL, extra=(("remote", "a"),)),
    ):
        with pytest.raises(commands.CommandError, match="matching local"):
            commands.build(st, dev, spec)


@pytest.mark.checkout
@pytest.mark.skipif(sys.platform != "linux" or sys.byteorder != "little", reason="Linux edge nodes")
def test_manager_cancellation_releases_exact_lease(tmp_path):
    from pathlib import Path

    from helpers import wait_for
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    cfg = config.parse({"devices": {"radio": DEVICE}, "stations": {"ais": STATION}})
    backend = SimulatedBackend([{"driver": RTL.driver, "serial": RTL.serial}])
    settings = commands.Settings(
        demo=True,
        data_dir=tmp_path,
        sdrdsp_dir=Path(__file__).resolve().parents[2],
        sdrdsp_python=sys.executable,
    )
    manager = Manager(cfg, backend, settings)
    try:
        assert not manager.autostart()
        for _ in range(2):
            job = manager.start_station("ais", manual=True)
            assert wait_for(
                lambda job=job: any("Waiting up to" in line for line in job.log), timeout=10
            ), list(job.log)
            assert manager.leases.holder(RTL.key) == "ais"
            assert job.restarts == 0
            manager.stop_station("ais")
            assert manager.leases.holder(RTL.key) is None
    finally:
        manager.shutdown()

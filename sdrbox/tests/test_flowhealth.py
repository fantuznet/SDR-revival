"""Decoder progress uses periodic evidence independent of message or RF activity."""

import os
from types import SimpleNamespace

import pytest
from helpers import py, wait_for
from sdrbox.config import DeviceSpec, Station
from sdrbox.inventory import Device
from sdrbox.leases import DeviceBusy, LeaseManager
from sdrbox.supervisor import Supervisor

from sdrbox import commands, flowhealth


@pytest.mark.parametrize("timeout", [None, True, "45", 10.5, -1, 0, 9, 301])
def test_stall_window_is_bounded_integer(timeout):
    st = Station("a", "d", "decoder", decoder="readsb", extra={"stall_timeout": timeout})
    with pytest.raises(ValueError, match="integer"):
        flowhealth.validate(st)


@pytest.mark.parametrize("decoder", ["readsb", "dump1090"])
def test_watch_follows_volatile_path_and_skips_demo(tmp_path, monkeypatch, decoder):
    monkeypatch.setenv(
        "RUNTIME_DIRECTORY", os.pathsep.join(map(str, (tmp_path, tmp_path / "other")))
    )
    st = Station("a", "d", "decoder", decoder=decoder, extra={"stall_timeout": 10})
    assert flowhealth.for_station(st, commands.Settings(demo=True)) is None
    assert flowhealth.for_station(st, commands.Settings()) == flowhealth.Watch(
        10, tmp_path / "decoded/a/aircraft.json"
    )


def test_reject_unsupported_watch_and_finite_jobs():
    for st in [
        Station("a", "d", "decoder", decoder="rtl_433"),
        Station("../a", "d", "decoder", decoder="readsb"),
        Station("a", "d", "decoder", decoder="readsb", extra={"args": ["--write-json", "foo"]}),
        Station("a", "d", "openwebrx"),
        Station("a", "d", "sdrdsp", extra={"command": "record"}),
        Station("a", "d", "sdrdsp", extra={"command": "rx", "source": "file:replay"}),
        Station("a", "d", "sdrdsp", extra={"command": "multi", "seconds": 60}),
    ]:
        assert flowhealth.for_station(st, commands.Settings()) is None
        st.extra["stall_timeout"] = 30
        with pytest.raises(ValueError, match="stall_timeout"):
            flowhealth.validate(st)


@pytest.mark.parametrize(
    "options",
    [
        {"command": "rx", "mode": "nbfm"},
        {"command": "multi", "receivers": "example.toml"},
        {
            "command": "multi",
            "channels": [
                {"name": "left", "freq": "144.75M"},
                {"name": "right", "freq": "144.85M", "events": "aprs"},
            ],
        },
    ],
)
def test_sdrdsp_heartbeat_is_an_explicit_flag(options):
    settings = commands.Settings()
    st = Station("a", "d", "sdrdsp", freq=144800000, rate=2400000, extra=options.copy())
    args = Device("rtlsdr", "00000001"), DeviceSpec("d", {}), settings
    assert "--heartbeat" not in commands.build(st, *args)
    st.extra["stall_timeout"] = 300
    assert "--heartbeat" in commands.build(st, *args)
    assert flowhealth.for_station(st, settings) == flowhealth.Watch(300)


def test_empty_sky_stays_healthy_then_watch_expires_on_frozen_json(tmp_path, monkeypatch):
    # Monotonic deadlines use observed updates. A stale file with future
    # wall-clock mtime cannot keep a new launch alive indefinitely.
    monkeypatch.setattr(flowhealth, "time", SimpleNamespace(monotonic=lambda: now))
    path = tmp_path / "aircraft.json"
    path.write_text('{"aircraft":[]}')
    now = 0
    progress = flowhealth.Progress(flowhealth.Watch(10, path))
    for now in (8, 16, 24):
        os.utime(path, (2_000_000_000 + now,) * 2)
        progress.check()
    now = 33
    progress.check()
    assert not progress.heartbeat(flowhealth.HEARTBEAT)
    now = 34
    with pytest.raises(flowhealth.Stalled, match=r"aircraft\.json"):
        progress.check()
    old = flowhealth.Progress(flowhealth.Watch(10, path))
    now = 44
    with pytest.raises(flowhealth.Stalled):
        old.check()


def test_missing_empty_and_symlinked_files_cannot_fake_updates(tmp_path, monkeypatch):
    monkeypatch.setattr(flowhealth, "time", SimpleNamespace(monotonic=lambda: now))
    now = 0
    path = tmp_path / "aircraft.json"
    progress = flowhealth.Progress(flowhealth.Watch(10, path))
    now = 5
    path.touch()
    progress.check()
    original = path.rename(tmp_path / "target")
    original.write_text("something")
    path.symlink_to(original)
    now = 10
    with pytest.raises(flowhealth.Stalled):
        progress.check()


@pytest.fixture
def sup():
    s = Supervisor(LeaseManager(), max_restarts=1, backoff=(0.01,), stable_after=0.1)
    try:
        yield s
    finally:
        s.stop_all()


@pytest.mark.fault
@pytest.mark.parametrize(
    "script",
    [
        "import time; time.sleep(60)",
        "import os,time; os.close(1); os.close(2); time.sleep(60)",
        "import time\nwhile True: print('diagnostic noise',flush=True); time.sleep(.01)",
    ],
)
def test_stalls_obey_budget_even_during_handover_and_long_stalls(sup, script):
    job = sup.start("a", "d", py(script), flow_watch=flowhealth.Watch(0.23), handover=60)
    assert wait_for(lambda: job.state == "failed" and not sup.leases.holder("d")), list(job.log)
    assert job.stalls == 2 and job.stall_error and job.restarts == 1
    assert not job.restart  # Autopilot may not reset the budget
    assert job.summary()["stall_timeout"] == 0.23
    assert any("no sample progress" in line for line in job.log)
    assert not any("still busy?" in line for line in job.log)
    assert not sup._procs and not sup._threads


@pytest.mark.fault
def test_recovery_keeps_lease_and_operator_stop_is_final(sup, tmp_path):
    # Only the first launch stalls. In the next one heartbeats continue
    # beyond the timeout with no radio events at all.
    marker = tmp_path / "first"
    script = (
        "from pathlib import Path\nimport time\n"
        f"path=Path({str(marker)!r})\n"
        "if not path.exists(): path.touch(); time.sleep(60)\n"
        "for i in range(60):\n"
        f"    print({flowhealth.HEARTBEAT!r}, flush=True)\n"
        "    time.sleep(.05)\n"
        "    if i==22: print('recovered',flush=True)\n"
        "time.sleep(60)\n"
    )
    job = sup.start("a", "d", py(script), flow_watch=flowhealth.Watch(0.8))
    assert wait_for(lambda: "recovered" in job.log), list(job.log)
    assert job.state == "running" and sup.leases.holder("d") == "a"
    assert job.restarts == job.stalls == 1
    assert not job.stall_error and not job.messages and flowhealth.HEARTBEAT not in job.log
    sup.stop("a")
    assert job.state == "stopped" and not sup.leases.holder("d")
    assert job.restarts == 1


def test_watches_are_bounded_across_jobs_and_capacity_returns(sup, monkeypatch):
    monkeypatch.setattr(flowhealth, "MAX_WATCHES", 1)
    argv = py("import time; time.sleep(30)")
    watch = flowhealth.Watch(30)
    sup.start("a", "d", argv, flow_watch=watch)
    with pytest.raises(DeviceBusy, match="station health"):
        sup.start("b", "e", argv, flow_watch=watch)
    assert not sup.leases.holder("e")
    sup.stop("a")
    sup.start("b", "e", argv, flow_watch=watch)
    assert sup.leases.holder("e") == "b"


def test_edge_one_shot_even_with_handover_and_restart_requested(sup):
    job = sup.start("share", "d", py("raise SystemExit(1)"), handover=60, edge_iq=True)
    assert wait_for(lambda: job.state == "failed" and not sup.leases.holder("d"))
    assert not job.restart and job.restarts == 0 and job.handover_until == 0


def test_edge_preflight_allows_handover_but_reserves_before_launch(sup):
    argv = py("import time; time.sleep(30)")
    sup.start("share", "d", argv, edge_iq=True)
    sup.check_capacity("replace", "d", edge_iq=True)
    with pytest.raises(DeviceBusy, match="edge IQ"):
        sup.check_capacity("another", "e", edge_iq=True)
    with pytest.raises(DeviceBusy, match="edge IQ"):
        sup.start("another", "e", argv, edge_iq=True)
    assert not sup.leases.holder("e")
    sup.stop("share")
    sup.start("another", "e", argv, edge_iq=True)
    assert sup.leases.holder("e") == "another"


@pytest.mark.fault
def test_invalid_command_releases_watch_and_lease(sup, monkeypatch):
    monkeypatch.setattr(flowhealth, "MAX_WATCHES", 1)
    job = sup.start("bad", "d", py("\x00"), flow_watch=flowhealth.Watch(10), handover=60)
    assert wait_for(lambda: job.state == "failed" and not sup.leases.holder("d"))
    assert job.restarts == 0 and "invalid station command" in job.log[-1]
    assert job.exit_code == 126
    sup.check_capacity("retry", "e", flow_watch=flowhealth.Watch(10))


@pytest.mark.fault
def test_deeply_nested_decoder_output_cannot_abandon_a_slot(sup):
    job = sup.start(
        "nested",
        "d",
        # JSON decoders differ in depth limits and exceptions. Truncated
        # output should be ignored even where that depth is supported.
        py("""print('{"k":' + '[' * 3000)"""),
        restart=False,
        flow_watch=flowhealth.Watch(10),
    )
    assert wait_for(lambda: job.state == "finished" and not sup.leases.holder("d"))
    assert not job.messages and not sup._threads

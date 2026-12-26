from dataclasses import replace

import pytest
from helpers import py, wait_for
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager, StationError
from sdrbox.supervisor import Supervisor

from sdrbox import commands, health
from sdrbox import config as cfg

LONG = py("import json,time\nprint(json.dumps({'msg':'hello'}),flush=True)\ntime.sleep(30)")


@pytest.fixture(autouse=True)
def fake_decoders(monkeypatch):
    monkeypatch.setitem(commands.DECODERS, "readsb", lambda st, dev, spec, s: LONG)
    monkeypatch.setitem(commands.DECODERS, "rtl_433", lambda st, dev, spec, s: LONG)
    monkeypatch.setitem(commands.DECODERS, "direwolf", lambda st, dev, spec, s: LONG)
    monkeypatch.setitem(
        commands.DECODERS, "crash", lambda st, dev, spec, s: py("raise SystemExit(1)")
    )


@pytest.fixture
def mgr(example_config_path):
    m = Manager(
        cfg.load(example_config_path),
        SimulatedBackend(DEMO_DEVICES),
        supervisor=Supervisor(LeaseManager(), max_restarts=1, backoff=(0.05,)),
    )
    yield m
    m.shutdown()


def test_autostart_starts_one_station_per_device(mgr):
    results = mgr.autostart()
    assert results == {
        "adsb": "started",
        "ism": "started",
        "aprs": "started",
        "wide": "started",
        "vhf-uhf": "started",
        "explore": "started",
    }
    snap = mgr.snapshot()
    active = {d["name"]: d["active"] for d in snap["devices"]}
    assert active == {
        "rtl-v3": "adsb",
        "nesdr": "ism",
        "rtl-3": "aprs",
        "airspy": "wide",
        "bladerf": "vhf-uhf",
        "hackrf": "explore",
    }
    assert wait_for(lambda: {m["station"] for m in mgr.feed} >= {"adsb", "ism"})


def test_a_second_station_does_not_get_a_port_that_is_taken(mgr):
    aprs = mgr.config.stations["aprs"]
    mgr.config.stations["aprs"] = replace(aprs, extra={"kiss_port": 8001})
    mgr.config.stations["aprs2"] = replace(
        aprs, name="aprs2", device="nesdr", extra={"kiss_port": 8001}
    )
    mgr.start_station("aprs")
    with pytest.raises(StationError, match="port 8001 belongs to station 'aprs' already"):
        mgr.start_station("aprs2")
    with pytest.raises(ValueError, match="port 8001 belongs"):
        mgr.check_command(mgr.config, "aprs2")
    mgr.stop_station("aprs")
    assert mgr.start_station("aprs2").state != "failed"


def test_switching_station_on_a_device(mgr):
    mgr.start_station("ism")
    mgr.start_station("airband")  # same NESDR: ism must stop first
    states = {s["name"]: s["state"] for s in mgr.snapshot()["stations"]}
    assert states["ism"] == "stopped" and states["airband"] == "held"


def test_free_device(mgr):
    mgr.start_station("wide")
    assert mgr.free_device("airspy") == ["wide"]
    assert mgr.leases.holder(mgr.device_key("airspy")) is None


def test_errors(mgr, example_config_path):
    with pytest.raises(StationError, match="unknown station"):
        mgr.start_station("nope")
    mgr.backend.unplug(mgr.device_key("hackrf"))
    mgr.refresh()
    with pytest.raises(StationError, match="not plugged in"):
        mgr.start_station("explore")


def test_health(mgr, tmp_path):
    conf = cfg.parse(
        {
            "devices": {
                "a": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
                "b": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
                "gone": {"match": {"driver": "sdrplay"}},
            },
            "stations": {
                "good": {"device": "a", "run": "decoder", "decoder": "readsb", "freq": "1090M"},
                "bad": {"device": "b", "run": "decoder", "decoder": "crash", "freq": "1M"},
            },
        }
    )
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        supervisor=Supervisor(LeaseManager(), max_restarts=1, backoff=(0.05,)),
    )
    try:
        m.autostart()
        assert wait_for(lambda: m.supervisor.get("bad").state == "failed")
        results = {(r.device, r.check): r for r in health.check(m)}
        assert results[("a", "job")].status == "PASS"
        assert results[("b", "job")].status == "FAIL"
        assert results[("gone", "present")].status == "FAIL"
        assert results[("airspy:a74068c82f531693", "configured")].status == "WARN"
        log = tmp_path / "health.log"
        health.append_log(list(results.values()), log)
        fields = log.read_text().splitlines()[0].split("\t")
        assert len(fields) == 5 and fields[3] in {"PASS", "WARN", "FAIL"}
        # Shared with the root timer and manual checks: group-writable.
        assert log.stat().st_mode & 0o777 == 0o664
    finally:
        m.shutdown()


def test_reload_says_stopped_for_quick_stations_it_stops(mgr):
    """Like every other stop path, reload tells "stopped" listeners (the
    OpenWebRX+ bridge, workbench, gain) about the quick stations it ends,
    and only after it has let go of the manager lock."""
    from sdrbox.config import Config, Station

    events = []

    def on_stopped(station):
        # A listener may call back into the manager from another thread.
        import threading

        t = threading.Thread(target=lambda: events.append((station, bool(mgr.refresh() or True))))
        t.start()
        t.join(2)
        assert not t.is_alive(), "emitted while the manager lock was held"

    mgr.subscribe("stopped", on_stopped)
    mgr.start_quick(Station("quick-adsb", "rtl-v3", "decoder", freq=1090_000_000, decoder="readsb"))
    conf = mgr.config
    smaller = Config(
        {k: v for k, v in conf.devices.items() if k != "rtl-v3"},
        {k: v for k, v in conf.stations.items() if v.device != "rtl-v3"},
        conf.sections,
    )
    mgr.reload(smaller)
    assert ("quick-adsb", True) in events
    assert "quick-adsb" not in mgr.quick
    assert mgr.supervisor.get("quick-adsb").state == "stopped"


def test_a_changed_quick_station_starts_again_with_its_new_settings(mgr):
    """Listen on another frequency: the running program knows only the old one."""
    from sdrbox.config import Station

    seen = []
    mgr.subscribe("stopped", lambda station: seen.append(("stopped", station)))
    mgr.subscribe("started", lambda station, job: seen.append(("started", station)))
    st = Station("adsb@rtl", "rtl-v3", "decoder", freq=1090_000_000, decoder="readsb")
    first = mgr.start_quick(st)
    assert mgr.start_quick(replace(st)) is first  # nothing changed: it keeps running
    seen.clear()
    second = mgr.start_quick(replace(st, freq=978_000_000))
    assert second is not first and first.state == "stopped"
    assert second.state in ("starting", "running")
    assert seen == [("stopped", "adsb@rtl"), ("started", "adsb@rtl")]


def test_a_refused_change_leaves_the_running_job_alone(mgr, monkeypatch):
    from sdrbox.config import Station

    st = Station("adsb@rtl", "rtl-v3", "decoder", freq=1090_000_000, decoder="readsb")
    first = mgr.start_quick(st)

    def refuse(*_a, **_kw):
        raise commands.CommandError("not with this radio")

    monkeypatch.setattr(commands, "build", refuse)
    with pytest.raises(StationError, match="not with this radio"):
        mgr.start_quick(replace(st, freq=978_000_000))
    assert mgr.supervisor.get("adsb@rtl") is first and first.state in ("starting", "running")
    assert mgr.quick["adsb@rtl"] == st


def test_restart_station_starts_a_running_one_again(mgr):
    first = mgr.start_station("adsb")
    assert mgr.start_station("adsb") is first  # Start on a running station changes nothing
    second = mgr.restart_station("adsb")
    assert second is not first and first.state == "stopped"
    assert second.state in ("starting", "running")
    with pytest.raises(StationError, match="unknown"):
        mgr.restart_station("nope")

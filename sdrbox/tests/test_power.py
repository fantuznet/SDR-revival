import io
from types import SimpleNamespace

import pytest
from helpers import py, wait_for
from sdrbox.commands import Settings
from sdrbox.inventory import SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor
from sdrbox.txguard import GuardConfig, TxGuard

from sdrbox import config as cfg
from sdrbox import power

RAW = {
    "devices": {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "1"}, "power": {"hub": "1-1", "port": 2}},
        "air": {"match": {"driver": "airspy"}},
    },
    "stations": {
        "ism": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M"},
    },
}


def test_power_and_ppm_are_parsed():
    c = cfg.parse(RAW)
    assert c.devices["rtl"].power == ("1-1", "2")
    assert c.devices["air"].power is None and c.devices["air"].ppm == 0.0
    with pytest.raises(cfg.ConfigError, match="power needs"):
        cfg.parse({"devices": {"x": {"match": {"driver": "a"}, "power": {"hub": "1-1"}}}})
    with pytest.raises(cfg.ConfigError, match="looks like"):
        cfg.parse(
            {"devices": {"x": {"match": {"driver": "a"}, "power": {"hub": "x;rm", "port": 1}}}}
        )
    with pytest.raises(cfg.ConfigError, match="ppm must be a number"):
        cfg.parse({"devices": {"x": {"match": {"driver": "a"}, "ppm": "fast"}}})
    with pytest.raises(cfg.ConfigError, match="plausible"):
        cfg.parse({"devices": {"x": {"match": {"driver": "a"}, "ppm": 500}}})


def test_command():
    c = cfg.parse(RAW)
    assert power.command(c.devices["rtl"], "uh") == [
        "uh", "--location", "1-1", "--ports", "2", "--action", "cycle", "--delay", "3",
    ]  # fmt: skip
    with pytest.raises(ValueError, match="no power"):
        power.command(c.devices["air"])


class FakeRunner:
    def __init__(self, code=0):
        self.calls = []
        self.code = code

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        return self.code, "Sent power cycle"


def make(raw=RAW, devices=({"driver": "rtlsdr", "serial": "1"},), argv_ok=True):
    backend = SimulatedBackend(list(devices))
    m = Manager(
        cfg.parse(raw), backend, Settings(demo=True), Supervisor(LeaseManager(), backoff=(0.01,))
    )
    return m, backend


def test_cycle_records_and_publishes():
    m, _ = make()
    run = FakeRunner()
    ext = power.PowerExtension(m, runner=run)
    out = ext.cycle("rtl")
    assert out["ok"] and run.calls[0][2] == "1-1"
    assert m.feed[-1]["data"]["event"] == "power-cycle"
    assert ext.status()["devices"]["rtl"]["last"]["ok"]
    with pytest.raises(KeyError):
        ext.cycle("nope")
    with pytest.raises(ValueError):
        ext.cycle("air")


def test_allowed_respects_cooldown_and_daily_cap():
    m, _ = make()
    now = [1000.0]
    ext = power.PowerExtension(
        m, runner=FakeRunner(), cooldown=60, max_per_day=2, clock=lambda: now[0]
    )
    assert ext.allowed("rtl")
    ext.cycle("rtl")
    assert not ext.allowed("rtl")
    now[0] += 61
    assert ext.allowed("rtl")
    ext.cycle("rtl")
    now[0] += 61
    assert not ext.allowed("rtl")  # two today already
    now[0] += 86400
    assert ext.allowed("rtl")


def test_tick_cycles_a_failed_station_and_restarts_it():
    raw = {
        **RAW,
        "stations": {"job": {"device": "rtl", "run": "recorder", "freq": "100M"}},
    }
    m, _ = make(raw)
    # A recorder that exits non-zero, not restarted: state "failed".
    m.supervisor.start("job", m.device_key("rtl"), py("import sys; sys.exit(3)"), restart=False)
    assert wait_for(lambda: m.supervisor.get("job").state == "failed")
    run = FakeRunner()
    ext = power.PowerExtension(m, runner=run, settle=0)
    assert ext.tick() == ["rtl"]
    assert ext.last["rtl"]["reason"] == "auto: job failed"
    assert m.supervisor.get("job").state in ("running", "starting", "finished")
    m.shutdown()


def test_auto_power_leaves_the_restart_to_a_planned_run(monkeypatch):
    """The run starts its station again itself, with the name and length of its recording."""
    m, _ = make()
    try:
        m.supervisor.start("ism", m.device_key("rtl"), None)
        m.supervisor.stop("ism")
        m.supervisor.get("ism").state = "failed"
        monkeypatch.setattr(m, "planned", lambda device: "a run")
        ext = power.PowerExtension(m, runner=FakeRunner(), settle=0)
        assert ext.tick() == ["rtl"]  # the port is cycled all the same
        assert m.supervisor.get("ism").state == "failed"
    finally:
        m.shutdown()


@pytest.mark.parametrize("reason", ["limit_error", "stall_error"])
def test_auto_power_leaves_local_policy_failures_alone(reason):
    m, _ = make()
    try:
        job = m.supervisor.start("ism", m.device_key("rtl"), None)
        m.supervisor.stop("ism")
        job.state = "failed"
        setattr(job, reason, True)
        run = FakeRunner()
        ext = power.PowerExtension(m, runner=run, settle=0)
        assert ext.tick() == [] and not run.calls
    finally:
        m.shutdown()


def test_auto_power_leaves_new_active_receiver_alone():
    m, _ = make()
    try:
        m.supervisor.start("ism", m.device_key("rtl"), None)
        m.supervisor.stop("ism").state = "failed"
        m.supervisor.start("new", m.device_key("rtl"), None)
        run = FakeRunner()
        ext = power.PowerExtension(m, runner=run, settle=0)
        assert ext.tick() == [] and not run.calls
    finally:
        m.shutdown()


def test_tick_cycles_a_radio_that_dropped_off_while_in_use():
    m, backend = make()
    m.start_station("ism")
    ext = power.PowerExtension(m, runner=FakeRunner(), settle=0)
    assert ext.tick() == []  # running fine: remembered as active
    backend.unplug("rtlsdr:1")
    assert ext.tick() == ["rtl"]
    assert "dropped off the bus while ism ran" in ext.last["rtl"]["reason"]
    # Still gone: the restart failed and is reported, nothing cycles again (cooldown).
    assert "restart_error" in ext.last["rtl"]
    assert ext.tick() == []
    m.shutdown()


def test_auto_power_waits_for_tx_and_rechecks_before_restart(monkeypatch):
    m, _ = make()
    guard = TxGuard(m, GuardConfig())
    try:
        m.supervisor.start("ism", m.device_key("rtl"), None)
        m.supervisor.stop("ism").state = "failed"
        run = FakeRunner()
        ext = power.PowerExtension(m, runner=run, settle=0)
        guard.begin(433_000_000)
        assert ext.tick() == [] and not run.calls
        guard.end()

        def settle(_):
            guard.begin(433_000_000)
            return False

        monkeypatch.setattr(ext._stop, "wait", settle)
        assert ext.tick() == ["rtl"]
        assert m.supervisor.get("ism").state == "failed"
        assert "TX guard" in ext.last["rtl"]["restart_error"]
        guard.end()
    finally:
        m.shutdown()


def test_routes(client_factory=None):
    from fastapi.testclient import TestClient
    from sdrbox.web import create_app

    m, _ = make()
    run = FakeRunner()
    ext = power.PowerExtension(m, runner=run)
    app = create_app(m, autostart=False, health_interval=3600, extensions=[ext])
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        assert c.post("/api/devices/rtl/power-cycle").json()["ok"]
        assert c.post("/api/devices/nope/power-cycle").status_code == 404
        assert c.post("/api/devices/air/power-cycle").status_code == 409
        run.code = 1
        assert c.post("/api/devices/rtl/power-cycle").status_code == 502
        assert c.get("/api/status").json()["power"]["auto"] is False


def test_loop_runs_tick(monkeypatch):
    m, _ = make()
    ext = power.PowerExtension(m, auto=True, runner=FakeRunner(), interval=0.01)
    ticks = []
    monkeypatch.setattr(ext, "tick", lambda: ticks.append(1) or (_ for _ in ()).throw(OSError("x")))
    ext.start()
    assert wait_for(lambda: len(ticks) >= 2)
    ext.stop()
    assert any(f["data"].get("event") == "power-watch-error" for f in m.feed)


def test_make_extension_and_serve_args():
    import argparse

    m, _ = make()
    p = argparse.ArgumentParser()
    power.add_serve_args(p)
    a = p.parse_args(["--auto-power-cycle", "--power-cooldown", "5"])
    ext = power.make_extension(a, m.config, m)
    assert ext.auto and ext.cooldown == 5
    assert power.make_extension(a, cfg.parse({"devices": {}, "stations": {}}), m) is None


def test_cli(tmp_path):
    import yaml

    path = tmp_path / "s.yaml"
    path.write_text(yaml.safe_dump(RAW))

    def a(**kw):
        return SimpleNamespace(
            **{"config": str(path), "uhubctl": "uhubctl", "dry_run": False, **kw}
        )

    out = io.StringIO()
    assert power.cmd_power_cycle(a(device="rtl", dry_run=True), out) == 0
    assert out.getvalue().startswith("uhubctl --location 1-1")
    out = io.StringIO()
    assert power.cmd_power_cycle(a(device="rtl"), out, runner=FakeRunner()) == 0
    assert "power cycled" in out.getvalue()
    assert power.cmd_power_cycle(a(device="rtl"), io.StringIO(), runner=FakeRunner(1)) == 1
    assert power.cmd_power_cycle(a(device="air"), io.StringIO()) == 2
    assert power.cmd_power_cycle(a(device="zz"), io.StringIO()) == 2
    assert power.cmd_power_cycle(a(device="rtl", config=str(tmp_path / "x")), io.StringIO()) == 2


def test_run_helper():
    assert power.run(["echo", "ok"], 5) == (0, "ok")
    assert power.run(["/nonexistent"], 5)[0] == 127
    assert power.run(["sleep", "3"], 0.1)[0] == 124


def test_run_helper_bounds_flood_timeout_and_invalid_utf8():
    code, detail = power.run(
        py(f"import os; os.write(1, b'x' * {power.POWER_STDOUT_LIMIT + 1})"), 5
    )
    assert code == 125 and "exceeded" in detail
    assert len(detail.encode()) <= power.POWER_DETAIL_LIMIT

    code, detail = power.run(py("import time; time.sleep(60)"), 0.05)
    assert code == 124 and "second limit" in detail

    code, detail = power.run(py("import os,sys; os.write(2, b'bad-\\xff-line\\n'); sys.exit(3)"), 5)
    assert code == 3 and "bad-\ufffd-line" in detail

"""Remote TDOA nodes: the node agent and the PC that coordinates a run."""

import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.inventory import DEMO_DEVICES, Device
from sdrbox.leases import LeaseManager

from sdrbox import bench, cli, tdoa, tdoa_node
from sdrbox import config as cfg

CHRONY_OK = "A29FC87B,ntp.example,2,1765660000.1,-0.000231,0.0001,0.000412,1.2,0.01,0.1,0.01,0.002,64.4,Normal\n"


def manager_for(tmp_path, devices='  rtl: {match: {driver: rtlsdr, serial: "00000001"}}\n'):
    tmp_path.mkdir(parents=True, exist_ok=True)
    p = tmp_path / "st.yaml"
    p.write_text(f"devices:\n{devices}stations: {{}}\n")
    found = [Device.from_kwargs(d) for d in DEMO_DEVICES]
    return SimpleNamespace(
        resolved=cfg.resolve(cfg.load(p), found),
        leases=LeaseManager(),
        publish=lambda *a: None,
        settings=SimpleNamespace(data_dir=tmp_path / "data"),
    )


class NodeRunner:
    """Fake `sdrdsp tdoa record`: writes <node>.sigmf-* (or fails), answers chronyc."""

    def __init__(self, code=0, chrony=CHRONY_OK, write=None):
        self.calls = []
        self.code = code
        self.chrony = chrony
        self.write = write

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == "chronyc":
            return (0, self.chrony) if self.chrony else (1, "506 Cannot talk to daemon")
        if self.code:
            return self.code, "error: radio not found"
        folder = Path(argv[argv.index("record") + 2])
        node = argv[argv.index("--node") + 1]
        folder.mkdir(parents=True, exist_ok=True)
        if self.write:
            self.write(folder, node, argv)
        else:
            (folder / f"{node}.sigmf-data").write_bytes(b"\1" * 32)
            (folder / f"{node}.sigmf-meta").write_text("{}")
        return 0, json.dumps({"event": "tdoa_record", "late_s": 0.0004}) + "\n"


def agent_for(tmp_path, runner=None, clock=time.time, **kw):
    m = manager_for(tmp_path)
    nc = tdoa_node.NodeConfig(device="rtl", name="pi-far", **kw)
    return tdoa_node.Agent(
        nc, manager=m, data_dir=tmp_path / "data", runner=runner or NodeRunner(), clock=clock
    )


def wait_done(agent, rid, timeout=5):
    t = time.monotonic() + timeout
    while agent.recordings[rid].state in ("waiting", "recording"):
        assert time.monotonic() < t
        time.sleep(0.01)
    return agent.recordings[rid]


# ------------------------------------------------------------------ config


def test_parse_node_section():
    assert tdoa_node.parse(None) is None
    nc = tdoa_node.parse({"device": "rtl", "name": "pi-far", "max_seconds": 5, "format": "ci8"})
    assert (nc.device, nc.name, nc.max_seconds, nc.format) == ("rtl", "pi-far", 5.0, "ci8")
    sized = tdoa_node.parse(
        {
            "device": "rtl",
            "max_record_bytes": "32 MiB",
            "max_records": 4,
            "max_spool_bytes": "128 MiB",
            "min_free_bytes": "64 MiB",
        }
    )
    assert sized.max_record_bytes == 32 << 20
    assert sized.max_records == 4 and sized.max_spool_bytes == 128 << 20
    assert tdoa_node.parse({"device": "rtl"}).name  # host name by default
    for bad, msg in [
        ({}, "needs device"),
        ({"device": "rtl", "colour": 1}, "unknown key"),
        ({"device": "rtl", "format": "wav"}, "format"),
        ({"device": "rtl", "name": "a b"}, "name may use"),
        ({"device": "rtl", "name": "bad\n"}, "name may use"),
        ({"device": "rtl", "max_seconds": 100}, "max_seconds"),
        ({"device": "rtl", "max_seconds": "x"}, "tdoa_node:"),
        ({"device": "rtl", "max_rate": "nan"}, "tdoa_node"),
        ({"device": "rtl", "max_record_bytes": "1 KiB"}, "max_record_bytes"),
        ({"device": "rtl", "max_records": 0}, "max_records"),
        (
            {"device": "rtl", "max_record_bytes": "4 MiB", "max_spool_bytes": "2 MiB"},
            "at least max_record_bytes",
        ),
        ({"device": "rtl", "min_free_bytes": (1 << 40) + 1}, "min_free_bytes"),
    ]:
        with pytest.raises(cfg.ConfigError, match=msg):
            tdoa_node.parse(bad)


def test_check_command_validates_the_node_section(tmp_path):
    p = tmp_path / "st.yaml"
    p.write_text(
        "devices:\n  rtl: {match: {driver: rtlsdr}}\nstations: {}\ntdoa_node: {device: nope}\n"
    )
    out = __import__("io").StringIO()
    assert cli.main(["--config", str(p), "check"], out=out) == 2
    assert "no device named 'nope'" in out.getvalue()


# ------------------------------------------------------------------- clock


@pytest.mark.parametrize("code", [0, 1, 124, 125, 126])
def test_clock_status_keeps_local_diagnostics_off_the_wire(code):
    status = tdoa_node.chrony_tracking(lambda a, t: (code, "cannot run /private/clock"))
    assert not status["ok"] and status["error"]
    assert "/private/clock" not in str(status)


@pytest.mark.parametrize(
    ("value", "bad"),
    [("-0.000231", "nan"), ("0.000412", "inf"), ("0.000412", "-1"), (",2,", ",0,")],
)
def test_invalid_clock_measurement_is_never_ready(value, bad):
    line = CHRONY_OK.replace(value, bad, 1)
    report = tdoa_node.chrony_tracking(lambda a, t: (0, line))
    assert not report["ok"]
    json.dumps(report, allow_nan=False)


def test_chrony_tracking():
    ok = tdoa_node.chrony_tracking(lambda argv, t: (0, CHRONY_OK))
    assert ok["ok"] and ok["stratum"] == 2 and ok["offset_s"] == pytest.approx(-0.000231)
    far = CHRONY_OK.replace("-0.000231", "0.042")
    assert not tdoa_node.chrony_tracking(lambda a, t: (0, far))["ok"]
    unsynced = CHRONY_OK.replace("Normal", "Not synchronised")
    assert tdoa_node.chrony_tracking(lambda a, t: (0, unsynced))["leap"] == "Not synchronised"
    assert "Cannot talk" in tdoa_node.chrony_tracking(lambda a, t: (1, "506 Cannot talk"))["error"]
    assert "unexpected" in tdoa_node.chrony_tracking(lambda a, t: (0, "a,b\n"))["error"]
    bad = CHRONY_OK.replace(",2,", ",x,", 1)
    assert "unexpected" in tdoa_node.chrony_tracking(lambda a, t: (0, bad))["error"]


# ------------------------------------------------------------------- agent


def test_agent_records_at_the_agreed_time_and_hands_the_file_over(tmp_path):
    runner = NodeRunner()
    agent = agent_for(tmp_path, runner)
    at = time.time() + 2
    rec = agent.request(
        {"id": "run-1", "freq": "194.064M", "seconds": 1, "start_at": at, "gain": 20}
    )
    assert rec.state in ("waiting", "recording", "done")
    rec = wait_done(agent, "run-1")
    assert rec.state == "done" and rec.files == ["pi-far.sigmf-meta", "pi-far.sigmf-data"]
    assert rec.late_s == 0.0004
    cmd = runner.calls[0]
    assert cmd[cmd.index("record") + 1] == "driver=rtlsdr,serial=00000001"
    assert cmd[cmd.index("--start-at") + 1] == f"{at:.6f}"
    assert cmd[-2:] == ["--gain", "20"] and "ci16" in cmd
    assert agent.manager.leases.all() == {}  # radio given back
    assert agent.file("run-1", "pi-far.sigmf-data").read_bytes() == b"\1" * 32
    with pytest.raises(KeyError):
        agent.file("run-1", "../../etc/passwd")
    with pytest.raises(KeyError):
        agent.file("nope", "x")
    with pytest.raises(ValueError, match="exists already"):
        agent.request({"id": "run-1", "freq": "1M", "start_at": at})
    assert agent.delete("run-1") and not (tmp_path / "data" / "tdoa-node" / "run-1").exists()
    assert agent.delete("run-1")  # idempotent and preserves a cancellation tombstone


def test_recording_ids_are_individual_directory_names():
    assert tdoa_node.ID_RE.fullmatch("run.01")
    assert not tdoa_node.ID_RE.fullmatch(".")
    assert not tdoa_node.ID_RE.fullmatch("..")


def test_agent_refuses_bad_requests(tmp_path):
    agent = agent_for(tmp_path, max_seconds=5)
    now = time.time()
    for body, msg in [
        ({"id": "../x", "freq": "1M", "start_at": now + 1}, "id:"),
        ({"id": "bad\n", "freq": "1M", "start_at": now + 1}, "id:"),
        ({"id": "a", "start_at": now + 1}, "missing freq"),
        ({"id": "a", "freq": "lots", "start_at": now + 1}, "."),
        ({"id": "a", "freq": 0, "start_at": now + 1}, "freq must be positive"),
        ({"id": "a", "freq": "1M", "start_at": now + 1, "seconds": 9}, "between 0.05 and 5"),
        ({"id": "a", "freq": "1M", "start_at": now + 1, "rate": "50M"}, "rate must be"),
        ({"id": "a", "freq": "1M", "start_at": now + 1, "gain": float("nan")}, "gain"),
        ({"id": "a", "freq": "1M", "start_at": now + 1, "format": "wav"}, "format"),
        ({"id": "a", "freq": "1M", "start_at": now - 10}, "in the past"),
        ({"id": "a", "freq": "1M", "start_at": now + 1000}, "ahead"),
    ]:
        with pytest.raises(ValueError, match=msg):
            agent.request(body)


def test_agent_busy_radio_missing_radio_and_failed_recording(tmp_path):
    agent = agent_for(tmp_path, NodeRunner(code=1))
    key = agent.manager.resolved["rtl"].device.key
    agent.manager.leases.acquire(key, "adsb")
    body = {"id": "a", "freq": "1M", "start_at": time.time() + 1}
    with pytest.raises(tdoa_node.DeviceBusy):
        agent.request(body)
    assert agent.status()["busy"] == "adsb"
    agent.manager.leases.release(key, "adsb")
    rec = wait_done(agent, agent.request(body).id)
    assert rec.state == "failed" and rec.error == "error: radio not found"
    assert agent.delete("zzz")
    agent.nc.device = "airspy"
    with pytest.raises(RuntimeError, match="no device named"):
        agent.request({**body, "id": "b"})
    assert agent.status()["problem"] == "no device named 'airspy'"


def test_agent_retains_only_a_bounded_failure_tail(tmp_path):
    agent = agent_for(tmp_path, lambda _argv, _timeout: (1, "x" * (tdoa_node.ERROR_MAX * 4)))
    rec = wait_done(
        agent,
        agent.request({"id": "bad", "freq": "1M", "start_at": time.time() + 1}).id,
    )
    assert rec.state == "failed" and len(rec.error) == tdoa_node.ERROR_MAX


def test_agent_drops_recordings_nobody_fetched(tmp_path):
    now = [time.time()]
    agent = agent_for(tmp_path, clock=lambda: now[0])
    wait_done(agent, agent.request({"id": "old", "freq": "1M", "start_at": now[0] + 1}).id)
    now[0] += tdoa_node.KEEP + 10
    agent.cleanup()
    assert agent.recordings == {}


def test_agent_bounds_retained_spool_and_actual_worker_output(tmp_path):
    base = tdoa_node.SIGMF_META_MAX + 1024
    agent = agent_for(
        tmp_path / "fill",
        max_record_bytes=1024,
        max_records=4,
        max_spool_bytes=base + 16,
        min_free_bytes=0,
    )
    now = time.time()
    body = {"freq": "1M", "rate": 100, "seconds": 0.1, "start_at": now + 1}
    first = wait_done(agent, agent.request({**body, "id": "one"}).id)
    assert first.state == "done"
    agent.nc.max_records = 1
    with pytest.raises(ValueError, match="retains at most 1"):
        agent.request({**body, "id": "two"})
    agent.nc.max_records = 4
    with pytest.raises(ValueError, match="max_spool_bytes"):
        agent.request({**body, "id": "two"})
    assert agent.delete("one")
    assert wait_done(agent, agent.request({**body, "id": "two"}).id).state == "done"

    def oversized(folder, node, _argv):
        (folder / f"{node}.sigmf-data").write_bytes(b"x" * 2048)
        (folder / f"{node}.sigmf-meta").write_text("{}")

    over = agent_for(
        tmp_path / "oversized",
        NodeRunner(write=oversized),
        max_record_bytes=1024,
        max_spool_bytes=2 << 20,
        min_free_bytes=0,
    )
    rec = wait_done(over, over.request({**body, "id": "large"}).id)
    assert rec.state == "failed" and "produced 2048 bytes" in rec.error
    assert not rec.folder.exists()


@pytest.mark.parametrize("cancel", [False, True])
def test_agent_keeps_failed_capture_reserved_until_cleanup(tmp_path, monkeypatch, cancel):
    now = time.time()
    agent = agent_for(tmp_path, NodeRunner(code=1), clock=lambda: now, min_free_bytes=0)
    entered, resume = threading.Event(), threading.Event()
    remove = shutil.rmtree

    def paused(path, **kwargs):
        if path == agent.root / "bad":
            entered.set()
            assert resume.wait(5)
        remove(path, **kwargs)

    monkeypatch.setattr(tdoa_node.shutil, "rmtree", paused)
    rec = agent.request({"id": "bad", "freq": "1M", "start_at": now + 1})
    try:
        assert entered.wait(5)
        assert rec.state == "recording"
        assert rec.error is None
        assert agent.status()["retained_bytes"] == rec.reserved_bytes
        if cancel:
            assert agent.delete("bad")
            assert agent.recordings["bad"] is rec
    finally:
        resume.set()
    deadline = time.monotonic() + 5
    while rec.state == "recording":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert rec.state == "failed" and "radio not found" in rec.error
    assert ("bad" in agent.recordings) is not cancel
    assert agent.status()["retained_bytes"] == 0


def test_agent_rejects_overlapping_captures_and_discards_cancelled_files(tmp_path):
    entered, resume = threading.Event(), threading.Event()

    def write(folder, node, _argv):
        entered.set()
        assert resume.wait(5)
        (folder / f"{node}.sigmf-data").write_bytes(b"abc")
        (folder / f"{node}.sigmf-meta").write_text("{}")

    now = time.time()
    agent = agent_for(tmp_path, NodeRunner(write=write), clock=lambda: now, min_free_bytes=0)
    body = {"freq": "1M", "start_at": now + 1}
    rec = agent.request({**body, "id": "one"})
    try:
        assert entered.wait(5)
        assert agent.delete("one")
        with pytest.raises(tdoa_node.DeviceBusy):
            agent.request({**body, "id": "two"})
    finally:
        resume.set()
    deadline = time.monotonic() + 5
    while "one" in agent.recordings:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    assert not rec.folder.exists() and not rec.files
    assert wait_done(agent, agent.request({**body, "id": "two"}).id).state == "done"
    assert agent.status()["busy"] is None


def test_agent_keeps_expired_id_until_directory_is_removed(tmp_path, monkeypatch):
    now = [time.time()]
    agent = agent_for(tmp_path, clock=lambda: now[0], min_free_bytes=0)

    def submit():
        return agent.request({"id": "same", "freq": "1M", "start_at": now[0] + 1})

    rec = wait_done(agent, submit().id)
    now[0] += tdoa_node.KEEP + 1
    remove = shutil.rmtree

    def check_expiring(path, **kwargs):
        if path == rec.folder:
            with pytest.raises(KeyError):
                agent.file(rec.id, rec.files[0])
            with pytest.raises(ValueError, match="exists already"):
                submit()
        remove(path, **kwargs)

    monkeypatch.setattr(tdoa_node.shutil, "rmtree", check_expiring)
    agent.cleanup()
    assert not rec.folder.exists()
    assert wait_done(agent, submit().id).state == "done"


def test_agent_reserves_capacity_and_cancels_late_posts(tmp_path, monkeypatch):
    agent = agent_for(
        tmp_path,
        max_record_bytes=1024,
        max_spool_bytes=2 << 20,
        min_free_bytes=1000,
    )
    usage = shutil.disk_usage(agent.root)
    monkeypatch.setattr(
        tdoa_node.shutil,
        "disk_usage",
        lambda _path: type(usage)(usage.total, usage.used, 1200),
    )
    body = {
        "id": "space",
        "freq": "1M",
        "rate": 100,
        "seconds": 0.1,
        "start_at": time.time() + 1,
    }
    with pytest.raises(ValueError, match="free bytes"):
        agent.request(body)
    assert agent.delete("late")
    with pytest.raises(ValueError, match="cancelled"):
        agent.request({**body, "id": "late"})
    assert "late" not in agent.recordings


def test_agent_cleans_inaccessible_restart_spool(tmp_path):
    stale = tmp_path / "data" / "tdoa-node" / "old-run"
    stale.mkdir(parents=True)
    (stale / "pi-far.sigmf-data").write_bytes(b"old")
    agent_for(tmp_path)
    assert not stale.exists()


def test_agent_status_reports_clock_and_radio(tmp_path):
    agent = agent_for(tmp_path)
    st = agent.status()
    assert st["node"] == "pi-far" and st["radio"] == "driver=rtlsdr,serial=00000001"
    assert st["clock"]["ok"] and st["busy"] is None


# ------------------------------------------------------------------ routes


def node_app(tmp_path, runner=None, token=None):
    from sdrbox.web import create_app  # noqa: F401  (same middleware as serve)

    m = manager_for(tmp_path)
    config = SimpleNamespace(sections={"tdoa_node": {"device": "rtl", "name": "pi-far"}})
    ext = tdoa_node.make_extension(SimpleNamespace(), config, m)
    ext.agent.runner = runner or NodeRunner()
    app = FastAPI()
    ext.routes(app)
    return TestClient(app), ext


def test_routes(tmp_path):
    client, ext = node_app(tmp_path)
    assert client.get("/api/tdoa-node").json()["node"] == "pi-far"
    at = time.time() + 1
    r = client.post("/api/tdoa-node/record", json={"id": "r1", "freq": "194M", "start_at": at})
    assert r.status_code == 202
    wait_done(ext.agent, "r1")
    assert client.get("/api/tdoa-node/record/r1").json()["state"] == "done"
    assert client.get("/api/tdoa-node/record/r1/pi-far.sigmf-data").content == b"\1" * 32
    assert client.get("/api/tdoa-node/record/r1/other").status_code == 404
    assert client.get("/api/tdoa-node/record/r9").status_code == 404
    assert client.delete("/api/tdoa-node/record/r1").json() == {"deleted": "r1"}
    assert client.delete("/api/tdoa-node/record/r1").status_code == 200
    assert client.post("/api/tdoa-node/record", content=b"[1]").status_code == 400
    # Refused either way: the framework's version decides whether it or the node says so.
    assert client.post("/api/tdoa-node/record", content=b"{nope").status_code in (400, 422)
    assert client.post("/api/tdoa-node/record", json={"id": "x"}).status_code == 400
    key = ext.agent.manager.resolved["rtl"].device.key
    ext.agent.manager.leases.acquire(key, "adsb")
    r = client.post("/api/tdoa-node/record", json={"id": "r2", "freq": "1M", "start_at": at})
    assert r.status_code == 409
    ext.agent.nc.device = "gone"
    r = client.post("/api/tdoa-node/record", json={"id": "r3", "freq": "1M", "start_at": at})
    assert r.status_code == 503
    assert ext.status() == {"node": "pi-far", "recordings": 0}
    assert tdoa_node.make_extension(SimpleNamespace(), SimpleNamespace(sections={}), None) is None


def test_serve_app_requires_token_and_header_for_the_node_api(example_config_path, tmp_path):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager
    from sdrbox.supervisor import Supervisor
    from sdrbox.web import create_app

    conf = cfg.load(example_config_path)
    m = Manager(
        conf,
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    conf.sections["tdoa_node"] = {"device": next(iter(conf.devices)), "name": "pi-far"}
    ext = tdoa_node.make_extension(SimpleNamespace(), conf, m)
    app = create_app(m, autostart=False, health_interval=3600, extensions=[ext], token="s3cret")
    with TestClient(app) as client:
        assert client.get("/api/tdoa-node").status_code == 401
        ok = client.get("/api/tdoa-node", headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200 and ok.json()["node"] == "pi-far"
        r = client.post(
            "/api/tdoa-node/record",
            json={"id": "a", "freq": "1M", "start_at": time.time() + 1},
            headers={"Authorization": "Bearer s3cret"},
        )
        assert r.status_code == 403  # no X-Sdrbox header


# ---------------------------------------------------------- PC coordination

NODES = """
[nodes.pc]
lat = 47.0
lon = 8.0
alt = 450
device = "rtlsdr:serial=00000001"
[nodes.pi]
lat = 47.03
lon = 8.01
alt = 460
device = "driver=remote,remote=tcp://127.0.0.1:{port},remote:driver=rtlsdr"
[nodes.east]
lat = 47.005
lon = 8.05
alt = 455
agent = "http://far.example:8080/"
token_file = "{token}"
ca_cert = "/ca.crt"
[references.dab]
lat = 47.06
lon = 8.08
alt = 900
offset = "-600k"
bandwidth = "1.5M"
[target]
lat = 47.012
lon = 8.021
alt = 450
offset = "+700k"
bandwidth = "200k"
"""


@pytest.fixture
def nodes(tmp_path):
    (tmp_path / "token").write_text("s3cret\n")
    p = tmp_path / "nodes.toml"
    p.write_text(NODES.format(port=1, token=tmp_path / "token"))
    return p


class Bridge:
    """http() for the Hunter that talks to a node app through TestClient."""

    def __init__(self, client, fail_post=None):
        self.clients = client if isinstance(client, dict) else {"far.example": client}
        self.calls = []
        self.fail_post = fail_post

    def __call__(self, method, url, token, body, timeout):
        host, path = url.split("://", 1)[1].split(":8080", 1)
        self.calls.append((method, path, token))
        if method == "POST" and self.fail_post:
            return self.fail_post
        r = self.clients[host].request(method, path, json=body)
        return r.status_code, r.content


class PcRunner:
    def __init__(self, fix=None, capture=None):
        self.calls = []
        self.fix = fix or {"event": "tdoa", "lat": 47.012, "lon": 8.021}
        self.capture = capture

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        step = argv[argv.index("tdoa") + 1]
        if step == "capture":
            folder = Path(argv[argv.index("tdoa") + 3])
            folder.mkdir(parents=True, exist_ok=True)
            if self.capture:
                self.capture(folder, argv)
            return 0, ""
        return 0, json.dumps(self.fix) + "\n"


def test_hunter_runs_remote_agents_and_local_radios_together(nodes, tmp_path):
    client, ext = node_app(tmp_path / "node")
    bridge = Bridge(client)
    runner = PcRunner()
    hc = tdoa.HuntConfig(nodes=nodes, freq=194.064e6, seconds=0.2, every=10, lead=1.0)
    h = tdoa.Hunter(
        hc, data_dir=tmp_path / "pc", fixes=tmp_path / "fx.jsonl", runner=runner, http=bridge
    )
    before = time.time()
    fix = h.run()
    after = time.time()
    assert "error" not in fix, fix
    capture, locate = runner.calls
    assert capture[capture.index("--only") + 1] == "pc,pi"
    start_at = float(capture[capture.index("--start-at") + 1])
    # The start is `lead` after the moment the run scheduled it, somewhere
    # inside h.run() (comparing with time.time() after the run failed on a
    # loaded runner, where the run itself took more than half a second).
    assert before + hc.lead - 1e-3 <= start_at <= after + hc.lead + 1e-3
    assert locate[-2:] == ["--max-offset", "0.05"]
    methods = [c[0] for c in bridge.calls]
    assert methods[0] == "POST" and methods[-1] == "DELETE" and bridge.calls[0][2] == "s3cret"
    folder = tmp_path / "pc" / "tdoa" / fix["run"]
    assert (folder / "east.sigmf-meta").exists()  # renamed from pi-far.sigmf-meta
    assert ext.agent.recordings == {}  # deleted on the node after the download


def test_hunter_cancels_when_a_node_refuses(nodes, tmp_path):
    client, _ext = node_app(tmp_path / "node")
    bridge = Bridge(client, fail_post=(409, b'{"detail": "device rtl is busy (adsb)"}'))
    runner = PcRunner()
    hc = tdoa.HuntConfig(nodes=nodes, freq=194.064e6, seconds=0.2, every=10, lead=1.0)
    h = tdoa.Hunter(hc, data_dir=tmp_path / "pc", runner=runner, http=bridge, fixes=tmp_path / "f")
    assert h.run() == {"error": "node east: device rtl is busy (adsb)"}
    assert runner.calls == []
    bridge.fail_post = (0, b"timed out")
    assert h.run()["error"] == "node east: timed out"


def test_hunter_rejects_run_budget_before_starting_any_radio(nodes, tmp_path):
    client, _ext = node_app(tmp_path / "node")
    bridge = Bridge(client)
    runner = PcRunner()
    hc = tdoa.HuntConfig(
        nodes=nodes,
        freq=194.064e6,
        rate=2.4e6,
        seconds=1,
        every=10,
        lead=1.0,
        max_run_bytes=1 << 20,
    )
    h = tdoa.Hunter(
        hc, data_dir=tmp_path / "pc", fixes=tmp_path / "fx.jsonl", runner=runner, http=bridge
    )
    result = h.run()
    assert "max_run_bytes" in result["error"]
    assert bridge.calls == [] and runner.calls == []


def test_agent_fanout_has_one_aggregate_deadline(tmp_path, monkeypatch):
    agents = [
        {"name": f"n{i}", "agent": f"http://n{i}.example", "token_file": ""} for i in range(64)
    ]
    calls = []
    lock = threading.Lock()
    dispatched = threading.Event()
    release = threading.Event()

    def slow(method, url, token, body, timeout):
        with lock:
            calls.append((method, body and body["start_at"], timeout))
            if len(calls) >= 2:
                dispatched.set()
        release.wait(2)  # deliberately ignores its requested per-call timeout
        return 0, b"slow node"

    monkeypatch.setattr(tdoa, "AGENT_CONTROL_TIMEOUT", 0.02)
    monkeypatch.setattr(tdoa, "AGENT_FANOUT_DEADLINE", 0.05)
    monkeypatch.setattr(tdoa, "AGENT_CLEANUP_DEADLINE", 0.05)
    h = tdoa.Hunter(
        tdoa.HuntConfig(nodes=tmp_path / "unused", freq=1e8),
        data_dir=tmp_path,
        http=slow,
    )
    # Thread startup can consume the entire 50 ms budget on busy CI hosts.
    # Keep the real pool, wait and wall-clock bounds. Freeze only the dispatch
    # clock so queued callbacks do not expire before a worker can run.
    pool = tdoa._agent_pool()
    real_wait = tdoa.wait
    monkeypatch.setattr(tdoa, "time", SimpleNamespace(monotonic=lambda: 0.0))

    def wait_after_dispatch(futures, timeout):
        assert dispatched.wait(1)
        return real_wait(futures, timeout=timeout)

    def release_workers():
        release.set()
        end = time.monotonic() + 2
        while pool.tasks.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.01)
        assert pool.tasks.unfinished_tasks == 0

    monkeypatch.setattr(tdoa, "wait", wait_after_dispatch)
    start_at = time.time() + 2
    try:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="deadline exceeded"):
            h._ask_agents(agents, "run", start_at)
        assert time.monotonic() - started < 1  # an agent blocks for 2 s
    finally:
        release_workers()
    posted_starts = [start for method, start, _ in calls if method == "POST"]
    assert len(posted_starts) >= 2 and set(posted_starts) == {start_at}
    calls.clear()
    dispatched.clear()
    release.clear()
    try:
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="deadline exceeded"):
            h._fetch_agents([(agent, None, "run") for agent in agents], tmp_path / "downloads")
        assert time.monotonic() - started < 1
    finally:
        release_workers()
    assert any(method == "GET" for method, *_ in calls)


def test_agent_fanout_skips_calls_expired_before_dispatch(monkeypatch):
    pool = tdoa._agent_pool()
    now = 0.0

    def delayed_pool():
        nonlocal now
        now += 0.075
        return pool

    monkeypatch.setattr(tdoa, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(tdoa, "_agent_pool", delayed_pool)
    calls = []
    results = tdoa._fanout(list(range(64)), lambda i, left: calls.append(i), 0.05)
    assert len(results) == 64 and all(isinstance(r, TimeoutError) for r in results)
    assert calls == []


def test_hunter_reports_a_failed_remote_recording(nodes, tmp_path):
    client, ext = node_app(tmp_path / "node", runner=NodeRunner(code=1))
    hc = tdoa.HuntConfig(nodes=nodes, freq=194.064e6, seconds=0.2, every=10, lead=0.5)
    h = tdoa.Hunter(
        hc, data_dir=tmp_path / "pc", runner=PcRunner(), http=Bridge(client), fixes=tmp_path / "f"
    )
    assert h.run() == {"error": "node east: error: radio not found"}
    assert ext.agent.recordings == {}


def test_hunter_cleans_remote_after_local_or_download_failure(nodes, tmp_path):
    for failure in ("local", "download"):
        client, ext = node_app(tmp_path / failure)
        bridge = Bridge(client)

        class FailingLocal(PcRunner):
            def __call__(self, argv, timeout):
                if argv[argv.index("tdoa") + 1] == "capture":
                    self.calls.append(list(argv))
                    return 1, "local recording failed"
                return super().__call__(argv, timeout)

        downloader = None
        runner = FailingLocal() if failure == "local" else PcRunner()
        if failure == "download":

            def downloader(*args):
                return 502, b"truncated transfer"

        h = tdoa.Hunter(
            tdoa.HuntConfig(nodes=nodes, freq=194.064e6, seconds=0.2, every=10, lead=0.5),
            data_dir=tmp_path / f"pc-{failure}",
            fixes=tmp_path / f"{failure}.jsonl",
            runner=runner,
            http=bridge,
            downloader=downloader,
        )
        result = h.run()
        assert "error" in result
        assert any(method == "DELETE" for method, *_ in bridge.calls)
        end = time.monotonic() + 5
        while ext.agent.recordings and time.monotonic() < end:
            time.sleep(0.01)
        assert ext.agent.recordings == {}


def test_hunter_with_only_agents_skips_the_local_capture(tmp_path):
    (tmp_path / "t").write_text("x")
    p = tmp_path / "n.toml"
    p.write_text(
        "".join(
            f'[nodes.n{i}]\nlat = 47.0{i}\nlon = 8.0\nagent = "http://far{i}:8080"\n'
            for i in range(3)
        )
    )
    clients = {f"far{i}": node_app(tmp_path / f"node{i}")[0] for i in range(3)}
    runner = PcRunner()
    hc = tdoa.HuntConfig(nodes=p, freq=1e8, seconds=0.2, every=10, lead=0.5)
    h = tdoa.Hunter(
        hc, data_dir=tmp_path / "pc", runner=runner, http=Bridge(clients), fixes=tmp_path / "f"
    )
    fix = h.run()
    assert "error" not in fix and [c[c.index("tdoa") + 1] for c in runner.calls] == ["locate"]


def test_simulated_hunt_with_agents_offsets_the_nodes(nodes, tmp_path):
    runner = PcRunner()
    hc = tdoa.HuntConfig(nodes=nodes, freq=1e8, seconds=0.2, every=10)
    h = tdoa.Hunter(hc, data_dir=tmp_path, runner=runner, simulate=True, fixes=tmp_path / "f")
    h.run()
    sim, loc = runner.calls
    assert sim[sim.index("--offset-ms") + 1] == "30" and "--max-offset" in loc


def test_nodes_health(nodes, tmp_path):
    import socket

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(8)
    nodes.write_text(NODES.format(port=srv.getsockname()[1], token=tmp_path / "token"))
    client, ext = node_app(tmp_path / "node")
    hc = tdoa.HuntConfig(nodes=nodes, freq=1e8, seconds=0.2, every=10)
    h = tdoa.Hunter(hc, data_dir=tmp_path, http=Bridge(client))
    # Warm-up: the first in-process request pays for app start-up, which on a
    # loaded runner skews the measured clock offset past the 25 ms limit.
    h.nodes_health()
    rows = {r["name"]: r for r in h.nodes_health()}
    srv.close()
    assert rows["pc"] == {"name": "pc", "mode": "local", "ok": True}
    assert rows["pi"]["mode"] == "soapyremote" and rows["pi"]["ok"] and "rtt_ms" in rows["pi"]
    east = rows["east"]
    assert east["mode"] == "agent" and east["ok"], east
    assert abs(east["clock_offset_ms"]) < 50 and east["chrony"]["ok"]
    # A node that asks chronyc for long: its clock is right all the same.
    quick = ext.agent.runner
    ext.agent.runner = lambda *a, **k: time.sleep(0.2) or quick(*a, **k)
    east = {r["name"]: r for r in h.nodes_health()}["east"]
    assert east["ok"] and east["rtt_ms"] >= 200, east
    ext.agent.runner = quick
    # A node whose clock is 80 ms off, a busy radio, an unreachable node.
    ext.agent.clock = lambda: time.time() + 0.08
    key = ext.agent.manager.resolved["rtl"].device.key
    ext.agent.manager.leases.acquire(key, "adsb")
    east = {r["name"]: r for r in h.nodes_health()}["east"]
    assert not east["ok"] and "radio busy (adsb)" in east["error"]
    # The offset is measured over a round trip, so it is 80 ms give or take
    # half the trip; on a loaded runner that has been 78 ms (seen in a
    # random-order run), so read the number instead of matching "+8".
    offset = int(re.search(r"clock \+(\d+) ms", east["error"])[1])
    assert 60 <= offset <= 100, east["error"]
    h.http = lambda *a: (0, b"connection refused")
    rows = {r["name"]: r for r in h.nodes_health()}
    assert rows["east"]["error"] == "connection refused" and not rows["pi"]["ok"]
    assert tdoa.node_mode({"device": ""}) == "none"
    assert tdoa._soapy_host("driver=remote,remote=tcp://[::1]:55132") == ("::1", 55132)
    assert tdoa._soapy_host("driver=remote") is None


def test_nodes_command_and_route(nodes, tmp_path, monkeypatch, capsys):
    st = tmp_path / "st.yaml"
    st.write_text(f"devices: {{}}\nstations: {{}}\ntdoa: {{nodes: {nodes}, freq: 194.064M}}\n")
    monkeypatch.setattr(
        tdoa.Hunter,
        "nodes_health",
        lambda self: [
            {"name": "pc", "mode": "local", "ok": True},
            {
                "name": "east",
                "mode": "agent",
                "ok": False,
                "error": "connection refused",
                "agent": "http://x",
            },
            {"name": "pi", "mode": "agent", "ok": True, "rtt_ms": 41.2, "clock_offset_ms": -3.1},
        ],
    )
    import io

    out = io.StringIO()
    assert cli.main(["--config", str(st), "tdoa", "nodes"], out=out) == 1
    text = out.getvalue()
    assert "east" in text and "connection refused" in text and "41 ms" in text and "-3.1 ms" in text
    out = io.StringIO()
    cli.main(["--config", str(st), "tdoa", "nodes", "--json"], out=out)
    assert json.loads(out.getvalue())[0]["name"] == "pc"


def test_http_helper_against_a_real_server(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_POST(self):
            seen["auth"] = self.headers.get("Authorization")
            seen["csrf"] = self.headers.get("X-Sdrbox")
            seen["body"] = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(202)
            self.end_headers()
            self.wfile.write(b'{"state": "waiting"}')

        def do_GET(self):
            if self.path == "/data":
                body = b"recording"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/large":
                body = b"x" * 100
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/stream-large":
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"x" * 100)
                return
            if self.path == "/truncated":
                self.send_response(200)
                self.send_header("Content-Length", "100")
                self.end_headers()
                self.wfile.write(b"short")
                self.close_connection = True
                return
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b'{"detail": "no recording x"}')

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_port}"
    assert tdoa.http("POST", url + "/r", "tok", {"a": 1}, 5) == (202, b'{"state": "waiting"}')
    assert seen == {"auth": "Bearer tok", "csrf": "1", "body": {"a": 1}}
    status, body = tdoa.http("GET", url + "/r/x", None, None, 5)
    assert status == 404 and tdoa._detail(status, body) == "no recording x"
    target = tmp_path / "record.sigmf-data"
    assert tdoa.download(url + "/data", None, target, 5, 100) == (200, b"")
    assert target.read_bytes() == b"recording"
    too_large = tmp_path / "large.sigmf-data"
    status, body = tdoa.download(url + "/large", None, too_large, 5, 10)
    assert status == 413 and b"exceeds 10 bytes" in body
    assert not too_large.exists() and list(tmp_path.glob("tmp*")) == []
    # A lying or absent Content-Length is still bounded while streaming. An
    # interrupted transfer never replaces an existing complete recording.
    too_large.write_bytes(b"existing")
    status, body = tdoa.download(url + "/stream-large", None, too_large, 5, 10)
    assert status == 413 and b"exceeds 10 bytes" in body
    assert too_large.read_bytes() == b"existing" and list(tmp_path.glob("tmp*")) == []
    status, body = tdoa.download(url + "/truncated", None, too_large, 5, 100)
    assert status == 502 and b"incomplete download" in body
    assert too_large.read_bytes() == b"existing" and list(tmp_path.glob("tmp*")) == []
    srv.shutdown()
    assert tdoa.http("GET", url, None, None, 1)[0] == 0
    assert tdoa._detail(500, b"oops") == "oops" and tdoa._detail(0, b"") == "no answer"


def test_node_token_file_is_small_regular_and_not_a_link_or_fifo(tmp_path):
    node = {"name": "remote", "token_file": str(tmp_path / "token")}
    (tmp_path / "token").write_text("secret\n")
    assert tdoa._token(node) == "secret"
    (tmp_path / "token").write_bytes(b"x" * (tdoa.TOKEN_MAX_BYTES + 1))
    with pytest.raises(RuntimeError, match="exceeds"):
        tdoa._token(node)
    (tmp_path / "target").write_text("secret")
    (tmp_path / "token").unlink()
    (tmp_path / "token").symlink_to(tmp_path / "target")
    with pytest.raises(RuntimeError, match=r"symbolic links|Too many levels"):
        tdoa._token(node)
    if hasattr(__import__("os"), "mkfifo"):
        (tmp_path / "token").unlink()
        __import__("os").mkfifo(tmp_path / "token")
        started = time.monotonic()
        with pytest.raises(RuntimeError, match="regular file"):
            tdoa._token(node)
        assert time.monotonic() - started < 1


def test_http_absolute_deadline_stops_a_trickle_peer():
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Trickle(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(100):
                    self.wfile.write(b"x")
                    self.wfile.flush()
                    time.sleep(0.02)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    started = time.monotonic()
    status, body = tdoa.http("GET", f"http://127.0.0.1:{srv.server_port}/", None, None, 0.1)
    elapsed = time.monotonic() - started
    srv.shutdown()
    assert status == 0 and elapsed < 0.6
    assert any(word in body.lower() for word in (b"timed out", b"closed", b"deadline"))


def test_http_never_reconnects_after_watchdog_closes_the_connected_socket(monkeypatch):
    calls = {"connect": 0, "request": 0, "sent": 0}

    class Sock:
        def shutdown(self, _how):
            pass

        def close(self):
            pass

    class Connection:
        def __init__(self, host, port, timeout):
            self.sock = None
            self.auto_open = 1

        def connect(self):
            calls["connect"] += 1
            self.sock = Sock()

        def request(self, method, path, body=None, headers=None):
            calls["request"] += 1
            self.sock = None  # watchdog closes in the post-check/pre-send gap
            if self.auto_open:
                self.connect()
            if self.sock is None:
                raise tdoa.http_client.NotConnected()
            calls["sent"] += 1

        def getresponse(self):
            raise AssertionError("request must not be sent")

        def close(self):
            self.sock = None

    monkeypatch.setattr(tdoa.http_client, "HTTPConnection", Connection)
    assert tdoa.http("POST", "http://node.invalid/r", None, {"id": "late"}, 1)[0] == 0
    assert calls == {"connect": 1, "request": 1, "sent": 0}
    status, body = tdoa.http("GET", "http://:pw@node.invalid/", None, None, 1)
    assert status == 0 and b"without user information" in body


def test_https_node_uses_its_configured_ca(tmp_path, monkeypatch):
    seen = {}

    class Context:
        def load_verify_locations(self, *, cadata):
            seen["cadata"] = cadata

    marker = Context()

    class TLSConnection:
        def __init__(self, host, port, timeout, context):
            self.sock = None
            seen.update(host=host, port=port, context=context)

        def connect(self):
            raise OSError("test stop")

        def close(self):
            pass

    monkeypatch.setattr(tdoa.ssl, "create_default_context", lambda: marker)
    monkeypatch.setattr(tdoa.http_client, "HTTPSConnection", TLSConnection)
    ca = tmp_path / "ca.crt"
    ca.write_text("TEST CA")
    assert tdoa.http("GET", "https://node.example:8080/x", None, None, 1, str(ca))[0] == 0
    assert seen == {
        "cadata": "TEST CA",
        "host": "node.example",
        "port": 8080,
        "context": marker,
    }
    status, body = tdoa.http("GET", "http://node.example/x", None, None, 1, "/ca.crt")
    assert status == 0 and b"only valid for an https" in body


def test_repeated_node_health_has_one_bounded_daemon_pool(tmp_path, monkeypatch):
    gate = threading.Event()
    entered = 0
    lock = threading.Lock()

    def stuck(_method, _url, _token, _body, _timeout):
        nonlocal entered
        with lock:
            entered += 1
        gate.wait(5)
        return 0, b"late"

    nodes = tmp_path / "nodes.toml"
    nodes.write_text(
        "".join(
            f'[nodes.n{i}]\nlat = 47\nlon = 8\nagent = "http://n{i}.invalid"\n' for i in range(64)
        )
    )
    monkeypatch.setattr(tdoa, "AGENT_FANOUT_DEADLINE", 0.02)
    hunter = tdoa.Hunter(tdoa.HuntConfig(nodes=nodes, freq=1e8), data_dir=tmp_path, http=stuck)
    for _ in range(4):
        rows = hunter.nodes_health()
        assert len(rows) == 64 and all(not row["ok"] for row in rows)
    workers = [thread for thread in threading.enumerate() if thread.name.startswith("tdoa-agent-")]
    assert len(workers) == tdoa.AGENT_WORKERS and all(thread.daemon for thread in workers)
    assert entered <= tdoa.AGENT_WORKERS
    assert tdoa._agent_pool().tasks.qsize() <= tdoa.AGENT_QUEUE_MAX
    gate.set()
    end = time.monotonic() + 2
    while tdoa._agent_pool().tasks.unfinished_tasks and time.monotonic() < end:
        time.sleep(0.01)
    assert tdoa._agent_pool().tasks.unfinished_tasks == 0


def test_unreadable_token_file(nodes, tmp_path):
    nodes.write_text(NODES.format(port=1, token=tmp_path / "missing"))
    hc = tdoa.HuntConfig(nodes=nodes, freq=1e8, seconds=0.2, every=10)
    h = tdoa.Hunter(
        hc, data_dir=tmp_path, runner=PcRunner(), http=lambda *a: (202, b"{}"), fixes=tmp_path / "f"
    )
    assert "cannot read token_file" in h.run()["error"]
    east = {r["name"]: r for r in h.nodes_health()}["east"]
    assert "cannot read token_file" in east["error"]


def test_parse_remote_node_options(nodes):
    hc = tdoa.parse(
        {"nodes": str(nodes), "freq": "1M", "lead": 2, "max_offset": 0.1, "format": "ci8"}
    )
    assert (hc.lead, hc.max_offset, hc.format) == (2.0, 0.1, "ci8")
    for bad, msg in [
        ({"lead": 0.1}, "lead"),
        ({"max_offset": 5}, "max_offset"),
        ({"format": "wav"}, "format"),
        ({"lead": 30, "every": 20}, "room for"),
    ]:
        with pytest.raises(cfg.ConfigError, match=msg):
            tdoa.parse({"nodes": str(nodes), "freq": "1M", **bad})


# --------------------------------------------------------------- end to end

np = pytest.importorskip("numpy")
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.checkout
def test_end_to_end_remote_node_over_http_with_real_sdrdsp(tmp_path):
    """The PC records two nodes, a far node records on its own clock 25 ms
    late, the PC downloads its file over HTTP and real `sdrdsp tdoa locate`
    lines them up and finds the target."""
    sys.path.insert(0, str(ROOT))
    from sdrdsp import sigmf_io
    from sdrdsp import tdoa as dsp

    (tmp_path / "token").write_text("s3cret")
    p = tmp_path / "nodes.toml"
    p.write_text(NODES.format(port=1, token=tmp_path / "token"))
    setup = dsp.load_setup(p)
    caps = dsp.simulate(setup, seconds=0.3, snr_db=5, offsets_s={"pi": 0.004, "east": 0.025})
    truth = [setup.target.lat, setup.target.lon, setup.target.alt]

    def write(folder, node_name, argv):
        sigmf_io.write_samples(
            folder / node_name,
            caps["east"],
            2.4e6,
            194.064e6,
            datatype="ci16_le",
            extra={"sdrbox:truth": truth},
        )

    def capture(folder, argv):
        for name in ("pc", "pi"):
            sigmf_io.write_samples(
                folder / name, caps[name], 2.4e6, 194.064e6, extra={"sdrbox:truth": truth}
            )

    client, _ext = node_app(tmp_path / "node", runner=NodeRunner(write=write))
    pc_runner = PcRunner(capture=capture)
    real = bench.run

    def runner(argv, timeout):
        if argv[argv.index("tdoa") + 1] == "locate":
            return real(argv, timeout)
        return pc_runner(argv, timeout)

    hc = tdoa.HuntConfig(nodes=p, freq=194.064e6, rate=2.4e6, seconds=0.3, every=10, lead=0.5)
    h = tdoa.Hunter(
        hc,
        data_dir=tmp_path / "pc",
        fixes=tmp_path / "fx.jsonl",
        runner=runner,
        http=Bridge(client),
        sdrdsp_dir=ROOT,
        python=sys.executable,
    )
    fix = h.run()
    assert "error" not in fix, fix
    assert fix["error_m"] < 30


def test_dashboard_routes_for_nodes(nodes, tmp_path, monkeypatch):
    st = SimpleNamespace(sections={"tdoa": {"nodes": str(nodes), "freq": "194.064M"}})
    m = SimpleNamespace(
        settings=SimpleNamespace(data_dir=tmp_path), resolved={}, leases=LeaseManager()
    )
    ext = tdoa.make_extension(SimpleNamespace(), st, m)
    monkeypatch.setattr(tdoa.Hunter, "nodes_health", lambda self: [{"name": "pc", "ok": True}])
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    assert c.get("/api/tdoa/nodes").json() == {"nodes": [{"name": "pc", "ok": True}]}
    places = {n["name"]: n for n in c.get("/api/tdoa").json()["nodes"]}
    assert places["east"]["mode"] == "agent" and "token_file" not in places["east"]
    assert "ca_cert" not in places["east"]
    nodes.write_text("[nodes")
    monkeypatch.undo()
    assert c.get("/api/tdoa/nodes").status_code == 503


def test_a_busy_computer_is_no_wrong_clock(tmp_path, monkeypatch):
    p = tmp_path / "n.toml"
    p.write_text('[nodes.attic]\nlat = 47.0\nlon = 8.0\nagent = "http://attic"\n')
    now = [1000.0]
    monkeypatch.setattr(
        tdoa, "time", SimpleNamespace(**{**vars(time), "perf_counter": lambda: now[0]})
    )
    h = tdoa.Hunter(tdoa.HuntConfig(nodes=p, freq=1e8), data_dir=tmp_path, clock=lambda: now[0])

    def health(stalls, wrong_by=0.0, lost_after=None):
        """The node reads its clock after 1 ms; then this PC stands still for a while."""
        asked = []

        def http(*args):
            asked.append(args)
            if lost_after is not None and len(asked) > lost_after:
                return 0, b"connection refused"
            now[0] += 0.001
            answer = json.dumps({"time": now[0] + wrong_by}).encode()
            now[0] += 0.001 + stalls[min(len(asked), len(stalls)) - 1]
            return 200, answer

        h.http = http
        row = h.nodes_health()[0]
        return row["ok"], row["error"], row.get("clock_offset_ms"), len(asked)

    assert health([0.0]) == (True, None, 0.0, 1)
    assert health([0.04]) == (True, None, -20.0, 1)  # within half of --max-offset
    assert health([0.2, 0.0]) == (True, None, 0.0, 2)
    assert health([0.2, 0.3, 0.0]) == (True, None, 0.0, 3)
    ok, error, _, asked = health([0.2, 0.3, 0.4])  # never quick: the best of three
    assert (ok, error, asked) == (False, "clock -100 ms from this PC", 3)
    assert health([0.0], wrong_by=0.08)[:2] == (False, "clock +80 ms from this PC")
    assert health([0.2], lost_after=1)[:2] == (False, "clock -100 ms from this PC")
    assert health([0.2], lost_after=0)[:2] == (False, "connection refused")


def test_nodes_health_odd_entries(tmp_path):
    p = tmp_path / "n.toml"
    p.write_text(
        "[nodes.a]\nlat = 47.0\nlon = 8.0\n"
        '[nodes.b]\nlat = 47.1\nlon = 8.0\ndevice = "driver=remote,remote=udp://x"\n'
    )
    h = tdoa.Hunter(tdoa.HuntConfig(nodes=p, freq=1e8), data_dir=tmp_path)
    rows = {r["name"]: r for r in h.nodes_health()}
    assert rows["a"]["error"] == "no device or agent in the nodes file"
    assert rows["b"]["error"] == "cannot read remote=tcp://host:port"
    p.write_text("")
    assert h.nodes_health() == []
    assert tdoa.http("GET", "http://127.0.0.1:9/x", None, None, 1)[0] == 0

    p.write_text('[nodes.bad]\nlat = 47\nlon = 8\nagent = "http://bad.invalid"\n')
    h.http = lambda *args: (200, b"[]")
    row = h.nodes_health()[0]
    assert not row["ok"] and row["error"] == "invalid node status object"
    h.http = lambda *args: (200, b'{"time": NaN, "clock": {}}')
    assert h.nodes_health()[0]["error"] == "invalid node clock value"
    h.http = lambda *args: (200, json.dumps({"time": time.time(), "clock": []}).encode())
    assert h.nodes_health()[0]["error"] == "invalid node clock status"

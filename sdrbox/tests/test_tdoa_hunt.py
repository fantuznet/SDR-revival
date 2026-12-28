import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.inventory import DEMO_DEVICES, Device
from sdrbox.leases import LeaseManager

from sdrbox import cli, fileio, tdoa
from sdrbox import config as cfg

NODES = """
[nodes.pc]
lat = 47.0
lon = 8.0
device = "rtlsdr:serial=00000001"
[nodes.pi]
lat = 47.03
lon = 8.01
device = "driver=remote,remote=tcp://192.0.2.21:55132,remote:driver=rtlsdr"
[nodes.east]
lat = 47.005
lon = 8.05
device = "hackrf"
[references.dab]
lat = 47.06
lon = 8.08
offset = "-600k"
[target]
offset = "+700k"
"""

FIX = {
    "event": "tdoa",
    "lat": 47.012,
    "lon": 8.021,
    "residual_m": 1.0,
    "sigma_m": 12.0,
    "ellipse_m": [9.6, 6.3, 128.0],
    "ambiguous": False,
    "alternatives": [],
    "nodes": ["pc", "pi", "east"],
    "delays": {"pc": {}},
    "time": "2026-12-13T22:00:00Z",
    "frequency": 227e6,
}


@pytest.fixture
def nodes(tmp_path):
    p = tmp_path / "nodes.toml"
    p.write_text(NODES)
    return p


def hc(nodes, **kw):
    return tdoa.HuntConfig(nodes=nodes, freq=227e6, seconds=0.2, every=5, **kw)


class Runner:
    """Fake sdrdsp: the record step makes a folder with IQ, locate answers FIX."""

    def __init__(self, record_code=0, fix=FIX, locate_out=None):
        self.calls = []
        self.record_code = record_code
        self.fix = fix
        self.locate_out = locate_out

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        step = argv[argv.index("tdoa") + 1]
        if step in ("capture", "simulate"):
            folder = Path(argv[argv.index("tdoa") + 3])
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "pc.sigmf-data").write_bytes(b"\0" * 64)
            (folder / "pc.sigmf-meta").write_text("{}")
            return self.record_code, "error: radio not found" if self.record_code else ""
        if self.locate_out is not None:
            return 1, self.locate_out
        return 0, "note\n" + json.dumps(self.fix) + "\n"


def test_parse_section(nodes):
    assert tdoa.parse(None) is None
    h = tdoa.parse({"nodes": str(nodes), "freq": "227M", "every": 30, "gain": 20, "hunt": True})
    assert h.freq == 227e6 and h.every == 30 and h.gain == 20 and h.hunt and h.rate == 2.4e6
    sized = tdoa.parse(
        {"nodes": str(nodes), "freq": "227M", "every": 30, "max_run_bytes": "16 MiB"}
    )
    assert sized.max_run_bytes == 16 * 2**20
    for bad, msg in (
        ([], "must be a mapping"),
        ({"freq": "1M"}, "needs nodes"),
        ({"nodes": "x", "freq": "abc"}, "tdoa:"),
        ({"nodes": "x", "freq": "1M", "seconds": 60}, "seconds"),
        ({"nodes": "x", "freq": "1M", "every": 1}, "every"),
        ({"nodes": "x", "freq": "1M", "max_run_bytes": 0}, "max_run_bytes"),
        ({"nodes": "x", "freq": "1M", "max_run_bytes": "65GiB"}, "max_run_bytes"),
        ({"nodes": "x", "freq": "1M", "rate": 0}, "rate"),
        ({"nodes": "x", "freq": "1M", "rate": float("nan")}, "tdoa"),
        ({"nodes": "x", "freq": "1M", "gain": float("inf")}, "gain"),
    ):
        with pytest.raises(cfg.ConfigError, match=msg):
            tdoa.parse(bad)


def test_read_nodes_and_fixes(nodes, tmp_path):
    places = tdoa.read_nodes(nodes)
    assert [n["name"] for n in places["nodes"]] == ["pc", "pi", "east"]
    assert places["references"][0]["name"] == "dab"
    hc_ = hc(nodes, rate=1000)
    data = 200 * tdoa.FORMAT_BYTES["cf32"]
    assert tdoa.expected_run_bytes(hc_, places["nodes"]) == len(places["nodes"]) * (
        data + max(tdoa.DOWNLOAD_SLACK, data // 100) + tdoa.SIGMF_META_MAX
    )
    log = tmp_path / "f" / "fixes.jsonl"
    for i in range(5):
        assert tdoa.append_fix(log, {**tdoa.summary(FIX), "lat": 47 + i})
    with open(log, "a") as fh:
        fh.write("broken\n" + json.dumps({"node": "pc", "ticks": 1}) + "\n")
    got = tdoa.read_fixes(log, last=3)
    assert [f["lat"] for f in got] == [49, 50, 51]
    assert "delays" not in got[0] and got[0]["ellipse_m"] == [9.6, 6.3, 128.0]
    assert tdoa.read_fixes(tmp_path / "none.jsonl") == []
    (tmp_path / "file").write_text("")
    assert not tdoa.append_fix(tmp_path / "file" / "x.jsonl", {})


@pytest.mark.parametrize("windows", [True, False])
def test_fix_log_rotation_retries_only_the_windows_replace(tmp_path, monkeypatch, windows):
    path = tmp_path / "fixes.jsonl"
    path.write_bytes(b"x" * 1024 + b"\n")
    monkeypatch.setattr(tdoa, "FIXES_MAX_BYTES", 1024)
    monkeypatch.setattr(fileio, "_IS_WINDOWS", windows)
    attempts = []
    replace = fileio.os.replace

    def reading(src, dst):
        attempts.append(src)
        assert dst == path
        if len(attempts) == 1:
            raise PermissionError("file open by another reader")
        replace(src, dst)

    monkeypatch.setattr(fileio.os, "replace", reading)
    fix = {"lat": 47, "lon": 8}
    assert tdoa.append_fix(path, fix) is windows
    assert len(attempts) == (2 if windows else 1)
    assert list(tmp_path.iterdir()) == [path]
    assert tdoa.read_fixes(path) == [fix]


def test_fix_log_rotation_and_tail_reads_are_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(tdoa, "FIXES_MAX_BYTES", 1024)
    monkeypatch.setattr(tdoa, "FIXES_TARGET_BYTES", 768)
    monkeypatch.setattr(tdoa, "FIXES_MAX_RECORDS", 20)
    monkeypatch.setattr(tdoa, "FIXES_LINE_MAX", 256)
    log = tmp_path / "fixes.jsonl"
    for i in range(100):
        assert tdoa.append_fix(log, {"lat": i, "lon": 8, "pad": "x" * 20})
    assert log.stat().st_size <= tdoa.FIXES_MAX_BYTES
    got = tdoa.read_fixes(log, last=0)
    assert got and got[-1]["lat"] == 99 and len(got) <= tdoa.FIXES_MAX_RECORDS
    assert not tdoa.append_fix(log, {"lat": 1, "lon": 2, "pad": "x" * 300})

    # An upgraded installation may already contain an enormous or malformed
    # record. Only the bounded tail is inspected and the newest valid fix wins.
    log.write_bytes(b"x" * 4096 + b"\n" + b'{"lat":123,"lon":9}\n')
    assert tdoa.read_fixes(log) == [{"lat": 123, "lon": 9}]

    errors = []

    def writer():
        try:
            for i in range(100):
                assert tdoa.append_fix(log, {"lat": i, "lon": i})
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=writer)
    thread.start()
    while thread.is_alive():
        assert len(tdoa.read_fixes(log, 5)) <= 5
    thread.join()
    assert errors == []


def test_nodes_file_cardinality_is_bounded(tmp_path):
    path = tmp_path / "many.toml"
    path.write_text(
        "".join(f"[nodes.n{i}]\nlat = 47\nlon = 8\ndevice = 'rtl'\n" for i in range(65))
    )
    with pytest.raises(ValueError, match="more than 64 nodes"):
        tdoa.read_nodes(path)
    path.write_text("[nodes.'../../escape']\nlat = 47\nlon = 8\ndevice = 'rtl'\n")
    with pytest.raises(ValueError, match="invalid place name"):
        tdoa.read_nodes(path)
    path.write_text("[nodes.bad]\nlat = nan\nlon = 8\ndevice = 'rtl'\n")
    with pytest.raises(ValueError, match="lat must be finite"):
        tdoa.read_nodes(path)
    path.write_text("[references.bad]\nlat = 47\nlon = 181\n")
    with pytest.raises(ValueError, match="lon must be finite"):
        tdoa.read_nodes(path)


def test_simulated_target_circles_the_nodes():
    ns = [{"lat": 47.0, "lon": 8.0}, {"lat": 47.02, "lon": 8.02}]
    a = tdoa.simulated_target(ns, 0)
    b = tdoa.simulated_target(ns, tdoa.SIM_STEPS // 4)
    assert a[0] == pytest.approx(47.01) and a[1] > 8.01
    assert b[0] > 47.01 and b[1] == pytest.approx(8.01)
    assert tdoa.simulated_target(ns, tdoa.SIM_STEPS) == a


def manager_for(tmp_path):
    published = []
    p = tmp_path / "st.yaml"
    p.write_text('devices:\n  rtl: {match: {driver: rtlsdr, serial: "00000001"}}\nstations: {}\n')
    found = [Device.from_kwargs(d) for d in DEMO_DEVICES]
    return SimpleNamespace(
        resolved=cfg.resolve(cfg.load(p), found),
        leases=LeaseManager(),
        publish=lambda station, data: published.append((station, data)),
        published=published,
        settings=SimpleNamespace(data_dir=tmp_path / "data"),
    )


def test_run_records_locates_logs_and_publishes(nodes, tmp_path):
    m = manager_for(tmp_path)
    runner = Runner()
    h = tdoa.Hunter(
        hc(nodes, gain=12),
        data_dir=tmp_path / "data",
        fixes=tmp_path / "fx.jsonl",
        manager=m,
        runner=runner,
    )
    fix = h.run()
    assert fix["lat"] == 47.012 and fix["run"].endswith("-0000") and "delays" not in fix
    rec, loc = runner.calls
    assert rec[rec.index("tdoa") + 1 :][:4] == [
        "capture",
        str(nodes),
        str(tmp_path / "data" / "tdoa" / fix["run"]),
        "227000000",
    ]
    assert rec[-2:] == ["--gain", "12"]
    assert loc[loc.index("tdoa") + 1] == "locate"
    # The IQ is dropped, the metadata stays; the radio was given back.
    folder = tmp_path / "data" / "tdoa" / fix["run"]
    assert not list(folder.glob("*.sigmf-data")) and (folder / "pc.sigmf-meta").exists()
    assert m.leases.all() == {}
    assert tdoa.read_fixes(tmp_path / "fx.jsonl")[0]["lat"] == 47.012
    station, data = m.published[0]
    assert station == "tdoa" and data["text"].startswith("TDOA fix 47.01200, 8.02100")
    assert h.status()["runs"] == 1 and h.last_error is None


def test_run_refuses_a_busy_radio(nodes, tmp_path):
    m = manager_for(tmp_path)
    key = m.resolved["rtl"].device.key
    m.leases.acquire(key, "adsb")
    runner = Runner()
    h = tdoa.Hunter(
        hc(nodes), data_dir=tmp_path, fixes=tmp_path / "fx.jsonl", manager=m, runner=runner
    )
    out = h.run()
    assert "radio busy" in out["error"] and "held by adsb" in out["error"]
    assert runner.calls == [] and m.leases.holder(key) == "adsb"
    assert h.status()["last_error"] == out["error"]


def test_run_failures_and_simulation(nodes, tmp_path):
    h = tdoa.Hunter(
        hc(nodes, keep_recordings=True),
        data_dir=tmp_path,
        fixes=tmp_path / "fx.jsonl",
        runner=Runner(record_code=1),
    )
    assert h.run() == {"error": "error: radio not found"}
    h.runner = Runner(locate_out="Traceback\nValueError: target not found in the recording of pi")
    assert "target not found" in h.run()["error"]
    assert list(tmp_path.glob("tdoa/*/pc.sigmf-data"))  # kept
    runner = Runner()
    h = tdoa.Hunter(
        hc(nodes), data_dir=tmp_path, fixes=tmp_path / "fx.jsonl", simulate=True, runner=runner
    )
    assert "lat" in h.run()
    sim = runner.calls[0]
    assert sim[sim.index("tdoa") + 1] == "simulate" and "--target" in sim and "--seed" in sim
    bad = tdoa.Hunter(hc(tmp_path / "missing.toml"), data_dir=tmp_path, runner=runner)
    assert "nodes file" in bad.run()["error"]
    # One run at a time.
    h._lock.acquire()
    assert h.run() == {"error": "a run is already in progress"}
    h._lock.release()


def test_hunt_mode_loop(nodes, tmp_path):
    import time

    runner = Runner()
    h = tdoa.Hunter(hc(nodes), data_dir=tmp_path, fixes=tmp_path / "fx.jsonl", runner=runner)
    h.hc.every = 0.05  # below the config minimum, for the test only
    h.start()
    h.start()  # a second start does nothing
    end = time.time() + 5
    while h.runs < 3 and time.time() < end:
        time.sleep(0.02)
    assert h.hunting
    h.stop()
    assert not h.hunting and h.runs >= 3


def run_cli(conf, *argv):
    out = io.StringIO()
    args = cli.build_parser().parse_args(["--config", str(conf), *argv])
    return args.func(args, out), out.getvalue()


def test_command_line(nodes, tmp_path, monkeypatch):
    conf = tmp_path / "st.yaml"
    conf.write_text(
        f"devices: {{}}\nstations: {{}}\ntdoa: {{nodes: {nodes}, freq: 227M, every: 5}}\n"
    )
    monkeypatch.setattr(tdoa.bench, "run", Runner())
    monkeypatch.setattr(tdoa.time, "sleep", lambda s: None)
    fixes = tmp_path / "fx.jsonl"
    common = ["tdoa", "--fixes", str(fixes), "--data-dir", str(tmp_path / "d")]
    code, text = run_cli(conf, *common, "run")
    assert code == 0 and "47.01200, 8.02100  +-10 m" in text
    code, text = run_cli(conf, *common, "hunt", "--count", "2")
    assert code == 0 and "2 runs 5 s apart" in text and text.count("47.01200") == 2
    code, text = run_cli(conf, *common, "fixes", "--last", "2")
    assert text.count("\n") == 2
    code, text = run_cli(conf, *common, "fixes", "--json")
    assert len(json.loads(text)) == 3
    code, text = run_cli(conf, "check")
    assert code == 0
    empty = tmp_path / "empty.yaml"
    empty.write_text("devices: {}\nstations: {}\n")
    assert (
        run_cli(empty, "tdoa", "--fixes", str(tmp_path / "no.jsonl"), "fixes")[1]
        == "No fixes yet.\n"
    )
    code, text = run_cli(empty, *common, "run")
    assert code == 2 and "no `tdoa:` section" in text
    bad = tmp_path / "bad.yaml"
    bad.write_text("devices: {}\nstations: {}\ntdoa: {nodes: x}\n")
    assert run_cli(bad, *common, "run") == (2, "error: tdoa: needs freq\n")
    assert run_cli(bad, "check")[0] == 2
    monkeypatch.setattr(tdoa.bench, "run", Runner(record_code=1))
    code, text = run_cli(conf, *common, "run")
    assert code == 1 and "error:" in text
    assert "AMBIGUOUS" in tdoa._line({**FIX, "ambiguous": True, "ellipse_m": None})


def test_routes(nodes, tmp_path):
    m = manager_for(tmp_path)
    conf = SimpleNamespace(sections={"tdoa": {"nodes": str(nodes), "freq": "227M", "every": 5}})
    fixes = tmp_path / "fx.jsonl"
    ext = tdoa.make_extension(SimpleNamespace(tdoa_fixes=str(fixes), simulate="demo"), conf, m)
    ext.hunter.runner = Runner()
    assert tdoa.make_extension(SimpleNamespace(), SimpleNamespace(sections={}), m) is None
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    res = c.get("/api/tdoa").json()
    assert res["hunting"] is False and res["simulate"] is True and res["fixes"] == []
    assert [n["name"] for n in res["nodes"]] == ["pc", "pi", "east"] and "device" not in res[
        "nodes"
    ][0]
    assert c.post("/api/tdoa/run").json() == {"started": True}
    import time

    end = time.time() + 5
    while not tdoa.read_fixes(fixes) and time.time() < end:
        time.sleep(0.02)
    assert c.get("/api/tdoa").json()["fixes"][0]["lat"] == 47.012
    assert c.post("/api/tdoa/hunt?on=true").json()["hunting"] is True
    assert c.post("/api/tdoa/run").status_code == 409
    assert ext.status()["hunting"] is True
    assert c.post("/api/tdoa/hunt?on=false").json()["hunting"] is False
    ext.start()  # hunt: false in the section: stays off
    assert not ext.hunter.hunting
    ext.stop()
    nodes.unlink()
    assert "error" in c.get("/api/tdoa").json()

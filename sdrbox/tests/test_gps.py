"""GPS panel: snapshots on idle radios, leases, clock log, apply ppm, API."""

import argparse
import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import PY, wait_for
from sdrbox.commands import Settings
from sdrbox.editor import EditError, StationsFile
from sdrbox.inventory import SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import gps

STATIONS = {
    "devices": {
        "hackrf": {"match": {"driver": "hackrf", "serial": "h1"}, "ppm": 1.5},
        "airspy": {"match": {"driver": "airspy", "serial": "a1"}, "clock": "external"},
        "rtl": {"match": {"driver": "rtlsdr", "serial": "r1"}, "options": {"direct_samp": 0}},
        "far": {"match": {"driver": "bladerf", "serial": "b1"}},
        "gone": {"match": {"driver": "bladerf", "serial": "zz"}},
    },
    "stations": {
        # GPS needs a station holding the lease. A decoder would open a real
        # pipeline even with simulated inventory and race the immediate stop.
        "aprs": {"device": "rtl", "run": "free", "autostart": False},
    },
    "location": {"lat": 46.5, "lon": 7.0, "alt": 480},
    "gps": {"bias_tee": ["hackrf"], "every": "10m", "fix_every": "6h"},
}  # fmt: skip
DEVICES = [
    {"driver": "hackrf", "serial": "h1"},
    {"driver": "airspy", "serial": "a1"},
    {"driver": "rtlsdr", "serial": "r1"},
    {"driver": "bladerf", "serial": "b1", "remote": "tcp://pi:55132"},
]


def snap(ppm=-4.2, method="ephemeris", heard=6, fix=None):
    clock = {"method": method, "ppm": ppm, "sigma_ppm": 0.0004, "satellites": heard,
             "residual_ppm": ppm - 1.5, "spread_hz": 0.3, "applied_ppm": 1.5}  # fmt: skip
    sats = [{"prn": p, "cn0_dbhz": 44.0, "doppler_hz": 100.0 * p, "weak": False,
             "elevation": 40.0, "azimuth": 10.0 * p} for p in range(1, heard + 1)]  # fmt: skip
    res = {
        "kind": "snap",
        "recording": None,
        "snapshot": {
            "heard": heard,
            "clock": clock,
            "satellites": sats,
            "sky": [
                {"prn": s["prn"], "azimuth": s["azimuth"], "elevation": 40.0, "heard": True}
                for s in sats
            ],
            "ephemeris": {"satellites": 30, "files": 1, "oldest_h": 2.0},
        },
    }
    if fix is not None:
        res["fix"] = fix
    return res


# Stands in for `sdrdsp gps snap`: prints the result found in RESULT, or hangs.
FAKE = r"""
import json, os, sys, time
if os.environ.get("GPS_HANG"):
    time.sleep(60)
if os.environ.get("GPS_FLOOD"):
    sys.stdout.write("x" * 2048); sys.stdout.flush(); time.sleep(60)
mode = os.environ.get("GPS_FAIL")
if mode:
    print("sdrdsp: no samples from the radio", file=sys.stderr); sys.exit(2)
print("progress line")
print(os.environ["GPS_RESULT"])
"""


class Fake:
    def __init__(self):
        self.calls = []
        self.env = {"GPS_RESULT": json.dumps(snap())}

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        kw["env"].update(self.env)
        return subprocess.Popen([PY, "-c", FAKE, *argv], **kw)


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(gps.shutil, "disk_usage", lambda path: SimpleNamespace(free=2 << 30))
    conf_path = tmp_path / "stations.yaml"
    conf_path.write_text(yaml.safe_dump(STATIONS))
    (tmp_path / "backups").mkdir()
    conf = cfg.load(conf_path)
    settings = Settings(data_dir=tmp_path / "data", sdrdsp_dir=Path("/opt/box"),
                        sdrdsp_python="python3", location=(46.5, 7.0))  # fmt: skip
    m = Manager(conf, SimulatedBackend(DEVICES), settings,
                supervisor=Supervisor(LeaseManager(), backoff=(0.05,)))  # fmt: skip
    fake = Fake()
    ext = gps.GpsExtension(
        m,
        stations_file=StationsFile(conf_path, tmp_path / "backups"),
        calibration_log=tmp_path / "cal.jsonl",
        popen=fake,
        simulate=False,
        tick=3600,
    )
    ext.attach(m)
    yield m, ext, fake, tmp_path
    ext.stop()
    m.shutdown()


def done(ext):
    return wait_for(lambda: ext.capture is None, timeout=10)


def test_settings_defaults_and_forms():
    s = gps.Settings({})
    assert s.enabled and s.radios is None and s.every == gps.DEFAULT_EVERY_S
    assert not s.bias_for("hackrf")  # never power an antenna unasked
    s = gps.Settings({"gps": {"bias_tee": True, "every": 0, "radios": ["a"], "fix_every": "off"}})
    assert s.bias_for("x") and s.every == 0 and s.fix_every == 0 and s.radios == ["a"]
    assert gps.Settings({"gps": {"bias_tee": "rtl"}}).bias_for("rtl")


def test_plan_argv(setup):
    _m, ext, _fake, _tmp = setup
    key, argv = ext.plan("hackrf", fix=True)
    assert key == "hackrf:h1"
    assert argv[:7] == [
        "env",
        f"PYTHONPATH={Path('/opt/box')}",
        "python3",
        "-m",
        "sdrdsp",
        "gps",
        "snap",
    ]
    assert argv[7] == "hackrf:serial=h1"
    assert "--no-bias-tee" not in argv  # listed under bias_tee
    assert argv[argv.index("--ppm") + 1] == "1.5"
    assert argv[argv.index("--lat") + 1] == "46.500000"
    assert argv[argv.index("--alt") + 1] == "480.0"
    assert argv[argv.index("--fix-seconds") + 1] == "60"
    assert argv[argv.index("--nav") + 1] == str(ext.nav)
    _, argv = ext.plan("rtl", fix=False)
    assert "--no-bias-tee" in argv and "--fix-seconds" not in argv and "--ppm" not in argv
    assert argv[argv.index("--setting") + 1] == "direct_samp=0"
    _, argv = ext.plan("far", fix=False)
    assert argv[7] == "bladerf:serial=b1,remote=tcp://pi:55132"
    with pytest.raises(gps.GpsError) as e:
        ext.plan("nope", False)
    assert e.value.status == 404
    with pytest.raises(gps.GpsError) as e:
        ext.plan("gone", False)
    assert e.value.status == 409


def test_snapshot_holds_lease_logs_clock_and_remembers(setup):
    m, ext, fake, tmp = setup
    fake.env["GPS_HANG"] = ""
    ext.request("hackrf")
    assert ext.capture is not None
    assert m.leases.holder("hackrf:h1") == gps.OWNER
    assert done(ext)
    assert m.leases.holder("hackrf:h1") is None
    last = ext.latest["hackrf"]
    assert last["heard"] == 6 and last["clock"]["ppm"] == -4.2
    lines = (tmp / "data" / "gps" / "results.jsonl").read_text().splitlines()
    assert json.loads(lines[-1])["device"] == "hackrf"
    cal = [json.loads(x) for x in (tmp / "cal.jsonl").read_text().splitlines()]
    assert cal[-1]["method"] == "gps" and cal[-1]["ppm"] == -4.2 and cal[-1]["device"] == "hackrf"
    assert any(f["station"] == "gps@hackrf" for f in m.feed)
    # A rough (median) estimate is shown but not logged as a calibration.
    fake.env["GPS_RESULT"] = json.dumps(snap(ppm=-4.0, method="doppler-median"))
    ext.request("hackrf")
    assert done(ext)
    assert len((tmp / "cal.jsonl").read_text().splitlines()) == 1
    # Remembered across a restart from the results file.
    again = gps.GpsExtension(m, calibration_log=tmp / "cal.jsonl", popen=fake, simulate=False)
    assert again.latest["hackrf"]["clock"]["method"] == "doppler-median"
    assert [h["ppm"] for h in again.history] == [-4.2, -4.0]


@pytest.mark.parametrize("fail_start", [False, True])
def test_capture_releases_only_its_own_hold(setup, monkeypatch, fail_start):
    m, ext, fake, _tmp = setup
    key = "hackrf:h1"
    newer = []

    def launch(*args, **kwargs):
        newer.append(m.leases.acquire(key, gps.OWNER))
        if fail_start:
            raise OSError("missing interpreter")
        return fake(*args, **kwargs)

    monkeypatch.setattr(ext, "popen", launch)
    if fail_start:
        with pytest.raises(gps.GpsError, match="missing interpreter"):
            ext.request("hackrf", immediate=True)
    else:
        ext.request("hackrf", immediate=True)
    assert done(ext)
    assert m.leases.holds(key) == 1
    assert m.leases.release(key, gps.OWNER, newer[0])
    assert not m.leases.all()


def test_failed_clock_apply_preserves_newer_hold(setup, monkeypatch):
    m, ext, _fake, _tmp = setup
    ext.request("hackrf")
    assert done(ext)
    newer = []

    def fail_refresh():
        newer.append(m.leases.acquire("hackrf:h1", "gps apply"))
        raise RuntimeError("radio disconnected")

    monkeypatch.setattr(m, "refresh", fail_refresh)
    with pytest.raises(gps.GpsError, match="radio disconnected"):
        ext.apply_ppm("hackrf")
    assert m.leases.holds("hackrf:h1") == 1
    assert m.leases.release("hackrf:h1", "gps apply", newer[0])
    assert not m.leases.all()


def test_results_log_tail_and_rotation_are_bounded(setup, monkeypatch):
    _m, ext, _fake, _tmp = setup
    monkeypatch.setattr(gps, "RESULTS_MAX_BYTES", 1024)
    monkeypatch.setattr(gps, "RESULTS_TARGET_BYTES", 768)
    monkeypatch.setattr(gps, "RESULT_LINE_MAX", 256)
    ext.results.parent.mkdir(parents=True, exist_ok=True)
    for i in range(100):
        ext._append({"device": "rtl", "time": i, "heard": i, "pad": "x" * 20})
    assert ext.results.stat().st_size <= gps.RESULTS_MAX_BYTES
    tail = [json.loads(line) for line in gps._result_tail(ext.results)]
    assert tail and tail[-1]["time"] == 99

    ext.results.write_bytes(b"x" * 4096 + b"\n" + b'{"device":"rtl","time":123,"heard":1}\n')
    assert [json.loads(line)["time"] for line in gps._result_tail(ext.results)] == [123]
    ext.latest.clear()
    ext._load()
    assert ext.latest["rtl"]["time"] == 123


def test_busy_radio_refused_and_station_preempts(setup):
    m, ext, fake, _tmp = setup
    station = m.start_station("aprs")
    assert station.state == "held" and m.leases.holder("rtlsdr:r1") == "aprs"
    with pytest.raises(gps.GpsError) as e:
        ext.request("rtl")
    assert e.value.status == 409 and "aprs" in str(e.value)
    m.stop_station("aprs")
    ext.yielded.clear()  # (aprs starting asked GPS to keep off for a minute)
    fake.env["GPS_HANG"] = "1"
    ext.request("rtl")
    assert ext.capture is not None
    ext.give_way("rtlsdr:r1", "station aprs started on this radio")
    assert done(ext)
    assert ext.latest["rtl"]["error"].startswith("stopped: station aprs")
    assert m.leases.holder("rtlsdr:r1") is None
    # The station that asked is still on its way: GPS leaves the radio alone.
    row = next(r for r in ext.radios() if r["name"] == "rtl")
    assert row["why"] == "a station is taking it over"
    with pytest.raises(gps.GpsError):
        ext.request("rtl")
    ext.yielded["rtlsdr:r1"] -= gps.YIELD_S
    assert next(r for r in ext.radios() if r["name"] == "rtl")["idle"]


def test_failure_reported(setup):
    _m, ext, fake, _tmp = setup
    fake.env["GPS_FAIL"] = "1"
    ext.request("hackrf")
    assert done(ext)
    assert "no samples" in ext.latest["hackrf"]["error"]


def test_output_flood_is_stopped_and_reported(setup, monkeypatch):
    _m, ext, fake, _tmp = setup
    monkeypatch.setattr(gps, "GPS_STDOUT_MAX", 1024)
    fake.env["GPS_FLOOD"] = "1"
    ext.request("hackrf")
    assert done(ext)
    assert ext.latest["hackrf"]["error"] == "child stdout exceeded 1024 bytes"


def test_due_picks_idle_listed_radios_and_fix_when_heard(setup, monkeypatch):
    _m, ext, _fake, _tmp = setup
    monkeypatch.setattr(ext, "_gnss_sdr", lambda: True)
    now = 1e9
    name, fix = ext._due(now)
    assert not fix and name in ("hackrf", "airspy", "rtl", "far")
    for n in ("hackrf", "airspy", "rtl", "far"):
        ext.last_try[n] = now
    assert ext._due(now + 60) is None
    ext.latest["hackrf"] = {"heard": 5, "time": now}
    assert ext._due(now + 60) == ("hackrf", True)  # never fixed: a fix is due
    ext.last_fix_try["hackrf"] = now
    assert ext._due(now + 60) is None
    assert ext._due(now + 601)[1] is False  # every 10 min


def test_fix_result_and_location(setup, monkeypatch):
    _m, ext, fake, _tmp = setup
    monkeypatch.setattr(ext, "_gnss_sdr", lambda: False)
    with pytest.raises(gps.GpsError) as e:
        ext.request("airspy", fix=True)
    assert "GNSS-SDR" in str(e.value)
    monkeypatch.setattr(ext, "_gnss_sdr", lambda: True)
    fix = {"ok": True, "position": {"lat": 46.51, "lon": 7.01, "alt": 470.0, "sats": 7,
                                     "spread_m": 4.0, "fixes": 20}}  # fmt: skip
    fake.env["GPS_RESULT"] = json.dumps(snap(fix=fix))
    ext.request("airspy", fix=True)
    assert done(ext)
    assert ext.last_fix["lat"] == 46.51 and ext.last_fix["device"] == "airspy"
    v = ext.view()
    assert v["fix"]["sats"] == 7 and v["location"]["alt"] == 480
    air = next(r for r in v["radios"] if r["name"] == "airspy")
    assert air["clock"] == "external" and air["locked"] is False  # -4.2 ppm: not locked


def test_real_fix_quality_and_failure_survive_clock_snapshots(setup, monkeypatch):
    m, ext, fake, tmp = setup
    monkeypatch.setattr(ext, "_gnss_sdr", lambda: True)
    pos = {
        "lat": -34.75,
        "lon": -58.5,
        "alt": 7.7,
        "sats": 5,
        "fixes": 3,
        "source": "nmea-gga",
        "hdop": 1.3,
        "spread_m": 3.7,
    }
    good = {"ok": True, "position": pos}
    for fix in (good, {"ok": False, "why": "no signal"}, None):
        fake.env["GPS_RESULT"] = json.dumps(snap(ppm=0.03, method="doppler-median", fix=fix))
        ext.request("airspy", fix=fix is not None)
        assert done(ext)
    again = gps.GpsExtension(m, calibration_log=tmp / "cal.jsonl", popen=fake, simulate=False)
    view = again.view()
    assert view["fix"]["source"] == "nmea-gga" and view["fix"]["hdop"] == 1.3
    assert view["fix_failure"]["why"] == "no signal"
    assert "locked" not in next(r for r in view["radios"] if r["name"] == "airspy")
    fake.env["GPS_RESULT"] = json.dumps(snap(fix=good))
    ext.request("airspy", fix=True)
    assert done(ext) and ext.view()["fix_failure"] is None


def test_simulation_marker_and_invalid_recorded_fixes(setup):
    _m, ext, _fake, _tmp = setup
    pos = {"lat": 0, "lon": 0, "alt": 0, "sats": 5}
    entry = {"device": "hackrf", "time": 42, "fix": {"ok": True, "position": pos}}
    ext._remember(dict(entry, simulated=True))
    assert ext.last_fix["simulated"]
    for invalid in [dict(pos, sats=2), dict(pos, lat=91), dict(pos, alt=float("inf")), {}, None]:
        ext._remember({**entry, "fix": {"ok": True, "position": invalid}})
        assert ext.last_fix["simulated"]
    assert ext.view()["fix_failure"]["why"]


def test_invalid_decoder_message_does_not_stick_capture(setup):
    m, ext, fake, _tmp = setup
    for result in (
        ["not a GPS result"],
        {"snapshot": {"heard": 1, "satellites": [None]}},
        {"snapshot": {"heard": "many"}},
        {"snapshot": {"clock": "unknown"}},
    ):
        fake.env["GPS_RESULT"] = json.dumps(result)
        ext.request("hackrf")
        assert done(ext)
        assert ext.latest["hackrf"]["error"]
        assert m.leases.holder("hackrf:h1") is None
    fake.env["GPS_RESULT"] = json.dumps(snap())
    ext.request("hackrf")
    assert done(ext) and ext.latest["hackrf"]["heard"] == 6


def test_apply_ppm(setup):
    m, ext, fake, tmp = setup
    with pytest.raises(gps.GpsError) as e:
        ext.apply_ppm("hackrf")
    assert e.value.status == 409  # nothing measured yet
    ext.request("hackrf")
    assert done(ext)
    res = ext.apply_ppm("hackrf")
    assert res["ppm"] == -4.2
    saved = yaml.safe_load((tmp / "stations.yaml").read_text())
    assert saved["devices"]["hackrf"]["ppm"] == -4.2
    assert m.config.devices["hackrf"].ppm == -4.2
    with pytest.raises(gps.GpsError, match="Measure the clock again"):
        ext.apply_ppm("hackrf")
    ext.latest["airspy"] = ext.latest["hackrf"] | {"device": "airspy"}
    with pytest.raises(gps.GpsError) as e:
        ext.apply_ppm("airspy")
    assert e.value.status == 422 and "external" in str(e.value)
    ro = gps.GpsExtension(m, popen=fake, simulate=False)
    with pytest.raises(gps.GpsError) as e:
        ro.apply_ppm("hackrf")
    assert e.value.status == 403


def _receipt(ext, name="hackrf"):
    return next(r for r in ext.radios() if r["name"] == name).get("apply_receipt")


def test_clock_history_expiry_and_replaced_reading(setup):
    m, ext, fake, tmp = setup
    ext.request("hackrf")
    assert done(ext)
    receipt = _receipt(ext)
    assert receipt and receipt not in ext.results.read_text()
    again = gps.GpsExtension(m, stations_file=ext.stations_file, popen=fake, simulate=False)
    assert again.latest["hackrf"]["clock"]["ppm"] == -4.2 and not _receipt(again)
    with pytest.raises(gps.GpsError, match="Measure the clock again"):
        again.apply_ppm("hackrf")
    prior = ext._pending["hackrf"]
    ext._pending["hackrf"] = replace(prior, when=prior.when - gps.APPLY_SECONDS - 1)
    assert not _receipt(ext)
    with pytest.raises(gps.GpsError, match="Measure the clock again"):
        ext.apply_ppm("hackrf", receipt)
    fake.env["GPS_RESULT"] = json.dumps(snap(ppm=2.5))
    ext.request("hackrf")
    assert done(ext) and _receipt(ext) != receipt
    with pytest.raises(gps.GpsError, match="Measure the clock again"):
        ext.apply_ppm("hackrf", receipt)
    assert not list((tmp / "backups").iterdir())
    assert ext.apply_ppm("hackrf", _receipt(ext))["ppm"] == 2.5


def test_clock_rechecks_hardware_before_save(setup):
    m, ext, _fake, tmp = setup
    # This name can resolve to another receiver without the file changing.
    path = tmp / "stations.yaml"
    config = yaml.safe_load(path.read_text())
    del config["devices"]["hackrf"]["match"]["serial"]
    path.write_text(yaml.safe_dump(config))
    m.reload(cfg.load(path))
    ext.request("hackrf")
    assert done(ext)
    receipt = _receipt(ext)
    assert receipt
    m.backend.unplug("hackrf:h1")
    m.backend.plug(driver="hackrf", serial="h2")
    # No manual inventory refresh before the click.
    with pytest.raises(gps.GpsError, match="changed"):
        ext.apply_ppm("hackrf", receipt)
    assert not _receipt(ext) and not m.leases.all()
    assert cfg.load(path).devices["hackrf"].ppm == 1.5


def test_clock_rechecks_busy_and_station_file(setup):
    m, ext, _fake, tmp = setup
    ext.request("rtl")
    assert done(ext) and _receipt(ext, "rtl")
    station = m.start_station("aprs")
    assert station.state == "held" and m.leases.holder("rtlsdr:r1") == "aprs"
    assert not _receipt(ext, "rtl")
    with pytest.raises(gps.GpsError, match="busy"):
        ext.apply_ppm("rtl")
    m.stop_station("aprs")
    ext.request("hackrf")
    assert done(ext) and _receipt(ext)
    path = tmp / "stations.yaml"
    changed = yaml.safe_load(path.read_text())
    changed["devices"]["hackrf"]["ppm"] = 2.7
    path.write_text(yaml.safe_dump(changed))
    with pytest.raises(gps.GpsError, match="settings changed"):
        ext.apply_ppm("hackrf")
    assert not m.leases.all() and not list((tmp / "backups").iterdir())
    assert cfg.load(path).devices["hackrf"].ppm == 2.7
    m.reload(cfg.load(path))
    assert not _receipt(ext)


def test_unreliable_or_failed_clock_replaces_prior_candidate(setup):
    _m, ext, fake, tmp = setup
    ext.request("hackrf")
    assert done(ext) and _receipt(ext)
    uncertain = snap()
    uncertain["snapshot"]["clock"]["sigma_ppm"] = 1.5
    for result in (
        snap(heard=1),
        uncertain,
        snap() | {"error": "partial output"},
        snap() | {"simulated": True},
        snap(method="doppler-median"),
    ):
        fake.env["GPS_RESULT"] = json.dumps(result)
        ext.request("hackrf")
        assert done(ext) and not _receipt(ext)
        with pytest.raises(gps.GpsError):
            ext.apply_ppm("hackrf")
    assert not list((tmp / "backups").iterdir())
    assert len((tmp / "cal.jsonl").read_text().splitlines()) == 1


def test_editor_set_device_ppm(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text(yaml.safe_dump(STATIONS))
    sf = StationsFile(p, tmp_path)
    sf.set_device_ppm("rtl", 0.75)
    assert yaml.safe_load(p.read_text())["devices"]["rtl"]["ppm"] == 0.75
    with pytest.raises(EditError):
        sf.set_device_ppm("nope", 1)
    with pytest.raises(EditError):
        sf.set_device_ppm("rtl", "x")
    with pytest.raises(EditError):
        sf.set_device_ppm("rtl", 500)  # config refuses implausible values


def test_api(setup):
    _m, ext, _fake, _tmp = setup
    app = FastAPI()
    ext.routes(app)
    c = TestClient(app)
    r = c.get("/api/gps").json()
    names = [x["name"] for x in r["radios"]]
    assert sorted(names) == ["airspy", "far", "gone", "hackrf", "rtl"]
    assert r["location"]["lat"] == 46.5 and r["editable"] is True
    assert c.post("/api/gps/capture", json={"device": "nope"}).status_code == 404
    assert c.post("/api/gps/capture", json={"device": "hackrf"}).status_code == 200
    assert done(ext)
    sample = {"device": "hackrf", "receipt": _receipt(ext), "ppm": 11}
    assert c.post("/api/gps/apply-ppm", json=sample | {"receipt": "stale"}).status_code == 409
    assert c.post("/api/gps/apply-ppm", json=sample).json()["ppm"] == -4.2
    assert c.post("/api/gps/cancel").json() == {"cancelled": False}
    assert ext.status() is None


@pytest.fixture
def gps_api(setup, monkeypatch):
    _, ext, _, _ = setup
    monkeypatch.setattr(ext, "_gnss_sdr", lambda: True)
    app = FastAPI()
    ext.routes(app)
    with TestClient(app) as client:
        yield client


def test_immediate_fix_exclusive_and_cancel_by_id(setup, gps_api):
    m, ext, fake, _tmp = setup
    fake.env["GPS_HANG"] = "1"
    payload = {"device": "hackrf", "fix": True, "immediate": True, "fix_seconds": 45}
    reply = gps_api.post("/api/gps/capture", json=payload).json()
    run = reply["running"]
    assert run["fix"] and run["fix_seconds"] == 45 and reply["queued"] is None
    assert (
        run["id"]
        == ext.status()["running"]["id"]
        == gps_api.get("/api/gps").json()["running"]["id"]
    )
    argv = fake.calls[-1]
    assert argv[:3] == ["python3", "-m", "sdrdsp"]
    assert argv[argv.index("--fix-seconds") + 1] == "45"
    assert m.leases.holder("hackrf:h1") == gps.OWNER
    assert gps_api.post("/api/gps/capture", json=payload).status_code == 409
    assert not ext.queue and len(fake.calls) == 1

    for bad in ({"id": None}, {"id": 1}, {"id": ""}, {"run_id": run["id"]}, []):
        assert gps_api.post("/api/gps/cancel", json=bad).status_code == 422
    null = gps_api.post(
        "/api/gps/cancel", content="null", headers={"Content-Type": "application/json"}
    )
    assert null.status_code == 422
    assert gps_api.post("/api/gps/cancel", json={"id": "stale"}).status_code == 409
    assert ext.capture and ext.capture.id == run["id"]
    cancel = {"id": run["id"]}
    assert gps_api.post("/api/gps/cancel", json=cancel).json() == {"cancelled": True}
    assert done(ext) and not m.leases.all()
    last = ext.latest["hackrf"]
    assert last["run_id"] == run["id"] and not last["fix"]["ok"]
    assert "cancelled" in last["fix"]["why"]

    # A stale tab must not cancel the next capture, even on the same device.
    again = gps_api.post("/api/gps/capture", json={"device": "hackrf", "immediate": True}).json()
    assert again["running"]["id"] != run["id"] and again["running"]["fix_seconds"] == 0
    assert gps_api.post("/api/gps/cancel", json=cancel).status_code == 409
    assert gps_api.post("/api/gps/cancel").json() == {"cancelled": True}
    assert done(ext) and not m.leases.all()
    assert gps_api.post("/api/gps/cancel", json=cancel).status_code == 409


def test_immediate_respects_queued_survey_and_operator_default(setup, gps_api):
    m, ext, fake, _tmp = setup
    m.config.sections["gps"]["fix_seconds"] = 75
    ext.queue.append(("rtl", False))
    payload = {"device": "hackrf", "fix": True, "immediate": True}
    assert gps_api.post("/api/gps/capture", json=payload).status_code == 409
    assert list(ext.queue) == [("rtl", False)] and not fake.calls
    ext.tick()
    assert done(ext) and ext.latest["rtl"]["heard"] == 6
    fix = {"ok": True, "position": {"lat": 46.5, "lon": 7.0, "alt": 450, "sats": 6}}
    fake.env["GPS_RESULT"] = json.dumps(snap(fix=fix))
    for override, duration in (({}, 75), ({"fix_seconds": 60}, 60)):
        run = gps_api.post("/api/gps/capture", json=payload | override).json()["running"]
        assert run["fix_seconds"] == duration
        assert done(ext)
        radios = gps_api.get("/api/gps").json()["radios"]
        last = next(r["last"] for r in radios if r["name"] == "hackrf")
        assert last["run_id"] == run["id"] and last["fix"]["ok"]
    assert ext.view()["settings"]["fix_seconds"] == 75
    m.config.sections["gps"]["fix_seconds"] = 90
    run = gps_api.post("/api/gps/capture", json=payload | {"fix_seconds": 90}).json()["running"]
    assert run["fix_seconds"] == 90 and done(ext)


def test_immediate_rejects_malformed_and_excessive_requests(setup, gps_api):
    m, ext, fake, _tmp = setup
    payload = {"device": "hackrf", "fix": True, "immediate": True, "fix_seconds": 45}
    for invalid in (
        {"device": ["hackrf"]},
        {"device": ""},
        {"fix": "false"},
        {"fix": False},
        {"immediate": "true"},
        {"immediate": False},
        {"fix_seconds": 90},  # station limit is 60 s
        {"fix_seconds": 46},
        {"fix_seconds": 60.0},
        {"fix_seconds": True},
        {"fix_seconds": None},
        {"keep_iq": True},
    ):
        assert gps_api.post("/api/gps/capture", json=payload | invalid).status_code == 422
    assert not fake.calls and not ext.queue and not m.leases.all()


def test_immediate_storage_and_launcher_failures_leave_no_lease(setup, gps_api, monkeypatch):
    m, ext, _fake, _tmp = setup
    payload = {"device": "hackrf", "fix": True, "immediate": True}
    monkeypatch.setattr(gps.shutil, "disk_usage", lambda path: SimpleNamespace(free=400 << 20))
    reply = gps_api.post("/api/gps/capture", json=payload)
    assert reply.status_code == 507 and "MiB" in reply.json()["detail"]
    assert not ext.capture and not m.leases.all()

    def unavailable(*args, **kwargs):
        raise OSError("missing interpreter")

    monkeypatch.setattr(ext, "popen", unavailable)
    reply = gps_api.post("/api/gps/capture", json=payload | {"fix": False})
    assert reply.status_code == 503 and "missing interpreter" in reply.json()["detail"]
    assert not ext.capture and not m.leases.all()


def test_capture_timeout_cleans_only_current_temporary_files(setup, monkeypatch):
    m, ext, fake, _tmp = setup
    fake.env["GPS_HANG"] = "1"
    monkeypatch.setattr(gps, "SNAPSHOT_TIMEOUT_S", 1)
    run = ext.request("hackrf", immediate=True)["running"]
    own = ext.dir / "tmp" / f".snap-{ext.capture.proc.pid}"
    other = own.with_name(".snap-elsewhere")
    own.mkdir()
    (own / "iq").write_text("partial recording")
    other.mkdir()
    assert done(ext) and not m.leases.all()
    assert ext.latest["hackrf"]["run_id"] == run["id"]
    assert "1-second limit" in ext.latest["hackrf"]["error"]
    assert not own.exists() and other.is_dir()


def test_stop_cannot_launch_another_queued_capture(setup):
    m, ext, fake, _tmp = setup
    fake.env["GPS_HANG"] = "1"
    run = ext.request("hackrf", immediate=True)["running"]
    ext.request("rtl")
    assert list(ext.queue) == [("rtl", False)]
    ext.stop()
    ext.tick()
    assert done(ext) and not m.leases.all() and len(fake.calls) == 1
    assert ext.latest["hackrf"]["run_id"] == run["id"]
    with pytest.raises(gps.GpsError, match="shutting down"):
        ext.request("hackrf", immediate=True)


def test_simulated_runs_without_lease(tmp_path):
    settings = Settings(data_dir=tmp_path, sdrdsp_python="python3", demo=True)
    m = Manager(cfg.parse(STATIONS), SimulatedBackend(DEVICES), settings)
    fake = Fake()
    fake.env["GPS_RESULT"] = json.dumps(snap() | {"simulated": True})
    ext = gps.GpsExtension(m, popen=fake, tick=3600)
    try:
        ext.request("hackrf")
        assert m.leases.holder("hackrf:h1") is None
        assert "--simulate" in fake.calls[-1]
        assert done(ext)
        assert ext.latest["hackrf"]["simulated"] is True
        with pytest.raises(gps.GpsError, match="simulated"):
            ext.apply_ppm("hackrf")
        ext.start()
        assert ext._due(ext.started_at + 5) is None  # stations first
    finally:
        ext.stop()
        m.shutdown()


def test_status_data_dir_help_and_default(monkeypatch, tmp_path, capsys):
    from sdrbox import boxconf

    parser = argparse.ArgumentParser()
    gps.add_commands(parser.add_subparsers())
    with pytest.raises(SystemExit) as help_exit:
        parser.parse_args(["gps", "status", "--help"])
    assert help_exit.value.code == 0
    assert "SDR_DATA" in capsys.readouterr().out

    monkeypatch.setattr(boxconf, "data_dir", lambda: tmp_path / "data")
    out = io.StringIO()
    assert gps.cmd_gps(parser.parse_args(["gps", "status"]), out) == 1
    assert str(tmp_path / "data" / "gps" / "results.jsonl") in out.getvalue()


def test_status_command(setup):
    _m, ext, fake, tmp = setup
    out = io.StringIO()
    args = type("A", (), {"data_dir": str(tmp / "data"), "json": False})()
    assert gps.cmd_gps(args, out) == 1 and "No GPS snapshots" in out.getvalue()
    fix = {"ok": True, "position": {"lat": 46.51, "lon": 7.01, "alt": 470.0, "sats": 7,
                                     "spread_m": 4.0}}  # fmt: skip
    fake.env["GPS_RESULT"] = json.dumps(snap(fix=fix))
    ext.queue.append(("hackrf", True))
    ext.tick()
    assert done(ext)
    out = io.StringIO()
    assert gps.cmd_gps(args, out) == 0
    text = out.getvalue()
    assert "| hackrf |" in text and "-4.200" in text and "Latest fix: 46.510000" in text
    args.json = True
    out = io.StringIO()
    gps.cmd_gps(args, out)
    assert json.loads(out.getvalue())["fix"]["sats"] == 7


@pytest.mark.parametrize(
    "name,radio,gps_bias,powered,warning,off_setting",
    [
        ("airspy", True, ["hackrf"], True, "", None),
        ("airspy", True, False, False, "GPS disables", "biastee=false"),
        ("hackrf", False, ["hackrf"], False, "radio disables", "bias_tx=false"),
        ("hackrf", None, [], False, "", "bias_tx=false"),
        ("rtl", None, [], False, "", None),
        ("far", None, True, False, "external", None),
    ],
)
def test_snapshot_power_matches_status(setup, name, radio, gps_bias, powered, warning, off_setting):
    manager, ext, _, _ = setup
    manager.config.sections["gps"] = {"bias_tee": gps_bias}
    r = manager.resolved[name]
    manager.resolved[name] = replace(r, spec=replace(r.spec, bias_tee=radio))
    row = next(item for item in ext.radios() if item["name"] == name)
    assert row["bias_tee"] is powered
    assert row["bias_setting"] == off_setting
    assert warning in row["bias_warning"] if warning else not row["bias_warning"]
    for fix in (False, True):
        _, argv = ext.plan(name, fix=fix)
        assert ("--no-bias-tee" not in argv) is powered
        assert [v for v in argv if v.startswith("bias")] == ([off_setting] if off_setting else [])


@pytest.mark.parametrize("power", [True, False])
@pytest.mark.parametrize(
    "identity",
    [
        {"serial_fallback": True},
        {"serial": ""},
        {"serial": "h1,extra=value"},
        {"extra": (("remote", "tcp://pi:55132,serial=other"),)},
    ],
)
def test_gps_cannot_switch_power_on_ambiguous_receiver(setup, power, identity):
    manager, ext, fake, _ = setup
    radio = manager.resolved["airspy"]
    manager.config.sections["gps"] = {"radios": ["airspy"]}
    manager.resolved["airspy"] = replace(
        radio, spec=replace(radio.spec, bias_tee=power), device=replace(radio.device, **identity)
    )
    row = next(item for item in ext.radios() if item["name"] == "airspy")
    assert not row["idle"] and "serial number" in row["why"]
    assert ext._due(ext.started_at + 86400) is None
    for fix in (False, True):
        with pytest.raises(gps.GpsError, match="serial number"):
            ext.request("airspy", fix=fix)
    assert not ext.queue and not fake.calls and not manager.leases.all()


@pytest.mark.parametrize("failed", [False, True])
def test_automatic_capture_keeps_generic_rtl_unpowered_and_logs_warning(setup, failed):
    m, ext, fake, _ = setup
    m.config.sections["gps"] = {"bias_tee": ["rtl"], "radios": ["rtl"], "fix_every": 0}
    if failed:
        fake.env["GPS_FAIL"] = "1"
    status = next(r for r in ext.radios() if r["name"] == "rtl")
    assert status["bias_tee"] is False
    assert "external" in status["bias_warning"]
    ext.tick(ext.started_at + 86400)
    assert done(ext)
    assert "--no-bias-tee" in fake.calls[0]
    assert not any("biastee=" in arg for arg in fake.calls[0])
    last = json.loads(ext.results.read_text().splitlines()[-1])
    assert last["bias_warning"] == status["bias_warning"] == ext.latest["rtl"]["bias_warning"]
    assert ("error" in last) is failed


@pytest.mark.parametrize("product", ["Blog V3", "Blog V4", None])
def test_managed_gps_accepts_blog_or_declared_rtl(setup, product):
    m, ext, _, _ = setup
    m.config.sections["gps"] = {"bias_tee": ["rtl"]}
    radio = m.resolved["rtl"]
    if product is None:
        m.resolved["rtl"] = replace(radio, spec=replace(radio.spec, bias_tee=True))
    else:
        extra = (("manufacturer", "RTLSDRBlog"), ("product", product))
        m.resolved["rtl"] = replace(radio, device=replace(radio.device, extra=extra))
    _, argv = ext.plan("rtl", False)
    assert "--no-bias-tee" not in argv and "biastee=true" in argv
    assert next(r for r in ext.radios() if r["name"] == "rtl")["bias_setting"] == "biastee=true"


@pytest.mark.parametrize(
    "manufacturer,product",
    [("Generic", "RTL2832U"), ("", ""), ("RTLSDRBlog", "Blog V2"), ("Other", "Blog V4")],
)
def test_gps_does_not_infer_rtl_switch_from_label_or_serial(setup, manufacturer, product):
    m, ext, _, _ = setup
    m.config.sections["gps"] = {"bias_tee": ["rtl"]}
    radio = m.resolved["rtl"]
    dev = replace(
        radio.device,
        serial="BlogV4",
        label="RTLSDRBlog V4",
        extra=(("manufacturer", manufacturer), ("product", product)),
    )
    m.resolved["rtl"] = replace(radio, device=dev)
    row = next(r for r in ext.radios() if r["name"] == "rtl")
    assert not row["bias_tee"] and "external" in row["bias_warning"]
    _, argv = ext.plan("rtl", False)
    assert "--no-bias-tee" in argv and not any("biastee=" in arg for arg in argv)

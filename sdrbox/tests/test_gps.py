"""GPS panel: snapshots on idle radios, leases, clock log, apply ppm, API."""

import io
import json
import subprocess
from dataclasses import replace
from pathlib import Path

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
        "aprs": {"device": "rtl", "run": "decoder", "decoder": "direwolf", "freq": "144.8M",
                 "autostart": False},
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
        import os

        return subprocess.Popen([PY, "-c", FAKE, *argv], env={**os.environ, **self.env}, **kw)


@pytest.fixture
def setup(tmp_path):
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
    m.start_station("aprs")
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
    for result in (["not a GPS result"], {"snapshot": {"heard": 1, "satellites": [None]}}):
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
    m.start_station("aprs")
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

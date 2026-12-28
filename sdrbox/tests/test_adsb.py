import io
import json
import os
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from helpers import wait_for
from sdrbox.cli import main
from sdrbox.processio import MAX_LINE_BYTES

from sdrbox import adsb, extensions
from sdrbox import config as cfg

GOOD = """
devices:
  rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}}
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, beast_port: 30105}
location: {lat: 45.12345, lon: 7.54321, alt: 430}
"""


@pytest.fixture
def stations(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(GOOD)
    return path


def test_registered():
    assert "sdrbox.adsb" in extensions.FEATURES


def test_aircraft_json_reader_is_bounded_and_fail_safe(tmp_path, monkeypatch):
    monkeypatch.setattr(adsb, "AIRCRAFT_JSON_MAX_BYTES", 128)
    path = tmp_path / "aircraft.json"
    path.write_text('{"aircraft": []}')
    assert adsb.read_json(path) == {"aircraft": []}

    path.write_bytes(b'{"aircraft":"\xff"}')
    assert adsb.read_json(path) is None
    path.write_text("[]")
    assert adsb.read_json(path) is None
    path.write_text('{"aircraft": {}}')
    assert adsb.read_json(path) is None

    monkeypatch.setattr(adsb, "AIRCRAFT_JSON_MAX_ENTRIES", 1)
    path.write_text('{"aircraft": [{}, {}]}')
    assert adsb.read_json(path) is None

    with path.open("wb") as fh:
        fh.seek(1024 * 1024 * 1024)
        fh.write(b"}")
    assert adsb.read_json(path) is None


def test_noise_advice_needs_recent_local_noise_in_dbfs(tmp_path, monkeypatch):
    path = tmp_path / "stats.json"

    def level(local, end=999, started=800):
        window = {"local": local, "end": end, "remote": {"noise": -14}}
        path.write_text(json.dumps({"last1min": window, "total": {"local": {"noise": -14}}}))
        return adsb.high_noise_dbfs(path, started, 1000)

    high = {"noise": -24.9, "samples_processed": 10_000}
    assert level(high) == -24.9
    assert level(high, end=900) is None
    assert level(high, end=1020) is None
    assert level(high, end=998, started=999) is None
    assert level(high, end=None) is None
    for value in (-25, -26, 0, 2, "-14", None, True, float("nan"), float("inf")):
        assert level({"noise": value}) is None
    for count in (0, -1, "0", True):
        assert level({"noise": -14, "samples_processed": count}) is None
    assert level({"noise": -14, "units": "dBFS/Hz"}) is None
    assert level({"signal": -12, "peak_signal": -3, "floor_dbfs_hz": -20}) is None
    assert level([]) is None
    path.write_text("{")
    assert adsb.high_noise_dbfs(path, 800, 1000) is None
    monkeypatch.setattr(adsb, "STATS_JSON_MAX_BYTES", 32)
    assert level(high) is None


def test_render(stations):
    text, problems = adsb.render(cfg.load(stations), "Europe/Zurich")
    assert problems == []
    # Merging (the default): the map reads the merged readsb on 30005, the
    # station's own beast_port is where it feeds the merge from.
    assert "TZ=Europe/Zurich\n" in text and "BEASTPORT=30005\n" in text
    assert "LAT=45.12345\n" in text and "LONG=7.54321\n" in text
    assert "BEASTHOST=host.docker.internal\n" in text


def test_render_warns():
    conf = cfg.parse(
        {
            "devices": {"r": {"match": {"driver": "rtlsdr"}}},
            "stations": {
                "a": {"device": "r", "run": "decoder", "decoder": "dump1090", "freq": "1090M"}
            },
        }
    )
    text, problems = adsb.render(conf, "UTC")
    assert any("without a serial" in p for p in problems)
    assert any("no `location" in p for p in problems)
    assert "LAT=" not in text and "BEASTPORT=30005" in text
    _, problems = adsb.render(cfg.parse({"devices": {}, "stations": {}}), "UTC")
    assert problems[0].startswith("no ADS-B station")


@pytest.mark.parametrize("preexisting", [False, True])
def test_cli_writes_env_private(stations, tmp_path, preexisting):
    env = tmp_path / "adsb" / ".env"
    if preexisting:
        env.parent.mkdir()
        env.write_text("OLD=world-readable\n")
        env.chmod(0o644)
    out = io.StringIO()
    previous_umask = os.umask(0o077)
    try:
        code = main(
            ["--config", str(stations), "adsb", "env", "--write", str(env), "--tz", "UTC"],
            out,
        )
    finally:
        os.umask(previous_umask)
    assert code == 0 and "Wrote" in out.getvalue()
    assert "LAT=45.12345" in env.read_text()
    assert env.stat().st_mode & 0o777 == 0o640


def test_cli_write_replacement_failure_keeps_previous_env(stations, tmp_path, monkeypatch):
    env = tmp_path / "adsb" / ".env"
    env.parent.mkdir()
    env.write_text("OLD=keep-me\n")
    env.chmod(0o644)

    def fail_replace(*_):
        raise OSError("boom")

    monkeypatch.setattr(adsb.os, "replace", fail_replace)

    out = io.StringIO()
    args = ["--config", str(stations), "adsb", "env", "--write", str(env), "--tz", "UTC"]
    assert main(args, out) == 1
    assert "cannot write" in out.getvalue()
    assert env.read_text() == "OLD=keep-me\n"
    assert env.stat().st_mode & 0o777 == 0o644
    assert list(env.parent.iterdir()) == [env]


def test_cli_check_without_station(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("devices: {}\nstations: {}\n")
    out = io.StringIO()
    assert main(["--config", str(path), "adsb"], out) == 1
    assert "warning: no ADS-B station" in out.getvalue()
    assert main(["--config", str(tmp_path / "missing.yaml"), "adsb"], io.StringIO()) == 2


def test_cli_write_error(stations, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    out = io.StringIO()
    args = ["--config", str(stations), "adsb", "env", "--write", str(blocker / "x" / ".env")]
    assert main(args, out) == 1 and "cannot write" in out.getvalue()


def test_timezone(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    tzfile = tmp_path / "timezone"
    tzfile.write_text("Europe/Zurich\n")
    assert adsb.timezone(tmp_path / "none", tzfile) == "Europe/Zurich"
    link = tmp_path / "localtime"
    link.symlink_to("/usr/share/zoneinfo/Europe/Paris")
    assert adsb.timezone(link, tmp_path / "none") == "Europe/Paris"
    assert adsb.timezone(tmp_path / "none", tmp_path / "none") == "UTC"
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    assert adsb.timezone() == "Europe/Berlin"


def test_example_has_an_adsb_station():
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
    st = adsb.adsb_station(cfg.load(example))
    assert st is not None and st.decoder == "readsb"


TWO = """
devices:
  rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}}
  airspy: {match: {driver: airspy}}
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M}
  adsb-airspy: {device: airspy, run: decoder, decoder: readsb, freq: 1090M, autostart: false}
location: {lat: 45.0, lon: 7.0}
"""


def test_check_lists_each_receivers_port(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    out = io.StringIO()
    assert main(["--config", str(path), "adsb"], out) == 0
    text = out.getvalue()
    assert "BEASTPORT=30005" in text
    assert "adsb: port 30200" in text and "adsb-airspy: port 30201" in text


def test_merge_off_warns_about_two_stations(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text(TWO + "adsb: {merge: false}\n")
    _, problems = adsb.render(cfg.load(path), "UTC")
    assert any("only one can run" in p for p in problems)


def test_merge_conf_checks_ports():
    base = cfg.parse({"devices": {}, "stations": {}, "adsb": {"beast_port": 30201}})
    with pytest.raises(cfg.ConfigError, match="outside"):
        adsb.merge_conf(base)
    with pytest.raises(cfg.ConfigError, match="window"):
        adsb.merge_conf(cfg.parse({"devices": {}, "stations": {}, "adsb": {"window": 5}}))
    assert adsb.merge_conf(cfg.parse({"devices": {}, "stations": {}}))["merge"] is True


def test_hub_command_reads_every_receiver():
    argv = adsb.hub_command([30201, 30200, 30200], Path("/run/x"), (45.0, 7.0))
    assert argv[:2] == ["readsb", "--net-only"]
    assert argv.count("--net-connector") == 2
    assert "127.0.0.1,30200,beast_in,silent_fail" in argv
    assert argv[argv.index("--net-bo-port") + 1] == "30005"
    assert argv[argv.index("--net-bi-port") + 1] == "30004"
    assert argv[-2:] == ["--write-json", "/run/x"]
    # Never the bladeRF's fixed AVR port, which its own readsb listens on.
    assert "30001" not in argv


def _doc(now, messages, planes):
    return {
        "now": now,
        "messages": messages,
        "aircraft": [
            {"hex": h, "lat": lat, "lon": lon, "rssi": rssi, "seen": 0.5, "seen_pos": 1}
            for h, lat, lon, rssi in planes
        ],
    }


def test_compare_cli_on_files(tmp_path):
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(_doc(1000, 500, [("aaa", 46.0, 7.0, -10), ("bbb", 45.0, 8.0, -20)])))
    b.write_text(json.dumps(_doc(1000, 300, [("aaa", 46.0, 7.0, -14)])))
    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    out = io.StringIO()
    args = ["--config", str(path), "adsb", "compare", "--seconds", "0"]
    args += ["--source", f"near={a}", "--source", f"far={tmp_path / 'b.json'}", "--json"]
    assert main(args, out) == 0
    rep = json.loads(out.getvalue())
    rows = {r["name"]: r for r in rep["receivers"]}
    assert rows["near"]["only"] == 1 and rows["far"]["only"] == 0
    assert rows["near"]["signal_db"] == 4.0 and rows["far"]["signal_db"] == -4.0
    assert 110 < rows["near"]["max_km"] < 112  # 1 degree of latitude north
    out = io.StringIO()
    assert main(args[:-1], out) == 0
    assert "merged" in out.getvalue() and "near" in out.getvalue()
    assert main(["--config", str(path), "adsb", "compare", "--source", "x"], io.StringIO()) == 2


class _Job:
    def __init__(self, state="running"):
        self.state = state


def test_dashboard_noise_advice_only_for_running_1090_rtl(tmp_path, monkeypatch):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager
    from sdrbox.supervisor import Job

    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    conf = cfg.load(path)
    mgr = Manager(conf, SimulatedBackend([]), Settings(data_dir=tmp_path))
    ext = adsb.make_extension(None, conf, mgr)
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    monkeypatch.setattr(adsb.oscompat, "WINDOWS", False)
    monkeypatch.setattr(adsb.Hub, "ensure", lambda self, now: None)
    jobs = {
        name: Job(name, device, None, state="running", started_at=900)
        for name, device in (("adsb", "rtlsdr:00001090"), ("adsb-airspy", "airspy:1"))
    }
    monkeypatch.setattr(mgr.supervisor, "jobs", lambda: jobs)
    monkeypatch.setattr(mgr.supervisor, "get", jobs.get)
    for name in jobs:
        folder = tmp_path / "decoded" / name
        folder.mkdir(parents=True)
        (folder / "stats.json").write_text('{"last1min":{"end":999,"local":{"noise":-14}}}')

    def hints():
        ext.tick(1000)
        rows = ext.payload()["receivers"]
        return {r["name"]: r["high_noise_dbfs"] for r in rows if "high_noise_dbfs" in r}

    assert hints() == {}  # demonstration radios
    monkeypatch.setattr(type(ext), "simulated", False)
    assert hints() == {"adsb": -14}  # even with no aircraft decoded
    jobs["adsb"].state = "restarting"
    assert hints() == {}
    jobs["adsb"].state = "running"
    station = mgr.station("adsb")
    monkeypatch.setitem(mgr.config.stations, "adsb", replace(station, freq=978_000_000))
    assert hints() == {}
    monkeypatch.setitem(mgr.config.stations, "adsb", station)
    monkeypatch.setitem(station.extra, "own_decoder", True)
    assert hints() == {}
    monkeypatch.delitem(station.extra, "own_decoder")
    assert hints() == {"adsb": -14}
    (tmp_path / "decoded" / "adsb" / "stats.json").unlink()
    assert hints() == {}
    # An absent file still consumes a read. The next tick has a fresh budget.
    jobs["adsb-airspy"].device = "rtlsdr:2"
    monkeypatch.setattr(adsb, "STATS_JSON_PER_TICK", 1)
    assert hints() == {}
    monkeypatch.setattr(adsb, "STATS_JSON_PER_TICK", 2)
    assert hints() == {"adsb-airspy": -14}


def test_extension_merges_and_compares_in_demo(tmp_path):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    conf = cfg.load(path)
    mgr = Manager(conf, SimulatedBackend([]), Settings(data_dir=tmp_path, demo=True))
    ext = adsb.make_extension(None, conf, mgr)
    ext.attach(mgr)
    assert mgr.settings.adsb_hub is True
    mgr.supervisor.jobs = lambda: {"adsb": _Job(), "adsb-airspy": _Job(), "other": _Job()}
    for i in range(5):
        ext.tick(1000.0 + 2 * i)
    rep = ext.payload()
    assert [r["name"] for r in rep["receivers"]] == ["adsb", "adsb-airspy"]
    assert rep["hub"]["state"] == "simulated" and rep["ports"]["adsb-airspy"] == 30201
    assert rep["merged"]["seen"] >= max(r["seen"] for r in rep["receivers"]) > 0
    assert any(r["max_km"] > 0 for r in rep["receivers"])
    assert ext.health() == []
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()
    ext.routes(app)
    client = TestClient(app)
    assert client.get("/api/adsb/compare").json()["stations"] == ["adsb", "adsb-airspy"]
    assert client.post("/api/adsb/compare/reset").json() == {"ok": True}
    assert ext.payload()["merged"]["seen"] == 0


def test_extension_on_windows_compares_without_a_merged_readsb(tmp_path, monkeypatch):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    monkeypatch.setattr(adsb.oscompat, "WINDOWS", True)
    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    conf = cfg.load(path)
    mgr = Manager(conf, SimulatedBackend([]), Settings(data_dir=tmp_path))
    ext = adsb.make_extension(None, conf, mgr)
    monkeypatch.setattr(type(ext), "simulated", False)
    mgr.supervisor.jobs = lambda: {"adsb": _Job(), "adsb-airspy": _Job()}
    for name, planes in (("adsb", "ab"), ("adsb-airspy", "bc")):
        folder = tmp_path / "decoded" / name
        folder.mkdir(parents=True)
        aircraft = [{"hex": f"4b180{p}", "seen": 0.1, "rssi": -9.0} for p in planes]
        doc = {"now": 1000.0, "messages": 5, "aircraft": aircraft}
        (folder / "aircraft.json").write_text(json.dumps(doc))
    ext.tick(1000.0)
    rep = ext.payload()
    assert ext.hub is None and rep["hub"]["state"] == "none" and ext.health() == []
    assert rep["ports"] == {} and rep["hub"]["beast_port"] is None
    assert rep["merged"]["seen"] == 3 and len(rep["receivers"]) == 2


def test_extension_off_when_merge_is_off(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text(TWO + "adsb: {merge: false}\n")
    assert adsb.make_extension(None, cfg.load(path), object()) is None


def test_hub_restarts_and_reports_missing_program(tmp_path, monkeypatch):
    hub = adsb.Hub(["no-such-readsb-here", "--write-json", str(tmp_path / "j")])
    hub.ensure(0.0)
    assert not hub.running and "not installed" in hub.problem
    hub = adsb.Hub(["sh", "-c", "echo hello; exit 3", str(tmp_path / "j")])
    hub.ensure(0.0)
    hub.proc.wait(5)
    hub.ensure(1.0)  # notices the exit and backs off
    assert hub.restarts == 1 and not hub.running
    hub.ensure(1.5)
    assert hub.proc is None  # still backing off
    hub.ensure(100.0)
    assert hub.proc is not None
    hub.stop()
    assert hub.summary()["restarts"] == 1


def test_hub_backs_off_from_the_start_again_after_a_long_run(tmp_path):
    hub = adsb.Hub(["sh", "-c", "exit 3", str(tmp_path / "j")])
    now = 0.0
    for _ in range(6):  # crashes in a row: longer and longer waits
        hub.ensure(now)
        hub.proc.wait(5)
        hub.ensure(now + 1)
        assert hub.proc is None
        now += 100
    assert hub._next_try - (now - 100 + 1) == 60
    hub.argv = ["sh", "-c", "exec sleep 60", str(tmp_path / "j")]
    hub.ensure(now)
    hub.ensure(now + 3600)  # an hour without trouble
    hub.proc.kill()
    hub.proc.wait(5)
    hub.ensure(now + 3601)
    assert hub._next_try - (now + 3601) == 4  # as after a first crash
    assert hub.restarts == 7  # the count the panel shows goes on


def test_extension_reports_a_map_without_traffic(tmp_path, monkeypatch):
    from sdrbox.commands import Settings
    from sdrbox.inventory import SimulatedBackend
    from sdrbox.manager import Manager

    path = tmp_path / "s.yaml"
    path.write_text(TWO)
    conf = cfg.load(path)
    mgr = Manager(conf, SimulatedBackend([]), Settings(data_dir=tmp_path, demo=True))
    ext = adsb.make_extension(None, conf, mgr)
    assert ext.payload()["map"]["state"] == "simulated"
    monkeypatch.setattr(type(ext), "simulated", False)
    assert ext.payload()["map"] == {
        "state": "unknown",
        "port": 8078,
        "aircraft": None,
        "problem": None,
    }
    ext.map.state = "no data"
    assert ext.payload()["map"]["state"] == "no data"
    (result,) = ext.health()
    assert result.status == "WARN" and "06-adsb.sh" in result.detail
    ext.map.state = "off"
    assert ext.health() == []
    merged = adsb.live_json_dir(mgr.settings, adsb.HUB_NAME)
    assert ext.merged_messages() is None
    merged.mkdir(parents=True)
    (merged / "aircraft.json").write_text('{"now": 1, "messages": 812, "aircraft": []}')
    assert ext.merged_messages() == 812


def test_hub_stops_an_unterminated_output_flood(tmp_path):
    hub = adsb.Hub(
        [
            sys.executable,
            "-c",
            f"import os,time; os.write(1,b'x'*({MAX_LINE_BYTES}+1)); time.sleep(60)",
            str(tmp_path / "j"),
        ]
    )
    hub.ensure(0.0)
    assert wait_for(lambda: hub.proc is not None and hub.proc.poll() is not None)
    assert wait_for(lambda: any("output refused" in line for line in hub.log))
    assert hub.problem and "exceeded" in hub.problem


def test_hub_says_why_readsb_exited(tmp_path, capsys):
    """A taken port was reported only as "keeps exiting"; now readsb's own
    error reaches the health check and the journal."""
    err = "Error opening the listening port 30005 (Beast TCP output): bind: Address already in use"
    hub = adsb.Hub(["sh", "-c", f"echo starting; echo '{err}'; exit 1", str(tmp_path / "j")])
    hub.ensure(0.0)
    hub.proc.wait(5)
    time.sleep(0.2)  # the reader thread drains the pipe
    hub.ensure(1.0)
    assert hub.exit_reason.startswith("opening the listening port 30005")
    assert "ss -ltnp" in hub.exit_reason
    assert hub.summary()["exit_reason"] == hub.exit_reason
    assert "merged readsb exited (1): opening the listening port 30005" in capsys.readouterr().err
    assert adsb.exit_reason(["readsb starting up.", "Normal exit."]) is None

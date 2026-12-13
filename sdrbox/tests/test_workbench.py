import io
import json
import sys
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import Store, StoreExtension
from sdrbox.supervisor import Supervisor

from sdrbox import config as cfg
from sdrbox import workbench as wb

STATIONS = {
    "devices": {"rtl": {"match": {"driver": "rtlsdr", "serial": "00000001"}, "ppm": 1.5}},
    "stations": {
        "aprs": {"device": "rtl", "run": "decoder", "decoder": "direwolf", "freq": "144.8M"},
        "pager": {"device": "rtl", "run": "decoder", "decoder": "multimon", "freq": "144.8M",
                  "modes": ["POCSAG1200"], "autostart": False},
        "ism": {"device": "rtl", "run": "decoder", "decoder": "rtl_433", "freq": "144.7M",
                "autostart": False},
        "cw": {"device": "rtl", "run": "sdrdsp", "command": "rx", "freq": "144.75M", "mode": "am",
               "events": "morse", "seconds": 60, "autostart": False},
        "rec": {"device": "rtl", "run": "sdrdsp", "command": "record", "freq": "144.8M",
                "autostart": False},
        "adsb": {"device": "rtl", "run": "decoder", "decoder": "readsb", "freq": "1090M",
                 "autostart": False},
        "far": {"device": "rtl", "run": "decoder", "decoder": "direwolf", "freq": "432M",
                "autostart": False},
    },
}  # fmt: skip
SETTINGS = Settings(
    data_dir=Path("/srv/sdr"), sdrdsp_dir=Path("/opt/box"), sdrdsp_python="python3",
    scripts_dir=Path("/opt/box/scripts"),
)  # fmt: skip


def write_capture(folder: Path, name="aprs", datatype="ci16_le", rate=1.2e6, freq=144.6e6,
                  seconds=2.0, extra=None):  # fmt: skip
    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "global": {"core:datatype": datatype, "core:sample_rate": rate, "core:version": "1.0.0",
                   "core:hw": "RTL-SDR", "sdrbox:station": "aprs", **(extra or {})},
        "captures": [{"core:sample_start": 0, "core:frequency": freq,
                      "core:datetime": "2026-12-13T10:00:00Z"}],
        "annotations": [],
    }  # fmt: skip
    (folder / f"{name}.sigmf-meta").write_text(json.dumps(meta))
    bps = wb.BYTES_PER_SAMPLE[datatype]
    (folder / f"{name}.sigmf-data").write_bytes(bytes(int(rate * seconds) * bps))
    return folder / f"{name}.sigmf-meta"


@pytest.fixture
def conf():
    return cfg.parse(STATIONS)


def test_describe_and_catalog(tmp_path):
    path = write_capture(tmp_path / "rec" / "aprs", seconds=0.5)
    c = wb.describe(path)
    assert c["seconds"] == 0.5 and c["bytes"] == 2_400_000
    assert c["low"] == 144.0e6 and c["high"] == 145.2e6
    assert c["station"] == "aprs" and c["sdrbox"] == {"station": "aprs"}
    cat = wb.Catalog([tmp_path / "rec", tmp_path / "missing"])
    (tmp_path / "rec" / "broken.sigmf-meta").write_text("{nope")
    items = cat.scan()
    assert [i["name"] for i in items] == ["aprs"]
    assert cat.get(c["id"])["path"] == str(path)
    assert cat.scan()[0] is items[0]  # cached until the file changes
    assert cat.resolve(str(path))["id"] == c["id"]
    assert cat.resolve(str(path)[: -len(".sigmf-meta")])["id"] == c["id"]
    with pytest.raises(wb.WorkbenchError):
        cat.resolve("nothing-here")
    path.unlink()
    assert cat.scan() == []


def test_replay_plans(tmp_path, conf):
    cap = wb.describe(write_capture(tmp_path, seconds=0.01))
    st = conf.stations
    argv, dec = wb.replay_plan(st["cw"], cap, SETTINGS, realtime=True)
    assert dec == "sdrdsp" and argv[5:8] == ["rx", f"file:{cap['path']}", "144750000"]
    assert (
        "--realtime" in argv and "--seconds" not in argv and argv[argv.index("--out") + 1] == "null"
    )
    argv, dec = wb.replay_plan(st["aprs"], cap, SETTINGS)
    assert dec == "direwolf" and argv[:2] == ["sh", "-c"]
    assert "--out fd:3 3>&1 1>&2 | dd bs=4096 iflag=fullblock status=none | direwolf -c " in argv[2]
    assert "/opt/box/scripts/direwolf-rx.conf -r 48000" in argv[2]
    argv, dec = wb.replay_plan(st["pager"], cap, SETTINGS, realtime=True)
    assert "fd:3:22050 --realtime" in argv[2] and "multimon-ng -t raw -a POCSAG1200 -" in argv[2]
    argv, dec = wb.replay_plan(st["ism"], cap, SETTINGS)
    assert argv[:3] == ["rtl_433", "-r", f"cs16:{cap['path'][:-11]}.sigmf-data"]
    assert argv[argv.index("-f") + 1] == "144600000"
    for name, why in (("rec", "only sdrdsp rx"), ("adsb", "cannot replay"), ("far", "outside")):
        with pytest.raises(wb.WorkbenchError, match=why):
            wb.replay_plan(st[name], cap, SETTINGS)
    odd = wb.describe(write_capture(tmp_path, "odd", datatype="cu16_le", seconds=0.01))
    with pytest.raises(wb.WorkbenchError, match="cannot read"):
        wb.replay_plan(st["ism"], odd, SETTINGS)


def test_parse_output():
    assert wb.parse_output('{"event": "morse", "text": "CQ"}', "sdrdsp")["text"] == "CQ"
    assert wb.parse_output("{broken", "sdrdsp") is None
    assert wb.parse_output("[1]", "sdrdsp") is None
    assert wb.parse_output("   ", "direwolf") is None
    assert wb.parse_output("N0CALL-9>APRS,WIDE1-1:>hello", "direwolf")["src"] == "N0CALL-9"
    assert wb.parse_output("Dire Wolf version 1.7", "direwolf") is None
    assert wb.parse_output("anything", "rtl_433") is None


class FakeManager:
    def __init__(self, conf, settings=SETTINGS):
        from sdrbox.config import resolve

        self.config = conf
        self.settings = settings
        self.resolved = resolve(conf, [])


def fake_plan(lines, code=0):
    script = "import sys\n" + "".join(f"print({line!r})\n" for line in lines)
    script += f"print('some log', file=sys.stderr)\nsys.exit({code})\n"
    return lambda st, cap, s, realtime=False: ([sys.executable, "-c", script], "direwolf")


def test_replay_runs_and_stores(tmp_path, conf, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.5))
    lines = ["N0CALL-9>APRS:>packet one", "noise", "N0CALL-9>APRS:>packet two"]
    monkeypatch.setattr(wb, "replay_plan", fake_plan(lines))
    replays = wb.Replays(store, SETTINGS)
    run_id = replays.start(FakeManager(conf), "aprs", cap, wait=True)
    run = store.run(run_id)
    assert run["state"] == "done" and run["messages"] == 2 and run["kind"] == "replay"
    assert run["stats"]["kinds"] == {"aprs": 2} and run["stats"]["capture_s"] == 0.5
    assert run["stats"]["log_tail"] == ["some log"]
    assert run["meta"]["device"]["ppm"] == 1.5 and run["meta"]["capture"]["id"] == cap["id"]
    assert run["meta"]["host"]["sdrbox"]
    msgs = store.run_messages(run_id)
    assert [m["station"] for m in msgs] == ["aprs@replay"] * 2
    assert store.search(station="aprs")["total"] == 0  # live traffic stays apart
    monkeypatch.setattr(wb, "replay_plan", fake_plan([], code=3))
    failed = replays.start(FakeManager(conf), "aprs", cap, wait=True)
    assert store.run(failed)["state"] == "failed"
    with pytest.raises(wb.WorkbenchError, match="unknown station"):
        replays.start(FakeManager(conf), "nope", cap)
    assert replays.stop(run_id) is False


def test_replay_limits_and_stop(tmp_path, conf, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    slow = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(wb, "replay_plan", lambda *a, **k: (slow, "sdrdsp"))
    replays = wb.Replays(store, SETTINGS)
    ids = [replays.start(FakeManager(conf), "cw", cap) for _ in range(wb.MAX_REPLAYS)]
    with pytest.raises(wb.WorkbenchError, match="already running"):
        replays.start(FakeManager(conf), "cw", cap)
    assert wait_for(lambda: all(i in replays._procs for i in ids))
    assert replays.stop(ids[0]) and replays.stop(ids[1])
    assert wait_for(lambda: not replays.active(), timeout=10)
    assert store.run(ids[0])["state"] == "stopped"


def test_replay_missing_program(tmp_path, conf, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    monkeypatch.setattr(wb, "replay_plan", lambda *a, **k: (["/no/such/tool"], "sdrdsp"))
    run_id = wb.Replays(store, SETTINGS).start(FakeManager(conf), "cw", cap, wait=True)
    assert store.run(run_id)["state"] == "failed" and store.run(run_id)["stats"]["error"]


def msg(t, kind="aprs", data=None, run=None, time_=None):
    return {"time": time_ if time_ is not None else 1000 + t, "kind": kind, "ident": "X",
            "label": "l", "data": data if data is not None else {"t": t}, "run": run}  # fmt: skip


def runrow(i, kind="replay", started=1000.0, ended=1010.0, stats=None):
    return {"id": i, "kind": kind, "station": "s", "source": "/x.sigmf-meta", "started": started,
            "ended": ended, "state": "done", "meta": {}, "stats": stats or {}}  # fmt: skip


def test_compare_replays_by_stream_time():
    sig = lambda t, st, lvl: {"event": "signal", "state": st, "t": t, "peak_db": lvl}  # noqa: E731
    a = [msg(0, "other", sig(1.0, "close", -30)), msg(0, "other", sig(5.0, "close", -32)),
         msg(0, "aprs", {"src": "N0CALL", "info": "x"})]  # fmt: skip
    b = [msg(0, "other", sig(1.1, "close", -36)), msg(0, "other", sig(9.0, "close", -40))]
    res = wb.compare_runs(runrow(1, stats={"capture_s": 60}), a, runrow(2), b)
    assert (res["common"], res["only_a"], res["only_b"]) == (1, 2, 1)
    assert res["by_kind"]["other"] == {"a": 2, "b": 2, "common": 1}
    assert res["level_delta_db"] == 6.0 and res["a"]["per_minute"] == 3.0
    assert res["overlap_s"] is None and res["tolerance_s"] == 0.25
    text = wb.compare_text(res)
    assert "| decodes | 3 | 2 |" in text and "+6.0 dB" in text


def test_compare_live_runs_only_overlap():
    a = runrow(1, "live", 1000, 1100)
    b = runrow(2, "live", 1050, 1200)
    data = {"src": "N0CALL", "info": "hello", "level_db": -20}
    am = [msg(0, data=data, time_=1010), msg(0, data=data, time_=1060)]
    bm = [msg(0, data={**data, "level_db": -25}, time_=1061), msg(0, data=data, time_=1150)]
    res = wb.compare_runs(a, am, b, bm)
    assert res["overlap_s"] == 50.0
    assert (res["common"], res["only_a"], res["only_b"]) == (1, 0, 0)
    assert res["level_delta_db"] == 5.0
    far = wb.compare_runs(a, am, b, [msg(0, data=data, time_=1099)])
    assert far["common"] == 0 and far["only_b"] == 1


def test_message_key_ignores_levels_and_time():
    m1 = msg(1, data={"src": "A", "t": 1, "rssi": -3})
    m2 = msg(1, data={"src": "A", "t": 9, "rssi": -9})
    assert wb.message_key(m1) == wb.message_key(m2)
    assert wb.message_key(msg(1, data={"src": "B"})) != wb.message_key(m1)


def test_annotations(tmp_path):
    cap = wb.describe(write_capture(tmp_path, rate=48000, seconds=0.01))
    msgs = [
        msg(0, "other", {"event": "signal", "state": "open", "t": 1.0}),
        msg(0, "other", {"event": "signal", "state": "close", "t": 2.0, "duration_s": 1.0,
                         "freq": 144.8e6}),
        {**msg(0, "other", {"event": "morse", "text": "CQ", "t": 3.0}), "label": None},
        msg(0, "aprs", {"src": "N0CALL"}),
    ]  # fmt: skip
    anns, skipped = wb.annotations_for(runrow(7), msgs, cap)
    assert skipped == 1 and len(anns) == 2
    assert anns[0]["core:sample_start"] == 48000 and anns[0]["core:sample_count"] == 48000
    assert anns[0]["core:freq_lower_edge"] == 144.8e6 - 6250
    assert anns[1]["core:label"] == "CQ" and anns[1]["sdrbox:source"] == "run:7"
    assert wb.write_annotations(cap, anns, "run:7") == 2
    assert wb.write_annotations(cap, anns, "run:7") == 2  # replaced, not doubled
    raw = json.loads(Path(cap["path"]).read_text())
    assert raw["global"]["core:extensions"][0]["name"] == "sdrbox"


def test_waterfall_runner(tmp_path):
    cap = wb.describe(write_capture(tmp_path, seconds=0.01))
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return 0, json.dumps({"rows": 2}), ""

    assert wb.waterfall(cap, SETTINGS, 2, 64, 1.0, 2.0, runner) == {"rows": 2}
    assert calls[0][5:7] == ["waterfall", cap["path"]] and calls[0][-2:] == ["--seconds", "2.0"]
    with pytest.raises(wb.WorkbenchError, match="boom"):
        wb.waterfall(cap, SETTINGS, runner=lambda a, t: (1, "", "Traceback\nboom"))


@pytest.fixture
def served(tmp_path, monkeypatch):
    """A manager with simulated radios, the store and the workbench, on a test client."""
    write_capture(tmp_path / "data" / "recordings" / "aprs", seconds=0.2)
    settings = Settings(data_dir=tmp_path / "data", demo=True)
    m = Manager(cfg.parse(STATIONS), SimulatedBackend(DEMO_DEVICES), settings,
                supervisor=Supervisor(LeaseManager(), backoff=(0.05,)))  # fmt: skip
    store = Store(tmp_path / "db.sqlite")
    sx = StoreExtension(store, m, retention_days=None)
    sx.attach(m)
    calls = []

    def runner(argv, timeout):
        calls.append(argv)
        return 0, json.dumps({"rows": 1, "data": ""}), ""

    ext = wb.make_extension(type("A", (), {})(), m.config, m)
    ext.runner = runner
    ext.attach(m)
    app = FastAPI()
    ext.routes(app)
    ext.start()
    client = TestClient(app)
    client.m, client.ext, client.store, client.calls = m, ext, store, calls
    yield client
    ext.stop()
    m.shutdown()


def test_live_runs_follow_the_stations(served):
    m, store = served.m, served.store
    m.start_station("aprs")
    run_id = m.run_ids["aprs"]
    run = store.run(run_id)
    assert run["kind"] == "live" and run["source"] == "rtl (rtlsdr:00000001)"
    assert run["meta"]["device"]["ppm"] == 1.5 and run["meta"]["command"]
    m.publish("aprs", {"src": "N0CALL", "dst": "APRS", "info": ">x"})
    assert store.run_messages(run_id)[0]["run"] == run_id
    m.start_station("aprs")  # restart: one run ends, the next begins
    assert store.run(run_id)["state"] == "restarted" and m.run_ids["aprs"] != run_id
    m.stop_station("aprs")
    assert "aprs" not in m.run_ids
    assert served.ext.status()["live_runs"] == {}
    m.start_station("cw")
    m.supervisor.stop("cw")  # ended without the manager noticing
    served.ext.tick()
    assert "cw" not in m.run_ids
    m.start_station("aprs")
    served.ext.stop()
    assert store.runs(station="aprs")[0]["state"] == "stopped"


def test_dangling_runs_are_closed(tmp_path):
    s = Store(tmp_path / "x.sqlite")
    s.start_run("live", "a", "rtl", {})
    assert s.close_dangling_runs() == 1
    assert s.runs()[0]["state"] == "interrupted"


def test_api(served):
    c = served
    caps = c.get("/api/captures").json()
    assert caps["items"][0]["name"] == "aprs"
    cid = caps["items"][0]["id"]
    detail = c.get(f"/api/captures/{cid}").json()
    assert detail["meta"]["global"]["core:hw"] == "RTL-SDR"
    ok = {s["name"]: s["ok"] for s in detail["stations"]}
    assert ok["aprs"] and ok["cw"] and not ok["adsb"] and not ok["far"]
    assert c.get(f"/api/captures/{cid}/waterfall?rows=10").json()["rows"] == 1
    c.get(f"/api/captures/{cid}/waterfall?rows=10")
    assert len(c.calls) == 1  # cached
    assert c.get("/api/captures/nope").status_code == 404
    # Replays in demo mode run the stand-in job: a few sample decodes.
    r = c.post(f"/api/captures/{cid}/replay", json={"station": "aprs"})
    assert r.status_code == 200, r.text
    run_id = r.json()["run"]
    assert wait_for(lambda: c.store.run(run_id)["state"] != "running", timeout=20)
    run = c.get(f"/api/runs/{run_id}").json()
    assert run["kind"] == "replay" and run["items"]
    assert c.post(f"/api/captures/{cid}/replay", json={"station": "nope"}).status_code == 400
    assert c.get(f"/api/captures/{cid}").json()["runs"][0]["id"] == run_id
    second = c.post(f"/api/captures/{cid}/replay", json={"station": "aprs"}).json()["run"]
    assert wait_for(lambda: c.store.run(second)["state"] != "running", timeout=20)
    cmp = c.get(f"/api/runs/compare?a={run_id}&b={second}").json()
    assert cmp["a"]["id"] == run_id and "| decodes |" in cmp["text"]
    assert c.get("/api/runs/compare?a=1&b=999").status_code == 404
    assert len(c.get("/api/runs?kind=replay").json()["items"]) == 2
    assert c.get("/api/runs/999").status_code == 404
    assert c.post(f"/api/runs/{run_id}/stop").status_code == 409
    assert c.ext.status()["captures"] == 1


def test_api_without_store(tmp_path):
    m = Manager(cfg.parse(STATIONS), SimulatedBackend(DEMO_DEVICES), Settings(data_dir=tmp_path))
    ext = wb.WorkbenchExtension(m, [tmp_path])
    ext.attach(m)
    app = FastAPI()
    ext.routes(app)
    assert TestClient(app).get("/api/runs").status_code == 409
    ext.on_started("aprs")  # no store: nothing to record, no error
    with pytest.raises(wb.WorkbenchError):
        ext.replays  # noqa: B018
    assert wb.make_extension(type("A", (), {"no_workbench": True})(), None, m) is None


def run(*argv):
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def test_cli(tmp_path, monkeypatch):
    rec = tmp_path / "data" / "recordings"
    path = write_capture(rec, seconds=0.5)
    conf = tmp_path / "s.yaml"
    conf.write_text(json.dumps({**STATIONS, "store": {"path": str(tmp_path / "db.sqlite")}}))
    base = ["--config", str(conf)]
    code, text = run(*base, "captures", "list", "--data-dir", str(tmp_path / "data"))
    assert code == 0 and "144.6000" in text and "aprs" in text
    code, text = run(*base, "captures", "list", "--dir", str(tmp_path / "none"))
    assert "no recordings" in text
    code, text = run(*base, "captures", "list", "--dir", str(rec), "--json")
    assert json.loads(text.splitlines()[0])["name"] == "aprs"
    code, text = run("captures", "show", str(path))
    assert code == 0 and json.loads(text)["meta"]["global"]["core:hw"] == "RTL-SDR"
    assert run("captures", "show", "missing")[0] == 2

    lines = ['{"event": "morse", "text": "CQ", "t": 0.25, "duration_s": 0.1}']
    monkeypatch.setattr(wb, "replay_plan", fake_plan(lines))
    monkeypatch.setattr(
        wb, "parse_output", lambda line, dec: json.loads(line) if "{" in line else None
    )
    code, text = run(*base, "replay", str(path), "--station", "cw")
    assert code == 0 and "run 1: done, 1 decodes" in text
    code, text = run(*base, "replay", str(path), "--station", "cw", "--json")
    assert json.loads(text)["items"][0]["data"]["text"] == "CQ"
    assert run(*base, "replay", str(path), "--station", "nope")[0] == 2
    monkeypatch.setattr(wb, "replay_plan", fake_plan([], code=1))
    code, text = run(*base, "replay", str(path), "--station", "cw")
    assert code == 1 and "some log" in text

    code, text = run(*base, "runs", "list")
    assert code == 0 and "replay" in text and "cw" in text
    assert json.loads(run(*base, "runs", "list", "--json")[1].splitlines()[0])["id"] == 3
    code, text = run(*base, "runs", "show", "1")
    assert json.loads(text)["items"][0]["data"]["text"] == "CQ"
    assert run(*base, "runs", "show", "99")[0] == 2
    code, text = run(*base, "runs", "compare", "1", "2")
    assert code == 0 and "Common decodes: 1" in text
    assert json.loads(run(*base, "runs", "compare", "1", "2", "--json")[1])["common"] == 1
    assert run(*base, "runs", "compare", "1", "99")[0] == 2
    code, text = run(*base, "captures", "annotate", str(path), "--run", "1")
    assert code == 0 and "1 annotations from run 1" in text
    assert wb.describe(path)["annotations"] == 1
    assert run(*base, "captures", "annotate", str(path), "--run", "99")[0] == 2
    assert run(*base, "captures", "annotate", "missing", "--run", "1")[0] == 2


def test_fmt_helpers():
    assert wb._fmt_bytes(512) == "512 B" and wb._fmt_bytes(2_500_000) == "2.5 MB"
    assert wb._fmt_ts(None) == "-"
    assert wb._device_source({}) == "?"
    time.sleep(0)

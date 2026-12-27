import io
import json
import sqlite3
import stat
import sys
import threading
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
from sdrbox import recordings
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


def test_catalog_gets_link_counts_from_files_on_windows(tmp_path, monkeypatch):
    from unittest.mock import MagicMock

    meta = write_capture(tmp_path, seconds=0.01)
    entry = MagicMock()
    entry.name, entry.path = meta.name, str(meta)
    entry.is_dir.return_value = False
    entry.is_file.return_value = True
    # Windows DirEntry.stat omits device, inode and link count.
    entry.stat.return_value.st_nlink = 0
    entry.stat.return_value.st_mode = meta.stat().st_mode
    directory = MagicMock()
    directory.__iter__.return_value = [entry]
    monkeypatch.setattr(wb.os, "scandir", lambda _path: directory)
    catalog = wb.Catalog([tmp_path])
    assert [item["path"] for item in catalog.scan()] == [str(meta)]
    (tmp_path / "another-link").hardlink_to(meta)
    assert catalog.scan() == []


def test_capture_catalogue_bounds_depth_count_and_metadata(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    for i in range(5):
        write_capture(root / f"r{i}", name=f"r{i}", seconds=0.01)
    deep = root / "a" / "b"
    write_capture(deep, name="deep", seconds=0.01)
    monkeypatch.setattr(wb, "CATALOG_MAX_FILES", 2)
    monkeypatch.setattr(wb, "CATALOG_MAX_ENTRIES", 100)
    monkeypatch.setattr(wb, "CATALOG_MAX_DIRS", 20)
    monkeypatch.setattr(wb, "CATALOG_MAX_DEPTH", 1)
    cat = wb.Catalog([root])
    items = cat.scan()
    assert len(items) <= 2 and cat.partial
    assert "file limit" in cat.reason and "depth limit" in cat.reason
    assert all(item["name"] != "deep" for item in items)
    assert cat.stats["entries"] <= wb.CATALOG_MAX_ENTRIES

    huge = root / "huge.sigmf-meta"
    huge.write_bytes(b"{" + b"x" * 1024 + b"}")
    monkeypatch.setattr(wb, "CAPTURE_META_MAX", 128)
    with pytest.raises(wb.WorkbenchError, match="exceeds"):
        wb.describe(huge)
    malformed = root / "malformed.sigmf-meta"
    malformed.write_text("[]")
    with pytest.raises(wb.WorkbenchError, match="JSON object"):
        wb.describe(malformed)


def test_capture_catalogue_has_aggregate_metadata_budget_and_finite_numbers(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    first = write_capture(root / "a", name="a", seconds=0.01)
    write_capture(root / "b", name="b", seconds=0.01)
    monkeypatch.setattr(wb, "CATALOG_MAX_META_BYTES", first.stat().st_size)
    cat = wb.Catalog([root])
    for _ in range(3):
        items = cat.scan()
        assert len(items) == 1
        assert cat.partial and "metadata byte limit" in cat.reason
        assert cat.stats["metadata_bytes"] == cat._cache_bytes == first.stat().st_size
        assert set(cat._cache) == {Path(items[0]["path"])}

    raw = json.loads(first.read_text())
    raw["global"]["core:sample_rate"] = float("nan")
    first.write_text(json.dumps(raw))
    with pytest.raises(wb.WorkbenchError, match="sample rate"):
        wb.describe(first)
    raw["global"]["core:sample_rate"] = 1.2e6
    raw["captures"][0]["core:frequency"] = float("inf")
    first.write_text(json.dumps(raw))
    with pytest.raises(wb.WorkbenchError, match="frequency"):
        wb.describe(first)


def test_capture_catalogue_charges_opened_file_not_discovery_size(tmp_path, monkeypatch):
    root = tmp_path / "recordings"
    path = write_capture(root, name="raced", seconds=0.01)
    initial = path.stat().st_size
    monkeypatch.setattr(wb, "CATALOG_MAX_META_BYTES", initial + 8)
    cat = wb.Catalog([root])
    discover = cat._candidates

    def grow_after_discovery(deadline):
        found = discover(deadline)
        path.write_bytes(path.read_bytes() + b" " * 64)
        return found

    monkeypatch.setattr(cat, "_candidates", grow_after_discovery)
    assert cat.scan() == []
    assert cat.partial and "metadata byte limit" in cat.reason
    assert cat.stats["metadata_bytes"] == 0


def test_capture_metadata_rejects_links(tmp_path):
    path = write_capture(tmp_path / "recording", seconds=0.01)
    linked = tmp_path / "linked.sigmf-meta"
    linked.hardlink_to(path)
    with pytest.raises(wb.WorkbenchError, match="single-link"):
        wb.describe(path)
    linked.unlink()
    symlink = tmp_path / "symlink.sigmf-meta"
    symlink.symlink_to(path)
    with pytest.raises(wb.WorkbenchError, match="symbolic link"):
        wb.describe(symlink)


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
    assert " nbfm --volume 0.25 --out" in argv[2]  # as loud as the live station (#313)
    argv, dec = wb.replay_plan(st["pager"], cap, SETTINGS, realtime=True)
    assert "fd:3:22050 --realtime" in argv[2] and "multimon-ng -t raw -a POCSAG1200 -" in argv[2]
    assert "--volume" not in argv[2]
    argv, dec = wb.replay_plan(st["ism"], cap, SETTINGS)
    assert argv[:3] == ["rtl_433", "-r", f"cs16:{cap['path'][:-11]}.sigmf-data"]
    assert argv[argv.index("-f") + 1] == "144600000"
    assert argv[argv.index("-Y") + 1] == "autolevel"  # reads what the live station reads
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
    lines = wb.line_parser("direwolf")  # one per replay: the level before each frame
    assert wb.parse_output("N0CALL-9 audio level = 50(12/12)   [NONE]", "direwolf", lines) is None
    assert wb.parse_output("N0CALL-9>APRS:>hi", "direwolf", lines)["audio_level"] == 50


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


def test_replay_ends_its_run_when_the_database_is_held(tmp_path, conf, monkeypatch):
    """Another program writes for longer than the replay is ready to wait: the run fails
    and says why, its program is stopped, and no replay stays behind as running."""
    store = Store(tmp_path / "db.sqlite")
    store._db.execute("PRAGMA busy_timeout = 10")
    monkeypatch.setattr(wb, "STORE_PATIENCE_S", 0.05)
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    many = [f"N0CALL-9>APRS:>packet {n}" for n in range(450)]
    endless = "import time\ntime.sleep(60)\n"
    plan = fake_plan(many)

    def slow_end(*args, **kwargs):
        (python, c, script), decoder = plan(*args, **kwargs)
        return [python, c, script.replace("sys.exit(0)", "sys.stdout.flush()\n" + endless)], decoder

    monkeypatch.setattr(wb, "replay_plan", slow_end)
    replays = wb.Replays(store, SETTINGS)
    add_many = store.add_many

    def hold_then_add(*args, **kwargs):
        if not other.in_transaction:
            other.execute("BEGIN IMMEDIATE")
        try:
            return add_many(*args, **kwargs)
        finally:
            other.execute("ROLLBACK")

    monkeypatch.setattr(store, "add_many", hold_then_add)
    other = sqlite3.connect(store.path, isolation_level=None, check_same_thread=False)
    run_id = replays.start(FakeManager(conf), "aprs", cap)
    assert wait_for(lambda: not replays.active(), timeout=10)
    run = store.run(run_id)
    assert run["state"] == "failed" and run["messages"] == 0
    assert any("cannot store the messages" in line for line in run["stats"]["log_tail"])
    assert not replays._procs and not replays._threads
    other.close()
    store.close()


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


def test_replay_capacity_is_reserved_atomically(tmp_path, conf, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    slow = [sys.executable, "-c", "import time; time.sleep(30)"]
    monkeypatch.setattr(wb, "replay_plan", lambda *a, **k: (slow, "sdrdsp"))
    replays = wb.Replays(store, SETTINGS)
    gate = threading.Barrier(8)
    ids, errors = [], []

    def start():
        gate.wait()
        try:
            ids.append(replays.start(FakeManager(conf), "cw", cap))
        except wb.WorkbenchError as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=start) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(ids) == wb.MAX_REPLAYS and len(errors) == 8 - wb.MAX_REPLAYS
    assert all("already running" in error for error in errors)
    assert wait_for(lambda: all(i in replays._procs for i in ids))
    for run_id in ids:
        assert replays.stop(run_id)
    assert wait_for(lambda: not replays.active(), timeout=10)


def test_replay_missing_program(tmp_path, conf, monkeypatch):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    monkeypatch.setattr(wb, "replay_plan", lambda *a, **k: (["/no/such/tool"], "sdrdsp"))
    replays = wb.Replays(store, SETTINGS)
    run_id = replays.start(FakeManager(conf), "cw", cap, wait=True)
    assert store.run(run_id)["state"] == "failed" and store.run(run_id)["stats"]["error"]
    assert replays.active() == [] and replays._starting == 0


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_replay_kills_a_child_with_an_unbounded_output_line(tmp_path, conf, monkeypatch, stream):
    store = Store(tmp_path / "db.sqlite")
    cap = wb.describe(write_capture(tmp_path / "rec", seconds=0.1))
    monkeypatch.setattr(wb, "REPLAY_LINE_MAX", 1024)
    noisy = [
        sys.executable,
        "-c",
        f"import sys,time; sys.{stream}.buffer.write(b'x'*4096); "
        f"sys.{stream}.buffer.flush(); time.sleep(30)",
    ]
    monkeypatch.setattr(wb, "replay_plan", lambda *a, **k: (noisy, "sdrdsp"))
    replays = wb.Replays(store, SETTINGS)
    started = time.monotonic()
    run_id = replays.start(FakeManager(conf), "cw", cap, wait=True)
    run = store.run(run_id)
    assert time.monotonic() - started < 5
    assert run["state"] == "failed"
    assert "output line exceeds 1024 bytes" in "\n".join(run["stats"]["log_tail"])
    assert replays.active() == [] and replays._starting == 0
    assert not [t for t in threading.enumerate() if t.name == f"replay-stderr-{run_id}"]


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
    # One decode each in the 50 s that both ran, of runs that took 100 and 150 s.
    assert res["a"]["per_minute"] == res["b"]["per_minute"] == 1.2 and res["a"]["seconds"] == 100
    far = wb.compare_runs(a, am, b, [msg(0, data=data, time_=1099)])
    assert far["common"] == 0 and far["only_b"] == 1


def test_compare_repeated_keys_is_bounded_and_validates_limits():
    n = 10_000
    a = [msg(i, data={"src": "SAME", "t": i * 0.01}) for i in range(n)]
    b = [msg(i, data={"src": "SAME", "t": i * 0.01 + 0.001}) for i in range(n)]
    started = time.monotonic()
    result = wb.compare_runs(runrow(1), a, runrow(2), b)
    assert result["common"] == n and result["only_a"] == result["only_b"] == 0
    assert time.monotonic() - started < 3  # guards against the former O(n^2) scan
    for bad in (-1, float("nan"), wb.MAX_COMPARE_TOLERANCE_S + 1):
        with pytest.raises(wb.WorkbenchError, match="tolerance"):
            wb.compare_runs(runrow(1), [], runrow(2), [], bad)
    with pytest.raises(wb.WorkbenchError, match="limited"):
        wb.compare_runs(runrow(1), [a[0]] * (wb.MAX_COMPARE_MESSAGES + 1), runrow(2), [])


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
    run = runrow(7)
    run["meta"] = {"station": {"extra": {"mode": "am"}}}
    anns, skipped = wb.annotations_for(run, msgs, cap)
    assert skipped == 1 and len(anns) == 2
    assert anns[0]["core:sample_start"] == 48000 and anns[0]["core:sample_count"] == 48000
    assert anns[0]["core:freq_lower_edge"] == 144.8e6 - 4500
    assert anns[0]["core:freq_upper_edge"] == 144.8e6 + 4500
    assert anns[1]["core:label"] == "CQ" and anns[1]["sdrbox:source"] == "run:7"
    assert wb.write_annotations(cap, anns, "run:7") == 2
    assert wb.write_annotations(cap, anns, "run:7") == 2  # replaced, not doubled
    raw = json.loads(Path(cap["path"]).read_text())
    assert raw["global"]["core:extensions"][0]["name"] == "sdrbox"


def test_annotations_tolerate_malformed_decoder_fields(tmp_path):
    cap = wb.describe(write_capture(tmp_path, rate=48000, seconds=0.01))
    msgs = [
        msg(0, "other", {"event": "signal", "state": "close", "t": 2.0, "duration_s": "long",
                         "freq": float("nan")}),
        msg(0, "other", {"event": "morse", "text": "CQ", "t": float("inf")}),
        msg(0, "other", {"event": "morse", "text": "DE", "t": 1.0, "duration_s": -3}),
    ]  # fmt: skip
    anns, skipped = wb.annotations_for(runrow(7), msgs, cap)
    assert skipped == 1 and len(anns) == 2
    assert anns[0]["core:sample_start"] == 96000 and "core:sample_count" not in anns[0]
    assert "core:freq_lower_edge" not in anns[0]
    assert "core:sample_count" not in anns[1]
    assert wb.write_annotations(cap, anns, "run:7") == 2


def test_annotation_publication_is_private_atomic_and_preserves_mode(tmp_path, monkeypatch):
    path = write_capture(tmp_path, rate=48000, seconds=0.01)
    cap = wb.describe(path)
    path.chmod(0o640)
    expected_mode = stat.S_IMODE(path.stat().st_mode)
    victim = tmp_path / "victim"
    victim.write_text("do not overwrite")
    collision = tmp_path / ".sdrbox-ann-deadbeef.tmp"
    collision.symlink_to(victim)
    monkeypatch.setattr(wb.secrets, "token_hex", lambda _n: "deadbeef")
    with pytest.raises(wb.WorkbenchError, match="private annotation staging"):
        wb.write_annotations(cap, [], "run:1")
    assert victim.read_text() == "do not overwrite"
    assert stat.S_IMODE(path.stat().st_mode) == expected_mode

    monkeypatch.setattr(wb.secrets, "token_hex", lambda _n: "fresh")
    monkeypatch.setattr(wb, "_annotation_dirfd_available", lambda: False)
    assert wb.write_annotations(cap, [], "run:1") == 0
    assert stat.S_IMODE(path.stat().st_mode) == expected_mode
    assert not (tmp_path / ".sdrbox-ann-fresh.tmp").exists()


def test_annotation_publication_rejects_metadata_identity_race(tmp_path, monkeypatch):
    path = write_capture(tmp_path, rate=48000, seconds=0.01)
    cap = wb.describe(path)
    original = wb._json_object

    def swap_after_read(meta, limit=None):
        raw = original(meta, limit)
        replacement = meta.with_name("replacement.sigmf-meta")
        replacement.write_text(json.dumps(raw))
        replacement.replace(meta)
        return raw

    monkeypatch.setattr(wb, "_json_object", swap_after_read)
    with pytest.raises(wb.WorkbenchError, match="changed while reading"):
        wb.write_annotations(cap, [], "run:1")
    assert not list(tmp_path.glob(".sdrbox-ann-*.tmp"))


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


def test_waterfall_worker_kills_output_overflow(monkeypatch):
    monkeypatch.setattr(wb, "WATERFALL_STDOUT_MAX", 1024)
    code, out, err = wb._run(
        [
            sys.executable,
            "-c",
            "import sys,time; sys.stdout.write('x'*4096); sys.stdout.flush(); time.sleep(5)",
        ],
        10,
    )
    assert code == 1 and len(out.encode()) <= 1024
    assert "waterfall child stdout exceeded 1024 bytes" in err
    assert not [t for t in threading.enumerate() if t.name.startswith("child-")]


def test_waterfall_request_budget():
    assert wb.waterfall_request(256, 512, 0, None) == (256, 512, 0.0, None)
    for args, match in (
        ((0, 512, 0, None), "rows"),
        ((1, 8, 0, None), "bins"),
        ((2000, 4096, 0, None), r"rows \* bins"),
        ((1, 16, -1, None), "start"),
        ((1, 16, float("inf"), None), "start"),
        ((1, 16, 0, 0), "seconds"),
    ):
        with pytest.raises(wb.WorkbenchError, match=match):
            wb.waterfall_request(*args)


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


def test_start_keeps_runs_of_stations_already_running(tmp_path):
    """Stations autostart before the extensions: start() must not close their fresh runs."""
    settings = Settings(data_dir=tmp_path / "data", demo=True)
    m = Manager(cfg.parse(STATIONS), SimulatedBackend(DEMO_DEVICES), settings,
                supervisor=Supervisor(LeaseManager(), backoff=(0.05,)))  # fmt: skip
    store = Store(tmp_path / "db.sqlite")
    StoreExtension(store, m, retention_days=None).attach(m)
    stale = store.start_run("live", "cw", "rtl", {})  # left over from a crash
    ext = wb.make_extension(type("A", (), {})(), m.config, m)
    ext.attach(m)
    m.start_station("aprs")
    run_id = m.run_ids["aprs"]
    ext.start()
    try:
        assert store.run(run_id)["state"] == "running"
        assert store.run(stale)["state"] == "interrupted"
    finally:
        ext.stop()
        m.shutdown()


def test_dangling_runs_are_closed(tmp_path):
    s = Store(tmp_path / "x.sqlite")
    s.start_run("live", "a", "rtl", {})
    assert s.close_dangling_runs() == 1
    assert s.runs()[0]["state"] == "interrupted"


def test_api(served, monkeypatch):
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
    assert c.get(f"/api/captures/{cid}/waterfall?rows=0").status_code == 422
    assert c.get(f"/api/captures/{cid}/waterfall?rows=2000&bins=4096").status_code == 422
    c.ext._wf_slots.acquire()
    c.ext._wf_slots.acquire()
    try:
        assert c.get(f"/api/captures/{cid}/waterfall?rows=11").status_code == 429
    finally:
        c.ext._wf_slots.release()
        c.ext._wf_slots.release()
    monkeypatch.setattr(wb, "WATERFALL_CACHE_BYTES", 1024)
    c.ext.runner = lambda a, t: (
        0,
        json.dumps({"rows": 1, "data": "", "other": "x" * 2048}),
        "",
    )
    oversized = c.get(f"/api/captures/{cid}/waterfall?rows=12")
    assert oversized.status_code == 200
    assert not any(item.get("other") for item, _ in c.ext._wf_cache.values())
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
    assert c.get(f"/api/runs/compare?a={run_id}&b={second}&tolerance=-1").status_code == 422
    c.ext._compare_slots.acquire()
    c.ext._compare_slots.acquire()
    try:
        assert c.get(f"/api/runs/compare?a={run_id}&b={second}").status_code == 429
    finally:
        c.ext._compare_slots.release()
        c.ext._compare_slots.release()
    assert c.get("/api/runs/compare?a=1&b=999").status_code == 404
    assert len(c.get("/api/runs?kind=replay").json()["items"]) == 2
    assert c.get("/api/runs/999").status_code == 404
    assert c.post(f"/api/runs/{run_id}/stop").status_code == 409
    assert c.ext.status()["captures"] == 1


def test_capture_api_reports_partial_catalogue_and_fails_closed(served, monkeypatch):
    root = served.ext.catalog.dirs[0]
    write_capture(root / "second", name="second", seconds=0.01)
    monkeypatch.setattr(wb, "CATALOG_MAX_FILES", 1)
    response = served.get("/api/captures")
    assert response.status_code == 200
    listing = response.json()
    assert listing["partial"] and len(listing["items"]) == 1
    assert "file limit" in listing["reason"]
    missing = served.get("/api/captures/not-in-bounded-view")
    assert missing.status_code == 503 and "partial" in missing.json()["detail"]


def test_run_detail_route_has_absolute_materialization_cap(served, monkeypatch):
    run_id = served.store.start_run("replay", "aprs", "capture", {})
    served.store.add("aprs", {"src": "A"}, run_id=run_id)
    served.store.add("aprs", {"src": "B"}, run_id=run_id)
    monkeypatch.setattr(wb, "MAX_RUN_VIEW_MESSAGES", 1)
    response = served.get(f"/api/runs/{run_id}?limit=999")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 1


@pytest.mark.parametrize(
    ("extra", "half_width"),
    [
        ({"bandwidth_hz": 500}, 250),
        ({"mode": "wbfm"}, 100_000),
        ({"bandwidth_hz": -1, "mode": "nbfm"}, 6500),
        ({"bandwidth_hz": True}, 4500),
        ({"mode": []}, 4500),
        ({}, 4500),
    ],
)
def test_overlay_and_annotation_share_decoder_or_saved_mode_edges(served, extra, half_width):
    capture = served.get("/api/captures").json()["items"][0]
    meta = wb.run_meta(served.m, "cw")  # the saved receiver uses AM
    rid = served.store.start_run("replay", "cw", capture["path"], meta)
    freq = 144_750_000
    decode = {"event": "morse", "t": 0.05, "freq": freq, **extra}
    served.store.add("cw", decode, run_id=rid)
    run = served.get(f"/api/runs/{rid}").json()
    edges = run["items"][0]["freq_edges_hz"]
    assert edges == [freq - half_width, freq + half_width]
    annotations, skipped = wb.annotations_for(run, run["items"], capture)
    assert skipped == 0
    assert [annotations[0][f"core:freq_{edge}_edge"] for edge in ("lower", "upper")] == edges
    assert "freq_edges_hz" not in served.store.run_messages(rid)[0]


def test_unknown_width_is_time_only_and_zero_frequency_is_valid():
    data = {"event": "signal", "state": "close", "freq": 0, "t": 1.0}
    messages = [msg(1, data={**data, "bandwidth_hz": width}) for width in (0, float("inf"), 12)]
    annotations, _ = wb.annotations_for(runrow(8), messages, {"sample_rate": 48000})
    assert "core:freq_lower_edge" not in annotations[0]
    assert "core:freq_upper_edge" not in annotations[1]
    assert annotations[2]["core:freq_lower_edge"] == -6
    assert annotations[2]["core:freq_upper_edge"] == 6


def test_recordings_link_exact_indexed_pair_without_another_catalog_scan(served, monkeypatch):
    folder = served.m.settings.data_dir / "recordings"
    write_capture(folder / "other", name="aprs", rate=48000, seconds=0.125)
    write_capture(served.m.settings.data_dir / "iq", name="aprs", rate=48000, seconds=0.01)
    caps = served.get("/api/captures").json()["items"]
    by_path = {Path(c["path"]): c["id"] for c in caps}
    assert len(by_path) == 2
    monkeypatch.setattr(served.ext.catalog, "scan", lambda: pytest.fail("extra catalogue scan"))
    ext = recordings.make_extension(None, served.m.config, served.m)
    ext.routes(served.app)
    rows = served.get("/api/recordings/items?folder=recordings").json()["items"]
    assert len(rows) == 2
    for row in rows:
        meta = folder / (row["name"] + "-meta")
        assert by_path[meta] == row["capture_id"] != row["id"]
        assert served.get(f"/api/captures/{row['capture_id']}").json()["path"] == str(meta)
    other = served.get("/api/recordings/items?folder=iq").json()["items"][0]
    assert not other.get("capture_id") and other["seconds"] == 0.01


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
        wb, "parse_output", lambda line, dec, lines=None: json.loads(line) if "{" in line else None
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


def test_annotate_api_writes_replaces_and_removes_a_replays_decodes(served):
    c = served
    cid = c.get("/api/captures").json()["items"][0]["id"]
    path = c.get(f"/api/captures/{cid}").json()["path"]
    run_id = c.store.start_run("replay", "cw", path, {})
    c.store.add(
        "cw", {"event": "morse", "text": "CQ", "t": 0.05, "duration_s": 0.01}, run_id=run_id
    )
    c.store.add("cw", {"event": "morse", "text": "no time"}, run_id=run_id)
    # A running replay is refused: its decodes are not all in yet.
    assert c.post(f"/api/captures/{cid}/annotate", json={"run": run_id}).status_code == 409
    c.store.end_run(run_id, "done", {})
    r = c.post(f"/api/captures/{cid}/annotate", json={"run": run_id})
    assert r.status_code == 200, r.text
    assert r.json() == {"run": run_id, "written": 1, "skipped": 1, "total": 1}
    # The same run again replaces its annotations instead of adding a copy.
    assert c.post(f"/api/captures/{cid}/annotate", json={"run": run_id}).json()["total"] == 1
    meta = c.get(f"/api/captures/{cid}").json()["meta"]
    assert meta["annotations"][0]["core:label"] == "CQ"
    assert meta["annotations"][0]["sdrbox:source"] == f"run:{run_id}"
    assert c.get("/api/captures").json()["items"][0]["annotations"] == 1
    gone = c.post(f"/api/captures/{cid}/annotate", json={"run": run_id, "remove": True})
    assert gone.status_code == 200 and gone.json()["total"] == 0
    assert c.get(f"/api/captures/{cid}").json()["meta"]["annotations"] == []


def test_annotate_api_refuses_runs_of_other_sources_and_bad_input(served):
    c = served
    cid = c.get("/api/captures").json()["items"][0]["id"]
    live = c.store.start_run("live", "cw", "rtl (rtlsdr:00000001)", {})
    c.store.end_run(live, "stopped", {})
    other = c.store.start_run("replay", "cw", "/elsewhere/x.sigmf-meta", {})
    c.store.end_run(other, "done", {})
    for run_id in (live, other):
        r = c.post(f"/api/captures/{cid}/annotate", json={"run": run_id})
        assert r.status_code == 409 and "not a replay of this recording" in r.json()["detail"]
    assert c.post(f"/api/captures/{cid}/annotate", json={"run": 999}).status_code == 404
    assert c.post(f"/api/captures/{cid}/annotate", json={"run": "x"}).status_code == 422
    assert c.post(f"/api/captures/{cid}/annotate", json={}).status_code == 422
    assert c.post("/api/captures/nope/annotate", json={"run": live}).status_code == 404


def test_annotate_api_serialises_metadata_rewrites_and_releases_on_error(served, monkeypatch):
    c = served
    cid = c.get("/api/captures").json()["items"][0]["id"]
    path = c.get(f"/api/captures/{cid}").json()["path"]
    run_id = c.store.start_run("replay", "cw", path, {})
    c.store.end_run(run_id, "done", {})
    c.ext._annotate_lock.acquire()
    try:
        r = c.post(f"/api/captures/{cid}/annotate", json={"run": run_id})
        assert r.status_code == 429
    finally:
        c.ext._annotate_lock.release()

    def broken(*a, **kw):
        raise wb.WorkbenchError("metadata must be a single-link regular file")

    monkeypatch.setattr(wb, "write_annotations", broken)
    r = c.post(f"/api/captures/{cid}/annotate", json={"run": run_id})
    assert r.status_code == 422 and "single-link" in r.json()["detail"]
    assert not c.ext._annotate_lock.locked()


def test_cli_resolves_capture_ids_from_the_list(tmp_path, monkeypatch):
    data = tmp_path / "data"
    path = write_capture(data / "recordings" / "sub", seconds=0.1)
    extra = write_capture(tmp_path / "archive", name="old", seconds=0.1)
    conf = tmp_path / "s.yaml"
    conf.write_text(json.dumps({**STATIONS, "store": {"path": str(tmp_path / "db.sqlite")},
                                "workbench": {"captures": [str(tmp_path / "archive")]}}))  # fmt: skip
    base = ["--config", str(conf)]
    code, text = run(*base, "captures", "list", "--data-dir", str(data), "--json")
    ids = {json.loads(line)["name"]: json.loads(line)["id"] for line in text.splitlines()}
    assert set(ids) == {"aprs", "old"}
    code, text = run(*base, "captures", "show", ids["aprs"], "--data-dir", str(data))
    assert code == 0 and json.loads(text)["path"] == str(path)
    # Both commands must find the same ID in the configured SDR_DATA folder.
    monkeypatch.setattr(wb.boxconf, "data_dir", lambda: data)
    code, text = run(*base, "captures", "list", "--json")
    assert code == 0 and ids["aprs"] in {json.loads(line)["id"] for line in text.splitlines()}
    code, text = run(*base, "captures", "show", ids["aprs"])
    assert code == 0 and json.loads(text)["path"] == str(path)
    monkeypatch.setattr(wb.boxconf, "data_dir", lambda: tmp_path / "empty")
    assert run(*base, "captures", "show", ids["aprs"])[0] == 2
    assert run(*base, "captures", "show", ids["aprs"], "--data-dir", str(data))[0] == 0
    # Folders from `workbench: captures:` are searched too, as in the list.
    code, text = run(*base, "captures", "show", ids["old"], "--data-dir", str(data))
    assert code == 0 and json.loads(text)["path"] == str(extra)
    code, text = run(*base, "captures", "show", "0123456789ab", "--data-dir", str(data))
    assert code == 2 and "no capture" in text
    # A path still works and does not need the folders.
    assert run("captures", "show", str(path))[0] == 0
    code, text = run(
        *base, "captures", "annotate", ids["aprs"], "--run", "7", "--data-dir", str(data)
    )
    assert code == 2 and "no run 7" in text


def test_status_reuses_the_catalogue_count(served, monkeypatch):
    scans = []
    real = served.ext.catalog.scan
    monkeypatch.setattr(served.ext.catalog, "scan", lambda: scans.append(1) or real())
    assert served.ext.status()["captures"] == 1 and len(scans) == 1
    assert served.ext.status()["captures"] == 1 and len(scans) == 1  # cached
    root = served.ext.catalog.dirs[0]
    write_capture(root / "second", name="second", seconds=0.01)
    assert len(served.get("/api/captures").json()["items"]) == 2  # the list refreshes it
    assert served.ext.status()["captures"] == 2 and len(scans) == 2
    t = wb.time.monotonic() + wb.STATUS_SCAN_S + 1
    monkeypatch.setattr(wb.time, "monotonic", lambda: t)
    assert served.ext.status()["captures"] == 2 and len(scans) == 3


def test_indexed_capture_rechecks_the_file_without_rescanning(tmp_path, monkeypatch):
    path = write_capture(tmp_path / "a", seconds=0.001)
    cid = wb.capture_id(path)
    cat = wb.Catalog([tmp_path])
    scans = []
    discover = cat._candidates
    monkeypatch.setattr(cat, "_candidates", lambda deadline: scans.append(1) or discover(deadline))
    item = cat.get(cid)
    assert item["annotations"] == 0 and cat.get(cid) is item
    assert cat.get("unknown") is None
    data = path.with_suffix(".sigmf-data")
    data.write_bytes(b"1234")
    assert cat.get(cid)["bytes"] == 4
    raw = json.loads(path.read_text())
    raw["annotations"] = [{"core:label": "test"}]
    path.write_text(json.dumps(raw))
    assert cat.get(cid)["annotations"] == 1
    path.unlink()
    assert cat.get(cid) is None
    assert len(scans) == 1
    assert cat.scan() == [] and not cat._by_id


def test_catalog_index_drops_ids_outside_current_partial_view(tmp_path, monkeypatch):
    write_capture(tmp_path, name="a", seconds=0.001)
    write_capture(tmp_path, name="b", seconds=0.001)
    cat = wb.Catalog([tmp_path])
    first, second = cat.scan()
    monkeypatch.setattr(wb, "CATALOG_MAX_FILES", 1)
    (visible,) = cat.scan()
    hidden = first if first != visible else second
    assert cat.partial and cat.get(hidden["id"]) is None
    assert cat.get(visible["id"]) == visible


def test_waterfall_cache_follows_samples_and_processing_fields(served):
    entry = served.get("/api/captures").json()["items"][0]
    path = Path(entry["path"])
    data = path.with_suffix(".sigmf-data")
    url = f"/api/captures/{entry['id']}/waterfall"
    assert served.get(url).status_code == 200
    raw = json.loads(path.read_text())
    raw["annotations"] = [{"core:label": "mark"}]
    raw["global"]["sdrbox:keep"] = True
    path.write_text(json.dumps(raw))
    assert served.get(url).status_code == 200
    assert len(served.calls) == 1
    replaced = data.with_suffix(".new")
    replaced.write_bytes(bytes(data.stat().st_size))
    replaced.replace(data)
    assert served.get(url).status_code == 200
    raw["global"]["core:sample_rate"] = 96000
    path.write_text(json.dumps(raw))
    assert served.get(url).status_code == 200
    raw["captures"][0]["core:frequency"] = 100000
    path.write_text(json.dumps(raw))
    assert served.get(url).status_code == 200
    assert len(served.calls) == 4
    data.unlink()
    assert served.get(url).status_code == 422


def test_waterfall_does_not_cache_a_growing_recording(served):
    entry = served.get("/api/captures").json()["items"][0]
    url = f"/api/captures/{entry['id']}/waterfall"
    original = served.ext.runner

    def growing(argv, timeout):
        with Path(entry["path"]).with_suffix(".sigmf-data").open("ab") as f:
            f.write(b"1234")
        return original(argv, timeout)

    served.ext.runner = growing
    for _ in range(2):
        assert served.get(url).status_code == 200
    assert len(served.calls) == 2 and not served.ext._wf_cache


@pytest.mark.parametrize("command", [("list",), ("show", "1"), ("compare", "1", "2")])
def test_runs_cli_reports_setup_errors(tmp_path, command):
    config = tmp_path / "stations.yaml"
    for text in (None, "stations: [", json.dumps(STATIONS)):
        if text:
            config.write_text(text)
        code, result = run("--config", str(config), "runs", *command, "--db", str(tmp_path))
        assert code == 2 and result.startswith("error: ") and "Traceback" not in result


def test_catalogue_busy_does_not_queue_scans_or_misses(served, monkeypatch):
    catalog = served.ext.catalog
    original = catalog._candidates
    started, finish = threading.Event(), threading.Event()
    walks = []

    def blocked(deadline):
        walks.append(deadline)
        started.set()
        assert finish.wait(10)
        return original(deadline)

    monkeypatch.setattr(catalog, "_candidates", blocked)
    worker = threading.Thread(target=served.ext.scan)
    worker.start()
    try:
        assert started.wait(5)
        for url in ("/api/captures", "/api/captures/missing"):
            response = served.get(url)
            assert response.status_code == 429
            assert response.headers["Retry-After"] == "1"
            assert "scan in progress" in response.json()["detail"]
        assert served.ext.status()["capture_catalog_partial"]
        assert len(walks) == 1
    finally:
        finish.set()
        worker.join(5)
    assert not worker.is_alive()
    assert served.get("/api/captures").status_code == 200
    assert len(walks) == 2


def test_catalogue_scan_releases_slot_on_error(tmp_path, monkeypatch):
    catalog = wb.Catalog([tmp_path])

    def failed(deadline):
        raise OSError("scan failed")

    with monkeypatch.context() as m:
        m.setattr(catalog, "_candidates", failed)
        with pytest.raises(OSError, match="scan failed"):
            catalog.scan()
    assert catalog.scan() == []


def test_catalogue_cache_budget_includes_direct_refreshes(tmp_path, monkeypatch):
    a = write_capture(tmp_path, name="a", seconds=0.001)
    b = write_capture(tmp_path, name="b", seconds=0.001)
    monkeypatch.setattr(wb, "CATALOG_MAX_META_BYTES", 2 * a.stat().st_size)
    cat = wb.Catalog([tmp_path])
    assert len(cat.scan()) == 2
    a.write_text(a.read_text() + " ")
    for path in (a, b, a):
        assert cat.get(wb.capture_id(path))["path"] == str(path)
        assert cat._cache_bytes == path.stat().st_size
        assert set(cat._cache) == {path}


def test_waterfall_avoids_cache_when_metadata_changes_during_render(served):
    entry = served.get("/api/captures").json()["items"][0]
    path = Path(entry["path"])
    raw = path.read_text()
    url = f"/api/captures/{entry['id']}/waterfall"
    original = served.ext.runner

    def changed(argv, timeout):
        replacement = json.loads(raw)
        replacement["global"]["core:sample_rate"] = 96000
        path.write_text(json.dumps(replacement))
        return original(argv, timeout)

    served.ext.runner = changed
    assert served.get(url).status_code == 200
    assert not served.ext._wf_cache
    path.write_text(raw)
    served.ext.runner = original
    for _ in range(2):
        assert served.get(url).status_code == 200
    assert len(served.calls) == 2

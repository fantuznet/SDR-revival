"""The radio history (sdrbox/radiohistory.py): what it writes down, and what it answers."""

import json
import sqlite3
import types

import pytest
from sdrbox.radiohistory import History, Keeper, Span

from sdrbox import calibration, refwatch
from sdrbox import metrics as mx
from sdrbox import radiohistory as rh

NOW = 1_800_000_000.0
DEV = types.SimpleNamespace


class Radios:
    """A manager with two radios whose state a test sets."""

    def __init__(self, metrics=None):
        self.silent, self.jobs, self.failed, self.held = {}, {}, {}, {}
        self.metrics = metrics
        self.there = {"airspy": True, "rtl": True}
        self.supervisor = DEV(
            active_on=lambda key: [j for j in self.jobs.values() if j.on == key],
            jobs=lambda: dict(self.jobs),
        )
        self.leases = DEV(holder=self.held.get)

    @property
    def resolved(self):
        return {
            n: DEV(device=types.SimpleNamespace(key=n, get=lambda k: None) if here else None)
            for n, here in self.there.items()
        }

    def gave_up(self, name):
        return self.failed.get(name)

    def station(self, name):
        return DEV(device="airspy") if name == "adsb" else None


class Clock:
    def __init__(self):
        self.wall, self.run = NOW, 0.0

    def go(self, s):
        self.wall += s
        self.run += s


@pytest.fixture
def box(tmp_path):
    clock = Clock()
    metrics = mx.MetricsExtension(manager=None, kernel_cmd=None, data_dir=tmp_path)
    radios = Radios(metrics)
    metrics.manager = radios
    keeper = Keeper(
        radios, lambda: tmp_path / "radiohistory.db", lambda: clock.wall, lambda: clock.run
    )
    yield DEV(radios=radios, keeper=keeper, clock=clock, metrics=metrics, path=tmp_path)
    keeper.close()


def turns(box, n=1):
    for _ in range(n):
        box.clock.go(300)
        box.keeper.turn()


def spans(box, radio="airspy"):
    box.keeper.save()
    rows = box.keeper.history().spans(0, 1e12)
    return [(round(a - NOW), round(b - NOW), kind, what) for n, a, b, kind, what in rows if n == radio]  # fmt: skip


def ask(box, days=1, radios=("airspy", "rtl")):
    box.keeper.catch_up()
    return rh.answer(
        box.keeper.history(), days, box.clock.wall, {n: {} for n in radios}, lambda a, b: {}
    )


def test_every_state_of_a_radio_has_a_span(box):
    r = box.radios
    box.keeper.turn()
    r.jobs["adsb"] = DEV(name="adsb", on="airspy", restarts=0)
    turns(box)
    del r.jobs["adsb"]
    r.held["airspy"] = "spectrum view"
    turns(box)
    r.held.clear()
    r.failed["airspy"] = "adsb failed: no such device"
    turns(box)
    r.there["airspy"] = False
    turns(box)
    r.there["airspy"] = True
    r.silent["airspy"] = "does not answer"
    turns(box, 2)
    assert spans(box) == [
        (0, 300, "idle", ""),
        (300, 600, "run", "adsb"),
        (600, 900, "tool", "spectrum view"),
        (900, 1200, "failed", "adsb"),
        (1200, 1500, "missing", ""),
        (1500, 1800, "silent", ""),
    ]
    assert spans(box, "rtl") == [(0, 1800, "idle", "")]  # one row, however long


def test_a_time_without_sdrbox_stays_blank(box, tmp_path):
    turns(box, 3)
    box.keeper.close()
    box.clock.go(7200)
    box.keeper._open.clear()  # a new start
    turns(box, 3)
    assert spans(box) == [(300, 900, "idle", ""), (8400, 9000, "idle", "")]
    found = ask(box)["radios"][0]
    assert found["known_s"] == 1200 and None in found["columns"]


def test_a_clock_that_was_set_does_not_stretch_a_span(box):
    turns(box, 2)
    box.clock.wall += 40 * 86400  # set, while `run` goes on
    turns(box, 2)
    got = spans(box)
    assert got[0] == (300, 600, "idle", "")
    assert got[1][1] - got[1][0] == 300 and len(got) == 2


def test_counts_go_to_the_radio_that_had_the_job(box):
    box.keeper.turn()
    box.metrics.lost("adsb", 7)
    box.metrics.lost("spectrum view", 2, "rtl")
    box.metrics.lost("gone station", 5)  # of no radio we know
    turns(box)
    turns(box)  # nothing new: nothing twice
    box.metrics.lost("adsb", 1)
    turns(box)
    found = {r["name"]: r["counts"] for r in ask(box)["radios"]}
    assert sum(n for _, n in found["airspy"]["lost"]) == 8
    assert sum(n for _, n in found["rtl"]["lost"]) == 2
    assert box.metrics.overflows == {"adsb": 8, "spectrum view": 2, "gone station": 5}


def test_restarts_are_counted_once_per_job(box):
    job = DEV(name="adsb", on="airspy", restarts=2)
    box.radios.jobs["adsb"] = job
    turns(box)
    turns(box)
    job.restarts = 3
    turns(box)
    box.radios.jobs["adsb"] = DEV(name="adsb", on="airspy", restarts=1)  # started anew by hand
    turns(box)
    (airspy, _) = ask(box)["radios"]
    assert sum(n for _, n in airspy["counts"]["restarts"]) == 4


def test_usb_errors_find_their_radio_by_its_port(box):
    box.radios.radio_watch = DEV(ports={"airspy": "1-4.2", "rtl": "1-3"})
    m = box.metrics
    m.kernel_line("usb 1-4.2: reset high-speed USB device number 5 using xhci_hcd")
    m.kernel_line("usb 1-4: USB disconnect, device number 3")  # its hub
    m.kernel_line("usb 1-3: device descriptor read/64, error -71")
    m.kernel_line("usb 1-30: USB disconnect, device number 9")  # another port
    m.kernel_line("xhci_hcd 0000:00:14.0: WARN Event TRB for slot 3 ep 2 with no TDs")
    assert m.usb_errors == 5
    turns(box)
    found = ask(box)
    airspy, rtl = found["radios"]
    assert set(airspy["counts"]) == {"usb-reset", "usb-gone"} and set(rtl["counts"]) == {
        "usb-error"
    }
    assert {k: v[0][1] for k, v in found["other_usb"].items()} == {"usb-gone": 1, "usb-error": 1}
    assert {e["radio"] for e in found["events"]} == {"airspy", "rtl", ""}


def test_the_watch_knows_the_port_also_after_the_radio_left(tmp_path):
    entry = {"port": "1-4.2", "connected_ms": "", "busnum": "1", "devnum": "5"}
    watch = refwatch.RefWatch(DEV(silent={}, holders={}), sysfs=tmp_path)
    watch.ports = {"other": "1-4.2"}  # it was plugged in there before
    watch.seen["airspy"] = refwatch.Seen()
    found = [entry]
    watch._entry = lambda name, r, usb: found[0]
    watch.ask = lambda path: None
    watch.manager.health_due = DEV(set=lambda: None)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(refwatch, "automation_session", lambda m: __import__("contextlib").nullcontext())
        watch._look_at("airspy", None, [], 0.0)
        assert watch.ports == {"airspy": "1-4.2"}
        found[0] = None
        watch._look_at("airspy", None, [], 10.0)
    assert watch.ports == {"airspy": "1-4.2"}


def test_what_could_not_be_written_waits(box, monkeypatch):
    turns(box, 4)
    history = box.keeper.history()

    def full(*a):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as mp:
        mp.setattr(history, "add", full)
        box.metrics.lost("adsb", 3)
        box.radios.there["airspy"] = False
        box.clock.go(300)
        with pytest.raises(sqlite3.OperationalError):
            box.keeper.turn()
    turns(box)
    assert [s[2] for s in spans(box)] == ["idle", "missing"]
    assert sum(n for _, n in ask(box)["radios"][0]["counts"]["lost"]) == 3


def test_open_spans_are_not_written_at_every_turn(box, monkeypatch):
    writes = []
    history = box.keeper.history()
    add = history.add
    monkeypatch.setattr(history, "add", lambda s, c: (writes.append(len(s)), add(s, c)))
    turns(box, 13)  # an hour
    assert len(writes) == 5


def test_a_damaged_file_is_set_aside(tmp_path):
    path = tmp_path / "radiohistory.db"
    path.write_bytes(b"this is no database, whatever it says" * 40)
    history = rh.opened(path)
    assert history.spans(0, 1e12) == [] and (tmp_path / "radiohistory.db.damaged").exists()
    history.close()


def test_old_rows_go_unless_the_clock_ran_ahead(tmp_path):
    history = History(tmp_path / "h.db")
    old = NOW - 91 * 86400
    rows = [Span("a", old - 60, old, "idle"), Span("a", NOW - 60, NOW, "idle")]
    history.add(rows, {(int(old // 300), "a", "lost"): 1, (int(NOW // 300), "a", "lost"): 2})
    history.tidy(NOW, by_age=False)
    assert len(history.spans(0, 1e12)) == 2 and history.seen() is None
    history.tidy(NOW, by_age=True)
    assert len(history.spans(0, 1e12)) == len(history.counts(0, 1e12)) == 1
    assert history.seen() == NOW
    history.add([Span("a", NOW + i, NOW + i + 1, "idle") for i in range(50)], {})
    history.tidy(NOW, by_age=False, spans=10)
    assert len(history.spans(0, 1e12)) == 10
    history.close()


def test_columns_keep_a_short_absence(tmp_path):
    history = History(":memory:")
    start = (NOW // 43200 - 20) * 43200
    used = [Span("a", start + i * 1000, start + i * 1000 + 900, "run", f"s{i}") for i in range(30)]
    history.add([*used, Span("a", start + 40000, start + 40060, "missing")], {})
    found = rh.answer(history, 90, NOW, {"a": {}}, lambda a, b: {})
    (radio,) = found["radios"]
    column = next(c for c in radio["columns"] if c)
    assert len(column) == rh.MOST_DOING + 1 and ["missing", "", 60] in column
    assert found["columns"] == 180 == len(radio["columns"])
    assert found["events"][0]["kind"] == "missing" and found["events"][0]["seconds"] == 60


def test_clock_errors_come_from_the_calibration_log(tmp_path):
    log = tmp_path / "log.jsonl"
    entries = [
        {"kind": "ppm", "device": "rtl", "time": NOW - 50, "ppm": 1.2, "method": "gps"},
        {"kind": "ppm", "device": "rtl", "time": NOW - 9e6, "ppm": 9.0, "method": "gps"},
        {"kind": "ppm", "device": "rtl", "time": NOW - 40, "ppm": "x"},
        {"kind": "ppm_miss", "device": "rtl", "time": NOW - 30, "ppm": 4.5, "method": "dab"},
        {"kind": "ppm_miss", "device": "rtl", "time": None, "ppm": 4.5},
        {"kind": "noise", "device": "rtl", "time": NOW - 30},
    ]
    log.write_text("".join(json.dumps(e) + "\n" for e in entries) + '{"cut')
    assert rh.clock_errors(log, NOW - 86400, NOW) == {
        "rtl": [[round(NOW - 50), 1.2, "gps", False], [round(NOW - 30), 4.5, "dab", True]]
    }
    assert rh.clock_errors(tmp_path / "none", 0, NOW) == {}
    assert calibration.drift(entries)["rtl"]["count"] == 2  # as before


@pytest.fixture
def served(client, tmp_path):
    """The demo's dashboard with this one extension."""
    from fastapi.testclient import TestClient
    from sdrbox.web import create_app

    m = client.manager
    ext = rh.make_extension(DEV(calibration_log=tmp_path / "log.jsonl"), m.config, m)
    ext.attach(m)
    with TestClient(create_app(m, health_interval=3600, extensions=[ext])) as c:
        yield DEV(get=c.get, manager=m, ext=ext)


def test_the_demo_makes_a_past_up_and_says_so(served, tmp_path):
    for days, columns in ((1, 144), (7, 168), (30, 180), (90, 180)):
        found = served.get(f"/api/radiohistory?days={days}").json()
        assert found["simulated"] and found["columns"] == columns
        assert [r["name"] for r in found["radios"]] == list(served.manager.config.devices)
        assert all(sum(s for *_, s in c) <= found["step_s"] * 1.01 for r in found["radios"]
                   for c in r["columns"] if c)  # fmt: skip
    kinds = {k for r in found["radios"] for k in r["counts"]}
    assert {"lost", "usb-reset", "usb-gone", "restarts"} <= kinds
    assert served.get("/api/radiohistory?days=8").status_code == 400
    assert not list(tmp_path.glob("**/radiohistory.db"))


def test_starts_and_stops_are_heard_of_at_once(served):
    client, ext = served, served.ext
    name = next(n for n, s in client.manager.config.stations.items() if s.device == "airspy")
    client.manager.start_station(name)
    span = ext.keeper._open["airspy"]
    assert (span.kind, span.what) == ("run", name)
    client.manager.stop_station(name)
    assert ext.keeper._open["airspy"].kind == "idle"

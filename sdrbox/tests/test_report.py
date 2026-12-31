"""The station report: what was heard, what is new, what broke, and when it is sent."""

import json
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sdrbox.report import (
    AGAIN_S,
    DAY,
    MOST_TROUBLES,
    ReportError,
    Sender,
    Troubles,
    build,
    change,
    cmd_report,
    make_extension,
    parse,
    read,
    span,
    text,
    troubles,
)
from sdrbox.store import Store
from sdrbox.userdata import JsonFile

from sdrbox import config, places, report

NOW = datetime(2026, 12, 28, 7, 30).timestamp()  # a Monday
HERE = (47.0, 8.0)


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def bad(check="radio", status="FAIL", detail="gone", device="rtl"):
    return {"device": device, "check": check, "status": status, "detail": detail}


GOOD = [bad(status="PASS", detail="fine")]


def adsb(icao, lat, lon, **more):
    return {"hex": icao, "lat": lat, "lon": lon, "flight": f"F{icao}", **more}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "messages.db")
    yield s
    s.close()


@pytest.fixture
def record(tmp_path):
    clock, steady = Clock(), Clock(0.0)
    t = Troubles(JsonFile(tmp_path / "report.json"), clock, steady)

    def wait(seconds, results=GOOD, awake=True):
        clock.t += seconds
        steady.t += seconds if awake else 0
        t.look(results)

    return SimpleNamespace(t=t, clock=clock, steady=steady, wait=wait, file=t.file)


# -- the section ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "at", "days"),
    [
        ({"at": "mon 07:30"}, "mon 07:30", 7),
        ({"at": "07:30"}, "07:30", 1),
        ({"at": "weekdays 20:00", "days": 3}, "weekdays 20:00", 3),
        ({"at": 1110}, "18:30", 1),  # `at: 18:30` without quotes, as YAML reads it
    ],
)
def test_the_section(raw, at, days):
    plan = parse(raw)
    assert (plan.rule.text, plan.days) == (at, days)


@pytest.mark.parametrize(
    "raw",
    [
        ["mon"],
        {"days": 7},
        {"at": "someday 07:30"},
        {"at": "every 2h"},
        {"at": "07:30,19:30"},
        {"at": "07:30", "days": 0},
        {"at": "07:30", "days": True},
        {"at": "07:30", "days": 32},
        {"at": "07:30", "to": "me"},
        {"at": 1440},
    ],
)
def test_a_section_with_a_mistake_is_refused(raw):
    with pytest.raises(ReportError):
        parse(raw)
    with pytest.raises(config.ConfigError, match="report"):
        config.parse({"devices": {}, "stations": {}, "report": raw})


def test_the_latest_time_of_a_plan():
    plan = parse({"at": "mon 07:30"})
    assert plan.last(NOW) == NOW
    assert plan.last(NOW - 1) == datetime(2026, 12, 21, 7, 30).timestamp()
    assert plan.last(NOW + 6 * DAY) == NOW


# -- the record of troubles -----------------------------------------------------------


def test_a_trouble_begins_ends_and_comes_back(record):
    record.wait(0)
    record.wait(300, [bad()])
    record.wait(300, [bad(detail="still gone")])
    record.wait(300)
    (t,) = record.t.list
    assert (t["until"] - t["since"], t["times"], t["detail"]) == (600, 1, "gone")
    record.wait(300, [bad(detail="again")])  # soon after: the same one
    assert (record.t.list, t["until"], t["times"]) == ([t], None, 2)
    record.wait(300)
    record.wait(AGAIN_S + 1, [bad()])
    assert len(record.t.list) == 2


def test_a_warning_that_becomes_a_failure_is_one(record):
    record.wait(0, [bad(status="WARN", detail="warm")])
    record.wait(300, [bad(detail="hot")])
    record.wait(300, [bad(status="WARN", detail="warm")])
    (t,) = record.t.list
    assert (t["status"], t["detail"], t["until"]) == ("FAIL", "hot", None)


def test_the_record_is_kept_and_a_trouble_goes_on_after_a_restart(record):
    record.wait(0, [bad()])
    after = Troubles(JsonFile(record.file.path), record.clock, Clock(0.0))
    record.clock.t += 600
    after.look([bad()])
    assert len(after.list) == 1 and after.list[0]["until"] is None and not after.off


def test_times_without_sdrbox(record):
    record.wait(0)
    record.wait(1000)  # written now
    for clean, away, noted in ((True, 200, 0), (True, 3600, 1), (False, 1000, 0), (False, 7200, 1)):
        if clean:
            record.t.close()
        else:
            record.t._save(record.clock.t)
        after = Troubles(JsonFile(record.file.path), record.clock, Clock(0.0))
        before = len(after.off)
        record.clock.t += away
        after.look(GOOD)
        assert len(after.off) - before == noted, (clean, away)
        record.t = after
    assert [o["until"] - o["since"] for o in record.t.off] == [3600, 7200]


def test_a_computer_that_slept_did_not_run(record):
    record.wait(0)
    record.wait(20_000)  # a health check that is rare: it did run
    assert not record.t.off
    record.wait(20_000, awake=False)
    assert len(record.t.off) == 1


def test_a_clock_that_is_set_back_does_no_harm(record):
    record.wait(0, [bad()])
    record.clock.t -= 5 * DAY
    record.wait(300)
    assert record.t.list[0]["until"] >= record.t.list[0]["since"]
    assert not record.t.off
    got = troubles(record.t.copy(), record.clock.t - DAY, record.clock.t + 1)
    assert got["list"] == []


def test_the_record_stays_small(record):
    record.wait(0)
    for i in range(MOST_TROUBLES + 50):
        record.wait(1, [bad(check=f"c{i}")])
    record.t.close()
    got = read(JsonFile(record.file.path))
    assert len(got["list"]) == MOST_TROUBLES
    assert got["began"] > NOW + 40  # it says from when on it is complete
    record.wait(80 * DAY)
    record.wait(80 * DAY)
    record.t.close()
    assert read(JsonFile(record.file.path))["list"] == []


def test_a_full_disk_does_not_stop_anything(record, monkeypatch, caplog):
    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(record.file, "update", full)
    record.wait(0, [bad()])
    record.t.mark_sent(NOW)
    assert len(record.t.list) == 1 and record.t.sent == NOW
    assert "No space left" in caplog.text


def test_the_file_is_not_written_at_every_check(record, monkeypatch):
    writes = []
    monkeypatch.setattr(record.file, "update", lambda *a: writes.append(a))
    for _ in range(12):
        record.wait(300)
    assert len(writes) == 4


@pytest.mark.parametrize(
    "raw",
    [
        {"record": 5},
        {"record": {"list": [5, {}, {"since": "x"}, {"since": 1.0}], "off": {}, "began": "no"}},
        {"record": {"list": [{"since": 1.0, "times": None, "until": float("inf")}], "off": [{}]}},
    ],
)
def test_a_file_changed_by_hand(raw):
    got = read(SimpleNamespace(load=lambda: raw))
    assert got["off"] == [] and got["began"] is None
    assert troubles(got, 0, NOW)["off_times"] == 0
    assert all(t["until"] is None for t in got["list"])


def test_troubles_of_a_period():
    record = {
        "began": 0,
        "off": [{"since": 50, "until": 150}, {"since": 900, "until": 950}],
        "list": [
            {**bad(), "since": 10, "until": 20, "times": 1},  # before
            {**bad(), "since": 90, "until": 130, "times": 2},
            {**bad(detail="b"), "since": 180, "until": None, "times": 1},
            {**bad("disk", "WARN"), "since": 0, "until": None, "times": 1},
        ],
    }
    got = troubles(record, 100, 200)
    radio, disk = got["list"]
    assert (radio["seconds"], radio["times"], radio["now"], radio["detail"]) == (50, 3, True, "b")
    assert (disk["check"], disk["seconds"]) == ("disk", 100)
    assert (got["off_times"], got["off_seconds"]) == (1, 50)


# -- what was heard -------------------------------------------------------------------


def fill(store):
    """Two weeks: 100 messages from one aircraft in the first, 150 from two in the second."""
    since = NOW - 7 * DAY
    store.add("adsb", adsb("400001", 47.5, 8.0), since - 8 * DAY, "readsb")
    for i in range(100):
        store.add("adsb", adsb("400001", 47.5, 8.0), since - DAY - i, "readsb")
        store.add(
            "sdr2", {"model": "Oregon", "id": 9, "temperature_C": 9}, since - 1 - i, "rtl_433"
        )
    for i in range(150):
        store.add("adsb", adsb(f"40000{1 + i % 2}", 48.0, 8.0), NOW - 3 * DAY - i, "readsb")
    for t, day in ((-3.5, 1), (4, 2), (21, 5)):
        for i in range(2):
            data = {"model": "WH25", "id": 7, "temperature_C": t + i, "battery_ok": 1}
            store.add("ism", data, NOW - day * DAY - 60 * i, "rtl_433")
    while store.index_places("messages"):
        pass


def test_the_report(store):
    fill(store)
    names = {"WH25/7": {"name": "Balcony"}}
    r = build(store, read(JsonFile(None)), NOW - 7 * DAY, NOW, HERE, names)
    by = {s["station"]: s for s in r["stations"]}
    assert (by["adsb"]["n"], by["adsb"]["before"]) == (150, 100)
    assert (by["sdr2"]["n"], by["sdr2"]["before"]) == (0, 100)
    aircraft = r["kinds"][0]
    assert (aircraft["heard"], aircraft["new"]) == (2, 1)
    assert aircraft["names"] == [{"ident": "400002", "label": "F400002"}]
    assert aircraft["farthest"]["km"] == 111
    (sensor,) = r["sensors"]
    assert sensor["readings"] == 6
    assert (sensor["metrics"]["temp"]["min"], sensor["metrics"]["temp"]["max"]) == (
        -3.5,
        22,
    )
    words = text(r)
    assert "adsb: 150 messages, 50% more than before." in words
    assert "sdr2: nothing, 100 before." in words
    assert "Aircraft: 2, 1 of them new, up to 111 km away." in words
    assert "Balcony: temperature -3.5 to 22°C" in words
    assert "Troubles were not written down for the whole time." in words
    # What is sent may be read by strangers: nobody who was heard is named.
    assert "400002" not in words


def test_a_log_that_is_young_compares_nothing(store):
    store.add("adsb", adsb("400001", 47.5, 8.0), NOW - 3600, "readsb")
    r = build(store, read(JsonFile(None)), NOW - DAY, NOW)
    assert r["stations"][0]["before"] is None
    assert r["kinds"][0]["new"] is None
    assert "farthest" not in r["kinds"][0]
    assert "adsb: 1 message." in text(r)


def test_nothing_at_all(store):
    empty = read(JsonFile(None))
    assert "No station stored a message." in text(build(store, empty, NOW - DAY, NOW))
    assert "The message log is off" in text(build(None, empty, NOW - DAY, NOW))


def test_what_a_recording_gave_again_was_not_heard(store):
    run = store.start_run("replay", "adsb", "x.cu8", {})
    store.add("adsb", adsb("400009", 48.0, 8.0), NOW - 60, "readsb", run_id=run)
    while store.index_places("messages"):
        pass
    assert store.counts(NOW - DAY, NOW) == []
    assert store.senders("adsb", NOW - DAY, NOW)["heard"] == 0
    assert store.farthest("adsb", NOW - DAY, NOW, HERE, 700) is None


def test_many_relayed_ones_do_not_hide_the_farthest_heard_by_itself(store):
    for n in range(600):
        far = adsb(f"{n:06x}", 47.9 + n / 10_000, 8.0, type="tisb_icao")
        store.add("adsb", far, NOW - 60, "readsb")
    store.add("adsb", adsb("400001", 47.5, 8.0), NOW - 60, "readsb")
    while store.index_places("messages"):
        pass
    assert store.farthest("adsb", NOW - DAY, NOW, HERE, 700)["ident"] == "400001"


def test_the_farthest_was_heard_by_itself(store):
    store.add("adsb", adsb("400001", 47.5, 8.0), NOW - 60, "readsb")
    store.add("adsb", adsb("400002", 47.9, 8.0, type="tisb_icao"), NOW - 60, "readsb")  # relayed
    store.add("adsb", adsb("400003", 47.8, 8.3), NOW - 60, "readsb")
    store.add("adsb", adsb("400004", 60.0, 8.0), NOW - 60, "readsb")  # an error
    store.add("adsb", adsb("400005", 48.5, 8.0), NOW - 2 * DAY, "readsb")  # before
    while store.index_places("messages"):
        pass
    got = store.farthest("adsb", NOW - DAY, NOW, HERE, 700)
    assert (got["ident"], got["km"]) == ("400003", 92)


def test_places_come_from_far_to_near(store):
    import random

    rnd = random.Random(1)
    for i in range(400):
        spot = (HERE[0] + rnd.uniform(-4, 4), HERE[1] + rnd.uniform(-5, 5))
        store.add("adsb", adsb(f"{i:06x}", *spot), NOW - 60, "readsb")
    while store.index_places("messages"):
        pass
    with store._reading() as db:
        got = [km for _, km in places.from_far(db, "adsb", NOW - DAY, NOW, HERE, 400)]
        every = sorted(
            (
                km
                for lat, lon in db.execute("SELECT lat, lon FROM places")
                if (km := places._km(lat, lon, *HERE)) <= 400
            ),
            reverse=True,
        )
    assert got == every and len(got) > 250


def test_satellite_passes():
    def note(state, days, name="METEOR-M2 4"):
        at = datetime.fromtimestamp(NOW - days * DAY).astimezone().isoformat()
        return {"id": "x", "satellite": name, "time": at, "state": state}

    notes = [note("done", 1), note("empty", 2), note("decoding", 0.1), note("done", 9), {"time": 5}]
    r = build(None, read(JsonFile(None)), NOW - 7 * DAY, NOW, passes=notes)
    assert {k: r["passes"][k] for k in ("done", "empty", "failed", "waiting")} == {
        "done": 1, "empty": 1, "failed": 0, "waiting": 1,
    }  # fmt: skip
    assert "Satellite passes: 1 decoded, 1 with nothing in them, 1 still waiting." in text(r)


def test_troubles_in_words(record):
    record.wait(0)
    record.wait(DAY, [bad(), bad("disk", "WARN")])
    record.wait(3 * 3600, [bad("disk", "WARN")])
    record.wait(4 * 3600, awake=False)
    r = build(None, record.t.copy(), record.clock.t - DAY, record.clock.t)
    words = text(r)
    assert "rtl radio: failed for 3 h, well again." in words
    assert "The box was not running for 4 h." in words
    assert "disk" not in words  # warnings are on the page


@pytest.mark.parametrize(
    ("n", "before", "words"),
    [
        (5, None, ""),
        (0, 0, ""),
        (5, 0, "nothing before"),
        (0, 5, "nothing, 5 before"),
        (105, 100, "as before"),
        (50, 100, "50% fewer than before"),
        (250, 100, "150% more than before"),
        (500, 100, "5 times as many as before"),
    ],
)
def test_comparing(n, before, words):
    assert change(n, before) == words


def test_spans():
    assert [span(s) for s in (5, 600, 7200, 3 * DAY)] == ["1 min", "10 min", "2 h", "3 days"]


# -- sending it -----------------------------------------------------------------------


class Outbox:
    def __init__(self):
        self.sent = []

    def again(self):
        pass

    def send(self, title, text, priority):
        self.sent.append((title, text, priority))


@pytest.fixture
def sender(record):
    made = []

    def make(since, until):
        made.append((since, until))
        return build(None, record.t.copy(), since, until)

    s = Sender(parse({"at": "mon 07:30"}), record.t, make, Outbox(), record.clock)
    return SimpleNamespace(turn=s.turn, box=s.outbox, made=made, clock=record.clock, s=s)


def test_it_is_sent_once_at_its_time(sender):
    sender.clock.t = NOW - 60
    assert not sender.turn()  # a new plan does not send what lies behind
    sender.clock.t = NOW + 30
    assert sender.turn()
    assert not sender.turn()
    assert sender.made == [(NOW - 7 * DAY, NOW)]
    ((title, words, priority),) = sender.box.sent
    assert title.endswith(": the last week") and priority == "default" and "Mon 21 Dec" in words


def test_a_restart_does_not_send_it_again(sender, record):
    sender.clock.t = NOW - 60
    sender.turn()
    sender.clock.t = NOW + 30
    sender.turn()
    again = Troubles(JsonFile(record.file.path), record.clock, record.steady)
    assert again.sent == NOW


def test_a_box_that_was_off_sends_it_later_the_same_day_only(sender):
    sender.clock.t = NOW - 60
    sender.turn()
    sender.clock.t = NOW + 5 * 3600
    assert sender.turn()
    sender.clock.t = NOW + 7 * DAY + 13 * 3600
    assert not sender.turn()
    assert len(sender.box.sent) == 1


def test_a_clock_that_was_ahead_does_not_silence_it(sender):
    sender.clock.t = NOW + 365 * DAY
    sender.turn()
    sender.clock.t = NOW - 60
    sender.turn()
    sender.clock.t = NOW
    assert sender.turn()


def test_a_report_that_fails_is_not_tried_for_ever(sender):
    sender.clock.t = NOW - 60
    sender.turn()

    def fails(*_):
        raise OSError("disk")

    sender.s.make = fails
    sender.clock.t = NOW
    with pytest.raises(OSError):
        sender.turn()
    assert not sender.turn()


# -- the page and the command ---------------------------------------------------------


def manager(store, tmp_path, demo=False):
    listeners = {}
    m = SimpleNamespace(
        message_store=store,
        health_checks=[],
        listeners=listeners,
        settings=SimpleNamespace(demo=demo, location=HERE, data_dir=tmp_path),
    )
    m.subscribe = lambda event, fn: listeners.setdefault(event, []).append(fn)
    return m


def extension(m, tmp_path, sections=None, **args):
    conf = SimpleNamespace(sections=sections or {})
    args = {"report_state": tmp_path / "report.json", "sensor_names": tmp_path / "s.json", **args}
    ext = make_extension(SimpleNamespace(**args), conf, m)
    ext.attach(m)
    app = FastAPI()
    ext.routes(app)
    return ext, TestClient(app)


def test_the_page(store, tmp_path):
    m = manager(store, tmp_path)
    store.add("adsb", adsb("400001", 47.5, 8.0), time.time() - 60, "readsb")
    sections = {"report": {"at": "mon 07:30"}, "alerts": {"ntfy": "https://example.org/x"}}
    ext, client = extension(m, tmp_path, sections)
    m.listeners["health"][0]([bad()])
    got = client.get("/api/report?days=7").json()
    assert got["sends"] == {"at": "mon 07:30", "days": 7, "to": ["ntfy"]}
    assert got["report"]["stations"][0]["station"] == "adsb"
    assert got["report"]["troubles"]["list"][0]["now"] is True
    assert client.get("/api/report?days=8").status_code == 400
    ext.stop()
    assert read(JsonFile(tmp_path / "report.json"))["clean"] is True


def test_a_long_report_is_asked_for_again(store, tmp_path, monkeypatch):
    monkeypatch.setattr(report, "WAIT_S", 0.01)
    monkeypatch.setattr(report, "build", lambda *a, **k: time.sleep(0.3) or {})
    _, client = extension(manager(store, tmp_path), tmp_path)
    assert client.get("/api/report").json() == {"days": 1, "pending": True}


def test_simulated_radios_write_nothing_into_the_record_of_the_box(store, tmp_path, monkeypatch):
    from sdrbox import userdata

    monkeypatch.setattr(userdata, "STATE", tmp_path)
    m = manager(store, tmp_path, demo=True)
    sections = {"report": {"at": "mon 07:30"}, "alerts": {"ntfy": "https://example.org/x"}}
    ext, client = extension(m, tmp_path, sections, report_state=None)
    m.listeners["health"][0]([bad()])
    assert client.get("/api/report").json()["sends"] is None
    ext.stop()
    assert not (tmp_path / "report.json").exists()


def command(tmp_path, out, **more):
    conf = tmp_path / "stations.yaml"
    if not conf.exists():
        conf.write_text("devices: {}\nstations: {}\nlocation: {lat: 47, lon: 8}\n")
    args = {"config": str(conf), "db": str(tmp_path / "messages.db"), "days": 7, "json": False}
    return cmd_report(SimpleNamespace(**{**args, "send": False, **more}), out)


def test_the_command(store, tmp_path, capsys, monkeypatch):
    import io

    from sdrbox import userdata

    monkeypatch.setattr(userdata, "STATE", tmp_path)
    store.add("adsb", adsb("400001", 47.5, 8.0), time.time() - 60, "readsb")
    out = io.StringIO()
    assert command(tmp_path, out) == 0
    assert "adsb: 1 message." in out.getvalue()
    out = io.StringIO()
    assert command(tmp_path, out, json=True) == 0
    assert json.loads(out.getvalue())["place"] is True
    out = io.StringIO()
    assert command(tmp_path, out, days=0) == 2
    assert command(tmp_path, out, send=True) == 2
    assert "--send needs a target" in out.getvalue()


def test_the_command_sends(store, tmp_path, monkeypatch):
    import io

    from sdrbox import alerts, userdata

    monkeypatch.setattr(userdata, "STATE", tmp_path)
    (tmp_path / "stations.yaml").write_text(
        "devices: {}\nstations: {}\nalerts: {ntfy: 'https://example.org/x'}\n"
    )
    sent = []
    monkeypatch.setattr(alerts, "send", lambda s, *a: sent.append(a) or {"ntfy": "ok"})
    out = io.StringIO()
    assert command(tmp_path, out, send=True) == 0
    assert out.getvalue().endswith("ntfy: ok\n")
    assert sent[0][0].endswith(": the last week") and sent[0][2] == "default"


def test_the_panel_says_the_same_words():
    script = (Path(report.__file__).parent / "static" / "report.js").read_text(encoding="utf-8")
    for words in ("nothing before", "as before", "times as many", "fewer"):
        assert words in script

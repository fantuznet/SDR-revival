"""Networks over days: what is kept per hour, and what is told about it."""

import json
import sqlite3
import time

import pytest
from helpers import wait_for
from sdrbox.nethistory import History, Keeper, answer, boxes, rows_of
from sdrbox.store import Store

from sdrbox import netdemo, nethistory, networks

MAIN, NEXT, FAR = 420_112_500, 424_012_500, 426_737_500
NET = "901-9999"
NOW = 1_800_001_800.0  # the middle of an hour, nowhere near a change of the clocks
HOUR = int(NOW // 3600)
WIDE = ("tetra", 418_000_000, 430_000_000, 3600.0)


def channel(hz, site=None, role="control", listened=3600.0, busy=0.0, net=NET, level=20.0):
    return ("tetra", hz, net, str(site or hz) if net else "", role, level, listened, busy, 0)


@pytest.fixture
def history(tmp_path):
    h = History(tmp_path / "networks.db")
    yield h
    h.close()


def one(history, days=2, now=NOW):
    found = answer(history, days, now)
    return found, {s["frequency_hz"]: s for n in found["networks"] for s in n["sites"]}


def test_load_is_the_busy_share_of_the_time_listened(history):
    for ago in range(10, 0, -1):
        busy = 1800.0 if ago == 3 else 360.0
        rows = [channel(MAIN, busy=busy), channel(FAR, MAIN, "traffic", 700.0, 70.0)]
        history.add(HOUR - ago, rows, [WIDE])
    found, sites = one(history)
    assert found["step_h"] == 1 and len(found["starts"]) == 48 == len(sites[MAIN]["load"])
    assert found["until"] == HOUR * 3600 and found["since"] == (HOUR - 10) * 3600
    assert found["starts"][-1] == (HOUR - 1) * 3600
    # Two channels of one site, 10 % each, and the busy hour with 50 % on one of them.
    load = sites[MAIN]["load"]
    assert load[:38] == [None] * 38 and load[-1] == 0.1 and load[-3] == 0.3
    assert sites[MAIN]["heard"][-10:] == [1.0] * 10 and sites[MAIN]["heard"][:38] == [None] * 38
    assert sites[MAIN]["channels"] == 2 and sites[MAIN]["slots"] == 8
    assert sites[MAIN]["mean_load"] == pytest.approx(0.12)
    assert sites[MAIN]["first"] == (HOUR - 10) * 3600 and sites[MAIN]["last"] == HOUR * 3600
    (net,) = found["networks"]
    busiest = max(range(24), key=lambda h: net["by_hour"][h] or 0)
    assert busiest == time.localtime((HOUR - 3) * 3600).tm_hour


def test_silent_is_not_the_same_as_nobody_listened(history):
    for ago in range(8, 0, -1):
        rows = [channel(MAIN)] if ago in (8, 7) else []
        slices = [] if ago in (4, 3) else [WIDE] if ago > 1 else [("dmr", *WIDE[1:])]
        history.add(HOUR - ago, rows, slices)
    _, sites = one(history)
    assert sites[MAIN]["heard"][-8:] == [1.0, 1.0, 0.0, 0.0, None, None, 0.0, None]
    assert sites[MAIN]["load"][-8:] == [0.0, 0.0, 0.0, 0.0, None, None, 0.0, None]


def test_a_new_site_and_one_that_went_silent(history):
    for ago in range(72, 0, -1):
        rows = [channel(MAIN)]
        if ago > 30:
            rows.append(channel(FAR))
        if ago <= 5:
            rows.append(channel(NEXT))
        history.add(HOUR - ago, rows, [WIDE])
    _, sites = one(history, days=7)
    assert {hz: s["state"] for hz, s in sites.items()} == {
        MAIN: "heard", FAR: "silent", NEXT: "new",
    }  # fmt: skip
    # The same site is not new when no radio had listened there before.
    history.add(HOUR - 1, [channel(431_000_000)], [("tetra", 430_500_000, 431_500_000, 60.0)])
    assert one(history, days=7)[1][431_000_000]["state"] == "heard"
    # Its first day stays known when the question is about fewer days.
    _, short = one(history, days=1)
    assert short[MAIN]["first"] == (HOUR - 72) * 3600 and short[MAIN]["state"] == "heard"


def test_a_channel_is_one_however_exactly_it_was_measured(history):
    for ago, off in ((4, 0), (3, 900), (2, -700), (1, 300)):
        history.add(HOUR - ago, [channel(MAIN + off, MAIN)], [WIDE])
    found, sites = one(history)
    assert len(sites) == 1 and next(iter(sites.values()))["heard"][-4:] == [1.0] * 4
    # One without a network is a row of its own, under its frequency.
    history.add(HOUR - 1, [channel(MAIN, MAIN), channel(FAR, net="", role="traffic")], [WIDE])
    found, _ = one(history)
    assert [(n["id"], len(n["sites"])) for n in found["networks"]] == [(NET, 1), ("", 1)]
    assert found["networks"][1]["sites"][0]["id"] is None


def test_boxes_are_hours_days_and_weeks_of_the_local_clock(monkeypatch):
    if not hasattr(time, "tzset"):
        pytest.skip("the zone of the process cannot be changed here")
    monkeypatch.setenv("TZ", "Europe/Zurich")
    time.tzset()
    try:
        # 28 March 2027: this day has 23 hours in Switzerland.
        spring = 1_806_102_000 // 3600  # 27 March, midnight
        assert time.localtime(spring * 3600)[:4] == (2027, 3, 27, 0)
        starts, where = boxes(spring, spring + 24 + 23 + 24, 24)
        assert [time.localtime(s)[2:4] for s in starts] == [(27, 0), (28, 0), (29, 0)]
        assert [list(where.values()).count(k) for k in range(3)] == [24, 23, 24]
        starts, _ = boxes(spring, spring + 24 * 15, 24 * 7)
        assert {time.localtime(s).tm_wday for s in starts[1:]} == {0}  # on a Monday
        starts, _ = boxes(spring + 1, spring + 9, 3)
        assert [time.localtime(s).tm_hour for s in starts] == [1, 3, 6]
    finally:
        monkeypatch.undo()
        time.tzset()
    assert [nethistory.step_hours(d) for d in (1, 2, 7, 8, 30, 31, 90, 400)] == [
        1, 1, 3, 3, 24, 24, 24, 168,
    ]  # fmt: skip


def test_an_answer_has_a_size_limit(history, monkeypatch):
    monkeypatch.setattr(nethistory, "MAX_CHANNELS", 2)
    for ago in (3, 2, 1):
        rows = [channel(MAIN), *([channel(NEXT)] if ago > 1 else []), channel(FAR + 50_000 * ago)]
        history.add(HOUR - ago, rows, [WIDE])
    found, sites = one(history)
    assert found["capped"] and set(sites) == {MAIN, NEXT}  # heard in the most hours


def test_the_oldest_hours_go(history):
    old = HOUR - (nethistory.MAX_DAYS + 2) * 24
    for hour in (old, HOUR - 3, HOUR - 2, HOUR - 1):
        history.add(hour, [channel(MAIN), channel(NEXT)], [WIDE])
    history.prune(NOW)
    assert history.first_hour() == HOUR - 3 and len(list(history.channels(0))) == 6
    history.prune(NOW, rows=4)
    assert [r[0] for r in history.channels(0)] == [HOUR - 2, HOUR - 1] * 2
    history.prune(NOW, rows=4)
    assert history.last_hour() == HOUR - 1 and len(history.slices(0)) == 2


def test_an_hour_is_written_whole_or_not_at_all(history):
    with pytest.raises(sqlite3.Error):
        history.add(HOUR, [channel(MAIN), ("tetra", None)], [WIDE])
    assert history.last_hour() is None and list(history.channels(0)) == []
    history.add(HOUR, [channel(MAIN)], [WIDE])
    history.add(HOUR, [channel(MAIN)], [WIDE])  # read again after a crash: the same rows
    assert len(list(history.channels(0))) == 1


def cell(hz, **more):
    """A main carrier as `sdrdsp netwatch` reports it."""
    row = {**netdemo.CARRIERS[0], "frequency_hz": hz, "level_db": 17.0, "neighbours": [],
           "granted": [], **more}  # fmt: skip
    return {**row, "looks": {"blocks": 1, "traffic_share": row["traffic_share"]}}


def _store(path, hours, now=NOW):
    """What a radio stored: hour -> channels heard there, over ten blocks."""
    store = Store(path)
    for ago, heard in hours.items():
        for k in range(10):
            t = (int(now // 3600) - ago) * 3600 + 100 + 2.5 * k
            carriers = [cell(hz, traffic_share=0.25) for hz in heard]
            line = {"event": "invent", "name": "tetra", "t": t, "freq": 422e6, "rate": 10e6,
                    "seconds": 2.5, "result": {"carriers": carriers}}  # fmt: skip
            store.add("netwatch@one", line, t)
    return store


def _keeper(store, path, clock):
    from sdrbox import dmr_heard, tetra

    readers = {"tetra": tetra.new_reader(), "dmr": dmr_heard.Heard()}

    def hour(h):
        raw = {name: r.hour(store, h) for name, r in readers.items()}
        return networks.build(raw["tetra"], raw["dmr"], lambda st: st.rpartition("@")[2])

    return Keeper(lambda: path, hour, clock)


def test_each_finished_hour_is_added_once(tmp_path):
    store = _store(tmp_path / "messages.db", {0: [MAIN], 1: [MAIN, NEXT], 2: [MAIN], 30: [MAIN]})
    now, path = [NOW], nethistory.path_beside(tmp_path / "messages.db")
    assert path == tmp_path / "networks.db"
    keeper = _keeper(store, path, lambda: now[0])
    assert keeper.catch_up() == nethistory.BACK_HOURS  # a week back, with what is stored
    assert keeper.catch_up() == 0
    rows = list(keeper.history().channels(0))
    assert [(r[0] - HOUR, r[2]) for r in rows] == [(-30, MAIN), (-2, MAIN), (-1, MAIN), (-1, NEXT)]
    _, system, _, network, site, role, level, listened, busy = rows[0]
    assert (system, network, site, role) == ("tetra", NET, str(MAIN), "control")
    assert (level, listened, busy) == (17.0, 25.0, 6.25)
    first = keeper.answer(2)
    assert first is keeper.answer(2)  # made once
    # The hour ends, and the results of its last minute are in the store a moment later.
    now[0] = (HOUR + 1) * 3600 + 5
    assert keeper.catch_up() == 0
    now[0] += 60
    assert keeper.catch_up() == 1 and keeper.history().last_hour() == HOUR
    again = keeper.answer(2)
    assert again is not first and again["until"] == first["until"] + 3600
    keeper.stop()
    # The box starts again after a day: only what is missing is read.
    now[0] += 24 * 3600
    keeper = _keeper(store, path, lambda: now[0])
    assert keeper.catch_up() == 24
    keeper.stop()
    store.close()


def test_a_clock_that_runs_ahead_deletes_nothing(tmp_path):
    store = _store(tmp_path / "messages.db", {ago: [MAIN] for ago in range(30)})
    now, steady = [NOW], [0.0]
    keeper = _keeper(store, tmp_path / "networks.db", lambda: now[0])
    keeper.ahead.steady = lambda: steady[0]
    keeper.catch_up()
    history = keeper.history()
    kept = len(list(history.channels(0)))
    assert kept == 29 and history.seen() == NOW
    now[0] = NOW + 5 * 365 * 86400
    keeper.catch_up()
    assert keeper.ahead.by > 0 and len(list(history.channels(0))) == kept
    assert history.last_hour() > HOUR + 40_000 and history.seen() == NOW
    # Set right two hours later: the history goes on, and knows nothing of the future.
    now[0] = NOW + 7200
    assert keeper.catch_up() == 2 and keeper.ahead.by == 0
    found, sites = one(history, now=now[0])
    assert found["until"] == (HOUR + 2) * 3600 and sites[MAIN]["last"] == (HOUR + 1) * 3600
    # A box that really was off so long begins to delete after a day.
    now[0] = NOW + 5 * 365 * 86400 + 90_000
    keeper.catch_up()
    assert len(list(history.channels(0))) > 0
    now[0], steady[0] = now[0] + 86_400, 86_400.0
    keeper.catch_up()
    assert list(history.channels(0)) == []
    keeper.stop()
    store.close()


def test_the_job_keeps_going_when_the_disk_is_full(tmp_path, monkeypatch):
    calls = []

    def hour(h):
        calls.append(h)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database or disk is full")
        return networks.build(None, None, str)

    keeper = Keeper(lambda: tmp_path / "networks.db", hour, lambda: NOW)
    waits = iter([0.0, 0.0])
    monkeypatch.setattr(nethistory, "TICK_S", 0.01)
    wait = keeper._stop.wait
    monkeypatch.setattr(keeper._stop, "wait", lambda s: wait(next(waits, min(s, 0.01))))
    keeper.start()
    assert wait_for(lambda: len(calls) > nethistory.BACK_HOURS)
    assert calls[0] == calls[1] and wait_for(lambda: keeper.note is None)
    keeper.stop()
    assert Keeper(lambda: None, hour).answer(7) is None  # no store, no history


def test_rows_leave_out_what_was_not_heard():
    row = cell(MAIN, neighbours=netdemo.CARRIERS[0]["neighbours"])
    from sdrbox import tetra

    reader = tetra.new_reader()
    rows = {}
    for sighting in reader._sightings({"carriers": [row]}, 5.0, "one"):
        reader._add(rows, sighting)
    seen = [{"station": "one", "freq": 422e6, "low_hz": 417e6, "high_hz": 427e6, "time": 5.0,
             "scans": 4, "seconds": 10.0}] * 2  # fmt: skip
    view, looks = networks.build({"rows": list(rows.values()), "seen": seen}, None, str)
    assert {c["state"] for c in view["networks"][0]["channels"]} > {"heard", "covered"}
    channels, slices = rows_of(view, looks)
    assert [c[1] for c in channels] == [MAIN]
    ((system, low, high, listened),) = slices  # the edges of a slice do not count
    assert system == "tetra" and listened == 20.0 and 417e6 < low < MAIN < high < 427e6


def test_a_year_is_answered_quickly(tmp_path):
    h = History(":memory:")
    hours = range(HOUR - 24 * 365, HOUR)
    with h._write() as db:
        db.executemany("INSERT INTO hours VALUES (?)", [(x,) for x in hours])
        db.executemany(
            "INSERT INTO channels VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(x, *channel(MAIN + 25_000 * k, MAIN + 25_000 * (k % 10)))
             for x in hours for k in range(40) if k % 4 or x % 2],
        )  # fmt: skip
        db.executemany("INSERT INTO slices VALUES (?, ?, ?, ?, ?)", [(x, *WIDE) for x in hours])
    began = time.monotonic()
    found = answer(h, 365, NOW)
    took = time.monotonic() - began
    assert len(found["networks"][0]["sites"]) == 10 and len(found["starts"]) in (53, 54)
    assert len(json.dumps(found)) < 40_000 and not found["capped"]
    assert took < 15, took  # measured: about 2 s
    h.close()


def test_the_demo_has_a_past():
    h = History(":memory:")
    netdemo.fill_history(h, NOW)
    found, sites = one(h, days=30)
    assert {s["state"] for s in sites.values()} == {"heard", "new", "silent"}
    assert found["step_h"] == 24
    assert sites[MAIN]["load"].count(None) == 1  # nobody listened that day
    assert max(sites[MAIN]["load"], key=lambda x: x or 0) > 0.1
    h.close()

import contextlib
import dataclasses
import io
import json
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from helpers import wait_for
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.manager import Manager
from sdrbox.store import (
    DIREWOLF_LEVEL_TTL_S,
    AircraftPoller,
    DirewolfLines,
    Store,
    StoreExtension,
    classify,
    line_parser,
    make_extension,
    parse_direwolf,
    parse_multimon,
    parse_time,
)
from sdrbox.supervisor import Supervisor
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import places
from sdrbox import store as store_mod

ADSB = {"hex": "4B1805", "flight": "SWR123  ", "alt_baro": 37000}
ISM = {"model": "Acurite-Tower", "id": 1234, "temperature_C": 4.5}
APRS = {"src": "HB9XYZ-9", "dst": "APRS", "info": "!4700.00N/00800.00E>"}
PAGER = {"protocol": "POCSAG1200", "address": 1234567, "message": "FIRE ALARM"}
AIS = {"class": "AIS", "mmsi": 269057000, "shipname": "MS ZUERICH"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "m.db")
    yield s
    s.close()


def test_classify_by_fields_and_decoder():
    assert classify(ADSB) == ("adsb", "4b1805", "SWR123")
    assert classify(ISM) == ("ism", "1234", "Acurite-Tower")
    assert classify(APRS) == ("aprs", "HB9XYZ-9", "!4700.00N/00800.00E>")
    assert classify(PAGER) == ("pager", "1234567", "FIRE ALARM")
    assert classify(AIS) == ("ais", "269057000", "MS ZUERICH")
    assert classify({"note": "x"}) == ("other", None, None)
    assert classify({"model": "X", "channel": 2}) == ("ism", "2", "X")
    # the station's decoder wins over guessing
    assert classify({"icao": "abc"}, "dump1090")[0] == "adsb"
    assert classify({"foo": 1}, "rtl_433") == ("ism", None, None)


def test_add_search_filters(store):
    t0 = 1_800_000_000.0
    store.add("adsb", ADSB, t0, "readsb")
    store.add("ism", ISM, t0 + 10, "rtl_433")
    store.add("aprs", APRS, t0 + 20)
    store.add("pagers", PAGER, t0 + 30)
    store.add("ais", AIS, t0 + 40)
    res = store.search()
    assert res["total"] == 5 and res["items"][0]["kind"] == "ais"  # newest first
    assert res["items"][0]["iso"].endswith("Z")
    assert store.search(q="swr123")["items"][0]["ident"] == "4b1805"
    assert store.search(q="HB9XYZ")["items"][0]["station"] == "aprs"
    assert store.search(q="fire alarm")["total"] == 1
    assert store.search(q="fire nothing")["total"] == 0
    assert store.search(q="zuer")["total"] == 1  # prefix match
    assert store.search(kind="ism")["items"][0]["data"]["temperature_C"] == 4.5
    assert store.search(kind="ism,adsb")["total"] == 2
    assert store.search(station="pagers")["total"] == 1
    assert store.search(since=t0 + 15, until=t0 + 35)["total"] == 2
    page = store.search(limit=2, offset=2)
    assert page["total"] == 5 and [m["kind"] for m in page["items"]] == ["aprs", "ism"]


def test_scan_reads_on_in_short_steps_and_skips_replays(store):
    assert store.scan(0, 10, ["adsb"]) == ([], 0, 0)
    t0 = 1_800_000_000.0
    for i in range(5):
        store.add("adsb", ADSB, t0 + i, "readsb")
        store.add("ism", ISM, t0 + i, "rtl_433")
    old = store.start_run("replay", "adsb", "roof.sigmf", {})
    live = store.start_run("live", "adsb", "rtl", {})
    store.add("adsb", ADSB, t0 + 50, "readsb", run_id=old)
    store.add("adsb", ADSB, t0 + 60, "readsb", run_id=live)
    # At most `span` ids per call, also when none of them match.
    rows, cursor, newest = store.scan(0, 4, ["adsb"])
    assert [r[0] for r in rows] == [1, 3] and (cursor, newest) == (4, 12)
    assert rows[0][1:5] == (t0, "adsb", "adsb", "4b1805")
    assert store.scan(1, 1, ["adsb"]) == ([], 2, 12)
    rows, cursor, newest = store.scan(cursor, 1000, ["adsb", "ism"])
    assert cursor == newest == 12 and rows[-1][1] == t0 + 60
    assert t0 + 50 not in [r[1] for r in rows]
    assert store.scan(12, 1000, ["adsb"]) == ([], 12, 12)


def test_materialized_query_and_panel_row_limits_are_absolute(store, monkeypatch):
    run_id = store.start_run("replay", "ism", "capture", {})
    for i in range(4):
        store.add("ism", {**ISM, "id": i}, 100 + i, "rtl_433", run_id=run_id)
    monkeypatch.setattr(store_mod, "MAX_MATERIALIZED", 2)
    monkeypatch.setattr(store_mod, "MAX_PANEL_ROWS", 2)
    assert len(store.search(limit=999)["items"]) == 2
    assert len(store.run_messages(run_id, 999)) == 2
    assert len(store.rows("ism", 0, 999)) == 2


def test_like_fallback_matches_fts(tmp_path):
    s = Store(tmp_path / "like.db", fts=False)
    assert s.fts is False
    s.add("aprs", APRS)
    s.add("pagers", {**PAGER, "message": "100% done_now"})
    assert s.search(q="hb9xyz")["total"] == 1
    assert s.search(q="100%")["total"] == 1
    assert s.search(q="done_now")["total"] == 1
    assert s.search(q="d_ne")["total"] == 0  # _ is literal, not a wildcard
    s.close()


def test_wal_and_stats(store, tmp_path):
    assert store.fts is True
    mode = store._db.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    store.add("adsb", ADSB, 100.0, "readsb")
    store.add("adsb", {**ADSB, "hex": "abcdef"}, 200.0, "readsb")
    store.add("ism", ISM, 150.0)
    st = store.stats()
    assert st["total"] == 3 and st["first"] == 100.0
    assert st["kinds"]["adsb"] == {"count": 2, "last": 200.0, "distinct": 2}
    assert st["stations"]["ism"]["count"] == 1
    assert store.count() == 3


def test_purge_removes_from_index(store):
    store.add("ism", ISM, 100.0)
    store.add("ism", {**ISM, "id": 99}, 1000.0)
    assert store.purge(500.0) == 1
    assert store.search(q="acurite")["total"] == 1
    assert store._db.execute("SELECT count(*) FROM messages_fts").fetchone()[0] == 1


def test_concurrent_inserts_and_reads(store):
    errors = []

    def writer(n):
        try:
            for i in range(200):
                store.add(f"st{n}", {"model": "T", "id": i}, None, "rtl_433")
        except Exception as exc:  # pragma: no cover - would fail the test
            errors.append(exc)

    def reader():
        try:
            for _ in range(50):
                store.search(q="T", limit=5)
                store.stats()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(8)]
    threads += [threading.Thread(target=reader) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert store.count() == 1600
    assert store.stats()["stations"]["st3"]["count"] == 200


def in_thread(work, seconds=10.0):
    """The result of work(), or a failure when it is still waiting after `seconds`."""
    done = []
    thread = threading.Thread(target=lambda: done.append(work()), daemon=True)
    thread.start()
    thread.join(seconds)
    assert done, "still waiting"
    return done[0]


def test_reads_do_not_wait_for_a_write(store):
    store.add("ism", ISM, 100.0)
    with store._lock:  # a decoder is storing
        assert in_thread(lambda: store.search(q="acurite"))["total"] == 1
        assert in_thread(lambda: store.rows("ism", 0.0))[0][2] == "1234"
        assert in_thread(lambda: store.stats())["total"] == 1


def test_a_slow_read_holds_up_neither_writes_nor_other_reads(store):
    store.add("ism", ISM, 100.0)
    with store._reading() as db:
        rows = db.execute("SELECT id FROM messages")  # a search in the middle of its work
        in_thread(lambda: store.add("ism", ISM, 200.0))
        assert in_thread(store.count) == 2
        assert in_thread(lambda: store.search(q="acurite"))["total"] == 2
        assert len(rows.fetchall()) == 1  # and it still sees what was there when it began


def test_more_readers_than_connections_take_turns(store):
    store.add("ism", ISM, 100.0)
    totals = []
    late = threading.Thread(target=lambda: totals.append(store.search(q="acurite")["total"]))
    with contextlib.ExitStack() as busy:
        for _ in range(store_mod.READERS):
            busy.enter_context(store._reading())
        late.start()
        late.join(0.2)
        assert totals == []  # waits for one of them
    late.join(10)
    assert totals == [1]


def test_count_is_kept_without_counting_again(store, tmp_path):
    statements = []
    store._db.set_trace_callback(statements.append)
    assert store.count() == 0
    store.add_many([("ism", ISM, float(t), None) for t in range(10)])
    with pytest.raises(TypeError):
        store.add_many([("a", ISM, 1.0, None), (None, {}, 1, None)])
    assert store.count() == 10
    assert store.purge(4.0) == 4
    assert store.count() == 6
    assert sum("count(*)" in s for s in statements) == 1
    # `sdrbox replay` stores from its own process: counted again, then kept again.
    other = Store(tmp_path / "m.db")
    other.add("ism", ISM, 50.0)
    other.close()
    assert store.count() == store.count() == 7
    assert sum("count(*)" in s for s in statements) == 2


def test_reading_a_closed_store_is_an_error(store):
    store.add("ism", ISM, 100.0)
    assert store.search()["total"] == 1
    with store._reading() as db:
        store.close()
        assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):  # the last reader closed its own
        db.execute("SELECT 1")
    with pytest.raises(sqlite3.ProgrammingError):
        store.search()


def test_store_without_wal_reads_on_the_writing_connection(tmp_path, monkeypatch):
    # Some network shares have no shared memory: a second connection would block writes.
    monkeypatch.setattr(Store, "_use_wal", lambda *_: False)
    store = Store(tmp_path / "plain.db")
    store.add("ism", ISM, 100.0)
    with store._reading() as db:
        assert db is store._db
    assert store.search(q="acurite")["total"] == store.count() == 1
    store.close()


@pytest.mark.parametrize("newest", [1, 40, 100_000])
def test_search_is_exact_however_far_back_the_matches_are(store, monkeypatch, newest):
    # The newest matches are looked for among the newest rows first. Times are
    # not in the order of storing: replays and late aircraft come in between.
    monkeypatch.setattr(store_mod, "NEWEST_ROWS", newest)
    rng = random.Random(7)
    rows = []
    for n in range(400):
        word = rng.choice(["alpha", "bravo", "charlie"] if n < 350 else ["alpha", "bravo"])
        station = rng.choice(["one", "two"])
        rows.append((station, {"model": word, "id": n}, float(rng.randrange(150)), "rtl_433"))
    store.add_many(rows)
    ids = store.add_many([("one", {"mmsi": 1, "shipname": "alpha"}, 75.0, None)])

    def expected(word, station=None, since=0.0, kind=None):
        hits = [
            (ts, n + 1)
            for n, (st, data, ts, _) in enumerate(rows)
            if data["model"] == word and st == (station or st) and ts >= since and kind != "ais"
        ]
        if word == "alpha" and station != "two" and since <= 75 and kind != "ism":
            hits.append((75.0, ids[0]))
        return [i for _, i in sorted(hits, reverse=True)]

    for filters in (
        {},
        {"station": "two"},
        {"since": 100.0},
        {"kind": "ais"},
        {"kind": "ism", "station": "one", "since": 20.0},
    ):
        for word in ("alpha", "charlie", "nothing"):
            want = expected(word, **filters)
            for limit, offset in ((10, 0), (10, 25), (1000, 0), (0, 0)):
                got = store.search(q=word, limit=limit, offset=offset, **filters)
                assert got["total"] == len(want), (filters, word)
                assert [m["id"] for m in got["items"]] == want[offset : offset + limit]


def test_failed_batch_rolls_back(store):
    with pytest.raises(TypeError):
        store.add_many([("a", ISM, 1.0, None), ("b", ISM, "not-a-time", None), (None, {}, 1, None)])
    assert store.count() == 0


def test_parse_direwolf():
    m = parse_direwolf("[0.3] HB9XYZ-9>APDR16,WIDE1-1,WIDE2-1:!4700.50N/00800.00W>hello")
    assert m["src"] == "HB9XYZ-9" and m["dst"] == "APDR16"
    assert m["path"] == ["WIDE1-1", "WIDE2-1"]
    assert m["lat"] == pytest.approx(47.00833, abs=1e-4) and m["lon"] == -8.0
    m = parse_direwolf("n0call>APRS:>status text")
    assert m["src"] == "N0CALL" and "lat" not in m
    assert m["info"] == ">status text"
    assert parse_direwolf("Dire Wolf version 1.7") is None


def test_parse_direwolf_keeps_the_position_of_every_format():
    """Mic-E (most handheld radios and trackers) and compressed positions are
    stored with lat/lon too, not only plain ones."""
    mic = parse_direwolf("[0.3] HB9M-9>TVUWP0,WIDE1-1:`}7\x1c \x1d3>/")
    assert mic["lat"] == pytest.approx(46.95, abs=1e-4)
    assert mic["lon"] == pytest.approx(7.45, abs=1e-4)
    # Dire Wolf prints control characters as text: here at 9 degrees east, not 132.
    east = parse_direwolf("[0.3] HB9XAA>T5PPV0,WIDE1-1:`<0x7f>\\+l;D>/<0x0a>")
    assert (east["lat"], east["lon"]) == (45.01, 9.06917)
    comp = parse_direwolf("HB9B-11>APRS:=/5L!!<*e7O  !")
    assert "lat" in comp and "lon" in comp


def test_parse_multimon():
    m = parse_multimon("POCSAG1200: Address: 1234567  Function: 0  Alpha:   FIRE ALARM<NUL>")
    assert m == {
        "protocol": "POCSAG1200",
        "address": 1234567,
        "function": 0,
        "type": "alpha",
        "message": "FIRE ALARM",  # multimon-ng's padding and trailing fill dropped
    }
    assert parse_multimon("POCSAG512: Address:   12  Function: 3")["address"] == 12
    m = parse_multimon("FLEX|2026-12-10 10:00:00|1600/2/K/A|07.120|001234567|ALN|Test|msg")
    assert m["protocol"] == "FLEX1600" and m["address"] == 1234567 and m["message"] == "Test|msg"
    assert parse_multimon("multimon-ng 1.3.0") is None
    assert parse_multimon("FLEX|short") is None


@pytest.mark.parametrize(
    ("line", "want"),
    [
        # POCSAG: lost address, --timestamp and --label prefixes, -v3 certainty
        (
            "POCSAG1200: Address:       -  Function: -  Alpha:   ...rest of it",
            {"address": None, "function": None, "message": "...rest of it"},
        ),
        (
            "2026-12-18 21:10:04: POCSAG2400: Address: 2000000  Function: 1  Numeric: 0123 456",
            {"protocol": "POCSAG2400", "type": "numeric", "message": "0123 456"},
        ),
        (
            "rx1: POCSAG1200: Address:   88  Function: 3  Certainty:    12  Alpha:     two spaces",
            {"address": 88, "message": "  two spaces"},
        ),
        (
            "POCSAG512: Address:   99  Function: 3  Skyper:  ABC",
            {"type": "skyper", "message": "ABC"},
        ),
        # FLEX: with and without time, numeric and tone, old "FLEX:" lines, groups
        (
            "FLEX|1600/2/K/A|07.120|001234567|ALN|no time",
            {"protocol": "FLEX1600", "phase": "A", "message": "no time"},
        ),
        (
            "FLEX|1600/2/A|07.120|[001234567]|NUM 0123 456",
            {"address": 1234567, "type": "numeric", "message": "0123 456"},
        ),
        ("FLEX|3200/4/C|01.002|[000123456]|TON ", {"protocol": "FLEX3200", "type": "tone"}),
        (
            "FLEX: 2026-12-10 10:00:00 1600/2/A 07.120 [001234567] NUM 911",
            {"type": "numeric", "message": "911"},
        ),
        (
            "FLEX: 2017-01-01 12:00:00 1600/2/K/A 05.012 [001234567] ALN old style",
            {"type": "alpha", "message": "old style"},
        ),
        (
            "FLEX|2026-12-10 10:00:00|1600/2/K/A|07.120|002029568 001234567|ALN|group",
            {"address": 2029568, "capcodes": [2029568, 1234567], "message": "group"},
        ),
        # FLEX_NEXT: text with a pipe, a short tone message, a partial page
        (
            "FLEX_NEXT|2026-12-10 10:00:00+01:00|1600/2|07.120.A|0001234567|S|ALN|K.0/1.N1|a|b",
            {"protocol": "FLEX1600", "address": 1234567, "message": "a|b"},
        ),
        (
            "FLEX_NEXT|2026-12-10 10:00:00+01:00|1600/2|07.120.B|0001234567|S|SMSG|K.TON|",
            {"type": "tone", "phase": "B", "message": ""},
        ),
        (
            "FLEX_NEXT|2026-12-10 10:00:00+01:00|6400/4|02.044.D|0001234567|L|ALN|PARTIAL.N2|half",
            {"protocol": "FLEX6400", "partial": True, "message": "half"},
        ),
        (
            "FLEX_NEXT|2026-12-10 10:00:00+01:00|1600/2|07.120.A|0001234567|S|SEC:ALN|K.0/1.N1|x",
            {"type": "secure"},
        ),
        # 5-tone: E repeats the digit before it
        ("ZVEI1: 12E45", {"protocol": "ZVEI1", "address": "12245", "tones": "12E45"}),
        ("CCIR: 2E3E4", {"address": "22334", "type": "tone"}),
    ],
)
def test_parse_multimon_every_line_format(line, want):
    m = parse_multimon(line)
    assert m is not None, line
    assert {k: m.get(k) for k in want} == want


def test_parse_multimon_leaves_out_what_is_not_a_page():
    assert parse_multimon("FLEX_NEXT|2026-12-10|1600/2|07.120.A|0000000000|B|FLEXTIME|DY|x") is None
    assert parse_multimon("Enabled demodulators: POCSAG512 FLEX ZVEI1") is None
    assert parse_multimon("ZVEI1: ") is None
    assert parse_multimon("FLEX|1600/2/A|07.120|[]|NUM 1") is None


def test_parse_time():
    assert parse_time(None) is None and parse_time("") is None
    assert parse_time(5) == 5.0 and parse_time("12.5") == 12.5
    assert parse_time("2h", now=10_000) == 10_000 - 7200
    assert parse_time("1d", now=100_000) == 100_000 - 86400
    assert parse_time("2026-12-10T00:00:00Z") == 1796860800.0
    assert isinstance(parse_time("2026-12-10T00:00:00"), float)
    with pytest.raises(ValueError):
        parse_time("yesterday")


def _aircraft(path, now, aircraft):
    path.write_text(json.dumps({"now": now, "aircraft": aircraft}))


def test_aircraft_poller_dedupes(store, tmp_path):
    f = tmp_path / "aircraft.json"
    poller = AircraftPoller(store, interval=60)
    ac = {"hex": "4B1805", "flight": "SWR123 ", "alt_baro": 37000, "seen": 1, "messages": 9}
    _aircraft(f, 1000, [ac, {"hex": "old", "seen": 300}, {"flight": "nohex"}])
    assert poller.poll_file("adsb", f, now=1000) == 1
    assert poller.poll_file("adsb", f, now=1001) == 0  # file unchanged
    _aircraft(f, 1010, [{**ac, "alt_baro": 36000}])
    os.utime(f, (1, 1))
    assert poller.poll_file("adsb", f, now=1010) == 0  # same flight, too soon
    _aircraft(f, 1020, [{**ac, "squawk": "7700"}])
    os.utime(f, (2, 2))
    assert poller.poll_file("adsb", f, now=1020) == 1  # squawk changed
    _aircraft(f, 1100, [ac])
    os.utime(f, (3, 3))
    assert poller.poll_file("adsb", f, now=1100) == 1  # interval passed
    assert poller.poll_file("adsb", tmp_path / "missing.json") == 0
    rows = store.search(kind="adsb")["items"]
    assert len(rows) == 3 and rows[-1]["label"] == "SWR123"
    assert rows[-1]["time"] == 999 and "seen" not in rows[-1]["data"]
    # forgets aircraft after a long silence
    _aircraft(f, 5000, [])
    os.utime(f, (4, 4))
    poller.poll_file("adsb", f, now=5000)
    assert poller._last == {}


def test_aircraft_poller_rejects_oversize_and_linked_decoder_files(store, tmp_path, monkeypatch):
    monkeypatch.setattr(store_mod, "AIRCRAFT_JSON_MAX_BYTES", 64)
    poller = AircraftPoller(store)
    path = tmp_path / "aircraft.json"
    path.write_bytes(b'{"aircraft":[]}' + b" " * 128)
    assert poller.poll_file("adsb", path) == 0
    target = tmp_path / "target.json"
    _aircraft(target, 1000, [ADSB])
    path.unlink()
    path.symlink_to(target)
    assert poller.poll_file("adsb", path) == 0
    assert store.count() == 0


SECTIONS = {
    "devices": {
        "rtl1": {"match": {"driver": "rtlsdr", "serial": "00000001"}},
        "rtl2": {"match": {"driver": "rtlsdr", "serial": "00000002"}},
    },
    "stations": {
        "adsb": {"device": "rtl1", "run": "decoder", "decoder": "readsb", "freq": "1090M"},
        "aprs": {
            "device": "rtl2",
            "run": "decoder",
            "decoder": "direwolf",
            "freq": "144.8M",
            "autostart": False,
        },
        "pagers": {
            "device": "rtl2",
            "run": "decoder",
            "decoder": "multimon",
            "freq": "466M",
            "autostart": False,
        },
    },
    "store": {"retention_days": 7},
}


@pytest.fixture
def mgr(tmp_path):
    m = Manager(
        cfg.parse(SECTIONS),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path / "srv"),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )
    yield m
    m.shutdown()


def test_extension_stores_events_and_text_lines(mgr, store):
    ext = StoreExtension(store)
    ext.attach(mgr)
    mgr.publish("adsb", {"hex": "abc123", "flight": "X1"})
    job = type("J", (), {"name": "aprs"})()
    mgr._on_line(job, "[0] HB9XYZ>APRS:!4700.00N/00800.00E>x")
    mgr._on_line(job, "not a frame")
    mgr._on_line(type("J", (), {"name": "pagers"})(), "POCSAG1200: Address: 7  Function: 0")
    mgr._on_line(type("J", (), {"name": "adsb"})(), "readsb chatter")
    kinds = sorted(m["kind"] for m in store.search()["items"])
    assert kinds == ["adsb", "aprs", "pager"]
    assert [m["station"] for m in mgr.feed][-2:] == ["aprs", "pagers"]


def test_extension_gives_each_aprs_frame_its_direwolf_level(mgr, store):
    ext = StoreExtension(store)
    ext.attach(mgr)
    job = type("J", (), {"name": "aprs"})()
    mgr._on_line(job, "HB9XYZ-9 audio level = 47(13/11)   [NONE]   ___|||||")
    mgr._on_line(job, "[0.4] HB9XYZ-9>APRS,WIDE1-1:!4700.00N/00800.00E>x")
    mgr._on_line(job, "[0.4] HB9ABC>APRS:>no level line before this one")
    frames = {m["ident"]: m["data"] for m in store.search(kind="aprs")["items"]}
    assert frames["HB9XYZ-9"]["audio_level"] == 47 and frames["HB9XYZ-9"]["heard"] == "HB9XYZ-9"
    assert "audio_level" not in frames["HB9ABC"]


def test_direwolf_level_lines():
    now = [100.0]
    lines = DirewolfLines(clock=lambda: now[0])
    assert (
        lines("Digipeater WIDE2 (probably HB9AA-2) audio level = 28(10/6)   [SINGLE]   __||")
        is None
    )
    frame = lines("[0.3] HB9XYZ-9>APRS,HB9AA-2,WIDE2*:>via a digi")
    assert frame["src"] == "HB9XYZ-9" and frame["heard"] == "HB9AA-2"
    assert (frame["audio_level"], frame["audio_mark"], frame["audio_space"]) == (28, 10, 6)
    assert frame["fixed"] == "SINGLE"
    assert "audio_level" not in lines("[0.3] HB9XYZ-9>APRS:>the level is used once")
    lines("N0CALL audio level = 51")  # one number: PSK, the FM demodulator "B"
    now[0] += DIREWOLF_LEVEL_TTL_S + 1  # too late: it belonged to a frame Dire Wolf dropped
    assert "audio_level" not in lines("N0CALL>APRS:>later")
    lines("N0CALL audio level = 51")
    assert lines("N0CALL>APRS:>now")["audio_level"] == 51
    assert lines("Dire Wolf version 1.7") is None
    assert line_parser("direwolf") is not line_parser("direwolf")  # one per station
    assert line_parser("multimon") is parse_multimon and line_parser("rtl_433") is None


@pytest.mark.parametrize(("level", "word"), [(152, "high"), (3, "low")])
def test_direwolf_level_survives_its_own_complaint(level, word):
    # Dire Wolf prints this between the level and the frame, above 110 and below 5,
    # so the packets that needed attention came in without a level (#313).
    lines = DirewolfLines()
    assert lines(f"HB9XYZ-9 audio level = {level}(80/60)   [NONE]   |||||||||") is None
    advice = "Reduce" if word == "high" else "Increase"
    assert (
        lines(f"Audio input level is too {word}.  {advice} so most stations are around 50.") is None
    )
    assert lines("[0.3] HB9XYZ-9>APRS:>hi")["audio_level"] == level


def test_direwolf_1_8_complains_in_three_lines():
    # Dire Wolf 1.8 has two more lines of advice after the first; the level is
    # used up by the frame, not by whatever is printed before it (#313).
    lines = DirewolfLines()
    assert lines("HB9XYZ-9 audio level = 152(80/60)   [NONE]   |||||||||") is None
    for text in (
        "Audio input level is too high. This may cause distortion and reduced decode performance.",
        "Solution is to decrease the audio input level.",
        "Setting audio input level so most stations are around 50 will provide good dynamic range.",
        "",
    ):
        assert lines(text) is None
    assert lines("[0.3] HB9XYZ-9>APRS:>hi")["audio_level"] == 152
    assert "audio_level" not in lines("[0.3] HB9XYZ-9>APRS:>the level is used once")


def test_extension_polls_running_adsb_jobs_and_purges(mgr, store, tmp_path):
    ext = StoreExtension(store, retention_days=7)
    ext.attach(mgr)
    mgr.start_station("adsb")
    d = tmp_path / "srv" / "decoded" / "adsb"
    d.mkdir(parents=True)
    _aircraft(d / "aircraft.json", time.time(), [{"hex": "4ca1b2", "flight": "EIN1", "seen": 0}])
    store.add("old", ISM, time.time() - 30 * 86400)
    ext.tick()
    assert store.search(q="EIN1")["total"] == 1
    assert store.search(station="old")["total"] == 0  # purged by retention
    assert ext.status()["count"] >= 1
    assert StoreExtension(store, retention_days=None).purge() == 0
    assert StoreExtension(store).poll_aircraft() == 0  # no manager


def test_tick_counts_errors(store):
    ext = StoreExtension(store)

    def boom():
        raise RuntimeError("x")

    ext.poll_aircraft = boom
    ext.tick()
    assert ext.errors == 1


def test_the_service_fills_the_index_by_place(store):
    store.add("adsb", {**ADSB, "lat": 46.5, "lon": 7.0}, 1_800_000_000.0, "readsb")
    store._db.execute("UPDATE placed SET low = 2, high = 1")  # as in a database of before
    area = places.Area.near(46.5, 7.0, 5)
    assert store.search(area=area)["complete_since"] == 1_800_000_000.0
    ext = StoreExtension(store, poll_interval=0.02)
    ext.start()
    try:
        assert wait_for(lambda: "complete_since" not in store.search(area=area))
    finally:
        ext.stop()
    assert store.search(area=area)["total"] == 1 and ext.errors == 0


def test_the_index_waits_while_another_program_writes(store, tmp_path, monkeypatch):
    store._db.execute("PRAGMA busy_timeout = 20")
    store.add("adsb", {**ADSB, "lat": 46.5, "lon": 7.0}, 1_800_000_000.0, "readsb")
    ext = StoreExtension(store)
    with contextlib.closing(sqlite3.connect(tmp_path / "m.db", isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        ext.fill_places()
    assert ext.errors == 0
    monkeypatch.setattr(store, "index_places", lambda *_, **__: 1 / 0)
    ext.fill_places()
    assert ext.errors == 1
    monkeypatch.undo()
    ext.fill_places()
    assert store.index_places("messages") == 0


def test_background_thread_start_stop(store):
    ext = StoreExtension(store, poll_interval=0.01)
    calls = []
    ext.poll_aircraft = lambda: calls.append(1) or 0
    ext.start()
    assert wait_for(lambda: len(calls) >= 3)
    ext.stop()


def test_live_demo_jobs_reach_the_store(mgr, store):
    ext = StoreExtension(store)
    ext.attach(mgr)
    mgr.start_station("adsb")
    assert wait_for(lambda: store.count() >= 1, timeout=10)
    assert store.search()["items"][0]["kind"] == "adsb"


@pytest.fixture
def client(mgr, store):
    ext = StoreExtension(store)
    ext.attach(mgr)
    app = create_app(mgr, autostart=False, health_interval=3600, extensions=[ext])
    store.add("adsb", ADSB, 1_800_000_000.0, "readsb")
    store.add("pagers", PAGER, 1_800_000_100.0, "multimon")
    with TestClient(app, headers={"X-Sdrbox": "1"}) as c:
        yield c


def test_one_odd_decode_does_not_break_the_message_log(client, store):
    """Also one that an older version has stored: no browser reads NaN, UTF-8 has no half character."""
    store.add("ism", {"model": "Bresser", "temperature_C": float("nan")})
    store.add("ism", {"model": "Bresser", "raw": ["\ud800"]})
    r = client.get("/api/messages?kind=ism")
    assert r.status_code == 200, r.text
    half, nan = (i["data"] for i in r.json()["items"])
    assert half["raw"] == ["\ufffd"] and nan["temperature_C"] is None


def test_a_decoder_that_prints_nan(tmp_path, store):
    line = r'{"model": "Bresser", "temperature_C": NaN, "id": "\ud800"}'
    seen = []
    sup = Supervisor(LeaseManager(), on_message=lambda _job, msg: seen.append(msg))
    try:
        sup.start("ism", "rtlsdr:1", [sys.executable, "-c", f"print({line!r}, flush=True)"])
        assert wait_for(lambda: seen, timeout=10)
    finally:
        sup.stop_all()
    assert seen == [{"model": "Bresser", "temperature_C": None, "id": "\ufffd"}]
    assert store.add("ism", seen[0])


def test_api_messages(client):
    r = client.get("/api/messages?q=fire")
    assert r.status_code == 200 and r.json()["total"] == 1
    assert client.get("/api/messages?kind=adsb").json()["items"][0]["ident"] == "4b1805"
    assert client.get("/api/messages?since=1800000050").json()["total"] == 1
    assert client.get("/api/messages?until=2027-01-01T00:00:00Z").json()["total"] == 0
    assert client.get("/api/messages?limit=1&offset=1").json()["items"][0]["kind"] == "adsb"
    assert client.get("/api/messages?kind=bogus").status_code == 400
    assert client.get("/api/messages?since=soon").status_code == 400
    stats = client.get("/api/messages/stats").json()
    assert stats["kinds"]["pager"]["count"] == 1 and stats["stations"]["adsb"]["count"] == 1
    csv_r = client.get("/api/messages/export.csv?kind=pager")
    assert csv_r.headers["content-type"].startswith("text/csv")
    lines = csv_r.text.strip().splitlines()
    assert lines[0] == "time,station,kind,ident,label,data" and "FIRE ALARM" in lines[1]
    assert len(lines) == 2
    s = client.get("/api/status").json()
    assert s["store"]["count"] == 2 and "/static/store.js" in s["panels"]
    assert client.get("/static/store.js").status_code == 200


def test_api_messages_near_a_place(client, mgr, store):
    store.add("adsb", {**ADSB, "lat": 46.52, "lon": 7.0}, 1_800_000_200.0, "readsb")
    store.add("adsb", {**ADSB, "hex": "aaaaaa", "lat": 46.7, "lon": 7.0}, 1_800_000_300.0, "readsb")

    def found(query):
        r = client.get(f"/api/messages?{query}")
        assert r.status_code == 200, r.text
        return [m["ident"] for m in r.json()["items"]]

    assert found("near=46.5,7&km=5") == found("near=46.5,7") == found("near=JN36mm") == ["4b1805"]
    assert found("near=46.5,7&km=50&kind=adsb") == ["aaaaaa", "4b1805"]
    assert found("area=46.6,6.9,46.8,7.1") == ["aaaaaa"]
    rows = client.get("/api/messages/export.csv?near=46.5,7&km=5").text.strip().splitlines()
    assert len(rows) == 2 and "4b1805" in rows[1]
    r = client.get("/api/messages?near=box&km=5")
    assert r.status_code == 400 and "location" in r.json()["detail"]
    mgr.settings = dataclasses.replace(mgr.settings, location=(46.5, 7.0))
    assert found("near=box&km=5") == ["4b1805"]
    assert client.get("/api/messages?near=46.5").status_code == 400
    assert client.get("/api/messages?near=46.5,7&km=0").status_code == 400
    assert client.get("/api/messages/export.csv?near=somewhere").status_code == 400


def test_api_csv_stream_crosses_keyset_pages(client, store):
    store.add_many([("bulk", {"text": f"row {i}"}, float(i), None) for i in range(1005)])
    response = client.get("/api/messages/export.csv?station=bulk&limit=2000")
    assert response.status_code == 200
    lines = response.text.strip().splitlines()
    assert len(lines) == 1006 and lines[0].startswith("time,station,kind")
    assert all(",bulk," in line for line in lines[1:])


class Args:
    db = None
    no_store = False


def test_make_extension(mgr, tmp_path, monkeypatch):
    args = Args()
    args.no_store = True
    assert make_extension(args, mgr.config, mgr) is None
    args = Args()
    args.db = str(tmp_path / "x" / "m.db")
    ext = make_extension(args, mgr.config, mgr)
    assert ext.store.path == args.db and ext.retention_days == 7
    off = cfg.parse({**SECTIONS, "store": {"enabled": False}})
    assert make_extension(Args(), off, mgr) is None
    conf = cfg.parse({**SECTIONS, "store": {"path": str(tmp_path / "c.db")}})
    assert make_extension(Args(), conf, mgr).store.path == str(tmp_path / "c.db")
    # default path not writable: falls back to the user's home
    monkeypatch.setattr(store_mod, "_usable", lambda p: False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    ext = make_extension(Args(), mgr.config, mgr)
    assert ext.store.path.startswith(str(tmp_path / "home"))
    with pytest.raises(ValueError):
        make_extension(Args(), cfg.parse({**SECTIONS, "store": [1]}), mgr)


def test_usable(tmp_path):
    assert store_mod._usable(tmp_path / "a" / "b" / "m.db")


def run(*argv):
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


def test_cli_messages(tmp_path):
    db = tmp_path / "m.db"
    code, text = run("--config", str(tmp_path / "none.yaml"), "messages", "search", "--db", str(db))
    assert code == 1 and "No message database" in text
    code, text = run("messages", "stats", "--db", str(db))
    assert code == 1
    s = Store(db)
    s.add("adsb", ADSB, 1_800_000_000.0, "readsb")
    s.add("pagers", PAGER, 1_800_000_100.0, "multimon")
    s.close()
    code, text = run("messages", "search", "--db", str(db))
    assert code == 0 and "SWR123" in text and "2 of 2 shown" in text
    code, text = run("messages", "search", "fire", "--db", str(db), "--json")
    assert code == 0 and json.loads(text.splitlines()[0])["kind"] == "pager"
    code, text = run("messages", "search", "--kind", "adsb", "--db", str(db), "--csv")
    assert code == 0 and text.count("\n") == 2
    code, text = run("messages", "search", "nothing", "--db", str(db))
    assert code == 1 and "No messages" in text
    code, text = run("messages", "search", "--since", "later", "--db", str(db))
    assert code == 2
    code, text = run("messages", "stats", "--db", str(db))
    assert code == 0 and "pager" in text and "2 messages" in text


def test_cli_messages_near_a_place(tmp_path, capsys):
    """On a database that no service has looked through yet, too."""
    db, conf = tmp_path / "m.db", tmp_path / "s.yaml"
    conf.write_text("devices: {}\nstations: {}\nlocation: {lat: 46.5, lon: 7.0}\n")
    s = Store(db)
    t0 = 1_800_000_000.0
    for k, lat in enumerate((46.52, 46.9, 47.5)):
        s.add("adsb", {"hex": f"aaaaa{k}", "lat": lat, "lon": 7.0}, t0 + k, "readsb")
    s._db.execute("UPDATE placed SET low = 1, high = 0")  # nothing looked at,
    s.close()
    search = ("--config", str(conf), "messages", "search", "--db", str(db))
    code, text = run(*search, "--near", "box", "--km", "5")
    assert code == 0 and "1 of 1 shown" in text and "aaaaa0" in text
    s = Store(db)
    s._db.execute("DELETE FROM places")
    s._db.execute("UPDATE placed SET low = 4, high = 3")  # and as an update leaves it
    s.close()
    code, text = run(*search, "--near=46.5,7", "--km", "60", "--since", str(t0 + 3))
    assert code == 1 and "older messages" not in capsys.readouterr().err
    code, text = run(*search, "--near=46.5,7", "--km", "60", "--csv")
    assert code == 0 and text.count("\n") == 3
    assert "older messages" in capsys.readouterr().err
    code, text = run(*search, "--near", "nowhere")
    assert code == 2 and "not a place" in text
    code, text = run(*search, "--km", "5")
    assert code == 2 and "near" in text


@pytest.fixture
def others_log():
    """A message log of another user that this one may only read, as on an installed box."""
    if not hasattr(os, "setresuid"):
        pytest.skip("needs the users of Linux")
    folder = Path(tempfile.mkdtemp())  # tmp_path is closed to everybody else
    db = folder / "m.db"
    s = Store(db)
    s.add("adsb", ADSB, 1_800_000_000.0, "readsb")
    root = os.geteuid() == 0

    def look(closed=False):
        for f in folder.iterdir():
            f.chmod(0 if closed else 0o444)
        folder.chmod(0o555)
        if root:
            os.setresuid(65534, 65534, 0)

    yield db, s, look
    if root:
        os.setresuid(0, 0, 0)
    s.close()
    folder.chmod(0o700)
    shutil.rmtree(folder)


@pytest.mark.parametrize("service", ["runs", "stopped"])
def test_a_user_reads_the_log_of_the_box_without_sudo(others_log, service):
    db, box, look = others_log
    conf = db.with_name("s.yaml")
    conf.write_text("devices: {}\nstations: {}\n")
    if service == "stopped":
        box.close()  # SQLite removes the two files beside it
    look()
    code, text = run("messages", "search", "swr123", "--db", str(db))
    assert code == 0 and "1 of 1 shown" in text
    code, text = run("messages", "stats", "--db", str(db))
    assert code == 0 and "1 messages" in text
    assert run("--config", str(conf), "runs", "list", "--db", str(db))[0] == 0


def test_a_log_that_cannot_be_read_gives_a_sentence(others_log, capsys):
    db, _box, look = others_log
    look(closed=True)
    assert run("messages", "stats", "--db", str(db))[0] == 1
    assert "cannot read the message log" in capsys.readouterr().err


def test_a_file_that_is_no_log_gives_a_sentence(tmp_path, capsys):
    odd = tmp_path / "notes.db"
    odd.write_text("nothing of the kind " * 100)
    assert run("messages", "stats", "--db", str(odd))[0] == 1
    assert "not a database" in capsys.readouterr().err
    conf = tmp_path / "s.yaml"
    conf.write_text("devices: {}\nstations: {}\n")
    assert run("--config", str(conf), "runs", "list", "--db", str(tmp_path / "none.db"))[0] == 0
    assert not (tmp_path / "none.db").exists()  # a look makes no file


def test_a_log_opened_to_read_follows_the_box_and_takes_nothing(tmp_path):
    db = tmp_path / "m.db"
    box, reader = Store(db), None
    try:
        reader = Store(db, read_only=True)
        box.add("ism", ISM)
        assert reader.search("acurite")["total"] == 1
        with pytest.raises(sqlite3.OperationalError):
            reader._db.execute("DELETE FROM messages")
    finally:
        box.close()
        if reader:
            reader.close()


def test_cli_messages_uses_config_path(tmp_path):
    db = tmp_path / "from-config.db"
    Store(db).add("ism", ISM)
    conf = tmp_path / "s.yaml"
    conf.write_text(f"devices: {{}}\nstations: {{}}\nstore: {{path: {db}}}\n")
    code, text = run("--config", str(conf), "messages", "search", "acurite")
    assert code == 0 and "Acurite" in text


def test_csv_cells_never_start_a_formula():
    from sdrbox.store import Store

    assert Store._csv_cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert Store._csv_cell("+41 pager") == "'+41 pager"
    assert Store._csv_cell("@SUM") == "'@SUM"
    assert Store._csv_cell("DLH4AB") == "DLH4AB"
    assert Store._csv_cell("") == ""


def test_a_large_csv_comes_in_a_few_pieces(tmp_path):
    store = Store(tmp_path / "messages.db")
    rows = [("a", {"text": f"row {i}"}, float(i), None) for i in range(5000)]
    store.add_many(rows)
    pieces = list(store.iter_csv())
    store.close()
    # The web server hands each piece from thread to thread: not one for every row.
    assert len(pieces) < 20 and "".join(pieces).count("\n") == 5001


def test_csv_stream_is_a_bounded_snapshot(tmp_path, monkeypatch):
    store = Store(tmp_path / "messages.db")
    try:
        store.add_many([("a", {"text": f"row {i}"}, float(i), None) for i in range(1005)])
        stream = store.iter_csv(limit=2000)
        monkeypatch.setattr("sdrbox.store.CSV_PIECE", 1)  # one line a piece
        first = next(stream)  # fetches the first bounded keyset page
        assert first.startswith("time,station,kind") and first.count("\n") == 2
        store.add("c", {"text": "after snapshot"}, 3000.0)
        # The paused response has no live read transaction, so it cannot pin
        # the WAL or stop a checkpoint while the client is slow.
        with sqlite3.connect(store.path) as probe:
            assert probe.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        text = first + "".join(stream)
        assert text.count("\n") == 1006
        assert "after snapshot" not in text
        cancelled = store.iter_csv(limit=100)
        next(cancelled)  # fetches one bounded page
        cancelled.close()
        # Closing a cancelled response releases its independent connection.
        with sqlite3.connect(store.path) as probe:
            assert probe.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
    finally:
        store.close()


def test_classify_acars():
    from sdrbox.store import classify

    msg = {"label": "H1", "tail": ".HB-JXA", "flight": "EZS45KP", "text": "HELLO"}
    assert classify(msg, "acarsdec") == ("acars", "HB-JXA", "HELLO")
    assert classify(msg) == ("acars", "HB-JXA", "HELLO")
    assert classify({"label": "_d", "flight": "SWR12"}, "acarsdec") == ("acars", "SWR12", "SWR12")


def test_a_deletion_that_had_to_give_up_leaves_the_store_working(tmp_path):
    """`sdrbox messages` and the service may have the file open at the same time."""
    store = Store(tmp_path / "m.db")
    store.add("ism", {"n": 1}, received=1.0)
    store._db.execute("PRAGMA busy_timeout = 20")
    other = sqlite3.connect(store.path, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        store.purge(2.0)
    other.execute("COMMIT")
    other.close()
    store.add("ism", {"n": 2}, received=3.0)
    assert store.purge(2.0) == 1 and store.count() == 1
    store.close()


# -- while another program holds the database (issue 474) ----------------------


@contextlib.contextmanager
def held(store):
    """Another program writes, and does not come to an end."""
    other = sqlite3.connect(store.path, isolation_level=None, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    try:
        yield
    finally:
        other.execute("COMMIT")
        other.close()


def test_a_deletion_reads_and_writes_in_one_turn(tmp_path, monkeypatch):
    """It looks for the newest message to go before it deletes. Another program that
    wrote in between made it fail at once, without waiting for its turn."""
    store = Store(tmp_path / "m.db")
    store.add("ism", {"n": 1}, received=1.0)
    other = sqlite3.connect(store.path, isolation_level=None, timeout=0)
    note = store._note_deleted
    between = []

    def noted(newest):
        try:
            other.execute("INSERT OR REPLACE INTO store_meta VALUES ('other', 'x')")
        except sqlite3.OperationalError as exc:
            between.append(str(exc))
        note(newest)

    monkeypatch.setattr(store, "_note_deleted", noted)
    assert store.purge(2.0) == 1
    assert between == ["database is locked"]  # it has to wait for the end
    other.close()
    store.close()


def test_decodes_wait_in_memory_while_the_database_is_held(tmp_path, mgr):
    store = Store(tmp_path / "m.db")
    store._db.execute("PRAGMA busy_timeout = 20")
    ext = StoreExtension(store)
    ext.attach(mgr)
    mgr.run_ids = {"ism": 7}
    t0 = time.time() - 60
    with held(store):
        for n in range(3):
            mgr.publish("ism", {"model": "Oregon", "n": n}, t0 + n)
        mgr.run_ids = {}
        mgr.publish("ism", {"model": "Oregon", "n": 3}, t0 + 3)
        assert ext.waiting.store() == 0 and len(ext.waiting) == 4  # still held: nothing is lost
        (told,) = ext.waiting.health()
        assert told.status == "WARN" and "4 decodes wait in memory" in told.detail
    assert store.count() == 0
    mgr.publish("ism", {"model": "Oregon", "n": 4}, t0 + 4)  # behind the ones that wait
    assert store.count() == 0
    ext.tick(now=time.time())
    got = sorted(store.search()["items"], key=lambda m: m["id"])
    assert [m["data"]["n"] for m in got] == [0, 1, 2, 3, 4]
    assert [m["time"] for m in got] == pytest.approx([t0 + n for n in range(5)])
    assert store.run_messages(7) and len(store.run_messages(7)) == 3
    assert not len(ext.waiting) and ext.waiting.health() == []
    mgr.publish("ism", {"model": "Oregon", "n": 5}, t0 + 5)
    assert store.count() == 6  # directly again
    store.close()


def test_only_one_decoder_finds_out_that_the_database_is_held(tmp_path):
    """The others must not wait one after another: their stations would lose samples."""
    store = Store(tmp_path / "m.db")
    store._db.execute("PRAGMA busy_timeout = 300")
    waiting = store_mod.Waiting(store)
    with held(store):
        began = time.monotonic()
        threads = [
            threading.Thread(target=waiting.add, args=([(f"s{n}", {"n": n}, None, None)],))
            for n in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        assert len(waiting) == 8 and time.monotonic() - began < 8 * 0.3
    assert waiting.store() == 8 and store.count() == 8
    store.close()


def test_what_waits_has_limits_and_a_full_disk_does_not_block_it(tmp_path, monkeypatch):
    store = Store(tmp_path / "m.db")
    store._db.execute("PRAGMA busy_timeout = 1")
    waiting = store_mod.Waiting(store, most=3, room=100)
    with held(store):
        waiting.add([("s", {"n": n}, 1.0, None) for n in range(5)])
        assert len(waiting) == 3
        big = store_mod.Waiting(store, room=100)
        big.add([("s", {"t": "x" * 200}, 1.0, None), ("s", {"n": 1}, 1.0, None)])
        assert len(big) == 1
    assert "2 decodes could not be stored" in waiting.health()[0].detail
    assert waiting.store() == 3 and waiting._bytes == 0
    assert "wait in memory" not in waiting.health()[0].detail

    with held(store):
        waiting.add([("s", {"n": 9}, 1.0, None)])

    def full(rows, run_id=None):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(store, "add_many", full)
    with pytest.raises(sqlite3.OperationalError, match="full"):
        waiting.store()
    assert len(waiting) == 0  # the next turn goes on with the clean-up
    assert "3 decodes could not" in waiting.health()[0].detail
    hour = time.monotonic() + store_mod.LOST_SHOWN + 1
    monkeypatch.setattr(store_mod.time, "monotonic", lambda: hour)
    assert waiting.health() == []
    store.close()


def test_aircraft_wait_too(tmp_path):
    store = Store(tmp_path / "m.db")
    store._db.execute("PRAGMA busy_timeout = 1")
    ext = StoreExtension(store)
    now = time.time()
    _aircraft(tmp_path / "aircraft.json", now, [{"hex": "4ca1b2", "flight": "EIN1", "seen": 0}])
    with held(store):
        assert ext.poller.poll_file("adsb", tmp_path / "aircraft.json", now) == 1
    assert ext.waiting.store() == 1 and store.search(q="EIN1")["total"] == 1
    store.close()


def test_work_that_can_wait_tries_for_longer(tmp_path):
    store = Store(tmp_path / "m.db")
    store._db.execute("PRAGMA busy_timeout = 10")
    run = store.start_run("replay", "s", "file", {})
    with held(store):
        with pytest.raises(sqlite3.OperationalError):
            store.add_many([("s", {"n": 1}, None, None)])
        with pytest.raises(sqlite3.OperationalError):
            store.end_run(run, "done", patience=0.05)
    with contextlib.ExitStack() as stack:
        stack.enter_context(held(store))
        threading.Timer(0.2, stack.close).start()
        store.add_many([("s", {"n": 1}, None, None)], run_id=run, patience=10)
    store.end_run(run, "done", patience=1)
    assert store.count() == 1 and store.run(run)["state"] == "done"
    store.close()

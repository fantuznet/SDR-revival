"""The size limit of this box's own messages (sdrbox/logroom.py). Made-up decodes."""

import contextlib
import io
import random
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sdrbox.cli import main
from sdrbox.commands import Settings
from sdrbox.inventory import DEMO_DEVICES, SimulatedBackend
from sdrbox.leases import LeaseManager
from sdrbox.logroom import CHECK_EVERY, GRACE_DAYS, STEP_ROWS, TURN_SECONDS, LogRoom
from sdrbox.manager import Manager
from sdrbox.store import Store, StoreExtension, make_extension
from sdrbox.supervisor import Supervisor
from sdrbox.system import SystemExtension
from sdrbox.web import create_app

from sdrbox import config as cfg
from sdrbox import health, logroom, storecare, workbench

NOW = 1_800_000_000.0
DAY = 86400.0
MB = 1_000_000


def make_manager(path, tmp_path):
    return Manager(
        cfg.load(path),
        SimulatedBackend(DEMO_DEVICES),
        Settings(demo=True, data_dir=tmp_path),
        supervisor=Supervisor(LeaseManager(), backoff=(0.05,)),
    )


class Ticks:
    """A clock for LogRoom: every look at it takes `each` seconds."""

    def __init__(self, each=0.0):
        self.now, self.each = 0.0, each

    def __call__(self):
        self.now += self.each
        return self.now

    def wait(self, seconds):
        self.now += seconds


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "m.db")
    yield s
    s.close()


_PICK = random.Random(7)
WORDS = [
    "".join(_PICK.choices("abcdefghijklmnopqrst", k=_PICK.randrange(3, 10))) for _ in range(3000)
]


def words(n, seed=1):
    return " ".join(random.Random(seed).choices(WORDS, k=n))


def fill(store, n, first=0, start=NOW - 10 * DAY, step=60.0, run_id=None, size=40):
    """n pages, one every `step` seconds, numbered in their text."""
    rows = [
        ("pagers", {"protocol": "POCSAG1200", "address": 1000 + i % 50,
                    "message": f"number{i} {words(size, i)}"}, start + i * step, "multimon")
        for i in range(first, first + n)
    ]  # fmt: skip
    for k in range(0, n, 500):
        store.add_many(rows[k : k + 500], run_id=run_id)


def numbers(store):
    items = store.search(limit=25_000)["items"]
    return sorted(int(m["label"].split()[0].removeprefix("number")) for m in items)


def room(store, limit, days=30, **more):
    clock = more.pop("clock", None) or Ticks()
    return LogRoom(store, limit, days, wait=clock.wait, tick=clock, **more)


def turns(r, now=NOW, at_most=50):
    """Take turns until nothing is left to do. (how many messages went)"""
    before = r.store.count()
    for _ in range(at_most):
        r._next = float("-inf")
        if not r.turn(now) and not r._tidy and r._next > float("-inf"):
            return before - r.store.count()
    raise AssertionError("it goes on deleting")


# -- at the limit --------------------------------------------------------------------------


@pytest.mark.parametrize("fts", [True, False])
def test_the_oldest_go_first_and_only_as_many_as_needed(tmp_path, fts):
    store = Store(tmp_path / "m.db", fts=fts)
    fill(store, 3000)
    before = store.own_room()
    limit = int(before["bytes"] * 0.7)
    gone = turns(room(store, limit))
    left = store.own_room()
    assert 0.85 * limit < left["bytes"] <= limit
    assert 700 < gone < 1200
    assert numbers(store) == list(range(gone, 3000))  # the oldest, no hole
    assert store.count() == left["count"] == 3000 - gone
    # The search index went with them.
    assert store.search(q="number3")["total"] == sum(
        str(i).startswith("3") for i in range(gone, 3000)
    )
    if store.fts:
        store._db.execute("INSERT INTO messages_fts(messages_fts) VALUES ('integrity-check')")
        assert store._db.execute("SELECT count(*) FROM messages_fts").fetchone()[0] == 3000 - gone
    assert store._db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    store.close()


def test_a_busy_box_stays_within_the_limit(store):
    """The room of the deleted messages is used again: the file stops growing. And the
    words of deleted messages do not fill the search index: without `tidy_search` they
    took the room of a third of the messages here."""
    limit, r = 2 * MB, room(store, 2 * MB)
    largest, counts = 0, []
    for k in range(20):
        fill(store, 400, first=400 * k)
        turns(r)
        assert store.own_room()["bytes"] <= limit
        pages, page = (
            store._db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("page_count", "page_size")
        )
        largest = max(largest, pages * page)
        counts.append(store.count())
    kept = numbers(store)
    assert kept == list(range(kept[0], 8000))
    assert min(counts[5:]) > 0.75 * max(counts)
    assert largest < limit * 1.4  # one round of 400 messages above it, never more


def test_below_the_limit_nothing_goes(store):
    fill(store, 500)
    assert turns(room(store, store.own_room()["bytes"])) == 0
    assert store.count() == 500


def test_the_size_is_looked_at_once_a_minute(store, monkeypatch):
    fill(store, 100)
    clock = Ticks()
    r = room(store, 100 * MB, clock=clock)
    looks = []
    measure = store.own_room
    monkeypatch.setattr(store, "own_room", lambda: looks.append(1) or measure())
    for _ in range(3):
        r.turn(NOW)
    assert len(looks) == 1
    clock.now += CHECK_EVERY
    r.turn(NOW)
    assert len(looks) == 2


def test_the_last_message_stays_and_its_number_is_not_given_again(store):
    # A limit below what an empty database takes, and a clock that was set back:
    # the newest row is the oldest by its time.
    fill(store, 50)
    last = store.add("pagers", {"message": "from the past"}, NOW - 400 * DAY, "multimon")
    turns(room(store, 1000), at_most=200)
    [left] = store.search()["items"]
    assert left["id"] == last
    assert store.add("pagers", {"message": "next"}, NOW, "multimon") == last + 1


# -- decoders go on storing ------------------------------------------------------------------


def test_a_decoder_can_store_between_two_steps(store):
    fill(store, 4 * STEP_ROWS, size=5)
    stored = []

    def wait(_seconds):
        # The database is free now: with the lock held this would never return.
        stored.append(store.add("vhf", {"message": "live"}, NOW, "multimon"))

    clock = Ticks()
    r = LogRoom(store, 1000, 30, wait=wait, tick=clock)
    r.turn(NOW)  # the search index first
    r.turn(NOW)
    assert len(stored) >= 3 and store.search(station="vhf")["total"] == len(stored)


def test_steps_are_small_and_a_turn_is_short(store, monkeypatch):
    fill(store, 3 * STEP_ROWS, size=5)
    asked, drop = [], store.drop_oldest
    monkeypatch.setattr(store, "drop_oldest", lambda n, *a: asked.append(n) or drop(n, *a))
    # A slow card: every step takes 1.5 seconds.
    r = room(store, 1000, clock=Ticks(1.5))
    turns_of_the_index = 0
    while not asked:
        r.turn(NOW)
        turns_of_the_index += 1
    assert turns_of_the_index < 10
    assert asked == [STEP_ROWS] * len(asked) and len(asked) * 1.5 <= TURN_SECONDS + 1.5
    before, start = store.count(), r.tick.now
    for _ in range(5):  # the next turns go on at once, not after a minute
        r.turn(NOW)
    assert store.count() < before and r.tick.now - start < CHECK_EVERY


def test_storing_and_deleting_at_the_same_time(store):
    fill(store, 2000)
    r = LogRoom(store, 2 * MB, 30, wait=lambda s: time.sleep(0.001))
    failed, done = [], threading.Event()

    def decoder(k):
        try:
            for i in range(150):
                store.add(f"d{k}", {"message": f"live{i}"}, NOW + i, "multimon")
        except Exception as exc:
            failed.append(exc)

    def cleaner():
        try:
            while not done.is_set():
                r._next = float("-inf")
                r.turn(NOW)
        except Exception as exc:
            failed.append(exc)

    writers = [threading.Thread(target=decoder, args=(k,)) for k in range(3)]
    clean = threading.Thread(target=cleaner)
    for t in (*writers, clean):
        t.start()
    for t in writers:
        t.join(60)
    done.set()
    clean.join(60)
    assert not failed
    assert store.search(q="live", limit=1)["total"] == 450  # none of the new ones is lost
    assert store.count() == store._db.execute("SELECT count(*) FROM messages").fetchone()[0]


def test_what_is_too_old_goes_in_steps_too(store):
    """The hourly cleaning held the database for all of it at once."""
    fill(store, 3 * STEP_ROWS, start=NOW - 40 * DAY, step=1.0, size=5)
    fill(store, 10, first=9000, start=NOW - 9000 * 60, size=5)
    ext = StoreExtension(store, retention_days=30)
    clock, stored = Ticks(1.5), []

    def wait(_seconds):
        stored.append(store.add("vhf", {"message": "live"}, NOW, "multimon"))

    ext.room.tick, ext.room.wait = clock, wait
    ext.tick(NOW)
    assert 10 < store.count() - len(stored) < 3 * STEP_ROWS  # out of time for this turn
    for k in range(5):
        ext.tick(NOW + 5 * k)  # long before the next full hour
    assert store.count() - len(stored) == 10 and stored
    assert ext.errors == 0


# -- beside the messages of other boxes ------------------------------------------------------


def of_a_box(n, size=40):
    return [
        {"time": NOW - 20 * DAY + i, "station": "s", "kind": "pager", "ident": str(i), "label": None,
         "data": {"address": i, "message": words(size, i)}}
        for i in range(n)
    ]  # fmt: skip


def test_other_boxes_neither_push_out_the_own_nor_go_with_them(store):
    fill(store, 1000)
    alone = store.own_room()["bytes"]
    for k in range(6):
        store.add_from_box("attic", of_a_box(6000)[1000 * k :][:1000], "db", 1000 * (k + 1), NOW)
    beside = store.own_room()["bytes"]
    assert abs(beside - alone) < 0.35 * alone  # six times as many beside them
    r = room(store, int(alone * 1.4))
    assert turns(r) == 0 and store.count() == 1000
    turns(room(store, alone // 2))
    assert 300 < store.count() < 700  # their own limit still counts
    assert store.boxes()["attic"]["count"] == 6000


@pytest.mark.parametrize(("own", "theirs"), [(120, 2), (2, 120)])
def test_the_file_is_shared_out_by_what_the_messages_take(store, own, theirs):
    """Long texts beside short ones: a word is in the row, in the index and there once more."""
    empty = store.own_room()["bytes"]
    fill(store, 2000, size=own)
    alone = store.own_room()["bytes"] - empty
    for k in range(4):
        rows = of_a_box(4000, theirs)[1000 * k :][:1000]
        store.add_from_box("attic", rows, "db", 1000 * (k + 1), NOW)
    assert abs(store.own_room()["bytes"] / alone - 1) < 0.2


def test_a_reader_of_the_log_goes_on_after_a_deletion(store):
    """The main box of a fleet follows by row number: nothing twice, nothing skipped."""
    fill(store, 1200, step=1.0, size=5)
    page = store.follow("", 0, None, 0.0, 700)
    turns(room(store, store.own_room()["bytes"] // 2))
    assert store.count() < 700
    go_on = store.follow(page["source"], page["after"], page["at"], 0.0, 5000)
    assert not go_on["anew"]
    assert [r["id"] for r in go_on["rows"]] == list(range(1201 - store.count(), 1201))


# -- saying so before ------------------------------------------------------------------------


def state(r, now=NOW):
    view = r.view(now)
    assert bool(view["advice"]) == (view["state"] != "ok")
    return view["state"]


def test_a_warning_comes_before_the_limit(store):
    fill(store, 1440, step=600.0)  # ten days
    taken = store.own_room()["bytes"]
    assert state(room(store, taken * 4)) == "ok"
    r = room(store, int(taken * 1.25))
    view = r.view(NOW)
    assert view["state"] == "filling" and view["days"] == 10
    assert "in about 2 days" in view["advice"] or "in about 3 days" in view["advice"]
    assert "before 30 days (`retention_days`) are over" in view["advice"]
    assert "max_mb" in view["advice"]
    [warning] = r.health()
    assert (warning.device, warning.status) == ("sdrbox", "WARN")
    # `retention_days` keeps it below the limit: no reason to warn.
    assert state(room(store, int(taken * 1.25), days=10)) == "ok"
    # Without an age limit it will be reached.
    view = room(store, int(taken * 1.25), days=None).view(NOW)
    assert view["state"] == "filling" and "retention_days" not in view["advice"]


def test_at_the_limit_it_says_how_far_back_the_log_goes(store):
    fill(store, 1440, step=600.0)
    r = room(store, int(store.own_room()["bytes"] * 0.6))
    assert turns(r)
    view = r.view(NOW)
    assert view["state"] == "full" and "the log goes back 6 days" in view["advice"]
    assert r.health()


def test_an_empty_log(store):
    view = room(store, 100 * MB).view(NOW)
    assert (view["state"], view["count"], view["first"], view["days"]) == ("ok", 0, None, 0.0)
    assert room(store, 100 * MB).health() == []


# -- the default limit -------------------------------------------------------------------------


def disk(monkeypatch, total):
    monkeypatch.setattr(logroom.shutil, "disk_usage", lambda path: SimpleNamespace(total=total))


@pytest.mark.parametrize(
    ("total", "limit"), [(16e9, 1.6e9), (32e9, 3.2e9), (128e9, 4e9), (4e12, 4e9)]
)
def test_the_default_suits_the_disk(store, monkeypatch, total, limit):
    disk(monkeypatch, total)
    r = LogRoom(store)
    assert r.limit == limit and not r.chosen
    assert r.view(NOW)["default"] is True


def test_the_default_without_a_disk_to_ask(store, monkeypatch):
    def broken(path):
        raise OSError("gone")

    monkeypatch.setattr(logroom.shutil, "disk_usage", broken)
    assert LogRoom(store).limit == logroom.MAX_BYTES
    memory = Store(":memory:")
    assert LogRoom(memory).limit == storecare.MEMORY_BYTES
    assert LogRoom(memory).view(NOW)["state"] == "ok"
    memory.close()


def small_default(store, monkeypatch, part, clock=None):
    disk(monkeypatch, store.own_room()["bytes"] * part * 10)
    return room(store, None, clock=clock)


def test_an_update_deletes_nothing_for_a_week(store, monkeypatch):
    fill(store, 1000)
    r = small_default(store, monkeypatch, 0.5)
    assert state(r) == "grace"  # also before the first turn
    assert turns(r) == 0
    view = r.view(NOW)
    assert view["state"] == "grace" and "default limit" in view["advice"]
    assert time.strftime("%Y-%m-%d", time.localtime(NOW + GRACE_DAYS * DAY)) in view["advice"]
    # The week is counted from the first look, also when the service starts again.
    again = room(store, None)
    assert turns(again, NOW + (GRACE_DAYS - 1) * DAY) == 0
    assert turns(again, NOW + (GRACE_DAYS + 0.1) * DAY) > 0
    assert again.view(NOW + 8 * DAY)["state"] == "full"


def test_a_limit_in_the_stations_file_counts_at_once(store):
    fill(store, 1000)
    assert turns(room(store, store.own_room()["bytes"] // 2)) > 0


def test_a_box_that_grows_over_the_default_gets_no_week(store, monkeypatch):
    fill(store, 500)
    r = small_default(store, monkeypatch, 1.5)
    assert turns(r) == 0
    fill(store, 1000, first=500)
    assert turns(r) > 0


def test_a_wrong_clock_neither_ends_the_week_nor_makes_it_a_century(store, monkeypatch):
    fill(store, 1000)
    r = small_default(store, monkeypatch, 0.5)
    assert turns(r, 0.0) == 0  # a Pi without a clock begins in 1970
    assert turns(r, NOW) == 0
    assert turns(r, NOW + 6 * DAY) == 0
    store.set_meta(logroom.FROM, str(NOW + 1e9))  # written by a clock that ran ahead
    assert turns(r, NOW) == 0
    assert turns(r, NOW + 8 * DAY) > 0
    store.set_meta(logroom.FROM, "rubbish")
    assert state(r) in ("ok", "grace", "full", "filling")


# -- runs and recordings that refer to messages ----------------------------------------------


def replay(store, started, n, state_="done", path="/x.sigmf-meta"):
    run = store.start_run("replay", "pagers", path, {}, started)
    rows = [
        ("pagers@replay", {"message": f"page{i} {words(50, i)}", "t": i * 0.1, "freq_hz": 1.4e8},
         started + i / 100, "multimon")
        for i in range(n)
    ]  # fmt: skip
    store.add_many(rows, run_id=run)
    store.end_run(run, state_, {"kinds": {"pager": n} if n else {}, "capture_s": 10})
    return run


def test_a_run_stays_and_says_that_it_is_not_whole(store):
    old = replay(store, NOW - 9 * DAY, 100)
    nothing = replay(store, NOW - 9 * DAY, 0)
    fill(store, 2000, start=NOW - 8 * DAY)
    whole = replay(store, NOW, 5)
    assert [store.run(r)["deleted_to"] for r in (old, nothing, whole)] == [None] * 3
    turns(room(store, store.own_room()["bytes"] // 2))
    left = store.run(old)
    assert left["messages"] == 0 and left["stats"]["kinds"] == {"pager": 100}
    assert NOW - 9 * DAY < left["deleted_to"] < NOW
    assert store.run_messages(old) == []
    assert store.run(nothing)["deleted_to"] is None  # it decoded nothing: nothing is missing
    assert store.run(whole)["deleted_to"] is None and store.run(whole)["messages"] == 5
    assert {r["id"]: bool(r["deleted_to"]) for r in store.runs()} == {
        old: True, nothing: False, whole: False,
    }  # fmt: skip


def test_the_age_limit_marks_runs_as_well(store):
    old = store.start_run("live", "pagers", "rtl", {}, NOW - 40 * DAY)
    new = store.start_run("live", "pagers", "rtl", {}, NOW - 5 * DAY)
    fill(store, 5, start=NOW - 40 * DAY, run_id=old)
    fill(store, 5, start=NOW - 5 * DAY, run_id=new)
    assert store.run(old)["deleted_to"] is None
    assert store.purge(NOW - 30 * DAY) == 5
    assert store.run(old)["deleted_to"] == NOW - 40 * DAY + 4 * 60
    assert store.run(new)["deleted_to"] is None


def test_runs_without_messages_go_after_a_year(store):
    def run(days, messages=0, state_="stopped"):
        run_id = store.start_run("live", "pagers", "rtl", {}, NOW - days * DAY)
        fill(store, messages, start=NOW - days * DAY, run_id=run_id)
        if state_ != "running":
            store.end_run(run_id, state_)
        store._db.execute("UPDATE runs SET ended = started + 60 WHERE ended IS NOT NULL")
        return run_id

    old, heard = run(500), run(500, messages=3)
    on = run(500, state_="running")  # a station that has been on for longer than a year
    unended = run(500, state_="interrupted")
    young, newest = run(300), run(600)
    left = lambda: {r["id"] for r in store.runs()}  # noqa: E731
    StoreExtension(store, retention_days=None).purge(NOW)  # keep everything
    assert left() == {old, heard, on, unended, young, newest}
    StoreExtension(store, retention_days=550).purge(NOW)  # messages are kept for longer
    assert left() == {old, heard, on, unended, young, newest}
    StoreExtension(store, retention_days=450).purge(NOW)  # its messages go in the same turn
    assert left() == {on, young, newest}  # the number of the newest is not given again
    assert run(1) == newest + 1
    StoreExtension(store, retention_days=30).purge(NOW)
    assert left() == {on, young, newest + 1}


def test_many_old_runs_go_in_steps(store):
    for _ in range(7):
        store.end_run(store.start_run("live", "a", "rtl", {}, NOW - 500 * DAY), "done")
    store._db.execute("UPDATE runs SET ended = started")
    assert [store.drop_old_runs(NOW - 400 * DAY, 4) for _ in range(3)] == [4, 2, 0]


def test_annotations_of_a_run_that_is_not_whole_stay(store, tmp_path, monkeypatch):
    """Writing them again replaces those of the run: with no decodes left that took all away."""
    written = []
    monkeypatch.setattr(workbench, "write_annotations", lambda c, anns, who: written.append(anns))
    run = replay(store, NOW - 9 * DAY, 20)
    capture = {"path": "/x.sigmf-meta", "frequency": 1.4e8, "sample_rate": 1e6, "seconds": 10}
    workbench.annotate_from_run(capture, store, run)
    assert len(written) == 1
    fill(store, 2000, start=NOW - 8 * DAY)
    turns(room(store, store.own_room()["bytes"] // 2))
    with pytest.raises(workbench.WorkbenchError, match="replay the recording again"):
        workbench.annotate_from_run(capture, store, run)
    assert len(written) == 1
    workbench.remove_run_annotations(capture, run)  # still possible
    assert written[1:] == [[]]


def test_two_live_runs_are_compared_for_the_time_the_log_has(store):
    a, b = (store.start_run("live", s, "rtl", {}, NOW - 9 * DAY) for s in ("a", "b"))
    for run in (a, b):
        fill(store, 1000, start=NOW - 9 * DAY, run_id=run)
        store.end_run(run, "stopped")
        store._db.execute("UPDATE runs SET ended = ? WHERE id = ?", (NOW, run))
    # Deleted by time, so of both alike; the last step may end between two of one time.
    turns(room(store, store.own_room()["bytes"] // 2))

    def compare():
        return workbench.compare_runs(
            store.run(a), store.run_messages(a), store.run(b), store.run_messages(b)
        )

    res = compare()
    assert 300 < res["common"] < 700 and res["only_a"] == 0 and res["only_b"] <= 1
    gone = res["a"]["deleted_to"]
    assert res["overlap_s"] == pytest.approx(NOW - gone, abs=1)
    assert res["a"]["per_minute"] == pytest.approx(res["common"] / (NOW - gone) * 60, rel=0.1)
    assert "no longer in the message log" in workbench.compare_text(res)


# -- settings, System page, health check, command line ------------------------------------------


def test_the_limit_can_be_set(example_config_path, tmp_path):
    m = make_manager(example_config_path, tmp_path)
    conf = SimpleNamespace(sections={"store": {"max_mb": 250}})
    args = SimpleNamespace(db=str(tmp_path / "m.db"))
    ext = make_extension(args, conf, m)
    assert ext.room.limit == 250 * MB and ext.room.chosen and ext.room.days == 30
    ext.store.close()
    conf.sections["store"] = {}
    ext = make_extension(args, conf, m)
    assert not ext.room.chosen and 0 < ext.room.limit <= logroom.MAX_BYTES
    ext.store.close()
    for bad in (0, 9, "much", True, -5, float("nan"), float("inf"), 1e9, [1]):
        conf.sections["store"] = {"max_mb": bad}
        with pytest.raises(ValueError, match="max_mb must be a number of megabytes from 10"):
            make_extension(args, conf, m)


@pytest.mark.parametrize("line", ["max_mb: 1", "boxes_max_mb: much"])
def test_check_finds_a_wrong_limit(tmp_path, line):
    path = tmp_path / "stations.yaml"
    path.write_text(f"devices: {{}}\nstations: {{}}\nstore: {{{line}}}\n")
    out = io.StringIO()
    assert main(["--config", str(path), "check"], out) == 2
    assert line.split(":")[0] in out.getvalue()


@contextlib.contextmanager
def served(example_config_path, tmp_path, limit):
    m = make_manager(example_config_path, tmp_path)
    ext = StoreExtension(Store(tmp_path / "m.db"), poll_interval=3600)
    ext.room = room(ext.store, limit)
    ext.attach(m)
    args = SimpleNamespace(
        simulate="demo", allow_edit=False, config=str(example_config_path), db=None,
        data_dir=str(tmp_path), backup_dir=str(tmp_path), archive_dir=None,
    )  # fmt: skip
    extensions = [ext, SystemExtension(args, m.config, m)]
    app = create_app(m, autostart=False, health_interval=3600, extensions=extensions)
    with TestClient(app) as client:
        yield m, ext, client


def test_the_system_page_and_the_health_check_say_it(example_config_path, tmp_path):
    with served(example_config_path, tmp_path, 3 * MB) as (m, ext, client):
        assert client.get("/api/system/storage").json()["messages"]["state"] == "ok"
        assert not [r for r in health.check(m) if r.check == "message log size"]
        fill(ext.store, 1000, start=time.time() - 1000 * 60)
        ext.room.limit = int(ext.store.own_room()["bytes"] * 1.3)
        view = ext.room.view()
        assert view["state"] == "filling"
        [found] = [r for r in health.check(m) if r.check == "message log size"]
        assert found.status == "WARN" and found.detail == view["advice"]


def test_stats_on_the_command_line_say_the_size(store, tmp_path):
    fill(store, 100)
    out = io.StringIO()
    assert main(["messages", "stats", "--db", str(tmp_path / "m.db")], out) == 0
    assert "MB in " in out.getvalue() and out.getvalue().endswith("100 messages\n")

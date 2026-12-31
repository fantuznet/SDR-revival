"""The message log of paired boxes in this box's own store (sdrbox/fleetlog.py):
several boxes in one process, each with its own app and database, and broken ones."""

import contextlib
import csv
import io
import json
import math
import random
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st
from sdrbox.cli import main
from sdrbox.editor import StationsFile
from sdrbox.remotes import Remote
from sdrbox.store import ALL_BOXES, Store, StoreExtension
from sdrbox.web import create_app
from test_fleet import KEY, REPORT, TOKEN, make_manager

from sdrbox import fleet, fleetdemo, fleetlog, fleetnode, remotes
from sdrbox import store as store_mod

NOW = 1_800_000_000.0
DAY = 86400.0
ISM = {"model": "Acurite-Tower", "id": 1234, "temperature_C": 4.5}


class Box:
    """One sdrbox: its manager, its store, its app, and a fleet when it has others."""

    def __init__(self, name, folder, example_config_path, now, role="view+messages"):
        self.folder = folder / name
        self.folder.mkdir()
        self.now = now
        self.manager = make_manager(example_config_path, self.folder)
        self.key_file = self.folder / "fleet.key"
        self.share(role)
        self.fleet = fleet.Fleet(
            [], fleetnode.Reporter(self.manager), make_asker=self.asker, clock=lambda: now[0]
        )
        self.others: dict[str, Box] = {}
        self.asked: list[str] = []
        self.up = True
        self.open("messages.db")

    def open(self, name):
        """Start sdrbox with this database."""
        self.path = self.folder / name
        store = StoreExtension(Store(self.path), poll_interval=3600)
        ext = fleet.FleetExtension(self.fleet, fleetnode.Grant(self.key_file))
        self.app = create_app(
            self.manager,
            autostart=False,
            health_interval=3600,
            extensions=[store, ext],
            token=TOKEN,
        )
        store.attach(self.manager)
        self.store, self.store_ext = store.store, store
        # Not entered as a context: its background threads stay off.
        self.client = TestClient(self.app, headers={"X-Sdrbox": "1"})

    def share(self, role):
        self.key_file.write_text(f"{role}:{KEY}")

    def hear(self, n, start=None, station="ism", **data):
        """`n` decodes, one a second."""
        start = self.now[0] - n if start is None else start
        return self.store.add_many(
            [(station, {**ISM, "n": i, **data}, start + i, "rtl_433") for i in range(n)]
        )

    def asker(self, remote):
        def ask(method, path, timeout):
            other = self.others[remote.name]
            other.asked.append(path)
            if not other.up:
                return 0, b"no route to host"
            r = other.client.request(method, path, headers={"Authorization": f"Bearer {KEY}"})
            return r.status_code, r.content

        return ask

    def watch(self, **others):
        self.others = others
        self.fleet.use([Remote(n, n, key_file="/k", messages=True) for n in others])
        return self

    def turn(self, times=1):
        """Every other box is asked `times` times, ten seconds apart."""
        for _ in range(times):
            self.now[0] += 10
            for w in self.fleet._watchers.values():
                w.log.tick = lambda: self.now[0]
                w.look()

    def view(self, name):
        return self.fleet._watchers[name].log.view

    def of(self, name, **more):
        """What is kept here of another box, oldest first."""
        items = self.store.search(box=name, limit=store_mod.MAX_LIMIT, **more)["items"]
        return items[::-1]

    def close(self):
        self.store.close()


@pytest.fixture
def boxes(example_config_path, tmp_path, monkeypatch):
    """Makes boxes whose clocks all show the same made-up time."""
    now = [NOW]
    monkeypatch.setattr(fleetnode.time, "time", lambda: now[0])
    made = []

    def make(name, **more):
        made.append(Box(name, tmp_path, example_config_path, now, **more))
        return made[-1]

    make.now = now
    yield make
    for b in made:
        b.close()


# -- several boxes --------------------------------------------------------------------------


def test_the_messages_of_two_boxes_are_kept_beside_the_own_ones(boxes):
    attic, garden, main_box = boxes("attic"), boxes("garden"), boxes("main")
    attic.hear(3)
    garden.hear(2, station="shed", model="Rain")
    main_box.hear(4)
    main_box.watch(attic=attic, garden=garden).turn()
    assert [(m["box"], m["station"]) for m in main_box.of("garden")] == [("garden", "shed")] * 2
    kept = main_box.of("attic")
    assert [m["time"] for m in kept] == [NOW - 3, NOW - 2, NOW - 1]  # when the attic received them
    assert kept[0]["data"] == {**ISM, "n": 0} and kept[0]["ident"] == "1234"
    assert main_box.view("attic").state == "on" and main_box.view("attic").behind == 0
    # Only what is new comes after that, once.
    attic.hear(2, NOW + 1)
    main_box.turn(3)
    assert [m["time"] for m in main_box.of("attic")][3:] == [NOW + 1, NOW + 2]
    # And the own ones are what they were.
    assert main_box.store.count() == 4 == main_box.store.search()["total"]
    assert main_box.store.search(box=ALL_BOXES)["total"] == 11
    row = next(b for b in main_box.fleet.page()["boxes"] if b["name"] == "attic")
    assert row["messages"] == {
        "keep": True, "state": "on", "message": "", "behind": 0, "left_out": 0,
        "count": 5, "last": NOW + 2,
    }  # fmt: skip


def test_boxes_that_watch_each_other_hand_out_only_their_own(boxes):
    """No message goes round in a circle, or on to a third box."""
    a, b, c = boxes("a"), boxes("b"), boxes("c")
    heard = []
    for box in (a, b, c):
        box.manager.subscribe("message", lambda **event: heard.append(event))
        box.manager.subscribe("decoded", lambda **event: heard.append(event))
    a.hear(3)
    b.hear(1)
    a.watch(b=b)
    b.watch(a=a)
    c.watch(b=b)
    for _ in range(4):
        for box in (a, b, c):
            box.turn()
    assert {n: k["count"] for n, k in a.store.boxes().items()} == {"b": 1}
    assert {n: k["count"] for n, k in b.store.boxes().items()} == {"a": 3}
    assert {n: k["count"] for n, k in c.store.boxes().items()} == {"b": 1}  # not a's
    assert [box.store.count() for box in (a, b, c)] == [3, 1, 0]
    assert heard == []  # no event: no rule, alert, MQTT or live feed hears of them
    report = c.client.get("/api/fleet/box", headers={"Authorization": f"Bearer {KEY}"}).json()
    assert report["decodes"] == [] and report["hour"] == 0


def test_off_until_wanted_and_kept_after_it_is_stopped(boxes, tmp_path):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(3)
    stations = tmp_path / "stations.yaml"
    entry = {"host": "attic", "key_file": str(tmp_path / "attic.key"), "radios": False}
    stations.write_text("# the hall\nremotes:\n  lender: {host: x}\ndevices: {}\nstations: {}\n")
    StationsFile(stations, tmp_path).set_remote("attic", entry)
    before = stations.read_text()
    f = main_box.fleet
    main_box.others = {"attic": attic}
    f.config_path = stations
    f.reread()
    client = main_box.client
    client.headers["Authorization"] = f"Bearer {TOKEN}"
    main_box.turn(2)
    assert main_box.store.boxes() == {} and not any("messages" in p for p in attic.asked)
    # Without --allow-edit the page says what to do instead.
    assert client.post("/api/fleet/boxes/attic/messages/keep").status_code == 409
    assert "--allow-edit" in client.get("/api/fleet").json()["fixed"]
    f.stations = StationsFile(stations, tmp_path)
    assert client.get("/api/fleet").json()["fixed"] is None
    watcher = f._watchers["attic"]
    assert client.post("/api/fleet/boxes/attic/messages/keep").json() == {"ok": True}
    assert stations.read_text() == before.replace("radios: false", "radios: false, messages: true")
    assert f._watchers["attic"] is watcher  # what is known of it stays on the page
    assert watcher.view().state == "up"
    main_box.turn()
    assert len(main_box.of("attic")) == 3
    assert client.post("/api/fleet/boxes/attic/messages/stop").status_code == 200
    assert stations.read_text() == before
    attic.hear(1, NOW + 15)
    main_box.turn(2)
    assert len(main_box.of("attic")) == 3 and main_box.view("attic").state == "off"
    client.post("/api/fleet/boxes/attic/messages/keep")
    main_box.turn()
    assert len(main_box.of("attic")) == 4  # from where it stopped
    assert client.post("/api/fleet/boxes/nope/messages/keep").status_code == 404
    assert client.post("/api/fleet/boxes/lender/messages/keep").status_code == 404
    assert client.post("/api/fleet/boxes/attic/messages/burn").status_code == 404


def test_the_stations_file_says_true_or_false():
    (r,) = remotes.parse({"a": {"host": "h", "messages": True}})
    assert r.messages is True and remotes.parse({"a": "h"})[0].messages is False
    with pytest.raises(ValueError, match="messages must be true or false"):
        remotes.parse({"a": {"host": "h", "messages": "yes"}})


# -- the other box decides --------------------------------------------------------------------


def test_only_a_key_that_may_read_the_log_gets_it(boxes):
    attic, main_box = boxes("attic", role="view"), boxes("main")
    attic.hear(2)
    head = {"Authorization": f"Bearer {KEY}"}
    path = fleetnode.MESSAGES_PATH
    assert attic.client.get(path).status_code == 401
    for role in fleetnode.ROLES:
        attic.share(role)
        r = attic.client.get(path, headers=head)
        assert r.status_code == (200 if "messages" in role else 403), role
        if "messages" not in role:
            want = fleetnode.RECORD_ONLY if role == "record" else fleetnode.NO_MESSAGES
            assert r.json()["detail"] == want
        assert attic.client.post(path, headers=head).status_code in (401, 405)
    attic.share("view")
    main_box.watch(attic=attic).turn(2)
    assert main_box.view("attic").state == "refused"
    assert "share --messages" in main_box.view("attic").message
    assert not any(p.startswith(path) for p in attic.asked)  # its report says so already
    (warning,) = [r for r in main_box.fleet.health() if r.check == "messages"]
    assert (warning.device, warning.status) == ("box:attic", "WARN")
    attic.share("control+messages")  # at once, without pairing again
    main_box.turn()
    assert len(main_box.of("attic")) == 2
    assert not [r for r in main_box.fleet.health() if r.check == "messages"]


def test_an_older_box_goes_on_working_and_the_page_says_so():
    """Its report has no word about messages, and it has no route for them."""
    asked = []

    def ask(method, path, timeout):
        asked.append(path)
        return (200, json.dumps(REPORT).encode()) if path == fleet.REPORT_PATH else (404, b"{}")

    manager = SimpleNamespace(message_store=Store(":memory:"))
    f = fleet.Fleet(
        [Remote("attic", "h", key_file="/k", messages=True)], SimpleNamespace(manager=manager),
        make_asker=lambda r: ask, clock=lambda: 1000.0,
    )  # fmt: skip
    w = f._watchers["attic"]
    w.look()
    assert (w.view().state, w.log.view.state, w.log.view.message) == ("up", "old", fleetlog.TOO_OLD)
    assert asked == [fleet.REPORT_PATH]
    # Also when only the route is missing.
    assert fleetlog.refusal(404, b"{}") == fleetlog.TOO_OLD
    # And a box here that keeps no messages itself.
    manager.message_store = None
    w.look()
    assert w.log.view.state == "nostore"


def test_a_page_is_bounded_and_the_question_is_checked(boxes):
    attic = boxes("attic")
    attic.hear(700)
    head = {"Authorization": f"Bearer {KEY}"}

    def ask(**params):
        return attic.client.get(fleetnode.MESSAGES_PATH, headers=head, params=params)

    page = ask().json()
    assert len(page["messages"]) == fleetnode.MAX_PAGE_ROWS and page["anew"] is True
    assert (page["after"], page["at"], page["newest"]) == (500, NOW - 200 - 1, 700)
    assert set(page["messages"][0]) == {
        "id", "time", "station", "kind", "ident", "label", "data",
    }  # fmt: skip
    for bad in ({"after": -1}, {"after": 2**70}, {"after": "x"}, {"limit": 0}, {"limit": 501},
                {"since": "nan"}, {"at": "inf"}, {"source": "x" * 81}):  # fmt: skip
        assert ask(**bad).status_code == 422, bad
    # Long messages: fewer on a page, and none so long that it fills one.
    attic.store.add_many([("x", {"t": "y" * 7000}, NOW + i, None) for i in range(200)])
    attic.store.add("x", {"t": "z" * 100_000}, NOW + 300)
    mine = {"source": page["source"], "after": 700, "at": repr(NOW - 1)}
    big = ask(**mine)
    assert big.json()["anew"] is False and 60 < len(big.json()["messages"]) < 100
    assert len(big.content) <= fleetnode.MAX_PAGE_BYTES + 1000
    assert big.json()["after"] == big.json()["messages"][-1]["id"] < big.json()["newest"]
    last = ask(**{**mine, "after": 900, "at": repr(NOW + 199)}).json()["messages"]
    assert len(last) == 1 and "too long" in last[0]["data"]["left_out"]
    attic.manager.message_store = None
    assert ask().status_code == 409


def test_what_json_cannot_say_does_not_stop_the_log(boxes):
    """A decoder may print NaN or half a character; the page that holds it still goes out."""
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(1)
    deep = {"a": 1}
    for _ in range(200):
        deep = {"a": deep}
    for i, data in enumerate(({"t": math.nan}, {"t": ["\ud800"]}, {"t": deep})):
        attic.store.add("ism", data, NOW - i)
    attic.hear(1, NOW)
    main_box.watch(attic=attic).turn()
    said = [m["data"].get("left_out") for m in main_box.of("attic")]
    assert sorted(said, key=str) == [None, None, *["not readable"] * 3]
    main_box.client.headers["Authorization"] = f"Bearer {TOKEN}"
    assert main_box.client.get("/api/messages?box=attic").json()["total"] == 5


def test_replayed_recordings_stay_where_they_are(boxes):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(1)
    run = attic.store.start_run("replay", "ism", "old.sigmf", {})
    attic.store.add_many([("ism", ISM, NOW - 50 + i, "rtl_433") for i in range(40)], run_id=run)
    attic.hear(1, NOW)
    main_box.watch(attic=attic).turn()
    assert [m["time"] for m in main_box.of("attic")] == [NOW - 1, NOW]


# -- nothing lost, nothing twice ---------------------------------------------------------------


def everything(main_box):
    """What was kept of the attic, as (time, number), and nothing twice."""
    got = [(m["time"], m["data"]["n"]) for m in main_box.of("attic")]
    assert len(got) == len(set(got))
    return got


def test_a_new_database_on_the_other_box(boxes):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(5)
    main_box.watch(attic=attic).turn()
    attic.close()
    attic.open("new.db")  # row numbers begin again at 1
    attic.hear(8, NOW + 20)
    main_box.now[0] = NOW + 40
    main_box.turn(2)
    got = everything(main_box)
    assert got == [(NOW - 5 + i, i) for i in range(5)] + [(NOW + 20 + i, i) for i in range(8)]


@pytest.mark.parametrize("after", [2, 40])
def test_a_restored_backup_on_the_other_box(boxes, after):
    """The same database, but its last rows are gone and new ones got their numbers:
    fewer than before, or more."""
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(10, NOW - 100)
    attic.close()
    shutil.copy(attic.path, attic.folder / "backup.db")
    attic.open("messages.db")
    attic.hear(20, NOW - 60)
    main_box.watch(attic=attic).turn()
    assert len(main_box.of("attic")) == 30
    attic.close()
    attic.open("backup.db")
    attic.hear(after, NOW + 20)
    main_box.now[0] = NOW + 80
    main_box.turn(2)
    got = everything(main_box)
    assert len(got) == 30 + after and got[-1] == (NOW + 20 + after - 1, after - 1)


def test_a_database_emptied_by_age_counts_its_rows_anew(boxes):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(6)
    main_box.watch(attic=attic).turn()
    attic.store.purge(NOW)
    main_box.turn()
    assert main_box.view("attic").state == "on"
    main_box.now[0] = NOW + 3600
    ids = attic.hear(3, NOW + 3500)
    assert ids == [1, 2, 3]
    main_box.turn()
    assert len(everything(main_box)) == 9
    # Some gone, others not: the numbers go on.
    attic.store.purge(NOW + 3502)
    attic.hear(1, NOW + 3600)
    main_box.turn()
    assert len(everything(main_box)) == 10
    assert main_box.view("attic").state == "on"


def test_which_cursor_still_means_something(tmp_path):
    a, b = Store(tmp_path / "a.db"), Store(tmp_path / "b.db")
    for s in (a, b):  # two databases with the same numbers and times
        s.add_many([("ism", ISM, NOW + i, None) for i in range(10)])
    me = a.follow("", 0, None, 0.0, 1)["source"]
    assert me and me != b.follow("", 0, None, 0.0, 1)["source"]

    def next_id(store, after, at, since=0.0):
        page = store.follow(me, after, at, since, 1)
        return page["anew"], page["rows"][0]["id"] if page["rows"] else None

    assert next_id(a, 5, NOW + 4) == (False, 6)
    assert next_id(b, 5, NOW + 4) == (True, 1)  # another database: all of the hour before
    assert next_id(a, 5, NOW + 3) == (True, 1)  # another message has this number now
    assert next_id(a, 5, None) == (True, 1) and next_id(a, 11, NOW + 4) == (True, 1)
    assert next_id(a, 5, NOW + 4, since=NOW + 8) == (False, 9)  # skips what is too old
    assert next_id(a, 10, NOW + 9) == (False, None)
    # Row 5 is gone. The rows before it are older: it was deleted. Far newer: renumbered.
    a._db.execute("DELETE FROM messages WHERE id = 5")
    assert next_id(a, 5, NOW + 4) == (False, 6)
    assert next_id(a, 5, NOW - 5000) == (True, 1)
    a.close()
    b.close()


def test_an_older_copy_of_this_box_fetches_the_rest_again(boxes):
    """Where to go on is stored with the messages: both come back from a backup."""
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(5)
    main_box.watch(attic=attic).turn()
    main_box.close()
    shutil.copy(main_box.path, main_box.folder / "backup.db")
    main_box.open("messages.db")
    attic.hear(5, NOW + 5)
    main_box.turn()
    main_box.close()
    main_box.open("backup.db")
    assert len(main_box.of("attic")) == 5
    main_box.turn()
    assert len(everything(main_box)) == 10


def test_a_message_and_the_place_to_go_on_are_stored_together(tmp_path):
    store = Store(tmp_path / "m.db")
    row = {"time": NOW, "station": "a", "kind": "ism", "ident": None, "label": None, "data": ISM}
    assert store.add_from_box("attic", [row, row], "db1", 7, NOW) == 1  # the same one twice
    with pytest.raises(KeyError):
        store.add_from_box("attic", [{**row, "time": NOW + 1}, {"time": 1}], "db1", 9, NOW + 1)
    assert store.box_cursor("attic") == ("db1", 7, NOW) and store.boxes()["attic"]["count"] == 1
    assert store.box_cursor("garden") == ("", 0, None)
    store.add_from_box("attic", [], "db1", 0, None)
    assert store.box_cursor("attic") == ("db1", 0, NOW)  # the time stays known
    store.close()


# -- away, behind, and too much ------------------------------------------------------------------


def test_catching_up_after_an_absence_takes_turns(boxes):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(1)
    main_box.watch(attic=attic).turn()
    attic.up = False
    main_box.turn(3)
    assert not any(p.startswith(fleetnode.MESSAGES_PATH) for p in attic.asked[-3:])
    # Nine days later: the last week comes, a page per report, the newest at the end.
    old = attic.hear(50, NOW + DAY)
    main_box.now[0] = NOW + 9 * DAY
    attic.hear(1200, NOW + 9 * DAY - 1200)
    attic.up = True
    sizes = []
    for _ in range(4):
        main_box.turn()
        sizes.append(main_box.store.boxes()["attic"]["count"] - 1)
        view = main_box.view("attic")
        assert view.state == ("behind" if sizes[-1] < 1200 else "on")
        assert view.behind == 1200 - sizes[-1]
    assert sizes == [500, 1000, 1200, 1200] and len(old) == 50
    assert main_box.fleet._watchers["attic"].view().state == "up"


def test_only_so_many_messages_a_minute(boxes, monkeypatch):
    monkeypatch.setattr(fleetlog, "PER_MINUTE", 60)
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(500)
    main_box.watch(attic=attic)
    main_box.turn()
    counts = [main_box.store.boxes()["attic"]["count"]]
    for _ in range(6):
        main_box.turn()
        counts.append(main_box.store.boxes()["attic"]["count"])
    assert counts == [60, 70, 80, 90, 100, 110, 120]
    # A click on Start makes a report come at once, but no more messages.
    for w in main_box.fleet._watchers.values():
        for _ in range(5):
            w.look()
    assert main_box.store.boxes()["attic"]["count"] == 120


def test_the_other_boxes_have_a_share_and_the_loudest_loses_first(boxes):
    quiet, loud, main_box = boxes("quiet"), boxes("loud"), boxes("main")
    main_box.hear(30)
    quiet.hear(20, NOW - 5000)
    loud.hear(900)
    main_box.store.box_bytes = 150_000
    main_box.watch(quiet=quiet, loud=loud).turn(3)
    kept = main_box.store.boxes()
    assert sum(k["bytes"] for k in kept.values()) <= 150_000
    assert kept["quiet"]["count"] == 20 and 100 < kept["loud"]["count"] < 900
    assert main_box.of("loud")[-1]["time"] == NOW - 1  # the oldest went
    assert main_box.store.count() == 30
    size = main_box.store._db.execute("SELECT sum(size) FROM box_messages WHERE box = 'loud'")
    assert size.fetchone()[0] == kept["loud"]["bytes"]
    # A lower limit in the stations file works also without new messages.
    main_box.store.box_bytes = 5000
    main_box.store_ext.purge(NOW + 60)
    assert sum(k["bytes"] for k in main_box.store.boxes().values()) <= 5000
    assert index_matches(main_box.store)


def stored(n, data):
    return {"time": NOW + n, "station": "s", "kind": "ism", "ident": None, "label": None,
            "data": data}  # fmt: skip


def test_the_limit_holds_on_the_disk_too(tmp_path):
    """Long messages full of words are the dearest: each word goes into the search index."""
    rnd, store, n = random.Random(1), Store(tmp_path / "m.db"), 0
    store.box_bytes = limit = 3_000_000
    for _ in range(40):
        words = [" ".join(f"{rnd.getrandbits(24):x}" for _ in range(1000)) for _ in range(20)]
        rows = [stored(n := n + 1, {"text": text}) for text in words]
        store.add_from_box("attic", rows, "db", n, NOW)
        store.trim_boxes()
    assert store.boxes()["attic"]["count"] > 50 and index_matches(store)
    store._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert (tmp_path / "m.db").stat().st_size < 2.5 * limit  # it was five times as much
    store.close()


def test_long_searches_do_not_hold_up_the_live_status(tmp_path):
    store = Store(tmp_path / "m.db")
    store.add_from_box("attic", [stored(1, {"n": 1})], "db", 1, NOW)
    ext, said = StoreExtension(store), []
    asks = threading.Thread(target=lambda: said.append(ext.status()), daemon=True)
    with contextlib.ExitStack() as searches:
        for _ in range(store_mod.READERS):
            searches.enter_context(store._reading())
        asks.start()
        asks.join(5)
        assert said and said[0]["boxes"] == {"attic": 1}
    asks.join()
    store.close()


def test_a_deletion_while_another_process_writes(tmp_path):
    store, other = Store(tmp_path / "m.db"), Store(tmp_path / "m.db")
    store.add_from_box("attic", [stored(n, {"n": n}) for n in range(20)], "db", 20, NOW)
    writer = threading.Thread(target=other.add, args=("ism", {"n": 1}))

    class Between:
        """The database, with the other process at work after the first look into it."""

        def __init__(self, db):
            self.db = db

        def execute(self, sql, *values):
            out = self.db.execute(sql, *values)
            if sql.startswith("SELECT box, count"):
                writer.start()
                writer.join(0.3)
            return out

        def __getattr__(self, name):
            return getattr(self.db, name)

    store._db = Between(store._db)
    assert store.purge(NOW + 100) == 20
    writer.join()
    assert store.boxes() == {} and store.count() == 1
    store.close()
    other.close()


def index_matches(store):
    def ids(sql):
        return {r[0] for r in store._db.execute(sql)}

    return not store.fts or (
        ids("SELECT rowid FROM box_messages_fts") == ids("SELECT id FROM box_messages")
        and ids("SELECT rowid FROM messages_fts") == ids("SELECT id FROM messages")
    )


def test_old_messages_of_other_boxes_go_with_the_own_ones(boxes):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(10, NOW - 10)
    main_box.hear(10, NOW - 10)
    main_box.watch(attic=attic).turn()
    main_box.store_ext.purge(NOW - 5 + 30 * DAY)  # retention_days: 30
    assert main_box.store.count() == 5 == main_box.store.boxes()["attic"]["count"]
    assert index_matches(main_box.store)
    # Nothing is fetched that would be deleted within the hour.
    main_box.store.box_days = 0.0001
    attic.hear(3, NOW - 500)
    main_box.turn()
    assert main_box.store.boxes()["attic"]["count"] == 5


def test_clocks_that_disagree_make_it_wait(boxes, monkeypatch):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(3)
    main_box.watch(attic=attic)
    ahead = [3600.0]
    monkeypatch.setattr(fleetnode.time, "time", lambda: boxes.now[0] + ahead[0])
    main_box.turn(2)
    assert main_box.view("attic").state == "clock" and main_box.of("attic") == []
    assert [r.check for r in main_box.fleet.health()] == ["fleet", "clock"]  # said once
    ahead[0] = 1.0
    main_box.turn(2)
    assert len(main_box.of("attic")) == 3


# -- a broken box ----------------------------------------------------------------------------------


def message(n=1, **more):
    return {"id": n, "time": NOW - 10 + n, "station": "ism", "kind": "ism", "ident": "7",
            "label": "Sensor", "data": {"n": n}, **more}  # fmt: skip


def page(*messages, **more):
    ids = [m["id"] for m in messages if isinstance(m, dict) and isinstance(m.get("id"), int)]
    last = max(ids, default=0)
    return {"source": "db1", "anew": False, "messages": list(messages), "after": last,
            "at": NOW, "newest": last, **more}  # fmt: skip


class Broken:
    """A box that answers questions about its messages with whatever it is told."""

    def __init__(self, tmp_path):
        self.now, self.said, self.asked = [NOW], None, 0
        self.store = Store(tmp_path / "m.db")
        self.log = fleetlog.BoxLog(
            "attic", lambda: self.store, lambda: self.now[0], lambda: self.now[0]
        )

    def ask(self, path):
        self.asked += 1
        said = self.said
        if isinstance(said, tuple):
            return said
        return 200, said if isinstance(said, bytes) else json.dumps(said).encode()

    def turn(self, said, wait=10.0):
        self.now[0] += wait
        self.said = said
        self.log.turn(self.ask, {"messages": True}, 0.0)
        return self.log.view

    def kept(self):
        return self.store.search(box="attic", limit=1000)["items"]


@pytest.fixture
def broken(tmp_path):
    b = Broken(tmp_path)
    yield b
    b.store.close()


@pytest.mark.parametrize(
    "said",
    [
        b"<html>", b"[]", b"[" * 100_000, b"\xff\xfe", b'{"messages": 5}', {}, page(source=None),
        page(source="a b"), page(source="x" * 99), page(source="other"),
        page(message(3), message(2)), page(message(2), message(2)), page(message(0)),
        page(message(5), after=4), page(message(5), newest=4), page(message(1), after=2**70),
        page(message(1), after=True), page(message(1), after="1"), page(5), page(message(id="x")),
        page(message(1.5)), page(*(message(n) for n in range(1, 502))), (500, b"oops"),
        (503, b'{"detail": "busy"}'), (0, b"timed out"), (200, b""),
    ],
)  # fmt: skip
def test_rubbish_stores_nothing_and_is_asked_less_and_less_often(broken, said):
    broken.store.add_from_box("attic", [], "db1", 0, NOW - 60)
    view = broken.turn(said)
    assert view.state == "error" and view.message and len(view.message) <= 200 and not view.problem
    broken.turn(said)
    assert broken.asked == 1  # not every ten seconds
    for _ in range(100):
        broken.turn(said, 60.0)
    assert 5 < broken.asked < 15 and broken.log.view.problem  # every quarter of an hour
    assert broken.kept() == [] and broken.store.box_cursor("attic") == ("db1", 0, NOW - 60)
    # It gets well again.
    broken.turn(page(message(1, time=broken.now[0])), fleetlog.BACKOFF_MAX)
    assert broken.log.view.state == "on" and len(broken.kept()) == 1 and not broken.log.view.fails


@pytest.mark.parametrize(
    "bad",
    [
        {"time": None}, {"time": "now"}, {"time": True}, {"time": math.nan}, {"time": -5},
        {"time": NOW + 4000}, {"time": 4e9}, {"time": 5.0}, {"time": NOW - 8 * DAY},
        {"station": None}, {"station": ["x"]}, {"data": None}, {"data": "text"}, {"data": [1]},
        {"data": {"x": "y" * 33_000}}, {"data": {"x": math.inf}}, {"data": {"x": "\ud800"}},
        {"data": {"x": json.loads("[" * 50 + "]" * 50)}},
    ],
)  # fmt: skip
def test_a_bad_message_is_left_out_and_the_log_goes_on(broken, bad):
    view = broken.turn(page(message(1), message(2, **bad), message(3), anew=True))
    assert (view.state, view.left_out) == ("on", 1)
    assert [m["data"]["n"] for m in broken.kept()] == [3, 1]
    assert broken.store.box_cursor("attic") == ("db1", 3, NOW)


def test_what_is_stored_is_bounded_text(broken):
    nasty = "<img src=x>\n\x00\u202e" + "z" * 5000
    broken.turn(page(message(1, station=nasty, kind="virus", ident=nasty, label=nasty),
                     message(2, station="", kind=["ism"], ident=5, label={"a": 1}), anew=True))  # fmt: skip
    second, first = broken.kept()
    assert (len(first["station"]), len(first["ident"]), len(first["label"])) == (80, 80, 200)
    assert first["station"].startswith("<img src=x> zz") and first["kind"] == "other"
    assert (second["station"], second["kind"]) == ("?", "other")
    assert second["ident"] is None and second["label"] is None


def test_a_box_that_always_begins_anew_or_counts_too_far(broken):
    """Whatever it says about its rows: bounded work, and nothing twice."""
    same = page(*(message(n) for n in range(1, 401)), anew=True, newest=2**62)
    for _ in range(30):
        broken.turn(same)
    assert len(broken.kept()) == 400 and broken.log.view.behind == 2**62 - 400
    assert broken.asked == 30
    # The largest row number, and then an honest box again.
    broken.turn(page(message(2**63 - 1), anew=True))
    assert broken.store.box_cursor("attic")[1] == 2**63 - 1
    assert broken.turn(page()).state == "error"  # row 0 cannot come after that one
    broken.turn(page(message(500), anew=True), 60)
    assert broken.store.box_cursor("attic")[1] == 500


@given(st.recursive(
    st.none() | st.booleans() | st.integers(-(2**70), 2**70) | st.floats() | st.text(max_size=8),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(
        st.sampled_from(["messages", "source", "anew", "after", "at", "newest", *message()]),
        inner, max_size=8),
    max_leaves=25,
))  # fmt: skip
def test_any_answer_becomes_a_page_or_an_error(raw):
    good = page(message(1), message(2))
    for said in (raw, {**good, **raw} if isinstance(raw, dict) else {**good, "messages": [raw]}):
        try:
            got = fleetlog.read_page(json.dumps(said).encode(), "db1", 0, 500, 0.0, NOW)
        except (ValueError, RecursionError):
            continue
        assert 0 <= got.after <= got.newest and len(got.rows) <= 500
        json.dumps(got.rows, allow_nan=False)


def test_a_full_disk_here_is_said_and_loses_nothing(broken, monkeypatch):
    def full(*args):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as m:
        m.setattr(broken.store, "add_from_box", full)
        view = broken.turn(page(message(1), anew=True))
    assert view.state == "error" and "disk is full" in view.message
    assert broken.turn(page(message(1), anew=True), 60).state == "on"
    assert len(broken.kept()) == 1


def test_a_bug_in_the_log_leaves_the_box_up(boxes, monkeypatch):
    attic, main_box = boxes("attic"), boxes("main")
    main_box.watch(attic=attic)
    monkeypatch.setattr(fleetlog, "read_page", lambda *a: {}["surprise"])
    main_box.turn()
    assert main_box.fleet._watchers["attic"].view().state == "up"
    assert "surprise" in main_box.view("attic").message


def test_storing_does_not_hold_up_a_click(boxes):
    """Start and Stop wait for a question, not for the messages to be stored."""
    attic, main_box = boxes("attic", role="control+messages"), boxes("main")
    attic.hear(1)
    main_box.watch(attic=attic)
    w = main_box.fleet._watchers["attic"]
    storing, go = threading.Event(), threading.Event()
    real = main_box.store.add_from_box

    def slow(*args):
        storing.set()
        assert go.wait(10)
        return real(*args)

    main_box.store.add_from_box = slow
    t = threading.Thread(target=w.look)
    t.start()
    assert storing.wait(10)
    try:
        assert w.act("explore", "start") == (200, "")
    finally:
        go.set()
        t.join(10)
    assert len(main_box.of("attic")) == 1


# -- who reads what ------------------------------------------------------------------------------


@pytest.fixture
def mixed(tmp_path):
    """A store with a few own messages and many of two other boxes."""
    s = Store(tmp_path / "mixed.db")
    aprs = {"src": "N0CALL-9", "info": "!4700.00N/00800.00E>"}
    s.add("adsb", {"hex": "4b1805", "flight": "OWN1"}, NOW, "readsb")
    s.add("vhf", aprs, NOW + 1, "direwolf")
    s.add("ism", ISM, NOW + 2, "rtl_433")
    for k, name in enumerate(("attic", "garden")):
        rows = [
            {"time": NOW + i + k / 10, "station": "adsb", "kind": kind, "ident": f"{name}-{i}",
             "label": f"{name} says {i}", "data": {"hex": "4b1805", "lat": 47.0, "lon": 8.0, "n": i}}
            for i, kind in enumerate(["adsb", "ais", "aprs", "pager", "ism", "acars", "other"] * 6)
        ]  # fmt: skip
        assert s.add_from_box(name, rows, "db", 42, NOW) == 42
    yield s
    s.close()


def test_every_reader_of_the_store_sees_the_own_messages_only(mixed):
    """A new reader has to be put here, and to say whether it wants the other boxes."""
    own = {
        "search": lambda: mixed.search()["total"],
        "search kinds": lambda: mixed.search(kind=",".join(store_mod.KINDS), since=NOW)["total"],
        "search text": lambda: mixed.search(q="4b1805")["total"] + 2,
        "count": mixed.count,
        "scan": lambda: len(mixed.scan(0, 10_000, store_mod.KINDS)[0]),
        "rows": lambda: sum(len(mixed.rows(k, 0)) for k in store_mod.KINDS),
        "idents": lambda: sum(len(mixed.idents(k, 0)) for k in store_mod.KINDS),
        "hourly": lambda: sum(h["n"] for h in mixed.hourly(0)),
        "stats": lambda: mixed.stats()["total"],
        "stats kinds": lambda: sum(k["count"] for k in mixed.stats()["kinds"].values()),
        "stats stations": lambda: sum(k["count"] for k in mixed.stats()["stations"].values()),
        "follow": lambda: len(mixed.follow("", 0, None, 0.0, 500)["rows"]),
        "csv": lambda: len(mixed.export_csv().splitlines()) - 1,
        "counts": lambda: sum(c["n"] for c in mixed.counts(0, NOW + 1e9)),
        "senders": lambda: sum(mixed.senders(k, 0, NOW + 1e9)["heard"] for k in store_mod.KINDS),
        "named": lambda: len(mixed.named("")),
        "named text": lambda: len(mixed.named("says")) + 3,
        "sender": lambda: sum(mixed.sender(*who)["count"] for who in mixed.named("")),
        "of_sender": lambda: sum(len([*mixed.of_sender(*w, 100)]) for w in mixed.named("")),
        "SQL of an older sdrbox or a script": lambda: mixed._db.execute(
            "SELECT count(*) FROM messages"
        ).fetchone()[0],
    }
    assert {name: read() for name, read in own.items()} == dict.fromkeys(own, 3)
    ids = [m[0] for m in mixed.scan(0, 10_000, store_mod.KINDS)[0]]
    assert mixed.ids_between(0, NOW + 1e9) == (min(ids), max(ids))
    assert mixed.beginning() == NOW
    while any([mixed.index_places(t) for t in ("messages", "box_messages")]):
        pass
    assert mixed.sender("ais", "garden-1") is None
    assert [mixed.hours_of(k, 0) for k in ("ais", "aprs")] == [[], [int(NOW // 3600)]]
    here = (46.0, 8.0)  # the other boxes' aircraft are one degree north of it
    assert mixed.farthest("adsb", 0, NOW + 1e9, here, 700) is None
    assert mixed.farthest("aprs", 0, NOW + 1e9, here, 700)["ident"] == "N0CALL-9"
    readers = {n for n in dir(Store) if not n.startswith("_")}
    assert readers == {
        "search", "count", "scan", "ids_between", "rows", "idents", "hourly", "stats", "follow", "export_csv",
        "iter_csv", "boxes", "box_cursor",  # the two above are for the Fleet page and fleetlog.py
        "run", "runs", "run_messages", "start_run", "end_run", "close_dangling_runs",  # own runs
        "drop_old_runs",  # own runs too (test_logroom.py)
        "add", "add_many", "add_from_box", "trim_boxes", "purge", "close", "writing",
        "counts", "beginning", "senders", "farthest",  # own messages, for the station report
        "named", "sender", "of_sender", "hours_of",  # own messages (senderhistory.py)
        "heard",  # own messages: is this station of ours silent (silence.py)
        "index_places", "places_known_from",  # of each table apart (test_places.py)
        "open_file", "shut",  # the database as a whole (test_storecare.py)
            "own_room", "drop_oldest", "tidy_search", "meta", "set_meta",  # own messages (test_logroom.py)
    }  # fmt: skip
    assert {n: k["count"] for n, k in mixed.stats()["boxes"].items()} == {"attic": 42, "garden": 42}


@pytest.mark.parametrize("fts", [True, False])
@pytest.mark.parametrize("newest", [5, 20_000])
def test_a_search_over_boxes_is_exact(tmp_path, monkeypatch, fts, newest):
    monkeypatch.setattr(store_mod, "NEWEST_ROWS", newest)
    s = Store(tmp_path / "m.db", fts=fts)
    words = ["alpha", "bravo", "charlie"]
    want = []
    for n in range(120):
        box = ["", "attic", "garden"][n % 3]
        t = NOW + (n * 37) % 50 + n / 1000
        data = {"model": words[n % 7 % 3], "id": n}
        if box:
            row = {
                "time": t,
                "station": "s",
                "kind": "ism",
                "ident": str(n),
                "label": "",
                "data": data,
            }
            s.add_from_box(box, [row], "db", n, t)
        else:
            s.add("s", data, t, "rtl_433")
        want.append((t, box, data["model"], n))
    want.sort(reverse=True)
    for box in (ALL_BOXES, "attic", "garden", "nobody"):
        for word in (None, "alpha", "charlie", "nothing"):
            for since in (None, NOW + 25):
                hits = [n for t, b, w, n in want
                        if box in (ALL_BOXES, b) and word in (None, w) and t >= (since or 0)]  # fmt: skip
                filters = {"q": word, "since": since, "box": box}
                for limit, offset in ((10, 0), (7, 9), (1000, 0), (0, 0), (5, 900)):
                    got = s.search(limit=limit, offset=offset, **filters)
                    assert got["total"] == len(hits), filters
                    assert [m["data"]["id"] for m in got["items"]] == hits[offset:][:limit]
                table = list(csv.reader(io.StringIO(s.export_csv(**filters))))
                assert table[0] == ["time", "station", "kind", "ident", "label", "data", "box"]
                assert [json.loads(r[5])["id"] for r in table[1:]] == hits
                assert all(r[6] == box or box == ALL_BOXES for r in table[1:])
    # The word for a box finds its messages too.
    assert s.search(q="garden", box=ALL_BOXES)["total"] == 40
    s.close()


def test_a_long_export_of_every_box_is_in_order(tmp_path, monkeypatch):
    s = Store(tmp_path / "m.db")
    s.add_many([("own", {"n": i}, NOW + i, None) for i in range(1500)])
    rows = [{"time": NOW + i + 0.5, "station": "far", "kind": "other", "ident": None, "label": None,
             "data": {"n": i}} for i in range(1500)]  # fmt: skip
    s.add_from_box("attic", rows, "db", 1500, NOW)
    table = list(csv.reader(io.StringIO(s.export_csv(box=ALL_BOXES))))[1:]
    assert len(table) == 3000 and table[:2] != table[2:4]
    assert [r[6] for r in table[:4]] == ["attic", "", "attic", ""]
    assert [r[0] for r in table] == sorted((r[0] for r in table), reverse=True)
    assert len(s.export_csv(box=ALL_BOXES, limit=1201).splitlines()) == 1202
    s.close()


def test_api_and_command_line_ask_by_box(boxes, tmp_path):
    attic, main_box = boxes("attic"), boxes("main")
    attic.hear(2, label="=cmd")
    main_box.hear(1)
    main_box.watch(attic=attic).turn()
    c = main_box.client
    c.headers["Authorization"] = f"Bearer {TOKEN}"
    own = c.get("/api/messages").json()
    assert own["total"] == 1 and "box" not in own["items"][0]
    assert c.get("/api/messages?box=").json()["total"] == 1
    everyone = c.get("/api/messages?box=*").json()
    assert everyone["total"] == 3
    assert sorted(m["box"] for m in everyone["items"]) == ["", "attic", "attic"]
    assert c.get("/api/messages?box=attic&kind=ism").json()["total"] == 2
    assert c.get("/api/messages?box=attic&kind=ais").json()["total"] == 0
    assert c.get("/api/messages/export.csv").text.splitlines()[0].endswith(",data")
    lines = c.get("/api/messages/export.csv?box=attic").text.splitlines()
    assert (
        lines[0].endswith(",data,box") and [ln.rsplit(",")[-1] for ln in lines[1:]] == ["attic"] * 2
    )
    assert c.get("/api/status").json()["store"]["boxes"] == {"attic": 2}
    assert c.get("/api/status").json()["store"]["count"] == 1

    def run(*args):
        out = io.StringIO()
        return main(["messages", *args, "--db", str(main_box.path)], out), out.getvalue()

    assert "1 of 1 shown" in run("search")[1]
    code, text = run("search", "--box", "attic")
    assert code == 0 and "BOX" in text and "2 of 2 shown" in text
    assert "3 of 3 shown" in run("search", "--all-boxes")[1]
    code, text = run("stats")
    assert "OTHER BOX" in text and "attic" in text and text.endswith("1 messages\n")


def test_the_share_can_be_set(example_config_path, tmp_path):
    m = make_manager(example_config_path, tmp_path)
    conf = SimpleNamespace(sections={"store": {"boxes_max_mb": 20}})
    args = SimpleNamespace(db=str(tmp_path / "m.db"))
    ext = store_mod.make_extension(args, conf, m)
    assert ext.store.box_bytes == 20_000_000 and ext.store.box_days == 30
    ext.store.close()
    for bad in (0, "much", True, -5, None):
        conf.sections["store"]["boxes_max_mb"] = bad
        with pytest.raises(ValueError, match="boxes_max_mb"):
            store_mod.make_extension(args, conf, m)


def test_the_demo_boxes_have_a_log_too(example_config_path, tmp_path):
    m = make_manager(example_config_path, tmp_path)
    m.message_store = Store(tmp_path / "m.db")
    args = SimpleNamespace(
        simulate="demo", config=str(example_config_path), fleet_key=str(tmp_path / "k")
    )
    f = fleet.make_extension(args, SimpleNamespace(sections={}), m).fleet
    w = f._watchers["attic"]
    w.look()
    assert f.page()["fixed"] is None and m.message_store.boxes() == {}
    assert f.keep_messages("attic", True) == (200, "")
    assert isinstance(f.make_asker(w.view().remote), fleetdemo.Demo)  # still a made-up one
    for _ in range(3):
        w.look()
    assert w.log.view.state in ("on", "behind")
    kept = m.message_store.boxes()["attic"]["count"]
    assert 1000 <= kept <= 1500
    assert f.keep_messages("attic", False) == (200, "")
    w.look()
    assert w.log.view.state == "off" and m.message_store.boxes()["attic"]["count"] == kept
    assert time.time() - m.message_store.search(box="attic")["items"][0]["time"] < 86400
    m.message_store.close()

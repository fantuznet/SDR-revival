"""The message log goes on when its file is damaged, full, deleted or cannot be opened."""

from __future__ import annotations

import os
import sqlite3
import time
from datetime import datetime, timedelta

import pytest
from sdrbox.logroom import LogRoom
from sdrbox.store import CLOCK_SEEN, Store, StoreExtension

from sdrbox import storecare

pytestmark = pytest.mark.integrity
DAY = 86400.0


class Manager:
    """What the store and the workbench ask of the manager."""

    def __init__(self):
        self.health_checks, self.told, self.run_ids = [], [], {}

    def station(self, _name):
        return None

    def subscribe(self, *_):
        pass

    def emit(self, event, **_):
        self.told.append(event)


def extension(path, **kw):
    care = storecare.Care(path, **kw)
    ext = StoreExtension(care.open(Store), care=care)
    ext.attach(Manager())
    ext.poll_aircraft = lambda: None
    return ext


def said(ext) -> dict:
    return {(r.check, r.status): r.detail for check in ext.manager.health_checks for r in check()}


def texts(ext) -> list[str]:
    return [m["data"]["text"] for m in ext.store.search(limit=100)["items"]]


def hear(ext, *words):
    for w in words:
        ext.on_message("pagers", time.time(), {"text": w})


def spoil(path, start=0):
    """What a power cut can leave: random bytes where pages should be."""
    with open(path, "r+b") as f:
        f.seek(0, 2)
        size = max(f.tell(), 4096)
        f.seek(start)
        f.write(os.urandom(size - start))


@pytest.mark.parametrize("content", [b"\0" * 8192, b"not a database", b"{}"])
def test_a_damaged_file_does_not_stop_the_start(tmp_path, content):
    path = tmp_path / "messages.db"
    path.write_bytes(content)
    ext = extension(path)
    hear(ext, "after")
    assert texts(ext) == ["after"]
    (aside,) = storecare.damaged_files(path)
    assert aside.read_bytes() == content
    assert str(aside) in said(ext)["message log", "WARN"]


def test_the_rest_of_the_service_hears_of_a_new_log(tmp_path):
    ext = extension(tmp_path / "messages.db")
    ext.store.damage = "database disk image is malformed"
    hear(ext, "before the repair")
    ext.tick()
    hear(ext, "after")
    assert texts(ext) == ["after"]
    assert ext.manager.told == ["new_log"]


def test_a_write_that_meets_damage_waits_for_the_repair(tmp_path, monkeypatch):
    ext = extension(tmp_path / "messages.db")
    broken = sqlite3.DatabaseError("database disk image is malformed")
    broken.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
    real = Store._insert

    def insert(*a):
        raise broken

    monkeypatch.setattr(Store, "_insert", staticmethod(insert))
    hear(ext, "one", "two")
    assert "malformed: 2 decodes wait in memory" in said(ext)["message log", "WARN"]
    monkeypatch.setattr(Store, "_insert", staticmethod(real))
    ext.tick()
    assert sorted(texts(ext)) == ["one", "two"]
    assert len(storecare.damaged_files(ext.store.path)) == 1


def test_really_damaged_pages_are_noticed_and_replaced(tmp_path):
    path = tmp_path / "messages.db"
    ext = extension(path)
    hear(ext, *(f"text number {n} with some more words" for n in range(500)))
    ext.store.shut()  # writes everything into the file
    spoil(path, 4096)
    ext.store._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    ext.store._db.row_factory = sqlite3.Row
    hear(ext, "heard on a damaged log")
    ext.tick()
    assert texts(ext) == ["heard on a damaged log"]


def test_a_card_that_damages_every_log_ends_in_memory(tmp_path):
    ext = extension(tmp_path / "messages.db")
    for _ in range(storecare.MOST_A_DAY):
        ext.store.damage = "malformed"
        ext.tick()
        assert not ext.care.why
    ext.store.damage = "malformed"
    ext.tick()
    assert ext.store.path == storecare.MEMORY
    assert "failing" in said(ext)["message log", "FAIL"]
    assert len(storecare.damaged_files(tmp_path / "messages.db")) <= storecare.KEEP


def test_what_cannot_be_opened_is_kept_in_memory_until_it_can(tmp_path):
    now = [0.0]
    path = tmp_path / "messages.db"
    path.mkdir()  # as good as a disk without room: SQLite cannot open it, also as root
    ext = extension(path, tick=lambda: now[0])
    hear(ext, "early")
    assert texts(ext) == ["early"]
    assert "only in memory" in said(ext)["message log", "FAIL"]
    assert ext.room.limit == storecare.MEMORY_BYTES
    assert ext.room.chosen  # no week of grace in memory
    path.rmdir()
    ext.tick()
    assert ext.store.path == storecare.MEMORY  # not at every tick
    now[0] += storecare.RETRY_S + 1
    ext.tick()
    hear(ext, "late")
    assert sorted(texts(ext)) == ["early", "late"]
    assert ext.store.path == str(path)
    assert ext.room.limit > storecare.MEMORY_BYTES or not ext.room.chosen
    assert not said(ext)
    assert sorted(m["data"]["text"] for m in Store(path).search()["items"]) == ["early", "late"]
    assert ext.store.search(q="early")["total"] == 1  # the search index has them, too


@pytest.mark.skipif(os.name == "nt", reason="Windows deletes no file that is open")
def test_a_deleted_file_is_opened_again(tmp_path):
    path = tmp_path / "messages.db"
    ext = extension(path)
    hear(ext, "gone")
    for p in tmp_path.glob("messages.db*"):
        p.unlink()
    ext.tick()
    hear(ext, "kept")
    ext.stop()
    ext.store.close()
    assert [m["data"]["text"] for m in Store(path).search()["items"]] == ["kept"]


def test_a_full_disk_makes_decodes_wait(tmp_path, monkeypatch):
    ext = extension(tmp_path / "messages.db")
    full = sqlite3.OperationalError("database or disk is full")
    full.sqlite_errorcode = sqlite3.SQLITE_FULL
    real, cleaned = Store._insert, []

    def insert(*_):
        raise full

    monkeypatch.setattr(Store, "_insert", staticmethod(insert))
    hear(ext, "a", "b", "c")
    monkeypatch.setattr(ext, "purge", lambda *_: cleaned.append(1))
    ext.tick()
    assert cleaned  # what waits does not stand in the way of a clean-up
    assert "disk is full: 3 decodes wait" in said(ext)["message log", "WARN"]
    monkeypatch.setattr(Store, "_insert", staticmethod(real))
    ext.tick()
    assert sorted(texts(ext)) == ["a", "b", "c"]
    assert not said(ext)


def test_only_the_newest_damaged_logs_stay(tmp_path):
    path = tmp_path / "messages.db"
    for day in range(1, 5):
        (tmp_path / f"messages.db.damaged-202601{day:02d}-120000").write_text(str(day))
        (tmp_path / f"messages.db.damaged-202601{day:02d}-120000-wal").write_text(str(day))
    (tmp_path / "messages.db.damaged-notes.txt").write_text("mine")
    path.write_bytes(b"broken")
    (tmp_path / "messages.db-wal").write_bytes(b"wal")
    aside = storecare.set_aside(path)
    assert [p.name for p in storecare.damaged_files(path)] == [
        aside.name,
        "messages.db.damaged-20260104-120000",
    ]
    assert (tmp_path / f"{aside.name}-wal").read_bytes() == b"wal"
    assert not (tmp_path / "messages.db.damaged-20260103-120000-wal").exists()
    assert (tmp_path / "messages.db.damaged-notes.txt").exists()


def test_the_health_check_forgets_an_old_damage(tmp_path):
    old = datetime.now() - timedelta(days=storecare.TOLD_DAYS + 1)
    (tmp_path / f"messages.db.damaged-{old:%Y%m%d-%H%M%S}").write_text("x")
    assert storecare.Care(tmp_path / "messages.db").health() == []


def test_a_clock_that_runs_ahead_deletes_nothing(tmp_path):
    steady = [0.0]
    ext = extension(tmp_path / "messages.db")
    ext.clock.steady = lambda: steady[0]
    now = time.time()
    hear(ext, "today")
    ext.purge(now)
    wrong = now + 4000 * DAY
    assert ext.purge(wrong) == 0
    assert texts(ext) == ["today"]
    assert "4000 days" in said(ext)["clock", "WARN"]
    ext.purge(now + 60)  # set right
    assert not said(ext)
    assert texts(ext) == ["today"]
    # A box that was off for so long goes on after a day.
    ext.purge(wrong)
    steady[0] += 86401
    ext.purge(wrong + 86401)
    assert texts(ext) == []
    assert float(ext.store.meta(CLOCK_SEEN)) == pytest.approx(wrong + 86401, abs=1)


def test_a_log_in_memory_has_a_small_limit_whatever_was_asked():
    assert LogRoom(Store(":memory:"), 4_000_000_000).limit == storecare.MEMORY_BYTES


def test_the_command_says_that_the_log_is_damaged(tmp_path, capsys):
    from sdrbox.cli import main

    path = tmp_path / "messages.db"
    path.write_bytes(b"broken" * 1000)
    with pytest.raises(SystemExit) as end:
        main(["messages", "stats", "--db", str(path)])
    assert "cannot open" in str(end.value)
    assert path.exists()  # only the service moves it

"""Integrity: what must survive does. The decoded-message database through
crashes, concurrent writers and upgrades; backups through tampering,
truncation, odd files and a writer that keeps writing; captures through a
round trip.
"""

from __future__ import annotations

import gzip
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import backup, store

pytestmark = pytest.mark.integrity

SRC = str(Path(store.__file__).resolve().parents[1])


def db_check(path: Path) -> str:
    con = sqlite3.connect(path)
    try:
        return con.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        con.close()


def index_matches(s: store.Store) -> bool:
    ids = {r[0] for r in s._db.execute("SELECT id FROM messages")}
    return not s.fts or {r[0] for r in s._db.execute("SELECT rowid FROM messages_fts")} == ids


# -- the message store -----------------------------------------------------------

WRITER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from sdrbox.store import Store
s = Store(sys.argv[2])
i = 0
while True:
    rows = [("aprs", {"text": f"msg {i} {j}", "src": "N0CALL"}, None, None) for j in range(50)]
    s.add_many(rows, patience=30)
    i += 1
    if i == 3:
        print("writing", flush=True)
"""


@pytest.mark.parametrize(
    "sig",
    [s for s in (getattr(signal, "SIGKILL", None), signal.SIGTERM) if s],  # no SIGKILL on Windows
)
def test_store_survives_a_killed_writer(tmp_path, sig):
    """sdrbox killed in the middle of a batch (power cut, OOM killer): the
    database opens, passes SQLite's own check, and holds whole batches only."""
    db = tmp_path / "m.db"
    p = subprocess.Popen(
        [sys.executable, "-c", WRITER, SRC, str(db)], stdout=subprocess.PIPE, text=True
    )
    assert p.stdout.readline().strip() == "writing"
    time.sleep(0.3)
    p.send_signal(sig)
    p.wait(10)
    assert db_check(db) == "ok"
    s = store.Store(db)
    try:
        assert s.count() % 50 == 0 and s.count() >= 150
        assert index_matches(s)
        s.add("aprs", {"text": "after the crash"})  # still writable
    finally:
        s.close()


def test_two_processes_share_one_database(tmp_path):
    """The dashboard and a `sdrbox messages` export open the same file. Two programs that
    write without a pause may have to wait for each other for longer than one write does."""
    db = tmp_path / "m.db"
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", WRITER, SRC, str(db)], stdout=subprocess.PIPE, text=True
        )
        for _ in range(2)
    ]
    try:
        for p in procs:
            assert p.stdout.readline().strip() == "writing"
        reader = store.Store(db)
        try:
            counts = []
            for _ in range(10):
                counts.append(reader.count())
                time.sleep(0.05)
            assert counts == sorted(counts) and counts[-1] > counts[0]
            assert all(c % 50 == 0 for c in counts)  # never half a batch
        finally:
            reader.close()
    finally:
        for p in procs:
            p.kill()
            p.wait()
    assert db_check(db) == "ok"


def test_store_threads_hammer_one_connection(tmp_path):
    s = store.Store(tmp_path / "m.db")
    errors = []

    def write(n):
        try:
            for i in range(100):
                s.add(f"st{n}", {"text": f"{n}-{i}"}, received=1e9 + i)
        except Exception as exc:  # pragma: no cover - reported below
            errors.append(exc)

    def read():
        try:
            for _ in range(100):
                s.search(q="1", limit=10)
                s.stats()
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def purge():
        for _ in range(20):
            s.purge(1e9 + 10)

    ts = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    ts += [threading.Thread(target=read) for _ in range(2)] + [threading.Thread(target=purge)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    try:
        assert not errors
        assert index_matches(s)
        assert db_check(tmp_path / "m.db") == "ok"
    finally:
        s.close()


def test_old_database_is_upgraded_in_place(tmp_path):
    """A messages.db from sdrbox 0.4 (no run_id column, no runs table) opens,
    keeps its rows and gains the new columns."""
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL NOT NULL, station TEXT NOT NULL,
            kind TEXT NOT NULL, ident TEXT, label TEXT, text TEXT NOT NULL, data TEXT NOT NULL);
        INSERT INTO messages(ts, station, kind, text, data) VALUES (1e9, 'aprs', 'aprs', 'x', '{}');
        """
    )
    con.commit()
    con.close()
    s = store.Store(db)
    try:
        cols = {r[1] for r in s._db.execute("PRAGMA table_info(messages)")}
        assert "run_id" in cols and s.count() == 1
        run = s.start_run("live", "aprs", "rtlsdr:1", {})
        s.add("aprs", {"text": "new"}, run_id=run)
        assert len(s.run_messages(run)) == 1
    finally:
        s.close()
    store.Store(db).close()  # opening twice is harmless
    assert db_check(db) == "ok"


# What sdrbox 0.23 does with the file: it knows nothing of other boxes (fleetlog.py).
SDRBOX_0_23 = """
CREATE TABLE IF NOT EXISTS messages (id INTEGER PRIMARY KEY, ts REAL NOT NULL,
    station TEXT NOT NULL, kind TEXT NOT NULL, ident TEXT, label TEXT, text TEXT NOT NULL,
    data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);
CREATE INDEX IF NOT EXISTS messages_run ON messages(run_id, ts);
CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(text, tokenize='unicode61');
BEGIN;
INSERT INTO messages(ts, station, kind, ident, label, text, data, run_id)
    VALUES (1.8e9, 'aprs', 'aprs', 'N0CALL', NULL, 'written by 0.23', '{}', NULL);
INSERT INTO messages_fts(rowid, text) VALUES (last_insert_rowid(), 'written by 0.23');
DELETE FROM messages_fts WHERE rowid IN (SELECT id FROM messages WHERE ts < 1e9);
DELETE FROM messages WHERE ts < 1e9;
COMMIT;
"""


def test_an_older_version_reads_a_database_with_other_boxes(tmp_path):
    """Back to an older sdrbox and forward again: that one sees and counts only what
    this box received, and what it left alone is still whole."""
    db = tmp_path / "m.db"
    s = store.Store(db)
    s.add("aprs", {"text": "too old"}, 0.5e9)
    s.add("aprs", {"text": "own"}, 1.7e9)
    row = {"time": 1.8e9, "station": "far", "kind": "aprs", "ident": "X", "label": None}
    s.add_from_box(
        "attic", [{**row, "data": {"text": f"far {i}"}} for i in range(3)], "d", 9, 1.8e9
    )
    s.close()
    con = sqlite3.connect(db)
    if not s.fts:
        pytest.skip("no FTS5")
    columns = [r[1] for r in con.execute("PRAGMA table_info(messages)")]
    assert columns == ["id", "ts", "station", "kind", "ident", "label", "text", "data", "run_id"]
    con.executescript(SDRBOX_0_23)
    assert con.execute("SELECT count(*), max(station) FROM messages").fetchone() == (2, "aprs")
    con.close()
    assert db_check(db) == "ok"
    s = store.Store(db)
    try:
        assert s.count() == 2 and index_matches(s)
        assert s.search(q="far", box="attic")["total"] == 3 == s.boxes()["attic"]["count"]
        assert s.box_cursor("attic") == ("d", 9, 1.8e9)
    finally:
        s.close()


def test_an_older_database_gains_the_tables_of_other_boxes(tmp_path):
    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.executescript(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, ts REAL NOT NULL, station TEXT NOT NULL,"
        " kind TEXT NOT NULL, ident TEXT, label TEXT, text TEXT NOT NULL, data TEXT NOT NULL,"
        " run_id INTEGER);"
        "INSERT INTO messages(ts, station, kind, text, data) VALUES (1e9, 'a', 'aprs', 'x', '{}');"
    )
    con.close()
    first, second = store.Store(db), store.Store(db)  # the service and a command at once
    try:
        page = first.follow("", 0, None, 0.0, 10)
        assert page["source"] and page["source"] == second.follow("", 0, None, 0.0, 10)["source"]
        assert len(page["rows"]) == 1 and first.boxes() == {}
        assert first.search(box=store.ALL_BOXES)["total"] == 1
    finally:
        first.close()
        second.close()
    assert db_check(db) == "ok"


def test_dangling_runs_are_closed_after_a_crash(tmp_path):
    s = store.Store(tmp_path / "m.db")
    run = s.start_run("live", "aprs", "rtlsdr:1", {})
    s._db.close()  # crash: end_run never called
    s = store.Store(tmp_path / "m.db")
    try:
        assert s.close_dangling_runs() == 1
        assert s.run(run)["state"] != "running"
    finally:
        s.close()


# -- backups -----------------------------------------------------------------------


@pytest.fixture
def box(tmp_path):
    etc = tmp_path / "etc"
    etc.mkdir()
    (etc / "stations.yaml").write_text("devices: {}\nstations: {}\n")
    (etc / "token").write_text("secret\n")
    (etc / "sub").mkdir()
    (etc / "sub" / "deep.txt").write_bytes(os.urandom(2048))
    db = tmp_path / "messages.db"
    s = store.Store(db)
    s.add_many([("aprs", {"text": f"m{i}"}, 1e9 + i, None) for i in range(500)])
    s.close()
    items = [backup.Item("etc", etc, "dir"), backup.Item("messages", db, "sqlite")]
    return SimpleNamespace(root=tmp_path, etc=etc, db=db, items=items)


def test_backup_records_checksums_and_reads_back_clean(box):
    out = box.root / "b.tar.gz"
    m = backup.create(box.items, out)
    assert m["problems"] == []
    assert set(m["checksums"]) == {
        "items/etc/stations.yaml",
        "items/etc/token",
        "items/etc/sub/deep.txt",
        "items/messages",
    }
    assert {i["name"]: i.get("integrity") for i in m["items"]}["messages"] == "ok"
    assert backup.verify(out) == []


def _rewrite(src: Path, dst: Path, change) -> None:
    """Copy an archive member by member, letting `change` edit (name, data)."""
    with tarfile.open(src, "r:gz") as tin, tarfile.open(dst, "w:gz") as tout:
        for m in tin.getmembers():
            data = tin.extractfile(m).read() if m.isfile() else None
            res = change(m.name, data)
            if res is None:
                continue
            name, data = res
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(data), m.mode
            tout.addfile(info, io.BytesIO(data))


@pytest.mark.parametrize(
    "change, expect",
    [
        (lambda n, d: (n, b"evil\n") if n.endswith("token") else (n, d), "checksum mismatch"),
        (lambda n, d: None if n.endswith("deep.txt") else (n, d), "missing from the archive"),
        (
            lambda n, d: (n, d[:100] + b"\0" * (len(d) - 100)) if n == "items/messages" else (n, d),
            "items/messages",
        ),
    ],
    ids=["edited-file", "dropped-file", "corrupt-database"],
)
def test_tampered_archive_is_refused(box, change, expect):
    good = box.root / "good.tar.gz"
    backup.create(box.items, good)
    bad = box.root / "bad.tar.gz"
    _rewrite(good, bad, change)
    problems = backup.verify(bad)
    assert any(expect in p for p in problems), problems
    target = box.root / "restored"
    with pytest.raises(backup.RestoreError, match="damaged, nothing restored"):
        backup.restore(bad, target)
    assert not target.exists()


def test_planted_member_is_refused(box):
    good = box.root / "good.tar.gz"
    backup.create(box.items, good)
    bad = box.root / "bad.tar.gz"
    with tarfile.open(good, "r:gz") as tin, tarfile.open(bad, "w:gz") as tout:
        for m in tin.getmembers():
            tout.addfile(m, tin.extractfile(m))
        info = tarfile.TarInfo("items/etc/planted")
        info.size = 3
        tout.addfile(info, io.BytesIO(b"bad"))
    assert "items/etc/planted: not in the manifest's checksums" in backup.verify(bad)


def test_truncated_archive_is_refused(box):
    """A half-finished download or copy to a full USB stick."""
    good = box.root / "good.tar.gz"
    backup.create(box.items, good)
    data = good.read_bytes()
    for cut in (len(data) // 2, len(data) - 20):
        bad = box.root / f"cut{cut}.tar.gz"
        bad.write_bytes(data[:cut])
        assert backup.verify(bad), cut
        args = SimpleNamespace(
            archive=str(bad), dry_run=False, verify=False, root=str(box.root / "r")
        )
        out = io.StringIO()
        assert backup.cmd_restore(args, out) == 2
        assert not (box.root / "r").exists()


def test_restore_verify_command(box):
    good = box.root / "good.tar.gz"
    backup.create(box.items, good)
    out = io.StringIO()
    args = SimpleNamespace(archive=str(good), dry_run=False, verify=True, root=str(box.root / "r"))
    assert backup.cmd_restore(args, out) == 0
    assert "whole (4 files)" in out.getvalue()
    assert not (box.root / "r").exists()  # --verify writes nothing


def test_symlinks_and_odd_files_do_not_poison_the_archive(box):
    """A symlink in a backed-up folder used to go into the archive, and
    restore refuses anything but regular files: the whole backup was lost."""
    (box.etc / "link").symlink_to(box.etc / "token")
    (box.etc / "dangling").symlink_to(box.root / "nowhere")
    out = box.root / "b.tar.gz"
    m = backup.create(box.items, out)
    assert m["problems"] == []
    assert {Path(p).name for p in m["skipped"]} == {"link", "dangling"}
    written = backup.restore(out, box.root / "r")
    assert {p.name for p in written} >= {"token", "deep.txt", "messages.db"}


def test_backup_while_the_store_is_written(box):
    """The weekly timer runs while sdrbox keeps storing decodes: the copy is
    consistent (SQLite's backup API) and passes its integrity check."""
    stop = threading.Event()
    s = store.Store(box.db)

    def write():
        i = 0
        while not stop.is_set():
            s.add_many([("aprs", {"text": f"live {i} {j}"}, None, None) for j in range(20)])
            i += 1

    t = threading.Thread(target=write)
    t.start()
    try:
        for n in range(3):
            out = box.root / f"live{n}.tar.gz"
            m = backup.create(box.items, out)
            assert m["problems"] == [], m["problems"]
    finally:
        stop.set()
        t.join()
        s.close()
    restored = backup.restore(out, box.root / "r")
    db = next(p for p in restored if p.name == "messages.db")
    assert db_check(db) == "ok"
    r = store.Store(db)
    try:
        assert r.count() >= 500 and (r.count() - 500) % 20 == 0
        assert index_matches(r)
    finally:
        r.close()


def test_old_archives_without_checksums_still_restore(box):
    """Backups made by sdrbox 0.6 and older have no checksums."""
    good = box.root / "good.tar.gz"
    backup.create(box.items, good)

    def strip(n, d):
        if n == "manifest.json":
            m = json.loads(d)
            for k in ("checksums", "skipped"):
                m.pop(k)
            return n, json.dumps(m).encode()
        return n, d

    old = box.root / "old.tar.gz"
    _rewrite(good, old, strip)
    assert backup.verify(old) == []
    assert len(backup.restore(old, box.root / "r")) == 4


def test_restore_writes_atomically_and_keeps_modes(box):
    out = box.root / "b.tar.gz"
    os.chmod(box.etc / "token", 0o600)
    backup.create(box.items, out)
    target = box.root / "r"
    backup.restore(out, target)
    token = target / (box.etc / "token").relative_to("/")
    assert token.stat().st_mode & 0o777 == 0o600
    assert not list(target.rglob(".*.restoring"))


def test_gzip_bit_flip_is_detected(box):
    out = box.root / "b.tar.gz"
    backup.create(box.items, out)
    raw = bytearray(gzip.decompress(out.read_bytes()))
    # Flip one byte inside the stations file's data block.
    i = raw.find(b"devices: {}")
    raw[i] ^= 0x20
    flipped = box.root / "flip.tar.gz"
    flipped.write_bytes(gzip.compress(bytes(raw)))
    assert any("stations.yaml: checksum mismatch" in p for p in backup.verify(flipped))

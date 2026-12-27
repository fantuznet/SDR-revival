"""What a backup takes, leaves out and refuses while the box goes on working."""

import errno
import hashlib
import io
import json
import os
import sqlite3
import stat
import tarfile

import pytest
from helpers import next_file_tick

from sdrbox import backup

pytestmark = pytest.mark.skipif(
    not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs"
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def folder(tmp_path):
    """OpenWebRX+'s settings folder, and room for the archive beside it."""
    root = tmp_path / "owrx"
    (root / "bands" / "vhf").mkdir(parents=True)
    (root / "a.json").write_bytes(b"first")
    (root / "bands" / "b.json").write_bytes(b"second")
    (root / "bands" / "vhf" / "c.json").write_bytes(b"third")
    (root / "z.json").write_bytes(b"last")
    (root / "z.json").chmod(0o640)
    return root


FILES = {
    "items/o/a.json": b"first",
    "items/o/bands/b.json": b"second",
    "items/o/bands/vhf/c.json": b"third",
    "items/o/z.json": b"last",
}


def save(source, kind="dir", **options):
    out = source.parent / "out.tar.gz"
    return out, backup.create([backup.Item("o", source, kind)], out, **options)


def contents(archive):
    with tarfile.open(archive) as tar:
        files = {m.name: tar.extractfile(m).read() for m in tar.getmembers()}
        modes = {m.name: m.mode for m in tar.getmembers()}
    files.pop("manifest.json")
    return files, modes


@pytest.fixture
def before_open(monkeypatch):
    """Does something just before the backup opens the entry `name`."""

    def arrange(name, change):
        real, done = os.open, []

        def opening(path, flags, *args, **kwargs):
            if path == name and kwargs.get("dir_fd") is not None and not done:
                done.append(change())
            return real(path, flags, *args, **kwargs)

        monkeypatch.setattr(backup.os, "open", opening)
        return done

    return arrange


# -- folders ---------------------------------------------------------------------------


def test_a_folder_with_everything_in_it(folder):
    archive, manifest = save(folder)
    files, modes = contents(archive)
    assert files == FILES and manifest["skipped"] == manifest["missing"] == []
    assert manifest["checksums"] == {name: sha(data) for name, data in FILES.items()}
    assert modes["items/o/z.json"] == 0o640 and modes["manifest.json"] == 0o600
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600


def test_what_is_no_plain_file_is_left_out_and_named(folder):
    """Each of them stands in front of files that belong into the backup."""
    outside = folder.parent / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"root only")
    (folder / "aa-link").symlink_to(outside / "secret")
    (folder / "ab-folder").symlink_to(outside)
    (folder / "ac-hard").hardlink_to(outside / "secret")
    os.mkfifo(folder / "ad-pipe")
    os.mkfifo(folder / "bands" / "aa-pipe")

    def last_minute(info):
        if info.name == "items/o/bands/vhf/c.json":
            (folder / "ye-gone.json").unlink()
        return info

    (folder / "ye-gone.json").write_bytes(b"short life")
    archive, manifest = save(folder, tar_filter=last_minute)
    assert contents(archive)[0] == FILES
    names = "aa-link ab-folder ac-hard ad-pipe bands/aa-pipe ye-gone.json"
    assert manifest["skipped"] == [str(folder / name) for name in names.split()]
    with tarfile.open(archive) as tar:
        assert json.load(tar.extractfile("manifest.json"))["skipped"] == manifest["skipped"]


def test_a_filter_leaves_out_what_it_wants_and_changes_nothing(folder):
    archive, manifest = save(folder, tar_filter=lambda i: None if "bands/" in i.name else i)
    assert set(contents(archive)[0]) == {"items/o/a.json", "items/o/z.json"}
    assert set(manifest["checksums"]) == {"items/o/a.json", "items/o/z.json"}

    def resize(info):
        info.size += 1
        return info

    def retype(info):
        info.type = tarfile.SYMTYPE
        return info

    for change in (resize, retype):
        with pytest.raises(backup.RestoreError, match="changed the type or size of 'items/o/a"):
            save(folder, tar_filter=change)


@pytest.mark.parametrize("what", ["link", "folder", "file", "nothing"])
def test_a_folder_replaced_at_the_last_moment(folder, before_open, what):
    outside = folder.parent / "outside"
    outside.mkdir()
    (outside / "secret").write_bytes(b"root only")
    bands = folder / "bands"

    def swap():
        bands.rename(folder.parent / "parked")
        if what == "link":
            bands.symlink_to(outside)
        elif what == "folder":
            outside.rename(bands)
        elif what == "file":
            bands.write_bytes(b"file")

    done = before_open("bands", swap)
    with pytest.raises(backup.RestoreError, match=f"{bands}: directory changed during backup"):
        save(folder)
    assert done and not (folder.parent / "out.tar.gz").exists()


@pytest.mark.parametrize("what", ["link", "pipe", "file", "hard link", "nothing"])
def test_a_file_replaced_at_the_last_moment(folder, before_open, what):
    """A pipe must not hold the backup up either: nobody writes into it."""
    outside = folder.parent / "outside"
    outside.write_bytes(b"root only")
    path = folder / "a.json"

    def swap():
        if what == "hard link":
            (folder.parent / "second name").hardlink_to(path)
            return
        path.rename(folder.parent / "parked")
        if what == "link":
            path.symlink_to(outside)
        elif what == "pipe":
            os.mkfifo(path)
        elif what == "file":
            outside.rename(path)

    done = before_open("a.json", swap)
    with pytest.raises(backup.RestoreError, match=f"{path}: file changed during backup"):
        save(folder)
    assert done and not (folder.parent / "out.tar.gz").exists()


@pytest.mark.parametrize("kind", ["dir", "file"])
@pytest.mark.parametrize("what", ["longer", "shorter", "other words", "hard link"])
def test_a_file_that_changes_while_it_is_read(folder, kind, what):
    path = folder / "a.json"
    source = folder if kind == "dir" else path
    out = source.parent / "out.tar.gz"
    out.write_bytes(b"the backup of yesterday")

    def meanwhile(info):  # called when the file is open and its size is known
        next_file_tick()
        if what == "longer":
            path.write_bytes(b"first and more")
        elif what == "shorter":
            path.write_bytes(b"1st")
        elif what == "other words":
            path.write_bytes(b"FIRST")
        else:
            (folder.parent / "second name").hardlink_to(path)
        return info

    with pytest.raises(backup.RestoreError, match=r"'items/o.*' changed .*while it was being"):
        save(source, kind, tar_filter=meanwhile)
    assert out.read_bytes() == b"the backup of yesterday"  # and nothing half beside it
    assert [p.name for p in out.parent.iterdir() if p.name.startswith((".out", "tmp"))] == []


def test_the_reason_when_the_disk_is_full(folder, monkeypatch):
    def full(self, data):
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(backup._BoundedWriter, "write", full)
    with pytest.raises(backup.RestoreError) as exc:
        save(folder)
    assert "No space left on device" in str(exc.value) and "unsafe" not in str(exc.value)
    assert not (folder.parent / "out.tar.gz").exists()


def test_a_single_file_or_folder_that_is_a_link_is_left_out(folder):
    for kind, name in (("file", "z.json"), ("dir", "bands")):
        link = folder.parent / f"link-{kind}"
        link.symlink_to(folder / name)
        archive, manifest = save(link, kind)
        assert contents(archive)[0] == {} and manifest["skipped"] == [str(link)]


# -- limits ------------------------------------------------------------------------------


def test_so_deep_and_no_deeper(folder, monkeypatch):
    monkeypatch.setattr(backup, "MAX_BACKUP_DEPTH", 2)
    assert contents(save(folder)[0])[0] == FILES
    (folder / "bands" / "vhf" / "deep").mkdir()  # empty, and still too deep
    with pytest.raises(backup.RestoreError, match="deeper than 2 levels"):
        save(folder)


def test_so_many_entries_and_no_more(folder, monkeypatch):
    monkeypatch.setattr(backup, "MAX_MEMBERS", 7)  # the 4 files and 2 folders, and the manifest
    assert contents(save(folder)[0])[0] == FILES
    (folder / "bands" / "vhf" / "d").symlink_to("c.json")
    save(folder)
    (folder / "bands" / "vhf" / "e").symlink_to("c.json")  # looked at, even if left out
    with pytest.raises(backup.RestoreError, match=f"more than 7 entries .*{folder}/bands/vhf"):
        save(folder)


@pytest.mark.parametrize(
    ("limit", "value", "message"),
    [
        ("MAX_MEMBER_BYTES", 5, r"'items/o/bands/b.json': 6 bytes exceeds the 5-byte member"),
        ("MAX_EXPANDED_BYTES", 15, "expanding past 15 bytes"),
        ("MAX_MEMBERS", 5, "more than 5 entries"),
        ("MAX_METADATA_BYTES", 1300, "manifest exceeds 1300 bytes"),
        ("MAX_ARCHIVE_NAME_BYTES", 20, "name longer than 20 bytes"),
    ],
)
def test_each_limit_stops_the_backup_and_keeps_the_old_one(
    folder, monkeypatch, limit, value, message
):
    out, _ = save(folder)
    before = out.read_bytes()
    monkeypatch.setattr(backup, limit, value)
    with pytest.raises(backup.RestoreError, match=message):
        save(folder)
    assert out.read_bytes() == before


@pytest.mark.parametrize("kind", ["link", "hard link", "gone"])
def test_a_long_list_of_what_is_left_out_is_bounded_too(folder, monkeypatch, kind):
    names = [folder / f"b-left-out-{i:02}" for i in range(40)]

    def fill():
        for path in names:
            if kind == "link":
                path.symlink_to("a.json")
            elif kind == "gone" or path == names[0]:
                path.touch()
            else:
                path.hardlink_to(names[0])

    def last_minute(info):
        if info.name == "items/o/a.json":
            for path in names:
                path.unlink()
        return info

    # "gone": the names are on the list already when the first file is read.
    options = {"tar_filter": last_minute} if kind == "gone" else {}
    fill()
    assert save(folder, **options)[1]["skipped"] == [str(path) for path in names]
    if kind == "gone":
        fill()
    monkeypatch.setattr(backup, "MAX_METADATA_BYTES", 3000)
    with pytest.raises(backup.RestoreError, match="manifest exceeds 3000 bytes"):
        save(folder, **options)


# -- the message database ----------------------------------------------------------------------


@pytest.fixture(params=["held folder", "plain path"])
def way(request, monkeypatch):
    """Both ways to copy a database: through the open folder, and where a system has none."""
    if request.param == "plain path":
        monkeypatch.setattr(backup, "_secure_dirfd_available", lambda: False)
    return request.param


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "lib" / "messages #1?.db"  # characters that mean something in a URI
    path.parent.mkdir()
    con = sqlite3.connect(path)
    con.execute("create table m (x text)")
    con.executemany("insert into m values (?)", [("w" * 400,)] * 200)
    con.commit()
    con.close()
    return path


def rows(path):
    con = sqlite3.connect(path)
    try:
        return con.execute("select count(*) from m").fetchone()[0]
    finally:
        con.close()


def test_a_database_in_use_with_what_it_has_not_filed_yet(db, way, tmp_path):
    """sdrbox writes on during a backup: its newest messages are in the -wal file only."""
    writer = sqlite3.connect(db)
    try:
        writer.execute("pragma journal_mode=wal")
        writer.execute("pragma wal_autocheckpoint=0")
        writer.execute("insert into m values ('new')")
        writer.commit()
        writer.execute("insert into m values ('not finished')")  # not in the backup
        size = db.stat().st_size
        assert db.with_name(db.name + "-wal").stat().st_size > 0
        backup._copy_sqlite(db, tmp_path / "copy", 1024**2)
        assert rows(tmp_path / "copy") == 201
        writer.commit()
        assert rows(db) == 202 and db.stat().st_size == size  # only read
    finally:
        writer.close()


def test_what_is_no_plain_database_file_is_refused(db, way, tmp_path):
    link, hard = db.with_name("link"), db.with_name("hard")
    pipe, sub = db.with_name("pipe"), db.with_name("sub")
    link.symlink_to(db)
    os.mkfifo(pipe)
    sub.mkdir()
    for path in (link, pipe, sub):
        with pytest.raises(backup.RestoreError, match=f"{path.name}: "):
            backup._copy_sqlite(path, tmp_path / "copy", 1024**2)
    hard.hardlink_to(db)
    for path in (hard, db):
        with pytest.raises(backup.RestoreError, match="multiply linked SQLite source"):
            backup._copy_sqlite(path, tmp_path / "copy", 1024**2)
    assert not (tmp_path / "copy").exists()


def test_a_database_may_be_just_as_large_as_the_limit(db, way, tmp_path):
    size = db.stat().st_size
    backup._copy_sqlite(db, tmp_path / "copy", size)
    assert rows(tmp_path / "copy") == 200
    with pytest.raises(backup.RestoreError, match=f"source exceeds {size - 1} bytes"):
        backup._copy_sqlite(db, tmp_path / "copy2", size - 1)


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal"])
def test_the_files_beside_a_database_count(db, way, tmp_path, suffix):
    size = db.stat().st_size
    beside = db.with_name(db.name + suffix)
    beside.write_bytes(bytes(500))
    index = 32 * 1024 if suffix == "-wal" else 0  # SQLite makes a -shm file for a -wal file
    backup._copy_sqlite(db, tmp_path / "copy", size + 500 + index)
    with pytest.raises(backup.RestoreError, match=f"and journals exceed {size + 499} bytes"):
        backup._copy_sqlite(db, tmp_path / "copy2", size + 499)
    beside.unlink()
    beside.symlink_to(tmp_path)
    with pytest.raises(backup.RestoreError, match=f"{suffix}: SQLite sidecar is not a regular"):
        backup._copy_sqlite(db, tmp_path / "copy3", 1024**2)


def test_room_for_what_a_database_has_not_filed_yet(db, way, tmp_path):
    """The copy is larger than the file: the pages from the -wal file are in it."""
    writer = sqlite3.connect(db)
    try:
        writer.execute("pragma journal_mode=wal")
        writer.execute("pragma wal_autocheckpoint=0")
        writer.executemany("insert into m values (?)", [("n" * 400,)] * 200)
        writer.commit()
        limit = sum(p.stat().st_size for p in db.parent.iterdir())
        backup._copy_sqlite(db, tmp_path / "copy", limit)
        assert rows(tmp_path / "copy") == 400
        assert (tmp_path / "copy").stat().st_size > db.stat().st_size
        with pytest.raises(backup.RestoreError, match=f"and journals exceed {limit - 1} bytes"):
            backup._copy_sqlite(db, tmp_path / "copy2", limit - 1)
    finally:
        writer.close()


@pytest.mark.parametrize("what", ["other file", "link", "pipe", "hard link", "journal"])
def test_a_database_replaced_during_the_copy(db, way, tmp_path, monkeypatch, what):
    real, done = sqlite3.connect, []

    def connect(database, *args, **kwargs):
        con = real(database, *args, **kwargs)
        if str(database).startswith("file:") and not done:
            done.append(con.execute("select count(*) from m").fetchone())
            if what == "hard link":
                (tmp_path / "second name").hardlink_to(db)
            elif what == "journal":
                db.with_name(db.name + "-shm").write_bytes(bytes(1024**2))
            else:
                db.rename(tmp_path / "parked")
                if what == "link":
                    db.symlink_to(tmp_path / "parked")
                elif what == "pipe":
                    os.mkfifo(db)
                else:
                    db.write_bytes((tmp_path / "parked").read_bytes())
        return con

    monkeypatch.setattr(backup.sqlite3, "connect", connect)
    message = "journals exceed" if what == "journal" else "SQLite source changed during backup"
    with pytest.raises(backup.RestoreError, match=message):
        backup._copy_sqlite(db, tmp_path / "copy", 1024**2)
    assert done == [(200,)]


def test_a_copy_that_takes_too_long(db, way, tmp_path, monkeypatch):
    """The clock runs out between two steps of the copy, not before it."""
    con = sqlite3.connect(db)
    con.executemany("insert into m values (?)", [("w" * 4000,)] * 1200)  # more than 256 pages
    con.commit()
    con.close()
    clock = iter([0.0, 899.0, 901.0])
    seen = []

    class Time:
        @staticmethod
        def monotonic():
            seen.append(next(clock))
            return seen[-1]

    monkeypatch.setattr(backup, "time", Time)
    with pytest.raises(backup.RestoreError, match="SQLite backup exceeded 900 seconds"):
        backup._copy_sqlite(db, tmp_path / "copy", 64 * 1024**2)
    assert seen == [0.0, 899.0, 901.0]


def test_the_database_gets_the_room_that_the_other_files_leave(db, folder, monkeypatch):
    size = db.stat().st_size
    items = [backup.Item("o", folder, "dir"), backup.Item("m", db, "sqlite")]
    used = sum(map(len, FILES.values()))
    out = folder.parent / "both.tar.gz"
    manifest = backup.create(items, out)
    assert manifest["items"][1]["integrity"] == "ok"
    data = contents(out)[0]["items/m"]
    assert manifest["checksums"]["items/m"] == sha(data) and len(data) == size
    monkeypatch.setattr(backup, "MAX_EXPANDED_BYTES", used + size - 1)
    with pytest.raises(backup.RestoreError, match=f"SQLite source exceeds {size - 1} bytes"):
        backup.create(items, out)
    monkeypatch.setattr(backup, "MAX_MEMBER_BYTES", 100)
    with pytest.raises(backup.RestoreError, match="SQLite source exceeds 100 bytes"):
        backup.create(items, out)


# -- small parts ----------------------------------------------------------------------------------


def test_extra_files_are_for_the_owner_only():
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        backup._add_bytes(tar, "profile.yaml", b"name: x\n")
        (info,) = tar.getmembers()
    assert (info.mode, info.size, info.name) == (0o600, 8, "profile.yaml")


def test_the_rights_of_new_files_are_as_before_also_after_a_failure(folder, monkeypatch):
    old = os.umask(0o027)
    try:
        save(folder)
        monkeypatch.setattr(backup, "MAX_MEMBER_BYTES", 1)
        with pytest.raises(backup.RestoreError):
            save(folder)
        assert os.umask(0o027) == 0o027
    finally:
        os.umask(old)

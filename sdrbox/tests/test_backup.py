import io
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest
from helpers import next_file_tick

from sdrbox import backup


@pytest.fixture
def box(tmp_path):
    """A fake /etc and /var/lib with the files a box has."""
    etc = tmp_path / "etc" / "sdrbox"
    etc.mkdir(parents=True)
    db = tmp_path / "var" / "messages.db"
    db.parent.mkdir(parents=True)
    owrx = tmp_path / "owrx"
    owrx.mkdir()
    (owrx / "settings.json").write_text('{"sdrs": {}}')
    (owrx / "users.json").write_text("[]")
    stations = etc / "stations.yaml"
    stations.write_text(
        "devices: {}\nstations: {}\n"
        f"store: {{db: {db}}}\nopenwebrx: {{settings: {owrx / 'settings.json'}}}\n"
    )
    (etc / "token").write_text("secret\n")
    con = sqlite3.connect(db)
    con.execute("create table m (x text)")
    con.execute("insert into m values ('hello')")
    con.commit()
    con.close()
    return SimpleNamespace(root=tmp_path, stations=stations, db=db, owrx=owrx, etc=etc)


def test_default_items_follow_the_stations_file(box, monkeypatch):
    monkeypatch.setattr(
        backup,
        "_service_identity",
        lambda: (box.db.stat().st_uid, {box.db.stat().st_gid}),
    )
    items = {i.name: i for i in backup.default_items(box.stations)}
    assert items["messages"].path == box.db and items["messages"].kind == "sqlite"
    assert items["reception"].path == box.db.with_name("reception.db")
    assert items["networks"].path == box.db.with_name("networks.db")
    assert items["occupancy"].path == box.db.with_name("occupancy.db")
    assert items["radio-history"].path == box.db.with_name("radiohistory.db")
    assert items["openwebrx"].path == box.owrx
    assert items["stations"].path == box.stations
    broken = box.root / "broken.yaml"
    broken.write_text("stations: [")
    names = {i.name for i in backup.default_items(broken)}
    assert {"messages", "openwebrx", "stations"} <= names


def test_default_items_skip_duplicate_stations_in_etc_sdrbox():
    names = [i.name for i in backup.default_items(Path("/etc/sdrbox/stations.yaml"))]
    assert "stations" not in names and "sdrbox-etc" in names


def test_create_restore_round_trip(box, monkeypatch):
    items = [
        backup.Item("sdrbox-etc", box.etc, "dir"),
        backup.Item("messages", box.db, "sqlite"),
        backup.Item("openwebrx", box.owrx, "dir"),
        backup.Item("gone", box.root / "missing.conf", "file"),
    ]
    archive = box.root / "out" / "b.tar.gz"
    manifest = backup.create(items, archive)
    assert [i["name"] for i in manifest["items"]] == ["sdrbox-etc", "messages", "openwebrx"]
    assert manifest["missing"] == [str(box.root / "missing.conf")]
    assert archive.stat().st_mode & 0o777 == 0o600
    target = box.root / "restored"
    plan = dict((str(d), n) for n, d in backup.plan_restore(archive, target))
    restored_db = target / box.db.relative_to("/")
    assert str(restored_db) in plan
    written = backup.restore(archive, target)
    assert len(written) == len(plan)
    con = sqlite3.connect(restored_db)
    assert con.execute("select x from m").fetchall() == [("hello",)]
    con.close()
    assert (target / box.etc.relative_to("/") / "token").read_text() == "secret\n"
    # Restoring again leaves identical files alone and keeps the ones it replaces.
    owrx_settings = target / box.owrx.relative_to("/") / "settings.json"
    assert backup.restore(archive, target) == []
    assert not list(owrx_settings.parent.glob("settings.json.before-restore-*"))
    owrx_settings.write_text("changed")
    existing = owrx_settings.stat()
    chown = Mock()
    monkeypatch.setattr(backup.os, "geteuid", lambda: 0)
    monkeypatch.setattr(backup.os, "fchown", chown)
    assert backup.restore(archive, target) == [owrx_settings]
    chown.assert_any_call(ANY, existing.st_uid, existing.st_gid)
    assert list(owrx_settings.parent.glob("settings.json.before-restore-*"))


def test_restore_ownership_uses_local_service_accounts(tmp_path, monkeypatch):
    token = tmp_path / "etc/sdrbox/token"
    db = tmp_path / "var/lib/sdrbox/messages.db"
    monkeypatch.setattr(backup, "_TOKEN", token)
    monkeypatch.setattr(backup, "_MESSAGES", db)
    groups = {"plugdev": SimpleNamespace(gr_gid=89)}
    users = {"sdr": SimpleNamespace(pw_uid=987)}
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrnam=groups.__getitem__))
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=users.__getitem__))
    ops = Mock()
    ops.geteuid.return_value = 0
    monkeypatch.setattr(backup, "os", ops)

    backup._restore_permissions(12, token, 0o777)
    ops.fchown.assert_called_once_with(12, 0, 89)
    ops.fchmod.assert_called_once_with(12, 0o640)
    ops.reset_mock()
    backup._restore_permissions(13, db, 0o777)
    ops.fchown.assert_called_once_with(13, 987, 89)
    ops.fchmod.assert_called_once_with(13, 0o600)
    # Who may transmit stays with root, whatever the archive says; the people log in with
    # a file of the dashboard's.
    for path, uid, mode in ((backup._TRANSMITTERS, 0, 0o640), (backup._ACCOUNTS, 987, 0o600)):
        ops.reset_mock()
        backup._restore_permissions(13, path, 0o777)
        ops.fchown.assert_called_once_with(13, uid, 89)
        ops.fchmod.assert_called_once_with(13, mode)

    ops.reset_mock()
    backup._restore_permissions(14, tmp_path / "offline/etc/sdrbox/token", 0o4600)
    ops.fchmod.assert_called_once_with(14, 0o600)
    users.clear()
    backup._restore_permissions(15, db, 0o777)
    ops.fchmod.assert_called_with(15, 0o600)
    ops.geteuid.return_value = 1000
    backup._restore_permissions(16, token, 0o640)
    ops.fchown.assert_not_called()


def test_restore_ownership_preserves_existing_file(tmp_path, monkeypatch):
    target = tmp_path / "custom.db"
    target.write_bytes(b"original")
    existing = target.stat()
    ops = Mock()
    ops.geteuid.return_value = 0
    monkeypatch.setattr(backup, "os", ops)
    groups = {"plugdev": SimpleNamespace(gr_gid=89)}
    users = {"sdr": SimpleNamespace(pw_uid=987)}
    monkeypatch.setitem(sys.modules, "grp", SimpleNamespace(getgrnam=groups.__getitem__))
    monkeypatch.setitem(sys.modules, "pwd", SimpleNamespace(getpwnam=users.__getitem__))
    backup._restore_permissions(17, target, 0o600)
    ops.fchown.assert_called_once_with(17, existing.st_uid, existing.st_gid)
    monkeypatch.setattr(backup, "_MESSAGES", target)
    backup._restore_permissions(18, target, 0o777)
    ops.fchown.assert_called_with(18, 987, 89)
    ops.fchmod.assert_called_with(18, 0o600)
    monkeypatch.setattr(backup, "_TOKEN", target)
    backup._restore_permissions(19, target, 0o777)
    ops.fchown.assert_called_with(19, 0, 89)
    ops.fchmod.assert_called_with(19, 0o640)
    ops.reset_mock()
    ops.geteuid.return_value = 1000
    backup._restore_permissions(17, target, 0o600)
    ops.fchown.assert_not_called()


def test_new_generic_restore_inherits_destination_directory_owner(tmp_path, monkeypatch):
    parent = tmp_path / "service-state"
    parent.mkdir()
    owner = parent.stat()
    target = parent / "calibration.json"
    ops = Mock()
    ops.geteuid.return_value = 0
    monkeypatch.setattr(backup, "os", ops)
    backup._restore_permissions(
        21,
        target,
        0o664,
        existing=None,
        logical=Path("/var/lib/sdrbox/calibration/calibration.json"),
        parent=owner,
    )
    ops.fchown.assert_called_once_with(21, owner.st_uid, owner.st_gid)
    ops.fchmod.assert_called_once_with(21, 0o664)


def evil_archive(
    path: Path,
    member: str,
    manifest: dict | None = None,
    payload: bytes = b"hi",
    mode: int = 0o600,
):
    with tarfile.open(path, "w:gz") as tar:
        data = json.dumps(
            manifest or {"format": 1, "items": [{"name": "x", "path": "/etc/x", "kind": "file"}]}
        ).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo(member)
        info.size = len(payload)
        info.mode = mode
        tar.addfile(info, io.BytesIO(payload))


@pytest.mark.parametrize(
    "member,manifest,msg",
    [
        ("../../etc/passwd", None, "refusing"),
        ("/etc/passwd", None, "refusing"),
        ("items/other/file", None, "not in the manifest"),
        ("items/x", {"format": 9, "items": []}, "format 9"),
        ("items/x", {"format": 1, "items": [{"name": "x", "path": "rel/x", "kind": "file"}]},
         "absolute"),
    ],
)  # fmt: skip
def test_restore_refuses_bad_archives(tmp_path, member, manifest, msg):
    arc = tmp_path / "bad.tar.gz"
    evil_archive(arc, member, manifest)
    with pytest.raises(backup.RestoreError, match=msg):
        backup.plan_restore(arc, tmp_path / "root")


def test_restore_confines_manifest_to_destination(tmp_path):
    arc = tmp_path / "bad.tar.gz"
    root = tmp_path / "root"
    root.mkdir()
    item = {"name": "x", "path": "/../outside", "kind": "file"}
    evil_archive(arc, "items/x", {"format": 1, "items": [item]})
    with pytest.raises(backup.RestoreError, match="unsafe"):
        backup.plan_restore(arc, root)
    (root / "etc").symlink_to(tmp_path, target_is_directory=True)
    evil_archive(arc, "items/x")
    with pytest.raises(backup.RestoreError, match="symlink"):
        backup.restore(arc, root)
    assert not (tmp_path / "x").exists()


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_restore_refuses_parent_replaced_by_symlink_after_plan(tmp_path, monkeypatch):
    arc = tmp_path / "raced.tar.gz"
    item = {
        "name": "x",
        "path": "/var/lib/sdrbox/calibration/payload",
        "kind": "file",
    }
    evil_archive(arc, "items/x", {"format": 1, "items": [item]})
    root = tmp_path / "root"
    parent = root / "var/lib/sdrbox/calibration"
    parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    parked = parent.with_name("calibration-parked")
    original_plan = backup.plan_restore

    def raced_plan(archive, destination=Path("/")):
        steps = original_plan(archive, destination)
        parent.rename(parked)
        parent.symlink_to(outside, target_is_directory=True)
        return steps

    monkeypatch.setattr(backup, "plan_restore", raced_plan)
    with pytest.raises(backup.RestoreError, match="unsafe restore parent"):
        backup.restore(arc, root)
    assert not (outside / "payload").exists()


def test_restore_refuses_archives_without_manifest(tmp_path):
    arc = tmp_path / "plain.tar.gz"
    with tarfile.open(arc, "w:gz") as tar:
        tar.add(__file__, arcname="x.py")
    with pytest.raises(backup.RestoreError, match="not an sdrbox backup"):
        backup.plan_restore(arc)


@pytest.mark.parametrize(
    "limit,value,message",
    [
        ("MAX_MEMBER_BYTES", 1, "member .* limit"),
        ("MAX_EXPANDED_BYTES", 1, "expand"),
        ("MAX_MEMBERS", 1, "more than"),
    ],
)
def test_restore_bounds_archive_expansion(tmp_path, monkeypatch, limit, value, message):
    arc = tmp_path / "bounded.tar.gz"
    evil_archive(arc, "items/x")
    monkeypatch.setattr(backup, limit, value)
    with pytest.raises(backup.RestoreError, match=message):
        backup.plan_restore(arc)
    assert any(message.split()[0] in problem for problem in backup.verify(arc))


def test_restore_bounds_compressed_and_metadata_sizes(tmp_path, monkeypatch):
    arc = tmp_path / "bounded.tar.gz"
    evil_archive(arc, "items/x")
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", arc.stat().st_size - 1)
    with pytest.raises(backup.RestoreError, match="compressed archive"):
        backup.plan_restore(arc)
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", arc.stat().st_size)
    monkeypatch.setattr(backup, "MAX_METADATA_BYTES", 1)
    with pytest.raises(backup.RestoreError, match="metadata"):
        backup.plan_restore(arc)


def test_preflight_rejects_large_pax_before_tarfile_parses_it(tmp_path, monkeypatch):
    arc = tmp_path / "pax.tar.gz"
    with tarfile.open(arc, "w:gz") as tar:
        data = json.dumps({"format": 1, "items": []}).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        info.pax_headers = {"comment": "x" * 4096}
        tar.addfile(info, io.BytesIO(data))
    monkeypatch.setattr(backup, "MAX_METADATA_BYTES", 128)
    with pytest.raises(backup.RestoreError, match="tar extension"):
        backup.plan_restore(arc)


def test_preflight_caps_aggregate_pax_metadata(tmp_path, monkeypatch):
    arc = tmp_path / "many-pax.tar.gz"
    with tarfile.open(arc, "w:gz") as tar:
        for number in range(3):
            # Raw global PAX records are consumed and merged by tarfile before
            # it yields a normal member. Each is individually below the cap;
            # their aggregate is the resource boundary under test.
            payload = f"64 key{number}={'x' * 54}\n".encode()
            info = tarfile.TarInfo(f"pax-{number}")
            info.type = tarfile.XGLTYPE
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
    monkeypatch.setattr(backup, "MAX_METADATA_BYTES", 128)
    with pytest.raises(backup.RestoreError, match="extension metadata"):
        backup.plan_restore(arc)


def test_restore_uses_one_immutable_source_snapshot(tmp_path, monkeypatch):
    original = tmp_path / "original.tar.gz"
    replacement = tmp_path / "replacement.tar.gz"
    manifest = {"format": 1, "items": [{"name": "x", "path": "/etc/x", "kind": "file"}]}
    evil_archive(original, "items/x", manifest, b"first")
    evil_archive(replacement, "items/x", manifest, b"second")
    root = tmp_path / "root"
    real_plan = backup.plan_restore

    def swap_after_plan(staged, destination=Path("/")):
        steps = real_plan(staged, destination)
        original.unlink()
        replacement.rename(original)
        return steps

    monkeypatch.setattr(backup, "plan_restore", swap_after_plan)
    backup.restore(original, root)
    assert (root / "etc/x").read_bytes() == b"first"


def test_create_streams_files_without_read_bytes(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"stream-me" * 100_000)
    original_read_bytes = Path.read_bytes

    def no_whole_file_read(path):
        if path == source:
            raise AssertionError("backup input must be streamed")
        return original_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", no_whole_file_read)
    archive = tmp_path / "streamed.tar.gz"
    assert backup.create([backup.Item("x", source, "file")], archive)["problems"] == []


def test_default_stations_source_is_not_resolved_through_a_link(tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("devices: {}\nstations: {}\n# root-only material\n")
    stations = tmp_path / "stations.yaml"
    stations.symlink_to(secret)
    item = next(item for item in backup.default_items(stations) if item.name == "stations")
    assert item.path == stations.absolute()
    archive = tmp_path / "safe.tar.gz"
    manifest = backup.create([item], archive)
    assert str(stations.absolute()) in manifest["skipped"]
    with tarfile.open(archive, "r:gz") as tar:
        assert "items/stations" not in tar.getnames()


def test_untrusted_config_cannot_redirect_root_backup_sources(tmp_path):
    stations = tmp_path / "stations.yaml"
    stations.write_text(
        "devices: {}\n"
        "stations: {}\n"
        "store: {path: /etc/passwd}\n"
        "openwebrx: {settings: /etc/shadow/settings.json}\n"
    )
    items = {item.name: item for item in backup.default_items(stations)}
    assert items["messages"].path != Path("/etc/passwd")
    assert items["openwebrx"].path != Path("/etc/shadow")


def test_create_rejects_a_source_changed_during_read(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"before")
    real_addfile = backup.tarfile.TarFile.addfile
    changed = False

    def mutate_after_read(tar, info, fileobj=None):
        nonlocal changed
        result = real_addfile(tar, info, fileobj)
        if info.name == "items/x" and not changed:
            changed = True
            next_file_tick()
            source.write_bytes(b"after!")
        return result

    monkeypatch.setattr(backup.tarfile.TarFile, "addfile", mutate_after_read)
    with pytest.raises(backup.RestoreError, match="changed while"):
        backup.create([backup.Item("x", source, "file")], tmp_path / "changed.tar.gz")


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs pinned fd paths")
def test_sqlite_backup_uses_the_opened_inode_across_an_aba_swap(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    alternate = tmp_path / "alternate.db"
    parked = tmp_path / "parked.db"
    for path, value in ((source, "first"), (alternate, "second")):
        connection = sqlite3.connect(path)
        connection.execute("create table values_ (value text)")
        connection.execute("insert into values_ values (?)", (value,))
        connection.commit()
        connection.close()
    real_connect = backup.sqlite3.connect
    raced = False

    def connect_with_swap(database, *args, **kwargs):
        nonlocal raced
        if str(database).startswith("file:/proc/self/fd/") and not raced:
            raced = True
            source.rename(parked)
            alternate.rename(source)
            connection = real_connect(database, *args, **kwargs)
            source.rename(alternate)
            parked.rename(source)
            return connection
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(backup.sqlite3, "connect", connect_with_swap)
    copied = tmp_path / "copy.db"
    backup._copy_sqlite(source, copied, 1024**2)
    connection = real_connect(copied)
    try:
        assert connection.execute("select value from values_").fetchone() == ("first",)
    finally:
        connection.close()


def test_sqlite_backup_rejects_unsafe_or_oversized_sidecars(tmp_path):
    source = tmp_path / "source.db"
    connection = sqlite3.connect(source)
    connection.execute("create table values_ (value text)")
    connection.commit()
    connection.close()
    victim = tmp_path / "victim"
    victim.write_bytes(b"not a journal")
    wal = source.with_name(source.name + "-wal")
    wal.symlink_to(victim)
    with pytest.raises(backup.RestoreError, match="sidecar is not a regular file"):
        backup._copy_sqlite(source, tmp_path / "copy.db", 1024**2)
    wal.unlink()
    wal.write_bytes(b"x" * 4096)
    with pytest.raises(backup.RestoreError, match="source and journals exceed"):
        backup._copy_sqlite(source, tmp_path / "copy.db", source.stat().st_size + 1024)


def test_sqlite_backup_has_a_wall_clock_budget(tmp_path, monkeypatch):
    source = tmp_path / "source.db"
    connection = sqlite3.connect(source)
    connection.execute("create table values_ (value text)")
    connection.commit()
    connection.close()
    monkeypatch.setattr(backup, "SQLITE_BACKUP_TIMEOUT", -1.0)
    with pytest.raises(backup.RestoreError, match="SQLite backup exceeded"):
        backup._copy_sqlite(source, tmp_path / "copy.db", 1024**2)


def test_create_preserves_previous_output_on_cap_and_refuses_symlink(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"incompressible-enough" * 100)
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"previous")
    monkeypatch.setattr(backup, "MAX_ARCHIVE_BYTES", 32)
    with pytest.raises(backup.RestoreError, match="compressed archive"):
        backup.create([backup.Item("x", source, "file")], archive)
    assert archive.read_bytes() == b"previous"

    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    link = tmp_path / "linked.tar.gz"
    link.symlink_to(victim)
    with pytest.raises(backup.RestoreError, match="non-regular archive destination"):
        backup.create([], link)
    assert victim.read_bytes() == b"keep"


def test_create_portable_output_fallback_does_not_require_fchmod(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.write_bytes(b"portable")
    monkeypatch.setattr(backup, "_secure_dirfd_available", lambda: False)
    monkeypatch.delattr(backup.os, "fchmod")
    archive = tmp_path / "portable.tar.gz"
    assert backup.create([backup.Item("x", source, "file")], archive)["problems"] == []


def test_snapshot_portable_fallback_does_not_require_fchmod(tmp_path, monkeypatch):
    archive = tmp_path / "portable.tar.gz"
    archive.write_bytes(b"archive")
    monkeypatch.setattr(backup, "_secure_dirfd_available", lambda: False)
    monkeypatch.delattr(backup.os, "fchmod")
    with backup.snapshot_archive(archive) as staged:
        assert staged.read_bytes() == b"archive"


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_create_refuses_file_swapped_to_symlink(tmp_path, monkeypatch):
    source_dir = tmp_path / "source"
    source_dir.mkdir()
    payload = source_dir / "payload"
    payload.write_bytes(b"ordinary")
    outside = tmp_path / "outside"
    outside.write_bytes(b"root secret")
    real_open = backup.os.open
    raced = False

    def swap_then_open(path, flags, *args, **kwargs):
        nonlocal raced
        if path == "payload" and kwargs.get("dir_fd") is not None and not raced:
            raced = True
            payload.unlink()
            payload.symlink_to(outside)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(backup.os, "open", swap_then_open)
    with pytest.raises(backup.RestoreError, match="changed during backup"):
        backup.create([backup.Item("x", source_dir, "dir")], tmp_path / "out.tar.gz")
    assert outside.read_bytes() == b"root secret"


def test_directory_backup_skips_multiply_linked_files(tmp_path):
    outside = tmp_path / "outside-secret"
    outside.write_bytes(b"secret")
    source = tmp_path / "source"
    source.mkdir()
    linked = source / "linked-secret"
    linked.hardlink_to(outside)
    archive = tmp_path / "out.tar.gz"
    manifest = backup.create([backup.Item("x", source, "dir")], archive)
    assert str(linked) in manifest["skipped"]
    with tarfile.open(archive, "r:gz") as tar:
        assert "items/x/linked-secret" not in tar.getnames()


def test_single_file_backup_refuses_multiply_linked_source(tmp_path):
    outside = tmp_path / "outside-secret"
    outside.write_bytes(b"secret")
    linked = tmp_path / "linked-secret"
    linked.hardlink_to(outside)
    with pytest.raises(backup.RestoreError, match="multiply linked backup source"):
        backup.create([backup.Item("x", linked, "file")], tmp_path / "out.tar.gz")


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_wide_directory_does_not_hold_one_fd_per_sibling(tmp_path):
    source = tmp_path / "wide"
    source.mkdir()
    for number in range(200):
        child = source / str(number)
        child.mkdir()
        (child / "entry").touch()

    # pytest may already hold more than 64 descriptors in a randomized suite.
    # Apply the traversal budget only to a fresh interpreter.
    probe = """
import resource
import sys
from pathlib import Path
from sdrbox import backup

soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
limit = 64 if soft == resource.RLIM_INFINITY else min(soft, 64)
resource.setrlimit(resource.RLIMIT_NOFILE, (limit, hard))
source = Path(sys.argv[1])
backup.create([backup.Item("x", source, "dir")], source.with_suffix(".tar.gz"))
"""
    subprocess.run([sys.executable, "-c", probe, source], close_fds=True, check=True, timeout=30)
    with tarfile.open(tmp_path / "wide.tar.gz", "r:gz") as archive:
        assert set(archive.getnames()) == {"manifest.json"} | {
            f"items/x/{number}/entry" for number in range(200)
        }


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="needs Linux descriptor counts")
def test_repeated_directory_backups_release_descriptors(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "entry").write_text("payload")
    before = len(os.listdir("/proc/self/fd"))
    for number in range(3):
        backup.create([backup.Item("x", source, "dir")], tmp_path / f"{number}.tar.gz")
    assert len(os.listdir("/proc/self/fd")) <= before


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_existing_destination_fifo_swap_cannot_block(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.write_bytes(b"old")
    parent_fd = backup.os.open(tmp_path, backup.os.O_RDONLY | backup.os.O_DIRECTORY)
    real_open = backup.os.open
    raced = False

    def swap_then_open(path, flags, *args, **kwargs):
        nonlocal raced
        if path == target.name and kwargs.get("dir_fd") == parent_fd and not raced:
            raced = True
            target.unlink()
            target.parent.joinpath(target.name).touch()
            target.unlink()
            import os

            os.mkfifo(target)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(backup.os, "open", swap_then_open)
    try:
        with pytest.raises(backup.RestoreError, match="changed while being opened"):
            backup._existing_at(parent_fd, target.name)
    finally:
        backup.os.close(parent_fd)


def test_identical_root_config_has_safe_mode_in_offline_root(tmp_path):
    arc = tmp_path / "mode.tar.gz"
    manifest = {
        "format": 1,
        "items": [{"name": "config", "path": "/etc/sdr-box.conf", "kind": "file"}],
    }
    evil_archive(arc, "items/config", manifest, b"same", 0o777)
    target = tmp_path / "root/etc/sdr-box.conf"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"same")
    target.chmod(0o777)
    assert backup.restore(arc, tmp_path / "root") == [target]
    assert target.stat().st_mode & 0o777 == 0o644


def test_restore_refuses_multiply_linked_destination_without_mutating_outside(tmp_path):
    arc = tmp_path / "mode.tar.gz"
    manifest = {
        "format": 1,
        "items": [{"name": "config", "path": "/etc/sdr-box.conf", "kind": "file"}],
    }
    evil_archive(arc, "items/config", manifest, b"same", 0o777)
    outside = tmp_path / "outside"
    outside.write_bytes(b"same")
    outside.chmod(0o600)
    target = tmp_path / "root/etc/sdr-box.conf"
    target.parent.mkdir(parents=True)
    target.hardlink_to(outside)
    with pytest.raises(backup.RestoreError, match="multiply linked restore destination"):
        backup.restore(arc, tmp_path / "root")
    assert outside.read_bytes() == b"same"
    assert outside.stat().st_mode & 0o777 == 0o600


@pytest.mark.skipif(not backup._secure_dirfd_available(), reason="needs POSIX dir-fd APIs")
def test_new_restore_directories_inherit_parent_owner(tmp_path, monkeypatch):
    parent = tmp_path / "service-state"
    parent.mkdir()
    target = parent / "new" / "payload"
    chown = Mock()
    monkeypatch.setattr(backup.os, "geteuid", lambda: 0)
    monkeypatch.setattr(backup.os, "fchown", chown)
    with backup._open_parent_fd(target):
        pass
    owner = parent.stat()
    chown.assert_called_once_with(ANY, owner.st_uid, owner.st_gid)


def test_prune_keeps_newest(tmp_path):
    import os

    for i in range(5):
        p = tmp_path / f"sdrbox-backup-h-{i}.tar.gz"
        p.write_text("x")
        os.utime(p, (i, i))
    gone = backup.prune(tmp_path, 2)
    assert [p.name for p in gone] == [f"sdrbox-backup-h-{i}.tar.gz" for i in range(3)]
    assert backup.prune(tmp_path, 0) == []


def test_cli_backup_and_restore(box, tmp_path, monkeypatch):
    monkeypatch.setattr(
        backup,
        "default_items",
        lambda path: [
            backup.Item("sdrbox-etc", box.etc, "dir"),
            backup.Item("nothing", tmp_path / "nope", "file"),
        ],
    )
    out = io.StringIO()
    a = SimpleNamespace(config=str(box.stations), output=None, dir=str(tmp_path / "bk"), keep=1)
    assert backup.cmd_backup(a, out) == 0
    assert "Wrote" in out.getvalue() and "not present" in out.getvalue()
    arc = next((tmp_path / "bk").glob("sdrbox-backup-*.tar.gz"))
    out = io.StringIO()
    r = SimpleNamespace(archive=str(arc), dry_run=True, verify=False, root=str(tmp_path / "r"))
    assert backup.cmd_restore(r, out) == 0 and "would write" in out.getvalue()
    r.dry_run = False
    assert backup.cmd_restore(r, io.StringIO()) == 0
    assert (tmp_path / "r" / box.etc.relative_to("/") / "stations.yaml").exists()
    r.archive = str(tmp_path / "missing.tar.gz")
    assert backup.cmd_restore(r, io.StringIO()) == 2
    bad = SimpleNamespace(
        config=str(box.stations), output="/proc/forbidden/x.tgz", dir=None, keep=0
    )
    assert backup.cmd_backup(bad, io.StringIO()) == 1

import io
import json
import sqlite3
import sys
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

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


def test_default_items_follow_the_stations_file(box):
    items = {i.name: i for i in backup.default_items(box.stations)}
    assert items["messages"].path == box.db and items["messages"].kind == "sqlite"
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
    chown.assert_called_once_with(ANY, existing.st_uid, existing.st_gid)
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
    backup._restore_permissions(17, target, 0o600)
    ops.fchown.assert_called_once_with(17, existing.st_uid, existing.st_gid)
    monkeypatch.setattr(backup, "_MESSAGES", target)
    backup._restore_permissions(18, target, 0o777)
    ops.fchmod.assert_called_with(18, 0o600)
    monkeypatch.setattr(backup, "_TOKEN", target)
    backup._restore_permissions(19, target, 0o777)
    ops.fchmod.assert_called_with(19, 0o600 | (existing.st_mode & 0o040))
    ops.reset_mock()
    ops.geteuid.return_value = 1000
    backup._restore_permissions(17, target, 0o600)
    ops.fchown.assert_not_called()


def evil_archive(path: Path, member: str, manifest: dict | None = None):
    with tarfile.open(path, "w:gz") as tar:
        data = json.dumps(
            manifest or {"format": 1, "items": [{"name": "x", "path": "/etc/x", "kind": "file"}]}
        ).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
        info = tarfile.TarInfo(member)
        info.size = 2
        tar.addfile(info, io.BytesIO(b"hi"))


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


def test_restore_refuses_archives_without_manifest(tmp_path):
    arc = tmp_path / "plain.tar.gz"
    with tarfile.open(arc, "w:gz") as tar:
        tar.add(__file__, arcname="x.py")
    with pytest.raises(backup.RestoreError, match="not an sdrbox backup"):
        backup.plan_restore(arc)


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

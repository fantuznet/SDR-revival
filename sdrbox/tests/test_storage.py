import contextlib
import io
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sdrbox import storage


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(storage, "_lock", contextlib.nullcontext)
    original = storage._devno
    monkeypatch.setattr(
        storage,
        "_devno",
        lambda device: "8:1" if device == os.path.realpath("/dev/sdz1") else original(device),
    )


def recorder(fstype="ext4", rc=0, proc=None):
    calls = []
    part = {
        "name": os.path.realpath("/dev/sdz1"),
        "type": "part",
        "maj:min": "8:1",
        "ro": False,
        "label": storage.LABEL,
        "parttype": "0x83",
        "fstype": fstype,
        "mountpoints": [None],
        "uuid": "abc",
        "partuuid": "def",
        "size": 12345,
    }
    disk = {
        "name": "/dev/sdz",
        "type": "disk",
        "maj:min": "8:0",
        "serial": "abc",
        "tran": "usb",
        "label": None,
        "ro": False,
        "mountpoints": [None],
        "children": [part],
    }

    def run(cmd, **kw):
        calls.append(cmd)
        out = fstype if cmd[0] == "blkid" else ""
        if cmd[0] == "lsblk":
            out = json.dumps({"blockdevices": [disk]})
        if cmd[0] == "blkid" and "LABEL" in cmd:
            out = storage.LABEL
        if cmd[0] == "mount" and proc and not rc:
            proc.write_text(f"/dev/sdz1 {cmd[-1]} {fstype} rw 0 0\n")
        return subprocess.CompletedProcess(cmd, rc if cmd[0] == "mount" else 0, out, "boom")

    run.calls = calls
    run.disk = disk
    run.part = part
    return run


def test_data_dir_follows_sdr_box_conf(tmp_path):
    conf = tmp_path / "sdr-box.conf"
    conf.write_text("# x\nSDR_DATA=/data/sdr\n")
    assert storage.data_dir(conf) == storage.Path("/data/sdr")
    conf.write_text("SDR_DATA=relative\n")
    assert storage.data_dir(conf) == storage.DEFAULT_DATA
    assert storage.data_dir(tmp_path / "missing") == storage.DEFAULT_DATA


@pytest.mark.parametrize(
    "fs, mtype, has",
    [
        ("ext4", "ext4", "noatime"),
        ("vfat", "vfat", "uid=1001,gid=46,umask=0002"),
        ("exfat", "exfat", "gid=46"),
        ("ntfs", "ntfs3", "uid=1001"),
    ],
)
def test_mount_args(fs, mtype, has):
    t, opts = storage.mount_args(fs, 1001, 46)
    assert t == mtype and has in opts and "nosuid" in opts


def test_unsupported_filesystem():
    with pytest.raises(storage.StorageError, match="not supported"):
        storage.mount_args("iso9660", 1000, 1000)


def test_mount_makes_the_layout(tmp_path):
    proc = tmp_path / "mounts"
    proc.write_text("/dev/sda2 / ext4 rw 0 0\n")
    target = tmp_path / "srv" / "sdr"
    run = recorder("exfat", proc=proc)
    _dev, where, new = storage.mount("/dev/sdz1", target, run, proc)
    assert new and where == target
    mount_cmd = next(c for c in run.calls if c[0] == "mount")
    assert mount_cmd[:3] == ["mount", "-t", "exfat"] and mount_cmd[-2:] == [
        os.path.realpath("/dev/sdz1"),
        str(target),
    ]
    assert all((target / d).is_dir() for d in storage.LAYOUT)
    assert storage.is_data_disk(target)
    # Already mounted there: nothing to do.
    proc.write_text(f"/dev/sdz1 {target} exfat rw 0 0\n")
    assert storage.mount("/dev/sdz1", target, recorder(), proc)[2] is False


def test_mount_refuses_a_disk_mounted_elsewhere(tmp_path):
    proc = tmp_path / "mounts"
    proc.write_text("/dev/sdz1 /media/usb vfat rw 0 0\n")
    with pytest.raises(storage.StorageError, match="already mounted on /media/usb"):
        storage.mount("/dev/sdz1", tmp_path / "t", recorder(), proc)


def test_mount_next_to_a_live_persistence_file(tmp_path):
    proc = tmp_path / "mounts"
    proc.write_text("/dev/sdz1 /run/live/persistence/sdz1 vfat rw 0 0\n")
    run = recorder("vfat", proc=proc)
    assert storage.mount("/dev/sdz1", tmp_path / "t", run, proc)[2] is True
    assert ["mount", "--bind", "/run/live/persistence/sdz1", str(tmp_path / "t")] in run.calls


def test_mount_failure_is_reported(tmp_path):
    proc = tmp_path / "mounts"
    proc.write_text("")
    with pytest.raises(storage.StorageError, match="boom"):
        storage.mount("/dev/sdz1", tmp_path / "t", recorder(rc=32), proc)


def test_no_disk(monkeypatch):
    monkeypatch.setattr(storage, "find_device", lambda *a, **k: None)
    with pytest.raises(storage.StorageError, match="no disk labelled SDRBOX-DATA"):
        storage.mount()


@pytest.mark.parametrize(
    "fs, tool",
    [("ext4", "e2label"), ("vfat", "fatlabel"), ("exfat", "exfatlabel"), ("ntfs", "ntfslabel")],
)
def test_relabel(fs, tool):
    assert storage.relabel_cmd("/dev/sdz1", fs)[0] == tool


@pytest.mark.parametrize("path", ["/", "/boot", "/run/live/medium", "[SWAP]", "/media/photos"])
def test_prepare_refuses_the_system_disk(path):
    run = recorder()
    run.disk["children"].append(dict(run.part, mountpoints=[path], **{"maj:min": "8:2"}))
    with pytest.raises(storage.StorageError, match="in use"):
        storage.prepare("/dev/sdz1", "ext4", run)
    assert all(call[0] == "lsblk" for call in run.calls)


def test_prepare_formats():
    run = recorder()
    assert storage.prepare("/dev/sdz1", "exfat", run).startswith("mkfs.exfat -L SDRBOX-DATA")
    assert storage.prepare("/dev/sdz1", None, run).startswith("e2label")


def test_prepare_rejects_regular_files(tmp_path):
    file = tmp_path / "photo"
    file.write_bytes(b"unrelated")
    run = recorder()
    with pytest.raises(storage.StorageError, match="not a block device"):
        storage.prepare(str(file), "ext4", run)
    assert run.calls == [] and file.read_bytes() == b"unrelated"


@pytest.mark.parametrize("response", ["", "{}", '{"blockdevices": [{"name":"unknown"}]}'])
def test_prepare_fails_closed_on_unknown_topology(response):
    def unreadable(cmd):
        assert cmd[0] == "lsblk"
        return subprocess.CompletedProcess(cmd, 0, response, "")

    with pytest.raises(storage.StorageError, match="incomplete"):
        storage.prepare("/dev/sdz1", "ext4", unreadable)


def test_prepare_rejects_whole_disks_holders_and_changed_identity(monkeypatch):
    run = recorder()
    run.part["children"] = [{"type": "crypt"}]
    with pytest.raises(storage.StorageError, match="partition"):
        storage.prepare("/dev/sdz1", "ext4", run)
    run.part.pop("children")
    monkeypatch.setattr(storage, "_devno", lambda device: "8:0")
    with pytest.raises(storage.StorageError, match="partition"):
        storage.prepare("/dev/sdz", "ext4", run)
    monkeypatch.setattr(storage, "_devno", lambda device: "8:1")

    def swapped(cmd):
        result = run(cmd)
        run.disk["serial"] = "replacement"
        return result

    with pytest.raises(storage.StorageError, match="changed"):
        storage.prepare("/dev/sdz1", "ext4", swapped)
    assert all(call[0] == "lsblk" for call in run.calls)


def test_layout_preserves_existing_files_and_permissions(tmp_path):
    (tmp_path / "iq").mkdir()
    with pytest.raises(storage.StorageError, match="conflicting"):
        storage.make_layout(tmp_path, False, 0)
    (tmp_path / storage.MARK).write_text("existing")
    storage.make_layout(tmp_path, False, 0)
    assert (tmp_path / storage.MARK).read_text() == "existing"


def test_posix_profiles_directory_is_root_controlled(tmp_path, monkeypatch):
    chown = Mock()
    monkeypatch.setattr(storage.os, "fchown", chown)
    storage.make_layout(tmp_path, True, 46)
    profiles = tmp_path / "profiles"
    assert profiles.stat().st_mode & 0o7777 == 0o750
    assert any(call.args[1:] == (0, 46) for call in chown.call_args_list)
    assert (tmp_path / "captures").stat().st_mode & 0o7777 == 0o2775

    # An old group-writable layout is tightened every time it is adopted.
    profiles.chmod(0o2775)
    storage.make_layout(tmp_path, True, 46)
    assert profiles.stat().st_mode & 0o7777 == 0o750


@pytest.mark.parametrize("name", [storage.MARK, "iq"])
def test_unsafe_layout_is_unmounted(tmp_path, name, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (target / name).symlink_to(outside, target_is_directory=True)
    except OSError:
        # Windows without Create symbolic links permission.
        original = storage.Path.is_symlink
        monkeypatch.setattr(storage.Path, "is_symlink", lambda p: p == target / name or original(p))
    proc = tmp_path / "mounts"
    proc.write_text("")
    run = recorder("vfat", proc=proc)
    with pytest.raises(storage.StorageError, match="unsafe"):
        storage.mount("/dev/sdz1", target, run, proc)
    assert run.calls[-1] == ["umount", str(target)]
    assert not list(outside.iterdir())


@pytest.mark.parametrize("mode", ["normal", "corrupt", "exfat", "sync-failed"])
def test_storage_save_retention(monkeypatch, tmp_path, mode):
    from sdrbox import backup, profile

    run = recorder("exfat" if mode == "exfat" else "ext4")

    def simulated(cmd):
        result = run(cmd)
        if mode == "sync-failed" and cmd[0] == "sync":
            result.returncode = 1
        return result

    monkeypatch.setattr(storage, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(storage, "mounted_device", lambda target: "/dev/sdz1")
    monkeypatch.setattr(storage, "_run", simulated)
    monkeypatch.setattr(storage.platform, "node", lambda: "radio")
    monkeypatch.setattr(storage, "copy_validation", lambda target: 0)
    monkeypatch.setattr(profile, "export_to_disk", lambda *args, **kwargs: "profile")
    monkeypatch.setattr(backup, "default_items", lambda config: [])

    def create(items, path):
        assert mode != "exfat"
        path.write_bytes(b"test archive")
        return {"items": [], "problems": ["corrupt"] if mode == "corrupt" else []}

    monkeypatch.setattr(backup, "create", create)
    storage.make_layout(tmp_path, False, 0)
    directory = tmp_path / "backups"
    old = directory / "sdrbox-backup-radio-20200101-010101.tar.gz"
    other = directory / "sdrbox-backup-radio-pi-20200101-010101.tar.gz"
    old.touch()
    other.touch()
    out = io.StringIO()
    rc = storage.cmd_save(SimpleNamespace(config="stations", keep=1), out)
    assert rc == int(mode in ("corrupt", "sync-failed"))
    assert old.exists() == (mode != "normal")
    assert other.exists()
    if mode in ("corrupt", "exfat"):
        assert set(directory.iterdir()) == {old, other}
    if mode == "exfat":
        assert "skipped" in out.getvalue()


def test_conflicting_mounts_and_labels(tmp_path):
    proc = tmp_path / "mounts"
    target = tmp_path / "target"
    proc.write_text(f"/dev/sdb1 {target} ext4 rw 0 0\n")
    run = recorder()
    with pytest.raises(storage.StorageError, match="already mounted"):
        storage.mount("/dev/sdz1", target, run, proc)
    proc.write_text("")
    run.disk["children"].append(dict(run.part, **{"maj:min": "8:2"}))
    with pytest.raises(storage.StorageError, match="expected one"):
        storage.mount("/dev/sdz1", target, run, proc)
    assert not any(c[0] == "mount" for c in run.calls)


def test_stacked_and_unverified_mounts(tmp_path):
    target = tmp_path / "target"
    proc = tmp_path / "mounts"
    proc.write_text(f"/dev/sdz1 {target} ext4 rw 0 0\n" * 2)
    with pytest.raises(storage.StorageError, match="multiple"):
        storage.mount("/dev/sdz1", target, recorder(), proc)
    proc.write_text("")
    with pytest.raises(storage.StorageError, match="verify"):
        storage.mount("/dev/sdz1", target, recorder(), proc)
    assert not storage.is_data_disk(target)


@pytest.mark.parametrize("label", ["SDRBOXCFG", "persistence"])
def test_prepare_protects_live_media_even_without_mounts(label):
    run = recorder()
    run.disk["children"].append(dict(run.part, label=label, **{"maj:min": "8:2"}))
    with pytest.raises(storage.StorageError, match="reserved"):
        storage.prepare("/dev/sdz1", "ext4", run)
    assert all(call[0] == "lsblk" for call in run.calls)


def test_eject_refuses_live_and_failed_power_off(monkeypatch, tmp_path):
    run = recorder()
    (tmp_path / storage.MARK).write_text("ok")
    monkeypatch.setattr(storage, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(storage, "mounted_device", lambda target: "/dev/sdz1")
    run.part["mountpoints"] = [str(tmp_path), "/run/live/persistence/sdz1"]
    monkeypatch.setattr(storage, "_run", run)
    out = io.StringIO()
    assert storage.cmd_eject(None, out) == 1
    assert all(c[0] != "umount" for c in run.calls)
    run.part["mountpoints"] = [None]

    def failed(cmd):
        res = run(cmd)
        if cmd[0] == "udisksctl":
            res.returncode = 1
        return res

    monkeypatch.setattr(storage, "_run", failed)
    assert storage.cmd_eject(None, out) == 1
    assert "power-off failed" in out.getvalue() and "Safe to unplug" not in out.getvalue()


def test_cli_prepare_format_needs_yes():
    from sdrbox.cli import main

    out = io.StringIO()
    assert main(["storage", "prepare", "/dev/sdz1", "--format", "ext4"], out) == 2
    assert "--yes" in out.getvalue()


def test_copy_validation(tmp_path):
    bench = tmp_path / "bench"
    (bench / "2026").mkdir(parents=True)
    (bench / "2026" / "r.json").write_text("{}")
    dest = tmp_path / "disk"
    assert storage.copy_validation(dest, [bench, tmp_path / "missing"]) == 1
    assert (dest / "bench" / "2026" / "r.json").exists()
    assert storage.copy_validation(dest, [bench]) == 0


def test_status_without_a_disk(monkeypatch):
    monkeypatch.setattr(storage, "find_device", lambda *a, **k: None)
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: None)
    out = io.StringIO()
    assert storage.cmd_status(None, out) == 0
    assert "none plugged in" in out.getvalue()


def test_missing_tool_is_not_a_crash():
    assert storage._run(["sdrbox-no-such-tool"]).returncode == 127


def test_save_and_umount_without_a_disk(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "data_dir", lambda *a: tmp_path)
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: None)
    out = io.StringIO()
    assert storage.cmd_save(SimpleNamespace(config="c", keep=8), out) == 1
    out = io.StringIO()
    assert storage.cmd_umount(SimpleNamespace(device=None, lazy=False), out) == 0
    assert "Nothing mounted" in out.getvalue()
    out = io.StringIO()
    assert storage.cmd_umount(SimpleNamespace(device="/dev/sdz1", lazy=True), out) == 0

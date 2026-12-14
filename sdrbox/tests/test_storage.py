import io
import subprocess

import pytest

from sdrbox import storage


def recorder(fstype="ext4", rc=0):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = fstype if cmd[0] == "blkid" else ""
        return subprocess.CompletedProcess(cmd, rc if cmd[0] == "mount" else 0, out, "boom")

    run.calls = calls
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
    run = recorder("exfat")
    _dev, where, new = storage.mount("/dev/sdz1", target, run, proc)
    assert new and where == target
    mount_cmd = next(c for c in run.calls if c[0] == "mount")
    assert mount_cmd[:3] == ["mount", "-t", "exfat"] and mount_cmd[-2:] == [
        "/dev/sdz1",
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
    run = recorder("vfat")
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


def test_prepare_refuses_the_system_disk(monkeypatch, tmp_path):
    dev = tmp_path / "dev"
    dev.write_text("")
    monkeypatch.setattr(storage, "root_disks", lambda run=None: {str(dev.resolve())})
    with pytest.raises(storage.StorageError, match="running system"):
        storage.prepare(str(dev), None)


def test_prepare_formats(monkeypatch, tmp_path):
    dev = tmp_path / "dev"
    dev.write_text("")
    monkeypatch.setattr(storage, "root_disks", lambda run=None: set())
    monkeypatch.setattr(storage, "mounts", lambda proc=None: [])
    run = recorder()
    assert storage.prepare(str(dev), "exfat", run).startswith("mkfs.exfat -L SDRBOX-DATA")
    assert storage.prepare(str(dev), None, run).startswith("e2label")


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
    from types import SimpleNamespace

    monkeypatch.setattr(storage, "data_dir", lambda *a: tmp_path)
    monkeypatch.setattr(storage, "mounted_device", lambda *a, **k: None)
    out = io.StringIO()
    assert storage.cmd_save(SimpleNamespace(config="c", keep=8), out) == 1
    out = io.StringIO()
    assert storage.cmd_umount(SimpleNamespace(device=None, lazy=False), out) == 0
    assert "Nothing mounted" in out.getvalue()
    out = io.StringIO()
    assert storage.cmd_umount(SimpleNamespace(device="/dev/sdz1", lazy=True), out) == 0

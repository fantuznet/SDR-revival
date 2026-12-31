import contextlib
import os
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdrbox import commands, metrics, storage, wear


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(storage, "_lock", contextlib.nullcontext)
    monkeypatch.setattr(wear, "host_name", lambda: "pi")
    # The real plugdev group: an unprivileged test runner (the nightly job)
    # can't chown to a group it is not in.
    monkeypatch.setattr(storage, "owner_ids", lambda: (os.getuid(), os.getgid()))


def recorder(active=False):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        rc = 0
        if cmd[:3] == ["systemctl", "is-active", "--quiet"]:
            rc = 0 if active else 3
        return subprocess.CompletedProcess(cmd, rc, "", "")

    run.calls = calls
    return run


def disk(tmp_path, offload="1"):
    """A box config whose data folder is a mounted SDR data disk."""
    target = tmp_path / "srv"
    target.mkdir()
    (target / storage.MARK).write_text("x\n")
    conf = tmp_path / "sdr-box.conf"
    conf.write_text(f"SDR_DATA={target}\nSDR_OFFLOAD={offload}  # comment\n")
    proc = tmp_path / "mounts"
    proc.write_text(f"/dev/sda2 / ext4 rw 0 0\n/dev/sdz1 {target} ext4 rw 0 0\n")
    return target, conf, proc


def fake_sys(tmp_path, dev, chain, mmc_type=None):
    sys = tmp_path / "sys"
    real = sys / "devices" / chain
    real.mkdir(parents=True)
    (sys / "dev" / "block").mkdir(parents=True)
    os.symlink(real, sys / "dev" / "block" / f"{os.major(dev)}:{os.minor(dev)}")
    if mmc_type:
        t = sys / "block" / "mmcblk0" / "device"
        t.mkdir(parents=True)
        (t / "type").write_text(mmc_type + "\n")
    return sys


def test_conf_value_and_flags(tmp_path):
    conf = tmp_path / "c"
    conf.write_text("A=1\nSDR_OFFLOAD='no'\nSDR_OFFLOAD=yes # last wins\n")
    assert wear.conf_value("SDR_OFFLOAD", "auto", conf) == "yes"
    assert wear.conf_value("MISSING", "dflt", conf) == "dflt"
    assert wear.conf_value("A", "x", tmp_path / "nope") == "x"
    assert wear.offload_enabled("disk", conf) is True
    conf.write_text("SDR_OFFLOAD=0\n")
    assert wear.offload_enabled("sd", conf) is False
    conf.write_text("SDR_OFFLOAD=auto\n")
    assert [wear.offload_enabled(m, conf) for m in ("sd", "emmc", "live", "disk")] == [
        True,
        True,
        True,
        False,
    ]


def test_system_media(tmp_path):
    dev = os.stat(tmp_path).st_dev
    sd = fake_sys(tmp_path / "a", dev, "platform/mmc/mmcblk0/mmcblk0p2", "SD")
    assert wear.system_media(str(tmp_path), sd) == "sd"
    emmc = fake_sys(tmp_path / "b", dev, "platform/mmc/mmcblk0/mmcblk0p2", "MMC")
    assert wear.system_media(str(tmp_path), emmc) == "emmc"
    usb = fake_sys(tmp_path / "c", dev, "usb1/block/sda/sda2")
    assert wear.system_media(str(tmp_path), usb) == "disk"
    empty = tmp_path / "d"
    empty.mkdir()
    medium = tmp_path / "medium"
    assert wear.system_media(str(tmp_path), empty, medium) == "unknown"
    medium.mkdir()
    assert wear.system_media(str(tmp_path), empty, medium) == "live"
    assert wear.system_media(str(tmp_path / "missing"), empty) == "unknown"


def test_state_dir_and_store_path(tmp_path):
    target, conf, proc = disk(tmp_path)
    assert wear.store_path(conf, proc) == wear.DEFAULT_DB  # no state folder yet
    (target / "state" / "pi").mkdir(parents=True)
    assert wear.state_dir(conf, proc) == target / "state" / "pi"
    assert wear.store_path(conf, proc) == target / "state" / "pi" / "messages.db"
    conf.write_text(f"SDR_DATA={target}\nSDR_OFFLOAD=0\n")
    assert wear.state_dir(conf, proc) is None
    conf.write_text(f"SDR_DATA={target}\nSDR_OFFLOAD=1\n")
    proc.write_text("/dev/sda2 / ext4 rw 0 0\n")  # unplugged
    assert wear.store_path(conf, proc) == wear.DEFAULT_DB


def test_attach_copies_the_database_and_moves_the_journal(tmp_path):
    target, conf, proc = disk(tmp_path)
    old = tmp_path / "messages.db"
    with sqlite3.connect(old) as db:
        db.execute("CREATE TABLE m (x)")
        db.execute("INSERT INTO m VALUES (42)")
    link, run_dir = tmp_path / "journal", tmp_path / "run-journal"
    os.symlink(run_dir, link)
    run = recorder(active=True)
    notes = wear.attach(target, "ext4", run, proc, old, conf, link, run_dir)
    new = target / "state" / "pi" / "messages.db"
    with sqlite3.connect(new) as db:
        assert db.execute("SELECT x FROM m").fetchone() == (42,)
    assert ["mount", "--bind", str(target / "state/pi/journal"), str(run_dir)] in run.calls
    assert ["journalctl", "--flush"] in run.calls
    assert ["systemctl", "--no-block", "try-restart", "sdrbox.service"] in run.calls
    assert any("copied" in n for n in notes) and any("journal" in n for n in notes)
    # Second time: the disk's copy wins, nothing is copied again.
    with sqlite3.connect(old) as db:
        db.execute("INSERT INTO m VALUES (7)")
    notes = wear.attach(target, "ext4", recorder(), proc, old, conf, link, run_dir)
    assert not any("copied" in n for n in notes)
    with sqlite3.connect(new) as db:
        assert db.execute("SELECT count(*) FROM m").fetchone() == (1,)


@pytest.mark.parametrize("kept", ["reception.db", "networks.db", "occupancy.db", "radiohistory.db"])
def test_attach_takes_the_histories_along_once(tmp_path, kept):
    target, conf, proc = disk(tmp_path)
    for name in ("messages.db", kept):
        with sqlite3.connect(tmp_path / name) as db:
            db.execute("CREATE TABLE m (x)")
            db.execute("INSERT INTO m VALUES (1)")
    link, run_dir = tmp_path / "journal", tmp_path / "run-journal"
    old, new = tmp_path / "messages.db", target / "state" / "pi" / kept
    wear.attach(target, "ext4", recorder(), proc, old, conf, link, run_dir)
    with sqlite3.connect(tmp_path / kept) as db:
        db.execute("INSERT INTO m VALUES (2)")
    wear.attach(target, "ext4", recorder(), proc, old, conf, link, run_dir)
    with sqlite3.connect(new) as db:  # the disk's copy wins
        assert db.execute("SELECT count(*) FROM m").fetchone() == (1,)
    # A file that is no database never stops the offload.
    new.unlink()
    (tmp_path / kept).write_text("not a database")
    notes = wear.attach(target, "ext4", recorder(), proc, old, conf, link, run_dir)
    assert any(kept in n and ("read again" in n or "begins anew" in n) for n in notes)
    assert any("decoded messages kept" in n for n in notes)


def test_attach_skips_journal_on_fat_and_when_off(tmp_path):
    target, conf, proc = disk(tmp_path)
    link, run_dir = tmp_path / "journal", tmp_path / "run-journal"
    os.symlink(run_dir, link)
    run = recorder()
    wear.attach(target, "vfat", run, proc, tmp_path / "none.db", conf, link, run_dir)
    assert not any(c[0] == "mount" for c in run.calls)
    assert not any("try-restart" in c for c in run.calls)  # sdrbox not running
    conf.write_text(f"SDR_DATA={target}\nSDR_OFFLOAD=0\n")
    assert wear.attach(target, "ext4", recorder(), proc, tmp_path / "x", conf) == []


def test_attach_refuses_an_unsafe_state_folder(tmp_path):
    target, conf, proc = disk(tmp_path)
    (target / "state").write_text("not a folder")
    notes = wear.attach(target, "ext4", recorder(), proc, tmp_path / "x", conf)
    assert notes and "skipped" in notes[0]


def test_detach_stops_and_restarts_sdrbox(tmp_path):
    target, conf, proc = disk(tmp_path)
    (target / "state" / "pi").mkdir(parents=True)
    run_dir = tmp_path / "run-journal"
    proc.write_text(proc.read_text() + f"/dev/sdz1 {run_dir} ext4 rw 0 0\n")
    run = recorder(active=True)
    assert wear.before_detach(target, run, False, proc, conf, run_dir) is True
    assert ["journalctl", "--relinquish-var"] in run.calls
    assert ["umount", str(run_dir)] in run.calls
    assert ["systemctl", "stop", "sdrbox.service"] in run.calls
    wear.after_detach(run, stopped=True)
    assert run.calls[-1] == ["systemctl", "--no-block", "start", "sdrbox.service"]
    # Pulled out: no stop, a restart afterwards so sdrbox lets go of the disk.
    run = recorder(active=True)
    assert wear.before_detach(target, run, True, proc, conf, run_dir) is False
    assert ["umount", "-l", str(run_dir)] in run.calls
    wear.after_detach(run, lazy=True)
    assert run.calls[-1] == ["systemctl", "--no-block", "try-restart", "sdrbox.service"]
    assert wear.before_detach(target, recorder(active=False), False, proc, conf, run_dir) is False


def test_hint_and_report(tmp_path):
    _target, conf, proc = disk(tmp_path)
    mark = tmp_path / "mark"
    assert wear.hint("sd", conf, proc, mark) == [
        ("SD-card low-write mode", "off; turn it on: sudo sdr-sd-card install")
    ]
    mark.write_text("")
    assert wear.hint("sd", conf, proc, mark) == []
    assert wear.hint("disk", conf, tmp_path / "none", mark) == []
    proc.write_text("/dev/sda2 / ext4 rw 0 0\n")
    ((check, advice),) = wear.hint("live", conf, proc, mark)
    assert check == "USB disk" and "lost at power-off" in advice
    assert "wear out the SD card" in wear.hint("sd", conf, proc, mark)[0][1]
    text = wear.report("sd", conf, proc, mark, tmp_path / "j", tmp_path / "r")
    assert "an SD card" in text and "WARN USB disk" in text and "low-write mode:    on" in text
    conf.write_text(conf.read_text() + "SDR_DISK_HINT=0\n")
    assert wear.hint("sd", conf, proc, mark) == []


def test_report_journal_places(tmp_path):
    _target, conf, proc = disk(tmp_path)
    link, run_dir = tmp_path / "journal", tmp_path / "run-journal"
    os.symlink(run_dir, link)
    assert "journal:    in RAM" in wear.report("sd", conf, proc, tmp_path / "m", link, run_dir)
    proc.write_text(proc.read_text() + f"/dev/sdz1 {run_dir} ext4 rw 0 0\n")
    text = wear.report("sd", conf, proc, tmp_path / "m", link, run_dir)
    assert "on the data disk" in text
    plain = tmp_path / "plain"
    plain.mkdir()
    assert "on the system disk" in wear.report("disk", conf, proc, tmp_path / "m", plain)
    assert "on the SD card" in wear.report("sd", conf, proc, tmp_path / "m", plain)


def test_live_json_dir(tmp_path):
    s = commands.Settings(data_dir=tmp_path / "srv")
    assert commands.live_json_dir(s, "adsb", {}) == tmp_path / "srv/decoded/adsb"
    env = {"RUNTIME_DIRECTORY": f"{tmp_path / 'run'}:/other"}
    got = commands.live_json_dir(s, "adsb", env)
    assert got == tmp_path / "run/decoded/adsb" and got.is_dir()
    demo = commands.Settings(data_dir=tmp_path / "srv", demo=True)
    assert commands.live_json_dir(demo, "adsb", env) == tmp_path / "srv/decoded/adsb"
    blocked = tmp_path / "file"
    blocked.write_text("")
    assert commands.live_json_dir(s, "a", {"RUNTIME_DIRECTORY": str(blocked)}).parent.name == (
        "decoded"
    )


def test_metrics_health_shows_the_disk_hint(monkeypatch, tmp_path):
    manager = SimpleNamespace(snapshot=lambda: {"devices": [], "stations": []})
    ext = metrics.MetricsExtension(manager, data_dir=tmp_path, kernel_cmd=None)
    ext.media = "sd"
    monkeypatch.setattr(wear, "hint", lambda media: [("USB disk", f"none ({media})")])
    rows = [r for r in ext.health() if r.device == "storage"]
    assert rows and rows[0].status == "WARN" and rows[0].detail == "none (sd)"


def test_storage_mount_runs_attach(monkeypatch, tmp_path):
    seen = {}

    def attach(target, fstype, run, proc):
        seen["args"] = (target, fstype)
        return ["offload: decoded messages kept in X"]

    monkeypatch.setattr(wear, "attach", attach)
    monkeypatch.setattr(storage, "_inspect", lambda *a, **k: ())
    monkeypatch.setattr(storage, "owner_ids", lambda: (os.getuid(), os.getgid()))
    # Production must leave the auto-apply profile directory root-owned.  An
    # unprivileged test runner cannot make that ownership transition, so keep
    # the current owner while exercising the rest of the mount transaction.
    real_fchown = os.fchown
    monkeypatch.setattr(
        storage.os,
        "fchown",
        lambda fd, uid, gid: real_fchown(fd, -1 if uid == 0 else uid, gid),
    )
    proc = tmp_path / "mounts"
    proc.write_text("")
    target = tmp_path / "t"

    def run(cmd, **kw):
        if cmd[0] == "mount":
            proc.write_text(f"{os.path.realpath('/dev/null')} {target} ext4 rw 0 0\n")
        out = "ext4" if cmd[0] == "blkid" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")

    notes = []
    storage.mount("/dev/null", target, run, proc, notes=notes)
    assert seen["args"] == (target, "ext4") and notes == ["offload: decoded messages kept in X"]


def test_store_default_path_follows_the_disk(monkeypatch):
    from sdrbox import store

    monkeypatch.setattr(wear, "store_path", lambda: Path("/srv/sdr/state/pi/messages.db"))
    assert store.default_path() == Path("/srv/sdr/state/pi/messages.db")
    assert store.default_path(explicit="/x.db") == Path("/x.db")

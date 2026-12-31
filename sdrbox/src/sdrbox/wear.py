"""Flash wear: where this box writes, and moving the busy writers to a USB disk.

A Raspberry Pi runs from an SD card, a live session from RAM (lost at
power-off) and a few small PCs from eMMC. All three are poor places for
what an SDR box writes all day: the decoded-message database, the system
journal (sdrbox's own log is in it) and recordings. With a disk labelled
SDRBOX-DATA plugged in (`sdrbox storage`) they move to that disk:

- recordings, decoder output and captures: the data folder is the disk
  (that was already so);
- the decoded-message database: <disk>/state/<host>/messages.db, a copy of
  the old one the first time;
- the system journal, when the low-write mode (`sdr-sd-card install`) made
  /var/log/journal a link into /run: <disk>/state/<host>/journal, so logs
  survive a reboot on the disk and stay in RAM without it.

SDR_OFFLOAD in /etc/sdr-box.conf: auto (default: on for an SD card, eMMC
or a live session), 1 (always) or 0 (never). SDR_DISK_HINT=0 silences the
"attach a USB disk" hint in the dashboard, kiosk and doctor.
"""

from __future__ import annotations

import contextlib
import os
import platform
import re
import sqlite3
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import boxconf
from .paths import native
from .processio import run_admin as _run

BOX_CONF = native("/etc/sdr-box.conf")
DEFAULT_DB = native("/var/lib/sdrbox/messages.db")
STATE = "state"
JOURNAL_LINK = Path("/var/log/journal")
JOURNAL_RUN = Path("/run/sdr-box-journal")
LOW_WRITE_MARK = Path("/etc/systemd/journald.conf.d/zz-sdr-box-sd-card.conf")
FLASH = ("sd", "emmc")
MEDIA_NAMES = {
    "sd": "an SD card",
    "emmc": "eMMC flash",
    "live": "a live session (RAM)",
    "disk": "a disk",
    "unknown": "an unknown device",
}
SERVICE = "sdrbox.service"

Run = Callable[..., subprocess.CompletedProcess]


def conf_value(key: str, default: str, conf: Path = BOX_CONF) -> str:
    """KEY=value from /etc/sdr-box.conf (last one wins), else default.

    Same grammar as scripts/lib.sh (see boxconf)."""
    return boxconf.value(key, default, conf)


def _flag(value: str) -> bool | None:
    v = value.strip().lower()
    if v in ("1", "yes", "on", "true"):
        return True
    if v in ("0", "no", "off", "false"):
        return False
    return None


def system_media(
    root: str = "/", sys: Path = Path("/sys"), live_medium: Path = Path("/run/live/medium")
) -> str:
    """What the root filesystem sits on: sd, emmc, live, disk or unknown."""
    if not hasattr(os, "major"):  # Windows: no block-device numbers
        return "unknown"
    try:
        dev = os.stat(root).st_dev
    except OSError:
        return "unknown"
    link = sys / "dev" / "block" / f"{os.major(dev)}:{os.minor(dev)}"
    try:
        real = link.resolve(strict=True)
    except OSError:
        # overlay, tmpfs, btrfs subvolumes: no block device behind st_dev.
        return "live" if live_medium.exists() else "unknown"
    disk = next((p for p in real.parts if re.fullmatch(r"mmcblk\d+", p)), None)
    if disk is None:
        return "disk"
    try:
        kind = (sys / "block" / disk / "device" / "type").read_text().strip()
    except OSError:
        kind = "SD"
    return "emmc" if kind == "MMC" else "sd"


def offload_enabled(media: str | None = None, conf: Path = BOX_CONF) -> bool:
    flag = _flag(conf_value("SDR_OFFLOAD", "auto", conf))
    if flag is not None:
        return flag
    media = media or system_media()
    return media in (*FLASH, "live")


def host_name() -> str:
    host = platform.node() or "sdrbox"
    return host if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host) else "sdrbox"


def data_disk_mounted(conf: Path = BOX_CONF, proc: Path = Path("/proc/self/mounts")) -> Path | None:
    """The data folder when an SDRBOX-DATA disk is mounted on it, else None."""
    from . import storage

    target = storage.data_dir(conf)
    try:
        if storage.mounted_device(target, proc) and storage.is_data_disk(target):
            return target
    except (storage.StorageError, OSError):
        pass
    return None


def state_dir(
    conf: Path = BOX_CONF,
    proc: Path = Path("/proc/self/mounts"),
    media: str | None = None,
) -> Path | None:
    """<disk>/state/<host> when the busy writers live on the data disk."""
    target = data_disk_mounted(conf, proc)
    if target is None or not offload_enabled(media, conf):
        return None
    path = target / STATE / host_name()
    return path if path.is_dir() and not path.is_symlink() else None


def store_path(conf: Path = BOX_CONF, proc: Path = Path("/proc/self/mounts")) -> Path:
    """Where the decoded-message database is when nothing names one."""
    state = state_dir(conf, proc)
    return state / "messages.db" if state else DEFAULT_DB


# -- attach / detach (root, from `sdrbox storage mount|umount|eject`) ---------


def _copy_db(src: Path, dst: Path) -> None:
    """A consistent copy of a live SQLite database (the service may be writing)."""
    with tempfile.NamedTemporaryFile(dir=dst.parent, prefix=".messages-", delete=False) as h:
        tmp = Path(h.name)
    try:
        with sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30) as source:
            out = sqlite3.connect(tmp)
            try:
                source.backup(out)
            finally:
                out.close()
        info = src.stat()
        with contextlib.suppress(OSError):  # FAT and exFAT: owners set by the mount
            os.chown(tmp, info.st_uid, info.st_gid)
        os.chmod(tmp, info.st_mode & 0o777)
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def _make_state(target: Path, posix: bool, gid: int) -> Path:
    path = target
    for part in (STATE, host_name()):
        path = path / part
        if path.is_symlink() or (path.exists() and not path.is_dir()):
            raise OSError(f"unsafe state folder: {path}")
        if not path.exists():
            path.mkdir()
            if posix:
                os.chown(path, -1, gid)
                os.chmod(path, 0o2775)
    return path


def journal_offloadable(link: Path = JOURNAL_LINK, run_dir: Path = JOURNAL_RUN) -> bool:
    return link.is_symlink() and os.readlink(link) == str(run_dir)


def _mounted_on(path: Path, proc: Path) -> bool:
    from . import storage

    return any(tgt == str(path) for _, tgt, _ in storage.mounts(proc))


def attach(
    target: Path,
    fstype: str,
    run: Run = _run,
    proc: Path = Path("/proc/self/mounts"),
    db: Path = DEFAULT_DB,
    conf: Path = BOX_CONF,
    link: Path = JOURNAL_LINK,
    run_dir: Path = JOURNAL_RUN,
) -> list[str]:
    """Move the busy writers onto a freshly mounted data disk. Returns notes."""
    from . import storage

    if not offload_enabled(conf=conf):
        return []
    notes: list[str] = []
    posix = fstype in storage.POSIX_FS
    try:
        state = _make_state(target, posix, storage.owner_ids()[1])
    except OSError as exc:
        return [f"offload: skipped ({exc})"]
    new_db = state / "messages.db"
    if db.is_file() and not new_db.exists():
        try:
            _copy_db(db, new_db)
            notes.append(f"offload: decoded messages copied to {new_db}")
        except (OSError, sqlite3.Error) as exc:
            notes.append(f"offload: could not copy {db} ({exc}); a new database starts")
    # The long-term summaries (reception.py, nethistory.py, occupancy.py, radiohistory.py)
    # live beside the messages.
    for name in ("reception.db", "networks.db", "occupancy.db", "radiohistory.db"):
        kept, new_kept = db.with_name(name), new_db.with_name(name)
        if kept.is_file() and not new_kept.exists():
            try:
                _copy_db(kept, new_kept)
            except (OSError, sqlite3.Error) as exc:
                measured = name in ("occupancy.db", "radiohistory.db")
                then = "it begins anew" if measured else "it is read again"
                notes.append(f"offload: could not copy {kept} ({exc}); {then}")
    notes.append(f"offload: decoded messages kept in {new_db}")
    if posix and journal_offloadable(link, run_dir) and not _mounted_on(run_dir, proc):
        journal = state / "journal"
        journal.mkdir(exist_ok=True)
        run_dir.mkdir(parents=True, exist_ok=True)
        res = run(["mount", "--bind", str(journal), str(run_dir)])
        if res.returncode == 0:
            run(["journalctl", "--flush"])
            notes.append(f"offload: system journal kept in {journal}")
        else:
            notes.append(f"offload: journal stays in RAM ({res.stderr.strip()})")
    if run(["systemctl", "is-active", "--quiet", SERVICE]).returncode == 0:
        # --no-block: never wait on a start job queued behind this unit.
        run(["systemctl", "--no-block", "try-restart", SERVICE])
        notes.append("offload: sdrbox restarted to use the disk")
    return notes


def before_detach(
    target: Path,
    run: Run = _run,
    lazy: bool = False,
    proc: Path = Path("/proc/self/mounts"),
    conf: Path = BOX_CONF,
    run_dir: Path = JOURNAL_RUN,
) -> bool:
    """Let go of the disk before it is unmounted. True if sdrbox was stopped."""
    if _mounted_on(run_dir, proc):
        run(["journalctl", "--relinquish-var"])
        run(["umount", *(["-l"] if lazy else []), str(run_dir)])
    state = target / STATE / host_name()
    if lazy or not state.is_dir() or not offload_enabled(conf=conf):
        return False
    if run(["systemctl", "is-active", "--quiet", SERVICE]).returncode != 0:
        return False
    return run(["systemctl", "stop", SERVICE]).returncode == 0


def after_detach(run: Run = _run, stopped: bool = False, lazy: bool = False) -> None:
    if stopped:
        run(["systemctl", "--no-block", "start", SERVICE])
    elif lazy:
        # The disk was pulled out: sdrbox goes back to the database on the
        # system disk instead of writing into a detached filesystem.
        run(["systemctl", "--no-block", "try-restart", SERVICE])


# -- advice ---------------------------------------------------------------------


def hint(
    media: str | None = None,
    conf: Path = BOX_CONF,
    proc: Path = Path("/proc/self/mounts"),
    low_write_mark: Path = LOW_WRITE_MARK,
) -> list[tuple[str, str]]:
    """(check, advice) lines worth a WARN; empty when all is well or silenced."""
    if _flag(conf_value("SDR_DISK_HINT", "1", conf)) is False:
        return []
    media = media or system_media()
    out = []
    if media in (*FLASH, "live") and data_disk_mounted(conf, proc) is None:
        where = {
            "live": "recordings, decodes and logs are lost at power-off",
            "sd": "recordings, decodes and logs wear out the SD card",
            "emmc": "recordings, decodes and logs wear out the eMMC",
        }[media]
        out.append(
            (
                "USB disk",
                f"none attached; {where}. Plug in a disk labelled SDRBOX-DATA "
                "(sudo sdrbox storage prepare /dev/sdX1)",
            )
        )
    if media in FLASH and not low_write_mark.exists():
        out.append(("SD-card low-write mode", "off; turn it on: sudo sdr-sd-card install"))
    return out


def report(
    media: str | None = None,
    conf: Path = BOX_CONF,
    proc: Path = Path("/proc/self/mounts"),
    low_write_mark: Path = LOW_WRITE_MARK,
    link: Path = JOURNAL_LINK,
    run_dir: Path = JOURNAL_RUN,
) -> str:
    media = media or system_media()
    disk = data_disk_mounted(conf, proc)
    lines = [
        f"system runs from:  {MEDIA_NAMES.get(media, media)}",
        f"data disk:         {'mounted on ' + str(disk) if disk else 'none'}",
        f"offload:           {'on' if offload_enabled(media, conf) else 'off'} "
        f"(SDR_OFFLOAD={conf_value('SDR_OFFLOAD', 'auto', conf)})",
        f"decoded messages:  {store_path(conf, proc)}",
    ]
    if journal_offloadable(link, run_dir):
        journal = "on the data disk" if _mounted_on(run_dir, proc) else "in RAM"
    elif media in FLASH:
        journal = "on the SD card" if link.is_dir() else "in RAM"
    else:
        journal = "on the system disk" if link.is_dir() else "in RAM"
    lines.append(f"system journal:    {journal}")
    if media in FLASH:
        mode = "on" if low_write_mark.exists() else "off (sudo sdr-sd-card install)"
        lines.append(f"low-write mode:    {mode}")
    for check, advice in hint(media, conf, proc, low_write_mark):
        lines.append(f"WARN {check}: {advice}")
    return "\n".join(lines) + "\n"

"""`sdrbox storage`: keep recordings, validation results and profiles on an
external disk.

Any disk (USB hard disk, SSD, big stick) whose filesystem is labelled
SDRBOX-DATA is mounted on the data folder (SDR_DATA in /etc/sdr-box.conf,
/srv/sdr by default) when it is plugged in: a udev rule starts
sdr-box-storage@<disk>.service, which runs `sdrbox storage mount`. On a live
USB session that is how recordings outlive the RAM; on an installed PC or a
Raspberry Pi it is how a big disk takes the recordings.

    sdrbox storage status                       is a data disk there, where, how full
    sudo sdrbox storage prepare /dev/sdb1       label an existing filesystem SDRBOX-DATA
    sudo sdrbox storage prepare /dev/sdb1 --format exfat --yes
                                                erase it as exFAT (any OS reads it)
    sudo sdrbox storage mount | umount          by hand (the udev rule does it on plug-in)
    sudo sdrbox storage save                    backup, profile and validation results
                                                onto the disk
    sudo sdrbox storage eject                   save nothing, flush, unmount: safe to unplug

Layout on the disk (made at the first mount):

    iq/ decoded/ audio/ satellites/ projects/   what sdrbox writes under the data folder
    captures/                                   workbench captures (sdrbox captures list)
    validation/<host>/                          bench reports and calibration logs
    backups/                                    sdrbox backup archives
    profiles/                                   sdrbox profile archives; sdrbox-profile.tar.gz
                                                is the one a live boot applies

ext4, xfs, btrfs and f2fs keep Linux owners (group plugdev may write); FAT,
exFAT and NTFS are mounted with the sdr user and group plugdev as owners.
"""

from __future__ import annotations

import argparse
import contextlib
import grp
import os
import platform
import pwd
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

LABEL = "SDRBOX-DATA"
MARK = ".sdrbox-data"
LAYOUT = (
    "iq",
    "decoded",
    "audio",
    "satellites",
    "projects",
    "captures",
    "validation",
    "backups",
    "profiles",
)
BOX_CONF = Path("/etc/sdr-box.conf")
DEFAULT_DATA = Path("/srv/sdr")
POSIX_FS = ("ext4", "ext3", "ext2", "xfs", "btrfs", "f2fs")
FOREIGN_FS = ("vfat", "exfat", "ntfs", "ntfs3")
FORMATS = ("ext4", "exfat", "vfat")
BOOT_PROFILE = "sdrbox-profile.tar.gz"

Run = Callable[..., subprocess.CompletedProcess]


class StorageError(RuntimeError):
    pass


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not installed")


def data_dir(conf: Path = BOX_CONF) -> Path:
    """SDR_DATA from /etc/sdr-box.conf, else /srv/sdr."""
    try:
        for line in conf.read_text().splitlines():
            line = line.strip()
            if line.startswith("SDR_DATA="):
                value = line.split("=", 1)[1].strip().strip("\"'")
                if value.startswith("/"):
                    return Path(value)
    except OSError:
        pass
    return DEFAULT_DATA


def find_device(label: str = LABEL, by_label: Path = Path("/dev/disk/by-label")) -> str | None:
    link = by_label / label
    if link.exists():
        return str(link.resolve())
    return _run(["blkid", "-L", label]).stdout.strip() or None


def fs_type(device: str, run: Run = _run) -> str:
    res = run(["blkid", "-p", "-o", "value", "-s", "TYPE", device])
    return res.stdout.strip()


def owner_ids() -> tuple[int, int]:
    """uid of the sdr user (else 1000) and gid of plugdev (else that user's group)."""
    try:
        pw = pwd.getpwnam("sdr")
        uid, gid = pw.pw_uid, pw.pw_gid
    except KeyError:
        uid, gid = 1000, 1000
    with contextlib.suppress(KeyError):
        gid = grp.getgrnam("plugdev").gr_gid
    return uid, gid


def mount_args(fstype: str, uid: int, gid: int) -> tuple[str, str]:
    """(mount -t type, -o options) for a data disk of this filesystem."""
    if fstype in POSIX_FS:
        return fstype, "noatime,nodev,nosuid"
    owners = f"uid={uid},gid={gid},umask=0002,noatime,nodev,nosuid"
    if fstype == "vfat":
        return "vfat", owners + ",flush,shortname=mixed,utf8"
    if fstype == "exfat":
        return "exfat", owners
    if fstype in ("ntfs", "ntfs3"):
        return "ntfs3", owners
    raise StorageError(
        f"filesystem {fstype or 'unknown'!r} is not supported for a data disk "
        f"(use one of: {', '.join((*POSIX_FS, 'vfat', 'exfat', 'ntfs'))})"
    )


def mounts(proc: Path = Path("/proc/self/mounts")) -> list[tuple[str, str, str]]:
    """(source, target, fstype) of every mount."""
    out = []
    try:
        for line in proc.read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3:
                target = parts[1].replace("\\040", " ")
                out.append((parts[0], target, parts[2]))
    except OSError:
        pass
    return out


def mounted_device(target: Path, proc: Path = Path("/proc/self/mounts")) -> str | None:
    found = None
    for src, tgt, _ in mounts(proc):
        if tgt == str(target):
            found = src  # the last mount on a path is the visible one
    return found


def is_data_disk(path: Path) -> bool:
    return (path / MARK).exists()


def make_layout(root: Path, posix: bool, gid: int) -> None:
    (root / MARK).write_text(f"SDR box data disk, first used on {platform.node()}\n")
    for d in LAYOUT:
        p = root / d
        p.mkdir(exist_ok=True)
        if posix:
            try:
                os.chown(p, -1, gid)
                os.chmod(p, 0o2775)
            except PermissionError:
                pass
    if posix:
        try:
            os.chown(root, -1, gid)
            os.chmod(root, 0o2775)
        except PermissionError:
            pass


def mount(
    device: str | None = None,
    target: Path | None = None,
    run: Run = _run,
    proc: Path = Path("/proc/self/mounts"),
) -> tuple[str, Path, bool]:
    """Mount the data disk. Returns (device, mount point, newly mounted)."""
    device = device or find_device()
    if not device:
        raise StorageError(f"no disk labelled {LABEL} (see `sdrbox storage prepare`)")
    target = target or data_dir()
    current = mounted_device(target, proc)
    if current and os.path.realpath(current) == os.path.realpath(device):
        return device, target, False
    live_mount = None
    for src, tgt, _ in mounts(proc):
        if os.path.realpath(src) != os.path.realpath(device) or tgt == str(target):
            continue
        # live-boot mounts a disk holding a persistence file under /run/live:
        # show that same filesystem on the data folder too.
        if tgt.startswith("/run/live/"):
            live_mount = tgt
        else:
            raise StorageError(f"{device} is already mounted on {tgt}; unmount it first")
    fstype = fs_type(device, run)
    uid, gid = owner_ids()
    t, opts = mount_args(fstype, uid, gid)
    target.mkdir(parents=True, exist_ok=True)
    if live_mount:
        res = run(["mount", "--bind", live_mount, str(target)])
    else:
        res = run(["mount", "-t", t, "-o", opts, device, str(target)])
    if res.returncode != 0:
        raise StorageError(f"mount {device} on {target} failed: {res.stderr.strip()}")
    make_layout(target, fstype in POSIX_FS, gid)
    # The data folders with their retention ages (tmpfiles rule from sdr-box.conf).
    run(["systemd-tmpfiles", "--create", "sdr-box.conf"])
    return device, target, True


def umount(target: Path | None = None, run: Run = _run, lazy: bool = False) -> bool:
    target = target or data_dir()
    if not mounted_device(target):
        return False
    run(["sync"])
    res = run(["umount", *(["-l"] if lazy else []), str(target)])
    if res.returncode != 0:
        raise StorageError(
            f"umount {target} failed: {res.stderr.strip()} (is a recording running?)"
        )
    return True


def relabel_cmd(device: str, fstype: str) -> list[str]:
    if fstype in ("ext2", "ext3", "ext4"):
        return ["e2label", device, LABEL]
    if fstype == "vfat":
        return ["fatlabel", device, LABEL]
    if fstype == "exfat":
        return ["exfatlabel", device, LABEL]
    if fstype in ("ntfs", "ntfs3"):
        return ["ntfslabel", device, LABEL]
    if fstype == "xfs":
        return ["xfs_admin", "-L", LABEL, device]
    if fstype == "btrfs":
        return ["btrfs", "filesystem", "label", device, LABEL]
    raise StorageError(f"cannot label a {fstype or 'unknown'} filesystem; use --format")


def format_cmd(device: str, fs: str) -> list[str]:
    if fs == "ext4":
        return ["mkfs.ext4", "-F", "-q", "-L", LABEL, "-m", "0", device]
    if fs == "exfat":
        return ["mkfs.exfat", "-L", LABEL, device]
    if fs == "vfat":
        return ["mkfs.vfat", "-F", "32", "-n", LABEL[:11], device]
    raise StorageError(f"--format takes one of {', '.join(FORMATS)}")


def root_disks(run: Run = _run) -> set[str]:
    """Block devices (partitions and their disks) that hold / or /boot."""
    held = set()
    for src, tgt, _ in mounts():
        if tgt in (
            "/",
            "/boot",
            "/boot/efi",
            "/boot/firmware",
            "/run/live/medium",
        ) and src.startswith("/dev/"):
            held.add(os.path.realpath(src))
            res = run(["lsblk", "-no", "PKNAME", src])
            for pk in res.stdout.split():
                held.add(f"/dev/{pk}")
    return held


def prepare(device: str, fmt: str | None, run: Run = _run) -> str:
    if not Path(device).exists():
        raise StorageError(f"{device} does not exist")
    real = os.path.realpath(device)
    if real in root_disks(run):
        raise StorageError(f"{device} holds the running system")
    if any(os.path.realpath(s) == real for s, _, _ in mounts()):
        raise StorageError(f"{device} is mounted; unmount it first")
    if fmt:
        cmd = format_cmd(device, fmt)
    else:
        fstype = fs_type(device, run)
        if not fstype:
            raise StorageError(f"{device} has no filesystem; use --format ext4|exfat|vfat")
        cmd = relabel_cmd(device, fstype)
    res = run(cmd)
    if res.returncode != 0:
        raise StorageError(f"{' '.join(cmd)} failed: {res.stderr.strip()}")
    return " ".join(cmd)


def usage(path: Path) -> tuple[int, int]:
    du = shutil.disk_usage(path)
    return du.used, du.total


def gib(n: int) -> str:
    return f"{n / 2**30:.1f} GiB"


def copy_validation(dest: Path, sources: list[Path] | None = None) -> int:
    """Copy bench reports and calibration logs into dest; returns files copied."""
    sources = sources or [Path("/var/lib/sdrbox/bench"), Path("/var/lib/sdrbox/calibration")]
    n = 0
    for src in sources:
        if not src.is_dir():
            continue
        for f in src.rglob("*"):
            if not f.is_file():
                continue
            to = dest / src.name / f.relative_to(src)
            if to.exists() and to.stat().st_size == f.stat().st_size:
                continue
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, to)
            n += 1
    return n


# -- commands -----------------------------------------------------------------


def cmd_status(args, out) -> int:
    target = data_dir()
    dev = find_device()
    mounted = mounted_device(target)
    out.write(f"data folder:  {target}\n")
    if dev:
        out.write(f"data disk:    {dev} ({fs_type(dev) or 'unknown filesystem'}), label {LABEL}\n")
    else:
        out.write(f"data disk:    none plugged in (a filesystem labelled {LABEL})\n")
    if mounted and is_data_disk(target):
        used, total = usage(target)
        out.write(f"mounted:      yes, from {mounted}: {gib(used)} of {gib(total)} used\n")
        prof = target / "profiles" / BOOT_PROFILE
        out.write(f"boot profile: {'profiles/' + BOOT_PROFILE if prof.exists() else 'none'}\n")
    elif mounted:
        out.write(f"mounted:      {mounted} (not an SDR box data disk)\n")
    else:
        where = (
            "RAM (lost at power-off)" if Path("/run/live/medium").exists() else "the system disk"
        )
        out.write(f"mounted:      no; recordings go to {where}\n")
    return 0


def cmd_mount(args, out) -> int:
    try:
        dev, target, new = mount(args.device)
    except StorageError as exc:
        if args.quiet_if_absent and not (args.device or find_device()):
            return 0
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"{'Mounted' if new else 'Already mounted:'} {dev} on {target}\n")
    return 0


def cmd_umount(args, out) -> int:
    target = data_dir()
    if args.device:
        cur = mounted_device(target)
        if not cur or os.path.realpath(cur) != os.path.realpath(args.device):
            return 0  # the data folder holds another disk (or none): nothing to do
    try:
        done = umount(target, lazy=args.lazy)
    except StorageError as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"Unmounted {target}\n" if done else f"Nothing mounted on {target}\n")
    return 0


def cmd_eject(args, out) -> int:
    target = data_dir()
    dev = mounted_device(target)
    try:
        umount(target)
    except StorageError as exc:
        out.write(f"error: {exc}\n")
        return 1
    if dev:
        _run(["udisksctl", "power-off", "-b", dev])
    out.write("Safe to unplug.\n" if dev else f"Nothing mounted on {target}\n")
    return 0


def cmd_prepare(args, out) -> int:
    if args.format and not args.yes:
        out.write(f"--format erases {args.device}: add --yes to go ahead\n")
        return 2
    try:
        done = prepare(args.device, args.format)
    except StorageError as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"Ran: {done}\nPlug it in again (or run `sudo sdrbox storage mount`).\n")
    return 0


def cmd_save(args, out) -> int:
    from . import backup, profile

    target = data_dir()
    if not (mounted_device(target) and is_data_disk(target)):
        out.write(f"error: no data disk mounted on {target} (sdrbox storage status)\n")
        return 1
    host = platform.node() or "sdrbox"
    stamp = time.strftime("%Y%m%d-%H%M%S")
    arc = target / "backups" / f"sdrbox-backup-{host}-{stamp}.tar.gz"
    manifest = backup.create(backup.default_items(Path(args.config)), arc)
    backup.prune(target / "backups", args.keep)
    out.write(f"backup:     {arc} ({len(manifest['items'])} items)\n")
    prof = profile.export_to_disk(Path(args.config), target, name=host)
    out.write(f"profile:    {prof} (copied to profiles/{BOOT_PROFILE})\n")
    n = copy_validation(target / "validation" / host)
    out.write(f"validation: {n} new file(s) in validation/{host}/\n")
    _run(["sync"])
    return 0


def add_commands(sub) -> None:
    s = sub.add_parser("storage", help="external data disk (label SDRBOX-DATA)")
    ss = s.add_subparsers(dest="storage_cmd", required=True)
    ss.add_parser("status", help="data disk and data folder").set_defaults(func=cmd_status)
    m = ss.add_parser("mount", help="mount the data disk on the data folder")
    m.add_argument("--device", help="block device (default: the one labelled SDRBOX-DATA)")
    m.add_argument("--quiet-if-absent", action="store_true", help=argparse.SUPPRESS)
    m.set_defaults(func=cmd_mount)
    u = ss.add_parser("umount", help="unmount the data folder")
    u.add_argument("--device", help="only if this device is the one mounted")
    u.add_argument("--lazy", action="store_true", help="detach now (disk already unplugged)")
    u.set_defaults(func=cmd_umount)
    ss.add_parser("eject", help="flush and unmount: safe to unplug").set_defaults(func=cmd_eject)
    p = ss.add_parser("prepare", help="label a filesystem SDRBOX-DATA (or erase it with --format)")
    p.add_argument("device", help="a partition, e.g. /dev/sdb1")
    p.add_argument("--format", choices=FORMATS, help="erase and make this filesystem")
    p.add_argument("--yes", action="store_true", help="with --format: do not stop to ask")
    p.set_defaults(func=cmd_prepare)
    v = ss.add_parser("save", help="backup, profile and validation results onto the data disk")
    v.add_argument("--keep", type=int, default=8, help="backups to keep on the disk")
    v.set_defaults(func=cmd_save)

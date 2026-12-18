"""`sdrbox storage`: keep recordings, validation results and profiles on an
external disk.

An external partition (USB hard disk, SSD, big stick) whose filesystem is labelled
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
    sudo sdrbox storage save                    profile and validation results, plus a
                                                private backup on Linux filesystems
    sudo sdrbox storage eject                   save nothing, flush, unmount: safe to unplug

Layout on the disk (made at the first mount):

    iq/ decoded/ audio/ satellites/ projects/   what sdrbox writes under the data folder
    captures/                                   workbench captures (sdrbox captures list)
    validation/<host>/                          bench reports and calibration logs
    backups/                                    sdrbox backup archives
    profiles/                                   sdrbox profile archives; sdrbox-profile.tar.gz
                                                is the one a live boot applies
    state/<host>/                               the busy writers moved off an SD card or a
                                                live session: messages.db, journal/ (wear.py)

ext4, xfs, btrfs and f2fs keep Linux owners (group plugdev may write); FAT,
exFAT and NTFS are mounted with the sdr user and group plugdev as owners.
"""

from __future__ import annotations

import argparse
import contextlib
import filecmp
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from . import wear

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
    return res.stdout.strip() if res.returncode == 0 else ""


@contextlib.contextmanager
def _lock():
    """Serialize manual commands and per-device udev jobs on this host."""
    import fcntl

    with open("/run/sdrbox-storage.lock", "a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _devno(device: str) -> str:
    try:
        info = os.stat(device)
    except OSError as exc:
        raise StorageError(f"cannot identify {device}: {exc}") from exc
    if not stat.S_ISBLK(info.st_mode):
        raise StorageError(f"{device} is not a block device")
    return f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"


def _inspect(device: str, run: Run, action: str, target: Path | None = None) -> tuple:
    """Return a stable identity and transport, refusing ambiguous or busy disks.

    lsblk's tree includes holders (dm-crypt, RAID, LVM) and MOUNTPOINTS
    includes bind mounts and [SWAP]. Never modify an active disk's siblings.
    """
    number = _devno(device)
    fields = "NAME,TYPE,MAJ:MIN,RO,FSTYPE,MOUNTPOINTS,LABEL,PARTTYPE,PARTUUID,UUID,TRAN,SIZE,SERIAL"
    result = run(["lsblk", "--json", "--paths", "--bytes", "--output", fields])
    if result.returncode:
        raise StorageError(f"cannot inspect block devices: {result.stderr.strip()}")
    try:
        disks = json.loads(result.stdout)["blockdevices"]
        entries = [(disk, node) for disk in disks for node in [disk, *disk.get("children", [])]]
        matches = [(disk, node) for disk, node in entries if node["maj:min"] == number]
        if len(matches) != 1:
            raise StorageError(f"cannot uniquely identify {device}")
        disk, part = matches[0]
        if disk["type"] != "disk" or part["type"] != "part" or part.get("children"):
            raise StorageError(f"{device} must be a partition without active holders")
        if part["name"] != device or part["ro"] or disk["ro"]:
            raise StorageError(f"{device} is read-only or changed identity")
        if action != "prepare":
            labelled = [n for _, n in entries if n["label"] == LABEL]
            if labelled != [part]:
                raise StorageError(f"expected one partition labelled {LABEL}, on {device}")
            probe = run(["blkid", "-p", "-o", "value", "-s", "LABEL", device])
            if probe.returncode or probe.stdout.strip() != LABEL:
                raise StorageError(f"cannot confirm the {LABEL} label on {device}")
        else:
            if (
                any(n["label"] in ("SDRBOXCFG", "persistence") for n in disk["children"])
                or part["fstype"]
                in ("swap", "crypto_LUKS", "LVM2_member", "linux_raid_member", "iso9660")
                or (part["parttype"] or "").lower()
                in (
                    "0xef",
                    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b",
                    "21686148-6449-6e6f-744e-656564454649",
                )
            ):
                raise StorageError(f"{device} is a reserved system partition")
        if action in ("prepare", "eject"):
            for node in [disk, *disk.get("children", [])]:
                if node is not disk and (node["type"] != "part" or node.get("children")):
                    raise StorageError(f"{disk['name']} has active holders")
                if not isinstance(node["mountpoints"], list):
                    raise StorageError(f"cannot check mounts on {node['name']}")
                for path in node["mountpoints"]:
                    ours = target and path in (str(target), str(wear.JOURNAL_RUN))
                    if path and not (node is part and ours):
                        raise StorageError(f"{disk['name']} is in use at {path}")
        return (
            number,
            disk["maj:min"],
            disk["serial"],
            part["partuuid"],
            part["uuid"],
            part["size"],
            disk["tran"],
        )
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise StorageError("incomplete block device information") from exc


def owner_ids() -> tuple[int, int]:
    """uid of the sdr user (else 1000) and gid of plugdev (else that user's group)."""
    try:
        import grp
        import pwd
    except ImportError:  # Windows: no Unix users, data disks are not managed there
        return 1000, 1000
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
    except OSError as exc:
        raise StorageError(f"cannot inspect mounts: {exc}") from exc
    return out


def mounted_device(target: Path, proc: Path = Path("/proc/self/mounts")) -> str | None:
    found = None
    for src, tgt, _ in mounts(proc):
        if tgt == str(target):
            if found is not None:
                raise StorageError(f"multiple filesystems mounted on {target}")
            found = src
    return found


def is_data_disk(path: Path) -> bool:
    marker = path / MARK
    return path.resolve() == path and not marker.is_symlink() and marker.is_file()


def make_layout(root: Path, posix: bool, gid: int) -> None:
    # Never follow an existing link, change the disk root's permissions or
    # enroll someone else's recordings in the system's retention policy.
    marker = root / MARK
    adopted = is_data_disk(root)
    if not adopted and (marker.is_symlink() or marker.exists()):
        raise StorageError(f"unsafe data marker on {root}")
    for d in LAYOUT:
        p = root / d
        if p.is_symlink() or (p.exists() and (not adopted or not p.is_dir())):
            raise StorageError(f"unsafe or conflicting data folder: {p}")
    if not adopted:
        with marker.open("x") as handle:
            handle.write(f"SDR box data disk, first used on {platform.node()}\n")
    for d in LAYOUT:
        p = root / d
        created = not p.exists()
        if created:
            p.mkdir()
        if posix and (created or d == "profiles"):
            fd = os.open(p, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                if d == "profiles":
                    # Root autoapply consumes this directory. The service may
                    # read/list it through plugdev but must never replace its
                    # boot profile between validation and application.
                    os.fchown(fd, 0, gid)
                    os.fchmod(fd, 0o750)
                else:
                    os.fchown(fd, -1, gid)
                    os.fchmod(fd, 0o2775)
            finally:
                os.close(fd)


def mount(
    device: str | None = None,
    target: Path | None = None,
    run: Run = _run,
    proc: Path = Path("/proc/self/mounts"),
    notes: list[str] | None = None,
) -> tuple[str, Path, bool]:
    """Mount the data disk. Returns (device, mount point, newly mounted).

    A new mount also moves the busy writers onto it (wear.attach) when
    offload is on; what moved is appended to notes.
    """
    device = device or find_device()
    if not device:
        raise StorageError(f"no disk labelled {LABEL} (see `sdrbox storage prepare`)")
    with _lock():
        result = _mount(os.path.realpath(device), target or data_dir(), run, proc)
        if result[2]:
            moved = wear.attach(result[1], fs_type(result[0], run), run, proc)
            if notes is not None:
                notes.extend(moved)
        return result


def _mount(device: str, target: Path, run: Run, proc: Path) -> tuple[str, Path, bool]:
    if target.resolve() != target or target == Path("/"):
        raise StorageError(f"unsafe mount point: {target}")
    current = mounted_device(target, proc)
    if current:
        if os.path.realpath(current) != device or not is_data_disk(target):
            raise StorageError(f"{target} is already mounted from {current}")
        _inspect(device, run, "mount")
        return device, target, False
    live_mount = None
    for src, tgt, _ in mounts(proc):
        if target in Path(tgt).parents:
            raise StorageError(f"a filesystem is mounted below {target}")
        if os.path.realpath(src) != os.path.realpath(device) or tgt == str(target):
            continue
        if tgt == str(wear.JOURNAL_RUN):
            continue  # our own journal bind from an earlier mount
        # live-boot mounts a disk holding a persistence file under /run/live:
        # show that same filesystem on the data folder too.
        if tgt.startswith("/run/live/persistence/"):
            live_mount = tgt
        else:
            raise StorageError(f"{device} is already mounted on {tgt}; unmount it first")
    fstype = fs_type(device, run)
    uid, gid = owner_ids()
    t, opts = mount_args(fstype, uid, gid)
    target.mkdir(parents=True, exist_ok=True)
    _inspect(device, run, "mount")
    if live_mount:
        res = run(["mount", "--bind", live_mount, str(target)])
    else:
        res = run(["mount", "-t", t, "-o", opts, device, str(target)])
    if res.returncode != 0:
        raise StorageError(f"mount {device} on {target} failed: {res.stderr.strip()}")
    source = mounted_device(target, proc)
    if not source or os.path.realpath(source) != device:
        raise StorageError(f"unable to verify {device} mounted on {target}")
    try:
        make_layout(target, fstype in POSIX_FS, gid)
    except (OSError, StorageError) as exc:
        rollback = run(["umount", str(target)])
        if rollback.returncode:
            raise StorageError(f"{exc}; also failed to unmount {target}") from exc
        raise StorageError(f"cannot initialize {target}: {exc}") from exc
    return device, target, True


def umount(
    target: Path | None = None, run: Run = _run, lazy: bool = False, device: str | None = None
) -> bool:
    with _lock():
        return _umount(target or data_dir(), run, lazy, device)


def _umount(target: Path, run: Run, lazy: bool, device: str | None) -> bool:
    current = mounted_device(target)
    if not current or (device and os.path.realpath(current) != os.path.realpath(device)):
        return False
    if not (lazy and device and not Path(device).exists()):
        if not is_data_disk(target):
            raise StorageError(f"not an SDR data disk: {target}")
        _inspect(os.path.realpath(current), run, "umount")
    # The journal and sdrbox's database may live on the disk (wear.py).
    stopped = wear.before_detach(target, run, lazy)
    present = not (lazy and device and not Path(device).exists())
    if present and run(["sync", "-f", str(target)]).returncode:
        wear.after_detach(run, stopped)
        raise StorageError(f"cannot flush {target}")
    res = run(["umount", *(["-l"] if lazy else []), str(target)])
    wear.after_detach(run, stopped, lazy)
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
        return ["mkfs.ext4", "-q", "-L", LABEL, "-m", "0", device]
    if fs == "exfat":
        return ["mkfs.exfat", "-L", LABEL, device]
    if fs == "vfat":
        return ["mkfs.vfat", "-F", "32", "-n", LABEL[:11], device]
    raise StorageError(f"--format takes one of {', '.join(FORMATS)}")


def prepare(device: str, fmt: str | None, run: Run = _run) -> str:
    device = os.path.realpath(device)
    with _lock():
        identity = _inspect(device, run, "prepare")
        if fmt:
            cmd = format_cmd(device, fmt)
        else:
            fstype = fs_type(device, run)
            if not fstype:
                raise StorageError(f"{device} has no filesystem; use --format ext4|exfat|vfat")
            cmd = relabel_cmd(device, fstype)
        if _inspect(device, run, "prepare") != identity:
            raise StorageError(f"{device} changed while preparing")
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
            if f.is_symlink() or not f.is_file():
                continue
            to = dest / src.name / f.relative_to(src)
            if to.resolve() != to.absolute():
                raise StorageError(f"unsafe validation path: {to}")
            if to.exists() and filecmp.cmp(f, to, shallow=False):
                continue
            to.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=to.parent, delete=False) as handle:
                tmp = Path(handle.name)
            try:
                shutil.copyfile(f, tmp)
                tmp.replace(to)
            finally:
                tmp.unlink(missing_ok=True)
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
    out.write("\n" + wear.report())
    return 0


def cmd_mount(args, out) -> int:
    notes: list[str] = []
    try:
        dev, target, new = mount(args.device, notes=notes)
    except (StorageError, OSError) as exc:
        if args.quiet_if_absent and not (args.device or find_device()):
            return 0
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"{'Mounted' if new else 'Already mounted:'} {dev} on {target}\n")
    for note in notes:
        out.write(note + "\n")
    return 0


def cmd_umount(args, out) -> int:
    target = data_dir()
    try:
        done = umount(target, lazy=args.lazy, device=args.device)
    except (StorageError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"Unmounted {target}\n" if done else f"Nothing mounted on {target}\n")
    return 0


def cmd_eject(args, out) -> int:
    target = data_dir()
    try:
        with _lock():
            dev = mounted_device(target)
            if dev:
                dev = os.path.realpath(dev)
                identity = _inspect(dev, _run, "eject", target)
                if (
                    not _umount(target, _run, False, dev)
                    or _inspect(dev, _run, "eject") != identity
                ):
                    raise StorageError(f"{dev} changed during eject")
                if identity[-1] == "usb":
                    result = _run(["udisksctl", "power-off", "-b", dev])
                    if result.returncode:
                        raise StorageError(
                            f"unmounted, but power-off failed: {result.stderr.strip()}"
                        )
    except (StorageError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write("Safe to unplug.\n" if dev else f"Nothing mounted on {target}\n")
    return 0


def cmd_prepare(args, out) -> int:
    if args.format and not args.yes:
        out.write(f"--format erases {args.device}: add --yes to go ahead\n")
        return 2
    try:
        done = prepare(args.device, args.format)
    except (StorageError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(f"Ran: {done}\nPlug it in again (or run `sudo sdrbox storage mount`).\n")
    return 0


def cmd_save(args, out) -> int:
    try:
        with _lock():
            return _save(args, out)
    except (StorageError, OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 1


def _save(args, out) -> int:
    from . import backup, profile

    target = data_dir()
    device = mounted_device(target)
    if not (device and is_data_disk(target)):
        out.write(f"error: no data disk mounted on {target} (sdrbox storage status)\n")
        return 1
    _inspect(os.path.realpath(device), _run, "save")
    for subdir in ("profiles", "backups", "validation"):
        path = target / subdir
        if path.is_symlink() or not path.is_dir():
            raise StorageError(f"unsafe data folder: {path}")
    host = platform.node() or "sdrbox"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", host):
        raise StorageError("invalid hostname")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    directory = target / "backups"
    arc = directory / f"sdrbox-backup-{host}-{stamp}.tar.gz"
    fs = fs_type(device, _run)
    if fs not in (*POSIX_FS, *FOREIGN_FS):
        raise StorageError(f"cannot verify data filesystem on {device}")
    private = fs in POSIX_FS
    if private:
        if arc.exists() or arc.is_symlink():
            raise StorageError(f"{arc} already exists")
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as handle:
            tmp = Path(handle.name)
        try:
            manifest = backup.create(backup.default_items(Path(args.config)), tmp)
            if manifest["problems"]:
                raise StorageError(f"backup verification failed: {manifest['problems']}")
            tmp.replace(arc)
        finally:
            tmp.unlink(missing_ok=True)
        out.write(f"backup:     {arc} ({len(manifest['items'])} items)\n")
    else:
        out.write("backup: skipped (private backups require Linux file permissions)\n")
    prof = profile.export_to_disk(Path(args.config), target, name=host)
    out.write(f"profile:    {prof} (copied to profiles/{BOOT_PROFILE})\n")
    n = copy_validation(target / "validation" / host)
    out.write(f"validation: {n} new file(s) in validation/{host}/\n")
    if _run(["sync", "-f", str(target)]).returncode:
        raise StorageError(f"cannot flush {target}")
    if private and args.keep > 0:
        pattern = re.compile(rf"sdrbox-backup-{re.escape(host)}-\d{{8}}-\d{{6}}\.tar\.gz")
        older = sorted(
            p
            for p in directory.iterdir()
            if pattern.fullmatch(p.name) and not p.is_symlink() and p.is_file() and p < arc
        )
        for old in older[: max(0, len(older) + 1 - args.keep)]:
            old.unlink()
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
    v = ss.add_parser(
        "save", help="profile, validation results and (Linux filesystems only) a private backup"
    )
    v.add_argument("--keep", type=int, default=8, help="backups to keep on the disk")
    v.set_defaults(func=cmd_save)

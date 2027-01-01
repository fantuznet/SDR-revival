"""`sdrbox profile`: the settings of one SDR box in one file, to set up the
next one (or the same one, again) the same way.

A profile is a backup archive (backup.py) with a profile.yaml on top and
without anything secret. It holds the stations file and the rest of
/etc/sdrbox, the box settings, TX band limits, calibration and TDOA logs,
the SSH public keys of the user, and profile.yaml: hostname, time zone,
keyboard, locale, extra Debian/Ubuntu packages and what the source box had
(GPU accelerator, Docker, ADS-B, desktop). It never holds a password or a
password hash. The dashboard login token and OpenWebRX+'s users file are
left out unless you add --with-secrets; the decoded-message database only
with --with-data.

    sdrbox profile export [FILE]            write sdrbox-profile-<host>-<time>.tar.gz
          --name NAME  --package PKG ...    a name, extra packages to install
          --to-disk                         into profiles/ on the data disk (and as the
                                            disk's boot profile sdrbox-profile.tar.gz)
          --to-stick                        onto the live stick's SDRBOXCFG partition
    sdrbox profile show FILE                what is inside
    sudo sdrbox profile apply FILE          set this box up from it (--dry-run lists)
          --root DIR                        into a system mounted at DIR (installers)
          --no-packages                     do not install the extra packages
    sdrbox profile find                     the profiles a boot would look at

Uses:

  * Permanent install: the live installer (sdrbox-live install) carries the
    live session's settings, or a profile you name, into the installed system.
  * RAM-only live boot: with sdrbox.profile-from-disk=1 on the kernel command
    line, a trusted data disk can supply profiles/sdrbox-profile.tar.gz.
    Otherwise the service looks on the boot stick
    (SDRBOXCFG partition, sdrbox-profile.tar.gz), so a fresh RAM session comes
    up with your stations, keys and settings; extra packages follow once the
    network is up (sdrbox-profile-packages.service).
  * Raspberry Pi: put sdrbox-profile.tar.gz on the boot partition next to
    sdrbox-credentials.txt; it is applied at the first boot.
  * Any box: sudo install -m 0600 FILE
    /var/lib/sdrbox-profile/pending-profile.tar.gz, reboot.

An installed system does not apply profiles from removable disks by itself
(someone could plug one in); set SDRBOX_PROFILE_FROM_DISK=1 in
/etc/default/sdrbox to allow it.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import io
import os
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import yaml

from . import __version__, backup, storage
from .processio import run_admin as _run

FORMAT = 1
PROFILE_MEMBER = "profile.yaml"
SECRET_NAMES = (
    *("token", "*token*", "*.key", "*.pem", "*secret*", "*password*", "*.psk"),
    "transmitters.json*",  # people of one box (accounts.py)
)
SECRET_MEMBERS = {("items", "accounts")}  # files that an archive names after the item
HOST_LOCAL_PROFILE_MEMBERS = {("items", "sdrbox-etc", "tx-enabled")}
# Boot-time profiles are unprompted inputs, so they have a much smaller budget
# than an explicitly restored backup (which may legitimately hold a large
# message database).  A larger profile can still be inspected and applied by
# an administrator with `sdrbox profile apply`.
MAX_AUTOMATIC_ARCHIVE_BYTES = 512 * 1024**2
MAX_AUTOMATIC_EXPANDED_BYTES = 2 * 1024**3
MAX_AUTOMATIC_MEMBER_BYTES = 1024**3
MAX_AUTOMATIC_MEMBERS = 10_000
MAX_AUTHORIZED_KEYS_BYTES = 4 * 1024**2
MAX_MERGED_AUTHORIZED_KEYS_BYTES = 8 * 1024**2
MAX_AUTHORIZED_KEYS_LINES = 20_000
MAX_PROFILE_PACKAGES = 256
MAX_PACKAGE_NAME_BYTES = 128
# Root services consume these files.  They must not live under /var/lib/sdrbox,
# whose owner is the unprivileged service account: owning the parent directory
# lets that account replace even a root-owned file between validation and use.
ROOT_STATE = Path("/var/lib/sdrbox-profile")
PENDING = ROOT_STATE / "pending-profile.tar.gz"
APPLIED = ROOT_STATE / "profile.applied"
APPLIED_ARCHIVE = ROOT_STATE / "profile-applied.tar.gz"
PACKAGES_PENDING = ROOT_STATE / "packages.pending"
ETC_COPY = Path("/etc/sdrbox/profile.yaml")
CFG_LABEL = "SDRBOXCFG"
PI_BOOT = Path("/boot/firmware")
LIVE_MEDIUM = Path("/run/live/medium")
FEATURE_PACKAGES = {
    "gpu": ("sdrdsp-vulkan",),
    "docker": ("docker-ce", "docker.io"),
    "adsb": ("readsb",),
    "desktop": ("lightdm", "gdm3", "sddm"),
}
FEATURE_HINTS = {
    "gpu": "GPU accelerator: install sdrdsp-vulkan from the release page (or 01-install.sh --gpu)",
    "docker": "Docker and OpenWebRX+: scripts/01-install.sh (without --no-docker)",
    "adsb": "ADS-B decoder: scripts/06-adsb.sh",
    "desktop": "desktop: scripts/01-install.sh (without --no-gui)",
}
PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]+$")
HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
TZ_RE = re.compile(r"^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+){0,2}$")
LAYOUT_RE = re.compile(r"^[a-z0-9_,()-]*$")
LOCALE_RE = re.compile(r"^[A-Za-z0-9_.@-]+$")

Run = Callable[..., subprocess.CompletedProcess]


class ProfileError(ValueError):
    pass


def _under(root: Path, path: Path | str) -> Path:
    return root / str(path).lstrip("/")


def _read(path: Path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def _kv(text: str, key: str) -> str:
    for line in text.splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip("\"'")
    return ""


# -- what goes in -------------------------------------------------------------


def login_user(root: Path = Path("/")) -> tuple[str, Path] | None:
    """The box's login user (sdr, else uid 1000) and its home."""
    first = None
    for line in _read(_under(root, "/etc/passwd")).splitlines():
        parts = line.split(":")
        if len(parts) < 7:
            continue
        if parts[0] == "sdr" and parts[5].startswith("/home/"):
            return parts[0], Path(parts[5])
        if parts[2] == "1000" and first is None:
            first = (parts[0], Path(parts[5]))
    return first


def items(
    config_path: Path, with_data: bool = False, with_secrets: bool = False
) -> list[backup.Item]:
    out = []
    for item in backup.default_items(config_path):
        if item.name == "sdrbox-defaults":
            # Startup relaxations (TX, open-network, trusted hosts and disk
            # auto-import) are per-machine root choices, not portable settings.
            continue
        if item.name in ("messages", "reception", "networks") and not with_data:
            continue
        if item.name == "openwebrx" and not with_secrets:
            continue  # users.json holds password hashes
        out.append(item)
    user = login_user()
    if user:
        out.append(backup.Item("ssh-keys", user[1] / ".ssh" / "authorized_keys", "file"))
    return out


def automatic_items() -> list[backup.Item]:
    """Destinations an unattended profile may restore.

    Do not derive this list from stations.yaml: dashboard editing deliberately
    makes that file writable by the service account, so a configured database
    or OpenWebRX path is not a root trust anchor.  Profiles with custom paths
    remain supported through the explicit, manual ``profile apply`` command.
    """
    out = [
        # Directory items intentionally admit future files below these exact
        # roots; backup's member validation prevents `..`, absolute and link
        # escapes.  Do not also list stations.yaml: it is already below
        # sdrbox-etc, and overlapping entries would make restore order matter.
        backup.Item("sdrbox-etc", Path("/etc/sdrbox"), "dir"),
        backup.Item("box-settings", Path("/etc/sdr-box.conf"), "file"),
        backup.Item("tx-bands", Path("/etc/sdrdsp/tx-bands.toml"), "file"),
        backup.Item("messages", Path("/var/lib/sdrbox/messages.db"), "sqlite"),
        backup.Item("reception", Path("/var/lib/sdrbox/reception.db"), "sqlite"),
        backup.Item("networks", Path("/var/lib/sdrbox/networks.db"), "sqlite"),
        backup.Item("occupancy", Path("/var/lib/sdrbox/occupancy.db"), "sqlite"),
        backup.Item("radio-history", Path("/var/lib/sdrbox/radiohistory.db"), "sqlite"),
        backup.Item("calibration", Path("/var/lib/sdrbox/calibration"), "dir"),
        backup.Item("tdoa-fixes", Path("/var/lib/sdrbox/tdoa"), "dir"),
        backup.Item("tx-audit", Path("/var/lib/sdrbox/tx-audit.jsonl"), "file"),
        backup.Item("gain", Path("/var/lib/sdrbox/gain/tuning.json"), "file"),
        backup.Item("field-tests", Path("/var/lib/sdrbox/fieldtests.json"), "file"),
        backup.Item("accounts", Path("/var/lib/sdrbox/accounts.json"), "file"),
        backup.Item("openwebrx", Path("/var/lib/openwebrx"), "dir"),
    ]
    if user := login_user():
        out.append(backup.Item("ssh-keys", user[1] / ".ssh" / "authorized_keys", "file"))
    return out


def secret_filter(with_secrets: bool):
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if PurePosixPath(info.name).parts in HOST_LOCAL_PROFILE_MEMBERS:
            return None
        if with_secrets:
            return info
        base = info.name.rsplit("/", 1)[-1]
        if PurePosixPath(info.name).parts in SECRET_MEMBERS:
            return None
        if any(fnmatch.fnmatch(base, pat) for pat in SECRET_NAMES):
            return None
        return info

    return keep


def read_system(root: Path = Path("/")) -> dict:
    sysinfo: dict = {}
    host = (_read(_under(root, "/etc/hostname")).strip() or platform.node()).lower()
    if HOST_RE.match(host):
        sysinfo["hostname"] = host
    tz = _read(_under(root, "/etc/timezone")).strip()
    if not tz:
        try:
            link = os.readlink(_under(root, "/etc/localtime"))
            if "zoneinfo/" in link:
                tz = link.split("zoneinfo/", 1)[1]
        except OSError:
            pass
    if tz:
        sysinfo["timezone"] = tz
    kb = _read(_under(root, "/etc/default/keyboard"))
    layout, variant = _kv(kb, "XKBLAYOUT"), _kv(kb, "XKBVARIANT")
    if layout:
        sysinfo["keyboard"] = {"layout": layout, "variant": variant}
    lang = _kv(_read(_under(root, "/etc/default/locale")), "LANG")
    if lang:
        sysinfo["locale"] = lang
    return sysinfo


def installed(pkg: str, root: Path = Path("/"), run: Run = _run) -> bool:
    res = run(
        [
            "dpkg-query",
            f"--admindir={_under(root, '/var/lib/dpkg')}",
            "-W",
            "-f=${db:Status-Abbrev}",
            pkg,
        ]
    )
    return res.returncode == 0 and res.stdout.startswith("ii")


def detect_features(root: Path = Path("/"), run: Run = _run) -> dict[str, bool]:
    return {
        name: any(installed(p, root, run) for p in pkgs) for name, pkgs in FEATURE_PACKAGES.items()
    }


def source_info(root: Path = Path("/")) -> dict:
    osr = _read(_under(root, "/etc/os-release"))
    return {
        "host": platform.node(),
        "distro": _kv(osr, "ID"),
        "release": _kv(osr, "VERSION_ID"),
        "arch": platform.machine(),
        "sdrbox": __version__,
        "live": LIVE_MEDIUM.is_dir(),
    }


def build(name: str, packages: list[str], run: Run = _run, root: Path = Path("/")) -> dict:
    old = load_yaml(_read(_under(root, ETC_COPY))) if _under(root, ETC_COPY).exists() else {}
    pkgs = list(dict.fromkeys([*(old.get("packages") or []), *packages]))
    return {
        "format": FORMAT,
        "name": name,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source": source_info(root),
        "system": read_system(root),
        "features": detect_features(root, run),
        "packages": pkgs,
        "storage": {"label": storage.LABEL, "data_dir": str(storage.data_dir())},
    }


def load_yaml(text: str) -> dict:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ProfileError(f"profile.yaml: {exc}") from None
    if not isinstance(data, dict):
        raise ProfileError("profile.yaml is not a mapping")
    return data


def validate(prof: dict) -> list[str]:
    errors = []
    if prof.get("format") != FORMAT:
        errors.append(f"profile format {prof.get('format')!r} not supported (want {FORMAT})")
    sysinfo = prof.get("system") or {}
    if not isinstance(sysinfo, dict):
        return [*errors, "system: not a mapping"]
    if "hostname" in sysinfo and not HOST_RE.match(str(sysinfo["hostname"])):
        errors.append(f"system.hostname: bad name {sysinfo['hostname']!r}")
    if "timezone" in sysinfo and not TZ_RE.match(str(sysinfo["timezone"])):
        errors.append(f"system.timezone: bad zone {sysinfo['timezone']!r}")
    kb = sysinfo.get("keyboard") or {}
    if not isinstance(kb, dict) or not all(
        LAYOUT_RE.match(str(kb.get(k, ""))) for k in ("layout", "variant")
    ):
        errors.append("system.keyboard: bad layout or variant")
    if "locale" in sysinfo and not LOCALE_RE.match(str(sysinfo["locale"])):
        errors.append(f"system.locale: bad locale {sysinfo['locale']!r}")
    pkgs = prof.get("packages") or []
    if not isinstance(pkgs, list) or not all(
        isinstance(p, str) and len(p.encode()) <= MAX_PACKAGE_NAME_BYTES and PKG_RE.fullmatch(p)
        for p in pkgs
    ):
        errors.append("packages: must be a list of Debian package names")
    elif len(pkgs) > MAX_PROFILE_PACKAGES:
        errors.append(f"packages: at most {MAX_PROFILE_PACKAGES} names")
    features = prof.get("features") or {}
    if (
        not isinstance(features, dict)
        or len(features) > len(FEATURE_HINTS) + 16
        or not all(
            isinstance(name, str) and isinstance(wanted, bool) for name, wanted in features.items()
        )
    ):
        errors.append("features: must be a small mapping of names to booleans")
    return errors


# -- export -------------------------------------------------------------------


def export(
    config_path: Path,
    out: Path,
    name: str | None = None,
    packages: list[str] | None = None,
    with_data: bool = False,
    with_secrets: bool = False,
    run: Run = _run,
) -> dict:
    prof = build(name or platform.node() or "sdrbox", list(packages or []), run)
    errors = validate(prof)
    if errors:
        raise ProfileError("; ".join(errors))
    # Build and verify privately before replacing a working profile. FAT
    # cannot enforce Unix mode bits, so never put secrets there.
    with tempfile.TemporaryDirectory() as folder:
        archive = Path(folder) / "profile.tar.gz"
        manifest = backup.create(
            items(config_path, with_data, with_secrets),
            archive,
            tar_filter=secret_filter(with_secrets),
            extra={PROFILE_MEMBER: yaml.safe_dump(prof, sort_keys=False).encode()},
            kind="profile",
        )
        if manifest["problems"]:
            raise ProfileError("profile verification failed: " + ", ".join(manifest["problems"]))
        out.parent.mkdir(parents=True, exist_ok=True)
        _publish(archive, out, private=with_data or with_secrets)
    manifest["profile"] = prof
    return manifest


def _publish(archive: Path, dest: Path, *, private: bool = False) -> None:
    """Use a sibling temporary file so interrupted copies preserve the last export."""
    archive = Path(os.path.abspath(archive))
    dest = Path(os.path.abspath(dest))
    if backup._secure_dirfd_available():
        try:
            with (
                backup._regular_source(archive) as (src, source_stat),
                backup._open_parent_fd(dest) as parent_fd,
            ):
                if source_stat.st_size > backup.MAX_ARCHIVE_BYTES:
                    raise ProfileError(
                        f"{archive}: profile exceeds {backup.MAX_ARCHIVE_BYTES} bytes"
                    )
                try:
                    existing = os.stat(dest.name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    existing = None
                if existing is not None and not stat.S_ISREG(existing.st_mode):
                    raise ProfileError(f"refusing non-regular profile destination {dest}")

                temp_name, temp_fd = backup._temporary_at(parent_fd, dest.name)
                try:
                    reader = backup._HashingReader(src, source_stat.st_size)
                    with os.fdopen(os.dup(temp_fd), "w+b") as dst:
                        shutil.copyfileobj(reader, dst)
                        dst.flush()
                        os.fsync(dst.fileno())
                    if reader.size != source_stat.st_size:
                        raise ProfileError(f"failed to verify the copy on {dest.parent}")
                    source_after = os.fstat(src.fileno())
                    if (
                        source_after.st_size != source_stat.st_size
                        or source_after.st_mtime_ns != source_stat.st_mtime_ns
                        or source_after.st_ctime_ns != source_stat.st_ctime_ns
                    ):
                        raise ProfileError(f"{archive}: profile changed while it was copied")
                    os.fchmod(temp_fd, 0o600)
                    if private and os.fstat(temp_fd).st_mode & 0o077:
                        raise ProfileError(
                            "choose a private filesystem for profiles with data or secrets"
                        )
                    if not backup._same_fds(src.fileno(), temp_fd):
                        raise ProfileError(f"failed to verify the copy on {dest.parent}")
                    os.fsync(temp_fd)
                    expected = os.fstat(temp_fd)
                    named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
                    if not stat.S_ISREG(named.st_mode) or not backup._same_inode(expected, named):
                        raise ProfileError(f"temporary profile for {dest} was replaced")
                    os.replace(
                        temp_name,
                        dest.name,
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                    )
                    temp_name = ""
                    with contextlib.suppress(OSError):
                        os.fsync(parent_fd)
                finally:
                    os.close(temp_fd)
                    if temp_name:
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(temp_name, dir_fd=parent_fd)
            return
        except backup.RestoreError as exc:
            raise ProfileError(str(exc)) from None

    # Portable fallback. Profile auto-application is a POSIX feature; this is
    # retained for inspecting/exporting profiles on platforms without dir-fds.
    if dest.is_symlink() or dest.parent.resolve() != dest.parent.absolute():
        raise ProfileError(f"refusing a link in the profile destination {dest}")
    if archive.is_symlink() or archive.stat().st_size > backup.MAX_ARCHIVE_BYTES:
        raise ProfileError(f"refusing unsafe profile source {archive}")
    tmp = None
    try:
        with (
            archive.open("rb") as src,
            tempfile.NamedTemporaryFile(dir=dest.parent, delete=False) as dst,
        ):
            tmp = Path(dst.name)
            if private and os.fstat(dst.fileno()).st_mode & 0o077:
                raise ProfileError("choose a private filesystem for profiles with data or secrets")
            shutil.copyfileobj(src, dst)
            dst.flush()
            os.fsync(dst.fileno())
        if sha256(tmp) != sha256(archive):
            raise ProfileError(f"failed to verify the copy on {dest.parent}")
        tmp.replace(dest)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def export_to_disk(config_path: Path, disk_root: Path, name: str) -> Path:
    if Path(name).name != name or not name:
        raise ProfileError("expected a profile name without path components")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = disk_root / "profiles" / f"sdrbox-profile-{name}-{stamp}.tar.gz"
    export(config_path, dest, name=name)
    boot = disk_root / "profiles" / storage.BOOT_PROFILE
    _publish(dest, boot)
    mark_applied(boot)  # this box already has these settings
    return dest


def cfg_partition(run: Run = _run) -> str | None:
    res = run(["blkid", "-c", "/dev/null", "-t", f"LABEL={CFG_LABEL}", "-o", "device"])
    devices = res.stdout.splitlines()
    if res.returncode or len(devices) != 1:
        return None
    dev = devices[0]
    if is_live():
        # A second stick with the expected label is not the boot medium.
        medium = run(["findmnt", "-rn", "-o", "SOURCE", "-M", str(LIVE_MEDIUM)])
        src = medium.stdout.strip()
        if medium.returncode or not src.startswith("/dev/"):
            return None
        source = run(["lsblk", "-dno", "PKNAME", src])
        config = run(["lsblk", "-dno", "PKNAME", dev])
        if source.returncode or config.returncode or not config.stdout.strip():
            return None
        if (source.stdout.strip() or Path(src).resolve().name) != config.stdout.strip():
            return None
    return dev


@contextlib.contextmanager
def _config_mount(dev: str, run: Run, *, writable: bool = False):
    # Never recursively remove this directory. An unmount failure means it
    # could still contain the entire configuration partition.
    mnt = tempfile.mkdtemp(prefix="sdrbox-cfg-")
    try:
        mode = "rw" if writable else "ro"
        res = run(["mount", "-t", "vfat", "-o", f"{mode},nodev,nosuid,noexec", dev, mnt])
        if res.returncode:
            raise ProfileError(f"mount {dev}: {res.stderr.strip()}")
        try:
            yield Path(mnt)
        finally:
            if run(["umount", mnt]).returncode:
                raise ProfileError(f"cannot unmount {mnt}, keep {dev} connected")
    finally:
        with contextlib.suppress(OSError):
            os.rmdir(mnt)


def copy_to_stick(archive: Path, run: Run = _run) -> str:
    dev = cfg_partition(run)
    if not dev:
        raise ProfileError(f"no {CFG_LABEL} partition (is the live stick plugged in?)")
    with _config_mount(dev, run, writable=True) as mnt:
        if archive.stat().st_size > shutil.disk_usage(mnt).free:
            raise ProfileError(f"not enough free space on {CFG_LABEL} for a new profile")
        _publish(archive, mnt / storage.BOOT_PROFILE)
    mark_applied(archive)
    return f"{dev}:/{storage.BOOT_PROFILE}"


# -- apply --------------------------------------------------------------------


def read_archive(archive: Path, *, automatic: bool = False) -> tuple[dict, dict]:
    """(profile, manifest) of a profile archive."""
    try:
        backup._preflight_tar_stream(
            archive,
            max_archive_bytes=(
                MAX_AUTOMATIC_ARCHIVE_BYTES if automatic else backup.MAX_ARCHIVE_BYTES
            ),
            max_members=MAX_AUTOMATIC_MEMBERS if automatic else backup.MAX_MEMBERS,
            max_member_bytes=(MAX_AUTOMATIC_MEMBER_BYTES if automatic else backup.MAX_MEMBER_BYTES),
            max_expanded_bytes=(
                MAX_AUTOMATIC_EXPANDED_BYTES if automatic else backup.MAX_EXPANDED_BYTES
            ),
        )
        with tarfile.open(archive, "r:gz") as tar:
            members = backup.archive_members(
                tar,
                archive,
                max_members=MAX_AUTOMATIC_MEMBERS if automatic else backup.MAX_MEMBERS,
                max_member_bytes=(
                    MAX_AUTOMATIC_MEMBER_BYTES if automatic else backup.MAX_MEMBER_BYTES
                ),
                max_expanded_bytes=(
                    MAX_AUTOMATIC_EXPANDED_BYTES if automatic else backup.MAX_EXPANDED_BYTES
                ),
            )
            try:
                found = [member for member in members if member.name == PROFILE_MEMBER]
                if len(found) != 1:
                    raise KeyError(PROFILE_MEMBER)
                raw = backup.read_member_bytes(
                    tar, found[0], archive, backup.MAX_METADATA_BYTES
                ).decode()
                prof = load_yaml(raw)
            except (KeyError, AttributeError, UnicodeError):
                raise ProfileError(
                    f"{archive}: not an sdrbox profile (no {PROFILE_MEMBER})"
                ) from None
            manifest = backup._read_manifest(tar, archive, members)
    except backup.RestoreError as exc:
        raise ProfileError(str(exc)) from None
    except (OSError, tarfile.TarError, ValueError, EOFError, AttributeError, KeyError) as exc:
        if isinstance(exc, ProfileError):
            raise
        raise ProfileError(f"{archive}: {exc}") from None
    errors = validate(prof)
    if not isinstance(manifest, dict) or manifest.get("kind") != "profile":
        raise ProfileError(f"{archive}: not an sdrbox profile")
    entries = manifest.get("items")
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict)
        and all(isinstance(entry.get(k), str) for k in ("name", "kind", "path"))
        for entry in entries
    ):
        raise ProfileError(f"{archive}: invalid profile file list")
    if (
        not isinstance(manifest.get("checksums"), dict)
        or PROFILE_MEMBER not in manifest["checksums"]
    ):
        raise ProfileError(f"{archive}: missing profile checksum")
    if errors:
        raise ProfileError(f"{archive}: " + "; ".join(errors))
    return prof, manifest


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with backup._regular_source(path) as (source, before):
            if before.st_size > backup.MAX_ARCHIVE_BYTES:
                raise ProfileError(f"{path}: profile exceeds {backup.MAX_ARCHIVE_BYTES} bytes")
            for chunk in iter(lambda: source.read(1 << 20), b""):
                h.update(chunk)
            after = os.fstat(source.fileno())
            if (
                not backup._same_inode(before, after)
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
            ):
                raise ProfileError(f"{path}: profile changed while it was hashed")
    except backup.RestoreError as exc:
        raise ProfileError(str(exc)) from None
    return h.hexdigest()


def _atomic_text(
    path: Path,
    text: str,
    *,
    mode: int,
    private_parent: bool = False,
    root_owned: bool = False,
) -> None:
    """Write text through a pinned parent and publish one regular inode."""
    path = Path(os.path.abspath(path))
    data = text.encode()
    if backup._secure_dirfd_available():
        try:
            with backup._open_parent_fd(path) as parent_fd:
                if private_parent:
                    if os.geteuid() == 0:
                        os.fchown(parent_fd, 0, 0)
                    os.fchmod(parent_fd, 0o700)
                try:
                    existing = os.stat(path.name, dir_fd=parent_fd, follow_symlinks=False)
                except FileNotFoundError:
                    existing = None
                if existing is not None and not stat.S_ISREG(existing.st_mode):
                    raise ProfileError(f"refusing non-regular state destination {path}")
                temp_name, temp_fd = backup._temporary_at(parent_fd, path.name)
                try:
                    with os.fdopen(os.dup(temp_fd), "wb") as destination:
                        destination.write(data)
                        destination.flush()
                        os.fsync(destination.fileno())
                    if root_owned and os.geteuid() == 0:
                        os.fchown(temp_fd, 0, 0)
                    os.fchmod(temp_fd, mode)
                    os.fsync(temp_fd)
                    expected = os.fstat(temp_fd)
                    named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
                    if not stat.S_ISREG(named.st_mode) or not backup._same_inode(expected, named):
                        raise ProfileError(f"temporary state file for {path} was replaced")
                    os.replace(
                        temp_name,
                        path.name,
                        src_dir_fd=parent_fd,
                        dst_dir_fd=parent_fd,
                    )
                    temp_name = ""
                    with contextlib.suppress(OSError):
                        os.fsync(parent_fd)
                finally:
                    os.close(temp_fd)
                    if temp_name:
                        with contextlib.suppress(FileNotFoundError):
                            os.unlink(temp_name, dir_fd=parent_fd)
            return
        except backup.RestoreError as exc:
            raise ProfileError(str(exc)) from None

    path.parent.mkdir(mode=0o700 if private_parent else 0o755, parents=True, exist_ok=True)
    if path.is_symlink() or path.parent.is_symlink():
        raise ProfileError(f"refusing a link in state destination {path}")
    if private_parent:
        os.chmod(path.parent, 0o700)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, prefix=f".{path.name}.", delete=False
        ) as fh:
            tmp = Path(fh.name)
            if hasattr(os, "fchmod"):
                os.fchmod(fh.fileno(), mode)
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        tmp = None
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _write_private(path: Path, text: str) -> None:
    """Atomically write a root-consumed state file in its private directory."""
    _atomic_text(path, text, mode=0o600, private_parent=True, root_owned=True)


def mark_applied(archive: Path, root: Path = Path("/")) -> None:
    marker = _under(root, APPLIED)
    # A non-root interactive export may not be able to record the marker.
    with contextlib.suppress(OSError, ProfileError):
        _write_private(marker, f"{sha256(archive)} {archive.name}\n")


def already_applied(archive: Path, root: Path = Path("/")) -> bool:
    return _read(_under(root, APPLIED)).split(" ", 1)[0] == sha256(archive)


def _set_kv(path: Path, values: dict[str, str]) -> None:
    lines = _read(path).splitlines()
    for key, value in values.items():
        new = f'{key}="{value}"'
        for i, line in enumerate(lines):
            if line.strip().startswith(f"{key}="):
                lines[i] = new
                break
        else:
            lines.append(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")


def apply_system(
    sysinfo: dict, root: Path, live_root: bool, run: Run, keep_hostname: bool
) -> list[str]:
    done = []
    host = sysinfo.get("hostname")
    if host and not keep_hostname:
        old = _read(_under(root, "/etc/hostname")).strip()
        if old != host:
            _under(root, "/etc/hostname").write_text(f"{host}\n")
            hosts = _under(root, "/etc/hosts")
            text = _read(hosts)
            if re.search(r"^127\.0\.1\.1\s", text, re.M):
                text = re.sub(r"^127\.0\.1\.1\s.*$", f"127.0.1.1\t{host}", text, flags=re.M)
            else:
                text += f"127.0.1.1\t{host}\n"
            hosts.write_text(text)
            if live_root:
                run(["hostname", host])
            done.append(f"hostname {host}")
    tz = sysinfo.get("timezone")
    if tz:
        zone = _under(root, f"/usr/share/zoneinfo/{tz}")
        if zone.is_file():
            lt = _under(root, "/etc/localtime")
            if not lt.is_symlink() or os.readlink(lt) != f"/usr/share/zoneinfo/{tz}":
                lt.unlink(missing_ok=True)
                lt.symlink_to(f"/usr/share/zoneinfo/{tz}")
                _under(root, "/etc/timezone").write_text(f"{tz}\n")
                done.append(f"time zone {tz}")
        else:
            done.append(f"time zone {tz} unknown here: skipped")
    kb = sysinfo.get("keyboard") or {}
    if kb.get("layout"):
        path = _under(root, "/etc/default/keyboard")
        text = _read(path)
        if _kv(text, "XKBLAYOUT") != kb["layout"] or _kv(text, "XKBVARIANT") != kb.get(
            "variant", ""
        ):
            _set_kv(path, {"XKBLAYOUT": kb["layout"], "XKBVARIANT": kb.get("variant", "")})
            if live_root:
                run(["setupcon", "--force", "-k"])
            done.append(
                f"keyboard {kb['layout']}{' ' + kb['variant'] if kb.get('variant') else ''}"
            )
    loc = sysinfo.get("locale")
    if loc:
        have = run(["locale", "-a"]).stdout.lower().replace("-", "").split()
        if loc.lower().replace("-", "") in have or loc in ("C.UTF-8", "C"):
            path = _under(root, "/etc/default/locale")
            if _kv(_read(path), "LANG") != loc:
                _set_kv(path, {"LANG": loc})
                done.append(f"locale {loc}")
        else:
            done.append(f"locale {loc} not generated here: skipped")
    return done


def _read_authorized_keys(target: Path) -> str:
    """Read a regular key file without following a user-controlled link."""
    if backup._secure_dirfd_available():
        with backup._open_parent_fd(target) as parent_fd:
            fd, _existing = backup._existing_at(parent_fd, target.name)
            if fd is None:
                return ""
            with os.fdopen(fd, "rb") as source:
                data = source.read(MAX_AUTHORIZED_KEYS_BYTES + 1)
            if len(data) > MAX_AUTHORIZED_KEYS_BYTES:
                raise ProfileError(f"{target}: authorized_keys is too large")
            return data.decode(errors="replace")
    if target.is_symlink() or target.parent.is_symlink():
        raise ProfileError(f"refusing a link in {target}")
    try:
        data = target.read_bytes()
    except OSError:
        return ""
    if len(data) > MAX_AUTHORIZED_KEYS_BYTES:
        raise ProfileError(f"{target}: authorized_keys is too large")
    return data.decode(errors="replace")


def _merge_keys_secure(target: Path, data: bytes) -> None:
    with backup._open_parent_fd(target) as parent_fd:
        # The descriptor stays attached to the same .ssh directory even if its
        # owner renames or replaces that pathname during profile application.
        owner = os.fstat(parent_fd)
        temp_name, temp_fd = backup._temporary_at(parent_fd, target.name)
        try:
            with os.fdopen(os.dup(temp_fd), "wb") as destination:
                destination.write(data)
                destination.flush()
                os.fsync(destination.fileno())
            if os.geteuid() == 0:
                os.fchown(temp_fd, owner.st_uid, owner.st_gid)
            os.fchmod(temp_fd, 0o600)
            os.fsync(temp_fd)
            expected = os.fstat(temp_fd)
            named = os.stat(temp_name, dir_fd=parent_fd, follow_symlinks=False)
            if named.st_dev != expected.st_dev or named.st_ino != expected.st_ino:
                raise ProfileError(f"temporary key file for {target} was replaced")
            os.replace(
                temp_name,
                target.name,
                src_dir_fd=parent_fd,
                dst_dir_fd=parent_fd,
            )
            temp_name = ""
            installed = os.stat(target.name, dir_fd=parent_fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(installed.st_mode)
                or installed.st_dev != expected.st_dev
                or installed.st_ino != expected.st_ino
            ):
                raise ProfileError(f"key file {target} changed during replacement")
            directory_fd = os.open(
                ".", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd
            )
            try:
                if os.geteuid() == 0:
                    os.fchown(directory_fd, owner.st_uid, owner.st_gid)
                os.fchmod(directory_fd, 0o700)
                with contextlib.suppress(OSError):
                    os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            os.close(temp_fd)
            if temp_name:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(temp_name, dir_fd=parent_fd)


def merge_keys(target: Path, before: str) -> None:
    """authorized_keys: keep existing keys and add the profile's, atomically."""
    lines: list[bytes] = []
    seen: set[str] = set()
    count = 0
    size = 0
    for text in (before, _read_authorized_keys(target)):
        for raw in io.StringIO(text):
            line = raw.rstrip("\r\n")
            if not line.strip():
                continue
            count += 1
            if count > MAX_AUTHORIZED_KEYS_LINES:
                raise ProfileError(
                    f"authorized_keys has more than {MAX_AUTHORIZED_KEYS_LINES} lines"
                )
            if line in seen:
                continue
            encoded = line.encode() + b"\n"
            size += len(encoded)
            if size > MAX_MERGED_AUTHORIZED_KEYS_BYTES:
                raise ProfileError("merged authorized_keys is too large")
            seen.add(line)
            lines.append(encoded)
    data = b"".join(lines)
    if backup._secure_dirfd_available():
        _merge_keys_secure(target, data)
        return
    # Profiles are a Unix provisioning feature; this fallback keeps offline
    # tooling functional where POSIX directory-relative APIs do not exist.
    if target.is_symlink() or target.parent.is_symlink():
        raise ProfileError(f"refusing a link in {target}")
    target.write_bytes(data)
    home = target.parent.parent
    with contextlib.suppress(OSError):
        owner = home.stat()
        for path in (target.parent, target):
            os.chown(path, owner.st_uid, owner.st_gid)
        os.chmod(target.parent, 0o700)
        os.chmod(target, 0o600)


def apply(
    archive: Path,
    root: Path = Path("/"),
    packages: bool = True,
    keep_hostname: bool = False,
    run: Run = _run,
    *,
    _snapshot: bool = True,
) -> list[str]:
    """Set the system under root up from the profile. Returns what was done."""
    if _snapshot:
        # Profile metadata, restored files and package/system actions must all
        # come from the same immutable bytes, even for a user-writable source.
        with backup.snapshot_archive(archive) as staged:
            return apply(
                staged,
                root,
                packages,
                keep_hostname,
                run,
                _snapshot=False,
            )
    root = root.resolve()
    prof, manifest = read_archive(archive)
    live_root = root == Path("/")
    done: list[str] = []
    keys = next((Path(i["path"]) for i in manifest["items"] if i["name"] == "ssh-keys"), None)
    keys_before = _read_authorized_keys(_under(root, keys)) if keys else ""
    written = backup._restore_snapshot(archive, root)
    if keys:
        merge_keys(_under(root, keys), keys_before)
    done.append(f"{len(written)} file(s) written")
    done += apply_system(prof.get("system") or {}, root, live_root, run, keep_hostname)
    etc_copy = _under(root, ETC_COPY)
    keep = {k: prof[k] for k in ("format", "name", "system", "packages") if k in prof}
    _atomic_text(
        etc_copy,
        yaml.safe_dump(keep, sort_keys=False),
        mode=0o644,
        root_owned=True,
    )
    # A configured box (stations file written by setup) runs sdrbox at boot.
    if _under(root, "/etc/sdrbox/.configured").exists():
        if live_root:
            run(["systemctl", "enable", "sdrbox.service"])
            run(["systemctl", "start", "--no-block", "sdrbox.service"])
        else:
            run(["systemctl", f"--root={root}", "enable", "sdrbox.service"])
        done.append("sdrbox.service enabled")
    missing = [p for p in prof.get("packages") or [] if not installed(p, root, run)]
    if missing:
        pend = _under(root, PACKAGES_PENDING)
        _write_private(pend, "\n".join(missing) + "\n")
        if packages and live_root and Path("/run/systemd/system").exists():
            run(["systemctl", "start", "--no-block", "sdrbox-profile-packages.service"])
            done.append(f"installing {len(missing)} package(s) once online: {' '.join(missing)}")
        else:
            done.append(
                f"{len(missing)} package(s) to install at the next boot: {' '.join(missing)}"
            )
    feats = prof.get("features") or {}
    here = detect_features(root, run)
    for name, wanted in feats.items():
        if wanted and not here.get(name) and name in FEATURE_HINTS:
            done.append(f"not here: {FEATURE_HINTS[name]}")
    mark_applied(archive, root)
    return done


def install_packages(run: Run = _run, pending: Path | None = None) -> tuple[bool, str]:
    pending = pending or PACKAGES_PENDING
    try:
        names = pending.read_text()
    except PermissionError:
        return False, "the package list is readable by root only: sudo sdrbox profile packages"
    except OSError:
        names = ""
    pkgs = [p for p in names.split() if PKG_RE.fullmatch(p)]
    if len(pkgs) > MAX_PROFILE_PACKAGES or any(
        len(package.encode()) > MAX_PACKAGE_NAME_BYTES for package in pkgs
    ):
        return False, "pending package list exceeds the safety limit"
    if not pkgs:
        pending.unlink(missing_ok=True)
        return True, "nothing to install"
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
    run(["apt-get", "update", "-q"], env=env)
    res = run(["apt-get", "install", "-y", "-q", *pkgs], env=env)
    if res.returncode != 0:
        # One unknown name must not block the rest.
        failed = []
        for p in pkgs:
            if run(["apt-get", "install", "-y", "-q", p], env=env).returncode != 0:
                failed.append(p)
        if failed:
            _write_private(pending, "\n".join(failed) + "\n")
            return False, f"could not install: {' '.join(failed)}"
    pending.unlink(missing_ok=True)
    return True, f"installed {' '.join(pkgs)}"


# -- where a boot looks -------------------------------------------------------


def is_live() -> bool:
    return LIVE_MEDIUM.is_dir() or "boot=live" in _read(Path("/proc/cmdline"))


def from_disk_allowed() -> bool:
    return _kv(_read(Path("/etc/default/sdrbox")), "SDRBOX_PROFILE_FROM_DISK") in (
        "1",
        "yes",
        "true",
    )


def disk_profiles_enabled(live: bool | None = None) -> bool:
    """A data disk's boot profile is used only when opted in."""
    if live is None:
        live = is_live()
    return from_disk_allowed() or (
        live and "sdrbox.profile-from-disk=1" in _read(Path("/proc/cmdline")).split()
    )


def configured() -> bool:
    return Path("/etc/sdrbox/.configured").exists()


def candidates(run: Run = _run, mount_disk: bool = True) -> list[tuple[Path, str]]:
    """Profiles a boot may apply, best first, as (path, where)."""
    found: list[tuple[Path, str]] = []
    if PENDING.is_file() and not PENDING.is_symlink():
        found.append((PENDING, f"pending ({PENDING.parent})"))
    live = is_live()
    if disk_profiles_enabled(live):
        dev = storage.find_device()
        target = storage.data_dir()
        if dev and mount_disk and not storage.mounted_device(target):
            with contextlib.suppress(storage.StorageError):
                storage.mount(dev, target, run)
        boot = target / "profiles" / storage.BOOT_PROFILE
        mounted = storage.mounted_device(target)
        if (
            dev
            and mounted
            and os.path.realpath(dev) == os.path.realpath(mounted)
            and storage.is_data_disk(target)
            and boot.is_file()
            and boot.resolve() == boot
        ):
            found.append((boot, "data disk"))
    if live:
        dev = cfg_partition(run)
        if dev:
            copy = Path("/run/sdrbox") / storage.BOOT_PROFILE
            with _config_mount(dev, run) as mnt:
                src = mnt / storage.BOOT_PROFILE
                if src.is_file() and not src.is_symlink():
                    copy.parent.mkdir(parents=True, exist_ok=True)
                    _publish(src, copy)
                    found.append((copy, f"live stick ({CFG_LABEL})"))
    if not configured():
        pi = PI_BOOT / storage.BOOT_PROFILE
        if pi.is_file() and not pi.is_symlink():
            found.append((pi, "boot partition"))
    return found


def _check_automatic_destinations(manifest: dict) -> None:
    allowed = {(item.name, str(item.path), item.kind) for item in automatic_items()}
    for entry in manifest["items"]:
        destination = (entry["name"], entry["path"], entry["kind"])
        if destination not in allowed:
            raise ProfileError("custom profile destinations require manual review")
    if any(
        PurePosixPath(name).parts in HOST_LOCAL_PROFILE_MEMBERS
        for name in manifest["checksums"]
        if isinstance(name, str)
    ):
        raise ProfileError("host-local TX enablement cannot be applied automatically")


def _private_automatic_source(path: Path, where: str) -> bool:
    """Sources that persist on an installed system cross the sdr/root boundary."""
    return path == PENDING or (where == "data disk" and not is_live())


def autoapply(out, run: Run = _run, wait: float = 0) -> int:
    """What sdrbox-profile.service runs at boot."""
    deadline = time.monotonic() + wait
    found = candidates(run)
    # A data disk may still be coming up on a live boot; give it a moment,
    # but only when its profile would be used at all: waiting otherwise held
    # up SSH, sdrbox and the desktop by the whole --wait on every live boot.
    while not found and time.monotonic() < deadline and is_live() and disk_profiles_enabled():
        time.sleep(1)
        found = candidates(run)
    if not found:
        out.write("no profile to apply\n")
        return 0
    path, where = found[0]
    try:
        # Open once without following links, then freeze into a root-private
        # snapshot *before* hashing or parsing. Persistent installed-system
        # sources must additionally be root-owned and non-writable to `sdr`.
        with backup.snapshot_archive(
            path,
            max_bytes=MAX_AUTOMATIC_ARCHIVE_BYTES,
            require_root_private=_private_automatic_source(path, where),
        ) as staged:
            if already_applied(staged):
                out.write(f"profile from {where} already applied\n")
                return 0
            _, manifest = read_archive(staged, automatic=True)
            _check_automatic_destinations(manifest)
            done = apply(staged, run=run, _snapshot=False)
    except (ProfileError, backup.RestoreError, OSError) as exc:
        out.write(f"error: profile from {where}: {exc}\n")
        return 1
    out.write(f"applied profile from {where}: {'; '.join(done)}\n")
    if path == PENDING:
        PENDING.replace(APPLIED_ARCHIVE)
    return 0


# -- commands -----------------------------------------------------------------


def cmd_export(args, out) -> int:
    name = args.name or platform.node() or "sdrbox"
    if Path(name).name != name:
        out.write("error: expected a profile name without path components\n")
        return 2
    if (args.with_secrets or args.with_data) and (args.to_disk or args.to_stick):
        out.write("error: export sensitive profiles directly to a private file\n")
        return 2
    if args.to_disk:
        target = storage.data_dir()
        if not (storage.mounted_device(target) and storage.is_data_disk(target)):
            out.write(f"error: no data disk mounted on {target} (sdrbox storage status)\n")
            return 1
    path = Path(args.file) if args.file else None
    if path is None:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        base = storage.data_dir() / "profiles" if args.to_disk else Path(".")
        path = base / f"sdrbox-profile-{name}-{stamp}.tar.gz"
    pkgs = args.package or []
    bad = [p for p in pkgs if not PKG_RE.match(p)]
    if bad:
        out.write(f"error: not a package name: {' '.join(bad)}\n")
        return 2
    try:
        manifest = export(Path(args.config), path, name, pkgs, args.with_data, args.with_secrets)
    except (ProfileError, backup.RestoreError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(
        f"Wrote {path}: {', '.join(i['name'] for i in manifest['items']) or 'settings only'}\n"
    )
    if args.with_secrets:
        out.write("  includes secrets (dashboard token, OpenWebRX+ users): keep the file private\n")
    if args.to_disk:
        boot = storage.data_dir() / "profiles" / storage.BOOT_PROFILE
        try:
            _publish(path, boot)
        except (ProfileError, OSError) as exc:
            out.write(f"error: {exc}\n")
            return 1
        mark_applied(boot)
        out.write(f"  boot profile: {boot}\n")
    if args.to_stick:
        try:
            out.write(f"  on the stick: {copy_to_stick(path)}\n")
        except (ProfileError, OSError) as exc:
            out.write(f"error: {exc}\n")
            return 1
    return 0


def describe(prof: dict, manifest: dict, out) -> None:
    src = prof.get("source") or {}
    out.write(f"name:      {prof.get('name')}  (created {prof.get('created')})\n")
    out.write(
        f"from:      {src.get('host')}, {src.get('distro')} {src.get('release')} {src.get('arch')}, "
        f"sdrbox {src.get('sdrbox')}{', live' if src.get('live') else ''}\n"
    )
    for k, v in (prof.get("system") or {}).items():
        if isinstance(v, dict):
            v = " ".join(str(x) for x in v.values() if x)
        out.write(f"{k + ':':<11}{v}\n")
    feats = [k for k, v in (prof.get("features") or {}).items() if v]
    out.write(f"features:  {', '.join(feats) or 'none'}\n")
    out.write(f"packages:  {' '.join(prof.get('packages') or []) or 'none'}\n")
    out.write(f"files:     {', '.join(i['name'] for i in manifest.get('items', []))}\n")


def cmd_show(args, out) -> int:
    try:
        with backup.snapshot_archive(Path(args.file)) as staged:
            prof, manifest = read_archive(staged)
    except (ProfileError, backup.RestoreError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    describe(prof, manifest, out)
    return 0


def cmd_apply(args, out) -> int:
    path, root = Path(args.file), Path(args.root)
    try:
        with backup.snapshot_archive(path) as staged:
            prof, manifest = read_archive(staged)
            steps = backup.plan_restore(staged, root)
            if args.dry_run:
                describe(prof, manifest, out)
                for _, target in steps:
                    out.write(f"would write {target}\n")
                return 0
            done = apply(
                staged,
                root,
                packages=not args.no_packages,
                keep_hostname=args.keep_hostname,
                _snapshot=False,
            )
    except (ProfileError, backup.RestoreError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    for line in done:
        out.write(f"  {line}\n")
    if root == Path("/"):
        out.write("Restart sdrbox to use the new stations: sudo systemctl restart sdrbox\n")
    return 0


def cmd_find(args, out) -> int:
    try:
        found = candidates(mount_disk=False)
    except (ProfileError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    if not found:
        out.write("no profile where a boot looks\n")
    for path, where in found:
        try:
            with backup.snapshot_archive(path, max_bytes=MAX_AUTOMATIC_ARCHIVE_BYTES) as staged:
                state = "applied" if already_applied(staged) else "not applied yet"
        except (ProfileError, backup.RestoreError, OSError) as exc:
            state = f"unsafe or unreadable: {exc}"
        out.write(f"{where:<28} {path}  ({state})\n")
    return 0


def cmd_autoapply(args, out) -> int:
    try:
        return autoapply(out, wait=args.wait)
    except (ProfileError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1


def cmd_packages(args, out) -> int:
    ok, msg = install_packages()
    out.write(msg + "\n")
    return 0 if ok else 1


def add_commands(sub) -> None:
    import argparse

    p = sub.add_parser("profile", help="export or apply a box profile (settings, no passwords)")
    ps = p.add_subparsers(dest="profile_cmd", required=True)
    e = ps.add_parser("export", help="write this box's profile")
    e.add_argument("file", nargs="?", help="archive (default: sdrbox-profile-<name>-<time>.tar.gz)")
    e.add_argument("--name", help="profile name (default: hostname)")
    e.add_argument("--package", action="append", metavar="PKG", help="extra package to install")
    e.add_argument("--with-data", action="store_true", help="add the decoded-message database")
    e.add_argument(
        "--with-secrets", action="store_true", help="add the dashboard token and OpenWebRX+ users"
    )
    e.add_argument(
        "--to-disk", action="store_true", help="save on the data disk as its boot profile"
    )
    e.add_argument("--to-stick", action="store_true", help="copy onto the live stick (SDRBOXCFG)")
    e.set_defaults(func=cmd_export)
    s = ps.add_parser("show", help="what a profile holds")
    s.add_argument("file")
    s.set_defaults(func=cmd_show)
    a = ps.add_parser("apply", help="set this box up from a profile")
    a.add_argument("file")
    a.add_argument("--dry-run", action="store_true", help="only list what would change")
    a.add_argument("--root", default="/", help="apply to a system mounted here")
    a.add_argument("--no-packages", action="store_true", help="do not install extra packages now")
    a.add_argument("--keep-hostname", action="store_true", help="leave the hostname as it is")
    a.set_defaults(func=cmd_apply)
    ps.add_parser("find", help="profiles a boot would apply").set_defaults(func=cmd_find)
    b = ps.add_parser("autoapply", help=argparse.SUPPRESS)
    b.add_argument("--wait", type=float, default=0)
    b.set_defaults(func=cmd_autoapply)
    ps.add_parser("packages", help=argparse.SUPPRESS).set_defaults(func=cmd_packages)

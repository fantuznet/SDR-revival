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
  * Any box: sudo cp FILE /var/lib/sdrbox/pending-profile.tar.gz, reboot.

An installed system does not apply profiles from removable disks by itself
(someone could plug one in); set SDRBOX_PROFILE_FROM_DISK=1 in
/etc/default/sdrbox to allow it.
"""

from __future__ import annotations

import contextlib
import fnmatch
import hashlib
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import yaml

from . import __version__, backup, storage

FORMAT = 1
PROFILE_MEMBER = "profile.yaml"
SECRET_NAMES = ("token", "*token*", "*.key", "*.pem", "*secret*", "*password*", "*.psk")
STATE = Path("/var/lib/sdrbox")
PENDING = STATE / "pending-profile.tar.gz"
APPLIED = STATE / "profile.applied"
PACKAGES_PENDING = STATE / "profile-packages.pending"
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


def _run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, check=False, **kw)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]}: not installed")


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
        if item.name == "messages" and not with_data:
            continue
        if item.name == "openwebrx" and not with_secrets:
            continue  # users.json holds password hashes
        out.append(item)
    user = login_user()
    if user:
        out.append(backup.Item("ssh-keys", user[1] / ".ssh" / "authorized_keys", "file"))
    return out


def secret_filter(with_secrets: bool):
    def keep(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
        if with_secrets:
            return info
        base = info.name.rsplit("/", 1)[-1]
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
        isinstance(p, str) and PKG_RE.fullmatch(p) for p in pkgs
    ):
        errors.append("packages: must be a list of Debian package names")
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
    if dest.is_symlink() or dest.parent.resolve() != dest.parent.absolute():
        raise ProfileError(f"refusing a link in the profile destination {dest}")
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


def read_archive(archive: Path) -> tuple[dict, dict]:
    """(profile, manifest) of a profile archive."""
    import json

    try:
        with tarfile.open(archive, "r:gz") as tar:
            try:
                prof = load_yaml(tar.extractfile(PROFILE_MEMBER).read().decode())  # type: ignore[union-attr]
            except (KeyError, AttributeError):
                raise ProfileError(
                    f"{archive}: not an sdrbox profile (no {PROFILE_MEMBER})"
                ) from None
            manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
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
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def mark_applied(archive: Path, root: Path = Path("/")) -> None:
    marker = _under(root, APPLIED)
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{sha256(archive)} {archive.name}\n")
    except OSError:
        pass  # not root: nothing to remember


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


def merge_keys(target: Path, before: str) -> None:
    """authorized_keys: keep the keys that were there (e.g. from the stick's
    sdrbox-credentials.txt) and add the profile's."""
    lines = [ln for ln in before.splitlines() if ln.strip()]
    for ln in _read(target).splitlines():
        if ln.strip() and ln not in lines:
            lines.append(ln)
    target.write_text("\n".join(lines) + "\n")
    home = target.parent.parent
    try:
        st = home.stat()
        for p in (target.parent, target):
            os.chown(p, st.st_uid, st.st_gid)
        os.chmod(target.parent, 0o700)
        os.chmod(target, 0o600)
    except OSError:
        pass


def apply(
    archive: Path,
    root: Path = Path("/"),
    packages: bool = True,
    keep_hostname: bool = False,
    run: Run = _run,
) -> list[str]:
    """Set the system under root up from the profile. Returns what was done."""
    prof, manifest = read_archive(archive)
    live_root = root == Path("/")
    done: list[str] = []
    keys = next((Path(i["path"]) for i in manifest["items"] if i["name"] == "ssh-keys"), None)
    keys_before = _read(_under(root, keys)) if keys else ""
    written = backup.restore(archive, root)
    if keys and _under(root, keys).exists():
        merge_keys(_under(root, keys), keys_before)
    done.append(f"{len(written)} file(s) written")
    done += apply_system(prof.get("system") or {}, root, live_root, run, keep_hostname)
    etc_copy = _under(root, ETC_COPY)
    etc_copy.parent.mkdir(parents=True, exist_ok=True)
    keep = {k: prof[k] for k in ("format", "name", "system", "packages") if k in prof}
    etc_copy.write_text(yaml.safe_dump(keep, sort_keys=False))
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
        pend.parent.mkdir(parents=True, exist_ok=True)
        pend.write_text("\n".join(missing) + "\n")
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


def install_packages(run: Run = _run, pending: Path = PACKAGES_PENDING) -> tuple[bool, str]:
    pkgs = [p for p in _read(pending).split() if PKG_RE.match(p)]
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
            pending.write_text("\n".join(failed) + "\n")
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
    if PENDING.is_file():
        found.append((PENDING, "pending (/var/lib/sdrbox)"))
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
        if pi.is_file():
            found.append((pi, "boot partition"))
    return found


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
    if already_applied(path):
        out.write(f"profile from {where} already applied\n")
        return 0
    try:
        if path == PENDING:
            done = apply(path, run=run)
        else:
            # Freeze the removable input while validating and restoring it.
            with tempfile.TemporaryDirectory() as folder:
                staged = Path(folder) / storage.BOOT_PROFILE
                _publish(path, staged, private=True)
                _, manifest = read_archive(staged)
                allowed = {
                    (i.name, str(i.path), i.kind)
                    for i in items(Path("/etc/sdrbox/stations.yaml"), True, True)
                }
                for entry in manifest["items"]:
                    if (entry["name"], entry["path"], entry["kind"]) not in allowed:
                        raise ProfileError("custom profile destinations require manual review")
                done = apply(staged, run=run)
    except (ProfileError, backup.RestoreError, OSError) as exc:
        out.write(f"error: profile from {where}: {exc}\n")
        return 1
    out.write(f"applied profile from {where}: {'; '.join(done)}\n")
    if path == PENDING:
        PENDING.replace(STATE / "profile-applied.tar.gz")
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
    except (ProfileError, OSError) as exc:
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
        prof, manifest = read_archive(Path(args.file))
    except ProfileError as exc:
        out.write(f"error: {exc}\n")
        return 2
    describe(prof, manifest, out)
    return 0


def cmd_apply(args, out) -> int:
    path, root = Path(args.file), Path(args.root)
    try:
        prof, manifest = read_archive(path)
        steps = backup.plan_restore(path, root)
    except (ProfileError, backup.RestoreError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    if args.dry_run:
        describe(prof, manifest, out)
        for _, target in steps:
            out.write(f"would write {target}\n")
        return 0
    try:
        done = apply(path, root, packages=not args.no_packages, keep_hostname=args.keep_hostname)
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
        state = "applied" if already_applied(path) else "not applied yet"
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

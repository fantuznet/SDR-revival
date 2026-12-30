"""Managed TLS certificate lifecycle for the packaged dashboard.

The package uses a self-signed leaf certificate: it encrypts LAN traffic but
is not a public identity. Generation is a bounded, root-owned preparation
step; the unprivileged service process only reads the resulting key.
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import stat
import subprocess
import time
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

MAX_PEM_BYTES = 1024 * 1024
MAX_OPENSSL_OUTPUT = 64 * 1024
MAX_INTERFACE_OUTPUT = 256 * 1024
MAX_INTERFACE_SANS = 64
MAX_EXTRA_SANS = 64
OPENSSL_TIMEOUT = 30
LOCK_TIMEOUT = 10.0
PLAUSIBLE_CLOCK = 1_704_067_200  # 2024-01-01 UTC
MANAGED_NAME = ".sdrbox-managed-certificate.json"
MANAGED_VERSION = 1
KEY_MODE = 0o640
CERT_MODE = 0o644
DIR_MODE = 0o750


class CertificateError(RuntimeError):
    pass


class MarkerDamaged(CertificateError):
    """What says that sdrbox made the pair cannot be read, as after a power cut."""


@dataclass(frozen=True)
class PairInfo:
    key_public: bytes | None
    cert_public: bytes | None
    certificate: dict | None
    problems: tuple[str, ...]

    @property
    def key_fingerprint(self) -> str | None:
        return hashlib.sha256(self.key_public).hexdigest() if self.key_public else None


def _interface_ips() -> tuple[ipaddress.IPv4Address | ipaddress.IPv6Address, ...]:
    """Enumerate local addresses without DNS, with strict time/output bounds."""
    binary = next(
        (
            path
            for path in ("/usr/sbin/ip", "/usr/bin/ip", "/sbin/ip", "/bin/ip")
            if os.access(path, os.X_OK)
        ),
        None,
    )
    if binary is None:
        return ()
    from .processio import bounded_communicate

    try:
        proc = subprocess.Popen(
            [binary, "-j", "address", "show"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "LC_ALL": "C"},
        )
        result = bounded_communicate(
            proc,
            2,
            stdout_limit=MAX_INTERFACE_OUTPUT,
            stderr_limit=MAX_OPENSSL_OUTPUT,
        )
        if result.returncode or result.error:
            return ()
        decoded = json.loads(result.stdout)
    except (OSError, ValueError, TypeError):
        return ()
    found = set()
    for interface in decoded if isinstance(decoded, list) else ():
        for item in interface.get("addr_info", ()) if isinstance(interface, dict) else ():
            if not isinstance(item, dict) or not item.get("local"):
                continue
            with contextlib.suppress(ValueError):
                address = ipaddress.ip_address(str(item["local"]).split("%", 1)[0])
                if not (address.is_unspecified or address.is_multicast):
                    found.add(address)
    return tuple(sorted(found, key=lambda value: (value.version, int(value))))[:MAX_INTERFACE_SANS]


def _safe_dns(value: str) -> str | None:
    value = value.strip().lower().rstrip(".")
    if not value or len(value) > 253:
        return None
    labels = value.split(".")
    if any(
        not label or len(label) > 63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label)
        for label in labels
    ):
        return None
    return value


def certificate_names(
    extra_dns: tuple[str, ...] = (), extra_ips: tuple[str, ...] = ()
) -> tuple[str, tuple[str, ...], tuple[str, ...]]:
    """Return deterministic SANs without making startup depend on DNS/NSS."""
    if len(extra_dns) + len(extra_ips) > MAX_EXTRA_SANS:
        raise CertificateError(f"at most {MAX_EXTRA_SANS} additional SANs may be requested")
    hostname = _safe_dns(socket.gethostname()) or "sdrbox"
    dns = {"localhost", hostname}
    if "." not in hostname:
        dns.add(hostname + ".local")
    # Do not resolve the names here: mDNS/NSS can block a root ExecStartPre.
    # Stable names are preferable for trust and survive DHCP address changes.
    ips = {ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1")}
    ips.update(_interface_ips())
    for raw in extra_dns:
        if (name := _safe_dns(str(raw))) is None:
            raise CertificateError(f"invalid DNS SAN {raw!r}")
        dns.add(name)
    for raw in extra_ips:
        try:
            address = ipaddress.ip_address(str(raw).split("%", 1)[0])
        except ValueError as exc:
            raise CertificateError(f"invalid IP SAN {raw!r}") from exc
        if address.is_unspecified or address.is_multicast:
            raise CertificateError(f"unsafe IP SAN {raw!r}")
        ips.add(address)
    return hostname, tuple(sorted(dns)), tuple(sorted(map(str, ips)))


def _openssl_binary() -> str:
    binary = next(
        (path for path in ("/usr/bin/openssl", "/bin/openssl") if os.access(path, os.X_OK)),
        shutil.which("openssl", path="/usr/local/bin:/usr/bin:/bin"),
    )
    if not binary:
        raise CertificateError("openssl is required (install the openssl package)")
    return str(Path(binary).resolve())


def _openssl(*args: str, pass_fds: tuple[int, ...] = ()) -> bytes:
    from .processio import bounded_communicate

    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "LC_ALL": "C"}
    try:
        proc = subprocess.Popen(
            [_openssl_binary(), *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            pass_fds=pass_fds,
        )
        result = bounded_communicate(
            proc,
            OPENSSL_TIMEOUT,
            stdout_limit=MAX_OPENSSL_OUTPUT,
            stderr_limit=MAX_OPENSSL_OUTPUT,
        )
    except OSError as exc:
        raise CertificateError(f"openssl failed: {exc}") from exc
    if result.error:
        raise CertificateError(f"openssl failed: {result.error}")
    if result.returncode:
        detail = result.stderr.strip().splitlines()
        raise CertificateError(detail[-1] if detail else "openssl returned an error")
    return result.stdout.encode()


def _fd_path(fd: int) -> str:
    path = f"/proc/self/fd/{fd}"
    if not Path("/proc/self/fd").is_dir():
        raise CertificateError("secure certificate generation needs /proc/self/fd")
    return path


def _entry_stat(parent_fd: int, name: str):
    return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)


def _open_regular(parent_fd: int, name: str, maximum: int = MAX_PEM_BYTES) -> int | None:
    try:
        before = _entry_stat(parent_fd, name)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(before.st_mode):
        raise CertificateError(f"refusing non-regular TLS path {name!r}")
    if before.st_size > maximum:
        raise CertificateError(f"TLS file {name!r} is larger than {maximum} bytes")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(name, flags, dir_fd=parent_fd)
    except OSError as exc:
        raise CertificateError(f"cannot safely open TLS path {name!r}: {exc}") from exc
    opened = os.fstat(fd)
    if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
        before.st_dev,
        before.st_ino,
    ):
        os.close(fd)
        raise CertificateError(f"TLS path {name!r} changed while opening")
    return fd


def _read_fd(fd: int, maximum: int = MAX_PEM_BYTES) -> bytes:
    os.lseek(fd, 0, os.SEEK_SET)
    data = bytearray()
    while len(data) <= maximum:
        chunk = os.read(fd, min(64 * 1024, maximum + 1 - len(data)))
        if not chunk:
            return bytes(data)
        data.extend(chunk)
    raise CertificateError(f"TLS file is larger than {maximum} bytes")


def _temp_fd(parent_fd: int, label: str) -> tuple[int, str]:
    for _ in range(100):
        name = f".{label}.{secrets.token_hex(12)}.tmp"
        try:
            fd = os.open(
                name,
                os.O_RDWR
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0),
                0o600,
                dir_fd=parent_fd,
            )
            return fd, name
        except FileExistsError:
            continue
    raise CertificateError("cannot allocate a private TLS staging file")


def _root_group(group: str) -> int | None:
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return None
    try:
        import grp

        return grp.getgrnam(group).gr_gid
    except (ImportError, KeyError) as exc:
        raise CertificateError(f"TLS key group {group!r} does not exist") from exc


def _safe_root_directory(info: os.stat_result) -> bool:
    """Accept root-private directories and root-owned sticky boundaries.

    `/tmp` is writable but its sticky bit prevents other users from replacing
    root's entries. Descendants are still traversed with openat/no-follow and
    must independently be root-owned, so an attacker-created child is refused.
    """
    writable = bool(info.st_mode & 0o022)
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and (not writable or bool(info.st_mode & stat.S_ISVTX))
    )


@contextmanager
def _open_directory(path: Path, group: str):
    if os.name == "nt" or os.open not in os.supports_dir_fd:
        raise CertificateError(
            "managed certificate generation requires POSIX openat support; "
            "Windows can serve an operator-provided --ssl-certfile/--ssl-keyfile pair"
        )
    absolute = Path(os.path.abspath(path))
    gid = _root_group(group)
    root = hasattr(os, "geteuid") and os.geteuid() == 0
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    if root:
        current = Path(absolute.anchor)
        fd = os.open(absolute.anchor or "/", flags)
        try:
            for part in absolute.parts[1:]:
                current /= part
                try:
                    child = os.open(part, flags, dir_fd=fd)
                except FileNotFoundError:
                    os.mkdir(part, 0o755, dir_fd=fd)
                    child = os.open(part, flags, dir_fd=fd)
                info = os.fstat(child)
                if not _safe_root_directory(info):
                    os.close(child)
                    raise CertificateError(f"unsafe TLS directory component {current}")
                os.close(fd)
                fd = child
        except BaseException:
            os.close(fd)
            raise
    else:
        absolute.mkdir(parents=True, exist_ok=True)
        fd = os.open(absolute, flags)
    try:
        if root:
            assert gid is not None
            # A sticky directory is safe to traverse as a boundary, but the
            # certificate's own parent must be private. In particular, never
            # repurpose/chmod `/tmp` itself as the managed TLS directory.
            final = os.fstat(fd)
            if final.st_mode & 0o022:
                raise CertificateError(f"unsafe TLS destination directory {absolute}")
            os.fchmod(fd, DIR_MODE)
            os.fchown(fd, 0, gid)
        yield fd, gid
    finally:
        os.close(fd)


def _pair_info(cert_fd: int | None, key_fd: int | None) -> PairInfo:
    problems: list[str] = []
    key_public = cert_public = None
    certificate = None
    if key_fd is None:
        problems.append("private key is missing")
    else:
        try:
            key_public = _openssl("pkey", "-in", _fd_path(key_fd), "-pubout", pass_fds=(key_fd,))
        except CertificateError as exc:
            problems.append(f"private key is invalid: {exc}")
    if cert_fd is None:
        problems.append("certificate is missing")
    else:
        try:
            cert_public = _openssl(
                "x509", "-in", _fd_path(cert_fd), "-pubkey", "-noout", pass_fds=(cert_fd,)
            )
            certificate = ssl._ssl._test_decode_cert(_fd_path(cert_fd))  # type: ignore[attr-defined]
        except (CertificateError, OSError, ValueError, ssl.SSLError) as exc:
            problems.append(f"certificate is invalid: {exc}")
    if key_public is not None and cert_public is not None and key_public != cert_public:
        problems.append("certificate and private key do not match")
    return PairInfo(key_public, cert_public, certificate, tuple(problems))


def _sans(certificate: dict | None) -> tuple[set[str], set[str]]:
    dns: set[str] = set()
    ips: set[str] = set()
    for kind, value in (certificate or {}).get("subjectAltName", ()):
        if kind == "DNS":
            dns.add(str(value).lower().rstrip("."))
        elif kind == "IP Address":
            with contextlib.suppress(ValueError):
                ips.add(str(ipaddress.ip_address(value)))
    return dns, ips


def _managed(fd: int | None) -> dict | None:
    if fd is None:
        return None
    info = os.fstat(fd)
    if info.st_mode & 0o022:
        raise CertificateError("managed TLS marker is writable by its group or others")
    if hasattr(os, "geteuid") and os.geteuid() == 0 and info.st_uid != 0:
        raise CertificateError("managed TLS marker is not owned by root")
    try:
        value = json.loads(_read_fd(fd, 64 * 1024))
    except (UnicodeDecodeError, ValueError, CertificateError) as exc:
        raise MarkerDamaged(f"managed TLS marker is corrupt: {exc}") from exc
    if (
        not isinstance(value, dict)
        or value.get("managed_by") != "sdrbox"
        or value.get("version") != MANAGED_VERSION
        or not re.fullmatch(r"[0-9a-f]{64}", str(value.get("key_spki_sha256", "")))
        or not isinstance(value.get("dns"), list)
        or not isinstance(value.get("ips"), list)
    ):
        raise CertificateError("TLS marker is not owned by sdrbox")
    return value


def _marker_names(marker: dict | None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Read only strictly valid SAN values from a trusted managed marker."""
    if marker is None:
        return (), ()
    dns = tuple(str(item) for item in marker["dns"])
    ips = tuple(str(item) for item in marker["ips"])
    if any(_safe_dns(item) != item for item in dns):
        raise CertificateError("managed TLS marker contains an invalid DNS name")
    try:
        normalized_ips = tuple(str(ipaddress.ip_address(item)) for item in ips)
    except ValueError as exc:
        raise CertificateError("managed TLS marker contains an invalid IP address") from exc
    if normalized_ips != ips:
        raise CertificateError("managed TLS marker contains a non-canonical IP address")
    return dns, ips


def _valid_for_use(
    info: PairInfo,
    dns: tuple[str, ...],
    ips: tuple[str, ...],
    now: float,
    renew_before_days: int,
) -> tuple[bool, list[str]]:
    problems = list(info.problems)
    if info.certificate:
        actual_dns, actual_ips = _sans(info.certificate)
        missing = [f"DNS:{x}" for x in dns if x not in actual_dns]
        missing += [f"IP:{x}" for x in ips if str(ipaddress.ip_address(x)) not in actual_ips]
        if missing:
            problems.append("certificate SANs are missing " + ", ".join(missing))
        try:
            starts = ssl.cert_time_to_seconds(info.certificate["notBefore"])
            expires = ssl.cert_time_to_seconds(info.certificate["notAfter"])
            if starts > now + 300:
                problems.append("certificate is not valid yet")
            if expires <= now + renew_before_days * 86400:
                problems.append(f"certificate expires within {renew_before_days} days")
        except (KeyError, ValueError, TypeError):
            problems.append("certificate validity dates are unreadable")
    return not problems, problems


def _copy_fd(source: int, destination: int) -> None:
    os.lseek(source, 0, os.SEEK_SET)
    os.ftruncate(destination, 0)
    os.lseek(destination, 0, os.SEEK_SET)
    while chunk := os.read(source, 64 * 1024):
        _write_all(destination, chunk)
    os.fsync(destination)


def _write_all(fd: int, value: bytes) -> None:
    view = memoryview(value)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise CertificateError("short write while staging TLS material")
        view = view[written:]


def _snapshot(parent_fd: int, names: tuple[str, ...]) -> dict[str, tuple[int, int] | None]:
    result = {}
    for name in names:
        try:
            value = _entry_stat(parent_fd, name)
            result[name] = (value.st_dev, value.st_ino)
        except FileNotFoundError:
            result[name] = None
    return result


def _unchanged(parent_fd: int, expected: dict[str, tuple[int, int] | None]) -> bool:
    return _snapshot(parent_fd, tuple(expected)) == expected


def _visible_directory_matches(path: Path, opened) -> bool:
    """Detect a rename/symlink swap of the pathname around an anchored dirfd."""
    try:
        visible = os.stat(path, follow_symlinks=False)
    except OSError:
        return False
    return stat.S_ISDIR(visible.st_mode) and (visible.st_dev, visible.st_ino) == (
        opened.st_dev,
        opened.st_ino,
    )


def ensure_certificate(
    cert_file: Path,
    key_file: Path,
    *,
    group: str = "sdrbox-tls",
    if_missing: bool = False,
    force: bool = False,
    days: int = 397,
    renew_before_days: int = 30,
    dns_sans: tuple[str, ...] = (),
    ip_sans: tuple[str, ...] = (),
    quiet: bool = False,
    out=None,
    now: float | None = None,
) -> bool:
    """Ensure a valid pair. Return True when new certificate material was published."""
    import sys

    out = out or sys.stdout
    now = time.time() if now is None else now
    if now < PLAUSIBLE_CLOCK:
        raise CertificateError(
            "system clock is implausible; synchronize time first "
            "(`timedatectl set-ntp true`) so the certificate validity is correct"
        )
    if not 1 <= days <= 3650 or not 0 <= renew_before_days < days:
        raise CertificateError("certificate days must be 1..3650 and renew-before less than days")
    cert_file = Path(os.path.abspath(cert_file))
    key_file = Path(os.path.abspath(key_file))
    if cert_file.parent != key_file.parent or cert_file.name == key_file.name:
        raise CertificateError("certificate and key must be distinct files in the same directory")

    marker_name = MANAGED_NAME
    names = (cert_file.name, key_file.name, marker_name)
    with _open_directory(cert_file.parent, group) as (parent_fd, gid), ExitStack() as stack:
        parent_info = os.fstat(parent_fd)
        # Serialize validation and the two pathname replacements.
        lock_fd = os.open(
            ".sdrbox-certificate.lock",
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
            0o600,
            dir_fd=parent_fd,
        )
        stack.callback(os.close, lock_fd)
        if not stat.S_ISREG(os.fstat(lock_fd).st_mode):
            raise CertificateError("refusing non-regular TLS generation lock")
        os.fchmod(lock_fd, 0o600)
        if gid is not None:
            os.fchown(lock_fd, 0, 0)
        import fcntl

        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise CertificateError(
                        "timed out waiting for another certificate operation"
                    ) from None
                time.sleep(0.05)
        before = _snapshot(parent_fd, names)
        cert_fd = _open_regular(parent_fd, cert_file.name)
        key_fd = _open_regular(parent_fd, key_file.name)
        marker_fd = _open_regular(parent_fd, marker_name, 64 * 1024)
        for fd in (cert_fd, key_fd, marker_fd):
            if fd is not None:
                stack.callback(os.close, fd)
        try:
            marker = _managed(marker_fd)
        except MarkerDamaged as exc:
            # The pair itself may be sound. The dashboard starts with it then, and it is
            # not replaced, as one that somebody else made.
            if not force and not if_missing:
                raise
            if not force:
                out.write(f"note: {exc}. `sudo sdrbox certificate --force` makes a new pair\n")
            marker = None
        except CertificateError:
            if not force:
                raise
            marker = None
        info = _pair_info(cert_fd, key_fd)
        managed = marker is not None
        expected_dns, expected_ips = _marker_names(marker)
        valid, problems = _valid_for_use(info, expected_dns, expected_ips, now, renew_before_days)
        marker_matches = managed and marker.get("key_spki_sha256") == info.key_fingerprint

        if valid and if_missing and (not managed or marker_matches):
            # Never silently change the permissions/ownership of an operator
            # pair. Managed files are normalized on every packaged start.
            if managed:
                assert key_fd is not None and cert_fd is not None
                os.fchmod(key_fd, KEY_MODE)
                os.fchmod(cert_fd, CERT_MODE)
                if gid is not None:
                    os.fchown(key_fd, 0, gid)
                    os.fchown(cert_fd, 0, gid)
            if not quiet:
                owner = "managed" if managed else "operator-provided"
                out.write(f"Kept valid {owner} TLS certificate {cert_file}\n")
            return False

        any_existing = cert_fd is not None or key_fd is not None or marker_fd is not None
        if any_existing and not managed and not force:
            detail = "; ".join(problems) or "pair is not marked as sdrbox-managed"
            raise CertificateError(
                f"refusing to replace operator TLS material: {detail}; use --force explicitly"
            )
        if managed and not valid and not quiet:
            out.write("Repairing managed TLS certificate: " + "; ".join(problems) + "\n")

        primary, dns, ips = certificate_names(
            tuple({*expected_dns, *dns_sans}),
            tuple({*expected_ips, *ip_sans}),
        )
        key_tmp_fd, key_tmp = _temp_fd(parent_fd, "server-key")
        cert_tmp_fd, cert_tmp = _temp_fd(parent_fd, "server-cert")
        marker_tmp_fd, marker_tmp = _temp_fd(parent_fd, "managed-certificate")
        for fd in (key_tmp_fd, cert_tmp_fd, marker_tmp_fd):
            stack.callback(os.close, fd)
        temporary = {key_tmp, cert_tmp, marker_tmp}
        for name in temporary:
            stack.callback(lambda item=name: _unlink(parent_fd, item))

        reuse_key = managed and not force and key_fd is not None and info.key_public is not None
        if reuse_key and marker_matches:
            _copy_fd(key_fd, key_tmp_fd)
            _openssl(
                "req",
                "-new",
                "-x509",
                "-sha256",
                "-days",
                str(days),
                "-key",
                _fd_path(key_tmp_fd),
                "-out",
                _fd_path(cert_tmp_fd),
                "-subj",
                f"/CN={primary}",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "keyUsage=critical,digitalSignature,keyEncipherment",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-addext",
                "subjectAltName="
                + ",".join([*(f"DNS:{x}" for x in dns), *(f"IP:{x}" for x in ips)]),
                pass_fds=(key_tmp_fd, cert_tmp_fd),
            )
        else:
            _openssl(
                "req",
                "-new",
                "-x509",
                "-newkey",
                "rsa:3072",
                "-nodes",
                "-sha256",
                "-days",
                str(days),
                "-keyout",
                _fd_path(key_tmp_fd),
                "-out",
                _fd_path(cert_tmp_fd),
                "-subj",
                f"/CN={primary}",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "keyUsage=critical,digitalSignature,keyEncipherment",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-addext",
                "subjectAltName="
                + ",".join([*(f"DNS:{x}" for x in dns), *(f"IP:{x}" for x in ips)]),
                pass_fds=(key_tmp_fd, cert_tmp_fd),
            )

        staged = _pair_info(cert_tmp_fd, key_tmp_fd)
        staged_valid, staged_problems = _valid_for_use(staged, dns, ips, now, 0)
        if not staged_valid or not staged.key_fingerprint:
            raise CertificateError(
                "generated TLS pair failed validation: " + "; ".join(staged_problems)
            )
        metadata = (
            json.dumps(
                {
                    "managed_by": "sdrbox",
                    "version": MANAGED_VERSION,
                    "key_spki_sha256": staged.key_fingerprint,
                    "dns": list(dns),
                    "ips": list(ips),
                },
                sort_keys=True,
            ).encode()
            + b"\n"
        )
        os.ftruncate(marker_tmp_fd, 0)
        os.lseek(marker_tmp_fd, 0, os.SEEK_SET)
        _write_all(marker_tmp_fd, metadata)
        for fd, mode, owner_gid in (
            (key_tmp_fd, KEY_MODE, gid),
            (cert_tmp_fd, CERT_MODE, gid),
            (marker_tmp_fd, 0o600, 0 if gid is not None else None),
        ):
            os.fchmod(fd, mode)
            if gid is not None:
                os.fchown(fd, 0, owner_gid)
            os.fsync(fd)
        os.lseek(marker_tmp_fd, 0, os.SEEK_SET)
        if _managed(marker_tmp_fd) != json.loads(metadata):
            raise CertificateError("managed TLS marker failed staging verification")
        if not _unchanged(parent_fd, before):
            raise CertificateError("TLS paths changed while the replacement was staged")
        if not _visible_directory_matches(cert_file.parent, parent_info):
            raise CertificateError("TLS directory path changed while replacement was staged")

        # A pair spans two files, so replacement cannot be globally atomic.
        # Publish a root-only intent marker before either first-generation
        # file. It is only reached after refusing pre-existing operator
        # material. A crash at any later replace therefore leaves explicit
        # evidence that the partial pair belongs to sdrbox; the next
        # --if-missing run can repair it without guessing or needing --force.
        os.replace(marker_tmp, marker_name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        temporary.discard(marker_tmp)
        os.fsync(parent_fd)
        os.replace(key_tmp, key_file.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        temporary.discard(key_tmp)
        os.replace(cert_tmp, cert_file.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
        temporary.discard(cert_tmp)
        os.fsync(parent_fd)
        if not _visible_directory_matches(cert_file.parent, parent_info):
            raise CertificateError("TLS directory path changed during replacement")

        cert_pem = _read_fd(cert_tmp_fd).decode("ascii")
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert_pem)).hexdigest().upper()
        if not quiet:
            out.write(f"Wrote self-signed TLS certificate {cert_file}\n")
            out.write(
                "SHA256 fingerprint "
                + ":".join(fingerprint[i : i + 2] for i in range(0, 64, 2))
                + "\n"
            )
            out.write(
                "It encrypts traffic but is not publicly trusted; securely copy/pin the "
                "certificate on remote clients. Restart sdrbox after manual renewal.\n"
            )
        return True


def _unlink(parent_fd: int, name: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=parent_fd)


def validate_server_pair(cert_file: str | Path, key_file: str | Path) -> None:
    """Validate a current, matching server pair and a TLS >=1.2 context."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(str(cert_file), str(key_file))
        certificate = ssl._ssl._test_decode_cert(str(cert_file))  # type: ignore[attr-defined]
        now = time.time()
        if ssl.cert_time_to_seconds(certificate["notBefore"]) > now + 300:
            raise CertificateError("TLS certificate is not valid yet")
        if ssl.cert_time_to_seconds(certificate["notAfter"]) <= now:
            raise CertificateError("TLS certificate has expired")
    except CertificateError:
        raise
    except (KeyError, OSError, TypeError, ValueError, ssl.SSLError) as exc:
        raise CertificateError(f"cannot load TLS certificate/key pair: {exc}") from exc

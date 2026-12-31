"""Command line: sdrbox devices | check | status."""

from __future__ import annotations

import argparse
import contextlib
import ipaddress
import os
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

import yaml

from . import __version__, boxconf, extensions, oscompat
from . import config as cfg
from .inventory import DEMO_DEVICES, Backend, Device, SimulatedBackend, discover_radios
from .paths import native, prepare
from .units import format_hz


def make_backend(simulate: str | None, remotes=()) -> Backend:
    """Real radios (plus those of the edge nodes in `remotes`), or simulated ones."""
    if simulate is None:
        from .inventory import SoapyBackend

        try:
            return SoapyBackend([r for r in remotes if r.radios])
        except ImportError:
            sys.exit(
                "SoapySDR Python bindings not found (apt install python3-soapysdr), "
                "or run with --simulate"
            )
    if simulate == "demo":
        return SimulatedBackend(DEMO_DEVICES)
    return SimulatedBackend(yaml.safe_load(Path(simulate).read_text()) or [])


def _table(rows: list[list[str]], out) -> None:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for row in rows:
        out.write("  ".join(c.ljust(w) for c, w in zip(row, widths, strict=True)).rstrip() + "\n")


def discover(args, conf: cfg.Config | None = None) -> list[Device]:
    """Find local radios and explicitly configured nodes without scanning the LAN."""
    from .remotes import of as remotes_of

    if args.simulate is not None:
        return make_backend(args.simulate).enumerate()
    if conf is None:
        try:
            conf = cfg.load(args.config)
        except cfg.ConfigError:  # sdrbox devices works before initial setup
            return make_backend(None).enumerate()
    return discover_radios(make_backend(None, remotes_of(conf)), conf)


def cmd_devices(args, out) -> int:
    found = discover(args)
    if not found:
        from . import windrivers

        if windrivers.WINDOWS:
            out.write(
                (windrivers.missing_note() or "No SDRs found. Is the radio plugged in?") + "\n"
            )
        else:
            out.write("No SDRs found. Check `lsusb` and ./scripts/02-check-devices.sh\n")
        return 1
    identifiers = any(d.get("device_id") and not d.get("serial") for d in found)
    rows = [["DRIVER", "SERIAL", "NODE", "LABEL"]]
    if identifiers:
        rows[0].append("DEVICE_ID")
    for d in found:
        row = [d.driver, d.get("serial") or "-", d.get("node") or "local", d.label]
        if identifiers:
            row.append(d.get("device_id") or "-")
        rows.append(row)
    _table(rows, out)
    return 0


def cmd_check(args, out) -> int:
    from . import names, regions, store, tdoa, tdoa_node

    try:
        conf = cfg.load(args.config)
        active = regions.active(conf)
        notes = regions.licence_notes(conf) + names.notes(conf)
        tdoa.parse(conf.sections.get("tdoa"))
        tdoa_node.check(conf)
        store.check_limits(conf)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    extra = f", regions {' '.join(r.code for r in active)}" if active else ""
    out.write(
        f"{args.config}: {len(conf.devices)} devices, {len(conf.stations)} stations{extra}, OK\n"
    )
    for note in notes:
        out.write(f"note: {note}\n")
    return 0


def _describe(station: cfg.Station | None) -> str:
    if station is None:
        return "idle"
    if station.run == "free":
        return f"{station.name}: free for SDR++ / GNU Radio"
    detail = station.decoder or ",".join(station.profiles) or ""
    if station.run == "sdrdsp":
        detail = " ".join(str(station.extra.get(k, "")) for k in ("command", "mode")).strip()
    if station.freq:
        detail = f"{detail} @ {format_hz(station.freq)}".strip()
    return f"{station.name}: {station.run} {detail}".rstrip()


def loopback_bind(host: str) -> bool:
    """Whether a listener is confined to this computer."""
    value = host.strip().lower().strip("[]")
    if value == "localhost":
        return True
    try:
        return ipaddress.ip_address(value).is_loopback
    except ValueError:
        return False


def trusted_hosts(bind: str, extra: list[str] | tuple[str, ...] = ()) -> tuple[str, ...]:
    """Host headers expected for a local or wildcard listener.

    Wildcard binds cannot tell us every DNS alias. The machine name, its
    mDNS spelling and locally resolved addresses cover normal LAN use;
    --trusted-host adds reverse-proxy or site-specific names explicitly.
    """
    found = {"localhost", "127.0.0.1", "::1"}

    def add(value: str | None) -> None:
        value = (value or "").strip().lower().rstrip(".").strip("[]")
        if value and not any(c.isspace() for c in value):
            found.add(value)

    wildcard = bind in ("0.0.0.0", "::", "[::]")
    if not wildcard:
        add(bind)
    # Never make startup depend on DNS/NSS. Literal destination IPs are
    # checked against the ASGI socket by TrustedHosts; site aliases are
    # explicit --trusted-host entries.
    names = {socket.gethostname()}
    for name in names:
        add(name)
        if name and "." not in name:
            add(name + ".local")
    for value in extra:
        add(value)
    return tuple(sorted(found))


def positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return number


def http_url(value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise argparse.ArgumentTypeError("must be an http(s) URL without user information")
    return value


def cmd_status(args, out) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    found = discover(args, conf)
    resolved = cfg.resolve(conf, found)
    rows = [["NAME", "DEVICE", "STATE", "JOB"]]
    for name, r in resolved.items():
        hw = r.device.key if r.device else "-"
        state = "present" if r.device else r.problem or "missing"
        rows.append([name, hw, state, _describe(conf.autostart_station(name))])
    for d in cfg.unconfigured(conf, found):
        rows.append(["(unnamed)", d.key, "present", "not in stations file"])
    _table(rows, out)
    return 0 if all(r.device for r in resolved.values()) else 1


def dashboard_url(args) -> str:
    """Where a browser on this computer finds the dashboard."""
    everywhere = args.host in ("0.0.0.0", "::", "")
    host = "127.0.0.1" if everywhere else args.host
    scheme = "https" if args.ssl_certfile else "http"
    return f"{scheme}://{f'[{host}]' if ':' in host else host}:{args.port}/"


def _answers(url: str, timeout: float = 2.0) -> bytes | None:
    """The first bytes of a page, or None when nothing listens there."""
    import ssl
    import urllib.error
    import urllib.request

    # Asked only whether it is there: no proxy, and its own certificate will do.
    handlers: list = [urllib.request.ProxyHandler({})]
    if url.startswith("https:"):
        handlers.append(urllib.request.HTTPSHandler(context=ssl._create_unverified_context()))
    try:
        with urllib.request.build_opener(*handlers).open(url, timeout=timeout) as page:
            return page.read(4096)
    except urllib.error.HTTPError as exc:
        return exc.read(4096)  # it answers, if only to refuse
    except (OSError, ValueError):
        return None


def _open_when_up(url: str, opener, limit_s: float = 60.0) -> None:
    deadline = time.monotonic() + limit_s
    while time.monotonic() < deadline:
        if _answers(url) is not None:
            opener(url)
            return
        time.sleep(0.25)


def open_dashboard(args, out, opener=None) -> bool:
    """`serve --open`: show the dashboard once it answers. False when one runs
    already on this port: then that one is shown and there is nothing to start."""
    import threading
    import webbrowser

    opener, url = opener or webbrowser.open, dashboard_url(args)
    page = _answers(url)
    if page is not None and b"sdrbox" in page.lower():
        out.write(f"The dashboard runs already: {url}\n")
        opener(url)
        return False
    threading.Thread(target=_open_when_up, args=(url, opener), daemon=True).start()
    return True


def cmd_serve(args, out) -> int:
    from . import editor, firstrun, goodcopy

    if getattr(args, "open", False):
        args.open = False  # once, also when the first setup starts the server over
        if not open_dashboard(args, out):
            return 0

    path, backups = Path(args.config), Path(args.backup_dir)
    if said := editor.StationsFile(path, backups).finish():
        out.write(f"note: {said}\n")
    on_copy = None
    try:
        conf = cfg.load(path)
        why = goodcopy.damage(path, backups)
    except cfg.ConfigError as exc:
        conf, why = None, str(exc)
    if why and path.exists():
        on_copy = goodcopy.GoodCopy(path, backups, why)
        if spare := on_copy.load():
            conf = spare
            out.write(f"error: {path} cannot be used: {on_copy.why}\n")
            out.write(f"The station runs with the last file that worked: {on_copy.copy}\n")
            # The jobs read the position and the licence from it, too.
            os.environ["SDRBOX_STATIONS"] = str(on_copy.copy.absolute())
            # Whoever changed the file may have meant to forbid it.
            args.allow_tx = args.allow_edit = False
            args.tx_off = f"{path} is damaged, the station runs with an older copy of it"
        else:
            on_copy = None
    if conf is None:
        out.write(f"error: {why}\n")
        if path.exists() and (backup := editor.newest_backup(path, backups)):
            out.write(f"The newest backup that loads: {backup}\n")
        return 2
    if not conf.devices and not conf.stations:
        out.write(f"warning: {path} has no radios and no stations\n")
        if backup := editor.newest_backup(path, backups):
            out.write(f"The newest backup that has some: {backup}\n")
    prepare(args.backup_dir, args.data_dir or boxconf.data_dir())
    # The Windows bundle shows the demo with the example file it came with.
    demo = oscompat.WINDOWS and args.simulate == "demo"
    args.first_run = not demo and firstrun.pending(args.config)
    if args.first_run:
        conf = firstrun.blank(conf)
        what = "set up" if oscompat.WINDOWS else "found"  # there nothing has looked yet
        out.write(f"No radios {what} yet: the dashboard has a button that looks for them.\n")
    import ssl

    import uvicorn

    from . import accounts as people
    from .certificates import CertificateError, validate_server_pair
    from .commands import Settings, location_of
    from .manager import Manager
    from .web import create_app

    token = read_token(args.token_file, out)
    tls = bool(args.ssl_certfile or args.ssl_keyfile)
    if bool(args.ssl_certfile) != bool(args.ssl_keyfile):
        out.write("error: --ssl-certfile and --ssl-keyfile must be supplied together.\n")
        return 2
    if tls:
        try:
            validate_server_pair(args.ssl_certfile, args.ssl_keyfile)
        except CertificateError as exc:
            out.write(f"error: {exc}\n")
            return 2
    if token is None and not loopback_bind(args.host) and not args.allow_open_network:
        out.write(
            f"error: refusing an unauthenticated dashboard on {args.host}. "
            "Create a token with `sudo sdrbox token`, bind to 127.0.0.1, or "
            "explicitly accept the risk with --allow-open-network.\n"
        )
        return 2
    if token is None and args.allow_open_network:
        out.write(
            "warning: dashboard authentication is disabled on a network listener; "
            "anyone who can reach it can control the radios.\n"
        )
    if token is not None and not loopback_bind(args.host) and not tls:
        if not args.allow_plaintext_auth:
            out.write(
                f"error: refusing token authentication over plaintext HTTP on {args.host}; "
                "use --ssl-certfile and --ssl-keyfile, bind to 127.0.0.1, or explicitly "
                "accept credential replay risk with --allow-plaintext-auth.\n"
            )
            return 2
        out.write(
            "warning: token authentication is crossing a plaintext network listener; "
            "LAN observers can replay the token or session cookie.\n"
        )
    stations_file = None
    if args.allow_edit and not args.first_run:
        stations_file = editor.StationsFile(path, backups)
        if reason := stations_file.writable():
            out.write(f"warning: station editing is on but not possible: {reason}\n")
        if token is None and not loopback_bind(args.host):
            out.write(
                "warning: --allow-edit without a token: anyone on the network can change "
                "stations. Create one with `sudo sdrbox token`.\n"
            )
    settings = Settings(
        demo=args.demo_jobs or args.simulate == "demo", location=location_of(conf.sections)
    )
    if args.data_dir:
        settings = Settings(
            data_dir=Path(args.data_dir), demo=settings.demo, location=settings.location
        )
    from .remotes import of as remotes_of

    args.token_set = token is not None
    args.accounts = people.of_args(args)
    if args.accounts is not None and args.accounts.active:
        out.write(f"People log in by name (accounts from {args.accounts.path})\n")
        if args.accounts.problem:
            out.write(f"error: {args.accounts.problem}: nobody can, only the token works\n")
    if getattr(args, "allow_tx", False) and token is None:
        out.write(
            "warning: --allow-tx without a token: the TX page stays off. "
            "Create one with `sudo sdrbox token`.\n"
        )
    backend = make_backend(args.simulate, remotes_of(conf) if args.simulate is None else [])
    manager = Manager(conf, backend, settings)
    if on_copy:
        manager.health_checks.append(on_copy.health)
    exts = extensions.build(args, conf, manager)
    app = create_app(
        manager,
        autostart=not args.no_autostart,
        health_interval=args.health_interval,
        health_log=Path(args.health_log) if args.health_log else None,
        openwebrx_url=args.openwebrx_url,
        extensions=exts,
        token=token,
        accounts=args.accounts,
        stations_file=stations_file,
        trusted_hosts=trusted_hosts(args.host, args.trusted_host),
        secure_cookie=args.secure_cookie or tls,
        max_event_clients=args.event_clients,
    )
    if not on_copy and not args.first_run and (conf.devices or conf.stations):
        with contextlib.suppress(OSError, ValueError):
            goodcopy.keep(path, backups, path.read_text())
    oscompat.end_well_on_break()
    # Open dashboards hold /api/events streams; without a time limit they
    # would keep sdrbox (and its jobs) from stopping until systemd kills it.
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="info",
        timeout_graceful_shutdown=2,
        limit_concurrency=args.http_concurrency,
        backlog=args.http_backlog,
        ssl_certfile=args.ssl_certfile,
        ssl_keyfile=args.ssl_keyfile,
        ssl_version=ssl.PROTOCOL_TLS_SERVER,
    )
    if getattr(args, "restart", False):  # the first setup wrote a new stations file
        args.restart = False
        out.write("Starting over with the new stations.\n")
        return cmd_serve(args, out)
    return 0


DEFAULT_TOKEN_FILE = native("/etc/sdrbox/token")
DEFAULT_TLS_CERT_FILE = native("/etc/sdrbox/tls/server.crt")
DEFAULT_TLS_KEY_FILE = native("/etc/sdrbox/tls/server.key")


def _safe_root_directory(info) -> bool:
    """A root-controlled directory, or a root sticky boundary such as /tmp.

    Sticky directories prevent an unprivileged user from replacing another
    owner's entries. Every descendant is still opened without following links
    and must itself be root-owned and non-writable, so accepting `/tmp` here
    does not accept an attacker-owned child.
    """
    import stat

    writable = bool(info.st_mode & 0o022)
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == 0
        and (not writable or bool(info.st_mode & stat.S_ISVTX))
    )


def _private_root_directory(info) -> bool:
    """A root-owned directory in which another user cannot create entries."""

    import stat

    return stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022


def read_token(path: str | None, out) -> str | None:
    """Read one small regular token without following a final symlink."""
    if not path:
        return None
    import stat

    flags = (
        os.O_RDONLY
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    handle = -1
    try:
        before = os.lstat(path)
        if not stat.S_ISREG(before.st_mode):
            raise OSError("not a regular file")
        handle = os.open(path, flags)
        opened = os.fstat(handle)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (
            before.st_dev,
            before.st_ino,
        ):
            raise OSError("token path changed while opening")
        raw = os.read(handle, 4097)
        if len(raw) > 4096:
            raise OSError("larger than 4096 bytes")
        text = raw.decode().strip()
        if not text.isprintable():
            raise OSError("it is damaged, make a new one with `sudo sdrbox token`")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"error: cannot safely read the token file {path}: {exc}")
    finally:
        if handle >= 0:
            os.close(handle)
    if text:
        out.write(f"Dashboard login required (token from {path})\n")
    return text or None


def write_secret(path: str | Path, value: str, out, group: str = "plugdev") -> int:
    """Put `value` in a small private file for the service: as `sdrbox token`
    writes the login token (no links followed, atomic, root:plugdev 0640)."""
    return cmd_token(
        argparse.Namespace(file=str(path), value=value, group=group, if_missing=False, quiet=True),
        out,
    )


def cmd_token(args, out) -> int:
    """Write a new random dashboard token, readable by root and group plugdev.

    `args.value`, when set, is written instead of a random token (write_secret)."""
    import secrets
    import stat
    import tempfile

    path = Path(args.file)
    if not path.name or path.name in (".", ".."):
        out.write(f"error: invalid token path {path}\n")
        return 2

    # On POSIX, keep the parent open and do every lookup/replacement relative
    # to that descriptor. A custom --file under a renamed/symlinked parent can
    # then never redirect root's reads, chmod/chown or atomic replacement.
    anchored = os.name != "nt" and os.open in os.supports_dir_fd
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    parent_fd: int | None = None
    parent_info = None

    def open_root_parent() -> int:
        """Open/create a root-owned parent without following any symlink."""
        absolute = Path(os.path.abspath(path.parent))
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
        handle = os.open(absolute.anchor or "/", flags)
        walked = Path(absolute.anchor)
        try:
            for part in absolute.parts[1:]:
                walked /= part
                try:
                    child = os.open(part, flags, dir_fd=handle)
                except FileNotFoundError:
                    os.mkdir(part, 0o755, dir_fd=handle)
                    child = os.open(part, flags, dir_fd=handle)
                info = os.fstat(child)
                if not _safe_root_directory(info):
                    os.close(child)
                    raise OSError(f"unsafe token directory component {walked}")
                os.close(handle)
                handle = child
            return handle
        except BaseException:
            os.close(handle)
            raise

    try:
        if anchored and is_root:
            parent_fd = open_root_parent()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
        if anchored and parent_fd is None:
            parent_fd = os.open(
                path.parent,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
            )
        if parent_fd is not None:
            parent_info = os.fstat(parent_fd)
            if not stat.S_ISDIR(parent_info.st_mode):
                raise OSError(f"token parent is not a directory: {path.parent}")
            # Sticky directories such as /tmp are safe traversal boundaries,
            # but not safe destinations: another user could pre-create the
            # requested basename and make --if-missing retain a known token.
            if is_root and not _private_root_directory(parent_info):
                raise OSError(
                    f"refusing root token creation in writable/unowned directory {path.parent}"
                )
    except OSError as exc:
        if parent_fd is not None:
            os.close(parent_fd)
        out.write(f"error: cannot safely open token directory {path.parent}: {exc}\n")
        return 2

    def entry_stat(name: str):
        if parent_fd is not None:
            return os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        return (path.parent / name).lstat()

    def entry_open(name: str, flags: int, mode: int = 0o600) -> int:
        if parent_fd is not None:
            return os.open(name, flags, mode, dir_fd=parent_fd)
        return os.open(path.parent / name, flags, mode)

    def existing() -> tuple[int | None, str | None]:
        try:
            before = entry_stat(path.name)
        except FileNotFoundError:
            return None, None
        if not stat.S_ISREG(before.st_mode):
            raise OSError(f"refusing non-regular token path {path}")
        flags = (
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        try:
            handle = entry_open(path.name, flags)
        except OSError as exc:
            raise OSError(f"cannot safely open token path {path}: {exc}") from exc
        try:
            info = os.fstat(handle)
            if not stat.S_ISREG(info.st_mode) or (info.st_dev, info.st_ino) != (
                before.st_dev,
                before.st_ino,
            ):
                raise OSError(f"token path changed while opening {path}")
            raw = os.read(handle, 4097)
            try:
                text = raw.decode().strip() if len(raw) <= 4096 else ""
                if not text.isprintable():
                    text = ""  # a power cut leaves zeros: nobody can log in with those
            except UnicodeDecodeError:
                text = ""
            return handle, text
        except BaseException:
            os.close(handle)
            raise

    def root_ownership() -> tuple[int, int] | None:
        if not hasattr(os, "geteuid") or os.geteuid() != 0:
            return None
        try:
            import grp

            return 0, grp.getgrnam(args.group).gr_gid
        except ImportError:
            return None  # Windows
        except KeyError as exc:
            raise OSError(f"group {args.group!r} does not exist") from exc

    def work() -> int:
        existing_fd: int | None = None
        try:
            existing_fd, old = existing()
            ownership = root_ownership()
        except OSError as exc:
            if existing_fd is not None:
                os.close(existing_fd)
            out.write(f"error: {exc}\n")
            return 2
        if args.if_missing and old:
            try:
                assert existing_fd is not None
                if hasattr(os, "fchmod"):
                    os.fchmod(existing_fd, 0o640)
                if ownership is not None:
                    os.fchown(existing_fd, *ownership)
                current, opened = entry_stat(path.name), os.fstat(existing_fd)
                if not stat.S_ISREG(current.st_mode) or (
                    current.st_dev,
                    current.st_ino,
                ) != (opened.st_dev, opened.st_ino):
                    raise OSError("token path changed while setting permissions")
            except OSError as exc:
                out.write(f"error: cannot set token permissions on {path}: {exc}\n")
                return 2
            finally:
                os.close(existing_fd)
            return 0
        if existing_fd is not None:
            os.close(existing_fd)

        value = getattr(args, "value", None) or secrets.token_urlsafe(24)
        fd = -1
        temporary: str | None = None
        temporary_info = None
        try:
            if parent_fd is None:  # Windows fallback: same-folder atomic replacement.
                fd, temp_path = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
                temporary = Path(temp_path).name
            else:
                for _ in range(100):
                    temporary = f".{path.name}.{secrets.token_hex(8)}"
                    try:
                        fd = entry_open(
                            temporary,
                            os.O_WRONLY
                            | os.O_CREAT
                            | os.O_EXCL
                            | getattr(os, "O_CLOEXEC", 0)
                            | getattr(os, "O_NOFOLLOW", 0),
                        )
                        break
                    except FileExistsError:
                        continue
                else:
                    raise OSError("cannot allocate a private temporary token file")
            with os.fdopen(fd, "w") as fh:
                fd = -1
                fh.write(value + "\n")
                fh.flush()
                os.fsync(fh.fileno())
                if hasattr(os, "fchmod"):
                    os.fchmod(fh.fileno(), 0o640)
                if ownership is not None:
                    os.fchown(fh.fileno(), *ownership)
                temporary_info = os.fstat(fh.fileno())

            check_fd, _ = existing()
            if check_fd is not None:
                os.close(check_fd)
            current_temp = entry_stat(temporary)
            if (
                temporary_info is None
                or not stat.S_ISREG(current_temp.st_mode)
                or (
                    current_temp.st_dev,
                    current_temp.st_ino,
                )
                != (temporary_info.st_dev, temporary_info.st_ino)
            ):
                raise OSError("temporary token file changed before replacement")
            if parent_fd is not None:
                current_parent = os.stat(path.parent, follow_symlinks=False)
                if parent_info is None or (
                    current_parent.st_dev,
                    current_parent.st_ino,
                ) != (parent_info.st_dev, parent_info.st_ino):
                    raise OSError("token parent changed before replacement")
                os.replace(
                    temporary,
                    path.name,
                    src_dir_fd=parent_fd,
                    dst_dir_fd=parent_fd,
                )
                visible_parent = os.stat(path.parent, follow_symlinks=False)
                if (
                    visible_parent.st_dev,
                    visible_parent.st_ino,
                ) != (parent_info.st_dev, parent_info.st_ino):
                    raise OSError("token parent changed during replacement")
            else:
                os.replace(path.parent / temporary, path)
            temporary = None
            if parent_fd is not None:
                os.fsync(parent_fd)
            else:
                with contextlib.suppress(OSError, AttributeError):
                    directory = os.open(path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
        except OSError as exc:
            out.write(f"error: cannot write token atomically at {path}: {exc}\n")
            return 2
        finally:
            if fd >= 0:
                os.close(fd)
            if temporary:
                with contextlib.suppress(OSError):
                    if parent_fd is not None:
                        os.unlink(temporary, dir_fd=parent_fd)
                    else:
                        os.unlink(path.parent / temporary)

        if not args.quiet:
            out.write(f"{value}\n")
            out.write(
                f"Wrote {path}. Restart the dashboard to use it: sudo systemctl restart sdrbox\n"
                "Log in with this token in the browser; scripts send it as "
                "'Authorization: Bearer <token>'.\n"
            )
        return 0

    try:
        return work()
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


def cmd_certificate(args, out) -> int:
    """Create, validate or renew the packaged dashboard's TLS pair."""
    from .certificates import CertificateError, ensure_certificate

    try:
        ensure_certificate(
            Path(args.cert_file),
            Path(args.key_file),
            group=args.group,
            if_missing=args.if_missing,
            force=args.force,
            days=args.days,
            renew_before_days=args.renew_before_days,
            dns_sans=tuple(args.dns_san),
            ip_sans=tuple(args.ip_san),
            quiet=args.quiet,
            out=out,
        )
    except (CertificateError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 2
    return 0


def build_parser(modules: list[str] | None = None) -> argparse.ArgumentParser:
    """The whole command line, or only the commands of these feature modules."""
    p = argparse.ArgumentParser(prog="sdrbox", description="Run several SDRs from one place")
    p.add_argument("--version", action="version", version=f"sdrbox {__version__}")
    p.add_argument("--config", default=str(cfg.DEFAULT_PATH), help="stations file")
    p.add_argument(
        "--simulate",
        metavar="FILE|demo",
        help="use fake devices: 'demo' or a YAML list of device dicts",
    )
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="list SDRs on the USB bus").set_defaults(func=cmd_devices)
    sub.add_parser("check", help="validate the stations file").set_defaults(func=cmd_check)
    sub.add_parser("status", help="configured devices, presence and jobs").set_defaults(
        func=cmd_status
    )
    serve = sub.add_parser("serve", help="run jobs and the dashboard")
    serve.add_argument(
        "--host",
        default="127.0.0.1",
        help="listen address (default 127.0.0.1; network binds need a token)",
    )
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument(
        "--trusted-host",
        action="append",
        default=[],
        metavar="NAME",
        help="additional accepted HTTP Host name (repeat for aliases or a reverse proxy)",
    )
    serve.add_argument(
        "--allow-open-network",
        action="store_true",
        help="allow a non-loopback listener without a login token (unsafe)",
    )
    serve.add_argument(
        "--allow-plaintext-auth",
        action="store_true",
        help="allow token login over non-loopback HTTP (unsafe compatibility mode)",
    )
    serve.add_argument(
        "--ssl-certfile",
        help="PEM TLS certificate (must be supplied with --ssl-keyfile)",
    )
    serve.add_argument(
        "--ssl-keyfile",
        help="PEM TLS private key (must be supplied with --ssl-certfile)",
    )
    serve.add_argument(
        "--secure-cookie",
        action="store_true",
        help="mark login cookies Secure when HTTPS terminates at a reverse proxy",
    )
    serve.add_argument(
        "--event-clients",
        type=positive_int,
        default=32,
        metavar="N",
        help="maximum simultaneous dashboard event streams (default 32)",
    )
    serve.add_argument(
        "--http-concurrency",
        type=positive_int,
        default=256,
        metavar="N",
        help="maximum concurrent HTTP connections/tasks (default 256)",
    )
    serve.add_argument(
        "--http-backlog",
        type=positive_int,
        default=256,
        metavar="N",
        help="maximum queued TCP connections awaiting acceptance (default 256)",
    )
    serve.add_argument(
        "--open",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="show the dashboard in the browser once it answers, or the one that runs already",
    )
    # Also here, for the launcher that passes its own arguments on after "serve".
    serve.add_argument(
        "--simulate", metavar="FILE|demo", default=argparse.SUPPRESS, help=argparse.SUPPRESS
    )
    serve.add_argument("--no-autostart", action="store_true", help="start no station at launch")
    serve.add_argument("--health-interval", type=float, default=300, help="seconds between checks")
    serve.add_argument("--health-log", default=str(native("/var/log/sdr-box/health.log")))
    serve.add_argument(
        "--data-dir",
        help="recordings and decoder output (default SDR_DATA from /etc/sdr-box.conf, /srv/sdr)",
    )
    serve.add_argument(
        "--openwebrx-url", type=http_url, default=None, help="HTTP(S) link shown on the dashboard"
    )
    serve.add_argument(
        "--token-file",
        default=str(DEFAULT_TOKEN_FILE),
        help="require this token to use the dashboard and API (no login if the file is absent)",
    )
    serve.add_argument(
        "--allow-edit",
        action="store_true",
        help="allow adding, changing and deleting stations from the dashboard",
    )
    serve.add_argument(
        "--backup-dir",
        default=str(native("/var/lib/sdrbox/backups")),
        help="where dashboard edits keep a copy of the stations file before each change",
    )
    serve.add_argument(
        "--demo-jobs",
        action="store_true",
        help="run stand-in jobs that print sample decodes (implied by --simulate demo)",
    )
    serve.set_defaults(func=cmd_serve)
    tok = sub.add_parser("token", help="create a dashboard login token")
    tok.add_argument("--file", default=str(DEFAULT_TOKEN_FILE))
    tok.add_argument("--group", default="plugdev", help="group that may read the token file")
    tok.add_argument(
        "--if-missing",
        action="store_true",
        help="leave a valid non-empty existing token unchanged",
    )
    tok.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    tok.set_defaults(func=cmd_token)
    certificate = sub.add_parser(
        "certificate", help="create or renew a self-signed dashboard TLS certificate"
    )
    certificate.add_argument("--cert-file", default=str(DEFAULT_TLS_CERT_FILE))
    certificate.add_argument("--key-file", default=str(DEFAULT_TLS_KEY_FILE))
    certificate.add_argument(
        "--group", default="sdrbox-tls", help="group that may read the private key"
    )
    certificate.add_argument(
        "--if-missing",
        action="store_true",
        help="keep a valid pair unless it is near expiry or needs managed repair",
    )
    certificate.add_argument(
        "--force",
        action="store_true",
        help="replace even operator-provided or corrupt material (changes its fingerprint)",
    )
    certificate.add_argument("--days", type=positive_int, default=397)
    certificate.add_argument("--renew-before-days", type=int, default=30)
    certificate.add_argument(
        "--dns-san",
        action="append",
        default=[],
        metavar="NAME",
        help="additional DNS name in a newly issued certificate (repeatable)",
    )
    certificate.add_argument(
        "--ip-san",
        action="append",
        default=[],
        metavar="ADDRESS",
        help="additional LAN/VPN IP in a newly issued certificate (repeatable)",
    )
    certificate.add_argument("--quiet", action="store_true", help=argparse.SUPPRESS)
    certificate.set_defaults(func=cmd_certificate)
    for mod in extensions.modules(modules):
        if hasattr(mod, "add_serve_args"):
            mod.add_serve_args(serve)
        if hasattr(mod, "add_commands"):
            mod.add_commands(sub)
    return p


def needed(argv: list[str]) -> list[str] | None:
    """The feature modules that the command in ``argv`` takes, None for all of them."""
    words = iter(argv)
    for word in words:
        if word == "--version" or word in ("devices", "check", "status", "token", "certificate"):
            return []
        if word in ("--config", "--simulate"):
            next(words, None)
        elif not word.startswith(("--config=", "--simulate=")):
            module = extensions.COMMANDS.get(word)  # `serve` has options of all of them
            return [module] if module else None
    return None


def parse(argv: list[str]) -> argparse.Namespace:
    modules = needed(argv)
    parser = build_parser(modules)
    if modules is not None:  # what it says about a mistake lists all the commands
        parser.error = lambda _message: build_parser().parse_args(argv)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None, out=None) -> int:
    args = parse(sys.argv[1:] if argv is None else argv)
    if Path(args.config) != Path(cfg.DEFAULT_PATH):
        # The jobs take the position and the licence from the same stations file
        # (sdrdsp/site.py), not from the one of an installed box.
        os.environ["SDRBOX_STATIONS"] = str(Path(args.config).absolute())
    try:
        return args.func(args, out or sys.stdout)
    except KeyboardInterrupt:
        return 130  # what a shell reports for Ctrl-C
    except PermissionError as exc:  # the box keeps its files for its own user
        print(f"error: {exc}", file=sys.stderr)
        if os.name == "posix" and os.geteuid() != 0:
            print("Put sudo before the command if this file belongs to the box.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

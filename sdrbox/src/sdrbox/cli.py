"""Command line: sdrbox devices | check | status."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from . import __version__, extensions
from . import config as cfg
from .inventory import DEMO_DEVICES, Backend, SimulatedBackend
from .paths import native
from .units import format_hz


def make_backend(simulate: str | None, remotes=()) -> Backend:
    """Real radios (plus those of the edge nodes in `remotes`), or simulated ones."""
    if simulate is None:
        from .inventory import SoapyBackend

        try:
            return SoapyBackend(remotes)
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


def _remotes(args) -> list:
    from .remotes import from_config_file

    return from_config_file(args.config) if args.simulate is None else []


def cmd_devices(args, out) -> int:
    found = make_backend(args.simulate, _remotes(args)).enumerate()
    if not found:
        out.write("No SDRs found. Check `lsusb` and ./scripts/02-check-devices.sh\n")
        return 1
    rows = [["DRIVER", "SERIAL", "NODE", "LABEL"]] + [
        [d.driver, d.serial, d.get("node") or "local", d.label] for d in found
    ]
    _table(rows, out)
    return 0


def cmd_check(args, out) -> int:
    from . import regions, tdoa, tdoa_node

    try:
        conf = cfg.load(args.config)
        active = regions.active(conf)
        regions.licence(conf)
        tdoa.parse(conf.sections.get("tdoa"))
        tdoa_node.check(conf)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    extra = f", regions {' '.join(r.code for r in active)}" if active else ""
    out.write(
        f"{args.config}: {len(conf.devices)} devices, {len(conf.stations)} stations{extra}, OK\n"
    )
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


def cmd_status(args, out) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    found = make_backend(args.simulate, _remotes(args)).enumerate()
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


def cmd_serve(args, out) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    import uvicorn

    from .commands import Settings, location_of
    from .manager import Manager
    from .web import create_app

    token = read_token(args.token_file, out)
    stations_file = None
    if args.allow_edit:
        from .editor import StationsFile

        stations_file = StationsFile(Path(args.config), Path(args.backup_dir))
        if reason := stations_file.writable():
            out.write(f"warning: station editing is on but not possible: {reason}\n")
        if token is None:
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
    if getattr(args, "allow_tx", False) and token is None:
        out.write(
            "warning: --allow-tx without a token: the TX page stays off. "
            "Create one with `sudo sdrbox token`.\n"
        )
    backend = make_backend(args.simulate, remotes_of(conf) if args.simulate is None else [])
    manager = Manager(conf, backend, settings)
    exts = extensions.build(args, conf, manager)
    app = create_app(
        manager,
        autostart=not args.no_autostart,
        health_interval=args.health_interval,
        health_log=Path(args.health_log) if args.health_log else None,
        openwebrx_url=args.openwebrx_url,
        extensions=exts,
        token=token,
        stations_file=stations_file,
    )
    # Open dashboards hold /api/events streams; without a time limit they
    # would keep sdrbox (and its jobs) from stopping until systemd kills it.
    uvicorn.run(app, host=args.host, port=args.port, log_level="info", timeout_graceful_shutdown=2)
    return 0


DEFAULT_TOKEN_FILE = native("/etc/sdrbox/token")


def read_token(path: str | None, out) -> str | None:
    """The dashboard token, or None (no login) when the file is absent or empty."""
    if not path:
        return None
    try:
        text = Path(path).read_text().strip()
    except FileNotFoundError:
        return None
    except PermissionError:
        sys.exit(f"error: cannot read the token file {path} (it must be readable by this user)")
    if text:
        out.write(f"Dashboard login required (token from {path})\n")
    return text or None


def cmd_token(args, out) -> int:
    """Write a new random dashboard token, readable by root and group plugdev."""
    import os
    import secrets

    path = Path(args.file)
    value = secrets.token_urlsafe(24)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w") as fh:
        fh.write(value + "\n")
    os.chmod(path, 0o640)
    try:
        import grp

        os.chown(path, -1, grp.getgrnam(args.group).gr_gid)
    except ImportError:
        pass  # Windows: the file sits in the user's own profile
    except (KeyError, PermissionError):
        out.write(f"note: could not give group {args.group} read access to {path}\n")
    out.write(f"{value}\n")
    out.write(
        f"Wrote {path}. Restart the dashboard to use it: sudo systemctl restart sdrbox\n"
        "Log in with this token in the browser; scripts send it as "
        "'Authorization: Bearer <token>'.\n"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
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
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--no-autostart", action="store_true", help="start no station at launch")
    serve.add_argument("--health-interval", type=float, default=300, help="seconds between checks")
    serve.add_argument("--health-log", default=str(native("/var/log/sdr-box/health.log")))
    serve.add_argument("--data-dir", help="recordings and decoder output (default /srv/sdr)")
    serve.add_argument("--openwebrx-url", default=None, help="link shown on the dashboard")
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
    tok.set_defaults(func=cmd_token)
    for mod in extensions.modules():
        if hasattr(mod, "add_serve_args"):
            mod.add_serve_args(serve)
        if hasattr(mod, "add_commands"):
            mod.add_commands(sub)
    return p


def main(argv: list[str] | None = None, out=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args, out or sys.stdout)


if __name__ == "__main__":
    sys.exit(main())

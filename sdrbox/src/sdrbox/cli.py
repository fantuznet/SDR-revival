"""Command line: sdrbox devices | check | status."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from . import __version__, extensions
from . import config as cfg
from .inventory import DEMO_DEVICES, Backend, SimulatedBackend
from .units import format_hz


def make_backend(simulate: str | None) -> Backend:
    if simulate is None:
        from .inventory import SoapyBackend

        try:
            return SoapyBackend()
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


def cmd_devices(args, out) -> int:
    found = make_backend(args.simulate).enumerate()
    if not found:
        out.write("No SDRs found. Check `lsusb` and ./scripts/02-check-devices.sh\n")
        return 1
    rows = [["DRIVER", "SERIAL", "LABEL"]] + [[d.driver, d.serial, d.label] for d in found]
    _table(rows, out)
    return 0


def cmd_check(args, out) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    out.write(f"{args.config}: {len(conf.devices)} devices, {len(conf.stations)} stations, OK\n")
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
    found = make_backend(args.simulate).enumerate()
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

    from .commands import Settings
    from .manager import Manager
    from .web import create_app

    settings = Settings(demo=args.demo_jobs or args.simulate == "demo")
    if args.data_dir:
        settings = Settings(data_dir=Path(args.data_dir), demo=settings.demo)
    manager = Manager(conf, make_backend(args.simulate), settings)
    exts = extensions.build(args, conf, manager)
    app = create_app(
        manager,
        autostart=not args.no_autostart,
        health_interval=args.health_interval,
        health_log=Path(args.health_log) if args.health_log else None,
        openwebrx_url=args.openwebrx_url,
        extensions=exts,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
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
    serve.add_argument("--health-log", default="/var/log/sdr-box/health.log")
    serve.add_argument("--data-dir", help="recordings and decoder output (default /srv/sdr)")
    serve.add_argument("--openwebrx-url", default=None, help="link shown on the dashboard")
    serve.add_argument(
        "--demo-jobs",
        action="store_true",
        help="run stand-in jobs that print sample decodes (implied by --simulate demo)",
    )
    serve.set_defaults(func=cmd_serve)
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

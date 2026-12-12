"""Command line: sdrbox devices | check | status."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import yaml

from . import config as cfg
from .inventory import DEMO_DEVICES, Backend, SimulatedBackend
from .units import format_hz


def make_backend(simulate: str | None) -> Backend:
    if simulate is None:
        from .inventory import SoapyBackend

        try:
            return SoapyBackend()
        except ImportError:
            sys.exit("SoapySDR Python bindings not found (apt install python3-soapysdr), "
                     "or run with --simulate")
    if simulate == "demo":
        return SimulatedBackend(DEMO_DEVICES)
    return SimulatedBackend(yaml.safe_load(Path(simulate).read_text()) or [])


def _table(rows: list[list[str]], out) -> None:
    widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
    for row in rows:
        out.write("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() + "\n")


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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="sdrbox", description="Run several SDRs from one place")
    p.add_argument("--config", default=str(cfg.DEFAULT_PATH), help="stations file")
    p.add_argument("--simulate", metavar="FILE|demo",
                   help="use fake devices: 'demo' or a YAML list of device dicts")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("devices", help="list SDRs on the USB bus").set_defaults(func=cmd_devices)
    sub.add_parser("check", help="validate the stations file").set_defaults(func=cmd_check)
    sub.add_parser("status", help="configured devices, presence and jobs").set_defaults(func=cmd_status)
    return p


def main(argv: list[str] | None = None, out=None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args, out or sys.stdout)


if __name__ == "__main__":
    sys.exit(main())

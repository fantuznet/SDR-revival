"""`sdrbox adsb`: settings for the aircraft map (tar1090) from the stations file.

The ADS-B station (run: decoder, decoder: readsb) decodes 1090 MHz on its own
RTL stick and serves Beast data on port 30005. The map is tar1090 in a
container (adsb/docker-compose.yml) that reads that port. It needs the
antenna position for range rings and the distance column; that position
stays in /etc/sdrbox/stations.yaml (`location:`) and in adsb/.env, which git
ignores, so it never lands in the public repository:

    sdrbox adsb env --write adsb/.env      write the map's settings
    cd adsb && docker compose up -d         map on http://<box>:8078

`sdrbox adsb` alone shows what would be written and checks the station.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import config as cfg
from .commands import BEAST_PORT, location_of

ADSB_DECODERS = ("readsb", "dump1090")
MAP_PORT = 8078


def adsb_station(conf: cfg.Config) -> cfg.Station | None:
    for st in conf.stations.values():
        if st.run == "decoder" and st.decoder in ADSB_DECODERS:
            return st
    return None


def timezone(localtime: Path = Path("/etc/localtime"), tzfile: Path = Path("/etc/timezone")) -> str:
    if env := os.environ.get("TZ"):
        return env.lstrip(":")
    try:
        return tzfile.read_text().strip() or "UTC"
    except OSError:
        pass
    try:
        target = os.readlink(localtime)
    except OSError:
        return "UTC"
    return target.split("zoneinfo/", 1)[1] if "zoneinfo/" in target else "UTC"


def render(conf: cfg.Config, tz: str) -> tuple[str, list[str]]:
    """The .env text for adsb/docker-compose.yml, and problems worth a warning."""
    problems = []
    st = adsb_station(conf)
    port = BEAST_PORT
    if st is None:
        problems.append(
            "no ADS-B station: add one, e.g. "
            "adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M}"
        )
    else:
        port = int(st.extra.get("beast_port", BEAST_PORT))
        spec = conf.devices[st.device]
        if spec.match.get("driver") == "rtlsdr" and not spec.match.get("serial"):
            problems.append(
                f"device {st.device!r} is matched without a serial; with several RTL sticks "
                "set one per stick (`sdrbox rtl-serial`)"
            )
    loc = location_of(conf.sections)
    if loc is None:
        problems.append("no `location: {lat, lon}` in the stations file: the map has no centre")
    lines = [
        "# Written by `sdrbox adsb env` from the stations file. Not in git: it holds",
        "# the antenna position. Run it again after changing `location:`.",
        f"TZ={tz}",
        "BEASTHOST=host.docker.internal",
        f"BEASTPORT={port}",
    ]
    if loc:
        lines += [f"LAT={loc[0]:.5f}", f"LONG={loc[1]:.5f}"]
    return "\n".join(lines) + "\n", problems


def cmd_adsb(args, out) -> int:
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    text, problems = render(conf, args.tz or timezone())
    for p in problems:
        out.write(f"warning: {p}\n")
    if args.action == "env" and args.write:
        path = Path(args.write)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(fd, "w") as fh:
                fh.write(text)
        except OSError as exc:
            out.write(f"error: cannot write {path}: {exc}\n")
            return 1
        out.write(f"Wrote {path}. Start the map: docker compose up -d (port {MAP_PORT})\n")
    else:
        out.write(text)
    return 1 if any(p.startswith("no ADS-B") for p in problems) else 0


def add_commands(sub) -> None:
    p = sub.add_parser("adsb", help="settings for the ADS-B map (tar1090) from the stations file")
    p.add_argument("action", nargs="?", choices=("check", "env"), default="check")
    p.add_argument("--write", metavar="FILE", help="with env: write the .env file here")
    p.add_argument("--tz", help="time zone for the map (default: the box's)")
    p.set_defaults(func=cmd_adsb)

"""`sdrbox adsb`: several ADS-B receivers feeding one map, and how they compare.

Each ADS-B station (run: decoder, decoder: readsb or dump1090) decodes 1090
MHz on its own radio (RTL-SDR, Airspy, HackRF, bladeRF) and serves Beast on
its own port, 30200 + the radio's slot. One more readsb started here, the
merged readsb ("hub"), connects to all of them and serves the merged traffic
on port 30005, where the map (tar1090, adsb/docker-compose.yml) reads it.
So two, three or four radios on different antennas all add to one map,
while each one's own aircraft.json shows what it alone heard: the ADS-B
panel and `sdrbox adsb compare` put them side by side (adsbcompare.py).

    adsb:                 optional section in the stations file
      merge: true         false: the old layout, one station serves 30005 itself
      beast_port: 30005   the merged output (the map's BEASTPORT)
      beast_in: 30004     Beast input for other feeders (a Pi, another box)
      window: 900         seconds the comparison looks back

The map needs the antenna position for range rings; that position stays in
/etc/sdrbox/stations.yaml (`location:`) and in adsb/.env, which git
ignores, so it never lands in the public repository:

    sdrbox adsb env --write adsb/.env      write the map's settings
    cd adsb && docker compose up -d         map on http://<box>:8078

`sdrbox adsb` alone shows what would be written and checks the stations.

On Windows sdrdsp decodes instead of readsb (docs/windows.md). It serves no
Beast, so there is no merged readsb and no tar1090 map: the box's own map page
shows the aircraft of every station, and the comparison works the same.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

from . import config as cfg
from . import location, oscompat
from .adsbcompare import Comparison, distance_bearing, format_table
from .adsbmap import MapWatch
from .commands import (
    BEAST_PORT,
    FEEDER_PORT,
    Settings,
    beast_port,
    live_json_dir,
    location_of,
    readsb_place,
)
from .fileio import FileBoundaryError, read_json_object
from .processio import OutputLineTooLong, bounded_output_lines

ADSB_DECODERS = ("readsb", "dump1090")
MAP_PORT = 8078
HUB_IN_PORT = 30004
STABLE_S = 600.0  # a merged readsb that ran this long starts again quickly
HUB_NAME = "adsb-merged"  # its aircraft.json: live_json_dir(settings, HUB_NAME)
# Radios a local ADS-B decoder can drive (commands._readsb / _dump1090).
ADSB_DRIVERS = ("rtlsdr", "airspy", "hackrf", "bladerf")
ENV_MODE = 0o640
AIRCRAFT_JSON_MAX_BYTES = 8 * 1024 * 1024
AIRCRAFT_JSON_MAX_ENTRIES = 10_000
STATS_JSON_MAX_BYTES = 128 * 1024
STATS_JSON_PER_TICK = 32  # at most 4 MiB, read one file at a time
STATS_MAX_AGE_S = 75  # allow a decoder writing once a minute
RTL_HIGH_NOISE_DBFS = -25.0


def write_env(path: Path, text: str) -> None:
    """Atomically replace the map environment with exact private permissions."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        fh = os.fdopen(fd, "w", encoding="utf-8")
        fd = -1  # fdopen owns it from here
        with fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, ENV_MODE)
        os.replace(tmp, path)
    except BaseException:
        # If fdopen failed it did not take ownership. Leave the previous
        # destination intact and remove only our same-directory temporary.
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def is_adsb(st: cfg.Station | None) -> bool:
    return bool(st) and st.run == "decoder" and cfg.decoder_name(st.decoder) in ADSB_DECODERS


def adsb_stations(conf: cfg.Config) -> list[cfg.Station]:
    return [st for st in conf.stations.values() if is_adsb(st)]


def adsb_station(conf: cfg.Config) -> cfg.Station | None:
    found = adsb_stations(conf)
    return found[0] if found else None


def merge_conf(conf: cfg.Config) -> dict:
    """The stations file's `adsb:` section, with defaults."""
    raw = conf.sections.get("adsb") or {}
    if not isinstance(raw, dict):
        raise cfg.ConfigError("adsb: expected a mapping")
    try:
        out = {
            "merge": bool(raw.get("merge", True)),
            "beast_port": int(raw.get("beast_port", BEAST_PORT)),
            "beast_in": int(raw.get("beast_in", HUB_IN_PORT)),
            "window": float(raw.get("window", 900)),
        }
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"adsb: {exc}") from None
    for key in ("beast_port", "beast_in"):
        if not 1024 <= out[key] <= 65535 or FEEDER_PORT <= out[key] < FEEDER_PORT + 200:
            raise cfg.ConfigError(
                f"adsb: {key} {out[key]} must be 1024-65535 and outside "
                f"{FEEDER_PORT}-{FEEDER_PORT + 199} (the receivers' own ports)"
            )
    if not 60 <= out["window"] <= 86400:
        raise cfg.ConfigError("adsb: window is 60 to 86400 seconds")
    return out


def hub_command(
    feeder_ports: list[int],
    json_dir: Path,
    location: tuple[float, float] | None,
    beast_out: int = BEAST_PORT,
    beast_in: int = HUB_IN_PORT,
    gpsd: str = "",
) -> list[str]:
    """The merged readsb: reads every station's Beast port (reconnecting
    quietly while a station is off) and serves the merged traffic."""
    where = readsb_place(Settings(location=location, gpsd=gpsd))
    cmd = [
        "readsb",
        "--net-only",
        "--quiet",
        *where,
        "--net-bo-port",
        str(beast_out),
        "--net-bi-port",
        str(beast_in),
        "--net-sbs-port",
        "30003",
        "--net-connector-delay",
        "5",
    ]
    for port in sorted(set(feeder_ports)):
        cmd += ["--net-connector", f"127.0.0.1,{port},beast_in,silent_fail"]
    return [*cmd, "--write-json", str(json_dir)]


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
    merge = merge_conf(conf)
    port = merge["beast_port"] if merge["merge"] else BEAST_PORT
    if st is None:
        problems.append(
            "no ADS-B station: add one, e.g. "
            "adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M}"
        )
    else:
        if not merge["merge"]:
            port = int(st.extra.get("beast_port", BEAST_PORT))
            if len(adsb_stations(conf)) > 1:
                problems.append(
                    "several ADS-B stations with `adsb: {merge: false}`: they all want the "
                    "same Beast port, so only one can run; remove merge: false"
                )
        for one in adsb_stations(conf):
            spec = conf.devices[one.device]
            if spec.match.get("driver") == "rtlsdr" and not spec.match.get("serial"):
                problems.append(
                    f"device {one.device!r} is matched without a serial; with several RTL "
                    "sticks set one per stick (`sdrbox rtl-serial`)"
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


def receiver_ports(conf: cfg.Config, settings=None) -> dict[str, int]:
    """ADS-B station -> the Beast port it serves when merging."""

    s = settings if settings is not None else Settings(adsb_hub=True)
    if not s.adsb_hub:
        s = replace(s, adsb_hub=True)
    assign_slots(conf, s)
    return {
        st.name: beast_port(st, conf.devices[st.device], s)
        for st in adsb_stations(conf)
        if st.extra.get("own_decoder") is not True  # that one serves none
    }


def assign_slots(conf: cfg.Config, settings) -> None:
    """Slots in stations-file order, so ports stay the same across restarts."""
    from .commands import adsb_slot

    for spec in conf.devices.values():
        adsb_slot(spec, settings)


# -- reading the receivers' aircraft.json -------------------------------------

RUN_DIRS = (Path("/run/sdrbox-jobs/decoded"),)


def read_json(path: Path) -> dict | None:
    try:
        doc, _identity = read_json_object(path, AIRCRAFT_JSON_MAX_BYTES)
    except (FileBoundaryError, OSError):
        return None
    aircraft = doc.get("aircraft", [])
    if not isinstance(aircraft, list) or len(aircraft) > AIRCRAFT_JSON_MAX_ENTRIES:
        return None
    return doc


def high_noise_dbfs(path: Path, started: float, now: float) -> float | None:
    """Only the local decoder's last minute of noise, never an aircraft's RSSI."""
    try:
        stats, _identity = read_json_object(path, STATS_JSON_MAX_BYTES)
    except (FileBoundaryError, OSError):
        return None
    window = stats.get("last1min")
    if not isinstance(window, dict):
        return None
    end, local = window.get("end"), window.get("local")
    if (
        not isinstance(end, int | float)
        or isinstance(end, bool)
        or not max(started, now - STATS_MAX_AGE_S) <= end <= now + 1
    ):
        return None
    # readsb and dump1090-fa report local.noise in dBFS. Ignore empty windows
    # and any explicitly different scale.
    if not isinstance(local, dict) or local.get("units", "dBFS") != "dBFS":
        return None
    if "samples_processed" in local:
        samples = local["samples_processed"]
        if type(samples) is not int or samples <= 0:
            return None
    noise = local.get("noise")
    if isinstance(noise, int | float) and RTL_HIGH_NOISE_DBFS < noise < 0:
        return noise
    return None


def find_json(station: str, data_dir: Path) -> Path:
    """aircraft.json of a station run by the sdrbox service (in RAM under
    /run), else under the data folder (commands.live_json_dir)."""
    for base in [*RUN_DIRS, data_dir / "decoded"]:
        path = base / station / "aircraft.json"
        if path.exists():
            return path
    return data_dir / "decoded" / station / "aircraft.json"


def _sources(args, conf: cfg.Config, out) -> dict[str, Path] | int:
    """The aircraft.json files to look at, or an exit code."""

    data_dir = Path(args.data_dir) if args.data_dir else Settings().data_dir
    sources: dict[str, Path] = {}
    for item in args.source or []:
        name, sep, path = item.partition("=")
        if not sep or not name or not path:
            out.write(f"error: --source wants NAME=PATH, got {item!r}\n")
            return 2
        p = Path(path)
        sources[name] = p / "aircraft.json" if p.is_dir() else p
    if not sources:
        sources = {st.name: find_json(st.name, data_dir) for st in adsb_stations(conf)}
    if not sources:
        out.write("no ADS-B stations in the stations file (or give --source NAME=PATH)\n")
        return 1
    for name, path in sources.items():
        if not path.exists():
            out.write(
                f"warning: no aircraft.json yet for {name} ({path}): is the station running?\n"
            )
    return sources


def cmd_online(args, conf: cfg.Config, out) -> int:
    from . import adsbonline

    sources = _sources(args, conf, out)
    if isinstance(sources, int):
        return sources
    if not any(p.exists() for p in sources.values()):
        return 1
    place = location_of(conf.sections)
    if place is None:
        out.write(
            "error: the antenna's position is not known: set `location:` in the stations file, or "
            "the position on the RF map\n"
        )
        return 1
    seconds = 60.0 if args.seconds is None else float(args.seconds)
    if not args.json:
        out.write(
            f"Asking {adsbonline.SERVICE} every {adsbonline.ASK_S:g} s for {seconds:g} s about "
            f"the air around {place[0]:.1f}, {place[1]:.1f}\n"
        )
    comparison = adsbonline.Comparison(place)
    try:
        adsbonline.watch(
            comparison,
            lambda: [read_json(p) for p in sources.values()],
            seconds,
            lambda text: print(f"warning: {text}", file=sys.stderr),
        )
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 1
    except KeyboardInterrupt:  # what was compared until then still counts
        pass
    report = comparison.report()
    out.write(json.dumps(report, indent=1) + "\n" if args.json else adsbonline.table(report))
    return 0


def cmd_meter(args, conf: cfg.Config, out) -> int:
    from . import adsbmeter

    sources = _sources(args, conf, out)
    if isinstance(sources, int):
        return sources
    if not any(p.exists() for p in sources.values()):
        return 1
    seconds = 600.0 if args.seconds is None else float(args.seconds)
    out.write("Zero is the first moment with a steady sender. Move the antenna, then wait 10 s.\n")
    found = False
    try:
        found = adsbmeter.watch(
            adsbmeter.Meter(),
            lambda: [(name, read_json(p)) for name, p in sources.items()],
            seconds,
            lambda text: print(text, file=out, flush=True),
        )
    except KeyboardInterrupt:
        return 0
    if not found:
        out.write("No ground station, vehicle or parked aircraft is heard here.\n")
    return 0 if found else 1


def cmd_compare(args, conf: cfg.Config, out) -> int:
    sources = _sources(args, conf, out)
    if isinstance(sources, int):
        return sources
    missing = [p for p in sources.values() if not p.exists()]
    args.seconds = 60.0 if args.seconds is None else args.seconds
    window = max(float(args.seconds), 60.0)
    comp = Comparison(location_of(conf.sections), window=window)
    end = time.time() + float(args.seconds)
    while True:
        now = time.time()
        comp.update({n: read_json(p) for n, p in sources.items()}, now)
        if now >= end:
            break
        time.sleep(min(float(args.interval), max(0.0, end - now)))
    rep = comp.report(time.time())
    if args.json:
        out.write(json.dumps(rep, indent=1) + "\n")
    else:
        out.write(f"ADS-B receivers over {args.seconds:g} s\n")
        out.write(format_table(rep))
        if not rep["has_location"]:
            out.write("(no `location:` in the stations file: no ranges)\n")
    return 0 if len(missing) < len(sources) else 1


def cmd_adsb(args, out) -> int:
    try:
        conf = cfg.load(args.config)
        if args.action == "compare":
            return cmd_compare(args, conf, out)
        if args.action == "online":
            return cmd_online(args, conf, out)
        if args.action == "meter":
            return cmd_meter(args, conf, out)
        text, problems = render(conf, args.tz or timezone())
    except cfg.ConfigError as exc:
        out.write(f"error: {exc}\n")
        return 2
    for p in problems:
        out.write(f"warning: {p}\n")
    if args.action == "env" and args.write:
        path = Path(args.write)
        try:
            write_env(path, text)
        except OSError as exc:
            out.write(f"error: cannot write {path}: {exc}\n")
            return 1
        out.write(f"Wrote {path}. Start the map: docker compose up -d (port {MAP_PORT})\n")
    else:
        out.write(text)
        if args.action == "check" and merge_conf(conf)["merge"]:
            ports = receiver_ports(conf)
            if ports:
                out.write("# Receivers, merged into one map (each also serves Beast alone):\n")
                for name, port in ports.items():
                    out.write(f"#   {name}: port {port}\n")
    return 1 if any(p.startswith("no ADS-B") for p in problems) else 0


def add_commands(sub) -> None:
    p = sub.add_parser("adsb", help="ADS-B map settings, and how the ADS-B receivers compare")
    p.add_argument(
        "action",
        nargs="?",
        choices=("check", "env", "compare", "online", "meter"),
        default="check",
    )
    p.add_argument("--write", metavar="FILE", help="with env: write the .env file here")
    p.add_argument("--tz", help="time zone for the map (default: the box's)")
    p.add_argument(
        "--seconds",
        type=float,
        help="how long to watch: compare and online (default 60), meter (default 600)",
    )
    p.add_argument("--interval", type=float, default=2.0, help=argparse_hidden())
    p.add_argument(
        "--json", action="store_true", help="with compare and online: the report as JSON"
    )
    p.add_argument(
        "--source",
        action="append",
        metavar="NAME=PATH",
        help="with compare, online and meter: an aircraft.json (or its folder) to compare instead of the "
        "stations, e.g. another box's; repeat for each",
    )
    p.add_argument("--data-dir", help=argparse_hidden())
    p.set_defaults(func=cmd_adsb)


def argparse_hidden() -> str:
    import argparse

    return argparse.SUPPRESS


# -- the merged readsb and the comparison, inside `sdrbox serve` -----------------


def exit_reason(lines: list[str]) -> str | None:
    """Why readsb stopped, in its own words: its last "Error" line, with a
    hint when a port is taken (another readsb, a dump1090, or an ADS-B station
    started by an sdrbox older than its stations file serving 30005 itself)."""
    errors = [ln.strip() for ln in lines if "error" in ln.lower()]
    if not errors:
        return None
    why = errors[-1].removeprefix("Error: ").removeprefix("Error ")
    if "Address already in use" in why:
        why += (
            " (another program holds the port: `ss -ltnp` names it; an ADS-B station"
            " must serve its own feeder port, 30200 and up, not the merged one)"
        )
    return why


class Hub:
    """Runs the merged readsb while any ADS-B station runs."""

    def __init__(self, argv: list[str]):
        self.argv = argv
        self.proc: subprocess.Popen | None = None
        self.log: deque[str] = deque(maxlen=40)
        self.restarts = 0
        self.started_at = 0.0
        self.problem: str | None = None
        self.exit_reason: str | None = None  # readsb's own words, last exit
        self._next_try = 0.0
        self._failures = 0  # in a row: how long to wait before the next try

    @property
    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def ensure(self, now: float) -> None:
        if self.running and now - self.started_at > STABLE_S:
            self._failures = 0
        if self.running or now < self._next_try:
            return
        if self.proc is not None:  # it exited: back off, then try again
            self.exit_reason = exit_reason(list(self.log))
            self.log.append(f"merged readsb exited ({self.proc.returncode})")
            # Into the journal too: the log above lives only in this process.
            print(
                f"sdrbox: merged readsb exited ({self.proc.returncode})"
                + (f": {self.exit_reason}" if self.exit_reason else ""),
                file=sys.stderr,
                flush=True,
            )
            self.restarts += 1
            self._failures += 1
            self.proc = None
            self._next_try = now + min(60.0, 2.0 * 2 ** min(self._failures, 5))
            return
        if shutil.which(self.argv[0]) is None:
            self.problem = f"{self.argv[0]} is not installed (sudo scripts/06-adsb.sh)"
            self._next_try = now + 60
            return
        self.problem = None
        Path(self.argv[-1]).mkdir(parents=True, exist_ok=True)
        try:
            self.proc = subprocess.Popen(
                self.argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                **oscompat.GROUP,
            )
        except OSError as exc:
            self.problem = f"cannot start the merged readsb: {exc}"
            self._next_try = now + 60
            return
        self.started_at = now
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc: subprocess.Popen) -> None:
        try:
            for line in bounded_output_lines(proc.stdout):
                self.log.append(line.rstrip()[:300])
        except (OutputLineTooLong, OSError) as exc:
            self.problem = f"merged readsb output refused: {exc}"
            self.log.append(self.problem)
            oscompat.signal_group(proc.pid, oscompat.SIGKILL)

    def stop(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        oscompat.signal_group(proc.pid, oscompat.SIGTERM)
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            oscompat.signal_group(proc.pid, oscompat.SIGKILL)
            proc.wait()

    def summary(self) -> dict:
        return {
            "running": self.running,
            "pid": self.proc.pid if self.running and self.proc else None,
            "restarts": self.restarts,
            "problem": self.problem,
            "exit_reason": self.exit_reason,
            "command": self.argv,
            "log_tail": list(self.log)[-10:],
        }


class DemoSky:
    """Made-up traffic for --simulate demo: aircraft flying around the
    position, each receiver with its own reach and best direction, so the
    panel has something to compare. Positions only ever come from here."""

    def __init__(self, centre: tuple[float, float], n: int = 70, seed: int = 1090):
        import random

        self.rng = random.Random(seed)
        self.centre = centre
        self.planes = [self._plane(i) for i in range(n)]
        self.counts: dict[str, float] = {}
        self.t = 0.0

    def _plane(self, i: int) -> dict:
        r = self.rng
        return {
            "hex": f"{0x4B0000 + i * 37:06x}",
            "flight": f"DEM{100 + i}",
            "dist": r.uniform(5, 380),
            "brg": r.uniform(0, 360),
            "turn": r.uniform(-0.6, 0.6),  # degrees of bearing per second
            "drift": r.uniform(-0.25, 0.25),  # km per second
            "alt": r.choice([3000, 8000, 21000, 33000, 37000, 39000]),
        }

    @staticmethod
    def _profile(name: str) -> tuple[float, float, float]:
        """(reach km, best bearing, signal offset dB), fixed per receiver name."""
        h = sum((i + 1) * ord(c) for i, c in enumerate(name))
        return 160 + h % 140, float(h * 47 % 360), (h % 9) - 4.0

    def _row(self, p: dict) -> dict:
        import math

        turn, (lat, lon) = math.radians(p["brg"]), self.centre
        east = 111.2 * math.cos(math.radians(lat))
        return {
            "hex": p["hex"],
            "flight": p["flight"],
            "alt_baro": p["alt"],
            "lat": round(lat + p["dist"] * math.cos(turn) / 111.2, 5),
            "lon": round(lon + p["dist"] * math.sin(turn) / east, 5),
        }

    def all(self) -> list[dict]:
        """Every aircraft, heard or not."""
        return [self._row(p) for p in self.planes]

    def docs(self, names: list[str], now: float) -> dict[str, dict]:
        import math

        dt = 2.0 if not self.t else max(0.1, min(10.0, now - self.t))
        self.t = now
        for p in self.planes:
            p["brg"] = (p["brg"] + p["turn"] * dt) % 360
            p["dist"] += p["drift"] * dt
            if not 5 <= p["dist"] <= 400:
                p["drift"] = -p["drift"]
                p["dist"] = min(400, max(5, p["dist"]))
        out = {}
        for name in names:
            reach, best, offset = self._profile(name)
            aircraft = []
            for p in self.planes:
                off = math.radians(p["brg"] - best)
                limit = reach * (0.45 + 0.55 * (1 + math.cos(off)) / 2)
                if p["dist"] > limit or self.rng.random() < 0.08:
                    continue
                rssi = -4 - 20 * math.log10(max(p["dist"], 1) / 5) * 0.75 + offset
                aircraft.append(
                    {
                        **self._row(p),
                        "seen": round(self.rng.uniform(0, 1.5), 1),
                        "seen_pos": round(self.rng.uniform(0, 4), 1),
                        "rssi": round(max(-49.0, rssi + self.rng.gauss(0, 1.2)), 1),
                    }
                )
            self.counts[name] = self.counts.get(name, 0.0) + len(aircraft) * 6.5 * dt
            out[name] = {"now": now, "messages": int(self.counts[name]), "aircraft": aircraft}
        return out


DEMO_CENTRE = (46.95, 7.45)  # made-up demo position, not anyone's antenna


def make_extension(args, config, manager):
    from .extensions import Extension

    try:
        mconf = merge_conf(config)
    except cfg.ConfigError:
        mconf = None
    if mconf is None or not mconf["merge"]:
        return None
    # Every ADS-B station from now on serves its own port; the hub merges.
    manager.settings = replace(
        manager.settings, adsb_hub=True, adsb_hub_port=mconf["beast_port"], adsb_slots={}
    )

    class AdsbMerge(Extension):
        name = "adsb"
        script = "adsb.js"
        page = "track"

        def __init__(self):
            self.conf = mconf
            self.hub: Hub | None = None
            self.comparison = Comparison(location_of(config.sections), mconf["window"])
            self.demo_sky: DemoSky | None = None
            self.idle_since = 0.0
            self._stop = threading.Event()
            self._thread: threading.Thread | None = None
            self.map = MapWatch(MAP_PORT)
            self._map_thread: threading.Thread | None = None
            self._lock = threading.Lock()
            self.report: dict = self.comparison.report(time.time())
            self.errors = 0

        @property
        def simulated(self) -> bool:
            from .inventory import SimulatedBackend

            return bool(manager.settings.demo) or isinstance(manager.backend, SimulatedBackend)

        def attach(self, m) -> None:
            m.subscribe("reloaded", self.on_reload)
            m.subscribe("moved", self.on_moved)
            location.listeners(m).append(self.on_step)
            m.health_checks.append(self.health)

        def on_reload(self, config) -> None:
            assign_slots(config, manager.settings)
            with self._lock:
                self.comparison.location = location_of(config.sections)
                if self.hub is not None:
                    self.hub.stop()
                    self.hub = None  # started again with the new ports

        def on_step(self, here) -> None:
            with self._lock:
                self.comparison.location = here

        def on_moved(self, config) -> None:
            """A station that moves. The merged readsb asks gpsd itself; one that was started
            before the switch, or without a gpsd, starts again after 40 km."""
            from .moving import FAR_KM, place_in

            here = location_of(config.sections)
            with self._lock:
                began = place_in(self.hub.argv) if self.hub is not None else None
                if began and here and distance_bearing(began, here)[0] >= FAR_KM:
                    self.hub.stop()
                    self.hub = None

        def running(self) -> list[str]:
            """ADS-B stations running now (stations file and feature menus)."""
            out = []
            for name, job in manager.supervisor.jobs().items():
                if job.state in ("running", "starting", "restarting") and is_adsb(
                    manager.station(name)
                ):
                    out.append(name)
            return sorted(out)

        def hub_argv(self) -> list[str]:
            conf = manager.config
            assign_slots(conf, manager.settings)
            ports = [
                beast_port(cfg.Station(name="_", device=d, run="decoder"), spec, manager.settings)
                for d, spec in conf.devices.items()
                if spec.match.get("driver", "rtlsdr") in ADSB_DRIVERS
                or not spec.match.get("driver")
            ]
            ports += [
                beast_port(st, conf.devices[st.device], manager.settings)
                for st in adsb_stations(conf)
            ]
            return hub_command(
                ports,
                live_json_dir(manager.settings, HUB_NAME),
                location_of(conf.sections),
                beast_out=self.conf["beast_port"],
                beast_in=self.conf["beast_in"],
                gpsd=manager.settings.gpsd,
            )

        def tick(self, now: float | None = None) -> None:
            now = time.time() if now is None else now
            names = self.running()
            with self._lock:
                if names:
                    self.idle_since = 0.0
                    if not self.simulated and not oscompat.WINDOWS:
                        if self.hub is None:
                            self.hub = Hub(self.hub_argv())
                        self.hub.ensure(now)
                elif self.hub is not None:
                    self.idle_since = self.idle_since or now
                    if now - self.idle_since > 60:
                        self.hub.stop()
                        self.hub = None
                if self.simulated:
                    if self.demo_sky is None:
                        self.demo_sky = DemoSky(location_of(config.sections) or DEMO_CENTRE)
                        if self.comparison.location is None:
                            self.comparison.location = self.demo_sky.centre
                    docs: dict = self.demo_sky.docs(names, now)
                else:
                    docs = {
                        n: read_json(live_json_dir(manager.settings, n) / "aircraft.json")
                        for n in names
                    }
                self.comparison.update(docs, now)
                self.report = self.comparison.report(now)
                if not self.simulated and not oscompat.WINDOWS:
                    self.add_noise_hints(now)

        def add_noise_hints(self, now: float) -> None:
            remaining = STATS_JSON_PER_TICK
            for row in self.report["receivers"]:
                name = row["name"]
                st, job = manager.station(name), manager.supervisor.get(name)
                # Use the radio actually leased by this job. A station can
                # match by serial alone, and its decoder defaults to 1090 MHz.
                if (
                    not is_adsb(st)
                    or st.freq not in (None, 1_090_000_000)
                    or st.offset
                    or st.extra.get("source")
                    or st.extra.get("own_decoder")
                    or job is None
                    or job.state != "running"
                    or not job.device.startswith("rtlsdr:")
                ):
                    continue
                if not remaining:
                    break
                remaining -= 1
                path = live_json_dir(manager.settings, name) / "stats.json"
                noise = high_noise_dbfs(path, job.started_at, now)
                if noise is not None:
                    row["high_noise_dbfs"] = noise

        def _loop(self) -> None:
            while not self._stop.wait(2.0):
                try:
                    self.tick()
                except Exception:
                    self.errors += 1

        def merged_messages(self) -> float | None:
            """What the merged readsb has received since it started."""
            doc = read_json(live_json_dir(manager.settings, HUB_NAME) / "aircraft.json")
            count = (doc or {}).get("messages")
            return count if isinstance(count, int | float) else None

        def _watch_map(self) -> None:
            # Its own thread: a slow web server must not delay the merged readsb.
            while not self._stop.wait(2.0):
                try:
                    self.map.poll(
                        time.time(), lambda: self.merged_messages() if self.running() else None
                    )
                except Exception:
                    self.errors += 1

        def start(self) -> None:
            assign_slots(manager.config, manager.settings)
            if not self.simulated and not oscompat.WINDOWS:
                self._map_thread = threading.Thread(
                    target=self._watch_map, name="adsb-map", daemon=True
                )
                self._map_thread.start()
            self._thread = threading.Thread(target=self._loop, name="adsb-merge", daemon=True)
            self._thread.start()

        def stop(self) -> None:
            self._stop.set()
            for thread in (self._thread, self._map_thread):
                if thread:
                    thread.join(5)
            with self._lock:
                if self.hub is not None:
                    self.hub.stop()

        def hub_state(self) -> str:
            if self.simulated:
                return "simulated"
            if oscompat.WINDOWS:
                return "none"
            if self.hub is None:
                return "idle"
            if self.hub.problem:
                return "problem"
            return "running" if self.hub.running else "restarting"

        def status(self) -> dict:
            return {
                "hub": self.hub_state(),
                "map": self.map_report()["state"],
                "receivers": len(self.report["receivers"]),
            }

        def map_report(self) -> dict:
            report = self.map.report()
            return {**report, "state": "simulated"} if self.simulated else report

        def health(self) -> list:
            from .health import Result

            results = []
            problem = None if self.simulated else self.map.problem()
            if problem:
                results.append(Result("adsb", "aircraft map", "WARN", problem))
            state = self.hub_state()
            if state in ("idle", "simulated", "running", "none"):
                return results
            hub = self.hub
            detail = (hub.problem if hub else None) or "the merged readsb keeps exiting"
            if hub and not hub.problem and hub.exit_reason:
                detail += f": {hub.exit_reason}"
            return [*results, Result("adsb", "merged readsb", "WARN", detail)]

        def payload(self) -> dict:
            beast = not oscompat.WINDOWS
            with self._lock:
                ports = receiver_ports(manager.config, manager.settings) if beast else {}
                return {
                    **self.report,
                    "hub": {
                        "state": self.hub_state(),
                        "beast_port": self.conf["beast_port"] if beast else None,
                        "beast_in": self.conf["beast_in"] if beast else None,
                        "map_port": MAP_PORT,
                        **({"detail": self.hub.summary()} if self.hub else {}),
                    },
                    "map": {**self.map_report(), "problem": self.map.problem()},
                    "ports": ports,
                    "stations": [st.name for st in adsb_stations(manager.config)],
                }

        def routes(self, app) -> None:
            @app.get("/api/adsb/compare")
            def compare():
                return self.payload()

            @app.post("/api/adsb/compare/reset")
            def reset():
                with self._lock:
                    self.comparison.reset(time.time())
                    self.report = self.comparison.report(time.time())
                return {"ok": True}

    return AdsbMerge()

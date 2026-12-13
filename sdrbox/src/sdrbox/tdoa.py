"""TDOA hunt mode and the live map: locate a transmitter again and again.

The `tdoa:` section of the stations file names the nodes file of
`sdrdsp tdoa` (docs/tdoa.md) and what to listen to:

    tdoa:
      nodes: /etc/sdrbox/tdoa-nodes.toml   # positions and radios of the nodes
      freq: 227.0M                         # centre of the recordings
      rate: 2.4M
      seconds: 1                           # length of each recording
      every: 60                            # hunt mode: seconds between fixes
      hunt: false                          # start hunting when sdrbox starts
      keep_recordings: false               # keep the IQ of every run (large)

Each run records on every node at once (`sdrdsp tdoa capture`), locates the
target (`sdrdsp tdoa locate`), appends the fix to the fixes log
(/var/lib/sdrbox/tdoa/fixes.jsonl), and posts it to the live feed. The
dashboard's TDOA panel draws the nodes, the references and the track of
fixes, and switches hunt mode on and off.

    sdrbox tdoa run              one fix now, printed
    sdrbox tdoa hunt --count 10  ten fixes, `every` seconds apart, in the foreground
    sdrbox tdoa fixes            the latest fixes from the log

The nodes' radios that sdrbox knows (by serial, the PC's and the edge
nodes') are taken like a station takes them: a station using one of them
makes the run fail with "busy" rather than fight over it. Edge-node radios
are opened through SoapyRemote. With --simulate,
recordings are synthetic and the target circles the nodes, so the map and
hunt mode can be tried with no radio at all. Nothing is transmitted.
"""

from __future__ import annotations

import json
import math
import shutil
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bench, sdrdsp_jobs
from . import config as cfg
from .leases import DeviceBusy
from .units import format_hz, parse_hz

DEFAULT_FIXES = Path("/var/lib/sdrbox/tdoa/fixes.jsonl")
OWNER = "tdoa"
SIM_RADIUS_M = 1500.0  # the simulated target circles the nodes' centre at this distance
SIM_STEPS = 24  # ... once every this many runs


@dataclass
class HuntConfig:
    nodes: Path
    freq: float
    rate: float = 2.4e6
    seconds: float = 1.0
    every: float = 60.0
    gain: float | None = None
    hunt: bool = False
    keep_recordings: bool = False


def parse(section: Any) -> HuntConfig | None:
    """The `tdoa:` section, or None when there is none."""
    if section is None:
        return None
    if not isinstance(section, dict):
        raise cfg.ConfigError("tdoa: must be a mapping (nodes, freq, ...)")
    for key in ("nodes", "freq"):
        if key not in section:
            raise cfg.ConfigError(f"tdoa: needs {key}")
    try:
        hc = HuntConfig(
            nodes=Path(str(section["nodes"])),
            freq=parse_hz(section["freq"]),
            rate=parse_hz(section.get("rate", "2.4M")),
            seconds=float(section.get("seconds", 1.0)),
            every=float(section.get("every", 60.0)),
            gain=None if section.get("gain") is None else float(section["gain"]),
            hunt=bool(section.get("hunt", False)),
            keep_recordings=bool(section.get("keep_recordings", False)),
        )
    except (TypeError, ValueError) as exc:
        raise cfg.ConfigError(f"tdoa: {exc}") from None
    if not 0.05 <= hc.seconds <= 30:
        raise cfg.ConfigError("tdoa: seconds must be between 0.05 and 30")
    if hc.every < max(5.0, hc.seconds * 2):
        raise cfg.ConfigError("tdoa: every must be at least 5 s and twice `seconds`")
    return hc


def read_nodes(path: Path) -> dict:
    """Names and positions from the nodes file, for the map."""
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)

    def places(table: dict) -> list[dict]:
        out = []
        for name, d in (table or {}).items():
            try:
                out.append(
                    {
                        "name": name,
                        "lat": float(d["lat"]),
                        "lon": float(d["lon"]),
                        "device": str(d.get("device", "")),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        return out

    return {"nodes": places(raw.get("nodes")), "references": places(raw.get("references"))}


# ----------------------------------------------------------------- fixes log


def append_fix(path: Path, fix: dict) -> bool:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as fh:
            fh.write(json.dumps(fix, sort_keys=True) + "\n")
        return True
    except OSError:
        return False


def read_fixes(path: Path, last: int = 200) -> list[dict]:
    out: list[dict] = []
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if line:
                    try:
                        fix = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(fix, dict) and "lat" in fix and "lon" in fix:
                        out.append(fix)
    except FileNotFoundError:
        return []
    return out[-last:] if last else out


def summary(fix: dict) -> dict:
    """What goes into the log and the feed: the fix without per-node detail."""
    keep = (
        "time",
        "lat",
        "lon",
        "residual_m",
        "sigma_m",
        "ellipse_m",
        "ambiguous",
        "alternatives",
        "error_m",
        "frequency",
        "run",
        "map",
        "nodes",
    )
    return {k: fix[k] for k in keep if k in fix}


# -------------------------------------------------------------------- runs


def simulated_target(nodes: list[dict], k: int) -> tuple[float, float]:
    """Run k's target position for --simulate: a circle around the nodes."""
    lat0 = sum(n["lat"] for n in nodes) / len(nodes)
    lon0 = sum(n["lon"] for n in nodes) / len(nodes)
    a = 2 * math.pi * (k % SIM_STEPS) / SIM_STEPS
    dlat = SIM_RADIUS_M * math.sin(a) / 111_320
    dlon = SIM_RADIUS_M * math.cos(a) / (111_320 * math.cos(math.radians(lat0)))
    return lat0 + dlat, lon0 + dlon


Runner = Callable[[list[str], float], tuple[int, str]]


class Hunter:
    """One fix per run(); hunt mode repeats it every `every` seconds."""

    def __init__(
        self,
        hc: HuntConfig,
        *,
        data_dir: Path,
        fixes: Path = DEFAULT_FIXES,
        manager: Any = None,
        simulate: bool = False,
        runner: Runner | None = None,
        sdrdsp_dir: Path | None = None,
        python: str | None = None,
    ):
        self.hc = hc
        self.data_dir = Path(data_dir)
        self.fixes = fixes
        self.manager = manager
        self.simulate = simulate
        self.runner = runner
        self.prefix = [
            "env",
            f"PYTHONPATH={sdrdsp_dir or sdrdsp_jobs.default_repo_dir()}",
            python or sdrdsp_jobs.default_python(),
            "-m",
            "sdrdsp",
            "tdoa",
        ]
        self.runs = 0
        self.last_error: str | None = None
        self.last_run: float | None = None
        self._lock = threading.Lock()  # one run at a time
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- radios --------------------------------------------------------------
    def local_devices(self, nodes: list[dict]) -> list[str]:
        """Keys of the radios (the PC's and edge nodes') that the nodes file uses."""
        if self.manager is None:
            return []
        keys = []
        for r in self.manager.resolved.values():
            dev = r.device
            if dev is None or not dev.serial:
                continue
            if any(f"serial={dev.serial}" in n["device"] for n in nodes):
                keys.append(dev.key)
        return keys

    def _take(self, keys: list[str]) -> None:
        taken = []
        try:
            for k in keys:
                self.manager.leases.acquire(k, OWNER)
                taken.append(k)
        except DeviceBusy as exc:
            for k in taken:
                self.manager.leases.release(k, OWNER)
            raise RuntimeError(f"radio busy: {exc}") from None

    def _give(self, keys: list[str]) -> None:
        for k in keys:
            self.manager.leases.release(k, OWNER)

    # -- one run -------------------------------------------------------------
    def run(self) -> dict:
        """Record, locate, log. Returns the fix, or {"error": ...}."""
        if not self._lock.acquire(blocking=False):
            return {"error": "a run is already in progress"}
        try:
            return self._run()
        finally:
            self._lock.release()

    def _run(self) -> dict:
        runner = self.runner or bench.run
        stamp = time.strftime("%Y%m%d-%H%M%S")
        folder = self.data_dir / "tdoa" / f"{stamp}-{self.runs:04d}"
        self.last_run = time.time()
        try:
            nodes = read_nodes(self.hc.nodes)["nodes"]
        except (OSError, tomllib.TOMLDecodeError) as exc:
            return self._fail(f"nodes file {self.hc.nodes}: {exc}")
        if self.simulate:
            lat, lon = simulated_target(nodes, self.runs)
            record = [
                *self.prefix,
                "simulate",
                str(self.hc.nodes),
                str(folder),
                "--rate",
                f"{self.hc.rate:.0f}",
                "--seconds",
                f"{min(self.hc.seconds, 0.3):g}",
                "--target",
                f"{lat:.6f},{lon:.6f}",
                "--seed",
                str(self.runs),
            ]
            keys: list[str] = []
        else:
            record = [
                *self.prefix,
                "capture",
                str(self.hc.nodes),
                str(folder),
                f"{self.hc.freq:.0f}",
                "--rate",
                f"{self.hc.rate:.0f}",
                "--seconds",
                f"{self.hc.seconds:g}",
            ]
            if self.hc.gain is not None:
                record += ["--gain", f"{self.hc.gain:g}"]
            keys = self.local_devices(nodes)
        self.runs += 1
        try:
            if keys:
                self._take(keys)
            try:
                code, out = runner(record, self.hc.seconds + 60)
            finally:
                if keys:
                    self._give(keys)
            if code != 0:
                return self._fail(_tail(out, f"recording failed (exit {code})"))
            code, out = runner([*self.prefix, "locate", str(self.hc.nodes), str(folder)], 120)
            fix = _json_event(out, "tdoa")
            if code != 0 or fix is None:
                return self._fail(_tail(out, f"locate failed (exit {code})"))
        except RuntimeError as exc:
            return self._fail(str(exc))
        finally:
            if not self.hc.keep_recordings:
                _drop_iq(folder)
        fix["run"] = folder.name
        fix.setdefault("time", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))
        entry = summary(fix)
        append_fix(self.fixes, entry)
        self.last_error = None
        if self.manager is not None:
            self.manager.publish(
                "tdoa",
                {
                    "text": f"TDOA fix {entry['lat']:.5f}, {entry['lon']:.5f} "
                    f"(+-{(entry.get('ellipse_m') or [0])[0]:.0f} m)",
                    **entry,
                },
            )
        return entry

    def _fail(self, why: str) -> dict:
        self.last_error = why
        return {"error": why}

    # -- hunt mode -----------------------------------------------------------
    @property
    def hunting(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self.hunting:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="tdoa-hunt", daemon=True)
        self._thread.start()

    def stop(self, wait: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(wait)
        self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            self.run()
            self._stop.wait(max(0.0, self.hc.every - (time.monotonic() - t0)))

    def status(self) -> dict:
        return {
            "hunting": self.hunting,
            "every": self.hc.every,
            "freq": self.hc.freq,
            "runs": self.runs,
            "last_run": self.last_run,
            "last_error": self.last_error,
            "simulate": self.simulate,
        }


def _json_event(output: str, event: str) -> dict | None:
    for line in reversed(output.splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get("event") == event:
                return d
    return None


def _tail(output: str, default: str) -> str:
    lines = [ln for ln in output.strip().splitlines() if ln.strip()]
    return lines[-1] if lines else default


def _drop_iq(folder: Path) -> None:
    """Keep the map, the GeoJSON and the metadata; drop the bulky samples."""
    if not folder.is_dir():
        return
    for f in folder.glob("*.sigmf-data"):
        f.unlink(missing_ok=True)
    if not any(folder.iterdir()):
        shutil.rmtree(folder, ignore_errors=True)


# --------------------------------------------------------------------- CLI


def _hunter(args, out) -> Hunter | None:
    conf = cfg.load(args.config)
    hc = parse(conf.sections.get("tdoa"))
    if hc is None:
        out.write("error: no `tdoa:` section in the stations file (see docs/tdoa.md)\n")
        return None
    return Hunter(
        hc,
        data_dir=Path(args.data_dir),
        fixes=Path(args.fixes),
        simulate=args.simulate is not None,
    )


def _line(fix: dict) -> str:
    if "error" in fix:
        return f"error: {fix['error']}"
    ell = fix.get("ellipse_m") or [None]
    extra = f", {fix['error_m']} m from the truth" if "error_m" in fix else ""
    amb = ", AMBIGUOUS" if fix.get("ambiguous") else ""
    size = f"+-{ell[0]:.0f} m" if ell[0] is not None else "no ellipse"
    return f"{fix.get('time', '')}  {fix['lat']:.5f}, {fix['lon']:.5f}  {size}{amb}{extra}"


def cmd_tdoa(args, out) -> int:
    try:
        if args.tdoa_cmd == "fixes":
            fixes = read_fixes(Path(args.fixes), args.last)
            if args.json:
                out.write(json.dumps(fixes, indent=2) + "\n")
            else:
                out.write("\n".join(_line(f) for f in fixes) + "\n" if fixes else "No fixes yet.\n")
            return 0
        hunter = _hunter(args, out)
        if hunter is None:
            return 2
        count = 1 if args.tdoa_cmd == "run" else args.count
        out.write(
            f"Locating on {format_hz(hunter.hc.freq)} with {hunter.hc.nodes}"
            + (f", {count} runs {hunter.hc.every:g} s apart" if count > 1 else "")
            + "...\n"
        )
        failed = 0
        for i in range(count):
            t0 = time.monotonic()
            fix = hunter.run()
            out.write(_line(fix) + "\n")
            failed += "error" in fix
            if i < count - 1:
                time.sleep(max(0.0, hunter.hc.every - (time.monotonic() - t0)))
        return 1 if failed == count else 0
    except (cfg.ConfigError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 2


def add_commands(sub) -> None:
    p = sub.add_parser("tdoa", help="locate a transmitter from several nodes (hunt mode)")
    p.add_argument("--fixes", default=str(DEFAULT_FIXES), help="fixes log (JSON lines)")
    p.add_argument("--data-dir", default="/srv/sdr", help="recordings go in <data-dir>/tdoa")
    tsub = p.add_subparsers(dest="tdoa_cmd", required=True)
    tsub.add_parser("run", help="record on every node and locate once").set_defaults(func=cmd_tdoa)
    h = tsub.add_parser("hunt", help="locate again and again, `every` seconds apart")
    h.add_argument("--count", type=int, default=10)
    h.set_defaults(func=cmd_tdoa)
    f = tsub.add_parser("fixes", help="the latest fixes")
    f.add_argument("--last", type=int, default=20)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=cmd_tdoa)


# --------------------------------------------------------------- dashboard


def make_extension(args, config, manager):
    from fastapi import HTTPException

    from .extensions import Extension

    hc = parse(config.sections.get("tdoa"))
    if hc is None:
        return None
    fixes = Path(getattr(args, "tdoa_fixes", None) or DEFAULT_FIXES)
    hunter = Hunter(
        hc,
        data_dir=manager.settings.data_dir,
        fixes=fixes,
        manager=manager,
        simulate=getattr(args, "simulate", None) is not None,
    )

    class Tdoa(Extension):
        name = "tdoa"
        script = "tdoa.js"

        def __init__(self):
            self.hunter = hunter

        def start(self):
            if hc.hunt:
                hunter.start()

        def stop(self):
            hunter.stop()

        def routes(self, app):
            @app.get("/api/tdoa")
            def tdoa(last: int = 200):
                try:
                    places = read_nodes(hc.nodes)
                except (OSError, tomllib.TOMLDecodeError) as exc:
                    places = {"nodes": [], "references": [], "error": str(exc)}
                for n in places["nodes"]:
                    n.pop("device", None)
                return {
                    **hunter.status(),
                    **places,
                    "fixes": read_fixes(fixes, max(1, min(last, 2000))),
                }

            @app.post("/api/tdoa/hunt")
            def hunt(on: bool = True):
                hunter.start() if on else hunter.stop()
                return hunter.status()

            @app.post("/api/tdoa/run")
            def run_once():
                if hunter.hunting:
                    raise HTTPException(409, "hunt mode is on: it makes the runs")
                threading.Thread(target=hunter.run, name="tdoa-run", daemon=True).start()
                return {"started": True}

        def status(self):
            return {"hunting": hunter.hunting, "runs": hunter.runs}

    return Tdoa()


def add_serve_args(parser) -> None:
    parser.add_argument("--tdoa-fixes", default=str(DEFAULT_FIXES), help="TDOA fixes log")

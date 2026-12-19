"""Which clock each radio runs from, and what the GPSDO says. Read only.

For every HackRF, Airspy R2 and bladeRF the answer is one of:

    external   on the external reference (10 MHz from the GPSDO, or a bladeRF 1
               tamer listening to it)
    present    a reference signal is on the input, but the radio does not use
               it yet (a HackRF switches at its next stream start, an Airspy
               only at power-up)
    lost       set up for the reference, but no signal now (an Airspy that
               booted on it, a bladeRF 2.0 micro whose PLL lost lock)
    crystal    on its own crystal
    unknown    with the reason: the radio is in use, the tool is missing, ...

How each one is read (all through the vendors' read-only tools, see
firmware.probe_clocks and docs/clock-reference.md for the limits):

    HackRF      hackrf_clock -i: is a clock signal on CLKIN now
    Airspy R2   airspy_si5351c: which input the PLLs use, and a signal now
    bladeRF 1   bladeRF-cli -e "print vctcxo_tamer"
    bladeRF 2   bladeRF-cli -e "print clock_ref" -e "print clock_sel"

A radio a program streams from cannot be opened by these tools, so the last
reading of each radio is kept (CACHE, newest per radio) and shown with its
time while the radio is busy. Each reading is compared with the stations
file's `clock:` for that radio.

GPSDO information (gpsd, kernel PPS, known USB devices) comes from gpsdo.py.

    sdrbox clock                     probe idle radios, then report
    sdrbox clock --cached            report the last readings, open nothing
    GET  /api/clock                  last readings, GPSDO status (opens no radio)
    POST /api/clock/probe            probe the idle configured radios now
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import firmware as fw
from . import gpsdo
from .extensions import Extension
from .paths import native

STATES = {
    "external": "on the external reference",
    "present": "reference signal present, not in use yet",
    "lost": "set up for the reference, but no signal now",
    "crystal": "on its own crystal",
    "unknown": "unknown",
}
# Radios with a reference input (config.EXTERNAL_CLOCK_DRIVERS).
REF_KINDS = ("hackrf", "airspy", "bladerf")

CACHE_ENV = "SDRBOX_CLOCKREF_CACHE"
SYSTEM_CACHE = "/var/lib/sdrbox/clockref.json"
MAX_CACHE_BYTES = 256 * 1024
MAX_CACHE_ENTRIES = 64
GPSD_EVERY = 10.0  # seconds the dashboard reuses one gpsd reading
HEALTH_MAX_AGE = 7 * 86400  # older readings are not judged by the health check
OWNER = "clock reference probe"

LIMITS = {
    "hackrf": (
        "hackrf_clock -i reads whether a clock signal is on CLKIN now. The HackRF picks "
        "CLKIN or its crystal each time a stream starts, and the tool cannot open a radio "
        "that is streaming, so sdrbox cannot read which one a running stream took. With a "
        "PortaPack, its own reference oscillator also counts as a signal on CLKIN; the "
        "PortaPack screen shows EXT, PPK or HRF while a stream runs."
    ),
    "airspy": (
        "airspy_si5351c reads the clock chip: which input the PLLs use (chosen once, at "
        "power-up) and whether a signal is on the clock input now. Not readable while a "
        "program streams. The Airspy Mini has no clock input."
    ),
    "bladerf": (
        "bladeRF-cli print reads the bladeRF 1 tamer mode (no lock flag exists) or the "
        "bladeRF 2.0 micro REFIN/ADF4002 lock and clock input. Needs a loaded FPGA; not "
        "readable while a program streams. sdrbox never changes these settings."
    ),
    "gpsd": (
        "Fix, satellites and PPS of the GNSS receiver gpsd uses. That is the GPSDO's own "
        "receiver only if gpsd talks to the GPSDO; it says nothing about the 10 MHz cable."
    ),
    "usb": "Leo Bodnar (1dd2) and u-blox (1546) USB devices: presence only, lock not read.",
}


def norm_serial(serial: str) -> str:
    return (serial or "").strip().lower().removeprefix("0x").lstrip("0")


def same_serial(a: str, b: str) -> bool:
    """A stations file may hold the end of a serial number (firmware._same_serial)."""
    a, b = norm_serial(a), norm_serial(b)
    return bool(a) and bool(b) and (a.endswith(b) or b.endswith(a))


def agreement(
    config_clock: str,
    kind: str,
    state: str,
    mayhem: bool | None = None,
    label: str = "the radio",
) -> tuple[bool | None, str]:
    """Does what the radio runs from match `clock:`? (True/False/None = cannot tell, why)."""
    hackrf = kind == "hackrf"
    portapack = hackrf and bool(mayhem)
    if config_clock == "external":
        if state == "external":
            return True, f"is set to `clock: external` and {label} runs on the reference"
        if state == "present" and portapack:
            return None, (
                "is set to `clock: external`; a signal is on CLKIN, but with a PortaPack it "
                "can be the PortaPack's own oscillator: the screen shows EXT for the 10 MHz"
            )
        if state == "present" and hackrf:
            return True, (
                f"is set to `clock: external` and {label} has the reference on CLKIN "
                "(used from its next stream start)"
            )
        if state == "present":
            return False, (
                f"is set to `clock: external`, but {label} chose its clock at power-up, "
                "before the reference was there: unplug and replug its USB"
            )
        if state == "lost":
            return False, f"is set to `clock: external`, but {label} has no reference signal now"
        if state == "crystal":
            return False, f"is set to `clock: external`, but {label} is on its own crystal"
        return None, ""
    if state == "external":
        return False, (
            f"says `clock: internal`, but {label} runs on the external reference: "
            "set `clock: external` (a ppm correction would be applied on top of it)"
        )
    if state == "present" and hackrf and not portapack:
        return False, (
            f"says `clock: internal`, but {label} has a reference on CLKIN and switches to "
            "it at its next stream start: set `clock: external`, or unplug the cable"
        )
    if state == "present" and portapack:
        return None, (
            "says `clock: internal`; a signal is on CLKIN: the PortaPack's own oscillator "
            "or a 10 MHz reference (the screen shows PPK or EXT while a stream runs)"
        )
    if state == "lost":
        return (
            False,
            f"{label} booted on a reference that is gone: replug it or reconnect the GPSDO",
        )
    if state in ("crystal", "present"):
        return True, "runs on its own crystal, as `clock: internal` says"
    return None, ""


def when_text(ts: float | None, now: float) -> str:
    if not ts:
        return "never"
    t = time.localtime(ts)
    if time.strftime("%Y-%m-%d", t) == time.strftime("%Y-%m-%d", time.localtime(now)):
        return time.strftime("%H:%M:%S", t)
    return time.strftime("%Y-%m-%d %H:%M", t)


@dataclass
class Reading:
    kind: str
    serial: str
    board: str = ""
    state: str = "unknown"
    detail: str = ""
    checked: float | None = None  # when the radio answered (Unix time)
    live: bool = False  # read just now; False: the last reading, from the cache
    why_old: str = ""  # why it could not be read now
    users: list[str] = field(default_factory=list)
    mayhem: bool | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{norm_serial(self.serial)}"

    @property
    def label(self) -> str:
        board = self.board or self.kind
        return f"{board} {self.serial[-8:]}" if self.serial else board

    def to_dict(self, now: float) -> dict:
        return {
            "kind": self.kind,
            "serial": self.serial,
            "board": self.board,
            "label": self.label,
            "state": self.state,
            "state_text": STATES.get(self.state, self.state),
            "detail": self.detail,
            "checked": self.checked,
            "checked_text": when_text(self.checked, now),
            "age_s": round(now - self.checked, 1) if self.checked else None,
            "live": self.live,
            "why_old": self.why_old,
            "in_use_by": list(self.users),
        }

    def line(self, now: float) -> str:
        head = f"{self.label}: {STATES.get(self.state, self.state)}"
        if self.live:
            head += f" (read {when_text(self.checked, now)})"
        elif self.checked:
            head += f" (last known, read {when_text(self.checked, now)}; now {self.why_old})"
        elif self.why_old:
            head += f" ({self.why_old})"
        return head + (f"\n    {self.detail}" if self.detail else "")


# ---------------------------------------------------------------- the cache


def cache_paths(env: dict | None = None) -> list[Path]:
    """Where readings are kept: the box's file first, then the user's own."""
    env = os.environ if env is None else env
    if env.get(CACHE_ENV):
        return [Path(env[CACHE_ENV])]
    user = Path(env.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sdrbox" / "clockref.json"
    return [native(SYSTEM_CACHE), user]


def _valid(entry: Any) -> dict | None:
    if not isinstance(entry, dict):
        return None
    kind, serial, state = entry.get("kind"), entry.get("serial"), entry.get("state")
    checked = entry.get("checked")
    if kind not in REF_KINDS or not isinstance(serial, str) or state not in STATES:
        return None
    if isinstance(checked, bool) or not isinstance(checked, int | float) or checked <= 0:
        return None
    return {
        "kind": kind,
        "serial": serial[:64],
        "board": str(entry.get("board") or "")[:64],
        "state": state,
        "detail": str(entry.get("detail") or "")[:400],
        "checked": float(checked),
        "mayhem": entry.get("mayhem") if isinstance(entry.get("mayhem"), bool) else None,
    }


class Cache:
    """The last reading of each radio, newest per radio across the files."""

    def __init__(self, paths: list[Path] | None = None) -> None:
        self.paths = cache_paths() if paths is None else paths
        self._lock = threading.Lock()

    def load(self) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for path in self.paths:
            try:
                with path.open("rb") as fh:
                    raw = fh.read(MAX_CACHE_BYTES + 1)
            except OSError:
                continue
            if len(raw) > MAX_CACHE_BYTES:
                continue  # not a file sdrbox wrote
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                continue
            entries = data.get("radios") if isinstance(data, dict) else None
            for entry in entries if isinstance(entries, list) else []:
                e = _valid(entry)
                if e is None:
                    continue
                key = f"{e['kind']}:{norm_serial(e['serial'])}"
                if key not in out or out[key]["checked"] < e["checked"]:
                    out[key] = e
        return out

    def find(self, kind: str, serial: str) -> dict | None:
        """The newest reading of this radio; a short serial matches its end."""
        hits = [
            e
            for e in self.load().values()
            if e["kind"] == kind and (same_serial(e["serial"], serial) if serial else True)
        ]
        if not serial and len(hits) > 1:
            return None  # which one? a stations file without serial must not guess
        return max(hits, key=lambda e: e["checked"], default=None)

    def save(self, readings: Iterable[Reading]) -> Path | None:
        """Add the live readings. Returns the file written, None when none could be."""
        fresh = [r for r in readings if r.live and r.state in STATES and r.checked]
        if not fresh:
            return None
        with self._lock:
            entries = self.load()
            for r in fresh:
                entries[r.key] = {
                    "kind": r.kind,
                    "serial": r.serial,
                    "board": r.board,
                    "state": r.state,
                    "detail": r.detail,
                    "checked": r.checked,
                    "mayhem": r.mayhem,
                }
            keep = sorted(entries.values(), key=lambda e: e["checked"], reverse=True)
            body = json.dumps({"radios": keep[:MAX_CACHE_ENTRIES]}, indent=1).encode()
            for path in self.paths:
                tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(body)
                    os.replace(tmp, path)
                except OSError:
                    with contextlib.suppress(OSError):
                        tmp.unlink()
                    continue
                with contextlib.suppress(OSError):
                    path.chmod(0o664)  # the service and `sudo sdrbox` share it
                return path
        return None


# ---------------------------------------------------------------- readings


def _why_unread(r: fw.Radio) -> str:
    if r.users:
        return "radio in use by " + ", ".join(r.users)
    if r.kind == "bladerf" and not r.firmware:
        return "bladeRF-cli could not open it (in use, or no access)"
    if r.clock_state == "unknown":
        return r.clock or "could not be read"
    tool = {"hackrf": "hackrf_clock", "airspy": "airspy_si5351c", "bladerf": "bladeRF-cli"}
    return f"{tool.get(r.kind, 'the vendor tool')} is not installed"


def readings_from(radios: list[fw.Radio], cache: Cache, now: float) -> list[Reading]:
    """One reading per radio with a reference input: live when probed, else cached."""
    out = []
    for r in radios:
        if r.kind not in REF_KINDS or (r.kind == "airspy" and r.board == "Airspy Mini"):
            continue
        base = Reading(kind=r.kind, serial=r.serial, board=r.board, mayhem=r.mayhem)
        base.users = list(r.users)
        if r.clock_state and r.clock_state != "unknown":
            base.state, base.detail, base.checked, base.live = r.clock_state, r.clock, now, True
            out.append(base)
            continue
        base.why_old = _why_unread(r)
        old = cache.find(r.kind, r.serial) if r.serial else None
        if old:
            base.state, base.detail, base.checked = old["state"], old["detail"], old["checked"]
            base.board = base.board or old["board"]
            base.mayhem = base.mayhem if base.mayhem is not None else old["mayhem"]
        out.append(base)
    return out


def cached_readings(cache: Cache, why: str = "not probed (--cached)") -> list[Reading]:
    return [
        Reading(
            kind=e["kind"],
            serial=e["serial"],
            board=e["board"],
            state=e["state"],
            detail=e["detail"],
            checked=e["checked"],
            why_old=why,
            mayhem=e["mayhem"],
        )
        for e in sorted(cache.load().values(), key=lambda e: (e["kind"], e["serial"]))
    ]


def match_devices(readings: list[Reading], devices: dict[str, Any]) -> list[dict]:
    """Each configured radio with a reference input, its reading and the agreement."""
    out = []
    for name, spec in devices.items():
        driver = spec.match.get("driver", "")
        if driver not in REF_KINDS:
            continue
        serial = spec.match.get("serial", "")
        hits = [
            r
            for r in readings
            if r.kind == driver and (not serial or same_serial(serial, r.serial))
        ]
        hit = hits[0] if len(hits) == 1 else None
        agrees, note = (None, "")
        if hit is not None:
            agrees, note = agreement(spec.clock, hit.kind, hit.state, hit.mayhem, hit.label)
        elif len(hits) > 1:
            note = f"several {driver} radios and no serial in the stations file: which one?"
        else:
            note = "no reading of this radio yet"
        out.append(
            {
                "name": name,
                "driver": driver,
                "clock": spec.clock,
                "radio": hit.key if hit else None,
                "state": hit.state if hit else "unknown",
                "agrees": agrees,
                "note": note,
            }
        )
    return out


def gnss_info(
    target: gpsdo.GpsdTarget,
    reader: Callable[[gpsdo.GpsdTarget], dict] = gpsdo.read_gpsd,
    sysfs: Path = gpsdo.SYSFS_USB,
    pps_root: Path = gpsdo.SYSFS_PPS,
) -> dict:
    return {
        "gpsd": reader(target),
        "pps": gpsdo.kernel_pps(pps_root),
        "usb": gpsdo.usb_gnss(sysfs),
    }


def report(readings: list[Reading], devices: list[dict], gnss: dict, now: float) -> dict:
    radios = [r.to_dict(now) | {"key": r.key} for r in readings]
    by_key = {r["key"]: r for r in radios}
    return {
        "radios": radios,
        # each configured radio with its reading, for the dashboard's table
        "devices": [d | {"reading": by_key.get(d["radio"] or "")} for d in devices],
        **gnss,
        "limits": LIMITS,
        "now": now,
    }


def write_text(rep: dict, readings: list[Reading], out, notes: Iterable[str] = ()) -> None:
    now = rep["now"]
    out.write("Radios with a reference input\n")
    if not readings:
        out.write("  none found (HackRF, Airspy R2, bladeRF)\n")
    for r in readings:
        out.write("  " + r.line(now).replace("\n", "\n  ") + "\n")
    for d in rep["devices"]:
        verdict = {True: "agrees", False: "DISAGREES", None: "cannot tell"}[d["agrees"]]
        out.write(f"  stations file: {d['name']} clock: {d['clock']} -> {verdict}")
        out.write(f": {d['note']}\n" if d["note"] else "\n")
    out.write("GPSDO and GNSS\n")
    for line in gpsdo.summary(rep["gpsd"], rep["pps"], rep["usb"]):
        out.write(f"  {line}\n")
    if not rep["pps"] and not rep["usb"]:
        out.write("  no kernel PPS source, no Leo Bodnar or u-blox USB device\n")
    for n in notes:
        out.write(f"note: {n}\n")
    out.write(
        "Limits: each radio is read only while no program streams from it; "
        "docs/clock-reference.md lists what each reading can and cannot tell.\n"
    )


# ---------------------------------------------------------------- command


def _load_config(path: str | None):
    from . import config as cfg

    p = Path(path) if path else Path(cfg.DEFAULT_PATH)
    if not p.exists():
        return None, ""
    try:
        return cfg.load(p), ""
    except Exception as exc:  # `sdrbox check` reports the details
        return None, f"stations file not used: {exc}"


def _target(args, conf) -> tuple[gpsdo.GpsdTarget, str]:
    if getattr(args, "no_gpsd", False):
        return gpsdo.GpsdTarget(enabled=False), ""
    try:
        if getattr(args, "gpsd", None):
            return gpsdo.parse(args.gpsd), ""
        return gpsdo.parse(conf.sections.get("gpsd") if conf else None), ""
    except ValueError as exc:
        return gpsdo.GpsdTarget(enabled=False), str(exc)


def cmd_clock(
    args,
    out,
    runner: fw.Runner = fw.run,
    sysfs: Path = fw.SYSFS_USB,
    proc: Path = fw.PROC,
    gpsd_reader: Callable[[gpsdo.GpsdTarget], dict] = gpsdo.read_gpsd,
    pps_root: Path = gpsdo.SYSFS_PPS,
    cache: Cache | None = None,
    now: Callable[[], float] = time.time,
) -> int:
    cache = cache or Cache()
    conf, problem = _load_config(getattr(args, "config", None))
    notes = [problem] if problem else []
    target, bad = _target(args, conf)
    if bad:
        notes.append(bad)
    if args.cached:
        readings = cached_readings(cache)
    else:
        radios, found = fw.detect(runner, sysfs, proc)
        notes.extend(found)
        fw.probe_clocks(radios, runner)
        readings = readings_from(radios, cache, now())
        cache.save(readings)
    devices = match_devices(readings, conf.devices if conf else {})
    rep = report(readings, devices, gnss_info(target, gpsd_reader, sysfs, pps_root), now())
    if args.json:
        out.write(json.dumps(rep | {"notes": notes}, indent=2) + "\n")
    else:
        write_text(rep, readings, out, notes)
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser(
        "clock",
        help="which reference clock each radio runs from, and the GPSDO's state (read only)",
    )
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--cached",
        action="store_true",
        help="show the last reading of each radio and open none",
    )
    p.add_argument("--config", help="stations file (default /etc/sdrbox/stations.yaml)")
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--gpsd", metavar="HOST:PORT", help="gpsd to ask (default from the stations file)"
    )
    g.add_argument("--no-gpsd", action="store_true", help="do not connect to gpsd")
    p.set_defaults(func=lambda args, out: cmd_clock(args, out))


# ---------------------------------------------------------------- dashboard


class ClockError(Exception):
    def __init__(self, detail: str, status: int = 409) -> None:
        super().__init__(detail)
        self.detail = detail
        self.status = status


class ClockExtension(Extension):
    name = "clock"
    script = "clockref.js"
    page = "spectrum"

    def __init__(
        self,
        manager: Any,
        target: gpsdo.GpsdTarget,
        *,
        cache: Cache | None = None,
        simulated: bool | None = None,
        runner: fw.Runner = fw.run,
        detect: Callable[..., tuple[list[fw.Radio], list[str]]] = fw.detect,
        gpsd_reader: Callable[[gpsdo.GpsdTarget], dict] = gpsdo.read_gpsd,
        sysfs: Path = gpsdo.SYSFS_USB,
        pps_root: Path = gpsdo.SYSFS_PPS,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.manager = manager
        self.target = target
        self.cache = cache or Cache()
        self.simulated = simulated
        self.runner = runner
        self.detect = detect
        self.gpsd_reader = gpsd_reader
        self.sysfs = sysfs
        self.pps_root = pps_root
        self.now = now
        self._gnss: tuple[float, dict] | None = None
        self._gnss_lock = threading.Lock()  # one gpsd connection at a time
        self._probe_lock = threading.Lock()  # one probe at a time
        self._leased: set[str] = set()
        self._given_up: set[str] = set()
        self._state_lock = threading.Lock()
        self.last_probe: float | None = None

    # -- wiring ----------------------------------------------------------------
    def attach(self, manager: Any) -> None:
        self.manager = manager
        preempt = getattr(manager, "preempt", None)
        if preempt is not None:
            preempt.append(self.give_way)
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.health)

    def is_simulated(self) -> bool:
        if self.simulated is not None:
            return self.simulated
        from .inventory import SimulatedBackend

        return bool(getattr(self.manager.settings, "demo", False)) or isinstance(
            getattr(self.manager, "backend", None), SimulatedBackend
        )

    def give_way(self, device_key: str, why: str = "") -> None:
        """A station starts on a radio being probed: hand the lease back now."""
        with self._state_lock:
            if device_key not in self._leased:
                return
            self._given_up.add(device_key)
            self._leased.discard(device_key)
        self.manager.leases.release(device_key, OWNER)

    # -- what the dashboard shows ----------------------------------------------
    def _radios(self) -> list[tuple[str, Any]]:
        out = []
        for name, r in sorted(self.manager.resolved.items()):
            driver = r.spec.match.get("driver", "")
            if driver in REF_KINDS:
                out.append((name, r))
        return out

    def _busy(self, r: Any) -> str:
        dev = r.device
        if dev is None:
            return r.problem or "not connected"
        jobs = self.manager.supervisor.active_on(dev.key)
        if jobs:
            return f"in use by station {jobs[0].name}"
        holder = self.manager.leases.holder(dev.key)
        if holder and holder != OWNER:
            return f"held by {holder}"
        if dev.get("in_use"):
            return "open in another program"
        return ""

    def gnss(self) -> dict:
        with self._gnss_lock:
            t = self.now()
            if self._gnss is None or t - self._gnss[0] >= GPSD_EVERY:
                info = gnss_info(self.target, self.gpsd_reader, self.sysfs, self.pps_root)
                self._gnss = (self.now(), info)
            return self._gnss[1]

    def view(self) -> dict:
        now = self.now()
        sim = self.is_simulated()
        readings = []
        for _name, r in self._radios():
            serial = r.device.serial if r.device else r.spec.match.get("serial", "")
            reading = Reading(kind=r.spec.match["driver"], serial=serial)
            busy = self._busy(r)
            if sim:
                reading.why_old = "simulated radio: nothing is read"
            else:
                old = self.cache.find(reading.kind, serial) if serial else None
                if old:
                    reading.state, reading.detail = old["state"], old["detail"]
                    reading.checked, reading.mayhem = old["checked"], old["mayhem"]
                    reading.board = old["board"]
                reading.why_old = busy or ("idle: Probe reads it now" if old else "not read yet")
                reading.users = [busy] if busy else []
            readings.append(reading)
        devices = match_devices(readings, {n: r.spec for n, r in self._radios()})
        rep = report(readings, devices, self.gnss(), now)
        rep["simulated"] = sim
        rep["last_probe"] = self.last_probe
        rep["probing"] = self._probe_lock.locked()
        return rep

    # -- probing ---------------------------------------------------------------
    def probe(self) -> dict:
        if self.is_simulated():
            raise ClockError("simulated radios: there is nothing to probe")
        if not self._probe_lock.acquire(blocking=False):
            raise ClockError("a probe is already running")
        try:
            self._probe_idle()
        finally:
            self._probe_lock.release()
        return self.view()

    def _probe_idle(self) -> None:
        from .leases import DeviceBusy

        wanted: dict[str, Any] = {}
        for _, r in self._radios():
            if r.device is None or self._busy(r):
                continue
            try:
                self.manager.leases.acquire(r.device.key, OWNER)
            except DeviceBusy:
                continue
            with self._state_lock:
                self._leased.add(r.device.key)
            wanted[r.device.key] = r.device
        try:
            if not wanted:
                return
            radios, _ = self.detect(self.runner)
            probed = []
            for radio in radios:
                key = next(
                    (
                        k
                        for k, d in wanted.items()
                        if d.driver == radio.kind and same_serial(d.serial, radio.serial)
                    ),
                    None,
                )
                if key is None:
                    continue  # not ours to open: a station's radio, or not configured
                with self._state_lock:
                    if key in self._given_up:
                        continue  # a station took it while we were busy
                fw.probe_clocks([radio], self.runner)
                probed.append(radio)
            self.cache.save(readings_from(probed, self.cache, self.now()))
            self.last_probe = self.now()
        finally:
            with self._state_lock:
                mine = set(self._leased)
                self._leased.clear()
                self._given_up.clear()
            for key in mine:
                self.manager.leases.release(key, OWNER)

    # -- health ----------------------------------------------------------------
    def health(self) -> list:
        from .health import Result

        if self.is_simulated():
            return []
        out = []
        now = self.now()
        for name, r in self._radios():
            serial = r.device.serial if r.device else r.spec.match.get("serial", "")
            old = self.cache.find(r.spec.match["driver"], serial) if serial else None
            if not old or now - old["checked"] > HEALTH_MAX_AGE:
                continue
            agrees, note = agreement(r.spec.clock, old["kind"], old["state"], old["mayhem"])
            if agrees is None:
                continue
            when = when_text(old["checked"], now)
            out.append(
                Result(name, "clock reference", "PASS" if agrees else "WARN", f"{note} ({when})")
            )
        return out

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        @app.get("/api/clock")
        def clock_view() -> dict:
            return self.view()

        @app.post("/api/clock/probe")
        def clock_probe() -> dict:
            try:
                return self.probe()
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None


def make_extension(args, config, manager) -> ClockExtension:
    try:
        target = gpsdo.parse(config.sections.get("gpsd") if config else None)
    except ValueError:
        target = gpsdo.GpsdTarget(enabled=False)  # `sdrbox check` already refused it
    return ClockExtension(manager, target)

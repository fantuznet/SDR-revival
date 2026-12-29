"""Read-only receiver probes and guarded Leo Bodnar GPSDO controls.

For every HackRF, Airspy R2 and bladeRF the answer is one of:

    external   external reference selected (on Classic, mode only, no lock indication)
    present    HackRF CLKIN detects a signal, or the Airspy input is live
               while its clock still runs from the crystal
    lost       set up for the reference, but no signal now (an Airspy that
               booted on it, a bladeRF 2.0 micro whose PLL lost lock)
    crystal    on its own crystal
    unknown    with the reason: the radio is in use, the tool is missing, ...

How each one is read (all through the vendors' read-only tools, see
firmware.probe_clocks and docs/clock-reference.md for the limits):

    HackRF      hackrf_clock -i: is a clock signal on CLKIN now
    Airspy R2   airspy_si5351c: which input the PLLs use, and a signal now
    bladeRF 1   bladeRF-cli -e "print vctcxo_tamer" -e "print smb_mode"
    bladeRF 2   bladeRF-cli -e "print clock_ref" -e "print clock_sel"

A radio a program streams from cannot be opened by these tools, so the last
reading of each radio is kept (CACHE, newest per radio) and shown with its
time while the radio is busy. A reading from before the radio was last plugged
in says nothing about now: it becomes `unknown`. Each reading is compared with
the stations file's `clock:` for that radio.

The dashboard also reads an idle HackRF or Airspy by itself, once after each
time it was plugged in (ClockExtension.watch_once), and when its panel is
opened and the last reading is over ten minutes old. A bladeRF needs a loaded
FPGA for that, so it is only read with Probe.

GPSDO information (gpsd, kernel PPS, known USB devices) comes from gpsdo.py.

    sdrbox clock                     probe idle radios, then report
    sdrbox clock --cached            report the last readings, open nothing
    GET  /api/clock                  last readings, GPSDO status (opens no radio)
    POST /api/clock/probe            probe the idle configured radios now
                                     (?stale=true: only those with an old reading)
    POST /api/gpsdo/telemetry        passive satellite sample or one receiver poll (--allow-edit)
    POST /api/gpsdo/settings         change a Leo Bodnar GPS clock's outputs (--allow-edit)
    POST /api/gpsdo/identify         blink one of its output LEDs (--allow-edit)
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from . import bodnar, clockproof, fileio, firmware_airspy, gpsdo, oscompat, qualification, usbport
from . import firmware as fw
from .extensions import Extension
from .inventory import NOT_ANSWERING, Device
from .leases import Lease
from .paths import native
from .processio import run_control

log = logging.getLogger(__name__)

STATES = {
    "external": "external reference selected",
    "present": "input signal present, source unconfirmed",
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
TELEMETRY_INTERVAL = 5.0  # seconds between interactive samples across all clocks
HEALTH_MAX_AGE = 7 * 86400  # older readings are not judged by the health check
OWNER = "clock reference probe"
PROBE_BUDGET = 60.0  # seconds for all vendor commands in one dashboard request
AUTO_KINDS = ("hackrf", "airspy")  # a bladeRF needs a loaded FPGA: Probe only
AUTO_EVERY = 10.0  # seconds between two looks at what is plugged in
AUTO_SETTLE = 20.0  # seconds a radio is on USB before it is read by itself
AUTO_TRIES = 2  # per plug-in, when the first reading fails
AUTO_MAX_AGE = 600.0  # opening the panel reads idle radios again after this long

LIMITS = {
    "hackrf": (
        "Stock HackRF selects at stream start. CLKIN can come from a PortaPack. "
        "Check Mayhem external TCXO detection and the EXT, PPK or HRF indicator. "
        "HackRF One shares CLKIN and P22 pin 2. Never drive both."
    ),
    "airspy": (
        "The R2 selects at power-up. Check PLL status after USB startup. "
        "If absent, check the USB kernel log before retrying. The Mini has no clock input."
    ),
    "bladerf": (
        "On bladeRF 1, J62 SMB input selects 38.4 MHz. Otherwise check the J71 tamer. "
        "Neither mode verifies signal or lock. The 2.0 micro reports REFIN/ADF4002 lock "
        "and clock input. The probe needs an idle radio with a loaded FPGA and reads only."
    ),
    "gpsd": (
        "Fix, satellites and PPS of the GNSS receiver gpsd uses. That is the GPSDO's own "
        "receiver only if gpsd talks to the GPSDO; it says nothing about the 10 MHz cable."
    ),
    "usb": (
        "See USB HID status for LBE-1418, Mini, LBE-1420, LBE-1421 and LBE-1423 clocks. "
        "The USB list shows presence only for other Leo Bodnar devices and u-blox receivers."
    ),
    "bodnar": (
        "The clock reports GPS and PLL lock separately from the receiver's fix. "
        "Output settings and configured feeds cannot verify 10 MHz at a radio."
    ),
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
    if hackrf and state == "present" and mayhem is None:
        return None, "CLKIN has a signal. Firmware unknown, so a PortaPack oscillator is possible."
    if config_clock == "external":
        if state == "external":
            return (
                True,
                f"is set to `clock: external` and {label} has an external reference selected",
            )
        if state == "present" and portapack:
            return None, (
                "is set to `clock: external`; a signal is on CLKIN, but with a PortaPack it "
                "can be the PortaPack's own oscillator: the screen shows EXT for the 10 MHz"
            )
        if state == "present" and hackrf:
            return True, (
                f"is set to `clock: external` and {label} detects a signal on CLKIN "
                "(expected at stream start, frequency and GPS lock unverified)"
            )
        if state == "present":
            return False, (
                f"is set to `clock: external`, but {label} chose its clock at power-up, "
                "and is still on its crystal. Verify the input levels before restarting USB"
            )
        if state == "lost":
            return False, f"is set to `clock: external`, but {label} has no reference signal now"
        if state == "crystal":
            return False, f"is set to `clock: external`, but {label} is on its own crystal"
        return None, ""
    if state == "external":
        return False, (
            f"says `clock: internal`, but {label} has an external reference selected: "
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
            f"{label} lost its startup reference. Check the source and input level",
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
    detail = str(entry.get("detail") or "")[:400]
    # Older Classic readings checked only the tamer and could misidentify J62 input.
    if kind == "bladerf" and detail.startswith("VCTCXO tamer "):
        return None
    return {
        "kind": kind,
        "serial": serial[:64],
        "board": str(entry.get("board") or "")[:64],
        "state": state,
        "detail": detail,
        "checked": float(checked),
        "mayhem": entry.get("mayhem") if isinstance(entry.get("mayhem"), bool) else None,
    }


class Cache:
    """The last reading of each radio, newest per radio across the files."""

    def __init__(self, paths: list[Path] | None = None) -> None:
        self.paths = cache_paths() if paths is None else paths
        self._lock = threading.Lock()

    def load(self) -> dict[str, dict]:
        return self._load(set())

    def _load(self, unreadable: set[Path]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for path in self.paths:
            try:
                data = fileio.read_json(path, maximum=MAX_CACHE_BYTES)
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                # A later save may still use the other cache, but it must
                # not replace readings that this merge could not include.
                unreadable.add(path)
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
        exact = [e for e in hits if norm_serial(e["serial"]) == norm_serial(serial)]
        if exact:
            return exact[0]
        return hits[0] if len(hits) == 1 else None

    def save(self, readings: Iterable[Reading]) -> Path | None:
        """Add the live readings. Returns the file written, None when none could be."""
        fresh = [r for r in readings if r.live and r.state in STATES and r.checked]
        if not fresh:
            return None
        with self._lock:
            unreadable: set[Path] = set()
            entries = self._load(unreadable)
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
                if path in unreadable:
                    continue
                tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    tmp.write_bytes(body)
                    fileio.replace(tmp, path)
                except OSError:
                    with contextlib.suppress(OSError):
                        tmp.unlink()
                    continue
                with contextlib.suppress(OSError):
                    path.chmod(0o664)  # the service and `sudo sdrbox` share it
                return path
        return None


# ---------------------------------------------------------------- readings


def plugged_in(usb: Iterable[dict], now: float) -> dict[str, float]:
    """When each radio on USB was plugged in (Unix time), by Reading.key.

    From the kernel's own counter, so a radio whose time is unknown (another
    system, a kernel without it) is left out.
    """
    out: dict[str, float] = {}
    for u in usb:
        ms = u.get("connected_ms") or ""
        serial = norm_serial(u["serial"].strip().lower().removeprefix("airspy sn:"))
        if serial and ms.isascii() and ms.isdigit():
            key = f"{u['kind']}:{serial}"
            out[key] = max(out.get(key, 0.0), now - int(ms) / 1000)
    return out


def forget_replugged(r: Reading, since: dict[str, float], now: float) -> bool:
    """Make a reading from before the last replug `unknown`, and say what it was.

    An Airspy picks its clock at power-up and a bladeRF loses its FPGA, so the
    old answer may be wrong, and cables are moved together with the radio.
    """
    plugged = since.get(r.key)
    if r.live or r.checked is None or plugged is None or r.checked >= plugged:
        return False
    was = STATES.get(r.state, r.state)
    r.detail = f"plugged in again at {when_text(plugged, now)}, after this reading ({was})"
    r.state = "unknown"
    return True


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
        if old and (r.kind != "airspy" or norm_serial(old["serial"]) == norm_serial(r.serial)):
            base.state, base.detail, base.checked = old["state"], old["detail"], old["checked"]
            base.board = base.board or old["board"]
            base.mayhem = base.mayhem if base.mayhem is not None else old["mayhem"]
            forget_replugged(base, plugged_in([r.usb] if r.usb else [], now), now)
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


def match_devices(
    readings: list[Reading], devices: dict[str, Any], *, cached_at: float | None = None
) -> list[dict]:
    """Compare each configured reference input with its reading.

    A cached view may reuse a recent Airspy reading. A failed live probe
    must keep that reading historical, even if it was taken seconds ago.
    """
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
        if (
            hit is not None
            and driver == "airspy"
            and not hit.live
            and (
                cached_at is None
                or hit.checked is None
                or not 0 <= cached_at - hit.checked <= AUTO_MAX_AGE
            )
        ):
            note = "No current verification."
        elif hit is not None:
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
    bodnar_reader: Callable[[], list[dict]] = bodnar.snapshot,
) -> dict:
    return {
        "gpsd": reader(target),
        "pps": gpsdo.kernel_pps(pps_root),
        "usb": gpsdo.usb_gnss(sysfs),
        "bodnar": bodnar_reader(),
    }


def _receiver_id(driver: str, serial: str) -> str | None:
    if driver != "airspy" or not serial:
        return None
    from .calibration import airspy_id

    return airspy_id(serial)


def add_proof(rows: list[dict], entries: list[dict], since: dict[str, float], now: float) -> None:
    """Join what each radio measured with the clock input it reported."""
    for d in rows:
        reading = d.get("reading") or {}
        state = reading.get("state", "unknown")
        if d["driver"] == "airspy":
            if d["agrees"] is None:
                state = "unknown"  # stale, skipped, busy or failed probe
            elif state == "present":
                # The R2 saw CLKIN after power-up but kept its crystal.
                state = "crystal"
        d["proof"] = clockproof.evidence(
            entries,
            d["name"],
            d["clock"],
            state,
            since.get(f"{d['driver']}:{norm_serial(reading.get('serial', ''))}"),
            now,
            receiver_id=_receiver_id(d["driver"], reading.get("serial", "")),
        )


def report(
    readings: list[Reading], devices: list[dict], gnss: dict, now: float, *, resolved: bool = False
) -> dict:
    radios = [r.to_dict(now) | {"key": r.key} for r in readings]
    if resolved:
        # Dashboard rows are already paired with the inventory. Serial numbers
        # alone are not unique across local receivers and remote nodes.
        pairs = zip(devices, radios, strict=True)
    else:
        by_key = {r["key"]: r for r in radios}
        pairs = ((d, by_key.get(d["radio"] or "")) for d in devices)
    return {
        "radios": radios,
        "devices": [d | {"reading": reading} for d, reading in pairs],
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
    out.write("Measured against a transmitter\n")
    for d in rep["devices"]:
        out.write(f"  {clockproof.line(d['name'], d.get('proof'))}\n")
    out.write("GPSDO and GNSS\n")
    for line in gpsdo.summary(rep["gpsd"], rep["pps"], rep["usb"]):
        out.write(f"  {line}\n")
    for line in bodnar.summary(
        rep.get("bodnar") or [], rep.get("gpsdo_feeds"), rep.get("gpsdo_serial", "")
    ):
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
    bodnar_reader: Callable[[], list[dict]] = bodnar.snapshot,
    calibration_log: Path | None = None,
    ask: Callable[[Path], bool | None] = usbport.answers,
) -> int:
    from . import calibration

    cache = cache or Cache()
    conf, problem = _load_config(getattr(args, "config", None))
    notes = [problem] if problem else []
    target, bad = _target(args, conf)
    if bad:
        notes.append(bad)
    usb = fw.usb_devices(sysfs)
    since = plugged_in(usb, now())
    for u in usb:
        # The vendors' tools do not list a radio that stands still.
        if not (u["busnum"] and u["devnum"]) or usbport.claimed(u["port"], sysfs):
            continue
        if ask(usbport.node(u["busnum"], u["devnum"])) is False:
            note = (
                f"{u['kind']} {u['serial'][-8:]} is on USB but does not answer. "
                "Check the kernel log and USB power. After a failed firmware write, "
                "contact the vendor before disconnecting"
            )
            if u["kind"] == "airspy":
                note += (
                    ". For an R2 with an external clock, check the loaded 10 MHz level "
                    "and whether the reference was stable at power-up"
                )
            notes.append(note)
    if args.cached:
        readings = cached_readings(cache)
        for r in readings:
            forget_replugged(r, since, now())
    else:
        radios, found = fw.detect(runner, sysfs, proc)
        notes.extend(found)
        fw.probe_clocks(radios, runner)
        readings = readings_from(radios, cache, now())
        cache.save(readings)
    devices = match_devices(
        readings, conf.devices if conf else {}, cached_at=now() if args.cached else None
    )
    rep = report(
        readings, devices, gnss_info(target, gpsd_reader, sysfs, pps_root, bodnar_reader), now()
    )
    entries = calibration.read(calibration_log or calibration.DEFAULT_LOG, recent=True)
    add_proof(rep["devices"], entries, since, now())
    try:
        clock_config = bodnar.parse_conf(conf.sections.get("gpsdo") if conf else None)
    except ValueError:
        clock_config = bodnar.GpsdoConf()  # `sdrbox check` reports it
    rep["gpsdo_feeds"] = clock_config.feeds
    rep["gpsdo_serial"] = clock_config.serial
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
    p.add_argument(
        "--config",
        default=argparse.SUPPRESS,
        help="stations file (default /etc/sdrbox/stations.yaml)",
    )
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


class _SkipProbe(Exception):
    """Leave the cached reading alone and show why this probe was skipped."""


def _selector(dev: Device, *, verified_usb: bool = False) -> str:
    # Device.serial is from the resolved inventory, not a stations-file suffix.
    if dev.remote or dev.get("node"):
        raise _SkipProbe("remote radio: probe it on its own box")
    raw = dev.serial.lower().removeprefix("0x")
    # SoapyAirspy prints hex without leading zeros. Only restore them when
    # a unique USB serial confirms the entire numeric value, never a suffix.
    if dev.driver == "airspy" and verified_usb and re.fullmatch(r"[0-9a-f]{1,15}", raw):
        raw = raw.zfill(16)
    if (
        not dev.selectable_by_serial
        or not norm_serial(raw)
        or not re.fullmatch(r"[0-9a-f]{16}|[0-9a-f]{32}", raw)
    ):
        raise _SkipProbe("no unambiguous hardware serial")
    if dev.driver == "airspy":
        if len(raw) != 16:
            raise _SkipProbe("invalid Airspy serial")
        return "0x" + raw  # airspy tools read unprefixed numbers as decimal
    return raw.zfill(32) if dev.driver == "hackrf" else raw


def _identify(dev: Device, serial: str, runner: fw.Runner, previous: dict | None) -> fw.Radio:
    """Use only vendor commands that can select a board by serial."""
    if dev.driver == "hackrf":
        # hackrf_info would open every board. Keep exact cached firmware evidence.
        old = previous or {}
        return fw.Radio(
            "hackrf", serial, board=old.get("board") or dev.label, mayhem=old.get("mayhem")
        )
    if dev.driver == "airspy":
        code, text = runner(["airspy_info", "-s", serial], 10.0)
        radios = fw.parse_airspy_info(text)
        if code or len(radios) != 1 or not radios[0].firmware:
            raise _SkipProbe("airspy_info could not identify the selected board")
        radio = radios[0]
        if radio.board == "Airspy Mini":
            raise _SkipProbe("Airspy Mini has no clock input")
        try:
            firmware_airspy.check_radio(radio)
        except ValueError as exc:
            raise _SkipProbe(str(exc)) from None
    else:
        blade = fw.bladerf
        code, text = runner(
            [blade.CLI, *blade.device_arg(serial), "-e", "info", "-e", "version"], 15.0
        )
        radio = blade.parse_info("", text)
        if code or not radio.firmware:
            raise _SkipProbe("bladeRF-cli could not identify the selected board")
    if norm_serial(radio.serial) != norm_serial(serial):
        raise _SkipProbe("vendor tool returned a different or missing serial")
    radio.serial = serial
    return radio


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
        stations_file: Any = None,
        simulated: bool | None = None,
        runner: fw.Runner | None = None,
        proc: Path = fw.PROC,
        gpsd_reader: Callable[[gpsdo.GpsdTarget], dict] = gpsdo.read_gpsd,
        sysfs: Path = gpsdo.SYSFS_USB,
        pps_root: Path = gpsdo.SYSFS_PPS,
        now: Callable[[], float] = time.time,
        gpsdo_conf: bodnar.GpsdoConf | None = None,
        gpsdo_valid: bool = True,
        watch: bool = True,
        bodnar_reader: Callable[[], list[dict]] = bodnar.snapshot,
        bodnar_finder: Callable[[], list[bodnar.DeviceInfo]] = bodnar.find,
        bodnar_opener: bodnar.Opener = bodnar.HidrawTransport,
    ) -> None:
        self.manager = manager
        self.target = target
        self.gpsdo_conf = gpsdo_conf or bodnar.GpsdoConf()
        self.gpsdo_valid = gpsdo_valid
        self.bodnar_reader = bodnar_reader
        self.bodnar_finder = bodnar_finder
        self.bodnar_opener = bodnar_opener
        self._gpsdo_lock = threading.Lock()  # one interactive GPS clock operation at a time
        self._telemetry_after = 0.0
        self.cache = cache or Cache()
        self.stations_file = stations_file
        self._verified: dict[str, tuple[Any, float]] = {}
        self.simulated = simulated
        self.runner = runner
        self.proc = proc
        self._skipped: dict[str, str] = {}
        self.gpsd_reader = gpsd_reader
        self.sysfs = sysfs
        self.pps_root = pps_root
        self.now = now
        self._gnss: tuple[float, dict] | None = None
        self._gnss_lock = threading.Lock()  # one gpsd connection at a time
        self._probe_lock = threading.Lock()  # one probe at a time
        self._leased: str | None = None
        self._lease: Lease | None = None
        self._child: subprocess.Popen | None = None
        self._state_lock = threading.Lock()
        self.last_probe: float | None = None
        self._observations: dict[str, tuple[Device, float | None, dict]] = {}
        self.watch = watch
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._plugs: dict[str, float] = {}  # plug-ins the inventory was refreshed for
        self._idle: set[str] = set()  # unread and idle at the last look
        self._tried: dict[str, tuple[float, int]] = {}  # plug-in time and tries, per radio

    # -- wiring ----------------------------------------------------------------
    def attach(self, manager: Any) -> None:
        self.manager = manager
        manager.clock_evidence = self.cached_evidence
        manager.clock_reference = self
        preempt = getattr(manager, "preempt", None)
        if preempt is not None:
            preempt.append(self.give_way)
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.health)

    def start(self) -> None:
        if not self.watch or self.is_simulated():
            return
        self._watcher = threading.Thread(target=self._watch, name="clock-watch", daemon=True)
        self._watcher.start()

    def stop(self) -> None:
        self._stop.set()
        if self._watcher is None:
            return
        with self._state_lock:
            key = self._leased
        if key is not None:
            self.give_way(key, "sdrbox stops")
        self._watcher.join(timeout=2)

    def _watch(self) -> None:
        while not self._stop.wait(AUTO_EVERY):
            try:
                self.watch_once()
            except ClockError:
                pass  # a probe is running: the next look sees its result
            except Exception as exc:
                log.warning("reading a clock input by itself failed: %s", exc)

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
            if device_key != self._leased:
                return
            self._leased = None
            lease, self._lease = self._lease, None
            child = self._child
            if child is not None and child.poll() is None:
                with contextlib.suppress(OSError):
                    oscompat.signal_group(child.pid, oscompat.SIGKILL, fallback=child.kill)
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    # Keep the lease until run_control finishes its own cleanup.
                    return
            self.manager.leases.release(device_key, OWNER, lease)

    def _vendor(self, key: str, argv, timeout: float) -> tuple[int, str]:
        def launch(*args, **kwargs):
            # No gap for give_way to hand back the lease between checking and spawning.
            with self._state_lock:
                if self._leased != key or self.manager.leases.holder(key) != OWNER:
                    raise _SkipProbe("station took over before the clock check")
                self._child = subprocess.Popen(*args, **kwargs)
                return self._child

        try:
            result = run_control(argv, timeout, popen=launch)
            return result.returncode, (result.stdout + result.stderr).strip()
        except OSError:
            raise _SkipProbe(f"cannot start {argv[0]}") from None
        except subprocess.TimeoutExpired:
            raise _SkipProbe(f"{argv[0]} timed out") from None
        finally:
            with self._state_lock:
                self._child = None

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
        if r.spec.name in getattr(self.manager, "silent", ()):
            return "does not answer on USB"
        if dev is None:
            return r.problem or "not connected"
        jobs = self.manager.supervisor.active_on(dev.key)
        if jobs:
            return f"in use by station {jobs[0].name}"
        holder = self.manager.leases.holder(dev.key)
        if holder and holder != OWNER:
            return f"held by {holder}"
        if dev.get("in_use"):
            return NOT_ANSWERING
        return ""

    def _measurements(self) -> list[dict]:
        """The recent calibration history, or nothing without that extension."""
        source = getattr(self.manager, "calibration_entries", None)
        return source() if source and not self.is_simulated() else []

    def _why_not_measure(self, r: Any, busy: str) -> str:
        """Empty when the panel's DAB+ button can use this radio now."""
        from .calibration import _dab_supported

        if busy:
            return busy
        if r.device.remote or r.device.get("node") or not r.device.selectable_by_serial:
            return "measure it on its own box"
        if not _dab_supported(r):
            return "cannot receive DAB+ with these settings"
        if r.spec.bias_tee:
            return "powers its antenna: use the Calibration panel"
        return ""

    def _plugged_in(self) -> dict[str, float]:
        return plugged_in(fw.usb_devices(self.sysfs), self.now())

    def cached_evidence(self):
        """A non-blocking, read-only snapshot for System. Never start a probe."""
        since = self._plugged_in()
        probes = {} if self._probe_lock.locked() else self._observations.copy()
        for name, (dev, checked, _) in list(probes.items()):
            if (
                name in getattr(self.manager, "silent", ())
                or dev.key in self._skipped
                or (checked or 0) < since.get(f"{dev.driver}:{norm_serial(dev.serial)}", 0)
            ):
                del probes[name]
        gnss = None if self._gpsdo_lock.locked() or self._gnss_lock.locked() else self._gnss
        if gnss is not None and gnss[0] > self.now():
            gnss = None  # a wall-clock adjustment made its age unknowable
        return probes, gnss

    def gnss(self) -> dict:
        with self._gnss_lock:
            t = self.now()
            if self._gnss is None or not 0 <= t - self._gnss[0] < GPSD_EVERY:
                info = gnss_info(
                    self.target,
                    self.gpsd_reader,
                    self.sysfs,
                    self.pps_root,
                    (lambda: []) if self.is_simulated() else self.bodnar_reader,
                )
                info["gnss_checked"] = self.now()
                self._gnss = (info["gnss_checked"], info)
            return self._gnss[1]

    def view(self, fresh: dict[tuple[str, Device], Reading] | None = None) -> dict:
        from . import calibration

        now = self.now()
        sim = self.is_simulated()
        readings = []
        cached = {} if sim else self.cache.load()
        since = {} if sim else self._plugged_in()
        configured = self._radios()
        devices = []
        for name, r in configured:
            serial = r.device.serial if r.device else r.spec.match.get("serial", "")
            reading = Reading(kind=r.spec.match["driver"], serial=serial)
            busy = self._busy(r)
            skipped = ""
            if sim:
                reading.why_old = "simulated radio: nothing is read"
            else:
                old = cached.get(reading.key) if serial else None
                if r.device and (
                    r.device.remote or r.device.get("node") or r.device.serial_fallback
                ):
                    old = None
                if old:
                    reading.state, reading.detail = old["state"], old["detail"]
                    reading.checked, reading.mayhem = old["checked"], old["mayhem"]
                    reading.board = old["board"]
                    forget_replugged(reading, since, now)
                skipped = self._skipped.get(r.device.key) if r.device else ""
                reading.why_old = (
                    busy or skipped or ("idle: Probe reads it now" if old else "not read yet")
                )
                reading.users = [busy] if busy else []
                latest = fresh.get((name, r.device)) if fresh and r.device else None
                if latest and not busy:
                    reading = latest
            readings.append(reading)
            # The manager has already resolved this device. Do not re-match a
            # shortened stations-file suffix against the other rows.
            row = match_devices([reading], {name: r.spec}, cached_at=now)[0]
            if not reading.live and (
                busy
                or sim
                or skipped
                or (reading.checked and not 0 <= now - reading.checked <= HEALTH_MAX_AGE)
            ):
                row.update(agrees=None, note="No current verification.")
            row["measure"] = self._why_not_measure(r, busy)
            row["connected"] = r.device is not None
            watch = getattr(self.manager, "radio_watch", None)
            row["watch"] = watch.row(name) if watch else None
            row["editable"] = self._can_edit(name, r)
            devices.append(row)
        rep = report(readings, devices, self.gnss(), now, resolved=True)
        add_proof(rep["devices"], self._measurements(), since, now)
        rep["dab_channels"] = calibration.DAB_CHANNELS
        rep["match_ppm"] = clockproof.MATCH_PPM
        rep["gpsdo_feeds"] = self.gpsdo_conf.feeds
        rep["gpsdo_serial"] = self.gpsdo_conf.serial
        rep["simulated"] = sim
        rep["last_probe"] = self.last_probe
        rep["observed"] = sum(r.live for r in readings)
        rep["editing"] = bool(not sim and self.stations_file and not self.stations_file.writable())
        rep["gpsdo_editing"] = rep["editing"] and self.gpsdo_valid
        rep["probing"] = self._probe_lock.locked()
        return rep

    # -- probing ---------------------------------------------------------------
    def probe(self, device: str | None = None, *, stale: bool = False) -> dict:
        """Read the idle radios now, one of them, or only those with an old reading."""
        only = None
        if stale:
            # Asked for by the page, not by a person: nothing to do is no error.
            only = [] if self.is_simulated() else self._unread(AUTO_MAX_AGE)
            only = [name for name in only if device in (None, name)]
            if not only or self._probe_lock.locked():
                return self.view()
        return self.view(self._probe(device, only))

    def _probe(
        self, device: str | None, only: list[str] | None = None
    ) -> dict[tuple[str, Device], Reading]:
        if self.is_simulated():
            raise ClockError("simulated radios: there is nothing to probe")
        if not self._probe_lock.acquire(blocking=False):
            raise ClockError("a probe is already running")
        try:
            return self._probe_idle(device, only)
        finally:
            self._probe_lock.release()

    def _unread(self, max_age: float | None = None) -> list[str]:
        """Idle radios that no reading describes as they are now. Opens none.

        Never read, read before they were last plugged in, or longer than
        `max_age` seconds ago."""
        now, since, cached = self.now(), self._plugged_in(), self.cache.load()
        out = []
        for name, r in self._radios():
            dev = r.device
            if r.spec.match["driver"] not in AUTO_KINDS or dev is None or self._busy(r):
                continue
            if dev.remote or dev.get("node") or dev.serial_fallback:
                continue
            key = f"{dev.driver}:{norm_serial(dev.serial)}"
            old = cached.get(key)
            if (
                old is None
                or old["checked"] < since.get(key, 0)
                or (max_age is not None and not 0 <= now - old["checked"] <= max_age)
            ):
                out.append(name)
        return out

    def watch_once(self) -> list[str]:
        """Read radios that were plugged in since their last reading.

        A radio must stay idle from one look to the next, so that one just freed
        for something else is left alone. Returns the radios that were read."""
        now = self.now()
        plugs = {
            key: at
            for key, at in self._plugged_in().items()
            if key.split(":")[0] in AUTO_KINDS and now - at >= AUTO_SETTLE
        }
        radios = self._radios()
        if any(abs(at - self._plugs.get(key, 0)) > 5 for key, at in plugs.items()) and any(
            r.device is None and r.spec.match["driver"] in AUTO_KINDS for _, r in radios
        ):
            self.manager.refresh()  # else the next health check finds it, minutes later
        self._plugs = plugs
        idle, ready = set(), []
        for name in self._unread():
            dev = self.manager.resolved[name].device
            if dev is None:
                continue
            key = f"{dev.driver}:{norm_serial(dev.serial)}"
            at = self._plugged_in().get(key, 0.0)
            before, tries = self._tried.get(key, (at, 0))
            if abs(before - at) > 5:
                tries = 0  # plugged in again since
            if tries >= AUTO_TRIES or now - at < AUTO_SETTLE:
                continue
            idle.add(name)
            if name in self._idle:
                self._tried[key] = (at, tries + 1)
                ready.append(name)
        self._idle = idle
        if not ready:
            return []
        return sorted(name for name, _ in self._probe(None, ready))

    def _probe_idle(
        self, device: str | None, only: list[str] | None = None
    ) -> dict[tuple[str, Device], Reading]:
        from .leases import DeviceBusy

        def wanted():
            return [
                (n, r)
                for n, r in self._radios()
                if device in (None, n) and (only is None or n in only)
            ]

        targets = wanted()
        if device is not None and not targets:
            raise ClockError("Select a configured radio with a clock input.", 404)
        # A failed retry must revoke the old edit window even if discovery,
        # a vendor command or the cache raises before we publish the results.
        self._observations = {
            name: row
            for name, row in self._observations.items()
            if (current := self.manager.resolved.get(name)) and current.device == row[0]
        }
        for name, _ in targets:
            self._verified.pop(name, None)
            self._observations.pop(name, None)
        if any(r.device is None or r.device.get("in_use") for _, r in targets):
            # The list is minutes old, and the radio may be free or back by now.
            # If looking again fails, the old list stands and the radio is skipped.
            with contextlib.suppress(Exception):
                self.manager.refresh()
            targets = wanted()
        deadline = time.monotonic() + PROBE_BUDGET
        usb = fw.usb_devices(self.sysfs)
        previous = self.cache.load()
        active = {r.device.key for _, r in self._radios() if r.device}
        skipped = {k: v for k, v in self._skipped.items() if k in active}
        verified = {n: v for n, v in self._verified.items() if self.manager.resolved.get(n) == v[0]}
        fresh = {}
        for name, resolved in targets:
            dev = resolved.device
            if dev is None or self._busy(resolved) or dev.driver != resolved.spec.match["driver"]:
                continue
            try:
                if time.monotonic() >= deadline:
                    raise _SkipProbe("clock probe time limit reached")
                family = [u for u in usb if u["kind"] == dev.driver]
                matches = [
                    u
                    for u in family
                    if norm_serial(u["serial"].lower().removeprefix("airspy sn:"))
                    == norm_serial(dev.serial)
                ]
                serial = _selector(dev, verified_usb=len(matches) == 1)
                if family and len(matches) != 1:
                    raise _SkipProbe("USB serial is missing or ambiguous")
                usb_target = matches[0] if matches else None
                with self._state_lock:
                    lease = self.manager.leases.acquire(dev.key, OWNER)
                    self._leased, self._lease = dev.key, lease
                try:
                    old = previous.get(f"{dev.driver}:{norm_serial(serial)}")
                    radio = self._read_one(name, dev, serial, old, usb_target, deadline)
                    (reading,) = readings_from([radio], self.cache, self.now())
                    fresh[name, dev] = reading
                    if len(self._observations) < qualification.MAX_RADIOS:
                        info = qualification.observation(radio, usb_target, reading)
                        self._observations[name] = (dev, reading.checked, info)
                    verified[name] = (resolved, time.monotonic())
                    skipped.pop(dev.key, None)
                finally:
                    with self._state_lock:
                        self._leased = self._lease = None
                        # Only this probe's hold (a no-op if give_way returned it).
                        self.manager.leases.release(dev.key, OWNER, lease)
            except DeviceBusy:
                continue
            except _SkipProbe as exc:
                skipped[dev.key] = str(exc)
        self.cache.save(fresh.values())
        self._verified = verified
        self._skipped = skipped
        self.last_probe = self.now()
        return fresh

    def _read_one(
        self,
        name: str,
        dev: Device,
        serial: str,
        old: dict | None,
        usb: dict | None,
        deadline: float,
    ) -> fw.Radio:
        def check():
            current = self.manager.resolved.get(name)
            if (
                self._leased != dev.key
                or self.manager.leases.holder(dev.key) != OWNER
                or not current
                or current.device != dev
                or self._busy(current)
            ):
                raise _SkipProbe("radio changed or taken over during probe")

        def run(argv, timeout):
            check()
            if usb and fw.holders(usb["busnum"], usb["devnum"], self.proc):
                raise _SkipProbe("USB device in use by another program")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _SkipProbe("clock probe time limit reached")
            timeout = min(remaining, timeout)
            result = (
                self.runner(argv, timeout) if self.runner else self._vendor(dev.key, argv, timeout)
            )
            check()  # discard a result if a station reclaimed the radio
            return result

        radio = _identify(dev, serial, run, old)
        fw.probe_clocks([radio], run, calibration=False)
        if radio.kind == "hackrf" and radio.clock_state == "present" and radio.mayhem is None:
            # The dashboard deliberately skipped the all-device firmware scan.
            radio.clock = "signal detected on CLKIN, source unconfirmed"
        if not radio.clock_state or radio.clock_state == "unknown":
            raise _SkipProbe(_why_unread(radio))
        return radio

    def _can_edit(self, name, resolved) -> bool:
        last = self._verified.get(name)
        return bool(
            last
            and resolved == last[0]
            and time.monotonic() - last[1] <= 120
            and self.stations_file
            and not self.stations_file.writable()
            and not self.is_simulated()
            and not self._busy(resolved)
        )

    def expectation(self, device: str, clock: str, previous: str, serial: str) -> dict:
        from .editor import EditError
        from .manager import StationError

        if self.is_simulated() or not self.stations_file or self.stations_file.writable():
            raise ClockError("Saving requires a writable stations file and --allow-edit.", 403)
        if clock not in ("internal", "external") or clock == previous:
            raise ClockError("Choose a different internal or external expectation.", 422)
        if not self._probe_lock.acquire(blocking=False):
            raise ClockError("a probe is already running")
        try:
            r = self.manager.resolved.get(device)
            if (
                not r
                or not self._can_edit(device, r)
                or previous != r.spec.clock
                or norm_serial(serial) != norm_serial(r.device.serial)
            ):
                raise ClockError("Probe the same idle radio again before changing its expectation.")
            self.manager.save_clock_expectation(device, r, clock, self.stations_file)
            self._verified.pop(device, None)
        except StationError as exc:
            raise ClockError(str(exc)) from None
        except (EditError, OSError, yaml.YAMLError) as exc:
            raise ClockError(str(exc), 422) from None
        finally:
            self._probe_lock.release()
        return self.view()

    # -- Leo Bodnar GPS clock ------------------------------------------------------
    def _gpsdo_device(self, serial: str | None) -> bodnar.DeviceInfo:
        """Require the same validated feed policy as the running controller."""
        if self.is_simulated():
            raise ClockError("Simulated radios: no GPS clock is changed.", 403)
        if not self.stations_file or self.stations_file.writable():
            raise ClockError("Changing the GPS clock requires --allow-edit.", 403)
        if not self.gpsdo_valid:
            raise ClockError("Check the GPS clock configuration and restart sdrbox.")
        if serial is not None and (
            not isinstance(serial, str) or len(serial) > 40 or "/" in serial
        ):
            raise ClockError("Supply a USB serial number, not a device path.", 422)
        try:
            current = bodnar.load_conf(self.stations_file.path)
        except bodnar.BodnarError:
            raise ClockError(
                "Cannot verify the GPS clock configuration. Run sdrbox check."
            ) from None
        if current != self.gpsdo_conf:
            raise ClockError("GPS clock configuration changed. Check it and restart sdrbox.")
        return self._select_gpsdo(serial)

    def _select_gpsdo(self, serial: str | None) -> bodnar.DeviceInfo:
        """Interactive commands and passive samples must agree about the feed source."""
        current = self.gpsdo_conf
        if current.serial and serial and current.serial.lower() != serial.lower():
            raise ClockError("The requested GPS clock differs from the configured serial.")
        devices = self.bodnar_finder()
        if current.feeds and not current.serial and sum(d.readable for d in devices) > 1:
            raise ClockError("Set gpsdo.serial to identify the clock supplying the feeds.")
        try:
            return bodnar._select(devices, current.serial or serial or None)
        except bodnar.BodnarError as exc:
            raise ClockError(str(exc), 404) from None

    @contextlib.contextmanager
    def _gpsdo_command(self, serial: str | None) -> Iterator[bodnar.DeviceInfo]:
        if not self._gpsdo_lock.acquire(blocking=False):
            raise ClockError("A GPS clock operation is already running.")
        try:
            # Select the device after any in-flight status read. Readers must
            # wait through the entire update and cache invalidation.
            with self._gnss_lock:
                yield self._gpsdo_device(serial)
        except bodnar.BodnarError as exc:
            raise ClockError(str(exc), 422) from None
        finally:
            self._gpsdo_lock.release()

    def gpsdo_telemetry(self, body: dict) -> dict:
        """Sample current reports on demand. No streaming activation or position data."""
        serial = body.get("serial")
        ask = body.get("ask", False)
        if set(body) - {"serial", "ask"} or not isinstance(ask, bool):
            raise ClockError("Supply a USB serial number and an optional boolean ask.", 422)
        # 0000000000 names no clock: only the one clock of its model is asked.
        if not isinstance(serial, str) or not (
            bodnar.usable_serial(serial) or re.fullmatch(r"0{1,40}", serial)
        ):
            raise ClockError("Supply the clock's USB serial number.", 422)
        if self.is_simulated():
            raise ClockError("Simulated radios: no GPS clock is sampled.", 403)
        if not self._gpsdo_lock.acquire(blocking=False):
            raise ClockError("A GPS clock operation is already running.")
        locked = False
        try:
            now = time.monotonic()
            if now < self._telemetry_after:
                raise ClockError("Wait five seconds between GPS clock samples.", 429)
            # Reserve before USB enumeration, including failed or missing devices.
            self._telemetry_after = now + TELEMETRY_INTERVAL
            # Polls use the HID command path. Require the same edit rights,
            # live configuration and exclusive access as a settings change.
            if ask:
                locked = self._gnss_lock.acquire(blocking=False)
                if not locked:
                    raise ClockError("Clock status read in progress. Try again shortly.")
            select = self._gpsdo_device if ask else self._select_gpsdo
            device = select(serial)
            if ask and not bodnar.can_query_receiver(device):
                raise ClockError("This clock cannot be queried for receiver data.", 422)
            result = bodnar.telemetry(
                device, self.bodnar_opener, ask=ask, finder=self.bodnar_finder
            )
            if select(serial) != device:
                raise ClockError("GPS clock changed while sampling. Refresh and try again.")
            return result
        except bodnar.BusyError as exc:
            raise ClockError(str(exc)) from None
        except (bodnar.BodnarError, OSError):
            raise ClockError(
                "Cannot read GPS clock reports. Check USB access and retry.", 503
            ) from None
        finally:
            if locked:
                self._gnss_lock.release()
            self._gpsdo_lock.release()

    def gpsdo_change(self, body: dict) -> dict:
        flags = ("dry_run", "confirm_drive", "only_clock")
        allowed = {"serial", "f1", "f2", "out1", "out2", "drive_ma", *flags}
        if not body or set(body) - allowed:
            raise ClockError(f"Send only {', '.join(sorted(allowed))}.", 422)
        for key in flags:
            if key in body and not isinstance(body[key], bool):
                raise ClockError(f"{key} must be true or false.", 422)
        try:
            from .units import parse_freq

            def freq(v: Any) -> int | None:
                if v in (None, ""):
                    return None
                if not isinstance(v, str | int | float) or isinstance(v, bool):
                    raise ValueError("frequency must be text or a number")
                return parse_freq(v)

            def flag(v: Any) -> bool | None:
                if v is None or isinstance(v, bool):
                    return v
                raise ValueError("out1/out2 must be true, false or null")

            drive = body.get("drive_ma")
            if drive is not None and (isinstance(drive, bool) or drive not in bodnar.LEVEL_MA):
                raise ValueError("drive_ma must be 8, 16, 24 or 32")
            change = bodnar.Change(
                f1=freq(body.get("f1")),
                f2=freq(body.get("f2")),
                out1=flag(body.get("out1")),
                out2=flag(body.get("out2")),
                drive_ma=drive,
            )
        except ValueError as exc:
            raise ClockError(str(exc), 422) from None
        if change.empty():
            raise ClockError("Nothing to change.", 422)
        with self._gpsdo_command(body.get("serial")) as device:
            try:
                result = bodnar.apply(
                    device,
                    change,
                    feeds=self.gpsdo_conf.feeds,
                    dry_run=body.get("dry_run", False),
                    confirm_drive=body.get("confirm_drive", False),
                    only_clock=self.bodnar_finder if body.get("only_clock") else None,
                    opener=self.bodnar_opener,
                )
            finally:
                # The first command can take effect even if a later one failed.
                self._gnss = None
        return {"result": result, **self.view()}

    def gpsdo_identify(self, output: int, serial: str | None = None) -> dict:
        with self._gpsdo_command(serial) as device:
            bodnar.identify(device, output, self.bodnar_opener)
        return {"output": output}

    # -- health ----------------------------------------------------------------
    def health(self) -> list:
        from .health import Result

        if self.is_simulated():
            return []
        out = []
        now = self.now()
        cached = self.cache.load()
        since = self._plugged_in()
        silent = getattr(self.manager, "silent", ())
        for name, r in self._radios():
            if r.device and (r.device.remote or r.device.get("node") or r.device.serial_fallback):
                continue
            serial = r.device.serial if r.device else r.spec.match.get("serial", "")
            key = f"{r.spec.match['driver']}:{norm_serial(serial)}"
            old = cached.get(key) if serial else None
            if not r.device or r.device.key in self._skipped or name in silent:
                continue
            if not old or not 0 <= now - old["checked"] <= HEALTH_MAX_AGE:
                continue
            if old["checked"] < since.get(key, 0):
                continue  # read before the radio was plugged in again
            agrees, note = agreement(r.spec.clock, old["kind"], old["state"], old["mayhem"])
            if agrees is None:
                continue
            when = when_text(old["checked"], now)
            out.append(
                Result(name, "clock reference", "PASS" if agrees else "WARN", f"{note} ({when})")
            )
        entries = self._measurements()
        for name, r in self._radios():
            if not r.device or r.spec.clock != "external" or name in silent:
                continue
            plugged = since.get(f"{r.device.driver}:{norm_serial(r.device.serial)}")
            ev = clockproof.evidence(
                entries,
                name,
                r.spec.clock,
                "external",
                plugged,
                now,
                receiver_id=_receiver_id(r.device.driver, r.device.serial),
            )
            if ev and ev["verdict"] == "mismatch":
                text = f"{clockproof.value(ev)} against {ev['reference']} at {ev['time_text']}. "
                out.append(Result(name, "measured clock", "WARN", text + ev["text"]))
        external = [name for name, r in self._radios() if r.spec.clock == "external"]
        rows = self.gnss().get("bodnar") or []
        for level, text in bodnar.health_lines(rows, self.gpsdo_conf, external):
            out.append(Result("gpsdo", "GPS reference clock", level, text))
        return out

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        @app.get("/api/clock")
        def clock_view() -> dict:
            return self.view()

        @app.post("/api/clock/probe")
        def clock_probe(device: str | None = None, stale: bool = False) -> dict:
            try:
                return self.probe(device, stale=stale)
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None

        @app.post("/api/gpsdo/settings")
        def gpsdo_settings(body: dict[str, Any]) -> dict:
            try:
                return self.gpsdo_change(body)
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None

        @app.post("/api/gpsdo/telemetry")
        def gpsdo_telemetry(body: dict[str, Any]) -> dict:
            try:
                return self.gpsdo_telemetry(body)
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None

        @app.post("/api/gpsdo/identify")
        def gpsdo_identify(output: int, serial: str | None = None) -> dict:
            try:
                return self.gpsdo_identify(output, serial)
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None

        @app.post("/api/clock/expectation")
        def set_expectation(body: dict[str, str]) -> dict:
            if set(body) != {"device", "clock", "previous", "serial"} or any(
                not value or len(value) > 128 for value in body.values()
            ):
                raise HTTPException(422, "Supply device, serial, previous and clock.")
            try:
                return self.expectation(**body)
            except ClockError as exc:
                raise HTTPException(exc.status, exc.detail) from None


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--no-clock-watch",
        action="store_true",
        help="do not read the clock input of an idle HackRF or Airspy after it is plugged in",
    )


def make_extension(args, config, manager) -> ClockExtension:
    try:
        target = gpsdo.parse(config.sections.get("gpsd") if config else None)
    except ValueError:
        target = gpsdo.GpsdTarget(enabled=False)  # `sdrbox check` already refused it
    stations_file = None
    if getattr(args, "allow_edit", False) and getattr(args, "config", None):
        from .editor import StationsFile

        backups = getattr(args, "backup_dir", None)
        stations_file = StationsFile(Path(args.config), Path(backups) if backups else None)
    valid = config is not None
    try:
        conf = bodnar.parse_conf(config.sections.get("gpsdo"), config.devices) if valid else None
    except ValueError:
        conf, valid = None, False  # keep diagnostics available, never enable unguarded writes
    return ClockExtension(
        manager,
        target,
        stations_file=stations_file,
        gpsdo_conf=conf,
        gpsdo_valid=valid,
        watch=not getattr(args, "no_clock_watch", False),
    )

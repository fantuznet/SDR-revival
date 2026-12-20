"""GNSS receivers and GPS-disciplined oscillators seen by this box. Read only.

Three sources, each with a hard budget, none of which writes anything:

gpsd (default localhost:2947, `gpsd:` in the stations file)
    One short `?WATCH` exchange: at most TIME_BUDGET seconds, MAX_BYTES bytes,
    MAX_LINE bytes per line and MAX_LINES lines; the socket is closed on every
    way out. Reported: gpsd's version and devices, the fix mode (no fix, 2D,
    3D, time only), satellites used and seen, and whether gpsd saw a pulse per
    second (PPS) in that window, with the system clock's offset from it.
    Positions are not read: the station location has its own policy.

kernel PPS sources (/sys/class/pps)
    The time of the last pulse each source recorded (pps-gpio on a Raspberry
    Pi, a serial port's DCD line). A pulse in the last few seconds means the
    receiver's PPS is reaching the box.

USB devices by vendor id (/sys/bus/usb/devices)
    Leo Bodnar Electronics (1dd2) and u-blox (1546). Presence only here; the
    LBE-1418, Mini and supported LBE-142x clocks have separate USB HID
    status in bodnar.py. Leo Bodnar also makes joystick boards with
    the same vendor id, so the product name is shown as the device reports it.

What none of these can say is whether a radio is locked to the 10 MHz: a
GPSDO's 10 MHz output is a coaxial cable, not a USB device, and a GNSS
receiver seen by gpsd is often not the one inside the GPSDO. clockref.py asks
each radio which clock it runs from.
"""

from __future__ import annotations

import json
import re
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import bodnar, bodnar_142x

DEFAULT_HOST = "localhost"
DEFAULT_PORT = 2947
TIME_BUDGET = 2.5  # seconds for the whole gpsd exchange, connect included
CONNECT_TIMEOUT = 1.0
MAX_BYTES = 128 * 1024  # gpsd sends a few KB a second; more is not gpsd
MAX_LINE = 16 * 1024  # a SKY report with 40 satellites is ~5 KB
MAX_LINES = 400
WATCH = b'?WATCH={"enable":true,"json":true,"pps":true};\n'

SYSFS_USB = Path("/sys/bus/usb/devices")
SYSFS_PPS = Path("/sys/class/pps")
PPS_FRESH = 2.5  # seconds: a pulse older than this is not "now"
MAX_PPS_SOURCES = 8
MAX_USB = 16

# vendor id -> (maker, what it usually is)
KNOWN_USB = {
    "1dd2": (
        "Leo Bodnar Electronics",
        "GPS reference clocks (the maker also sells joystick boards)",
    ),
    "1546": ("u-blox", "GNSS receiver"),
}

MODES = {0: "unknown", 1: "no fix", 2: "2D fix", 3: "3D fix"}
# TPV "status" (gpsd 3.20+): only the values that matter for timing.
STATUS = {2: "DGPS", 3: "RTK fixed", 4: "RTK float", 5: "dead reckoning", 7: "time only (surveyed)"}

_HOST = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:.]{2,45}")


@dataclass(frozen=True)
class GpsdTarget:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    enabled: bool = True

    def describe(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"{host}:{self.port}"


def _port(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError(f"gpsd: port must be a number, got {value!r}")
    try:
        port = int(value)
    except ValueError:
        raise ValueError(f"gpsd: port must be a number, got {value!r}") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"gpsd: port must be 1-65535, got {port}")
    return port


def _host(value: Any) -> str:
    host = str(value).strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not _HOST.fullmatch(host):
        raise ValueError(f"gpsd: {value!r} is not a host name or address")
    return host


def parse(raw: Any) -> GpsdTarget:
    """The `gpsd:` section: absent (localhost:2947), false/off, "host[:port]" or
    {host, port, enabled}. Raises ValueError with a line for `sdrbox check`."""
    if raw is None or raw is True:
        return GpsdTarget()
    if raw is False or (isinstance(raw, str) and raw.strip().lower() in ("off", "false", "no")):
        return GpsdTarget(enabled=False)
    if isinstance(raw, str):
        text = raw.strip()
        m = re.fullmatch(r"\[([^\]]+)\](?::(\d+))?", text)
        if m:
            return GpsdTarget(_host(m.group(1)), _port(m.group(2) or DEFAULT_PORT))
        if text.count(":") == 1:
            host, port = text.split(":")
            return GpsdTarget(_host(host), _port(port))
        return GpsdTarget(_host(text))
    if isinstance(raw, dict):
        unknown = set(raw) - {"host", "port", "enabled"}
        if unknown:
            raise ValueError(f"gpsd: unknown setting {sorted(unknown)[0]!r} (host, port, enabled)")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise ValueError("gpsd: enabled is true or false")
        return GpsdTarget(
            _host(raw.get("host", DEFAULT_HOST)), _port(raw.get("port", DEFAULT_PORT)), enabled
        )
    raise ValueError("gpsd: write host:port, false, or {host: ..., port: ...}")


def _text(value: Any, limit: int = 80) -> str:
    """A string from a device or a peer, made safe to print: printable, short."""
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value if c.isprintable())[:limit].strip()


def _int(value: Any, lo: int, hi: int) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if lo <= value <= hi else None


class _Report:
    """What one gpsd exchange told us."""

    def __init__(self, target: GpsdTarget) -> None:
        self.out: dict[str, Any] = {
            "host": target.host,
            "port": target.port,
            "enabled": target.enabled,
            "reachable": False,
            "error": "",
            "version": "",
            "devices": [],
            "mode": None,
            "fix": "",
            "status": "",
            "time": "",
            "satellites_used": None,
            "satellites_seen": None,
            "pps": False,
            "pps_offset_ns": None,
            "pps_device": "",
            "lines": 0,
            "ignored": 0,  # lines that were not gpsd JSON
            "oversized": 0,  # lines longer than MAX_LINE, dropped unread
            "truncated": "",  # which budget ended the read early, if any
        }
        self.tpv = self.sky = False
        self.devices: dict[str, dict] = {}

    def done(self) -> bool:
        return self.tpv and self.sky and self.out["pps"]

    def line(self, raw: bytes) -> None:
        self.out["lines"] += 1
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self.out["ignored"] += 1
            return
        if not isinstance(msg, dict) or not isinstance(msg.get("class"), str):
            self.out["ignored"] += 1
            return
        handler = getattr(self, "_" + msg["class"].lower(), None)
        if handler is not None and msg["class"].isalpha():
            handler(msg)

    def _version(self, msg: dict) -> None:
        self.out["version"] = _text(msg.get("release"), 32)

    def _device(self, msg: dict) -> None:
        path = _text(msg.get("path"), 64)
        if not path or (path not in self.devices and len(self.devices) >= 8):
            return
        dev = self.devices.setdefault(path, {"path": path})
        for key in ("driver", "subtype"):
            if key in msg:
                dev[key] = _text(msg.get(key))
        self.out["devices"] = list(self.devices.values())

    def _devices(self, msg: dict) -> None:
        for dev in msg.get("devices") or []:
            if isinstance(dev, dict):
                self._device(dev)

    def _tpv(self, msg: dict) -> None:
        mode = _int(msg.get("mode"), 0, 3)
        if mode is None:
            return
        self.tpv = True
        self.out["mode"] = mode
        self.out["fix"] = MODES[mode]
        status = _int(msg.get("status"), 0, 9)
        self.out["status"] = STATUS.get(status or 0, "")
        self.out["time"] = _text(msg.get("time"), 32)

    def _sky(self, msg: dict) -> None:
        used = _int(msg.get("uSat"), 0, 255)
        seen = _int(msg.get("nSat"), 0, 255)
        sats = msg.get("satellites")
        if isinstance(sats, list) and (used is None or seen is None):
            listed = [s for s in sats if isinstance(s, dict)]
            seen = len(listed) if seen is None else seen
            used = sum(1 for s in listed if s.get("used") is True) if used is None else used
        if used is None and seen is None:
            return  # a SKY with only DOPs: wait for the next one
        self.sky = True
        self.out["satellites_used"] = used
        self.out["satellites_seen"] = seen

    def _pps(self, msg: dict) -> None:
        nums = [
            _int(msg.get(k), 0, 2**40) for k in ("real_sec", "real_nsec", "clock_sec", "clock_nsec")
        ]
        if any(n is None for n in nums):
            return
        real_s, real_ns, clock_s, clock_ns = nums
        self.out["pps"] = True
        self.out["pps_offset_ns"] = (clock_s - real_s) * 1_000_000_000 + (clock_ns - real_ns)
        self.out["pps_device"] = _text(msg.get("device"), 64)

    def _error(self, msg: dict) -> None:
        self.out["error"] = "gpsd: " + (_text(msg.get("message"), 120) or "error")


Connect = Callable[..., socket.socket]


def read_gpsd(
    target: GpsdTarget,
    *,
    connect: Connect = socket.create_connection,
    clock: Callable[[], float] = time.monotonic,
    budget: float = TIME_BUDGET,
    max_bytes: int = MAX_BYTES,
    max_line: int = MAX_LINE,
    max_lines: int = MAX_LINES,
) -> dict[str, Any]:
    """One bounded `?WATCH` exchange with gpsd. Never raises for network trouble."""
    rep = _Report(target)
    out = rep.out
    if not target.enabled:
        out["error"] = "off (gpsd: false in the stations file)"
        return out
    deadline = clock() + budget
    try:
        sock = connect((target.host, target.port), timeout=min(CONNECT_TIMEOUT, budget))
    except ConnectionRefusedError:
        out["error"] = f"connection refused: no gpsd on {target.describe()}"
        return out
    except TimeoutError:
        out["error"] = (
            f"no answer from {target.describe()} within {min(CONNECT_TIMEOUT, budget):g} s"
        )
        return out
    except OSError as exc:
        out["error"] = f"cannot reach {target.describe()}: {exc.strerror or exc}"
        return out
    try:
        sock.settimeout(max(0.05, deadline - clock()))
        sock.sendall(WATCH)
        out["reachable"] = True
        buf = bytearray()
        total = 0
        skipping = False  # inside a line longer than max_line: drop to its end
        while not rep.done():
            left = deadline - clock()
            if left <= 0:
                out["truncated"] = "time"
                break
            if total >= max_bytes:
                out["truncated"] = "bytes"
                break
            sock.settimeout(left)
            try:
                # Never ask for more than what is left of the byte budget.
                chunk = sock.recv(min(4096, max_bytes - total))
            except TimeoutError:
                out["truncated"] = "time"
                break
            if not chunk:
                break  # gpsd closed the connection
            total += len(chunk)
            buf += chunk
            while True:
                nl = buf.find(b"\n")
                if nl < 0:
                    if len(buf) > max_line:
                        if not skipping:
                            out["oversized"] += 1
                        skipping = True
                        buf.clear()
                    break
                line = bytes(buf[:nl])
                del buf[: nl + 1]
                if skipping:
                    skipping = False
                    continue
                if len(line) > max_line:
                    out["oversized"] += 1
                    continue
                if line.strip():
                    rep.line(line.strip())
                if out["lines"] >= max_lines:
                    out["truncated"] = "lines"
                    break
                if rep.done():
                    break
            if out["truncated"]:
                break
    except OSError as exc:
        out["error"] = out["error"] or f"gpsd connection failed: {exc.strerror or exc}"
    finally:
        sock.close()
    if out["reachable"] and not out["version"] and not out["error"]:
        out["error"] = (
            f"{target.describe()} answered, but not like gpsd"
            if out["lines"]
            else f"{target.describe()} accepted the connection but sent nothing"
        )
    return out


def _read(path: Path, limit: int = 256) -> str:
    try:
        with path.open("rb") as fh:
            return fh.read(limit).decode("ascii", "replace").strip()
    except OSError:
        return ""


def kernel_pps(root: Path = SYSFS_PPS, now: Callable[[], float] = time.time) -> list[dict]:
    """Kernel PPS sources and how long ago each saw its last pulse."""
    try:
        entries = sorted(p for p in root.iterdir() if p.name.startswith("pps"))
    except OSError:
        return []
    out = []
    for d in entries[:MAX_PPS_SOURCES]:
        m = re.fullmatch(r"(\d+)\.(\d+)#(\d+)", _read(d / "assert"))
        age = None
        seq = 0
        if m and int(m.group(1)) > 0:
            seq = int(m.group(3))
            age = round(now() - (int(m.group(1)) + int(m.group(2)[:9].ljust(9, "0")) / 1e9), 3)
        name = _text(_read(d / "name"), 64)
        out.append(
            {
                "device": d.name,
                "name": name,
                "last_pulse_age_s": age,
                "pulses": seq,
                "alive": age is not None and -1.0 <= age <= PPS_FRESH,
                # pps-ktimer is the kernel's test source, not a receiver
                "test_source": name == "ktimer",
            }
        )
    return out


def usb_gnss(root: Path = SYSFS_USB) -> list[dict]:
    """USB devices of the GNSS/GPSDO makers in KNOWN_USB. Presence only."""
    try:
        entries = sorted(root.iterdir())
    except OSError:
        return []
    out = []
    for d in entries:
        if ":" in d.name:  # an interface, not a device
            continue
        vid = _read(d / "idVendor", 8).lower()
        if vid not in KNOWN_USB:
            continue
        maker, usually = KNOWN_USB[vid]
        pid = _read(d / "idProduct", 8).lower()
        hid = vid == bodnar.VENDOR and (pid in bodnar.MODELS or bodnar_142x.supports(pid))
        out.append(
            {
                "path": d.name,
                "vendor_id": vid,
                "product_id": pid,
                "maker": maker,
                "usually": usually,
                "product": _text(_read(d / "product", 128)),
                "lock": (
                    "read over USB HID: see the GPS clock lines"
                    if hid
                    else "not read: sdrbox only sees that the device is plugged in"
                ),
            }
        )
        if len(out) >= MAX_USB:
            break
    return out


def summary(gpsd: dict, pps: list[dict], usb: list[dict]) -> list[str]:
    """Plain lines for `sdrbox clock` and the doctor report."""
    lines = []
    where = f"{gpsd['host']}:{gpsd['port']}"
    if not gpsd["enabled"]:
        lines.append("gpsd: off")
    elif not gpsd["reachable"] or (gpsd["error"] and not gpsd["version"]):
        lines.append(f"gpsd {where}: {gpsd['error'] or 'not reachable'}")
    else:
        sats = ""
        if gpsd["satellites_seen"] is not None:
            sats = f", {gpsd['satellites_used'] or 0} of {gpsd['satellites_seen']} satellites used"
        fix = gpsd["fix"] or "no position report yet"
        if gpsd["status"]:
            fix += f" ({gpsd['status']})"
        pulse = "PPS seen"
        if gpsd["pps"] and gpsd["pps_offset_ns"] is not None:
            pulse += f" (system clock {gpsd['pps_offset_ns'] / 1e6:+.3f} ms from it)"
        elif not gpsd["pps"]:
            pulse = "no PPS in this window"
        lines.append(f"gpsd {gpsd['version'] or '?'} at {where}: {fix}{sats}; {pulse}")
        for dev in gpsd["devices"]:
            what = " ".join(x for x in (dev.get("driver"), dev.get("subtype")) if x)
            lines.append(f"  receiver {dev['path']}{': ' + what if what else ''}")
        if gpsd["error"]:
            lines.append(f"  {gpsd['error']}")
    for p in pps:
        if p["test_source"]:
            continue
        if p["last_pulse_age_s"] is None:
            lines.append(f"kernel PPS {p['device']} ({p['name'] or '?'}): no pulse recorded")
        else:
            state = "pulsing" if p["alive"] else "stale"
            lines.append(
                f"kernel PPS {p['device']} ({p['name'] or '?'}): {state}, last pulse "
                f"{p['last_pulse_age_s']:.1f} s ago"
            )
    for u in usb:
        lines.append(
            f"USB {u['vendor_id']}:{u['product_id']} {u['maker']} "
            f"{u['product'] or '(no product name)'} on port {u['path']}: plugged in; "
            + (
                "see USB HID clock status below"
                if u["lock"].startswith("read")
                else "lock state not read"
            )
        )
    return lines

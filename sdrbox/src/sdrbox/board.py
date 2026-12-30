"""What the computer under sdrbox can carry: a PC, a Raspberry Pi 4 or a Pi 3.

A Raspberry Pi runs sdrbox as an *edge node*: a few radios with light
decoders, the wideband ones shared over the network (SoapyRemote) with the
main box. Its limits are the USB bus and the CPU, not the radios:

- Pi 3 (and Zero 2 W): one USB 2 link (~30 MB/s usable), shared with
  Ethernet on the 3B/3B+, four A53 cores, 1 GB RAM.
- Pi 4 / 400 / CM4: a USB 3 controller on one PCIe lane (~350 MB/s for all
  ports), Gigabit Ethernet on its own link, four A72 cores.

The rates below are what a radio can stream reliably while the Pi still has
CPU left for a decoder or for sending the stream on. They are estimates from
the USB arithmetic and common reports; `sdrbox bench` measures the real ones.

`sdrbox board` shows the detected board and how much of its USB budget the
autostart stations take; the same check runs with the periodic health check.
A PC has no such budget: there usbload.py looks at the radios that share a port.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass, field, replace
from pathlib import Path

from .processio import run_control

MODEL_FILES = (Path("/proc/device-tree/model"), Path("/sys/firmware/devicetree/base/model"))

# Bytes per complex sample on the USB link, per driver.
BYTES_PER_SAMPLE = {
    "rtlsdr": 2,
    "hackrf": 2,
    "airspy": 4,
    "airspyhf": 4,
    "bladerf": 4,
    "sdrplay": 4,
}

# Sample rate a station uses when the stations file gives none (decoder defaults).
DEFAULT_RATE = {
    "readsb": 2_400_000,
    "dump1090": 2_400_000,
    "rtl_433": 250_000,
    "direwolf": 1_024_000,  # rtl_fm samples well above its audio output rate
    "multimon": 1_024_000,
}


def msps(rate: float) -> str:
    return f"{rate / 1e6:g} MS/s"


@dataclass(frozen=True)
class Board:
    key: str  # "pc", "pi3", "pi4"
    model: str  # what the device tree (or the override) says
    edge: bool  # runs the edge-node profile: no Docker, wideband radios shared
    usb_budget: float | None = None  # bytes/s all radios together may stream; None: no cap
    max_rate: dict[str, int] = field(default_factory=dict)  # driver -> highest reliable S/s
    advice: str = ""

    def cap(self, driver: str) -> int | None:
        return self.max_rate.get(driver)


PC = Board("pc", "PC", edge=False)
PI3 = Board(
    "pi3",
    "Raspberry Pi 3",
    edge=True,
    usb_budget=30e6,
    max_rate={
        "rtlsdr": 2_400_000,
        "airspy": 2_500_000,
        "airspyhf": 768_000,
        "sdrplay": 2_000_000,
        "hackrf": 4_000_000,
        "bladerf": 4_000_000,
    },
    advice=(
        "USB 2 shared with Ethernet: one or two RTL sticks with decoders (ADS-B, rtl_433, "
        "APRS); Airspy at 2.5 MS/s at most; HackRF and bladeRF only at a few MS/s"
    ),
)
PI4 = Board(
    "pi4",
    "Raspberry Pi 4",
    edge=True,
    usb_budget=300e6,
    max_rate={
        "rtlsdr": 2_400_000,
        "airspy": 10_000_000,
        "airspyhf": 768_000,
        "sdrplay": 6_000_000,
        "hackrf": 10_000_000,
        "bladerf": 10_000_000,
    },
    advice=(
        "USB 3: three RTL sticks with decoders, or the Airspy, HackRF or bladeRF at up "
        "to 10 MS/s as a recorder or a remote receiver for the main box"
    ),
)
BOARDS = {b.key: b for b in (PC, PI3, PI4)}


def from_model(text: str) -> Board:
    """Board for a device-tree model string such as 'Raspberry Pi 4 Model B Rev 1.5'."""
    m = text.replace("\x00", "").strip()
    low = m.lower()
    if "raspberry pi" not in low:
        return PC
    # Pi 3, 3+, Zero 2 W (same SoC) and CM3 are USB 2 boards.
    if any(k in low for k in ("pi 3", "zero 2", "compute module 3")):
        return replace(PI3, model=m)
    # Pi 4, 400, CM4, and anything newer: USB 3 class (a Pi 5 can do more, never less).
    return replace(PI4, model=m)


def detect(env: dict[str, str] | None = None, files: tuple[Path, ...] = MODEL_FILES) -> Board:
    """The board this runs on. SDRBOX_BOARD=pc|pi3|pi4 overrides the detection."""
    env = os.environ if env is None else env
    forced = env.get("SDRBOX_BOARD", "").strip().lower()
    if forced:
        if forced not in BOARDS:
            raise ValueError(f"SDRBOX_BOARD must be one of {', '.join(BOARDS)}, got {forced!r}")
        return BOARDS[forced]
    for f in files:
        try:
            return from_model(f.read_text(errors="replace"))
        except OSError:
            continue
    return PC


def station_rate(st) -> int | None:
    """Sample rate a station streams at: its own, else its decoder's default."""
    if st.rate:
        return int(st.rate)
    if st.run == "decoder":
        return DEFAULT_RATE.get(st.decoder or "")
    if st.run == "recorder":
        return 2_400_000  # record-iq.sh's default
    return None


@dataclass(frozen=True)
class Finding:
    station: str
    status: str  # PASS WARN FAIL
    detail: str


def assess(board: Board, conf, drivers: dict[str, str]) -> list[Finding]:
    """Check the autostart stations against the board.

    `drivers` maps device name -> driver (from the plugged-in device, or the
    stations file's match). A rate above the board's cap is a FAIL; a total
    above the USB budget is a WARN (the radios may still work, with drops).
    """
    if board.usb_budget is None:
        return []
    out: list[Finding] = []
    total = 0.0
    for name in conf.devices:
        st = conf.autostart_station(name)
        driver = drivers.get(name, "")
        if st is None or driver not in BYTES_PER_SAMPLE:
            continue
        rate = station_rate(st)
        if rate is None:
            continue
        cap = board.cap(driver)
        if cap and rate > cap:
            out.append(
                Finding(
                    st.name,
                    "FAIL",
                    f"{driver} at {msps(rate)}; a {board.model} keeps up with "
                    f"{msps(cap)} at most. Lower 'rate' or run it on the main box",
                )
            )
        total += rate * BYTES_PER_SAMPLE[driver]
    share = total / board.usb_budget
    status = "PASS" if share <= 0.8 else "WARN"
    detail = f"autostart stations stream {total / 1e6:.1f} MB/s, {share:.0%} of the USB budget"
    if status == "WARN":
        detail += "; expect dropped samples. Move a station to the main box or lower its rate"
    out.append(Finding("usb budget", status, detail))
    return out


def throttled(runner=run_control) -> str | None:
    """Raspberry Pi undervoltage/throttling flags from `vcgencmd get_throttled`.

    Returns None when not on a Pi, "" when all is well, else a description.
    Undervoltage is the usual cause of radios that drop off a Pi's USB.
    """
    if shutil.which("vcgencmd") is None:
        return None
    try:
        res = runner(["vcgencmd", "get_throttled"], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    try:
        value = int(res.stdout.strip().split("=")[-1], 16)
    except ValueError:
        return None
    return describe_throttled(value)


THROTTLE_BITS = {
    0: "under-voltage now",
    1: "ARM frequency capped now",
    2: "throttled now",
    3: "soft temperature limit now",
    16: "under-voltage has occurred since boot",
    17: "frequency capping has occurred",
    18: "throttling has occurred",
    19: "soft temperature limit has occurred",
}


def describe_throttled(value: int) -> str:
    return ", ".join(text for bit, text in THROTTLE_BITS.items() if value & (1 << bit))


def _drivers(conf, found) -> dict[str, str]:
    from . import config as cfg

    out = {}
    for name, r in cfg.resolve(conf, found).items():
        out[name] = r.device.driver if r.device else r.spec.match.get("driver", "")
    return out


def cmd_board(args, out) -> int:
    from . import config as cfg

    board = detect()
    out.write(f"Board: {board.model} ({board.key})")
    out.write(", edge-node profile\n" if board.edge else ", full profile\n")
    if board.advice:
        out.write(f"  {board.advice}\n")
    if board.max_rate:
        rates = ", ".join(f"{d} {msps(r)}" for d, r in board.max_rate.items())
        out.write(f"  Reliable rates: {rates}\n")
    flags = throttled()
    if flags:
        out.write(f"  WARN power: {flags}. Use the official supply and a powered USB hub\n")
    elif flags == "":
        out.write("  Power: no under-voltage or throttling since boot\n")
    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        out.write(f"(no stations to check: {exc})\n")
        return 0
    found = []
    if args.simulate is not None:
        from .cli import make_backend

        found = make_backend(args.simulate).enumerate()
    worst = 0
    from . import usbload

    links = usbload.check(conf, cfg.resolve(conf, found)) if not board.edge else []
    for f in [*assess(board, conf, _drivers(conf, found)), *links]:
        out.write(f"  {f.status:<4} {f.station}: {f.detail}\n")
        worst = max(worst, {"PASS": 0, "WARN": 0, "FAIL": 1}[f.status])
    if not board.edge and not links:
        out.write("  Fewer than two radios on USB 2: nothing for them to share.\n")
    return worst


def add_commands(sub) -> None:
    p = sub.add_parser(
        "board",
        help="show the computer's limits (PC, Raspberry Pi 3 or 4) and check the stations",
    )
    p.set_defaults(func=cmd_board)


def make_extension(args, conf, manager):
    """Adds the board check and Pi power flags, or a PC's shared USB links, to the
    periodic health check."""
    from . import usbload
    from .health import Result

    board = detect()

    def shared_links() -> list:
        running = {st.device: st for st in manager.running_stations()}
        found = usbload.check(manager.config, manager.resolved, running=running)
        return [Result("board", f.station, f.status, f.detail) for f in found]

    if not board.edge:
        manager.health_checks.append(shared_links)
        return None

    def check() -> list:
        found = [r.device for r in manager.resolved.values() if r.device]
        results = [
            Result("board", f.station, f.status, f.detail)
            for f in assess(board, manager.config, _drivers(manager.config, found))
        ]
        flags = throttled()
        if flags:
            results.append(Result("board", "power", "WARN", flags))
        elif flags == "":
            results.append(Result("board", "power", "PASS", "no under-voltage since boot"))
        return results

    manager.health_checks.append(check)
    return None

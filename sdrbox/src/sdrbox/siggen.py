"""A small clock generator as a test signal for the receivers.

`sdrbox siggen` drives a Si5351A board (Adafruit 5640) over I2C: through a USB adapter with a
MCP2221A chip (Adafruit 4471), or on a computer's own I2C pins. It makes a square wave from
8 kHz to 160 MHz, whose odd multiples reach further up. By cable and an attenuator it goes into
a radio: is the radio deaf, how far is its clock off, does a filter or a converter work.

    status      is the generator there, what does it do
    on          a signal until Ctrl-C, or for a time
    off         silence, also after a program that was killed
    check       a signal, and what one radio makes of it (sdrdsp bench)
    calibrate   the error of the generator's own crystal, against a radio on the GPS clock

The generator is strong for a receiver: up to about 14 dBm, where a HackRF stands -5 dBm. So
nothing is switched on until the attenuator in the cable has been named. It is no transmitter:
a square wave on an antenna would be heard on all its multiples.

Two ways lead to the adapter. A kernel with the driver hid_mcp2221 (Debian, Ubuntu) offers it
as /dev/i2c-N; without that driver (Raspberry Pi OS) this speaks its USB protocol itself, over
/dev/hidrawN. Register numbers are those of Silicon Labs' AN619 and Microchip's data sheet.
"""

from __future__ import annotations

import contextlib
import math
import os
import select
import signal
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any, Protocol

from .units import format_hz, parse_freq

ADDRESS = 0x60
CRYSTAL = 25_000_000
LOWEST, HIGHEST = 8_000, 160_000_000
MULTIPLES = (1, 3, 5, 7, 9)  # of a square wave; the ninth is 19 dB weaker
MOST = 1_048_575  # of the numerator and denominator in its dividers
VCO = (600_000_000, 900_000_000)
DRIVES = {2: 0, 4: 1, 6: 2, 8: 3}  # milliamperes
MOST_DBM = 14  # at 8 mA into 50 ohm, on the safe side
LEAST_DB = 30  # attenuator: leaves -16 dBm, which no radio here minds
MOST_DB = 120
MOST_PPM = 200.0
SYSFS_I2C, SYSFS_HID, DEV = Path("/sys/class/i2c-dev"), Path("/sys/class/hidraw"), Path("/dev")
KERNEL_NAME = "MCP2221 usb-i2c bridge"
USB_ID = ("04d8", "00dd")
SPEED = 100_000
NONE = (
    "no signal generator found: is the USB adapter (MCP2221A) plugged in and the Si5351A board "
    "on its cable? (docs/signal-generator.md)"
)


class SiggenError(Exception):
    pass


# -- the way to the chip -------------------------------------------------------------


class Bus(Protocol):
    path: str

    def write(self, data: bytes) -> None: ...
    def read(self, register: int, count: int) -> bytes: ...
    def close(self) -> None: ...


def _open(path: str) -> int:
    try:
        return os.open(path, os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    except PermissionError:
        raise SiggenError(
            f"no permission to open {path}: install the sdr-box udev rule (group plugdev) "
            "or run as root"
        ) from None
    except OSError as exc:
        raise SiggenError(f"cannot open {path}: {exc.strerror or exc}") from None


class KernelBus:
    """/dev/i2c-N"""

    SLAVE = 0x0703  # linux/i2c-dev.h: refuses a chip that a kernel driver uses

    def __init__(self, path: str):
        import fcntl

        self.path, self.fd = path, _open(path)
        try:
            fcntl.ioctl(self.fd, self.SLAVE, ADDRESS)
        except OSError as exc:
            self.close()
            raise SiggenError(f"cannot use {path}: {exc.strerror or exc}") from None

    def write(self, data: bytes) -> None:
        try:
            if os.write(self.fd, data) == len(data):
                return
            why = "cut short"
        except OSError as exc:
            why = exc.strerror or str(exc)
        raise SiggenError(f"the generator does not answer on {self.path}: {why}")

    def read(self, register: int, count: int) -> bytes:
        self.write(bytes((register,)))
        try:
            got = os.read(self.fd, count)
        except OSError as exc:
            raise SiggenError(f"the generator does not answer: {exc.strerror or exc}") from None
        if len(got) != count:
            raise SiggenError("the generator's answer was cut short")
        return got

    def close(self) -> None:
        os.close(self.fd)


class UsbBus:
    """The MCP2221A by its own protocol: 64 bytes there, 64 bytes back."""

    REPORT = 64
    STATUS, WRITE, READ, FETCH = 0x10, 0x90, 0x91, 0x40
    NACK = 0x40  # in byte 20 of the status

    def __init__(self, path: str, fd: int | None = None):
        self.path, self.fd = path, _open(path) if fd is None else fd
        try:
            self._ask(bytes((self.STATUS, 0, 0x10)))  # what an earlier program left undone
            time.sleep(0.001)
            self._ask(bytes((self.STATUS, 0, 0, 0x20, 12_000_000 // SPEED - 3)))
        except SiggenError:
            self.close()
            raise

    def _answer(self, timeout: float) -> bytes | None:
        if not select.select([self.fd], [], [], timeout)[0]:
            return None
        if got := os.read(self.fd, self.REPORT):
            return got
        raise SiggenError("the USB adapter is gone")

    def _ask(self, command: bytes, timeout: float = 1.0) -> bytes:
        try:
            while self._answer(0):  # a late answer to another command
                pass
            os.write(self.fd, b"\0" + command.ljust(self.REPORT, b"\0"))
            end = time.monotonic() + timeout
            while (left := end - time.monotonic()) > 0:
                got = self._answer(left)
                if got and len(got) == self.REPORT and got[0] == command[0]:
                    return got
        except OSError as exc:
            raise SiggenError(f"the USB adapter failed: {exc.strerror or exc}") from None
        raise SiggenError("the USB adapter does not answer")

    def _start(self, command: int, length: int, data: bytes = b"") -> None:
        """Begin a transfer and wait until it is over."""
        head = bytes((command, length & 255, length >> 8, ADDRESS << 1))
        for _ in range(3):
            if self._ask(head + data)[1] == 0:
                break
            self._ask(bytes((self.STATUS, 0, 0x10)))
            time.sleep(0.001)
        else:
            raise SiggenError("the USB adapter is busy with another program")
        if command == self.READ:
            return  # its state tells nothing until the bytes are fetched
        for _ in range(50):
            got = self._ask(bytes((self.STATUS,)))
            if got[20] & self.NACK:
                break
            if got[8] == 0:
                return
            time.sleep(0.001)
        self._ask(bytes((self.STATUS, 0, 0x10)))
        raise SiggenError("the USB adapter is there, but no Si5351A answers on its cable")

    def write(self, data: bytes) -> None:
        self._start(self.WRITE, len(data), data)

    def read(self, register: int, count: int) -> bytes:
        self.write(bytes((register,)))
        self._start(self.READ, count)
        for _ in range(50):
            got = self._ask(bytes((self.FETCH,)))
            if got[1] == 0 and got[3] == count:
                return got[4 : 4 + count]
            time.sleep(0.001)
        self._ask(bytes((self.STATUS, 0, 0x10)))
        raise SiggenError("no answer from the generator")

    def close(self) -> None:
        os.close(self.fd)


def find(i2c: Path = SYSFS_I2C, hid: Path = SYSFS_HID, dev: Path = DEV) -> list[tuple[str, str]]:
    """("kernel" or "usb", path) of each MCP2221A. Other I2C buses are never touched: writing
    to a chip that happens to have the same address could change a computer's voltages."""
    found = []
    with contextlib.suppress(OSError):
        for d in sorted(i2c.iterdir()):
            with contextlib.suppress(OSError):
                if (d / "name").read_text().strip() == KERNEL_NAME:
                    found.append(("kernel", str(dev / d.name)))
    with contextlib.suppress(OSError):
        for d in sorted(hid.iterdir()):
            with contextlib.suppress(OSError):
                for line in (d / "device" / "uevent").read_text(errors="replace").splitlines():
                    parts = line.removeprefix("HID_ID=").lower().split(":")
                    if len(parts) == 3 and (parts[1][-4:], parts[2][-4:]) == USB_ID:
                        found.append(("usb", str(dev / d.name)))
    return found


def connect(path: str | None = None) -> Bus:
    if not sys.platform.startswith("linux"):
        raise SiggenError("the signal generator needs Linux")
    if path:
        return UsbBus(path) if "hidraw" in path else KernelBus(path)
    found = find()
    if not found:
        raise SiggenError(NONE)
    if len(found) > 1:
        names = ", ".join(p for _, p in found)
        raise SiggenError(f"more than one USB adapter is there ({names}): choose with --bus")
    kind, path = found[0]
    return KernelBus(path) if kind == "kernel" else UsbBus(path)


# -- the arithmetic ------------------------------------------------------------------


def _divider(ratio: Fraction, r: int = 0, by4: bool = False) -> bytes:
    """The eight registers of one of its dividers, for a ratio a + b/c."""
    a = int(ratio)
    b, c = (ratio - a).numerator, (ratio - a).denominator
    part = 128 * b // c
    p1, p2, p3 = 128 * a + part - 512, 128 * b - c * part, c
    if by4:
        p1, p2, p3 = 0, 0, 1
    return bytes(
        (
            p3 >> 8 & 255,
            p3 & 255,
            r << 4 | (0b11 << 2 if by4 else 0) | p1 >> 16 & 3,
            p1 >> 8 & 255,
            p1 & 255,
            (p3 >> 16 & 15) << 4 | p2 >> 16 & 15,
            p2 >> 8 & 255,
            p2 & 255,
        )
    )


@dataclass(frozen=True)
class Tuning:
    hertz: float  # what comes out, by the crystal's assumed frequency
    pll: Fraction
    divider: int
    r: int  # halvings after it


def tune(hertz: float, ppm: float = 0.0) -> Tuning:
    """The dividers for a frequency. The output divides by an even whole number, which gives
    the cleanest signal; the fraction is in the loop."""
    if not LOWEST <= hertz <= HIGHEST:
        raise SiggenError(f"the generator makes {format_hz(LOWEST)} to {format_hz(HIGHEST)}")
    if not abs(ppm) <= MOST_PPM:
        raise SiggenError(f"a crystal is not {ppm:g} ppm off")
    crystal = Fraction(CRYSTAL) * (1 + Fraction(ppm).limit_denominator(10**6) / 10**6)
    want = Fraction(hertz).limit_denominator(1000)
    r = 0
    while want * 2**r * 2048 < VCO[0]:
        r += 1
    fast = want * 2**r
    if fast > 150_000_000:
        divider = 4
    elif fast > 112_500_000:
        divider = 6  # 4 and 6 are allowed as whole numbers only
    else:
        divider = min(2048, int(VCO[1] / fast) // 2 * 2)
    pll = (fast * divider / crystal).limit_denominator(MOST)
    return Tuning(float(pll * crystal / divider / 2**r), pll, divider, r)


def tone(hertz: float) -> tuple[float, int]:
    """What to make so that a signal appears at a frequency: itself, or an odd part of it."""
    for n in MULTIPLES:
        if LOWEST <= hertz / n <= HIGHEST:
            return hertz / n, n
    raise SiggenError(
        f"the generator reaches {format_hz(LOWEST)} to {format_hz(HIGHEST * MULTIPLES[-1])}"
    )


# -- the chip ------------------------------------------------------------------------


class Generator:
    """The first output (CLK0) of a Si5351A. The other two stay off."""

    def __init__(self, bus: Bus, wait: Callable[[float], None] = time.sleep):
        self.bus, self.wait = bus, wait

    def _set(self, register: int, *values: int) -> None:
        self.bus.write(bytes((register, *values)))

    def off(self) -> None:
        self._set(3, 0xFF)  # outputs closed
        self._set(16, *[0x80] * 8)  # and without power

    def ready(self) -> None:
        for _ in range(100):
            if not self.bus.read(0, 1)[0] & 0x80:
                return
            self.wait(0.01)
        raise SiggenError("the generator does not finish its start")

    def on(self, tuning: Tuning, milliamperes: int = 2) -> None:
        self.ready()
        self.off()
        self._set(183, 0xD2)  # load of the crystal: 10 pF, as on Adafruit's board
        self._set(15, 0)  # both loops run from the crystal
        self._set(149, 0)  # no spreading of the spectrum
        self.bus.write(bytes((26,)) + _divider(tuning.pll))
        by4 = tuning.divider == 4
        self.bus.write(bytes((42,)) + _divider(Fraction(tuning.divider), tuning.r, by4))
        self._set(16, 0x40 | 0x0C | DRIVES[milliamperes])  # whole-number mode, loop A, on
        self._set(177, 0x20)  # start the loop again
        self._set(3, 0xFE)  # open CLK0 alone
        self.wait(0.01)
        if self.bus.read(0, 1)[0] & 0xA0:  # starting, or loop A has no lock
            self.off()
            raise SiggenError("the generator's loop does not lock: is this a Si5351A?")

    def state(self) -> dict:
        """What it does now, read from the chip."""
        self.ready()
        lock = not self.bus.read(0, 1)[0] & 0x20
        open_, control = self.bus.read(3, 1)[0], self.bus.read(16, 1)[0]
        if open_ & 1 or control & 0x80:
            return {"on": False}
        pll, out = self.bus.read(26, 8), self.bus.read(42, 8)
        divider = Fraction(4) if out[2] >> 2 & 3 == 3 else ratio(out)
        hertz = CRYSTAL * ratio(pll) / divider / 2 ** (out[2] >> 4 & 7) if divider else 0
        drive = next(ma for ma, bits in DRIVES.items() if bits == control & 3)
        return {"on": True, "hertz": float(hertz), "milliamperes": drive, "locked": lock}


def ratio(r: bytes) -> Fraction:
    """The other way round from `_divider`: a + b/c is (P1 + 512 + P2/P3) / 128."""
    p1 = (r[2] & 3) << 16 | r[3] << 8 | r[4]
    p2 = (r[5] & 15) << 16 | r[6] << 8 | r[7]
    p3 = r[5] >> 4 << 16 | r[0] << 8 | r[1]
    return (p1 + 512 + Fraction(p2, p3)) / 128 if p3 else Fraction(0)


class SimulatedBus:
    """A Si5351A that only keeps its registers (`sdrbox --simulate ... siggen`)."""

    path = "simulated"

    def __init__(self) -> None:
        self.r = bytearray(256)
        self.r[3], self.r[16] = 0xFF, 0x80

    def write(self, data: bytes) -> None:
        self.r[data[0] : data[0] + len(data) - 1] = data[1:]

    def read(self, register: int, count: int) -> bytes:
        return bytes(self.r[register : register + count])

    def close(self) -> None:
        pass


# -- commands ------------------------------------------------------------------------


def _file(command: bool = True) -> Any:
    from .userdata import JsonFile, box_file, default_file

    return JsonFile((box_file if command else default_file)("siggen.json"))


def crystal_ppm(file: Any) -> float:
    """The measured error of the generator's crystal, 0 before `calibrate`."""
    got = (file.load().get("crystal") or {}).get("ppm")
    ok = isinstance(got, int | float) and not isinstance(got, bool) and abs(got) <= MOST_PPM
    return float(got) if ok else 0.0


def attenuator(text: str) -> float:
    """The attenuator somebody names. Too little of it can destroy a radio."""
    try:
        db = float(text.lower().removesuffix("db"))
    except ValueError:
        db = math.nan
    if not LEAST_DB <= db <= MOST_DB:
        raise SiggenError(
            f"at least {LEAST_DB} dB must be in the cable between generator and radio: the "
            f"generator gives up to {MOST_DBM} dBm, and more than -5 dBm can destroy a HackRF"
        )
    return db


@contextlib.contextmanager
def _ends() -> Iterator[threading.Event]:
    """An event that Ctrl-C, a closed terminal and `kill` set, so that the signal goes off."""
    event = threading.Event()
    before = {}
    for name in ("SIGINT", "SIGTERM", "SIGHUP"):
        if (number := getattr(signal, name, None)) is not None:
            with contextlib.suppress(ValueError):  # not in the main thread
                before[number] = signal.signal(number, lambda *_: event.set())
    try:
        yield event
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@contextlib.contextmanager
def playing(gen: Generator, tuning: Tuning, milliamperes: int) -> Iterator[None]:
    """The signal, and silence afterwards whatever happens."""
    try:
        gen.on(tuning, milliamperes)
        yield
    finally:
        try:
            gen.off()
        except SiggenError as exc:
            raise SiggenError(
                f"{exc}. The generator may still be on: unplug it, or run `sdrbox siggen off`"
            ) from None


def _connect(args) -> Bus:
    return SimulatedBus() if args.simulate is not None else connect(args.bus)


def _level(db: float, milliamperes: int, n: int) -> str:
    loss = db + 20 * math.log10(n)
    return f"at most {MOST_DBM - loss:.0f} dBm at the radio, with {milliamperes} mA and {db:g} dB"


def cmd_siggen(args, out=sys.stdout) -> int:
    try:
        return args.siggen(args, out)
    except (SiggenError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 1


def _status(args, out) -> int:
    bus = _connect(args)
    try:
        s = Generator(bus).state()
    finally:
        bus.close()
    ppm = crystal_ppm(_file())
    out.write(f"Si5351A at {bus.path}: ")
    if s["on"]:
        lock = "" if s["locked"] else ", NOT LOCKED"
        hertz = format_hz(round(s["hertz"] * (1 + ppm / 1e6), 1))
        out.write(f"on, {hertz}, {s['milliamperes']} mA{lock}\n")
    else:
        out.write("off\n")
    known = f"{ppm:+.2f} ppm, corrected" if ppm else "not measured (sdrbox siggen calibrate)"
    out.write(f"Error of its crystal: {known}\n")
    return 0


def _off(args, out) -> int:
    bus = _connect(args)
    try:
        Generator(bus).off()
    finally:
        bus.close()
    out.write("off\n")
    return 0


def _on(args, out) -> int:
    from .scheduler import parse_duration

    db = attenuator(args.attenuator)
    seconds = parse_duration(args.time).total_seconds() if args.time else None
    want = parse_freq(args.freq)
    hertz, n = tone(want)
    tuning = tune(hertz, crystal_ppm(_file()))
    bus = _connect(args)
    try:
        with _ends() as ended, playing(Generator(bus), tuning, args.drive):
            out.write(f"on: {format_hz(want)}, {_level(db, args.drive, n)}\n")
            if n > 1:
                out.write(
                    f"That is {n} times {format_hz(hertz)}, which is the strongest signal in "
                    "the cable.\n"
                )
            out.write("Ctrl-C ends it.\n")
            out.flush()
            ended.wait(seconds)
    finally:
        bus.close()
    out.write("off\n")
    return 0


def _radio(args) -> tuple[Any, dict]:
    from . import config as cfg
    from .cli import make_backend
    from .inventory import discover_radios

    try:
        conf = cfg.load(args.config)
    except cfg.ConfigError as exc:
        raise SiggenError(str(exc)) from None
    if args.radio not in conf.devices:
        names = ", ".join(conf.devices) or "none"
        raise SiggenError(f"no radio {args.radio!r} in the stations file (there are: {names})")
    return conf, cfg.resolve(conf, discover_radios(make_backend(args.simulate), conf))


def _listen(args, conf, resolved, gen: Generator, want: float, ppm: float, runner) -> Any:
    """One frequency: make it, and let the radio measure it (bench.py)."""
    from . import bench

    hertz, _ = tone(want)
    plans, skipped = bench.plan(
        conf,
        resolved,
        [args.radio],
        freq=want - 100e3 if want > 200e3 else want + 100e3,  # beside the radio's own middle
        carrier=want,
        seconds=args.seconds,
        simulate=args.simulate is not None,
    )
    if not plans:
        raise SiggenError("; ".join(skipped))
    with playing(gen, tune(hertz, ppm), args.drive):
        (got,) = bench.execute(plans, runner=runner or bench.run)
    if got.result is None:
        tail = (got.output.strip().splitlines() or ["no output"])[-1]
        raise SiggenError(f"{args.radio} could not be read (does a station use it?): {tail}")
    return got.result


def _check(args, out, runner=None) -> int:
    from .cli import _table

    attenuator(args.attenuator)
    wanted = [parse_freq(f) for f in args.freq]
    ppm = crystal_ppm(_file())
    for want in wanted:
        tune(tone(want)[0], ppm)  # a mistake is told before anything is switched on
    conf, resolved = _radio(args)
    bus = _connect(args)
    rows, deaf = [["FREQUENCY", "SIGNAL", "ABOVE NOISE", "OFF BY"]], 0
    try:
        with _ends() as ended:
            for want in wanted:
                if ended.is_set():
                    break
                r = _listen(args, conf, resolved, Generator(bus), want, ppm, runner)
                n = tone(want)[1]
                heard = r.get("ppm") is not None
                deaf += not heard
                snr = r.get("carrier_snr_db")
                rows.append(
                    [
                        format_hz(want) + (f" ({n} x {format_hz(want / n)})" if n > 1 else ""),
                        "heard" if heard else "not heard",
                        f"{snr:.0f} dB" if heard and snr is not None else "",
                        f"{r['ppm']:+.2f} ppm" if heard else "",
                    ]
                )
    finally:
        bus.close()
    _table(rows, out)
    if not ppm:
        out.write(
            "The generator's own crystal is not measured, so it may be the one that is off, by "
            "up to about 30 ppm (sdrbox siggen calibrate).\n"
        )
    return 1 if deaf else 0


def _calibrate(args, out, runner=None) -> int:
    from . import bench

    attenuator(args.attenuator)
    conf, resolved = _radio(args)
    if conf.devices[args.radio].clock != "external":
        raise SiggenError(
            f"{args.radio} does not run on the GPS clock (`clock: external` in the stations "
            "file), so it would only pass its own error on"
        )
    dev = resolved[args.radio].device
    if args.freq:
        want = parse_freq(args.freq)
    else:  # in the reach of the radio, and as high as the generator goes there by itself
        want = 144.3e6 if dev is None or dev.driver != "bladerf" else 432.9e6
    tune(tone(want)[0])
    bus = _connect(args)
    try:
        with _ends():
            r = _listen(args, conf, resolved, Generator(bus), want, 0.0, runner or bench.run)
    finally:
        bus.close()
    if r.get("ppm") is None:
        raise SiggenError(f"{args.radio} did not hear the signal at {format_hz(want)}")
    ppm = round(-r["ppm"], 3)  # to the radio, a fast generator looks like a slow radio
    if abs(ppm) > MOST_PPM:
        raise SiggenError(f"{ppm:+.1f} ppm cannot be the crystal: that was another signal")
    file = _file()
    try:
        file.update("crystal", {"ppm": ppm, "time": time.time(), "radio": args.radio})
    except OSError as exc:
        raise SiggenError(
            f"{ppm:+.2f} ppm, but it could not be kept in {file.path}: {exc.strerror or exc}"
        ) from None
    out.write(
        f"The generator's crystal is {ppm:+.2f} ppm off, measured with {args.radio}. This is "
        "corrected from now on. It moves by a few ppm with the temperature.\n"
    )
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser(
        "siggen", help="a Si5351A clock generator as test signal: by cable, never on an antenna"
    )
    p.add_argument("--bus", help="/dev/hidrawN or /dev/i2c-N, when it is not found by itself")
    q = p.add_subparsers(dest="siggen_cmd", required=True)

    def command(name: str, what: Callable, text: str) -> Any:
        c = q.add_parser(name, help=text)
        c.set_defaults(func=cmd_siggen, siggen=what)
        return c

    def signal_options(c: Any) -> None:
        c.add_argument(
            "--attenuator",
            required=True,
            metavar="DB",
            help=f"what is in the cable to the radio, at least {LEAST_DB} dB",
        )
        c.add_argument(
            "--drive", type=int, choices=list(DRIVES), default=2, help="strength in mA (default 2)"
        )

    def radio_options(c: Any) -> None:
        signal_options(c)
        c.add_argument("--seconds", type=float, default=5.0, help="listen so long (default 5)")

    command("status", _status, "is it there, what does it do")
    command("off", _off, "silence")
    c = command("on", _on, "a signal until Ctrl-C")
    c.add_argument("freq", help="8k to 160M; higher ones as an odd multiple, up to 1.44G")
    c.add_argument("--time", help="end by itself after 90s, 10m, 1h")
    signal_options(c)
    c = command("check", _check, "a signal, and what a radio makes of it")
    c.add_argument("radio", help="its name in the stations file")
    c.add_argument("freq", nargs="+", help="one or more frequencies, one after the other")
    radio_options(c)
    c = command("calibrate", _calibrate, "measure its crystal with a radio on the GPS clock")
    c.add_argument("radio", help="a radio with `clock: external`")
    c.add_argument("--freq", help="where to measure (default 144.3M, for a bladeRF 432.9M)")
    radio_options(c)

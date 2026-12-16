"""`sdrbox rtl-eeprom`: read, back up and set the few settings an RTL-SDR stick keeps.

An RTL2832U stick has no firmware to update: the chip runs a fixed program
from ROM. What it keeps is a small EEPROM (256 bytes) with the USB IDs, the
manufacturer, product and serial strings and a byte of flags. `rtl_eeprom`
reads and writes it:

    sdrbox rtl-eeprom                       every stick: strings, serial, tuner, flags
    sdrbox rtl-eeprom backup [INDEX]        save the EEPROM image(s) to the backups folder
    sdrbox rtl-eeprom bias on|off INDEX     bias-tee always on at plug-in (Blog driver)
    sdrbox rtl-eeprom restore FILE INDEX    write a saved image back

The bias-tee flag is the RTL-SDR Blog driver's: it reuses the "IR endpoint"
bit (byte 7, 0x02). When the bit is clear, the Blog librtlsdr turns the
bias-tee on as soon as the stick is opened and keeps it on. Other drivers
(osmocom's librtlsdr in Debian and Ubuntu) ignore the bit, and then the
bias-tee is only on while a program asks for it (`rtl_biast -b 1`). The Blog
`rtl_eeprom` calls it -b; the osmocom one writes the same bit with -i 0.

Before every write the EEPROM is saved under ~/.cache/sdrbox/firmware/backups
(with a .json note), and the write needs the stick's serial typed at the
prompt, like `sdrbox firmware flash`. Serials are set with `sdrbox rtl-serial`.

Never switch the bias-tee on with an antenna that is a DC short (a loop, many
folded dipoles and ADS-B antennas) connected straight to the stick: it puts
4.5 V across a short. An LNA or filter that takes power goes in between.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import rtlserial

Runner = rtlserial.Runner
Ask = Callable[[str], str]

EEPROM_SIZE = 256
STR_OFFSET = 9
FLAG_REMOTE_WAKEUP = 0x01
FLAG_IR = 0x02  # cleared = bias-tee always on, for the RTL-SDR Blog driver
TUNER_RE = re.compile(r"Found (.+?) tuner")
# The Blog V4 driver checks these strings before it uses the V4's own code paths.
V4_STRINGS = ("RTLSDRBlog", "Blog V4")


@dataclass
class Eeprom:
    valid: bool
    vendor_id: int = 0
    product_id: int = 0
    have_serial: bool = False
    flags: int = 0
    manufacturer: str = ""
    product: str = ""
    serial: str = ""

    @property
    def bias_always_on(self) -> bool:
        return self.valid and not self.flags & FLAG_IR


def _string(data: bytes, pos: int) -> tuple[str, int]:
    """A USB string descriptor at pos: length byte, 0x03, UTF-16LE characters."""
    if pos + 2 > len(data):
        return "", pos
    length = data[pos]
    if length < 2 or data[pos + 1] != 0x03 or pos + length > len(data):
        return "", pos + max(length, 2)
    return data[pos + 2 : pos + length].decode("utf-16-le", "replace"), pos + length


def parse(data: bytes) -> Eeprom:
    """The image `rtl_eeprom -r` saves (same layout as rtl_eeprom.c)."""
    if len(data) < 16 or data[0] != 0x28 or data[1] != 0x32:
        return Eeprom(False)
    manufacturer, pos = _string(data, STR_OFFSET)
    product, pos = _string(data, pos)
    serial, _ = _string(data, pos)
    return Eeprom(
        True,
        vendor_id=data[2] | data[3] << 8,
        product_id=data[4] | data[5] << 8,
        have_serial=data[6] == 0xA5,
        flags=data[7],
        manufacturer=manufacturer,
        product=product,
        serial=serial,
    )


@dataclass
class Reading:
    index: int
    eeprom: Eeprom | None
    image: bytes
    tuner: str
    blog_tool: bool  # rtl_eeprom is the RTL-SDR Blog build (has -b)
    error: str = ""


def dump(index: int, path: Path, runner: Runner, tool: str = "rtl_eeprom") -> Reading:
    """Read one stick's EEPROM into path (rtl_eeprom -r writes nothing to the stick)."""
    code, text = runner([tool, "-d", str(index), "-r", str(path)], 30.0, None)
    tuner = m.group(1) if (m := TUNER_RE.search(text)) else ""
    blog = "Bias Tee always on" in text
    if code != 0 or not path.exists() or path.stat().st_size != EEPROM_SIZE:
        last = (text.strip().splitlines() or ["no output"])[-1]
        return Reading(index, None, b"", tuner, blog, f"{tool} exit {code}: {last}")
    image = path.read_bytes()
    return Reading(index, parse(image), image, tuner, blog)


def warnings_for(r: Reading) -> list[str]:
    out: list[str] = []
    e = r.eeprom
    if e is None:
        return out
    if not e.valid:
        out.append("the EEPROM header is not an RTL2832U one (0x28 0x32): do not write it")
    if "R828D" in r.tuner and (e.manufacturer, e.product) != V4_STRINGS:
        out.append(
            "R828D tuner (an RTL-SDR Blog V4?) whose strings are not "
            f"{V4_STRINGS[0]!r} / {V4_STRINGS[1]!r}: the Blog V4 driver will not treat it as "
            f"a V4. Put them back with: rtl_eeprom -d {r.index} -m {V4_STRINGS[0]} "
            f'-p "{V4_STRINGS[1]}"'
        )
    if e.bias_always_on:
        out.append(
            "bias-tee always on is set: with the RTL-SDR Blog driver the stick puts 4.5 V on "
            "its antenna input whenever it is open"
        )
    return out


def describe(readings: list[Reading]) -> str:
    if not readings:
        return "No RTL-SDR stick found.\n"
    lines = []
    for r in readings:
        e = r.eeprom
        if e is None:
            lines.append(f"stick {r.index}: cannot read the EEPROM ({r.error})")
            continue
        flags = (
            f"bias-tee always on: {'yes' if e.bias_always_on else 'no'}, "
            f"remote wakeup: {'yes' if e.flags & FLAG_REMOTE_WAKEUP else 'no'}"
        )
        lines.append(
            f"stick {r.index}: {e.manufacturer or '?'} / {e.product or '?'}  serial "
            f"{e.serial or '-'}  USB {e.vendor_id:04x}:{e.product_id:04x}"
            + (f"  tuner {r.tuner}" if r.tuner else "")
        )
        lines.append(f"  {flags}")
        for w in warnings_for(r):
            lines.append(f"  warning: {w}")
    if readings and not any(r.blog_tool for r in readings):
        lines.append(
            "\nrtl_eeprom here is osmocom's: the bias-tee-always-on bit is honoured only by "
            "the RTL-SDR Blog driver (github.com/rtlsdrblog/rtl-sdr-blog)."
        )
    return "\n".join(lines) + "\n"


def backup_dir(args) -> Path:
    from .firmware import cache_dir

    return Path(getattr(args, "backup_dir", None) or cache_dir() / "backups")


def save(reading: Reading, folder: Path, reason: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    e = reading.eeprom or Eeprom(False)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    name = re.sub(r"[^A-Za-z0-9]", "", e.serial)[:8] or f"index{reading.index}"
    path = folder / f"rtlsdr-{name}-{stamp}.eeprom"
    path.write_bytes(reading.image)
    note = {
        "kind": "rtlsdr-eeprom",
        "index": reading.index,
        "serial": e.serial,
        "manufacturer": e.manufacturer,
        "product": e.product,
        "tuner": reading.tuner,
        "size": len(reading.image),
        "sha256": hashlib.sha256(reading.image).hexdigest(),
        "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "reason": reason,
    }
    path.with_suffix(".json").write_text(json.dumps(note, indent=2) + "\n")
    return path


def _sticks(args, out, runner: Runner) -> list[rtlserial.Stick] | None:
    sticks, raw = rtlserial.listing(runner, args.rtl_test)
    if not sticks:
        out.write("No RTL-SDR stick found.\n")
        if raw.strip():
            out.write(raw.strip().splitlines()[-1] + "\n")
        return None
    return sticks


def _read_all(args, runner: Runner, indexes: list[int], tmp: Path) -> list[Reading]:
    return [dump(i, tmp / f"{i}.bin", runner, args.rtl_eeprom) for i in indexes]


def _confirm(e: Eeprom, given: str | None, ask: Ask | None) -> bool:
    want = (e.serial or "").lower()
    if given is not None:
        return bool(want) and len(given) >= 4 and want.endswith(given.lower())
    if ask is None:
        return False
    a = ask(f"Type the last 4 characters of serial {e.serial} to write, anything else stops: ")
    a = a.strip().lower()
    return bool(want) and len(a) >= 4 and want.endswith(a)


def _tty_ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _one_stick(args, sticks: list[rtlserial.Stick]) -> str | None:
    """Why a write to args.index must not go ahead, or None."""
    indexes = [s.index for s in sticks]
    if args.index not in indexes:
        return f"no stick with index {args.index} (found {', '.join(map(str, indexes))})"
    if len(sticks) > 1 and not args.several:
        return (
            f"{len(sticks)} sticks are plugged in and indexes follow USB order: plug in only "
            "the stick to change, or add --several if you are sure which one it is"
        )
    return None


def cmd_rtl_eeprom(args, out, runner: Runner = rtlserial.run, ask: Ask | None = None) -> int:
    import sys

    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    sticks = _sticks(args, out, runner)
    if sticks is None:
        return 1
    with tempfile.TemporaryDirectory(prefix="sdrbox-rtl-") as tmp_name:
        tmp = Path(tmp_name)
        if args.action in (None, "status"):
            readings = _read_all(args, runner, [s.index for s in sticks], tmp)
            out.write(describe(readings))
            return 0 if all(r.eeprom for r in readings) else 1
        if args.action == "backup":
            wanted = [args.index] if args.index is not None else [s.index for s in sticks]
            code = 0
            for r in _read_all(args, runner, wanted, tmp):
                if r.eeprom is None:
                    out.write(f"stick {r.index}: {r.error}\n")
                    code = 1
                    continue
                out.write(f"stick {r.index}: {save(r, backup_dir(args), 'backup')}\n")
            return code
        return _write(args, out, runner, ask, sticks, tmp)


def _write(args, out, runner: Runner, ask: Ask | None, sticks, tmp: Path) -> int:
    if args.index is None:
        out.write(f"usage: sdrbox rtl-eeprom {args.action} ... INDEX\n")
        return 2
    if reason := _one_stick(args, sticks):
        out.write(f"error: {reason}\n")
        return 2
    reading = dump(args.index, tmp / "before.bin", runner, args.rtl_eeprom)
    e = reading.eeprom
    if e is None or not e.valid:
        out.write(f"error: cannot read a valid EEPROM from stick {args.index} ({reading.error})\n")
        return 1
    if args.action == "bias":
        on = args.value == "on"
        if e.bias_always_on == on:
            out.write(f"stick {args.index}: bias-tee always on is already {args.value}\n")
            return 0
        flag = ("-b", "1" if on else "0") if reading.blog_tool else ("-i", "0" if on else "1")
        argv = [args.rtl_eeprom, "-d", str(args.index), *flag]
        title = f"bias-tee always on: {'no -> yes' if on else 'yes -> no'}"
        warns = []
        if on:
            warns.append(
                "the stick will put 4.5 V on its antenna input whenever a program opens it: "
                "never with a DC-short antenna (loop, folded dipole, many ADS-B antennas) "
                "connected directly; an LNA or filter that takes power goes in between"
            )
        if not reading.blog_tool:
            warns.append(
                "only the RTL-SDR Blog driver acts on this bit; with this box's osmocom "
                "librtlsdr nothing changes until that driver is installed"
            )
    else:  # restore
        path = Path(args.file)
        try:
            image = path.read_bytes()
        except OSError as exc:
            out.write(f"error: {exc}\n")
            return 1
        new = parse(image)
        if len(image) != EEPROM_SIZE or not new.valid:
            out.write(f"error: {path} is not a 256-byte RTL2832U EEPROM image\n")
            return 1
        argv = [args.rtl_eeprom, "-d", str(args.index), "-w", str(path)]
        title = (
            f"restore {path.name}: {new.manufacturer} / {new.product} serial {new.serial} "
            f"(now {e.manufacturer} / {e.product} serial {e.serial})"
        )
        warns = []
        if new.serial != e.serial:
            warns.append(f"the image is from serial {new.serial}, this stick is {e.serial}")
    out.write(f"stick {args.index} ({e.manufacturer} / {e.product}, serial {e.serial})\n")
    out.write(f"  change: {title}\n")
    for w in warns:
        out.write(f"  warning: {w}\n")
    out.write(f"  step:   {' '.join(argv)}\n")
    if args.dry_run:
        out.write("Dry run: nothing written.\n")
        return 0
    if not _confirm(e, args.confirm, ask):
        out.write(
            "Not confirmed: nothing written. Type the serial at the prompt, or pass "
            "--confirm <last 4+ characters of the serial>.\n"
        )
        return 3
    saved = save(reading, backup_dir(args), f"before {args.action}")
    out.write(f"  saved the EEPROM first: {saved}\n")
    # rtl_eeprom asks "Write new configuration to device [y/n]?" before writing.
    code, text = runner(argv, 30.0, "y\n")
    if code != 0 or "successfully written" not in text:
        tail = (text.strip().splitlines() or ["no output"])[-1]
        out.write(
            f"error: {args.rtl_eeprom} failed ({code}): {tail}\n"
            "Is something else using the stick? Stop sdrbox and OpenWebRX+ first.\n"
            f"Put the old EEPROM back with: sdrbox rtl-eeprom restore {saved} {args.index}\n"
        )
        return 1
    out.write("Written. Unplug the stick and plug it back in.\n")
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser(
        "rtl-eeprom", help="RTL-SDR sticks: read, back up and set EEPROM settings (bias-tee)"
    )
    p.add_argument(
        "action", nargs="?", choices=("status", "backup", "bias", "restore"), default="status"
    )
    p.add_argument(
        "rest", nargs="*", help="bias: on|off INDEX; restore: FILE INDEX; backup: [INDEX]"
    )
    p.add_argument("--several", action="store_true", help="allow a write with several sticks in")
    p.add_argument(
        "--confirm",
        metavar="SERIAL",
        help="last 4+ characters of the serial, instead of the prompt",
    )
    p.add_argument("--dry-run", action="store_true", help="show the change, write nothing")
    p.add_argument("--backup-dir", help="where EEPROM images are saved")
    p.add_argument("--rtl-test", default="rtl_test", help=argparse.SUPPRESS)
    p.add_argument("--rtl-eeprom", default="rtl_eeprom", help=argparse.SUPPRESS)
    p.set_defaults(func=_dispatch)


def _dispatch(args, out, runner: Runner = rtlserial.run, ask: Ask | None = None) -> int:
    """Turn the positional words into index / value / file."""
    rest = list(args.rest)
    args.index, args.value, args.file = None, None, None
    try:
        if args.action == "bias":
            if len(rest) != 2 or rest[0] not in ("on", "off"):
                raise ValueError("usage: sdrbox rtl-eeprom bias on|off INDEX")
            args.value, args.index = rest[0], int(rest[1])
        elif args.action == "restore":
            if len(rest) != 2:
                raise ValueError("usage: sdrbox rtl-eeprom restore FILE INDEX")
            args.file, args.index = rest[0], int(rest[1])
        elif rest:
            if args.action != "backup" or len(rest) != 1:
                raise ValueError("usage: sdrbox rtl-eeprom [status | backup [INDEX]]")
            args.index = int(rest[0])
    except ValueError as exc:
        msg = str(exc) if str(exc).startswith("usage") else f"not an index: {exc}"
        out.write(msg + "\n")
        return 2
    return cmd_rtl_eeprom(args, out, runner, ask)

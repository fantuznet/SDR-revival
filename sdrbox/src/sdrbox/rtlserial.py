"""`sdrbox rtl-serial`: give each RTL-SDR stick its own serial number.

Most RTL sticks leave the factory with serial 00000001, so with two or three
plugged in, sdrbox (and readsb, rtl_433, OpenWebRX+) cannot tell which is
which, and the order of USB indexes changes from boot to boot. The serial
lives in the stick's EEPROM and `rtl_eeprom -s` rewrites it; after that the
stations file matches each stick by serial:

    sdrbox rtl-serial                       list sticks, flag duplicate serials
    sdrbox rtl-serial set 0 00001090        write serial 00001090 to stick 0

Rename one stick at a time with only that stick plugged in: indexes follow
USB enumeration, so with several identical sticks you cannot know which
one index 0 is. `set` refuses when more than one stick is plugged in unless
--several is given. Stop whatever uses the sticks first (`sudo systemctl
stop sdrbox`, docker stop openwebrx), then unplug and replug the stick so
the new serial is read.

A serial that says what the stick does is easy to read in logs, e.g.
00001090 for ADS-B, 00000433 for ISM, 00000144 for 2 m. Up to 8 letters or
digits.
"""

from __future__ import annotations

import argparse
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass

# rtl_test / rtl_eeprom list sticks as "  0:  Realtek, RTL2838UHIDIR, SN: 00000001".
LINE_RE = re.compile(r"^\s*(\d+):\s+(.*?),\s*(.*?),\s*SN:\s*(\S*)\s*$")
SERIAL_RE = re.compile(r"^[A-Za-z0-9]{1,8}$")

Runner = Callable[[Sequence[str], float, str | None], tuple[int, str]]


def run(argv: Sequence[str], timeout: float, stdin: str | None = None) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            list(argv),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"no answer after {timeout:g} s"
    except OSError as exc:
        return 127, f"cannot run {argv[0]}: {exc}"
    return proc.returncode, proc.stdout + proc.stderr


@dataclass(frozen=True)
class Stick:
    index: int
    vendor: str
    product: str
    serial: str


def parse(output: str) -> list[Stick]:
    sticks = []
    for line in output.splitlines():
        if m := LINE_RE.match(line):
            sticks.append(Stick(int(m[1]), m[2].strip(), m[3].strip(), m[4]))
    return sticks


def duplicates(sticks: Sequence[Stick]) -> dict[str, list[int]]:
    seen: dict[str, list[int]] = {}
    for s in sticks:
        seen.setdefault(s.serial, []).append(s.index)
    return {serial: idx for serial, idx in seen.items() if len(idx) > 1}


def listing(runner: Runner = run, tool: str = "rtl_test") -> tuple[list[Stick], str]:
    """The plugged-in sticks and the raw tool output."""
    # rtl_test -t lists the sticks and checks the tuner of the first one; it
    # only reads (no EEPROM write) and stops by itself.
    _, output = runner([tool, "-t"], 15.0, None)
    return parse(output), output


def check_set(sticks: Sequence[Stick], index: int, serial: str, several: bool) -> str | None:
    """Why `set` must not go ahead, or None."""
    if not SERIAL_RE.match(serial):
        return f"serial {serial!r}: use 1 to 8 letters or digits, e.g. 00001090"
    if not sticks:
        return "no RTL-SDR stick found (is it plugged in, and is the dvb module blacklisted?)"
    by_index = {s.index: s for s in sticks}
    if index not in by_index:
        return f"no stick with index {index} (found {', '.join(str(i) for i in by_index)})"
    if len(sticks) > 1 and not several:
        return (
            f"{len(sticks)} sticks are plugged in and indexes follow USB order, so it is not "
            "certain which one is index "
            f"{index}. Plug in only the stick to rename, or add --several if you are sure"
        )
    if by_index[index].serial == serial:
        return f"stick {index} already has serial {serial}"
    taken = [s.index for s in sticks if s.serial == serial and s.index != index]
    if taken:
        return f"serial {serial} is already used by stick {taken[0]}; pick another"
    return None


def write(
    index: int, serial: str, runner: Runner = run, tool: str = "rtl_eeprom"
) -> tuple[int, str]:
    # rtl_eeprom asks "Write new configuration to device [y/n]?" before writing.
    return runner([tool, "-d", str(index), "-s", serial], 30.0, "y\n")


def describe(sticks: Sequence[Stick]) -> str:
    if not sticks:
        return "No RTL-SDR stick found.\n"
    lines = [f"{'index':<6} {'serial':<10} stick"]
    for s in sticks:
        lines.append(f"{s.index:<6} {s.serial:<10} {s.vendor} {s.product}")
    dup = duplicates(sticks)
    for serial, idx in dup.items():
        lines.append(
            f"\nSticks {', '.join(map(str, idx))} share serial {serial}: sdrbox cannot tell them "
            "apart. Give each its own with `sdrbox rtl-serial set <index> <serial>`, one stick "
            "plugged in at a time."
        )
    if not dup:
        lines.append("\nAll serials are different; match each by serial in the stations file.")
    return "\n".join(lines) + "\n"


def cmd_rtl_serial(args, out, runner: Runner = run, ask: Callable[[str], str] = input) -> int:
    sticks, raw = listing(runner, args.rtl_test)
    if args.action != "set":
        out.write(describe(sticks))
        if not sticks and raw.strip():
            out.write(raw.strip().splitlines()[-1] + "\n")
        return 0 if sticks else 1
    if args.index is None or args.serial is None:
        out.write("usage: sdrbox rtl-serial set <index> <serial>\n")
        return 2
    if reason := check_set(sticks, args.index, args.serial, args.several):
        out.write(f"error: {reason}\n")
        return 2
    old = next(s for s in sticks if s.index == args.index)
    out.write(f"Stick {old.index}: serial {old.serial} -> {args.serial}\n")
    if args.dry_run:
        out.write(f"(dry run) {args.rtl_eeprom} -d {old.index} -s {args.serial}\n")
        return 0
    if not args.yes and ask("Write it to the stick's EEPROM? [y/N] ").strip().lower() != "y":
        out.write("Nothing written.\n")
        return 1
    code, output = write(old.index, args.serial, runner, args.rtl_eeprom)
    if code != 0:
        tail = (output.strip().splitlines() or ["no output"])[-1]
        out.write(
            f"error: {args.rtl_eeprom} failed ({code}): {tail}\n"
            "Is something else using the stick? Stop sdrbox and OpenWebRX+ first.\n"
        )
        return 1
    out.write(
        "Written. Unplug the stick and plug it back in, then match it in the stations file:\n"
        f'  <name>: {{match: {{driver: rtlsdr, serial: "{args.serial}"}}}}\n'
    )
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("rtl-serial", help="list RTL-SDR serials or give a stick its own")
    p.add_argument("action", nargs="?", choices=("list", "set"), default="list")
    p.add_argument("index", nargs="?", type=int, help="stick index (from the list)")
    p.add_argument("serial", nargs="?", help="new serial, up to 8 letters or digits")
    p.add_argument(
        "--several", action="store_true", help="allow set with several sticks plugged in"
    )
    p.add_argument("--yes", action="store_true", help="do not ask before writing")
    p.add_argument("--dry-run", action="store_true", help="show what would be written")
    p.add_argument("--rtl-test", default="rtl_test", help=argparse.SUPPRESS)
    p.add_argument("--rtl-eeprom", default="rtl_eeprom", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_rtl_serial)

"""Which decoders built from source are older than this release wants.

The list is decoder-pins.txt, next to this file. Only programs in /usr/local/bin
count, where the sdr-box scripts put them: a readsb from another installer is
left alone, and so is one that somebody built by hand and that is newer.

scripts/components.sh runs this file by itself, before sdrbox is installed, so
it imports nothing but the standard library:

    python3 -I decoderpins.py [component]     one line for each outdated program
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

TABLE = Path(__file__).with_name("decoder-pins.txt")
UNKNOWN = "unknown version"
MODULES = (
    "SoapyAirspyHF",
    "SoapySDRPlay3",
)  # drivers for SoapySDR: no program, only their stamp says so


@dataclass(frozen=True)
class Pin:
    program: str
    component: str
    version: str
    commit: str
    stamp: str

    @property
    def values(self) -> tuple[str, ...]:
        """What its part of the stamp may say: the commit, or one checksum for each build."""
        return tuple(v.rpartition("=")[2] for v in self.commit.split(","))


@dataclass(frozen=True)
class Update:
    program: str
    component: str
    installed: str
    pinned: str

    def __str__(self) -> str:
        return f"{self.program} {self.installed} -> {self.pinned}"


def load(path: Path | None = None) -> list[Pin]:
    out = []
    for line in (path or TABLE).read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            out.append(Pin(*(c.strip() for c in line.split("|"))))
    return out


def pin(program: str) -> Pin:
    return next(p for p in load() if p.program == program)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _readsb_version(program: Path) -> str:
    """What readsb says about itself: "readsb version: 3.16.22 wiedehopf git: ..."."""
    try:
        run = subprocess.run(
            [str(program), "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = re.search(rb"version: v?(\d+(?:\.\d+)+)", run.stdout[:2000])
    return m[1].decode() if m else ""


def _installed(first: Pin, group: list[Pin], prefix: Path) -> str | None:
    """None when current, else what is installed, as far as it can be told."""
    program = prefix / "bin" / first.program
    try:
        with (prefix / "share" / "sdr-box" / first.stamp).open(encoding="utf-8") as f:
            stamp = f.read(400).strip()
    except (OSError, UnicodeDecodeError):
        stamp = ""
    if stamp:
        parts = stamp.split("-")
        same = len(parts) == len(group) and all(
            part in p.values for part, p in zip(parts, group, strict=True)
        )
        return None if same else parts[0][:7]
    if first.program == "readsb":  # versions before the stamp was written
        version = _readsb_version(program)
        if version:
            return version if _numbers(version) < _numbers(first.version) else None
    return UNKNOWN


def outdated(component: str | None = None, *, prefix: Path | None = None) -> list[Update]:
    """The programs that an installer run would build again."""
    prefix = prefix or Path(os.environ.get("SDRBOX_LOCAL_PREFIX") or "/usr/local")
    groups: dict[str, list[Pin]] = {}
    for p in load():
        groups.setdefault(p.stamp, []).append(p)
    out = []
    for group in groups.values():
        first = group[0]
        if component not in (None, first.component):
            continue
        if first.program in MODULES:
            there = (prefix / "share" / "sdr-box" / first.stamp).is_file()
        else:
            there = os.access(prefix / "bin" / first.program, os.X_OK)
        if not there:
            continue
        installed = _installed(first, group, prefix)
        if installed is not None:
            out.append(Update(first.program, first.component, installed, first.version))
    return out


if __name__ == "__main__":
    for update in outdated(sys.argv[1] if len(sys.argv) > 1 else None):
        print(update)

#!/usr/bin/env python3
"""Say when a newer base image is out than the one our images are built from.

Reads the versions pinned in image/build-pi.sh and image/build-iso.sh and the
vendors' own lists (Raspberry Pi OS, Ubuntu, Debian). For Ubuntu only point
releases of the pinned series count: 27.04 is not an update of 26.04. For
Debian and Raspberry Pi OS it is the newest stable one, whatever its number.

    python3 scripts/ci/base_images.py [--report FILE]

Prints a table. With --report, the text for an issue goes to FILE when
something newer is out, and FILE is left alone otherwise. Exits with 1 when a
list could not be read, so that a moved page is not taken for "up to date".
Run weekly by .github/workflows/base-images.yml, which opens the issue. The new
version goes in by pull request (image/README.md, "Updating the pins").
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
Read = Callable[[str], str]


class Unreadable(Exception):
    """A vendor's list does not look as it did."""


@dataclass(frozen=True)
class Image:
    version: str
    file: str
    sha256: str
    source: str


def key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def newest_of(versions: list[str], where: str) -> str:
    if not versions:
        raise Unreadable(f"no version found on {where}")
    return max(versions, key=key)


def checksum(text: str, file: str, where: str) -> str:
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-f]{64}) [ *](\S+)", line.strip())
        if m and m[2] == file:
            return m[1]
    raise Unreadable(f"no checksum of {file} on {where}")


def raspios(read: Read) -> Image:
    base = "https://downloads.raspberrypi.com/raspios_lite_arm64/images/"
    folder = "raspios_lite_arm64-"
    date = newest_of(re.findall(rf'href="{folder}(\d{{4}}-\d\d-\d\d)/"', read(base)), base)
    where = f"{base}{folder}{date}/"
    files = re.findall(r'href="([^"/]+-raspios-[a-z]+-arm64-lite\.img\.xz)"', read(where))
    if not files:
        raise Unreadable(f"no image on {where}")
    sums = f"{where}{files[0]}.sha256"
    return Image(date, files[0], checksum(read(sums), files[0], sums), sums)


def ubuntu_pi(read: Read) -> Image:
    base = "https://cdimage.ubuntu.com/releases/"
    versions = re.findall(rf'href="({re.escape(SERIES)}(?:\.\d+)?)/"', read(base))
    version = newest_of(versions, base)
    file = f"ubuntu-{version}-preinstalled-server-arm64+raspi.img.xz"
    sums = f"{base}{version}/release/SHA256SUMS"
    return Image(version, file, checksum(read(sums), file, sums), sums)


def ubuntu_iso(read: Read) -> Image:
    sums = f"https://releases.ubuntu.com/{SERIES}/SHA256SUMS"
    text = read(sums)
    version = newest_of(re.findall(r"\*ubuntu-([\d.]+)-live-server-amd64\.iso", text), sums)
    file = f"ubuntu-{version}-live-server-amd64.iso"
    return Image(version, file, checksum(text, file, sums), sums)


def debian_iso(read: Read) -> Image:
    sums = "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/SHA256SUMS"
    text = read(sums)
    version = newest_of(re.findall(r" debian-([\d.]+)-amd64-netinst\.iso", text), sums)
    file = f"debian-{version}-amd64-netinst.iso"
    return Image(version, file, checksum(text, file, sums), sums)


@dataclass(frozen=True)
class System:
    label: str
    script: str  # where the version is pinned
    variable: str
    newest: Callable[[Read], Image]


SYSTEMS: dict[str, System] = {
    "raspios": System("Raspberry Pi OS Lite", "image/build-pi.sh", "RASPIOS_DATE", raspios),
    "ubuntu-pi": System(
        "Ubuntu for Raspberry Pi", "image/build-pi.sh", "UBUNTU_PI_VERSION", ubuntu_pi
    ),
    "ubuntu-iso": System("Ubuntu Server", "image/build-iso.sh", "UBUNTU_VERSION", ubuntu_iso),
    "debian-iso": System("Debian", "image/build-iso.sh", "DEBIAN_VERSION", debian_iso),
}


def pins() -> dict[str, str]:
    out = {}
    for name, system in SYSTEMS.items():
        text = (ROOT / system.script).read_text(encoding="utf-8")
        found = re.findall(rf'^{system.variable}="([^"]+)"', text, re.MULTILINE)
        if len(found) != 1:
            raise SystemExit(f"{system.script}: {system.variable} not found")
        out[name] = found[0]
    return out


# The Ubuntu series our images are made for, such as 26.04.
SERIES = ".".join(pins()["ubuntu-pi"].split(".")[:2])


@dataclass(frozen=True)
class Row:
    system: System
    pinned: str
    image: Image

    @property
    def newer(self) -> bool:
        return key(self.image.version) > key(self.pinned)


def compare(pinned: Mapping[str, str], read: Read) -> tuple[list[Row], str, list[str]]:
    """Every system against its pin, the issue's text ("" = nothing newer), the errors."""
    rows, errors = [], []
    for name, system in SYSTEMS.items():
        try:
            rows.append(Row(system, pinned[name], system.newest(read)))
        except (Unreadable, OSError) as exc:
            errors.append(f"{system.label}: {exc}")
    newer = [r for r in rows if r.newer]
    if not newer:
        return rows, "", errors
    lines = [
        "Newer base systems are out than the ones our images are built from.",
        "",
        "| System | Pinned | Newest | Pinned in |",
        "| --- | --- | --- | --- |",
    ]
    lines += [
        f"| {r.system.label} | {r.pinned} | {r.image.version} | `{r.system.script}`, `{r.system.variable}` |"
        for r in newer
    ]
    lines += ["", "File names and SHA-256, as the vendors list them:", ""]
    lines += [f"- [`{r.image.file}`]({r.image.source})  \n  `{r.image.sha256}`" for r in newer]
    lines += [
        "",
        'How to take them over: "Updating the pins" in `image/README.md`. '
        "The pull request builds and checks the images before anyone uses them.",
        "",
        "Written by the weekly check `scripts/ci/base_images.py`, which updates this text.",
    ]
    return rows, "\n".join(lines) + "\n", errors


def fetch(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "sdr-box-base-image-check"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=30) as r:
                return r.read(4_000_000).decode("utf-8", "replace")
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5 * (attempt + 1))
    raise AssertionError


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--report", type=Path, help="write the issue text here when something is newer")
    args = ap.parse_args()
    rows, report, errors = compare(pins(), fetch)
    for r in rows:
        print(
            f"{'NEWER ' if r.newer else 'ok    '} {r.system.label}: pinned {r.pinned}, newest {r.image.version}"
        )
    for e in errors:
        print(f"::error::{e}")
    if report and args.report:
        args.report.write_text(report, encoding="utf-8")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

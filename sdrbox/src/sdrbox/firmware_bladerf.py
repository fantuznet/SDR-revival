"""bladeRF part of `sdrbox firmware`: FX3 USB firmware and FPGA bitstreams.

A bladeRF has two layers, both from Nuand (https://www.nuand.com/fx3_images/
and https://www.nuand.com/fpga_images/, which publish a SHA-256 for each
versioned file):

    bladerf-fx3     FX3 USB controller firmware, kept in SPI flash. One image
                    serves the bladeRF 1 (x40, x115) and the 2.0 micro (xA4,
                    xA5, xA9) from v2.2.0 on. `bladeRF-cli -f`.
    bladerf-hosted  The standard FPGA ("hosted"), one file per FPGA size.
                    libbladeRF loads it from the PC each time a program opens
                    a board whose FPGA is empty: the first hosted<size>.rbf in
                    its search folders (`search_dirs`), on Debian
                    /usr/share/Nuand/bladeRF/ from the bladerf-fpga-hosted<size>
                    package. `install` puts a verified image in
                    <prefix>/etc/Nuand/bladeRF/, which comes first and which
                    package updates leave alone; `load` puts it in the FPGA now
                    (RAM, gone at power-off, `bladeRF-cli -l`); `flash` stores
                    it for autoload (`bladeRF-cli -L`), which only a board
                    without a PC needs.
    bladerf-adsb    Nuand's ADS-B decoder FPGA (github.com/Nuand/bladeRF-adsb):
                    decodes 1090 MHz in the FPGA and hands finished messages
                    to the bladeRF_adsb program, which feeds readsb/dump1090.
                    Runtime only: `load`, never `flash`.
    bladerf-wiphy   Nuand's bladeRF-wiphy 802.11 modem FPGA. bladeRF 2.0 micro
                    xA9 only, and it needs Nuand's own host driver; it is in
                    the catalogue so that `list` shows it, and refused on
                    anything but an xA9.

Everything else that writes to flash follows firmware.py: the person types
the serial, the old flash region is backed up first (`flash_backup`), and
`sdrbox firmware restore` writes it back (`flash_restore`). bladeRF-cli's exit
code says nothing about an -e command, so those are judged by what they left
(`backup_problem`) and printed (`cli_error`).
"""

from __future__ import annotations

import glob
import hashlib
import os
import re
import shlex
import struct
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import config as cfg
from . import firmware as fw

NUAND = "https://www.nuand.com"
CLI = "bladeRF-cli"

# `FPGA size: N KLE` from bladeRF-cli info -> the file name suffix.
FPGA_SIZES = {40: "x40", 115: "x115", 49: "xA4", 77: "xA5", 301: "xA9"}
SIZES = ("x40", "x115", "xA4", "xA5", "xA9")
BOARD_OF = {s: ("bladeRF 1" if s in ("x40", "x115") else "bladeRF 2.0 micro") for s in SIZES}
# flash_backup region names for an FPGA stored in flash.
FLASH_REGION = {
    "x40": "fpga40",
    "x115": "fpga115",
    "xA4": "fpgaA4",
    "xA5": "fpgaA5",
    "xA9": "fpgaA9",
}
# flash_backup region -> bladerf_image_type in the file it writes (libbladeRF.h).
IMAGE_TYPES = {"fw": 1, "fpga40": 2, "fpga115": 3, "fpgaA4": 4, "fpgaA9": 5, "cal": 6, "fpgaA5": 11}
IMAGE_MAGIC = b"bladeRF"
# After the magic: SHA-256, version (3 x 16 bit), time, serial, reserved, type, address, length.
IMAGE_HEAD = struct.Struct(">32s3HQ33s128xIII")
# FX3 firmware before this has no "FPGA source" query (libbladeRF, capabilities.c).
FX3_FPGA_SOURCE = "2.3.1"

# USB IDs (lsusb, sysfs).
USB_BLADERF = {("2cf0", "5246"): "bladeRF 1", ("2cf0", "5250"): "bladeRF 2.0 micro"}
USB_BLADERF_OLD = ("1d50", "6066")  # bladeRF 1 with FX3 firmware older than v2.0.0
USB_FX3_BOOT = ("04b4", "00f3")  # Cypress FX3 bootloader: recovery mode

GUIDE_FX3 = "https://github.com/Nuand/bladeRF/wiki/Upgrading-bladeRF-FX3-Firmware"
GUIDE_FPGA = "https://github.com/Nuand/bladeRF/wiki/FPGA-Autoloading"
GUIDE_ADSB = "https://github.com/Nuand/bladeRF-adsb"
GUIDE_WIPHY = "https://www.nuand.com/bladeRF-wiphy/"


@dataclass(frozen=True)
class Version:
    """One release of one target: the files Nuand publishes for it."""

    tag: str
    date: str
    files: dict[str, tuple[int, str]]  # size label (or "fx3") -> (bytes or 0, sha256)
    libbladerf: str  # lowest libbladeRF of the Nuand release that ships it
    path: str  # URL path with {size}
    # Lowest FX3 firmware libbladeRF accepts with this FPGA (its compatibility.c); "" = not known.
    fx3: str = ""
    # Size -> the version this image reports once loaded, where that is not its tag.
    reports: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BladeTarget:
    name: str
    title: str
    kind: str  # fx3 | fpga
    versions: tuple[Version, ...]  # newest first
    guide: str
    can_load: bool = False
    can_flash: bool = False
    warning: str = ""

    def version(self, tag: str | None) -> Version:
        if not tag:
            return self.versions[0]
        want = tag if tag.startswith("v") or not tag[0].isdigit() else f"v{tag}"
        for v in self.versions:
            if v.tag in (tag, want):
                return v
        raise fw.FirmwareError(
            f"{self.name} has no version {tag!r} in the catalogue "
            f"({', '.join(v.tag for v in self.versions)}); see `sdrbox firmware list {self.name}`"
        )

    @property
    def sizes(self) -> tuple[str, ...]:
        if self.kind == "fx3":
            return SIZES
        return tuple(s for s in SIZES if any(s in v.files for v in self.versions))


def _hosted(
    tag: str, date: str, lib: str, fx3: str, sums: dict[str, str], bladerf1: str = ""
) -> Version:
    """`bladerf1`: the version a bladeRF 1 (x40, x115) build reports, if not the tag."""
    files = {k: (0, v) for k, v in sums.items()}
    reports = {"x40": bladerf1, "x115": bladerf1} if bladerf1 else {}
    return Version(tag, date, files, lib, f"/fpga/{tag}/hosted{{size}}.rbf", fx3, reports)


# A bladeRF 1 build of v0.15.0 or v0.15.3 reports FPGA 0.14.0: Nuand's
# hdl/fpga/platforms/bladerf/software/bladeRF_nios/src/fpga_version.h reads
# 0.14.0 at tags 2021.10 to 2024.05 and 0.16.0 at 2025.10 (the 2.0 micro's
# went 0.15.0, 0.15.3, 0.16.0). Seen on a real x115 on 2026-12-24.
#
# SHA-256 values as Nuand publishes them on its FPGA and FX3 pages (checked
# 2026-12-15, and re-checked weekly by .github/workflows/firmware-pins.yml).
# The ADS-B files are unversioned and have no published checksum: their
# pins are the files as downloaded on 2026-12-15 (Last-Modified 2021-09-03,
# xA5 2022-01-30).
FX3 = BladeTarget(
    name="bladerf-fx3",
    title="bladeRF FX3 USB firmware (Nuand)",
    kind="fx3",
    versions=(
        Version(
            "v2.6.0",
            "2025-05-11",
            {"fx3": (123656, "a5f65bffd51107c09e36b45eda77593d900d975388bcfd83a9b6c3c45240b54a")},
            "2.6.0",
            "/fx3/bladeRF_fw_v2.6.0.img",
        ),
        Version(
            "v2.4.0",
            "2021-01-12",
            {"fx3": (123432, "670d1ca7aa1c6007eb09900351c3aa997e4be316dbc0a2fc1532a908d02cc0a9")},
            "2.4.0",
            "/fx3/bladeRF_fw_v2.4.0.img",
        ),
        Version(
            "v2.3.2",
            "2018-12-16",
            {"fx3": (0, "ef92cd41513ab3c3d36174143545b7eab6b033fdcaaf661fec1d710a489fadbf")},
            "2.0.0",
            "/fx3/bladeRF_fw_v2.3.2.img",
        ),
        # v2.2.0 is left out: the file Nuand serves (sha256 10c9936f...)
        # differs from the SHA-256 on Nuand's page (1864efba...), so neither
        # can be trusted. It is superseded by v2.3.2 for every board anyway.
    ),
    guide=GUIDE_FX3,
    can_flash=True,
)

HOSTED = BladeTarget(
    name="bladerf-hosted",
    title="bladeRF FPGA, standard hosted image (Nuand)",
    kind="fpga",
    versions=(
        _hosted(
            "v0.16.0",
            "2025-05-11",
            "2.6.0",
            "2.6.0",
            {
                "xA4": "c0d1ed6a38900629ec7983ddd27b2d438ca7a7d2b897d37364ff0c2511210ace",
                "xA5": "b85b413c0b305a04bd3fdb604ff6c77a1eac427f07d72251920a60b6a2f5b062",
                "xA9": "3004467110e2b2790c8f6128f998c2149905a88eed91a87f11af3db524d60c65",
                "x40": "b21a50c87bccf915b8b1630354dbd07c87c17892c6011ec086bbf9e50dedc15a",
                "x115": "7bb0c7b0fb9976cd631b679352aff3383ab371dad29306452140984363711fdf",
            },
        ),
        _hosted(
            "v0.15.3",
            "2023-08-09",
            "2.5.0",
            "2.4.0",
            {
                "xA4": "eaa415650b6b00e75f1e28c2a860d8f90577b1f4648b2f7b88a65745f464a6db",
                "xA5": "d02d07778dfec9b02447aec174c830a5d178448807bdd56830e7da7fceacf5aa",
                "xA9": "3222349aea26a304a0ecd31858cb3ae032f39ec49b81b2ee9c8a4c9ea1b8f4e7",
                "x40": "8e3a168b5fe3496ff3167199b11dd66e4047789459526ed91acfbdc838bb4176",
                "x115": "be516bf24451f05f55d75eb9fdcd07a076d443a50e0442927038061ca0563cea",
            },
            bladerf1="0.14.0",
        ),
        _hosted(
            "v0.15.0",
            "2023-02-13",
            "2.5.0",
            "2.4.0",
            {
                "xA4": "ef94df12726d348ad5b2a9c999063408a952695f91991461775af8f3a26018fd",
                "xA5": "dbfafb2522a8466e28a6573d33ced334aa4cdc10228a6e0933a307dd88b4a467",
                "xA9": "c6ab763460f36ee2aaf9b950d0b0e008519e84051e5e38a4e486fd04103bb974",
                "x40": "2fee0764fdec78763ad64d20dde8cbe1e4fb7c57e2c256afb0125577d3e9e45f",
                "x115": "0d5c6c033a4338623ed3eeadfaad7d23de20dcfed8203c3ae78c4e534cdec3be",
            },
            bladerf1="0.14.0",
        ),
        _hosted(
            "v0.14.0",
            "2021-10-04",
            "2.4.1",
            "2.4.0",
            {
                "xA4": "8d45843962c3e930eac3d5cb594ba72b98164c9bbccc218f82975ba05d6f0f5c",
                "xA5": "fae3b8bfee070afdb170014c39b3f56e0935aec8beea62e2d0c9fae7c40ddff5",
                "xA9": "622c08b49eec30e420c5ef86521a81c874a27d873df38d3ddc81afc71a461abb",
                "x40": "e15fd9b36912cf07fb732e62069b9e519051cb701a811358779000406a2ea93b",
                "x115": "603b144ac81ff4ebc254771dd13a379a8d749a5f595232f61d188d2f556e7c02",
            },
        ),
        # bladeRF 1 only: see BLADERF1_SILENT. The checksums are from Nuand's
        # page, read on 2026-12-25; the x115 file ran on a real x115 (#256).
        _hosted(
            "v0.11.1",
            "2020-09-12",
            "2.2.1",
            "2.1.0",
            {
                "x40": "66fe832c2689cd830c31aa299248943823e408bf1e53e6cee9e50a57a4fbf079",
                "x115": "074a66481242dbdb942a3f47fb87c7a0a3318b4f6860e7157343e6809d09137a",
            },
        ),
    ),
    guide=GUIDE_FPGA,
    can_load=True,
    can_flash=True,
)

ADSB = BladeTarget(
    name="bladerf-adsb",
    title="bladeRF FPGA, ADS-B decoder (Nuand bladeRF-adsb)",
    kind="fpga",
    versions=(
        Version(
            "2021.09",
            "2021-09-03",
            {
                "x40": (
                    1191788,
                    "2801df76b13b243d3b4a211f39841326fbbdf8e4656c61761b814ef5386a6a08",
                ),
                "x115": (
                    3571462,
                    "e5ff37596f6d46ca9124001bde73237a85c435024963c911658b922e6e960142",
                ),
                "xA4": (
                    2632660,
                    "e3ef41920c148f34990a16a6d9614a4f1632391ee5ed05f16149dd82c5367d14",
                ),
                "xA5": (
                    4244820,
                    "5a166feb6d206678c1596f77fa808b4b0152a6df1dcb2885b2d05ed95ccc9a8a",
                ),
                "xA9": (
                    12858972,
                    "b1e1be9228f2b6629f49dd357b5c5e65b5c3c581e6769e9abd341639617ca212",
                ),
            },
            "2.0.0",
            "/fpga/adsb{size}.rbf",
        ),
    ),
    guide=GUIDE_ADSB,
    can_load=True,
    warning=(
        "The ADS-B image replaces the normal FPGA until the bladeRF is unplugged or "
        "`sdrbox firmware load bladerf-hosted` runs: other programs cannot stream from it "
        "meanwhile. Run it as the ADS-B station (decoder: readsb on this bladeRF), which "
        "loads it itself. FX3 firmware 2.5.0 and later refuses this image; there the "
        "station decodes on the PC instead."
    ),
)

WIPHY = BladeTarget(
    name="bladerf-wiphy",
    title="bladeRF FPGA, bladeRF-wiphy 802.11 modem (Nuand, 2.0 micro xA9 only)",
    kind="fpga",
    versions=(
        Version(
            "v0.15.3",
            "2023-08-09",
            {"xA9": (12858972, "9f1fd747561a77f5f23e5d80785f161a4fb01c3f849f87a9fc309590d73c09bf")},
            "2.5.0",
            "/fpga/v0.15.3/wlan{size}.rbf",
        ),
        Version(
            "v0.14.0",
            "2021-10-04",
            {"xA9": (0, "2b2855f47c70c9d912f5fc72eda482d92e2674a56eb115b057aeeafb8c58d9d6")},
            "2.4.1",
            "/fpga/v0.14.0/wlan{size}.rbf",
        ),
    ),
    guide=GUIDE_WIPHY,
    can_load=True,
    warning=(
        "bladeRF-wiphy is a Wi-Fi transceiver: with Nuand's host driver it transmits on "
        "2.4/5 GHz Wi-Fi channels. sdrbox only loads the image; the driver and any "
        "transmission are outside sdrbox and its TX guard."
    ),
)

TARGETS: dict[str, BladeTarget] = {t.name: t for t in (FX3, HOSTED, ADSB, WIPHY)}


# ---------------------------------------------------------------- versions


def lib_version(text: str) -> str:
    """'2.5.0' from 'libbladeRF version: 2.5.0-0.2023.02-4build1'."""
    m = re.search(r"(\d+\.\d+\.\d+)", text or "")
    return m.group(1) if m else ""


def default_version(target: BladeTarget, lib: str, size: str = "") -> tuple[Version, str]:
    """The newest version that works with the installed libbladeRF on this board, and a note."""
    versions = [
        v
        for v in target.versions
        if target.kind != "fpga"
        or not size
        or (size in v.files and not (target.name == HOSTED.name and _silent_hosted(size, v.tag)))
    ] or list(target.versions)
    newest = versions[0]
    if not lib:
        note = f"libbladeRF version unknown; {newest.tag} needs libbladeRF {newest.libbladerf}+"
        return newest, note
    for v in versions:
        if not fw._older(lib, v.libbladerf):
            if v is newest:
                return v, ""
            why = (
                "the newest before it that keeps receiving on a bladeRF 1 (issue #256)"
                if target.name == HOSTED.name and size in BLADERF1
                else "from the same Nuand release as your libbladeRF"
            )
            return v, (
                f"{newest.tag} is out but needs libbladeRF {newest.libbladerf}+ "
                f"(installed {lib}); using {v.tag}, {why}"
            )
    return versions[-1], f"libbladeRF {lib} is older than every catalogued version"


def reports(version: Version, size: str) -> str:
    """The FPGA version this image reports once loaded ("0.14.0" for a v0.15.3 x115)."""
    return version.reports.get(size) or version.tag.lstrip("v")


def url_of(version: Version, size: str) -> str:
    return NUAND + version.path.format(size=size)


def file_name(target: BladeTarget, version: Version, size: str) -> str:
    return Path(version.path.format(size=size)).name


# ---------------------------------------------------------------- detection


def _field(block: str, name: str) -> str:
    m = re.search(rf"(?im)^\s*{re.escape(name)}\s*:?\s+(.+?)\s*$", block)
    return m.group(1) if m else ""


def parse_probe(text: str) -> list[str]:
    """Serial numbers from `bladeRF-cli -p`."""
    return re.findall(r"(?im)^\s*Serial(?: #)?:\s*([0-9a-f]{8,})\s*$", text or "")


def device_arg(serial: str) -> list[str]:
    return ["-d", f"*:serial={serial}"] if serial else []


def parse_info(serial: str, text: str) -> fw.Radio:
    """One bladeRF from `bladeRF-cli -d ... -e info -e version`."""
    m = re.search(r"(\d+)\s*KLE", _field(text, "FPGA size"))
    size = FPGA_SIZES.get(int(m.group(1)), "") if m else ""
    board = BOARD_OF.get(size) or _field(text, "Board") or "bladeRF"
    fpga = _field(text, "FPGA version")
    source = ""
    if "SPI flash" in fpga:
        source = "flash"
    elif "USB host" in fpga:
        source = "host"
    fpga_ver = "" if fpga.lower().startswith("unknown") else re.sub(r"\s*\(.*\)$", "", fpga)
    r = fw.Radio(
        kind="bladerf",
        serial=_field(text, "Serial #") or serial,
        firmware=re.sub(r"-git.*$", "", _field(text, "Firmware version")),
        board=f"{board} {size}".strip(),
        revision=size,
        tools=lib_version(_field(text, "libbladeRF version")),
    )
    r.fpga = re.sub(r"-git.*$", "", fpga_ver)
    r.fpga_source = source
    r.usb_speed = _field(text, "USB speed")
    if not size:
        r.notes.append("FPGA size unknown: bladeRF-cli could not read it")
    if not r.fpga:
        r.notes.append("FPGA not loaded (no hosted image found by libbladeRF?)")
    return r


def detect(runner: fw.Runner) -> tuple[list[fw.Radio], list[str]]:
    """bladeRFs seen by bladeRF-cli, and boards in FX3 recovery mode (lsusb)."""
    notes: list[str] = []
    radios: list[fw.Radio] = []
    code, text = runner([CLI, "-p"], 20.0)
    if code == 127:
        notes.append(f"{CLI} is not installed (package bladerf)")
    else:
        for serial in parse_probe(text):
            c, info = runner([CLI, *device_arg(serial), "-e", "info", "-e", "version"], 60.0)
            if c != 0 and not _field(info, "Firmware version"):
                last = info.splitlines()[-1] if info.strip() else f"exit {c}"
                notes.append(
                    f"bladeRF {serial[-8:]}: could not open it ({last}). Is a program using "
                    "it? Stop the sdrbox stations on it and other SDR programs, then try again."
                )
                radios.append(fw.Radio(kind="bladerf", serial=serial, board="bladeRF (not opened)"))
                continue
            radios.append(parse_info(serial, info))
    return radios, notes


# bladeRF-cli `print` lines (host/utilities/bladeRF-cli/src/cmd/printset_impl.c
# print_vctcxo_tamer / print_smb_mode, printset_hardware.c print_clock_ref / print_clock_sel).
CLOCK_REF = re.compile(r"Clock reference:\s*(.+?)\s*$", re.I | re.M)
CLOCK_INPUT = re.compile(r"Clock input:\s*(.+?)\s*$", re.I | re.M)


def _classic_reference(text: str) -> tuple[str, str]:
    """J62 can replace the oscillator that J71 disciplines. Neither read proves lock."""
    modes = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        key = key.strip().lower()
        if not sep or key not in ("smb mode", "vctcxo tamer mode"):
            continue  # "SMB Output" describes the output frequency, not the source.
        if key in modes:
            return f"reference unknown: duplicate {key}", "unknown"
        modes[key] = value.strip().lower()

    smb = modes.get("smb mode")
    if smb == "input":
        return "J62 SMB input selected (38.4 MHz), signal and lock unverified", "external"
    if smb not in ("disabled", "output", "unavailable"):
        return "reference unknown: missing or unrecognized J62 SMB mode", "unknown"

    # The XB-200 can reserve the SMB clock. J71 remains usable in that case.
    tamer = modes.get("vctcxo tamer mode")
    if tamer == "disabled":
        return f"J62 SMB {smb}, J71 tamer off, onboard VCTCXO selected", "crystal"
    if tamer in ("10 mhz", "1 pps"):
        source = "10 MHz" if tamer == "10 mhz" else "1 PPS"
        return f"J62 SMB {smb}, J71 tamer set to {source}, signal and lock unverified", "external"
    return f"reference unknown: J62 SMB {smb}, missing or unrecognized J71 tamer mode", "unknown"


def clock_reference(r: fw.Radio, runner: fw.Runner) -> tuple[str, str]:
    """(detail, clockref state) of a bladeRF's reference. Only `print`: no `set`.

    Classic reads the J71 tamer and J62 clock mode in one device session.
    The 2.0 micro reports REFIN/ADF4002 lock and its onboard or CLKIN selection.
    """
    if not r.firmware:  # bladeRF-cli could not open it (busy, or no access)
        return "", ""
    if not r.fpga:
        return "reference unknown: no FPGA loaded", "unknown"
    one = r.revision in ("x40", "x115")
    if not one and r.revision not in ("xA4", "xA5", "xA9"):
        return "reference unknown: bladeRF model unknown (FPGA size not read)", "unknown"
    if one and not r.serial:
        return "reference unknown: missing bladeRF serial", "unknown"
    cmds = (
        ["-e", "print vctcxo_tamer", "-e", "print smb_mode"]
        if one
        else ["-e", "print clock_ref", "-e", "print clock_sel"]
    )
    code, text = runner([CLI, *device_arg(r.serial), *cmds], 20.0)
    if code == 127:
        return "", ""
    if one:
        if code == 0:
            return _classic_reference(text or "")
    else:
        ref = CLOCK_REF.search(text or "")
        sel = CLOCK_INPUT.search(text or "")
        if ref:
            value = ref.group(1).lower()
            if "adf4002" in value and "unlocked" in value:
                return (
                    "REFIN feeds the ADF4002 PLL, but the PLL is not locked: "
                    "check the 10 MHz signal and refin_freq",
                    "lost",
                )
            if "adf4002" in value and "locked" in value:
                return "locked: REFIN feeds the ADF4002 PLL, which reports lock", "external"
            if value.startswith("none") and sel and sel.group(1).lower().startswith("external"):
                return "clock from CLKIN (clock_sel external), not the 10 MHz REFIN", "external"
            if value.startswith("none") and sel:
                return "on its onboard VCTCXO (REFIN not used)", "crystal"
    last = (text or "").strip().splitlines()[-1:] or [f"exit {code}"]
    return f"reference unknown (bladeRF-cli print: {last[0][:120]})", "unknown"


def parse_lsusb(text: str) -> list[fw.Radio]:
    out = []
    for line in (text or "").splitlines():
        m = re.search(r"ID ([0-9a-f]{4}):([0-9a-f]{4})", line, re.I)
        if not m:
            continue
        ids = (m.group(1).lower(), m.group(2).lower())
        if ids == USB_FX3_BOOT:
            out.append(
                fw.Radio(
                    kind="bladerf-boot",
                    board="FX3 bootloader (04b4:00f3): a bladeRF in recovery mode, or another "
                    "Cypress FX3 device",
                    notes=["run: sdrbox firmware recover bladerf"],
                )
            )
        elif ids == USB_BLADERF_OLD:
            out.append(
                fw.Radio(
                    kind="bladerf-old",
                    board="bladeRF 1 with FX3 firmware older than v2.0.0 (1d50:6066)",
                    notes=["update the FX3 firmware: sdrbox firmware flash bladerf-fx3"],
                )
            )
    return out


# ---------------------------------------------------------------- the PC's hosted image

# libbladeRF's own search for hosted<size>.rbf (host/libraries/libbladeRF/src/
# helpers/file.c, file_find): $BLADERF_SEARCH_DIR, the running program's
# folder, the current folder, ~/.config/Nuand/bladeRF, ~/.Nuand/bladeRF,
# <prefix>/etc/Nuand/bladeRF, <prefix>/share/Nuand/bladeRF, /etc/Nuand/bladeRF,
# /usr/share/Nuand/bladeRF. <prefix> is where libbladeRF was installed: /usr
# for the Debian and Ubuntu packages, /usr/local for a build from source. The
# program's folder and the current folder differ per program and are left out.
NUAND_DIR = Path("Nuand") / "bladeRF"
LIB_FILES = (
    "/usr/lib/*/libbladeRF.so.2",
    "/usr/lib/libbladeRF.so.2",
    "/usr/lib64/libbladeRF.so.2",
    "/usr/local/lib/libbladeRF.so.2",
    "/usr/local/lib/*/libbladeRF.so.2",
)
_PREFIX = re.compile(rb"\x00(/[\x21-\x7e]*?)/etc/Nuand/bladeRF/\x00")


def lib_prefix(paths: Sequence[Path | str] | None = None) -> str:
    """The install prefix compiled into libbladeRF ("/usr" for Debian's); "" if unknown."""
    if paths is None:
        paths = [p for pattern in LIB_FILES for p in sorted(glob.glob(pattern))]
    for path in paths:
        try:
            m = _PREFIX.search(Path(path).read_bytes())
        except OSError:
            continue
        if m:
            return m.group(1).decode()
    return ""


def search_dirs(env=None, home: Path | None = None, prefix: str | None = None) -> list[Path]:
    """The folders libbladeRF looks in for hosted<size>.rbf, in its order."""
    env = os.environ if env is None else env
    home = Path.home() if home is None else home
    prefix = (lib_prefix() if prefix is None else prefix) or "/usr"
    dirs = [Path(env["BLADERF_SEARCH_DIR"])] if env.get("BLADERF_SEARCH_DIR") else []
    dirs += [home / ".config" / NUAND_DIR, home / ".Nuand" / "bladeRF"]
    dirs += [Path(prefix) / "etc" / NUAND_DIR, Path(prefix) / "share" / NUAND_DIR]
    dirs += [Path("/etc") / NUAND_DIR, Path("/usr/share") / NUAND_DIR]
    return list(dict.fromkeys(dirs))


def install_dir(prefix: str | None = None) -> Path:
    """Where `install` puts a hosted image: searched before the distribution's own
    <prefix>/share copy, and no package owns it."""
    prefix = (lib_prefix() if prefix is None else prefix) or "/usr"
    return Path(prefix) / "etc" / NUAND_DIR


@dataclass
class PcImage:
    """The hosted<size>.rbf libbladeRF finds first, and what it is."""

    path: Path
    sha256: str
    tag: str  # catalogue version; "" = a build sdrbox does not know
    later: list[Path] = field(default_factory=list)  # further copies, never reached

    def describe(self) -> str:
        if self.tag:
            return f"{self.path} = {self.tag} (Nuand SHA-256)"
        return f"{self.path} = not in sdrbox's catalogue (SHA-256 {self.sha256[:12]}...)"


def pc_image(size: str) -> PcImage | None:
    name = f"hosted{size}.rbf"
    found = [d / name for d in search_dirs() if (d / name).exists()]
    if not found:
        return None
    try:
        digest = fw.sha256(found[0].read_bytes())
    except OSError:
        digest = ""
    tag = next(
        (v.tag for v in HOSTED.versions if digest and v.files.get(size, (0, ""))[1] == digest),
        "",
    )
    return PcImage(found[0], digest, tag, found[1:])


# ---------------------------------------------------------------- images


@dataclass
class Image:
    target: BladeTarget
    version: Version
    size: str
    path: Path
    sha256: str
    checks: list[str] = field(default_factory=list)

    @property
    def source(self) -> str:
        return f"Nuand {self.target.name} {self.version.tag} {url_of(self.version, self.size)}"


def get_image(
    target: BladeTarget,
    version: Version,
    size: str,
    fetcher: fw.Fetcher = fw.fetch,
    dest: Path | None = None,
    expected: str | None = None,
) -> Image:
    key = "fx3" if target.kind == "fx3" else size
    if key not in version.files:
        raise fw.FirmwareError(
            f"{target.name} {version.tag} has no image for {size} (has: {', '.join(version.files)})"
        )
    length, pin = version.files[key]
    url = url_of(version, size)
    if not url.startswith(NUAND + "/"):
        raise fw.FirmwareError(f"unexpected download host in {url!r}")
    data = fetcher(url)
    got = fw.sha256(data)
    checks = []
    if length and len(data) != length:
        raise fw.FirmwareError(f"{url}: {len(data)} bytes, expected {length}")
    if pin:
        if got != pin:
            raise fw.FirmwareError(
                f"{url}: SHA-256 {got} differs from the pinned {pin}"
                + (
                    " (Nuand may have rebuilt this unversioned file: compare it, then pass "
                    "--sha256)"
                    if not version.tag.startswith("v")
                    else ""
                )
            )
        checks.append("Nuand SHA-256" if version.tag.startswith("v") else "sdrbox pin")
    if expected:
        if got != expected.lower():
            raise fw.FirmwareError(f"{url}: SHA-256 {got} differs from --sha256 {expected}")
        checks.append("--sha256")
    if not checks:
        raise fw.FirmwareError(f"{url}: no SHA-256 to check it against; pass --sha256")
    folder = dest or fw.cache_dir() / target.name / version.tag
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / file_name(target, version, size)
    out.write_bytes(data)
    return Image(target, version, size, out, got, checks)


def local_image(target: BladeTarget, path: Path, size: str, expected: str | None) -> Image:
    blob = path.read_bytes()
    got = fw.sha256(blob)
    if not expected or got != expected.lower():
        raise fw.FirmwareError(
            f"{path}: SHA-256 is {got}; a local file needs --sha256 with the value from "
            "Nuand's page"
        )
    local = Version("local", "", {}, "", str(path))
    return Image(target, local, size, path, got, ["--sha256"])


# ---------------------------------------------------------------- guards


def pick(radios: list[fw.Radio], serial: str | None, notes: Sequence[str] = ()) -> fw.Radio:
    found = [r for r in radios if r.kind == "bladerf"]
    if serial:
        found = [r for r in found if r.serial.lower().endswith(serial.lower())]
    if not found:
        hint = ""
        if any(r.kind == "bladerf-boot" for r in radios):
            hint = " (an FX3 bootloader is on USB: run `sdrbox firmware recover bladerf`)"
        busy = next((n for n in notes if "could not open" in n), "")
        raise fw.FirmwareError(
            f"no bladeRF found{' with serial ' + serial if serial else ''}{hint}"
            + (f". {busy}" if busy else "")
        )
    if len(found) > 1:
        raise fw.FirmwareError(
            f"{len(found)} bladeRFs found; choose one with --serial "
            f"({', '.join(r.serial[-8:] for r in found)})"
        )
    return found[0]


# On a bladeRF 1 these count one sample too many per packet. libbladeRF then
# sees a gap after every packet and reception stops within a second, at USB 2
# and USB 3 (v0.14.0 and v0.15.3 measured on an x115, issue #256; v0.15.0 lies
# between them). Nuand's hdl/CHANGELOG lists the repair in v0.16.0. v0.11.1 is
# the last image before the packet mode of v0.12.0, and it keeps receiving.
BLADERF1 = ("x40", "x115")
BLADERF1_SILENT = ("v0.15.3", "v0.15.0", "v0.14.0")
SILENT_WARNING = (
    "Hosted v0.14.0 to v0.15.3 stop receiving within a second on a bladeRF 1 "
    "(measured on an x115 at USB 2 and USB 3). v0.11.1 works, and so does v0.16.0 with "
    "libbladeRF 2.6.0 and FX3 2.6.0. See docs/firmware.md and issue #256."
)

# OpenWebRX+ shares USB and the host's FPGA files, but ships its own libbladeRF.
# Debian uses Nuand release dates for libbladerf2, not the library's version.
DEBIAN_LIBBLADERF = {
    "0.2022.11": "2.4.1",
    "0.2023.02": "2.5.0",
    "0.2024.05": "2.5.0",
    "0.2025.10": "2.6.0",
}
WEB_RX_QUERY_SECONDS = 5.0
WEB_RX_REPLY_LIMIT = 128
LARGE_PACKET_FX3 = "2.5.0"
LARGE_PACKET_HOSTED = "0.16.0"
LARGE_PACKET_LIBRARY = "2.6.0"


def _container_library(runner: fw.Runner) -> str:
    """Read the one local service's package metadata, never open a radio in it."""
    # No station-supplied arguments, remote Docker context, shell or startup.
    # Bound the process inside the container as well as the docker client.
    command = [
        "docker",
        "--host",
        "unix:///var/run/docker.sock",
        "exec",
        "--user",
        "65534:65534",
        "openwebrx",
        "/usr/bin/timeout",
        "-k",
        "1s",
        "2s",
        "/usr/bin/dpkg-query",
        "-W",
        "-f=${db:Status-Status} ${Version}\\n",
        "libbladerf2",
    ]
    try:
        code, text = runner(command, WEB_RX_QUERY_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    if code or len(text) > WEB_RX_REPLY_LIMIT:
        return ""
    # Reject multiple answers, removed packages, release candidates and arbitrary logs.
    match = re.fullmatch(r"installed (0\.[0-9]{4}\.[0-9]{2})-[0-9][a-zA-Z0-9.+~]*", text.strip())
    return DEBIAN_LIBBLADERF.get(match[1], "") if match else ""


def openwebrx_libraries(
    conf: cfg.Config | None, serials: Sequence[str], runner: fw.Runner
) -> dict[str, str]:
    """Only local bladeRF stations. A missing key is unrelated, an empty value unknown."""
    if conf is None:
        return dict.fromkeys(serials, "")
    matches = [
        conf.devices[st.device].match for st in conf.stations.values() if st.run == "openwebrx"
    ]
    selectors = {
        m.get("serial", "").lower()
        for m in matches
        if not m.get("node")
        and not m.get("remote")
        and (m.get("driver") == "bladerf" or (not m.get("driver") and m.get("serial")))
    }
    # An install by size can affect any matching board, even one currently unplugged.
    used = [
        s for s in serials if selectors and (not s or "" in selectors or s.lower() in selectors)
    ]
    return dict.fromkeys(used, _container_library(runner)) if used else {}


def _web_warning(lib: str | None) -> str:
    if lib is None or (lib and not fw._older(lib, LARGE_PACKET_LIBRARY)):
        return ""
    evidence = f"package indicates libbladeRF {lib}" if lib else "libbladeRF version unknown"
    return (
        f"OpenWebRX+ {evidence}. FX3 2.5.0+ changes USB packet sizes. "
        "Older libraries can lose samples and log false overflows. Verify libbladeRF 2.6.0+ "
        "and a matching SoapySDR module in the container before using this firmware "
        "or hosted v0.16.0. See docs/firmware.md and issue #258."
    )


def _web_image_warning(
    args, runner: fw.Runner, serial: str, target: BladeTarget, version: Version
) -> str:
    if target.name not in (FX3.name, HOSTED.name):
        return ""
    if fw._older(version.tag, LARGE_PACKET_FX3 if target.kind == "fx3" else LARGE_PACKET_HOSTED):
        return ""
    conf = fw.station_config(getattr(args, "config", None))
    lib = openwebrx_libraries(conf, [serial], runner).get(serial)
    return _web_warning(lib)


def _silent_hosted(size: str, tag: str) -> bool:
    # The reported FPGA number alone cannot identify the build (#252).
    return size in BLADERF1 and tag in BLADERF1_SILENT


def bundle_problem(target: BladeTarget, version: Version, lib: str) -> str:
    """Why this image does not go with the installed libbladeRF; "" if it does."""
    if version.tag == "local" or not lib or not fw._older(lib, version.libbladerf):
        return ""
    return (
        f"{target.name} {version.tag} comes with libbladeRF {version.libbladerf}; this "
        f"PC has {lib}. Install a newer libbladeRF (Nuand release with "
        f"{version.tag}) or pick an older --tag (`sdrbox firmware list {target.name}`)."
    )


def fx3_problem(target: BladeTarget, version: Version, firmware: str) -> str:
    """Why this FPGA image and the board's FX3 firmware do not go together; "" if they do."""
    if target.kind != "fpga" or not version.fx3 or not firmware:
        return ""
    if fw._older(version.tag, LARGE_PACKET_HOSTED) and not fw._older(firmware, LARGE_PACKET_FX3):
        return (
            f"FX3 firmware {firmware} needs FPGA v{LARGE_PACKET_HOSTED} or later, not {version.tag} "
            "(libbladeRF's own compatibility table)."
        )
    if not fw._older(firmware, version.fx3):
        return ""
    if not fw._older(version.fx3, LARGE_PACKET_FX3):
        return (
            f"FPGA {version.tag} needs FX3 firmware {version.fx3} or later. This bladeRF has "
            f"{firmware}. Check sdrbox firmware status before updating FX3."
        )
    return (
        f"FPGA {version.tag} needs FX3 firmware {version.fx3} or later; this bladeRF has "
        f"{firmware}. Update that first: sdrbox firmware flash bladerf-fx3, then "
        "replug and run this again."
    )


def guard(
    target: BladeTarget,
    radio: fw.Radio,
    version: Version,
    action: str,  # load | flash
    ignore_bundle: bool = False,
) -> list[str]:
    """Refusals (raised) and warnings for this image on this bladeRF."""
    warnings: list[str] = []
    if radio.users:
        raise fw.FirmwareError(
            f"the bladeRF is in use by {', '.join(radio.users)}. Stop that first (sdrbox "
            "stations: dashboard, or sudo systemctl stop sdrbox)."
        )
    if not radio.firmware:
        raise fw.FirmwareError(
            "bladeRF-cli could not open this bladeRF, so its model and firmware are unknown; "
            "nothing is written blind. Close other programs using it and try again."
        )
    size = radio.revision
    if action == "flash" and not target.can_flash:
        raise fw.FirmwareError(
            f"{target.name} is runtime only: use `sdrbox firmware load {target.name}` (RAM, "
            "gone at power-off). Storing it in flash would make every program that opens "
            "the board find a non-standard FPGA."
        )
    if action == "load" and not target.can_load:
        raise fw.FirmwareError(f"{target.name} is not an FPGA image; use `flash`")
    if target.kind == "fpga":
        if not size:
            raise fw.FirmwareError("FPGA size unknown; cannot pick a matching image")
        if size not in target.sizes:
            raise fw.FirmwareError(
                f"{target.name} exists only for {', '.join(target.sizes)}; this board is a "
                f"{radio.board}. Nothing to load."
            )
        if size not in version.files and version.tag != "local":
            raise fw.FirmwareError(f"{target.name} {version.tag} has no {size} image")
    else:
        if fw._older(radio.firmware, "1.5.3"):
            raise fw.FirmwareError(
                f"FX3 firmware {radio.firmware} predates v1.5.3: Nuand's guide says to "
                f"update through the FX3 bootloader instead ({GUIDE_FX3}); "
                "`sdrbox firmware recover bladerf` prints the steps"
            )
        if size.startswith("xA") and version.tag != "local" and fw._older(version.tag, "2.2.0"):
            raise fw.FirmwareError(
                f"FX3 {version.tag} predates bladeRF 2.0 micro support (v2.2.0): the board "
                "would enumerate as a bladeRF 1 and stop working"
            )
        if fw._older(radio.firmware, "2.0.0"):
            warnings.append(
                f"FX3 {radio.firmware} -> {version.tag} changes the USB ID from 1d50:6066 "
                "to 2cf0:5246: the udev rules of the bladerf package already cover it."
            )
        if version.tag != "local" and fw._older(version.tag, radio.firmware):
            warnings.append(f"this goes back from FX3 {radio.firmware} to {version.tag}")
        if action == "flash" and radio.fpga_source == "flash":
            raise fw.FirmwareError(
                "an FPGA image is stored in this bladeRF's flash (autoload). Nuand recommends "
                "erasing it before an FX3 update: run `sdrbox firmware erase-autoload` first "
                "(it keeps a backup)"
            )
        if action == "flash" and radio.fpga and _source_unknown(radio):
            warnings.append(
                f"FX3 {radio.firmware} cannot tell where the loaded FPGA ({radio.fpga}) came from "
                f"({FX3_FPGA_SOURCE} and later can). If it is stored in this bladeRF's flash, "
                "Nuand recommends erasing it before an FX3 update: "
                "`sdrbox firmware erase-autoload`, then replug."
            )
    msg = bundle_problem(target, version, radio.tools)
    if msg:
        if not ignore_bundle:
            raise fw.FirmwareError(msg + " --ignore-bundle goes on anyway.")
        warnings.append(msg)
    msg = fx3_problem(target, version, radio.firmware)
    if msg:
        if action == "flash" and not ignore_bundle:
            raise fw.FirmwareError(msg + " --ignore-bundle goes on anyway.")
        warnings.append(msg)
    if target.kind == "fpga" and radio.fpga_source == "flash" and action == "load":
        warnings.append(
            "This board also autoloads an FPGA from its flash at power-up; the image loaded "
            "now lasts until then."
        )
    speed = getattr(radio, "usb_speed", "")
    if action == "flash" and speed and "super" not in speed.lower():
        warnings.append(
            f"the bladeRF runs at {speed}, not SuperSpeed (USB 3): fine for flashing, slow "
            "for streaming; a blue USB 3 port on the PC itself is better."
        )
    if radio.usb and radio.usb.get("hubs") and action == "flash":
        warnings.append(
            f"the bladeRF is behind {radio.usb['hubs']} USB hub(s); for flashing, a port on "
            "the PC itself is safer."
        )
    if target.warning:
        warnings.append(target.warning)
    if target.name == HOSTED.name and _silent_hosted(radio.revision, version.tag):
        warnings.append(SILENT_WARNING)
    return warnings


# ---------------------------------------------------------------- commands


def _lib_of(radios: list[fw.Radio], runner: fw.Runner) -> str:
    for r in radios:
        if r.tools:
            return r.tools
    code, text = runner([CLI, "--lib-version"], 10.0)
    return lib_version(text) if code == 0 else ""


def resolve(target: BladeTarget, tag: str | None, lib: str, out, size: str = "") -> Version:
    if tag:
        return target.version(tag)
    version, note = default_version(target, lib, size)
    if note:
        out.write(f"note: {note}\n")
    return version


def cmd_list(names: Sequence[str], out) -> None:
    for name in names:
        t = TARGETS[name]
        what = {
            (True, True): "load (RAM) or flash (autoload)",
            (True, False): "load (RAM) only",
            (False, True): "flash",
            (False, False): "flash",
        }[(t.can_load, t.can_flash or t.kind == "fx3")]
        out.write(f"{name}: {t.title}\n  {NUAND} ({what}; sizes: {', '.join(t.sizes)})\n")
        if t.warning:
            out.write(f"  note: {t.warning}\n")
        for i, v in enumerate(t.versions):
            sizes = "all boards" if t.kind == "fx3" else ", ".join(v.files)
            check = "Nuand SHA-256" if v.tag.startswith("v") else "sdrbox pin"
            latest = "  <- newest" if i == 0 else ""
            out.write(
                f"  {v.tag:<10} {v.date}  {sizes}  [{check}; libbladeRF {v.libbladerf}+]{latest}\n"
            )


INSTALL = "sudo sdrbox firmware install bladerf-hosted"


def _fpga_advice(r: fw.Radio, newest: Version, pc: PcImage | None) -> tuple[str, str]:
    """What to do about the FPGA, and a note when its number cannot say which build runs."""
    size = r.revision
    expect = reports(newest, size) if size else newest.tag.lstrip("v")
    same = [v.tag for v in HOSTED.versions if size in v.files and reports(v, size) == r.fpga]
    note = ""
    if len(same) > 1 and not (pc and pc.tag):
        note = (
            f"a {BOARD_OF.get(size, 'bladeRF')} reports {' and '.join(same)} both as FPGA "
            f"{r.fpga}; the PC's hosted image says which one it loads"
        )
    # The number of a build that stops receiving, and no other published build.
    silent = {reports(v, size) for v in HOSTED.versions if _silent_hosted(size, v.tag)}
    # First a file on the PC that works. Only then may a board forget the image
    # it autoloads from its own flash.
    if pc and _silent_hosted(size, pc.tag):
        return f"hosted image that keeps receiving: {INSTALL}", SILENT_WARNING
    if r.fpga in silent and not (pc and pc.tag and r.fpga_source != "flash"):
        note = f"{note} {SILENT_WARNING}".strip()
    if r.fpga_source == "flash":
        if r.fpga in silent:
            return "sudo sdrbox firmware erase-autoload (the PC then loads its own image)", note
        if r.fpga and fw._older(r.fpga, expect):
            return (
                "newer hosted image: sudo sdrbox firmware erase-autoload (the PC then loads its own)",
                note,
            )
        return "", note
    if (
        pc
        and pc.tag
        and r.fpga
        and r.fpga_source != "host"
        and r.fpga != reports(HOSTED.version(pc.tag), size)
    ):
        return (
            f"FPGA {r.fpga} is not the PC's image (stored in flash?): "
            "sudo sdrbox firmware erase-autoload"
        ), note
    if pc and pc.tag:
        if fw._older(pc.tag, newest.tag):
            return f"newer hosted image: {INSTALL}", note
        return "", note
    if not pc and not r.fpga:
        return f"no hosted image on this PC: {INSTALL}", note
    if r.fpga and fw._older(r.fpga, expect):
        return f"newer hosted image: {INSTALL}", note
    return "", note


def status_rows(radios: list[fw.Radio], web_libs: dict[str, str] | None = None) -> list[dict]:
    rows = []
    for r in radios:
        if r.kind != "bladerf":
            continue
        fx3, _ = default_version(FX3, r.tools)
        hosted, _ = default_version(HOSTED, r.tools, r.revision)
        if not r.firmware:
            action = "could not open it"
        elif fw.version_key(r.firmware) >= fw.version_key(fx3.tag):
            action = "FX3 up to date"
        else:
            action = "update: sdrbox firmware flash bladerf-fx3"
        pc = pc_image(r.revision) if r.revision and r.firmware else None
        fpga_action, note = _fpga_advice(r, hosted, pc) if r.firmware else ("", "")
        web_lib = (web_libs or {}).get(r.serial)
        warning = _web_warning(web_lib)
        fx3_versions = (r.firmware, fx3.tag)
        fpga_versions = (r.fpga, hosted.tag, pc.tag if pc else "")
        if (
            warning
            and r.firmware
            and (
                max(map(fw.version_key, fx3_versions)) >= fw.version_key(LARGE_PACKET_FX3)
                or max(map(fw.version_key, fpga_versions)) >= fw.version_key(LARGE_PACKET_HOSTED)
            )
        ):
            action = "check OpenWebRX+ compatibility first"
            fpga_action = ""
            note = f"{note} {warning}".strip()
        rows.append(
            {
                "kind": "bladerf",
                "board": r.board,
                "serial": r.serial,
                "revision": r.revision,
                "firmware": r.firmware,
                "flavour": "",
                "latest": fx3.tag,
                "action": action,
                "fpga": r.fpga or "not loaded",
                "fpga_source": r.fpga_source,
                "fpga_latest": hosted.tag,
                "fpga_reports": reports(hosted, r.revision) if r.revision else "",
                "fpga_action": fpga_action,
                "fpga_pc": pc.describe() if pc else ("none found" if r.revision else ""),
                "fpga_pc_file": str(pc.path) if pc else "",
                "fpga_pc_version": pc.tag if pc else "",
                "tools": r.tools,
                "openwebrx_libbladerf": web_lib,
                "usb": r.usb,
                "in_use_by": r.users,
                "clock": r.clock,
                "clock_state": r.clock_state,
                "notes": [*r.notes, *([note] if note else [])],
            }
        )
    return rows


def cmd_fetch(args, out, runner: fw.Runner, fetcher: fw.Fetcher) -> int:
    target = TARGETS[args.target]
    try:
        size = args.size
        lib = ""
        if not size or not args.tag:
            radios, _ = fw.detect(runner)
            found = [r for r in radios if r.kind == "bladerf" and r.revision]
            if not size:
                if len(found) != 1 and target.kind == "fpga":
                    raise fw.FirmwareError(
                        "give --size (x40, x115, xA4, xA5, xA9): "
                        + ("no bladeRF found" if not found else "several bladeRFs found")
                    )
                size = found[0].revision if found else "x115"
            lib = _lib_of(radios, runner)
        version = resolve(target, args.tag, lib, out, size)
        dest = Path(args.dest) if getattr(args, "dest", None) else None
        img = get_image(target, version, size, fetcher, dest, args.sha256)
    except (fw.FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(
        f"{img.path}\n  from {img.source}\n  checked: {', '.join(img.checks)}\n"
        f"  SHA-256 {img.sha256}\n"
    )
    return 0


def _source_unknown(radio: fw.Radio) -> bool:
    return not radio.fpga_source and fw._older(radio.firmware, FX3_FPGA_SOURCE)


def read_image(blob: bytes) -> dict:
    """Header of a `flash_backup` file; FirmwareError unless it is complete and intact.

    libbladeRF puts a SHA-256 of the whole file in it, with that field zeroed
    (board/bladerf1/image.c, used for every bladeRF).
    """
    start = len(IMAGE_MAGIC)
    if not blob.startswith(IMAGE_MAGIC) or len(blob) < start + IMAGE_HEAD.size:
        raise fw.FirmwareError("not a bladeRF flash image")
    digest, *_, serial, kind, address, length = IMAGE_HEAD.unpack_from(blob, start)
    if len(blob) != start + IMAGE_HEAD.size + length:
        raise fw.FirmwareError("incomplete bladeRF flash image")
    if hashlib.sha256(IMAGE_MAGIC + bytes(32) + blob[start + 32 :]).digest() != digest:
        raise fw.FirmwareError("damaged bladeRF flash image (its checksum does not match)")
    region = next((name for name, number in IMAGE_TYPES.items() if number == kind), "")
    text = serial.split(b"\0", 1)[0].decode("ascii", "replace")
    return {"region": region, "serial": text, "address": address, "length": length}


def describe_image(path: Path) -> str:
    """For a file without its note: ", bladeRF fpga115 region of serial ..., intact"; "" if not ours."""
    try:
        with path.open("rb") as f:
            if f.read(len(IMAGE_MAGIC)) != IMAGE_MAGIC:
                return ""
        image = read_image(path.read_bytes())
    except OSError:
        return ""
    except fw.FirmwareError as exc:
        return f", {exc}"
    return f", bladeRF {image['region'] or '?'} region of serial {image['serial']}, intact"


def backup_problem(path: Path, region: str, text: str) -> str:
    """Why this `flash_backup` cannot be relied on; "" when it can.

    bladeRF-cli exits 0 when an -e command fails, and libbladeRF loses a page
    read error: it then saves the rest of the region as zeros, with a valid
    checksum. Only the missing "Done reading" line shows that.
    """
    if not path.exists():
        return "no backup file was written"
    try:
        found = read_image(path.read_bytes())["region"]
    except (fw.FirmwareError, OSError) as exc:
        return str(exc)
    if found != region:
        return f"the backup holds region {found or '?'}, not {region}"
    if not re.search(r"\bDone reading \d+ pages?\b", text):
        return "the flash was not read to the end"
    return ""


def cli_error(text: str) -> str:
    """The error `bladeRF-cli -e ...` printed, or "". Its exit code is 0 either way."""
    m = re.search(r"(?m)^\s*((?:Error|flash_\w+|recover)(?: \(.*?\))?: \S.*)$", text or "")
    return m.group(1) if m else ""


def _backup(args, radio: fw.Radio, region: str) -> Path | None:
    if args.no_backup:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return fw.backup_dir(args) / f"bladerf-{radio.serial[-8:] or 'unknown'}-{stamp}-{region}.bin"


def write_note(backup: Path, radio: fw.Radio, region: str, replaced_by: str) -> dict:
    note = fw.write_note(backup, radio, replaced_by)
    note.update({"region": region, "format": "bladeRF flash image (flash_backup)"})
    note["firmware"] = radio.fpga if region.startswith("fpga") else radio.firmware
    backup.with_suffix(".json").write_text(fw.json.dumps(note, indent=2) + "\n")
    return note


def _checked_image(
    args, target: BladeTarget, radio: fw.Radio, out, fetcher, action: str
) -> tuple[Image, list[str]]:
    """Guard first (model, size, bundle, in use), then download and verify."""
    if getattr(args, "file", None):
        local = Version("local", "", {}, "", str(args.file))
        warnings = guard(target, radio, local, action, args.ignore_bundle)
        return local_image(target, Path(args.file), radio.revision, args.sha256), warnings
    version = resolve(target, args.tag, radio.tools, out, radio.revision)
    warnings = guard(target, radio, version, action, args.ignore_bundle)
    return get_image(target, version, radio.revision, fetcher, None, args.sha256), warnings


def _run_steps(out, runner, steps, backups: dict[str, tuple[Path, str]], radio, source) -> int:
    for step in steps:
        out.write(f"$ {shlex.join(step)}\n")
        code, text = fw.run_step(runner, step, 600.0, out)
        saved = next((b for b in backups.values() if f"flash_backup {b[0]} " in step[-1]), None)
        problem = f"exit {code}" if code else cli_error(text) if "-e" in step else ""
        if saved and not problem:
            problem = backup_problem(*saved, text)
        if problem:
            out.write(f"error: {step[0]}: {problem}\n")
            if saved:
                out.write(fw.set_aside(saved[0]))
            else:
                out.write(
                    "If the bladeRF no longer enumerates, it is not bricked: the FX3 "
                    "bootloader recovers it (`sdrbox firmware recover bladerf`).\n"
                )
            return 1
        if saved:
            write_note(saved[0], radio, saved[1], source)
    return 0


def cmd_load(args, out, runner, fetcher, sysfs, proc) -> int:
    """FPGA into RAM, now: nothing persistent, no confirmation needed."""
    target = TARGETS[args.target]
    try:
        radios, notes = fw.detect(runner, sysfs, proc)
        radio = pick(radios, args.serial, notes)
        img, warnings = _checked_image(args, target, radio, out, fetcher, "load")
        web_warning = _web_image_warning(args, runner, radio.serial, target, img.version)
        if web_warning:
            warnings.append(web_warning)
    except (fw.FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    step = [CLI, *device_arg(radio.serial), "-l", str(img.path)]
    out.write(
        f"Load {target.title} into the FPGA (RAM only, until power-off)\n"
        f"  radio    {radio.board} serial {radio.serial}\n"
        f"  now      FPGA {radio.fpga or 'not loaded'}\n"
        f"  image    {img.source}\n"
        f"           SHA-256 {img.sha256} ({', '.join(img.checks)})\n"
    )
    for w in warnings:
        out.write(f"  warning: {w}\n")
    out.write(f"  step:    {shlex.join(step)}\n")
    if args.dry_run:
        out.write("Dry run: nothing loaded.\n")
        return 0
    code, text = runner(step, 120.0)
    out.write((text + "\n") if text else "")
    if code != 0:
        out.write(f"error: {CLI} exit {code}\n")
        return 1
    out.write("Loaded. Unplugging the bladeRF (or a power cut) brings back the PC's own image.\n")
    if target.name == HOSTED.name and img.version.tag != "local":
        tag = img.version.tag
        said = reports(img.version, radio.revision)
        if said != tag.lstrip("v"):
            out.write(
                f"Note: a {BOARD_OF.get(radio.revision, 'bladeRF')} reports {tag} as FPGA "
                f"{said}, so that number does not change.\n"
            )
        if not web_warning and not _silent_hosted(radio.revision, tag):
            out.write(
                f"To keep {tag} after a replug: {INSTALL}{' --tag ' + tag if args.tag else ''}\n"
            )
    return 0


def _uninstall(out, dest: Path, size: str) -> int:
    if not dest.exists():
        out.write(f"{dest}: nothing to remove.\n")
    else:
        try:
            dest.unlink()
        except PermissionError as exc:
            out.write(f"error: cannot remove {dest} ({exc.strerror}): run it with sudo\n")
            return 1
        out.write(f"Removed {dest}.\n")
    now = pc_image(size)
    out.write(
        f"libbladeRF now finds {now.describe()}\n"
        if now
        else "libbladeRF now finds no hosted image: programs cannot load the FPGA.\n"
    )
    return 0


def cmd_install(args, out, runner, fetcher, sysfs, proc) -> int:
    """A verified hosted image where libbladeRF looks first. Nothing is written to a radio."""
    target = TARGETS[args.target]
    warnings: list[str] = []
    if getattr(args, "if_needed", False):
        if not args.size or args.remove or args.file or args.tag:
            out.write("error: --if-needed needs --size, and takes no --remove, --file or --tag\n")
            return 1
        # Decided from the PC's files alone: no radio is opened, nothing is downloaded.
        have = pc_image(args.size)
        if have and not _silent_hosted(args.size, have.tag):
            out.write(f"Nothing to do: {have.describe()}\n")
            return 0
        if args.dry_run:
            why = f"{have.describe()}: {SILENT_WARNING}" if have else "no hosted image on this PC"
            out.write(f"Needed: {why}\n")
            return 0
    try:
        radios, _ = fw.detect(runner, sysfs, proc)
        found = [r for r in radios if r.kind == "bladerf" and r.revision]
        if args.serial:
            found = [r for r in found if r.serial.lower().endswith(args.serial.lower())]
        radio = found[0] if len(found) == 1 else None
        size = args.size or (radio.revision if radio else "")
        if not size:
            raise fw.FirmwareError(
                "give --size (x40, x115, xA4, xA5, xA9): "
                + ("no bladeRF found" if not found else "several bladeRFs found")
            )
        dest = install_dir() / f"hosted{size}.rbf"
        if args.remove:
            if args.dry_run:
                action = "would remove" if dest.exists() else "nothing to remove at"
                out.write(f"Dry run: {action} {dest}.\n")
                return 0
            return _uninstall(out, dest, size)
        if args.file:
            version = Version("local", "", {}, "", str(args.file))
            img = local_image(target, Path(args.file), size, args.sha256)
        else:
            version = resolve(target, args.tag, _lib_of(radios, runner), out, size)
            msg = bundle_problem(target, version, _lib_of(radios, runner))
            if msg and not args.ignore_bundle:
                raise fw.FirmwareError(msg + " --ignore-bundle goes on anyway.")
            warnings += [msg] if msg else []
            if _silent_hosted(size, version.tag):
                warnings.append(SILENT_WARNING)
            img = get_image(target, version, size, fetcher, None, args.sha256)
        if radio and radio.revision == size:
            msg = fx3_problem(target, version, radio.firmware)
            warnings += [msg] if msg else []
        # The installed file is shared by FPGA size, even when --serial picked that size.
        if msg := _web_image_warning(args, runner, "", target, version):
            warnings.append(msg)
    except (fw.FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(
        f"Install {target.title} as this PC's hosted image (no radio is written)\n"
        f"  image    {img.source}\n"
        f"           SHA-256 {img.sha256} ({', '.join(img.checks)})\n"
        f"  to       {dest}\n"
    )
    before = pc_image(size)
    if before:
        out.write(f"  now      {before.describe()}\n")
    for w in warnings:
        out.write(f"  warning: {w}\n")
    if args.dry_run:
        out.write("Dry run: nothing installed.\n")
        return 0
    part = dest.with_name(f".{dest.name}.part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(img.path.read_bytes())
        part.chmod(0o644)
        os.replace(part, dest)
    except PermissionError as exc:
        out.write(f"error: cannot write {dest.parent} ({exc.strerror}): run it with sudo\n")
        return 1
    if fw.sha256(dest.read_bytes()) != img.sha256:
        out.write(f"error: {dest} does not read back as SHA-256 {img.sha256}\n")
        return 1
    now = pc_image(size)
    if now and now.path != dest:
        out.write(
            f"warning: libbladeRF finds {now.path} first, so programs that search there "
            "still load that one. Remove it, or put this image there.\n"
        )
    out.write(
        f"Installed {dest}. After a replug, libbladeRF looks for the hosted file "
        "when opening a board with an empty FPGA.\n"
    )
    said = reports(version, size)
    if version.tag != "local" and said != version.tag.lstrip("v"):
        out.write(
            f"A {BOARD_OF.get(size, 'bladeRF')} reports it as FPGA {said}; "
            "`sdrbox firmware status` names the file the PC loads.\n"
        )
    return 0


def _flash(args, out, runner, ask, radio, title, steps, backups, source, warnings) -> int:
    out.write(
        f"{title}\n  radio    {radio.board} serial {radio.serial}\n"
        f"  now      FX3 {radio.firmware or '?'}, FPGA {radio.fpga or 'not loaded'}"
        f"{' (from flash)' if radio.fpga_source == 'flash' else ''}\n"
        f"  image    {source}\n"
    )
    for w in warnings:
        out.write(f"  warning: {w}\n")
    out.write("  steps:\n" + "".join(f"    {shlex.join(s)}\n" for s in steps))
    out.write(
        "  recovery: if it stops enumerating, short J64 pins 1-2 (bladeRF 1) or J6 pins 1-2 "
        "(2.0 micro), plug it in, remove the jumper, then `sdrbox firmware recover bladerf`.\n"
    )
    if args.dry_run:
        out.write("Dry run: nothing written.\n")
        return 0
    out.write("Do not unplug the bladeRF while it is being written.\n")
    if not fw.confirm(radio, args.confirm, ask):
        out.write(
            "Not confirmed: nothing written. Type the serial at the prompt, or pass "
            "--confirm <last 4+ characters of the serial>.\n"
        )
        return 3
    if backups:
        fw.backup_dir(args).mkdir(parents=True, exist_ok=True)
    code = _run_steps(out, runner, steps, backups, radio, source)
    if code:
        return code
    out.write("Written. Unplug and replug the bladeRF, then run: sdrbox firmware status\n")
    for region, (path, _) in backups.items():
        out.write(f"Backup of the {region} region: {path} (sdrbox firmware restore)\n")
    return 0


def cmd_flash(args, out, runner, fetcher, ask, sysfs, proc) -> int:
    target = TARGETS[args.target]
    try:
        radios, notes = fw.detect(runner, sysfs, proc)
        radio = pick(radios, args.serial, notes)
        img, warnings = _checked_image(args, target, radio, out, fetcher, "flash")
        if msg := _web_image_warning(args, runner, radio.serial, target, img.version):
            warnings.append(msg)
    except (fw.FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    dev = device_arg(radio.serial)
    backups: dict[str, tuple[Path, str]] = {}
    steps: list[list[str]] = []
    regions = ["cal", "fw"] if target.kind == "fx3" else ["cal", FLASH_REGION[radio.revision]]
    for region in regions:
        path = _backup(args, radio, region)
        if path:
            backups[region] = (path, region)
            steps.append([CLI, *dev, "-e", f"flash_backup {path} {region}"])
    if target.kind == "fx3":
        steps.append([CLI, *dev, "-f", str(img.path)])
        title = f"Write {target.title} {img.version.tag} to flash"
    else:
        steps.append([CLI, *dev, "-L", str(img.path)])
        title = f"Store {target.title} {img.version.tag} in flash for autoload"
        warnings.append(
            "Autoload is only needed without a PC: libbladeRF already loads the hosted image "
            "from the PC at every open. An x115 then takes ~12 s to boot."
        )
    source = f"{img.source} SHA-256 {img.sha256} ({', '.join(img.checks)})"
    return _flash(args, out, runner, ask, radio, title, steps, backups, source, warnings)


def cmd_erase_autoload(args, out, runner, ask, sysfs, proc) -> int:
    try:
        radios, notes = fw.detect(runner, sysfs, proc)
        radio = pick(radios, args.serial, notes)
        if radio.users:
            raise fw.FirmwareError(f"the bladeRF is in use by {', '.join(radio.users)}")
        if not radio.revision:
            raise fw.FirmwareError("FPGA size unknown; cannot back up the FPGA region")
    except fw.FirmwareError as exc:
        out.write(f"error: {exc}\n")
        return 1
    dev = device_arg(radio.serial)
    region = FLASH_REGION[radio.revision]
    path = _backup(args, radio, region)
    steps = [[CLI, *dev, "-e", f"flash_backup {path} {region}"]] if path else []
    steps.append([CLI, *dev, "-L", "X"])
    backups = {region: (path, region)} if path else {}
    warnings = []
    if _source_unknown(radio):
        warnings.append(
            f"FX3 {radio.firmware} cannot tell whether an FPGA is stored in flash "
            f"({FX3_FPGA_SOURCE} and later can): there may be nothing to erase"
        )
    elif radio.fpga_source != "flash":
        warnings.append("bladeRF-cli does not report an FPGA loaded from flash: may be empty")
    return _flash(
        args,
        out,
        runner,
        ask,
        radio,
        "Erase the FPGA autoload image",
        steps,
        backups,
        "(erase: bladeRF-cli -L X)",
        warnings,
    )


def restore_steps(radio: fw.Radio, path: Path) -> list[list[str]]:
    return [[CLI, *device_arg(radio.serial), "-e", f"flash_restore {path}"]]


RECOVER_TEXT = f"""bladeRF FX3 recovery (Nuand guide: {GUIDE_FX3}):

1. Unplug the bladeRF (and its DC jack, if used). Short pins 1 and 2 of J64
   (bladeRF 1: x40, x115) or J6 (bladeRF 2.0 micro) and plug it in: the SPI
   boot fails and the FX3 bootloader shows up as 04b4:00f3 in lsusb.
2. Remove the jumper. Flash writes fail while it is on.
3. Load the FX3 firmware into RAM:
       sdrbox firmware recover bladerf --run
   (bladeRF-cli -e "recover <bus> <address> bladeRF_fw_<version>.img", with the
   verified Nuand image). Nothing is written to flash in this step.
4. Write it to flash: sdrbox firmware flash bladerf-fx3
5. Unplug and replug. The calibration region (FPGA size, VCTCXO trim) is
   not touched by any of this.
"""


def parse_recover(text: str) -> list[tuple[str, str]]:
    """(bus, address) of FX3 bootloaders from `bladeRF-cli -e recover`."""
    out = []
    for b in re.split(r"(?im)^\s*Backend:", text or ""):
        bus, addr = _field(b, "Bus"), _field(b, "Address")
        if bus.isdigit() and addr.isdigit():
            out.append((bus, addr))
    return out


def cmd_recover(args, out, runner, fetcher, ask) -> int:
    if not args.run:
        out.write(RECOVER_TEXT)
        return 0
    code, text = runner([CLI, "-e", "recover"], 30.0)
    found = parse_recover(text) if code != 127 else []
    if not found:
        out.write(
            "error: no FX3 bootloader (04b4:00f3) seen by bladeRF-cli. Steps 1-2:\n" + RECOVER_TEXT
        )
        return 1
    if len(found) > 1:
        out.write(f"error: {len(found)} FX3 bootloaders on USB; unplug all but one\n")
        return 1
    bus, addr = found[0]
    try:
        version = resolve(FX3, args.tag, _lib_of([], runner), out)
        img = get_image(FX3, version, "x115", fetcher, None, args.sha256)
    except (fw.FirmwareError, OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    step = [CLI, "-e", f"recover {bus} {addr} {img.path}"]
    out.write(f"image {img.source} SHA-256 {img.sha256}\n$ {shlex.join(step)}\n")
    answer = args.confirm or (ask("Type BOOT to load it into the FX3's RAM: ") if ask else "")
    if answer.strip().upper() != "BOOT":
        out.write("Not confirmed: nothing loaded.\n")
        return 3
    code, text = runner(step, 120.0)
    out.write((text + "\n") if text else "")
    if problem := f"exit {code}" if code else cli_error(text):
        out.write(f"error: {CLI}: {problem}\n")
        return 1
    out.write("Running from RAM. Now write flash: sdrbox firmware flash bladerf-fx3\n")
    return 0

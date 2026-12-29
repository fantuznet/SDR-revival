"""`sdrbox firmware`: check and update HackRF, Airspy and bladeRF firmware the vendors' way.

Each target follows its maker's own support page, with the maker's own tool
(`sdrbox firmware list` shows the catalogue and every release):

    hackrf          Great Scott Gadgets stock firmware, `hackrf_spiflash -w
                    hackrf_one_usb.bin` (hackrf_pro_usb.bin on a HackRF Pro) from
                    the release archive's firmware-bin/, any release
                    (https://hackrf.readthedocs.io/en/latest/updating_firmware.html)
    mayhem          PortaPack Mayhem stable releases, `hackrf_spiflash -w` with
                    the Mayhem .bin while the PortaPack is in HackRF mode; one
                    image serves PortaPack H1, H2, H2+ and H4M on a HackRF One
                    (https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware)
    mayhem-nightly  Mayhem's daily builds (nightly-tag-YYYY-MM-DD), same steps
    airspy          Airspy R2 / Mini, `airspy_spiflash -w airspy_rom_to_ram.bin`
                    from the airspyone_firmware release zip (the zip's
                    airspy_spiflash.bat runs the same tool on Windows)

bladeRF FX3 firmware and FPGA images (hosted, ADS-B, wiphy) come from
Nuand's own pages and are handled in firmware_bladerf.py, with the same
guards; FPGA images are loaded into RAM (`load`) or installed on the PC
(`install`) rather than written.

The Airspy HF+ family and Ranger are report only. The Windows updater for
HF+ Dual Port and Discovery is a separate product from airspy_spiflash.

Nothing is written unless the person asks for it on the command line and then
confirms, at the prompt, by typing the serial number of the radio (or passes it
as --confirm SERIAL in a script). Before writing:

- the release file is downloaded from the vendor's GitHub release and its
  SHA-256 is checked against the digest GitHub publishes for the asset and
  against the pin in PINS below (both, when both exist; either is enough);
  a file with neither is refused unless --sha256 gives the expected value;
- the HackRF flash is read back into a backup file (hackrf_spiflash -r), and
  the full first Airspy sector is read twice and checked before erasure;
- stock HackRF firmware is never written over Mayhem unless --replace-mayhem
  is given: it removes the PortaPack screen and its apps.

Backups carry a .json note (radio, firmware, SHA-256), so `sdrbox firmware
restore` can put the previous firmware back with the same checks.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import uuid
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import airspy_cal, firmware_airspy
from . import config as cfg
from .fileio import read_regular_bytes
from .firmware_steps import run_live, run_step
from .processio import run_control

Runner = Callable[[Sequence[str], float], tuple[int, str]]
Fetcher = Callable[[str], bytes]
Ask = Callable[[str], str]

API = "https://api.github.com/repos/{repo}/releases"
MAX_DOWNLOAD = 64 * 1024 * 1024  # Mayhem's firmware zip is 8 MB, HackRF's tarball 26 MB
MAX_STATIONS_BYTES = 1024 * 1024


# Boards an image is built for. "one" is the HackRF One, with or without a
# PortaPack (H1, H2, H2+ and H4M all run the same Mayhem image).
BOARDS = ("one", "pro", "portarf")


@dataclass(frozen=True)
class Target:
    name: str
    title: str
    repo: str
    # Release asset name regexes, the first that matches wins. (furrtek's Havoc,
    # Mayhem's ancestor, is not listed: its archived repository publishes no
    # releases. A Havoc image of your own goes through `flash mayhem --file`.)
    assets: tuple[str, ...]
    # Board -> regexes on the member path inside the archive, tried in order
    # (older releases named the image differently).
    images: dict[str, tuple[str, ...]]
    guide: str
    family: str = "hackrf"  # the radio it is for: hackrf | airspy
    dfu: dict[str, str] = field(default_factory=dict)  # board -> DFU image regex
    channel: str = "stable"  # stable | nightly
    portapack: bool = False
    legacy: str = ""  # shown as a warning before flashing, when set

    @property
    def tool(self) -> str:
        return "airspy_spiflash" if self.family == "airspy" else "hackrf_spiflash"


MAYHEM_IMAGES = {
    # FIRMWARE_mayhem_*.zip holds firmware/firmware_hackrf.bin next to the
    # HackRF Pro and PortaRF builds and the plain HackRF hackrf_usb.bin.
    "one": (
        r"(^|/)firmware_hackrf\.bin$",
        r"(^|/)portapack-h1_h2-mayhem\.bin$",
        r"(^|/)portapack-mayhem-firmware\.bin$",
    ),
    "pro": (r"(^|/)firmware_hpro\.bin$",),
    "portarf": (r"(^|/)firmware_portarf\.bin$",),
}

TARGETS: dict[str, Target] = {
    "hackrf": Target(
        name="hackrf",
        title="HackRF, stock firmware (Great Scott Gadgets)",
        repo="greatscottgadgets/hackrf",
        assets=(r"^hackrf-[\d.]+\.tar\.xz$", r"^hackrf-[\d.]+\.zip$"),
        images={
            "one": (r"(^|/)firmware-bin/hackrf_one_usb\.bin$",),
            "pro": (r"(^|/)firmware-bin/hackrf_pro_usb\.bin$",),
        },
        dfu={
            "one": r"(^|/)firmware-bin/hackrf_one_usb\.dfu$",
            "pro": r"(^|/)firmware-bin/hackrf_pro_usb\.dfu$",
        },
        guide="https://hackrf.readthedocs.io/en/latest/updating_firmware.html",
    ),
    "mayhem": Target(
        name="mayhem",
        title="HackRF + PortaPack, Mayhem firmware (stable)",
        repo="portapack-mayhem/mayhem-firmware",
        assets=(r"^FIRMWARE_mayhem_v[\d.]+\.zip$", r"^mayhem_v[\d.]+_FIRMWARE\.zip$"),
        images=MAYHEM_IMAGES,
        guide="https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware",
        portapack=True,
    ),
    "mayhem-nightly": Target(
        name="mayhem-nightly",
        title="HackRF + PortaPack, Mayhem nightly build",
        repo="portapack-mayhem/mayhem-firmware",
        assets=(r"^FIRMWARE_mayhem_.*\.zip$", r"^mayhem_.*_FIRMWARE\.zip$"),
        images=MAYHEM_IMAGES,
        guide="https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware",
        channel="nightly",
        portapack=True,
        legacy="Nightly: an untested daily build. Mayhem recommends the stable release.",
    ),
    "airspy": Target(
        name="airspy",
        title="Airspy R2 / Mini",
        repo="airspy/airspyone_firmware",
        assets=(r"^airspy_fw_v[\w.\-]+\.zip$",),
        images={"one": (r"(^|/)airspy_rom_to_ram\.bin$",)},
        guide="https://github.com/airspy/airspyone_firmware/releases",
        family="airspy",
    ),
}

# SHA-256 of release assets, checked by hand against the vendor's release
# page (GitHub's own asset digest) and re-checked weekly by
# .github/workflows/firmware-pins.yml (scripts/ci/firmware_pins.py), which
# downloads each one. Airspy's 2020 release predates GitHub asset digests, so
# its pin is the only check besides the size.  An empty digest means "not
# pinned yet": the download then needs GitHub's digest or --sha256.
PINS: dict[tuple[str, str, str], tuple[int, str]] = {
    ("greatscottgadgets/hackrf", "v2026.01.3", "hackrf-2026.01.3.tar.xz"): (
        25945024,
        "d2b76a1115d9b4df648c29efb2f3c8e80009b7cf9a8adf37abbfdba72101b086",
    ),
    ("portapack-mayhem/mayhem-firmware", "v2.4.0", "FIRMWARE_mayhem_v2.4.0.zip"): (
        8434462,
        "62cb7f579423ae64414c70548361dd239a4afc7adbd288ae41fbbbfa14be96bd",
    ),
    (
        "airspy/airspyone_firmware",
        firmware_airspy.STOCK_TAG,
        "airspy_fw_v1.0.0-rc10-6-g4008185.zip",
    ): (
        513217,
        # No GitHub digest (2020 upload): measured by the firmware-pins run.
        "72c4b9a0d7281a9f721f216341644e7de6051ec8e934bdf3d6f39800d60109b3",
    ),
}

# airspyhf_board_id in libairspyhf. The USB product ID alone is shared.
HF_MODELS = {1: "Airspy HF+ Dual Port", 2: "Airspy HF+ Discovery", 3: "Airspy Ranger"}
HF_REFERENCE = (6, 0, 1)  # https://airspy.com/downloads/hfplus_changelog.txt

HACKRF_DFU = ("1fc9", "000c")


class FirmwareError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers


def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """(exit code, stdout+stderr); 127 when the tool is not installed."""
    if shutil.which(argv[0]) is None:
        return 127, f"({argv[0]} is not installed)"
    try:
        p = run_control(argv, timeout, finish_on_overflow=True)
    except subprocess.TimeoutExpired:
        return 124, f"({argv[0]} timed out after {timeout:.0f} s)"
    return p.returncode, (p.stdout + p.stderr).strip()


# Steps that read or write flash print their log live instead (firmware_steps.py).
run.live = run_live


def fetch(url: str) -> bytes:
    req = urllib.request.Request(
        url, headers={"User-Agent": "sdrbox-firmware", "Accept": "application/octet-stream, */*"}
    )
    if url.startswith(API.split("{")[0]):
        req.add_header("Accept", "application/vnd.github+json")
        # Optional: lifts GitHub's limit of 60 anonymous API calls an hour.
        if token := os.environ.get("GITHUB_TOKEN"):
            req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = resp.read(MAX_DOWNLOAD + 1)
    if len(data) > MAX_DOWNLOAD:
        raise FirmwareError(f"{url}: larger than {MAX_DOWNLOAD} bytes, refusing")
    return data


def cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "sdrbox" / "firmware"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def version_key(text: str) -> tuple:
    """Sortable key for 2024.02.1, v2.4.0, v1.0.0-rc10-6-g4008185 and the like.

    A release candidate sorts before the release, and -N after -rcM counts
    commits on top of it (git describe), so rc10 < rc10-6 < 1.0.0.
    """
    t = text.strip().lstrip("vV")
    m = re.match(r"(\d+(?:\.\d+)*)(?:-rc(\d+))?(?:-(\d+))?", t)
    if not m:
        return ()
    nums = tuple(int(x) for x in m.group(1).split("."))
    rc = int(m.group(2)) if m.group(2) else 10**6
    post = int(m.group(3)) if m.group(3) else 0
    return (nums, rc, post)


# ---------------------------------------------------------------- detection


@dataclass
class Radio:
    kind: str  # hackrf | airspy | airspyhf | hackrf-dfu
    serial: str = ""
    firmware: str = ""
    board: str = ""
    revision: str = ""
    mayhem: bool | None = None  # HackRF only: None = cannot tell
    notes: list[str] = field(default_factory=list)
    board_id: int | None = None  # Board ID Number or airspyhf_info Part ID
    tools: str = ""  # version of the vendor's host tools that saw it
    usb: dict | None = None  # from sysfs: speed, hub depth, bus/dev numbers
    users: list[str] = field(default_factory=list)  # processes holding it open
    # bladeRF only (firmware_bladerf.py): FPGA version, where it came from
    # ("flash" autoload or "host"), and bladeRF-cli's USB speed.
    fpga: str = ""
    fpga_source: str = ""
    usb_speed: str = ""
    # Filled by `status`: clock source (Airspy R2, HackRF, bladeRF) and the
    # Airspy's stored clock correction (airspy_cal.py). clock_state is one of
    # clockref.STATES (external, present, lost, crystal, unknown), "" = not read.
    clock: str = ""
    calibration: str = ""
    clock_state: str = ""

    @property
    def target(self) -> str | None:
        """The catalogue entry that matches what the radio runs now."""
        if self.kind == "hackrf":
            if self.mayhem is False:
                return "hackrf"
            return "mayhem-nightly" if self.firmware.startswith("n_") else "mayhem"
        return "airspy" if self.kind == "airspy" else None

    @property
    def board_key(self) -> str:
        """one | pro, from hackrf_info's board name."""
        return "pro" if re.search(r"\bpro\b|praline", self.board, re.I) else "one"


STOCK_HACKRF = re.compile(r"^\d{4}\.\d{2}\.\d+$")


def _blocks(text: str, start: str) -> list[str]:
    parts = re.split(rf"(?m)^(?={re.escape(start)})", text)
    return [p for p in parts if p.startswith(start)]


def _field(block: str, name: str) -> str:
    m = re.search(rf"(?im)^\s*{name}\s*:\s*(.+?)\s*$", block)
    return m.group(1) if m else ""


def parse_hackrf_info(text: str) -> list[Radio]:
    """Radios from `hackrf_info` (one "Found HackRF" block per board)."""
    radios = []
    tools = _field(text, "hackrf_info version")
    for b in _blocks(text, "Found HackRF"):
        fw = _field(b, "Firmware Version")
        fw = re.sub(r"\s*\(API.*\)$", "", fw)
        r = Radio(
            kind="hackrf",
            serial=_field(b, "Serial number"),
            firmware=fw,
            board=re.sub(r"^\d+\s*", "", _field(b, "Board ID Number")).strip("() "),
            revision=_field(b, "Hardware Revision"),
            board_id=_board_id(b),
            tools=tools,
        )
        # Stock releases are YYYY.MM.N. Mayhem's HackRF mode reports its own
        # version (v2.x.y, n_YYMMDD nightlies); git builds say git-<hash>.
        if STOCK_HACKRF.match(fw):
            r.mayhem = False
        elif re.match(r"^(v\d|n_\d)", fw):
            r.mayhem = True
        else:
            r.mayhem = None
            r.notes.append(f"firmware {fw or '?'} is neither a stock release nor a Mayhem one")
        radios.append(r)
    return radios


def _board_id(block: str) -> int | None:
    m = re.match(r"\s*(\d+)", _field(block, "Board ID Number"))
    return int(m.group(1)) if m else None


def parse_airspy_info(text: str) -> list[Radio]:
    """Radios from `airspy_info` (Airspy R0/R2/Mini)."""
    radios = []
    tools = _field(text, "airspy_lib_version")
    if len(text) > 128 * 1024:
        return []
    blocks = _blocks(text, "Found AirSpy board")
    if len(blocks) > 32:
        return []
    for block in blocks:
        fields = {}
        for line in block.splitlines():
            label, _, value = line.partition(":")
            key = label.strip().lower()
            if key in ("serial number", "firmware version", "board id number"):
                fields[key] = value.strip() if key not in fields else ""
        fw = fields.get("firmware version", "")
        match = re.fullmatch(
            r"AirSpy (NOS|MINI|R0|R2) (v[0-9][\w.\-]{0,63})(?: [0-9-]+)?", fw, re.I
        )
        board = "Airspy One (unverified model)"
        if match:
            board = "Airspy Mini" if match[1].upper() == "MINI" else "Airspy R0/R2"
        board_id = re.fullmatch(r"(\d{1,3})(?: \([^)]+\))?", fields.get("board id number", ""))
        serial = fields.get("serial number", "")
        radios.append(
            Radio(
                kind="airspy",
                serial=serial if re.fullmatch(r"0x[0-9a-fA-F]{16}", serial) else "",
                firmware=match[2] if match else fw[:255] if fw.isprintable() else "",
                board=board,
                board_id=int(board_id[1]) if board_id else None,
                tools=tools,
            )
        )
    for r in radios:
        if sum(x.serial.lower() == r.serial.lower() for x in radios) > 1:
            r.board_id = None
            r.notes.append("Duplicate Airspy serial. Check one board at a time.")
    return radios


def _hf_guidance(part: int | None, firmware: str) -> str:
    """Compare only documented HF+ models to a dated, offline reference."""
    if part == 3:
        return "Ranger is report only. Check https://airspy.com/airspy-ranger/ for this model."
    if part not in (1, 2):
        return "Unknown model, report only. Confirm the part ID with Airspy before using a Windows updater."
    page = "airspy-hf-discovery" if part == 2 else "airspy-hf-plus"
    source = f"https://airspy.com/{page}/#firmware-updates"
    version = re.fullmatch(r"R(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?:-CD)?", firmware)
    if firmware == "R1.00.00":
        advice = "Use Airspy's special recovery instructions for R1.00.00."
    elif not version:
        return "Check the installed version with Airspy first. Report only."
    elif tuple(map(int, version.groups())) < HF_REFERENCE:
        advice = "An update is documented. Check the release notes before updating."
    else:
        advice = "At or above this reference. Avoid downgrading."
    reference = ".".join(map(str, HF_REFERENCE))
    return f"Windows updater (report only). Offline reference R{reference} (2026-12-02). {advice} {source}"


def _hf_serial(value: str) -> str:
    """Canonical 64-bit identity from airspyhf_info or the USB string descriptor."""
    m = re.fullmatch(r"(?:AIRSPYHF SN:[ \t]*)?(?:0x)?([0-9a-f]{1,16})", value, re.I)
    return m[1].lower().zfill(16) if m and int(m[1], 16) else ""


HF_INFO_LIMIT = 128 * 1024
HF_BOARD_LIMIT = 32
HF_RATE_LIMIT = 32


def _hf_duplicates(serials: list[str]) -> set[str]:
    seen, duplicates = set(), set()
    for raw in serials:
        serial = _hf_serial(raw)
        if serial in seen:
            duplicates.add(serial)
        seen.add(serial)
    return duplicates


def _hf_ambiguous(radio: Radio) -> None:
    radio.board = "Airspy HF+ family"
    radio.board_id = None
    radio.firmware = ""
    radio.notes = ["Duplicate serial. Check one receiver at a time before identifying the model."]


def parse_airspyhf_info(text: str) -> list[Radio]:
    """The old tool prints the firmware before the serial. New tools lead with S/N."""
    if len(text) > HF_INFO_LIMIT:
        return []
    library = re.search(
        r"(?im)^(?:AirSpy HF library version|airspyhf_lib_version):[ \t]*([0-9.]{1,32})[ \t]*\r?$",
        text,
    )
    tools = library[1] if library else ""
    start = r"(?im)^[ \t]*Found AirSpy board\b"
    legacy_format = bool(re.search(start, text))
    if not legacy_format:
        start = r"(?im)^[ \t]*(?=(?:S/N|Serial Number)[ \t]*:|airspyhf_board_partid_serialno_read\(\) failed)"
    # run() appends stderr to stdout. In the current tool a failed ID read
    # omits the entire receiver header. A following version or rate could
    # belong to any preceding receiver. Legacy tools have separate markers.
    missing_id = not legacy_format and re.search(
        r"airspyhf_board_partid_serialno_read\(\)[ \t]+failed", text, re.I
    )
    blocks = re.split(start, text, maxsplit=HF_BOARD_LIMIT + 1)[1:]
    if len(blocks) > HF_BOARD_LIMIT:
        return []  # an omitted record could duplicate a serial
    radios = []
    for block in blocks:
        fields = {}
        rates = []
        for line in block.splitlines():
            if not legacy_format and not line.strip():
                break
            key, _, value = line.strip().partition(":")
            key = key.lower().strip()
            if key in ("serial number", "s/n"):
                key = "serial"
            elif key in ("part id", "part id number"):
                key = "part"
            elif key.startswith(("available sample rate", "supported sample rate")):
                for rate in re.finditer(r"\b(\d{1,5})\s*k(?:s/s|sps)\b", value, re.I):
                    if len(rates) >= HF_RATE_LIMIT:
                        break
                    rates.append(int(rate[1]))
                if not legacy_format and key.startswith("available sample rate"):
                    break  # the last line of the current format
                continue
            elif key != "firmware version":
                legacy = re.fullmatch(r"(\d{1,2}\.\d{1,6})\s+MSPS", key, re.I)
                if legacy and len(rates) < HF_RATE_LIMIT:
                    rates.append(round(float(legacy[1]) * 1000))
                continue
            # Never identify a model from conflicting fields.
            fields[key] = value.strip() if key not in fields else ""
        serial = fields.get("serial", "")
        if not _hf_serial(serial):
            continue
        part = fields.get("part", "")
        board_id = int(part, 16) if re.fullmatch(r"(?:0[xX])?[a-fA-F0-9]{1,8}", part) else None
        firmware = fields.get("firmware version", "")
        if missing_id or len(firmware) > 255 or not firmware.isprintable():
            firmware = ""
        notes = [_hf_guidance(board_id, firmware)]
        if rates and not missing_id:
            notes.append("Reported sample rates (kS/s): " + ", ".join(map(str, rates)))
        radios.append(
            Radio(
                kind="airspyhf",
                serial=serial,
                firmware=firmware,
                board=HF_MODELS.get(board_id, "Airspy HF+ family"),
                board_id=board_id,
                tools=tools,
                notes=notes,
            )
        )
    duplicates = _hf_duplicates([r.serial for r in radios])
    for r in radios:
        if _hf_serial(r.serial) in duplicates:
            _hf_ambiguous(r)
    return radios


def parse_lsusb(text: str) -> list[Radio]:
    out = []
    for line in text.splitlines():
        m = re.search(r"ID ([0-9a-f]{4}):([0-9a-f]{4})", line, re.I)
        if m and (m.group(1).lower(), m.group(2).lower()) == HACKRF_DFU:
            out.append(
                Radio(
                    kind="hackrf-dfu",
                    board="NXP LPC in DFU recovery mode (1fc9:000c)",
                    notes=["Shared USB ID. Only use HackRF recovery with an identified HackRF."],
                )
            )
    return out


USB_IDS = {
    ("1d50", "6089"): "hackrf",
    ("1d50", "60a1"): "airspy",
    ("2cf0", "5246"): "bladerf",  # bladeRF 1
    ("2cf0", "5250"): "bladerf",  # bladeRF 2.0 micro
    ("1d50", "6066"): "bladerf",  # bladeRF 1, FX3 firmware older than v2.0.0
}
# USB_IDS also feeds clock monitoring and USB resets. Keep HF+ report-only.
REPORT_USB_IDS = {**USB_IDS, ("03eb", "800c"): "airspyhf"}
SYSFS_USB = Path("/sys/bus/usb/devices")
PROC = Path("/proc")


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def usb_devices(sysfs: Path = SYSFS_USB, ids: dict[tuple[str, str], str] = USB_IDS) -> list[dict]:
    """HackRF, Airspy and bladeRF boards in sysfs: speed, hub depth, serial, bus/dev, age."""
    out = []
    for dev in sorted(sysfs.glob("*")) if sysfs.is_dir() else []:
        kind = ids.get((_read(dev / "idVendor"), _read(dev / "idProduct")))
        if not kind:
            continue
        name = dev.name  # 1-4 is on a root port, 1-4.2 behind one hub, ...
        out.append(
            {
                "kind": kind,
                "port": name,
                "hubs": name.split("-", 1)[-1].count("."),
                "speed": _read(dev / "speed"),  # Mbit/s: 480 = USB 2 high speed
                "serial": _read(dev / "serial"),
                "busnum": _read(dev / "busnum"),
                "devnum": _read(dev / "devnum"),
                # Milliseconds since it was plugged in ("" when the kernel does not say).
                "connected_ms": _read(dev / "power" / "connected_duration"),
            }
        )
    return out


def holders(busnum: str, devnum: str, proc: Path = PROC) -> list[str]:
    """`name (pid N)` of every process holding /dev/bus/usb/BBB/DDD open."""
    try:
        node = f"/dev/bus/usb/{int(busnum):03d}/{int(devnum):03d}"
    except ValueError:
        return []
    found = []
    for piddir in proc.glob("[0-9]*"):
        try:
            fds = list((piddir / "fd").iterdir())
        except OSError:
            continue  # gone, or another user's without root
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target == node:
                found.append(f"{_read(piddir / 'comm') or '?'} (pid {piddir.name})")
                break
    return found


def _match_usb(radio: Radio, devices: list[dict]) -> dict | None:
    mine = [d for d in devices if d["kind"] == radio.kind]
    if radio.kind == "airspy":
        matches = [d for d in mine if firmware_airspy.usb_matches(radio.serial, d["serial"])]
        return matches[0] if len(matches) == 1 else None
    if radio.kind == "airspyhf":
        serial = _hf_serial(radio.serial)
        matches = [d for d in mine if serial and _hf_serial(d["serial"]) == serial]
        return matches[0] if len(matches) == 1 else None
    if radio.serial:
        tail = radio.serial.lower().removeprefix("0x").lstrip("0")
        by_serial = [d for d in mine if tail and d["serial"].lower().endswith(tail)]
        if by_serial:
            return by_serial[0]
    return mine[0] if len(mine) == 1 else None


def detect(
    runner: Runner = run, sysfs: Path = SYSFS_USB, proc: Path = PROC
) -> tuple[list[Radio], list[str]]:
    """Radios found by the vendors' read-only tools, and notes on missing tools."""
    radios: list[Radio] = []
    notes: list[str] = []
    for argv, parser in (
        (["hackrf_info"], parse_hackrf_info),
        (["airspy_info"], parse_airspy_info),
        (["airspyhf_info"], parse_airspyhf_info),
        (["lsusb"], parse_lsusb),
    ):
        code, text = runner(argv, 20.0)
        if code == 127:
            notes.append(f"{argv[0]} is not installed")
            continue
        if re.search(r"busy|LIBUSB_ERROR_ACCESS|-1000", text, re.I) and argv[0] != "lsusb":
            notes.append(
                f"{argv[0]}: a radio is in use or not accessible ({text.splitlines()[-1]}). "
                "Stop the sdrbox stations using it (dashboard, or sudo systemctl stop sdrbox) "
                "and other SDR programs, then try again."
            )
        if code != 0 and argv[0] in ("airspy_info", "lsusb"):
            notes.append(f"{argv[0]} did not complete. Ignoring partial device identities.")
            continue
        if argv[0] == "airspyhf_info":
            # The vendor tool can return success even after a failed open.
            if "No devices attached." in text:
                continue
            rows = parser(text) if code == 0 else []
            if not rows or re.search(r"(?im)^[ \t]*airspyhf_.*failed", text):
                notes.append(
                    "airspyhf_info returned an incomplete report. Check permissions and retry "
                    "with one idle receiver at a time."
                )
            radios.extend(rows)
            continue
        radios.extend(parser(text))
        if argv[0] == "lsusb":
            radios.extend(bladerf.parse_lsusb(text))
    blade, blade_notes = bladerf.detect(runner)
    radios.extend(blade)
    notes.extend(blade_notes)
    devices = usb_devices(sysfs, REPORT_USB_IDS)
    duplicate_hf = _hf_duplicates([r.serial for r in radios if r.kind == "airspyhf"])
    duplicate_hf.update(_hf_duplicates([d["serial"] for d in devices if d["kind"] == "airspyhf"]))
    for r in radios:
        if r.kind == "airspyhf" and _hf_serial(r.serial) in duplicate_hf:
            _hf_ambiguous(r)
            continue
        if r.kind in ("hackrf", "airspy", "airspyhf", "bladerf"):
            r.usb = _match_usb(r, devices)
            if r.kind == "airspy":
                if r.usb is None and any(d["kind"] == "airspy" for d in devices):
                    r.board_id = None
                    r.notes.append("USB does not uniquely confirm the reported Airspy serial.")
                try:
                    firmware_airspy.check_radio(r)
                except ValueError as exc:
                    r.notes.append(str(exc))
                    r.board_id = None
            if r.usb:
                r.users = holders(r.usb["busnum"], r.usb["devnum"], proc)
    for dev in devices:
        if dev["kind"] == "airspyhf" and not any(r.usb is dev for r in radios):
            notes.append(
                f"Airspy HF+ family on USB port {dev['port']} has no unique airspyhf_info match. "
                "Check the airspyhf tools, permissions and other programs using the receiver."
            )
    return radios, notes


# ---------------------------------------------------------------- releases


@dataclass(frozen=True)
class Release:
    target: Target
    tag: str
    asset: str
    url: str
    size: int
    digest: str  # hex sha256 from GitHub, "" when GitHub has none
    published: str = ""

    @property
    def pin(self) -> tuple[int, str] | None:
        return PINS.get((self.target.repo, self.tag, self.asset))


def _stable(rel: dict) -> bool:
    return (
        not rel.get("draft")
        and not rel.get("prerelease")
        and "nightly" not in (rel.get("tag_name") or "")
    )


def _asset(target: Target, rel: dict) -> Release:
    assets = rel.get("assets", [])
    for pattern in target.assets:
        for a in assets:
            if re.search(pattern, a.get("name", "")):
                url = a.get("browser_download_url", "")
                if not url.startswith("https://github.com/"):
                    raise FirmwareError(f"unexpected download host in {url!r}")
                digest = (a.get("digest") or "").removeprefix("sha256:")
                return Release(
                    target,
                    rel["tag_name"],
                    a["name"],
                    url,
                    int(a.get("size", 0)),
                    digest,
                    rel.get("published_at") or "",
                )
    raise FirmwareError(
        f"{target.repo} {rel.get('tag_name')}: no asset matching {' or '.join(target.assets)}"
    )


def _in_channel(target: Target, rel: dict) -> bool:
    if rel.get("draft"):
        return False
    return _stable(rel) if target.channel == "stable" else not _stable(rel)


def release(target: Target, tag: str | None = None, fetcher: Fetcher = fetch) -> Release:
    """The newest release of the target's channel (or `tag`) and its firmware asset."""
    base = API.format(repo=target.repo)
    if tag:
        return _asset(target, json.loads(fetcher(f"{base}/tags/{tag}")))
    if target.channel == "nightly":
        for rel in json.loads(fetcher(f"{base}?per_page=30")):
            if _in_channel(target, rel):
                return _asset(target, rel)
        raise FirmwareError(f"{target.repo}: no nightly build found")
    # GitHub's "latest" is the newest release not marked draft or
    # prerelease. Mayhem publishes a nightly every day, so a plain list
    # can hold no stable release at all.
    rel = json.loads(fetcher(f"{base}/latest"))
    if not _stable(rel):
        raise FirmwareError(f"{target.repo}: latest release {rel.get('tag_name')} is not stable")
    return _asset(target, rel)


def releases(
    target: Target, limit: int = 10, fetcher: Fetcher = fetch, pages: int = 3
) -> list[Release | str]:
    """Up to `limit` releases of the target's channel, newest first. A release
    without a usable asset is listed as a string saying so."""
    base = API.format(repo=target.repo)
    out: list[Release | str] = []
    for page in range(1, pages + 1):
        batch = json.loads(fetcher(f"{base}?per_page=100&page={page}"))
        for rel in batch:
            if not _in_channel(target, rel):
                continue
            try:
                out.append(_asset(target, rel))
            except FirmwareError as exc:
                out.append(str(exc))
            if len(out) >= limit:
                return out
        if len(batch) < 100:
            break
    return out


def verify(rel: Release, data: bytes, expected: str | None = None) -> list[str]:
    """Check size and SHA-256; returns what was checked. Raises when it fails."""
    got = sha256(data)
    checks = []
    if rel.size and len(data) != rel.size:
        raise FirmwareError(f"{rel.asset}: {len(data)} bytes, GitHub says {rel.size}")
    if rel.digest:
        if got != rel.digest:
            raise FirmwareError(f"{rel.asset}: SHA-256 {got} differs from GitHub's {rel.digest}")
        checks.append("GitHub asset digest")
    pin = rel.pin
    if pin and pin[1]:
        if got != pin[1] or (pin[0] and len(data) != pin[0]):
            raise FirmwareError(f"{rel.asset}: SHA-256 {got} differs from the pinned {pin[1]}")
        checks.append("sdrbox pin")
    if expected:
        if got != expected.lower():
            raise FirmwareError(f"{rel.asset}: SHA-256 {got} differs from --sha256 {expected}")
        checks.append("--sha256")
    if not checks:
        raise FirmwareError(
            f"{rel.asset}: neither GitHub nor sdrbox publishes a SHA-256 for it (got {got}). "
            "Compare it with the vendor's release page and pass --sha256 to go on."
        )
    return checks


def _pick(names: list[str], name: str, patterns: Sequence[str]) -> str:
    """The one member matching the first pattern that matches anything."""
    for pattern in patterns:
        hits = [m for m in names if re.search(pattern, m, re.I)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise FirmwareError(
                f"{name}: expected one image matching {pattern}, found {len(hits)} "
                f"({', '.join(hits)}). Use --file to pick one."
            )
    listing = ", ".join(sorted(names)) or "(empty)"
    raise FirmwareError(
        f"{name}: no image matching {' or '.join(patterns)}. Contents: {listing}. "
        "Use --file to pick one."
    )


def extract(archive: bytes, name: str, patterns: str | Sequence[str]) -> tuple[str, bytes]:
    """(member path, content) of the image in a release asset. A bare .bin or
    .dfu asset is the image itself. Nothing is written to disk here, so paths
    inside the archive cannot escape anywhere."""
    pats = (patterns,) if isinstance(patterns, str) else tuple(patterns)
    if name.endswith((".bin", ".dfu")):
        _pick([name], name, pats)
        return name, archive
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            names = [i.filename for i in zf.infolist() if not i.is_dir()]
            hit = _pick(names, name, pats)
            return hit, zf.read(hit)
    if name.endswith((".tar.xz", ".tar.gz", ".tar")):
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            files = {i.name: i for i in tf.getmembers() if i.isfile()}
            hit = _pick(list(files), name, pats)
            fh = tf.extractfile(files[hit])
            if fh is None:
                raise FirmwareError(f"{name}: cannot read {hit}")
            return hit, fh.read()
    raise FirmwareError(f"{name}: unknown archive type")


def patterns_for(target: Target, board: str, dfu: bool = False) -> tuple[str, ...]:
    table = {k: (v,) for k, v in target.dfu.items()} if dfu else target.images
    if board not in table:
        kind = "DFU image" if dfu else "image"
        raise FirmwareError(
            f"{target.name} has no {kind} for board {board!r} (has: {', '.join(table) or 'none'})"
        )
    return table[board]


@dataclass
class Image:
    target: Target
    path: Path
    sha256: str
    source: str  # "<repo> <tag> <asset>!<member>" or the --file path
    checks: list[str]


def get_image(
    target: Target,
    tag: str | None = None,
    expected: str | None = None,
    fetcher: Fetcher = fetch,
    dest: Path | None = None,
    member_re: str | None = None,
    board: str = "one",
    dfu: bool = False,
) -> Image:
    """Download, verify and unpack the official image into the cache."""
    patterns = (member_re,) if member_re else patterns_for(target, board, dfu)
    rel = release(target, tag, fetcher)
    data = fetcher(rel.url)
    checks = verify(rel, data, expected)
    member, blob = extract(data, rel.asset, patterns)
    dest = (dest or cache_dir()) / target.name / rel.tag
    dest.mkdir(parents=True, exist_ok=True)
    (dest / rel.asset).write_bytes(data)
    out = dest / PurePosixPath(member).name
    if out.name != rel.asset:  # a bare .bin asset is already written
        out.write_bytes(blob)
    return Image(target, out, sha256(blob), f"{target.repo} {rel.tag} {rel.asset}!{member}", checks)


# ---------------------------------------------------------------- flashing


def _hackrf_plan(image: Path, radio: Radio, backup: Path | None) -> list[list[str]]:
    steps: list[list[str]] = []
    dev = ["-d", radio.serial] if radio.serial else []
    if backup:
        steps.append(["hackrf_spiflash", *dev, "-r", str(backup)])
    steps.append(["hackrf_spiflash", *dev, "-w", str(image)])
    steps.append(["hackrf_spiflash", *dev, "-R"])
    return steps


def pick_radio(
    radios: list[Radio], target: Target, serial: str | None, notes: Sequence[str] = ()
) -> Radio:
    kind = target.family
    found = [r for r in radios if r.kind == kind]
    if serial:
        found = [r for r in found if r.serial.lower().endswith(serial.lower())]
    if not found:
        hint = (
            " (shared DFU ID detected, verify the hardware first)"
            if any(r.kind == "hackrf-dfu" for r in radios)
            else ""
        )
        busy = next((n for n in notes if "in use" in n), "")
        raise FirmwareError(
            f"no {kind} found{' with serial ' + serial if serial else ''}{hint}"
            + (f". {busy}" if busy else "")
        )
    if len(found) > 1:
        raise FirmwareError(
            f"{len(found)} {kind} radios found; choose one with --serial "
            f"({', '.join(r.serial for r in found)})"
        )
    return found[0]


# Board IDs reported by hackrf_info (libhackrf hackrf_board_id).
HACKRF_BOARDS = {0: "Jellybean", 1: "Jawbreaker", 2: "HackRF One", 3: "rad1o", 4: "HackRF One"}
# Lowest stock release, and lowest host tools, for a HackRF One revision.
# r9 support came with 2023.01.1 (Mayhem's guide warns about older packages);
# r10 is held to 2024.02.1 as a conservative floor.
MIN_FOR_REVISION = {"r9": "2023.01.1", "r10": "2024.02.1"}
PORTAPACKS = ("H1", "H2", "H2+", "H4M")
# Lowest Mayhem release for a PortaPack model (H4M came out with Mayhem 2.0).
MIN_MAYHEM = {"H4M": "v2.0.0"}


def _older(version: str, floor: str) -> bool:
    v, f = version_key(version), version_key(floor)
    return bool(v) and bool(f) and v < f


def hardware_guard(
    target: Target,
    radio: Radio,
    board: str,
    tag: str | None,
    portapack: str | None,
) -> list[str]:
    """Refuse firmware that does not fit the detected hardware or host tools;
    return the softer warnings (USB speed, hubs, battery)."""
    warnings: list[str] = []
    if radio.users:
        raise FirmwareError(
            f"the radio is in use by {', '.join(radio.users)}. Stop that first (sdrbox "
            "stations: dashboard, or sudo systemctl stop sdrbox); flashing a radio that a "
            "program is streaming from fails half-way."
        )
    if target.family == "airspy":
        if radio.board_id not in (None, 0):
            raise FirmwareError(
                f"airspy_info reports board ID {radio.board_id}, not 0 (AIRSPY): this image is "
                "for the Airspy R0/R2/Mini only"
            )
    else:
        name = HACKRF_BOARDS.get(radio.board_id or -1, radio.board)
        if radio.board_id is not None and radio.board_id not in (2, 4) and radio.board_key != "pro":
            raise FirmwareError(
                f"hackrf_info reports board ID {radio.board_id} ({name}); sdrbox only flashes "
                "the HackRF One and HackRF Pro. Follow the vendor guide by hand."
            )
        floor = MIN_FOR_REVISION.get(radio.revision.lower())
        if floor and radio.tools and _older(radio.tools, floor):
            raise FirmwareError(
                f"hardware {radio.revision} needs HackRF host tools {floor} or newer; these are "
                f"{radio.tools}. Install a newer hackrf package (or build it from "
                "greatscottgadgets/hackrf) first."
            )
        if floor and target.name == "hackrf" and tag and _older(tag, floor):
            raise FirmwareError(
                f"stock {tag} predates support for hardware {radio.revision} (needs {floor} or "
                "newer): the radio would not work afterwards"
            )
        if radio.tools and _older(radio.tools, "2021.03.1"):
            warnings.append(
                f"HackRF host tools {radio.tools} are old; 2023.01.1 or newer check that an "
                "image fits the board before writing."
            )
        if target.portapack and portapack:
            need = MIN_MAYHEM.get(portapack)
            if need and target.name.startswith("mayhem") and tag and _older(tag, need):
                raise FirmwareError(f"the PortaPack {portapack} needs Mayhem {need} or newer")
        if target.portapack and portapack in ("H2+", "H4M"):
            warnings.append(
                f"PortaPack {portapack}: charge its battery or keep it on USB power while "
                "flashing; a power cut mid-write needs DFU recovery."
            )
    if radio.usb:
        if radio.usb.get("speed") and radio.usb["speed"] != "480":
            warnings.append(
                f"the radio runs at {radio.usb['speed']} Mbit/s, not USB 2 high speed (480): "
                "check the cable and port."
            )
        if radio.usb.get("hubs"):
            warnings.append(
                f"the radio is behind {radio.usb['hubs']} USB hub(s) (port {radio.usb['port']}); "
                "for flashing, a port on the PC itself or a powered hub is safer."
            )
    return warnings


def guard(
    target: Target,
    radio: Radio,
    replace_mayhem: bool,
    board: str = "one",
    tag: str | None = None,
    portapack: str | None = None,
) -> list[str]:
    """Refusals (raised) and warnings for this image on this radio."""
    warnings = hardware_guard(target, radio, board, tag, portapack)
    if target.name == "hackrf" and radio.mayhem is not False and not replace_mayhem:
        what = "runs Mayhem" if radio.mayhem else "may run Mayhem (version not recognised)"
        raise FirmwareError(
            f"this HackRF {what} ({radio.firmware}). Stock firmware would remove the PortaPack "
            "screen and apps. Update Mayhem instead (`sdrbox firmware flash mayhem`), or pass "
            "--replace-mayhem if you really want stock firmware."
        )
    if target.family == "hackrf" and (radio.board_key == "pro") != (board == "pro"):
        raise FirmwareError(
            f"image for board {board!r} but this radio reports {radio.board or '?'!r}; "
            f"use --board {radio.board_key}"
        )
    if target.legacy:
        warnings.append(target.legacy)
    if target.portapack:
        warnings.append(
            "Put the PortaPack in HackRF mode first (HackRF icon on its main menu); the PC "
            "then sees a normal HackRF."
        )
        if target.name.startswith("mayhem"):
            warnings.append(
                "Update the SD card to the same release afterwards (COPY_TO_SDCARD zip from "
                "the release page): external apps only run with matching firmware."
            )
    if (
        target.name == "hackrf"
        and tag
        and version_key(tag)
        and version_key(tag) < version_key("2021.03.1")
    ):
        warnings.append(
            f"{tag} predates 2021.03.1: after flashing, program the CPLD with the same "
            "release's tools: hackrf_cpldjtag -x firmware/cpld/sgpio_if/default.xsvf"
        )
    return warnings


def confirm(radio: Radio, given: str | None, ask: Ask | None) -> bool:
    """The person types the radio's serial (its last 4 characters are enough)."""
    want = radio.serial.lower()
    if given is not None:
        return bool(want) and want.endswith(given.lower()) and len(given) >= 4
    if ask is None:
        return False
    answer = ask(
        f"Type the last 4 characters of serial {radio.serial} to flash, anything else stops: "
    )
    a = answer.strip().lower()
    return bool(want) and len(a) >= 4 and want.endswith(a)


def _tty_ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


# ---------------------------------------------------------------- clocks


HACKRF_CLKIN = re.compile(r"CLKIN status: *(no )?clock signal detected", re.I)


# airspy_cal.ClockState (source, signal on the input now) -> clockref state
AIRSPY_STATES = {
    ("external", True): "external",
    ("external", False): "lost",
    ("crystal", True): "present",
    ("crystal", False): "crystal",
}


def probe_clocks(radios: list[Radio], runner: Runner, *, calibration: bool = True) -> None:
    """Clock source of each Airspy R2, HackRF and bladeRF, and each Airspy's stored
    correction.

    Read-only: airspy_si5351c and airspy_spiflash -r on an Airspy, hackrf_clock -i
    on a HackRF, bladeRF-cli -e "print ..." on a bladeRF (firmware_bladerf.py).
    A radio another program holds is skipped (the tools could not open it).
    """
    for r in radios:
        if r.users:
            continue
        if r.kind == "airspy":
            if r.board_id is None and r.notes:
                continue  # detection could not validate the identity
            if r.board != "Airspy Mini":  # the Mini has no clock input
                state = airspy_cal.clock_state(r.serial, runner)
                r.clock = state.describe()
                if r.clock:
                    r.clock_state = AIRSPY_STATES.get((state.source, state.signal_now), "unknown")
            if not calibration:
                continue
            if not firmware_airspy.compatible(r.firmware):
                r.notes.append(
                    "Flash and calibration unavailable for older or unrecognised Airspy firmware."
                )
                continue
            cal, why = airspy_cal.read(r.serial, runner)
            if cal or "not installed" not in why:
                r.calibration = cal.describe() if cal else f"unknown ({why})"
        elif r.kind == "hackrf":
            code, text = runner(
                ["hackrf_clock", "-i", *(["-d", r.serial] if r.serial else [])], 15.0
            )
            rows = [line.strip() for line in text.splitlines() if "clkin status" in line.lower()]
            m = HACKRF_CLKIN.fullmatch(rows[0]) if code == 0 and len(rows) == 1 else None
            if m and m[1]:
                r.clock, r.clock_state = "no reference on CLKIN: own crystal", "crystal"
            elif m:
                # The firmware picks its clock each time a stream starts
                # (activate_best_clock_source): CLKIN when a signal is there.
                r.clock = "signal detected on CLKIN (frequency and active source unverified)"
                if r.mayhem:
                    # A PortaPack switches its own reference oscillator onto CLKIN
                    # when no external clock was found: hackrf_clock sees it too.
                    r.clock += (
                        "; with a PortaPack this can also be its own reference oscillator: "
                        "the screen shows EXT, PPK or HRF while a stream runs"
                    )
                r.clock_state = "present"
            elif code != 127:
                r.clock = "CLKIN status unknown (hackrf_clock -i failed)"
                r.clock_state = "unknown"
        elif r.kind == "bladerf":
            r.clock, r.clock_state = bladerf.clock_reference(r, runner)


def remember_clocks(radios: list[Radio]) -> None:
    """Keep each reading for `sdrbox clock` and the dashboard (clockref.Cache), and
    show a busy radio's last reading with its time."""
    from . import clockref

    cache = clockref.Cache()
    readings = clockref.readings_from(radios, cache, time.time())
    cache.save(readings)
    by_key = {x.key: x for x in readings}
    for r in radios:
        x = by_key.get(f"{r.kind}:{clockref.norm_serial(r.serial)}")
        if x and not x.live and x.checked and not r.clock:
            r.clock = f"last known {clockref.when_text(x.checked, time.time())}: {x.detail}"


def _same_serial(a: str, b: str) -> bool:
    a = a.lower().removeprefix("0x").lstrip("0")
    b = b.lower().removeprefix("0x").lstrip("0")
    return bool(a) and bool(b) and (a.endswith(b) or b.endswith(a))


def station_config(config_path: str | None) -> cfg.Config | None:
    """One bounded snapshot for both clock and firmware advice. None means unreadable."""
    import yaml

    path = Path(config_path) if config_path else Path(cfg.DEFAULT_PATH)
    try:
        if path == Path(cfg.DEFAULT_PATH) and not path.exists():
            return cfg.Config({}, {})  # standalone firmware tools, no stations file
        raw = read_regular_bytes(path, MAX_STATIONS_BYTES).data
        return cfg.parse(yaml.safe_load(raw) or {})
    except Exception:  # `sdrbox check` diagnoses broken configs, which can contain credentials
        return None


def clock_config_notes(radios: list[Radio], config_path: str | cfg.Config | None) -> list[str]:
    """Stations file says `clock: external`, but the radio is not on the reference."""
    conf = config_path if isinstance(config_path, cfg.Config) else station_config(config_path)
    if conf is None:
        return []
    from . import clockref

    notes = []
    for name, spec in conf.devices.items():
        driver = spec.match.get("driver", "")
        serial = spec.match.get("serial", "")
        for r in radios:
            if r.kind != driver or not r.clock or (serial and not _same_serial(serial, r.serial)):
                continue
            label = f"{r.board or r.kind} {r.serial}".strip()
            agrees, why = clockref.agreement(spec.clock, r.kind, r.clock_state, r.mayhem, label)
            if agrees is False:
                notes.append(f"devices: {name} {why}")
            if r.kind == "airspy" and spec.ppm and r.calibration[:1] in "+-":
                notes.append(
                    f"devices: {name} sets ppm: {spec.ppm:g} and the Airspy also stores a "
                    "correction: remove the ppm line, or it is corrected twice"
                )
    return notes


# ---------------------------------------------------------------- commands


def cmd_status(
    args,
    out,
    runner: Runner = run,
    fetcher: Fetcher = fetch,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    radios, notes = detect(runner, sysfs, proc)
    probe_clocks(radios, runner)
    remember_clocks(radios)
    conf = station_config(getattr(args, "config", None))
    if conf is not None:
        notes.extend(clock_config_notes(radios, conf))
    elif any(r.kind == "bladerf" for r in radios):
        notes.append(
            "Cannot check OpenWebRX+ assignments. Check the stations file with sdrbox check."
        )
    latest: dict[str, str] = {}
    if not args.offline:
        for name in {r.target for r in radios if r.target}:
            try:
                latest[name] = release(TARGETS[name], fetcher=fetcher).tag
            except Exception as exc:  # network, rate limit: the report still helps
                notes.append(f"latest {name} release unknown: {exc}")
    rows = []
    for r in radios:
        if r.kind == "bladerf":
            continue
        new = latest.get(r.target or "", "")
        if r.kind == "hackrf-dfu":
            action = "verify hardware before recovery (shared DFU ID)"
        elif r.kind == "bladerf-boot":
            action = "recover (sdrbox firmware recover bladerf)"
        elif r.kind == "bladerf-old":
            action = "see the bladeRF line" if any(b.kind == "bladerf" for b in radios) else ""
        elif r.target is None or (
            r.kind == "airspy" and (r.board_id != 0 or not firmware_airspy.compatible(r.firmware))
        ):
            action = "report only"
        elif not new:
            action = "?" if not args.offline else ""
        elif r.kind == "airspy" and new != firmware_airspy.STOCK_TAG:
            action = "report only (unreviewed Airspy release)"
        elif version_key(r.firmware) and version_key(r.firmware) >= version_key(new):
            action = "up to date"
        else:
            action = f"update: sdrbox firmware flash {r.target}"
        rows.append(
            {
                "kind": r.kind,
                "board": r.board,
                "serial": r.serial,
                "revision": r.revision,
                "firmware": r.firmware,
                "flavour": {True: "mayhem", False: "stock", None: "?"}[r.mayhem]
                if r.kind == "hackrf"
                else "",
                "latest": new,
                "action": action,
                "tools": r.tools,
                "usb": r.usb,
                "in_use_by": r.users,
                "clock": r.clock,
                "clock_state": r.clock_state,
                "calibration": r.calibration,
                "notes": r.notes,
            }
        )
    # bladeRF versions come from sdrbox's catalogue of Nuand's pages: no lookup.
    serials = [r.serial for r in radios if r.kind == "bladerf"]
    rows += bladerf.status_rows(radios, bladerf.openwebrx_libraries(conf, serials, runner))
    if args.json:
        out.write(json.dumps({"radios": rows, "notes": notes}, indent=2) + "\n")
        return 0
    if not rows:
        out.write("No HackRF, Airspy or bladeRF status available.\n")
    for row in rows:
        out.write(
            f"{row['board'] or row['kind']}  serial {row['serial'] or '-'}"
            f"{'  ' + row['revision'] if row['revision'] else ''}\n"
            f"  firmware {row['firmware'] or '-'}"
            f"{' (' + row['flavour'] + ')' if row['flavour'] else ''}"
            f"{'  latest ' + row['latest'] if row['latest'] else ''}"
            f"  -> {row['action'] or 'offline'}\n"
        )
        if row["kind"] == "bladerf":
            if row["openwebrx_libbladerf"] is not None:
                out.write(
                    f"  OpenWebRX+ libbladeRF (Debian package): "
                    f"{row['openwebrx_libbladerf'] or 'unknown'}\n"
                )
            src = {"flash": " (autoloaded from flash)", "host": " (loaded by the PC)"}
            said = row["fpga_reports"]
            out.write(
                f"  FPGA {row['fpga']}{src.get(row['fpga_source'], '')}"
                f"  hosted image for this board and libbladeRF: {row['fpga_latest']}"
                f"{f' (reports {said})' if said and 'v' + said != row['fpga_latest'] else ''}"
                f"{'  -> ' + row['fpga_action'] if row['fpga_action'] else ''}\n"
            )
            if row["fpga_pc"] == "none found":
                out.write("  PC's hosted image: none found, so libbladeRF cannot load the FPGA\n")
            elif row["fpga_pc"]:
                out.write(f"  PC's hosted image: {row['fpga_pc']}\n")
        usb = row["usb"] or {}
        if usb or row["tools"]:
            out.write(
                f"  host tools {row['tools'] or '?'}"
                + (f"  USB {usb.get('speed') or '?'} Mbit/s port {usb.get('port')}" if usb else "")
                + "\n"
            )
        if row.get("clock"):
            out.write(f"  clock: {row['clock']}\n")
        if row.get("calibration"):
            out.write(f"  stored correction: {row['calibration']}\n")
        if row["in_use_by"]:
            out.write(f"  in use by {', '.join(row['in_use_by'])}\n")
        for n in row["notes"]:
            out.write(f"  note: {n}\n")
    for n in notes:
        out.write(f"note: {n}\n")
    return 0


def cmd_fetch(args, out, fetcher: Fetcher = fetch, runner: Runner = run) -> int:
    if args.target in bladerf.TARGETS:
        return bladerf.cmd_fetch(args, out, runner, fetcher)
    target = TARGETS[args.target]
    try:
        img = get_image(target, args.tag, args.sha256, fetcher, member_re=args.member)
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    out.write(
        f"{img.path}\n  from {img.source}\n  checked: {', '.join(img.checks)}\n"
        f"  image SHA-256 {img.sha256}\n"
    )
    return 0


def _backup_path(args, radio: Radio) -> Path | None:
    if args.no_backup:
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if radio.kind == "airspy":
        stamp += "-" + uuid.uuid4().hex[:12]
    return backup_dir(args) / f"{radio.kind}-{radio.serial[-8:] or 'unknown'}-{stamp}.bin"


def backup_dir(args) -> Path:
    return Path(getattr(args, "backup_dir", None) or cache_dir() / "backups")


def set_aside(backup: Path) -> str:
    """Keep a backup that failed out of `backups` and `restore`; what to tell the user."""
    kept = ""
    if backup.exists():
        bad = backup.with_name(backup.name + ".incomplete")
        backup.replace(bad)
        kept = f" What was read is in {bad}: do not restore it."
    return f"Nothing was written to the radio: the backup has to succeed first.{kept}\n"


def write_note(backup: Path, radio: Radio, replaced_by: str, extra: dict | None = None) -> dict:
    """The .json next to a backup: what it is, so restore can check it."""
    data = backup.read_bytes()
    note = {
        "kind": radio.kind,
        "serial": radio.serial,
        "board": radio.board,
        "revision": radio.revision,
        "firmware": radio.firmware,
        "size": len(data),
        "sha256": sha256(data),
        "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "replaced_by": replaced_by,
        **(extra or {}),
    }
    backup.with_suffix(".json").write_text(json.dumps(note, indent=2) + "\n")
    return note


def _write(
    args,
    out,
    runner: Runner,
    ask: Ask | None,
    target: Target,
    radio: Radio,
    img: Image,
    warnings: list[str],
    title: str,
) -> int:
    """Show the plan, get the serial typed, run the vendor's steps."""
    backup = _backup_path(args, radio)
    if target.family == "airspy" and backup is None:
        out.write(
            "error: an Airspy write requires a verified full-sector backup. Omit --no-backup.\n"
        )
        return 1
    cal_before = None
    if target.family == "airspy":
        try:
            firmware_airspy.check_flash_support(radio)
            firmware_airspy.checked_image(img.path, img.sha256)
            firmware_airspy.check_program_clock(radio, runner)
            cal_before, why = airspy_cal.read(radio.serial, runner)
            if cal_before is None:
                raise ValueError(f"cannot verify the Airspy clock correction record ({why})")
        except (OSError, ValueError) as exc:
            out.write(f"error: {exc}. Nothing written.\n")
            return 1
    out.write(
        f"{title}\n"
        f"  radio    {radio.board} serial {radio.serial} {radio.revision}\n"
        f"  now      {radio.firmware or '?'}\n"
        f"  image    {img.source}\n"
        f"           SHA-256 {img.sha256} ({', '.join(img.checks)})\n"
        f"  guide    {target.guide}\n"
    )
    for w in warnings:
        out.write(f"  warning: {w}\n")
    if cal_before is None:
        steps = _hackrf_plan(img.path, radio, backup)
        out.write("  steps:\n" + "".join(f"    {' '.join(s)}\n" for s in steps))
    else:
        out.write(
            f"  stored clock correction: {cal_before.describe()}\n"
            "  Read the entire first sector twice, save firmware and calibration, "
            "write a checked private copy, then verify the sector and unchanged correction.\n"
            "  Restore requires working Airspy USB firmware. A backup cannot guarantee recovery.\n"
        )
    if args.dry_run:
        out.write("Dry run: nothing written.\n")
        return 0
    out.write("Do not unplug the radio while it is being written.\n")
    if not confirm(radio, args.confirm, ask):
        out.write(
            "Not confirmed: nothing written. Type the serial at the prompt, or pass "
            "--confirm <last 4+ characters of the serial>.\n"
        )
        return 3
    if cal_before is not None:
        return firmware_airspy.program(runner, out, radio, img, backup, cal_before)
    if backup:
        backup.parent.mkdir(parents=True, exist_ok=True)
    for step in steps:
        out.write(f"$ {' '.join(step)}\n")
        code, _ = run_step(runner, step, 300.0, out)
        if code != 0:
            out.write(f"error: {step[0]} exit {code}\n")
            if backup and "-r" in step:
                out.write(set_aside(backup))
            if "-w" in step:
                out.write("The radio may not boot. HackRF: `sdrbox firmware recover`.\n")
            return 1
        if backup and "-r" in step:
            if not backup.exists():
                out.write(f"error: {step[0]} left no backup file\n{set_aside(backup)}")
                return 1
            write_note(backup, radio, img.source)
    out.write("Written. Unplug and replug the radio, then run: sdrbox firmware status\n")
    if backup:
        out.write(f"Previous flash content: {backup} (sdrbox firmware restore puts it back)\n")
    return 0


def cmd_flash(
    args,
    out,
    runner: Runner = run,
    fetcher: Fetcher = fetch,
    ask: Ask | None = None,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    if args.target in bladerf.TARGETS:
        return bladerf.cmd_flash(args, out, runner, fetcher, ask, sysfs, proc)
    target = TARGETS[args.target]
    try:
        radios, notes = detect(runner, sysfs, proc)
        radio = pick_radio(radios, target, args.serial, notes)
        board = args.board or radio.board_key
        warnings = guard(target, radio, args.replace_mayhem, board, args.tag, args.portapack)
        if target.family == "airspy":
            firmware_airspy.check_flash_support(radio)
        if target.family == "airspy" and args.member:
            raise FirmwareError("Airspy updates require the official airspy_rom_to_ram.bin member")
        if args.file:
            path = Path(args.file)
            maximum = firmware_airspy.SECTOR if target.family == "airspy" else MAX_DOWNLOAD
            blob = read_regular_bytes(path, maximum).data
            got = sha256(blob)
            if not args.sha256 or got != args.sha256.lower():
                raise FirmwareError(
                    f"{path}: SHA-256 is {got}; a local file needs --sha256 with the value "
                    "from the vendor's release page"
                )
            img = Image(target, path, got, str(path), ["--sha256"])
        else:
            img = get_image(
                target, args.tag, args.sha256, fetcher, member_re=args.member, board=board
            )
        if target.family == "airspy" and img.sha256 != firmware_airspy.STOCK_DIGEST:
            raise FirmwareError(
                "Airspy updates must match the reviewed rc10-6 stock payload. "
                "A matching --sha256 cannot authorize a lab image. Restore requires a "
                "verified full-sector backup from this radio and compatible running firmware"
            )
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    return _write(args, out, runner, ask, target, radio, img, warnings, target.title)


def cmd_load(
    args,
    out,
    runner: Runner = run,
    fetcher: Fetcher = fetch,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    return bladerf.cmd_load(args, out, runner, fetcher, sysfs, proc)


def cmd_install(
    args,
    out,
    runner: Runner = run,
    fetcher: Fetcher = fetch,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    return bladerf.cmd_install(args, out, runner, fetcher, sysfs, proc)


def cmd_erase_autoload(
    args,
    out,
    runner: Runner = run,
    ask: Ask | None = None,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    return bladerf.cmd_erase_autoload(args, out, runner, ask, sysfs, proc)


def cmd_backup_airspy(
    args, out, runner: Runner = run, sysfs: Path = SYSFS_USB, proc: Path = PROC
) -> int:
    """Save the same rollback files as flash without fetching or programming an image."""
    try:
        radios, notes = detect(runner, sysfs, proc)
        radio = pick_radio(radios, TARGETS["airspy"], args.serial, notes)
        firmware_airspy.check_flash_support(radio)
        if radio.users:
            raise FirmwareError("the Airspy is in use. Stop its station first")
        before, why = airspy_cal.read(radio.serial, runner)
        if before is None:
            raise FirmwareError(f"cannot read the stored correction: {why}")
        firmware_airspy.save_backup(runner, out, radio, _backup_path(args, radio), before)
    except (FirmwareError, OSError, ValueError) as exc:
        out.write(f"error: {exc}. No radio write attempted.\n")
        return 1
    return 0


def list_backups(directory: Path) -> list[tuple[Path, dict]]:
    found = []
    for path in sorted(directory.glob("*.bin")):
        note_path = path.with_suffix(".json")
        try:
            note = json.loads(read_regular_bytes(note_path, firmware_airspy.NOTE_LIMIT).data)
            if not isinstance(note, dict):
                note = {}
        except (OSError, ValueError):
            note = {}
        found.append((path, note))
    return found


def cmd_backups(args, out) -> int:
    directory = backup_dir(args)
    found = list_backups(directory)
    if not found:
        out.write(f"No backups in {directory}\n")
        return 0
    for path, note in found:
        what = (
            f"{note.get('kind', '?')} serial {note.get('serial', '?')}, "
            f"firmware {note.get('firmware') or '?'}, taken {note.get('taken', '?')}"
            if note
            else (
                "no valid .json note, Airspy restore unavailable"
                if path.name.startswith("airspy-")
                else f"no .json note{bladerf.describe_image(path)}: restore needs --sha256"
            )
        )
        out.write(f"{path}\n  {what}\n")
    return 0


def cmd_restore(
    args,
    out,
    runner: Runner = run,
    ask: Ask | None = None,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    """Write a backup taken by `flash` back, with the same checks."""
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    path = Path(args.backup)
    try:
        blob = read_regular_bytes(path, MAX_DOWNLOAD).data
        got = sha256(blob)
        metadata = path.with_suffix(".json")
        try:
            metadata.lstat()
        except FileNotFoundError:
            note = {}
        else:
            note = json.loads(read_regular_bytes(metadata, firmware_airspy.NOTE_LIMIT).data)
        if not isinstance(note, dict) or not isinstance(note.get("sha256", ""), str):
            raise FirmwareError("invalid backup note")
        expected = (args.sha256 or note.get("sha256") or "").lower()
        if not expected:
            raise FirmwareError(f"{path}: no .json note next to it; pass --sha256")
        if got != expected:
            raise FirmwareError(f"{path}: SHA-256 {got} differs from the expected {expected}")
        kind = note.get("kind") or args.kind
        if kind not in ("hackrf", "airspy", "bladerf"):
            raise FirmwareError(f"{path}: unknown radio kind; pass --kind hackrf|airspy|bladerf")
        radios, notes = detect(runner, sysfs, proc)
        if kind == "bladerf":
            image = bladerf.read_image(blob)
            note = {"serial": image["serial"], "region": image["region"], **note}
            radio = bladerf.pick(radios, args.serial, notes)
            target = None
        else:
            target = TARGETS["hackrf" if kind == "hackrf" else "airspy"]
            radio = pick_radio(radios, target, args.serial, notes)
            if kind == "airspy":
                firmware_airspy.check_restore(note, radio, blob, got)
        if radio.users:
            raise FirmwareError(f"the radio is in use by {', '.join(radio.users)}; stop it first")
        if note.get("serial") and note["serial"] != radio.serial and not args.any_radio:
            raise FirmwareError(
                f"this backup is from serial {note['serial']}, the radio is {radio.serial}; "
                "pass --any-radio to write it anyway"
            )
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    checks = ["backup note" if not args.sha256 else "--sha256"]
    source = f"backup {path}" + (f" (was {note['firmware']})" if note.get("firmware") else "")
    if target is None:
        region = note.get("region") or "?"
        return bladerf._flash(
            args,
            out,
            runner,
            ask,
            radio,
            f"Restore the bladeRF {region} flash region",
            bladerf.restore_steps(radio, path),
            {},
            f"{source} SHA-256 {got} ({checks[0]})",
            ["flash_restore writes the region named inside the backup file"],
        )
    img = Image(target, path, got, source, checks)
    warnings = []
    if kind == "hackrf" and STOCK_HACKRF.match(note.get("firmware", "")) and radio.mayhem:
        warnings.append("This backup holds stock firmware: the PortaPack UI goes away.")
    return _write(args, out, runner, ask, target, radio, img, warnings, "Restore a flash backup")


def _latest_measurement(log: Path, device: str, radio: Radio) -> dict | None:
    from . import calibration, clockproof, clockref

    def unique_fields(pairs):
        row = dict(pairs)
        if len(row) != len(pairs):
            raise FirmwareError("duplicate calibration fields, measure again")
        return row

    # Unlike a history display, never silently skip a damaged or ambiguous
    # latest row and then write an older correction.
    try:
        data = read_regular_bytes(log, calibration.MAX_LOG_BYTES).data
    except (OSError, ValueError) as exc:
        if isinstance(exc, FileNotFoundError) or isinstance(exc.__cause__, FileNotFoundError):
            return None
        raise
    entry = None
    now = time.time()
    for line in io.BytesIO(data):
        if len(line) > calibration.MAX_LOG_ROW_BYTES:
            raise FirmwareError("oversized calibration log entry")
        if not line.strip():
            continue
        try:
            row = json.loads(line, object_pairs_hook=unique_fields)
        except (ValueError, RecursionError) as exc:
            raise FirmwareError(
                "invalid calibration log, check the file and measure again"
            ) from exc
        if not isinstance(row, dict):
            raise FirmwareError("invalid calibration log entry")
        if row.get("device") != device or row.get("kind") not in ("ppm", clockproof.MISS):
            continue
        when = row.get("time")
        # Calibration timestamps are rounded to the nearest tenth of a second.
        if type(when) not in (int, float) or not 0 < when <= now + 0.05:
            raise FirmwareError("invalid calibration timestamp, measure again")
        if entry and when <= entry["time"]:
            raise FirmwareError("ambiguous calibration order, measure again in a new log")
        entry = row
    if entry is None:
        return None
    if (
        entry["kind"] != "ppm"
        or entry.get("simulated") is not False
        or entry.get("driver") != "airspy"
        or entry.get("method") not in ("dab", "carrier")
        or entry.get("expected_clock") != "internal"
        or entry.get("airspy_id") != calibration.airspy_id(radio.serial)
    ):
        raise FirmwareError(
            "need a new DAB or carrier measurement of this Airspy with clock: internal. "
            "Check the serial and run sdrbox clock before measuring"
        )
    if now - entry["time"] > clockproof.MAX_AGE:
        raise FirmwareError("the calibration is over a day old, measure again")
    if radio.board == "Airspy Mini":
        if "clock_state" in entry or "clock_checked" in entry:
            raise FirmwareError(
                "an Airspy Mini has no reference input. Check the receiver identity"
            )
    else:
        checked = entry.get("clock_checked")
        if (
            entry.get("clock_state") not in ("crystal", "present")
            or type(checked) not in (float, int)
            or not 0 < checked <= entry["time"]
            or entry["time"] - checked > clockref.AUTO_MAX_AGE
        ):
            raise FirmwareError(
                "no recent observation of this Airspy on its crystal before measurement. "
                "Use sdrbox clock or Probe, then measure again within 10 minutes"
            )
    ppm = entry.get("ppm")
    limit = airspy_cal.MAX_PPB / 1000
    if type(ppm) not in (int, float) or not -limit <= ppm <= limit:
        raise FirmwareError("invalid calibration value, measure again")
    return entry


def cmd_calibrate(
    args,
    out,
    runner: Runner = run,
    ask: Ask | None = None,
    writer: Callable[[str, bytes | None], airspy_cal.Calibration] | None = None,
    sysfs: Path = SYSFS_USB,
    proc: Path = PROC,
) -> int:
    """Show or store the Airspy's own clock correction (flash offset 0x20000)."""
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    writer = writer or airspy_cal.write
    try:
        radios, notes = detect(runner, sysfs, proc)
        radio = pick_radio(radios, TARGETS["airspy"], args.serial, notes)
        firmware_airspy.check_flash_support(radio)
        if radio.users:
            raise FirmwareError(f"the Airspy is in use by {', '.join(radio.users)}; stop it first")
        current, why = airspy_cal.read(radio.serial, runner)
        if current is None:
            raise FirmwareError(f"cannot read the stored correction: {why}")
    except (FirmwareError, OSError, ValueError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    clock = (
        airspy_cal.clock_state(radio.serial, runner)
        if radio.board != "Airspy Mini"
        else airspy_cal.ClockState(
            "crystal", None, "on its own crystal (the Mini has no clock input)"
        )
    )
    out.write(
        f"{radio.board} serial {radio.serial}\n"
        f"  stored correction: {current.describe()}\n"
        + (f"  clock: {clock.describe()}\n" if clock.detail else "")
    )
    if args.ppm is None and args.ppb is None and not args.from_log and not args.clear:
        if current.valid:
            out.write(
                "  Every program that opens this Airspy gets this correction; keep `ppm:` "
                "out of the stations file for it.\n"
            )
        return 0

    def check_source(source: str, observed: float) -> None:
        from . import clockref

        if source != "crystal":
            raise FirmwareError(
                "cannot verify the Airspy is on its crystal now. Check the clock and airspy_si5351c"
            )
        if radio.usb:
            usb = _match_usb(radio, usb_devices(sysfs))
            key = "airspy:" + clockref.norm_serial(radio.serial)
            if (
                not usb
                or any(usb[k] != radio.usb[k] for k in ("busnum", "devnum"))
                or observed < clockref.plugged_in([usb], time.time()).get(key, 0)
            ):
                raise FirmwareError("Airspy replugged or unavailable. Probe and measure again")

    # The new value.
    try:
        if args.clear:
            new_ppb = None
            how = "erase the stored correction"
        elif args.from_log:
            entry = _latest_measurement(Path(args.log), args.from_log, radio)
            if entry is None:
                raise FirmwareError(
                    f"no ppm measurement of {args.from_log!r} in {args.log}. Check the internal "
                    f"clock with sdrbox clock, then run "
                    f"`sdrbox calibrate ppm {args.from_log} --carrier <freq>`"
                )
            when = float(entry.get("time", 0))
            # Stored records have only whole-second timestamps. A reading
            # from that same second could already have been applied.
            observed = entry.get("clock_checked", when)
            if current.valid and observed < current.timestamp + 1:
                raise FirmwareError(
                    f"the observation for {args.from_log} may be older than the stored correction. "
                    "Probe and measure again, then retry"
                )
            check_source(clock.source, observed)
            measured = airspy_cal.ppm_to_ppb(float(entry["ppm"]))
            base = current.ppb if current.valid else 0
            new_ppb = base + measured
            how = (
                f"stored {base:+d} ppb + measured {measured:+d} ppb "
                f"({args.from_log}, {time.ctime(when)})"
            )
        else:
            new_ppb = args.ppb if args.ppb is not None else airspy_cal.ppm_to_ppb(args.ppm)
            how = "the crystal's whole error, as given"
        record = None if new_ppb is None else airspy_cal.pack(new_ppb)
    except (FirmwareError, ValueError, KeyError, OSError) as exc:
        out.write(f"error: {exc}\n")
        return 1

    target = "none" if new_ppb is None else f"{new_ppb / 1000:+.3f} ppm ({new_ppb:+d} ppb)"
    out.write(f"  new correction:    {target}\n    ({how})\n")
    if clock.source == "external":
        out.write(
            "  note: on the external reference the firmware ignores the stored correction; "
            "it applies when the Airspy runs on its crystal.\n"
        )
    out.write(
        f"  steps: erase flash sector {airspy_cal.CALIB_SECTOR} (0x{airspy_cal.CALIB_OFFSET:x}, "
        "the correction only; the firmware is in sectors 0-1), write 12 bytes, read back\n"
    )
    if args.dry_run:
        out.write("Dry run: nothing written.\n")
        return 0
    if not confirm(radio, args.confirm, ask):
        out.write(
            "Not confirmed: nothing written. Type the serial at the prompt, or pass "
            "--confirm <last 4+ characters of the serial>.\n"
        )
        return 3
    # Keep the old value, so it can be written back.
    folder = backup_dir(args)
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:12]
    saved = folder / f"airspy-{radio.serial[-8:]}-correction-{stamp}.json"
    note = {
        "kind": "airspy-correction",
        "serial": radio.serial,
        "valid": current.valid,
        "ppb": current.ppb if current.valid else None,
        "written": current.timestamp if current.valid else None,
        "raw": current.raw.hex(),
        "taken": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    try:
        if args.from_log:
            # Confirmation can take time. Fail closed if this is no longer
            # the same correction or the R2 is no longer on its own crystal.
            if _latest_measurement(Path(args.log), args.from_log, radio) != entry:
                raise FirmwareError("latest measurement changed during confirmation")
            latest, _ = airspy_cal.read(radio.serial, runner)
            if latest != current:
                raise FirmwareError("stored correction changed or could not be verified")
            if radio.board != "Airspy Mini":
                clock = airspy_cal.clock_state(radio.serial, runner)
            check_source(clock.source, observed)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        firmware_airspy._persist(saved, (json.dumps(note, indent=2) + "\n").encode())
        if os.name == "posix":
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except (FirmwareError, OSError, ValueError) as exc:
        out.write(f"error: {exc}\nNothing written to the Airspy.\n")
        return 1
    try:
        got = writer(radio.serial, record)
    except (airspy_cal.AirspyError, OSError, ValueError) as exc:
        out.write(f"error: {exc}\nThe previous value is saved in {saved}.\n")
        return 1
    undo = f"--ppb {current.ppb}" if current.valid else "--clear"
    out.write(
        f"Written: {got.describe()}. Unplug and replug the Airspy so the firmware reads it.\n"
        f"Previous value saved in {saved} (undo: sdrbox firmware calibrate airspy "
        f"--serial {radio.serial} {undo}).\n"
    )
    if new_ppb is not None:
        out.write(
            "Remove any `ppm:` for this Airspy from the stations file, or it is corrected twice.\n"
        )
    return 0


def cmd_list(args, out, fetcher: Fetcher = fetch) -> int:
    names = [args.target] if args.target else [*TARGETS, *bladerf.TARGETS]
    blade = [n for n in names if n in bladerf.TARGETS]
    names = [n for n in names if n in TARGETS]
    for name in names:
        t = TARGETS[name]
        boards = ", ".join(t.images)
        out.write(f"{name}: {t.title}\n  {t.repo} ({t.channel}; boards: {boards})\n")
        if t.legacy:
            out.write(f"  note: {t.legacy}\n")
        if args.offline:
            continue
        try:
            found = releases(t, args.limit, fetcher)
        except Exception as exc:  # network, rate limit, archived repo without releases
            out.write(f"  releases unknown: {exc}\n")
            continue
        if not found:
            out.write("  no releases\n")
        for i, r in enumerate(found):
            if isinstance(r, str):
                out.write(f"  - {r}\n")
                continue
            pin = r.pin
            check = (
                "GitHub digest"
                if r.digest
                else "sdrbox pin"
                if pin and pin[1]
                else "no checksum: needs --sha256"
            )
            latest = "  <- default" if i == 0 else ""
            if t.family == "airspy":
                latest = (
                    "  reviewed payload" if r.tag == firmware_airspy.STOCK_TAG else "  unreviewed"
                )
            out.write(f"  {r.tag:<24} {r.published[:10]:<10}  {r.asset}  [{check}]{latest}\n")
    bladerf.cmd_list(blade, out)
    return 0


RECOVER_TEXT = """HackRF DFU recovery (Great Scott Gadgets guide:
https://hackrf.readthedocs.io/en/latest/updating_firmware.html):

The ROM USB ID is shared with other LPC devices including Airspy.
Only continue if the one DFU device is your HackRF.

1. Unplug the HackRF. Hold the DFU button, plug it in (or press and release
   RESET), then release DFU. The 3V3 LED lights; `lsusb` shows 1fc9:000c.
   On a PortaPack the DFU button is under the case or is the centre button,
   depending on the model; see Mayhem's troubleshooting page.
2. Load the stock firmware into RAM:
       sdrbox firmware recover --run
   (runs dfu-util --device 1fc9:000c --alt 0 --download hackrf_one_usb.dfu
   from the verified release archive). Use .dfu files only for this step.
3. While it runs from RAM, write the firmware you want to keep to flash:
       sdrbox firmware flash mayhem     (PortaPack owners)
       sdrbox firmware flash hackrf --replace-mayhem   (bare HackRF)
"""


def cmd_recover(
    args, out, runner: Runner = run, fetcher: Fetcher = fetch, ask: Ask | None = None
) -> int:
    if getattr(args, "radio", "hackrf") == "bladerf":
        if ask is None and sys.stdin.isatty():
            ask = _tty_ask
        return bladerf.cmd_recover(args, out, runner, fetcher, ask)
    if not args.run:
        out.write(RECOVER_TEXT)
        return 0
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    radios, _ = detect(runner)
    if sum(r.kind == "hackrf-dfu" for r in radios) != 1:
        out.write("error: expected one DFU device (1fc9:000c) on USB.\n" + RECOVER_TEXT)
        return 1
    target = TARGETS["hackrf"]
    try:
        img = get_image(target, args.tag, args.sha256, fetcher, board=args.board or "one", dfu=True)
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    step = ["dfu-util", "--device", "1fc9:000c", "--alt", "0", "--download", str(img.path)]
    out.write(
        f"image {img.source} SHA-256 {img.sha256} ({', '.join(img.checks)})\n$ {' '.join(step)}\n"
    )
    out.write("The DFU ID is shared. Stop unless this is a HackRF. Never use this for Airspy.\n")
    answer = args.confirm or (ask("Type DFU to load it into the HackRF's RAM: ") if ask else "")
    if answer.strip().upper() != "DFU":
        out.write("Not confirmed: nothing loaded.\n")
        return 3
    code, text = runner(step, 120.0)
    out.write((text + "\n") if text else "")
    if code != 0:
        out.write(f"error: dfu-util exit {code}\n")
        return 1
    out.write("Loaded into RAM. Now write flash: sdrbox firmware flash mayhem (or hackrf)\n")
    return 0


def add_commands(sub) -> None:
    fw = sub.add_parser(
        "firmware",
        help="check, switch and update HackRF (stock, Mayhem, ...), Airspy and bladeRF "
        "firmware and FPGA images",
        description=__doc__.split("\n\n")[0],
    )
    fsub = fw.add_subparsers(dest="firmware_command", required=True)

    st = fsub.add_parser("status", help="installed firmware and the vendors' latest releases")
    st.add_argument("--offline", action="store_true", help="do not look up the latest releases")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    ls = fsub.add_parser("list", help="the firmware catalogue and each one's releases")
    ls.add_argument("target", nargs="?", choices=sorted([*TARGETS, *bladerf.TARGETS]))
    ls.add_argument("--limit", type=int, default=8, help="releases per firmware (default 8)")
    ls.add_argument("--offline", action="store_true", help="only the catalogue")
    ls.set_defaults(func=cmd_list)

    def common(p, targets):
        p.add_argument("target", choices=targets)
        p.add_argument(
            "--tag",
            help="release tag from `sdrbox firmware list` (default: newest, Airspy requires the reviewed payload)",
        )
        p.add_argument("--sha256", help="expected SHA-256 of the release asset (or of --file)")
        p.add_argument(
            "--board",
            choices=BOARDS,
            help="image for this board (default: from hackrf_info; one = HackRF One, "
            "any PortaPack)",
        )
        p.add_argument("--member", help=argparse.SUPPRESS)
        blade_opts(p)

    def blade_opts(p):
        p.add_argument(
            "--size",
            choices=bladerf.SIZES,
            help="bladeRF FPGA size (default: from bladeRF-cli; x40/x115 = bladeRF 1)",
        )
        p.add_argument(
            "--ignore-bundle",
            action="store_true",
            help="bladeRF: allow an image newer than the installed libbladeRF's Nuand release, "
            "or too new for the board's FX3 firmware",
        )

    def writing(p):
        p.add_argument(
            "--serial", help="which radio, when several are connected (suffix is enough)"
        )
        p.add_argument(
            "--confirm",
            metavar="SERIAL",
            help="last 4+ characters of the serial, instead of the prompt",
        )
        p.add_argument("--dry-run", action="store_true", help="show the steps, write nothing")
        p.add_argument(
            "--no-backup", action="store_true", help="skip the backup (unavailable for Airspy)"
        )
        p.add_argument("--backup-dir", help="where flash backups go")

    every = sorted([*TARGETS, *bladerf.TARGETS])
    fe = fsub.add_parser("fetch", help="download and verify the official image, write nothing")
    common(fe, every)
    fe.add_argument("--dest", help="bladeRF: put the image in this folder (default: the cache)")
    fe.set_defaults(func=cmd_fetch)

    fl = fsub.add_parser("flash", help="write the official image after you confirm")
    common(fl, every)
    fl.add_argument("--file", help="flash this local image instead (needs --sha256)")
    fl.add_argument(
        "--portapack",
        choices=PORTAPACKS,
        help="your PortaPack model (USB cannot tell); checked against the firmware",
    )
    writing(fl)
    fl.add_argument(
        "--replace-mayhem",
        action="store_true",
        help="allow stock HackRF firmware over Mayhem (removes the PortaPack UI)",
    )
    fl.set_defaults(func=cmd_flash)

    ld = fsub.add_parser(
        "load", help="bladeRF: load an FPGA image into RAM now (gone at power-off; no flash write)"
    )
    ld.add_argument("target", choices=[n for n, t in bladerf.TARGETS.items() if t.can_load])
    ld.add_argument("--tag", help="version from `sdrbox firmware list` (default: newest that fits)")
    ld.add_argument("--sha256", help="expected SHA-256 of the image (or of --file)")
    ld.add_argument("--file", help="load this local .rbf instead (needs --sha256)")
    ld.add_argument("--serial", help="which bladeRF, when several are connected")
    ld.add_argument("--dry-run", action="store_true", help="show the step, load nothing")
    blade_opts(ld)
    ld.set_defaults(func=cmd_load)

    ins = fsub.add_parser(
        "install",
        help="bladeRF: make a verified hosted FPGA image the one libbladeRF loads from this "
        "PC (no radio write; needs sudo)",
    )
    ins.add_argument("target", choices=["bladerf-hosted"])
    ins.add_argument(
        "--tag", help="version from `sdrbox firmware list` (default: newest that fits)"
    )
    ins.add_argument("--sha256", help="expected SHA-256 of the image (or of --file)")
    ins.add_argument("--file", help="install this local .rbf instead (needs --sha256)")
    ins.add_argument("--serial", help="which bladeRF gives the size, when several are connected")
    ins.add_argument(
        "--remove",
        action="store_true",
        help="remove the image installed here, so libbladeRF goes back to the distribution's",
    )
    ins.add_argument(
        "--if-needed",
        action="store_true",
        help="install only when this PC has no hosted image for --size, or one that stops "
        "receiving on a bladeRF 1 (the installers and images use it)",
    )
    ins.add_argument("--dry-run", action="store_true", help="preview installation or removal")
    blade_opts(ins)
    ins.set_defaults(func=cmd_install)

    ea = fsub.add_parser(
        "erase-autoload", help="bladeRF: erase the FPGA image stored in flash (bladeRF-cli -L X)"
    )
    writing(ea)
    ea.set_defaults(func=cmd_erase_autoload)

    from .calibration import DEFAULT_LOG

    ca = fsub.add_parser(
        "calibrate",
        help="Airspy: show or store the clock correction kept in the radio's own flash",
    )
    ca.add_argument("target", choices=["airspy"])
    val = ca.add_mutually_exclusive_group()
    val.add_argument("--ppm", type=float, help="the crystal's error in ppm (rtl_sdr sign)")
    val.add_argument("--ppb", type=int, help="the same in ppb (parts per billion)")
    val.add_argument(
        "--from-log",
        metavar="DEVICE",
        help="add the latest `sdrbox calibrate ppm DEVICE` result to what is stored",
    )
    val.add_argument("--clear", action="store_true", help="erase the stored correction")
    ca.add_argument("--log", default=str(DEFAULT_LOG), help="calibration log (for --from-log)")
    ca.add_argument("--serial", help="which Airspy, when several are connected (suffix is enough)")
    ca.add_argument(
        "--confirm",
        metavar="SERIAL",
        help="last 4+ characters of the serial, instead of the prompt",
    )
    ca.add_argument("--dry-run", action="store_true", help="show the change, write nothing")
    ca.add_argument("--backup-dir", help="where the previous value is saved")
    ca.set_defaults(func=cmd_calibrate)

    capture = fsub.add_parser(
        "backup", help="save the Airspy One sector and correction without writing to the radio"
    )
    capture.add_argument("target", choices=["airspy"])
    capture.add_argument("--serial", help="which connected Airspy")
    capture.add_argument("--backup-dir", help="where to save the sector and JSON note")
    capture.set_defaults(func=cmd_backup_airspy, no_backup=False)

    bk = fsub.add_parser("backups", help="list saved flash backups")
    bk.add_argument("--backup-dir", help="where flash backups go")
    bk.set_defaults(func=cmd_backups)

    rs = fsub.add_parser("restore", help="write a flash backup back, after you confirm")
    rs.add_argument("backup", help="a .bin from `sdrbox firmware backups`")
    rs.add_argument("--sha256", help="expected SHA-256, for a backup without its .json note")
    rs.add_argument(
        "--kind", choices=["hackrf", "airspy", "bladerf"], help="radio, without a .json note"
    )
    rs.add_argument(
        "--any-radio",
        action="store_true",
        help="allow a backup taken from another serial (unavailable for Airspy)",
    )
    writing(rs)
    rs.set_defaults(func=cmd_restore)

    rc = fsub.add_parser(
        "recover",
        help="HackRF DFU or bladeRF FX3 bootloader recovery steps (--run loads firmware into RAM)",
    )
    rc.add_argument("radio", nargs="?", choices=["hackrf", "bladerf"], default="hackrf")
    rc.add_argument("--run", action="store_true", help="load the verified firmware into RAM")
    rc.add_argument("--tag", help="stock release tag (default: latest)")
    rc.add_argument("--sha256", help="expected SHA-256 of the release asset")
    rc.add_argument(
        "--confirm", metavar="WORD", help="DFU (HackRF) or BOOT (bladeRF), instead of the prompt"
    )
    rc.add_argument("--board", choices=["one", "pro"], default="one", help="HackRF model")
    rc.set_defaults(func=cmd_recover)


# At the end: firmware_bladerf imports this module's helpers.
from . import firmware_bladerf as bladerf  # noqa: E402

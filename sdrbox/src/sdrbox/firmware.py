"""`sdrbox firmware`: check and update HackRF and Airspy firmware the vendors' way.

Each target follows its maker's own support page, with the maker's own tool:

    hackrf   Great Scott Gadgets stock firmware, `hackrf_spiflash -w
             hackrf_one_usb.bin` from the release archive's firmware-bin/
             (https://hackrf.readthedocs.io/en/latest/updating_firmware.html)
    mayhem   PortaPack Mayhem, `hackrf_spiflash -w` with the Mayhem .bin while
             the PortaPack is in HackRF mode
             (https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware)
    airspy   Airspy R2 / Mini, `airspy_spiflash -w airspy_rom_to_ram.bin` from
             the airspyone_firmware release zip (the zip's airspy_spiflash.bat
             runs the same tool on Windows)

The Airspy HF+ family is only reported: Airspy ships its flasher for Windows,
from airspy.com, and asks owners to update through support.

Nothing is written unless the person asks for it on the command line and then
confirms, at the prompt, by typing the serial number of the radio (or passes it
as --confirm SERIAL in a script). Before writing:

- the release file is downloaded from the vendor's GitHub release and its
  SHA-256 is checked against the digest GitHub publishes for the asset and
  against the pin in PINS below (both, when both exist; either is enough);
  a file with neither is refused unless --sha256 gives the expected value;
- the HackRF flash is read back into a backup file (hackrf_spiflash -r), and
  the Airspy flash for the same length as the new image;
- stock HackRF firmware is never written over Mayhem unless --replace-mayhem
  is given: it removes the PortaPack screen and its apps.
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
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

Runner = Callable[[Sequence[str], float], tuple[int, str]]
Fetcher = Callable[[str], bytes]
Ask = Callable[[str], str]

API = "https://api.github.com/repos/{repo}/releases"
MAX_DOWNLOAD = 64 * 1024 * 1024  # Mayhem's firmware zip is 8 MB, HackRF's tarball 26 MB


@dataclass(frozen=True)
class Target:
    name: str
    title: str
    repo: str
    # Release asset (regex on the asset name) holding the image to flash.
    asset: str
    # Regex on the member path inside the archive: the image to flash.
    member: str
    # Member paths matching this are never chosen (other boards' images).
    exclude: str | None
    tool: str
    guide: str
    # Regex on the member path of the DFU recovery image, if the archive has one.
    dfu_member: str | None = None


TARGETS: dict[str, Target] = {
    "hackrf": Target(
        name="hackrf",
        title="HackRF One, stock firmware (Great Scott Gadgets)",
        repo="greatscottgadgets/hackrf",
        asset=r"^hackrf-[\d.]+\.tar\.xz$",
        member=r"(^|/)firmware-bin/hackrf_one_usb\.bin$",
        exclude=None,
        tool="hackrf_spiflash",
        guide="https://hackrf.readthedocs.io/en/latest/updating_firmware.html",
        dfu_member=r"(^|/)firmware-bin/hackrf_one_usb\.dfu$",
    ),
    "mayhem": Target(
        name="mayhem",
        title="HackRF One + PortaPack, Mayhem firmware",
        repo="portapack-mayhem/mayhem-firmware",
        asset=r"^FIRMWARE_mayhem_v[\d.]+\.zip$",
        # FIRMWARE_mayhem_*.zip holds firmware/firmware_hackrf.bin (Mayhem for
        # HackRF One + PortaPack), next to the
        # HackRF Pro and PortaRF builds and the plain HackRF hackrf_usb.bin.
        member=r"(^|/)firmware_hackrf\.bin$",
        exclude=r"hpro|praline|portarf",
        tool="hackrf_spiflash",
        guide="https://github.com/portapack-mayhem/mayhem-firmware/wiki/Update-firmware",
    ),
    "airspy": Target(
        name="airspy",
        title="Airspy R2 / Mini",
        repo="airspy/airspyone_firmware",
        asset=r"^airspy_fw_v[\w.\-]+\.zip$",
        member=r"(^|/)airspy_rom_to_ram\.bin$",
        exclude=None,
        tool="airspy_spiflash",
        guide="https://github.com/airspy/airspyone_firmware/releases",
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
    ("airspy/airspyone_firmware", "v1.0.0-rc10-6", "airspy_fw_v1.0.0-rc10-6-g4008185.zip"): (
        513217,
        # No GitHub digest (2020 upload): measured by the firmware-pins run.
        "72c4b9a0d7281a9f721f216341644e7de6051ec8e934bdf3d6f39800d60109b3",
    ),
}

AIRSPY_HF_NOTE = (
    "Airspy HF+ / Discovery / Dual: report only. Airspy publishes its flasher for "
    "Windows at https://airspy.com/downloads/ (changelog: "
    "https://airspy.com/downloads/hfplus_changelog.txt) and recommends updating "
    "through support; sdrbox does not flash it."
)

HACKRF_DFU = ("1fc9", "000c")


class FirmwareError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers


def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """(exit code, stdout+stderr); 127 when the tool is not installed."""
    if shutil.which(argv[0]) is None:
        return 127, f"({argv[0]} is not installed)"
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return 124, f"({argv[0]} timed out after {timeout:.0f} s)"
    return p.returncode, (p.stdout + p.stderr).strip()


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

    @property
    def target(self) -> str | None:
        if self.kind == "hackrf":
            return "hackrf" if self.mayhem is False else "mayhem"
        return "airspy" if self.kind == "airspy" else None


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
    for b in _blocks(text, "Found HackRF"):
        fw = _field(b, "Firmware Version")
        fw = re.sub(r"\s*\(API.*\)$", "", fw)
        r = Radio(
            kind="hackrf",
            serial=_field(b, "Serial number"),
            firmware=fw,
            board=re.sub(r"^\d+\s*", "", _field(b, "Board ID Number")).strip("() "),
            revision=_field(b, "Hardware Revision"),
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


def parse_airspy_info(text: str) -> list[Radio]:
    """Radios from `airspy_info` (Airspy R0/R2/Mini)."""
    radios = []
    for b in _blocks(text, "Found AirSpy board"):
        fw = _field(b, "Firmware Version")
        m = re.search(r"(v\d[\w.\-]*)", fw)
        board = "Airspy Mini" if "MINI" in fw.upper() else "Airspy R0/R2"
        radios.append(
            Radio(
                kind="airspy",
                serial=_field(b, "Serial Number").split()[0] if _field(b, "Serial Number") else "",
                firmware=m.group(1) if m else fw,
                board=board,
            )
        )
    return radios


def parse_airspyhf_info(text: str) -> list[Radio]:
    radios = []
    for b in re.split(r"(?m)^(?=\s*Serial Number)", text):
        serial = _field(b, "Serial Number")
        if not serial:
            continue
        radios.append(
            Radio(
                kind="airspyhf",
                serial=serial.split()[0],
                firmware=_field(b, "Firmware Version"),
                board="Airspy HF+ family",
                notes=[AIRSPY_HF_NOTE],
            )
        )
    return radios


def parse_lsusb(text: str) -> list[Radio]:
    out = []
    for line in text.splitlines():
        m = re.search(r"ID ([0-9a-f]{4}):([0-9a-f]{4})", line, re.I)
        if m and (m.group(1).lower(), m.group(2).lower()) == HACKRF_DFU:
            out.append(
                Radio(
                    kind="hackrf-dfu",
                    board="HackRF in DFU recovery mode (1fc9:000c)",
                    notes=["run: sdrbox firmware recover"],
                )
            )
    return out


def detect(runner: Runner = run) -> tuple[list[Radio], list[str]]:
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
        radios.extend(parser(text))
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

    @property
    def pin(self) -> tuple[int, str] | None:
        return PINS.get((self.target.repo, self.tag, self.asset))


def _stable(rel: dict) -> bool:
    return (
        not rel.get("draft")
        and not rel.get("prerelease")
        and "nightly" not in (rel.get("tag_name") or "")
    )


def release(target: Target, tag: str | None = None, fetcher: Fetcher = fetch) -> Release:
    """The latest stable release (or `tag`) and its firmware asset."""
    base = API.format(repo=target.repo)
    if tag:
        rel = json.loads(fetcher(f"{base}/tags/{tag}"))
    else:
        # GitHub's "latest" is the newest release not marked draft or
        # prerelease. Mayhem publishes a nightly every day, so a plain list
        # can hold no stable release at all.
        rel = json.loads(fetcher(f"{base}/latest"))
        if not _stable(rel):
            raise FirmwareError(
                f"{target.repo}: latest release {rel.get('tag_name')} is not stable"
            )
    for a in rel.get("assets", []):
        if re.match(target.asset, a.get("name", "")):
            url = a.get("browser_download_url", "")
            if not url.startswith("https://github.com/"):
                raise FirmwareError(f"unexpected download host in {url!r}")
            digest = (a.get("digest") or "").removeprefix("sha256:")
            return Release(target, rel["tag_name"], a["name"], url, int(a.get("size", 0)), digest)
    raise FirmwareError(f"{target.repo} {rel.get('tag_name')}: no asset matching {target.asset}")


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


def _pick(names: list[str], name: str, pattern: str, exclude: str | None) -> str:
    hits = [
        m
        for m in names
        if re.search(pattern, m, re.I)
        and not (exclude and re.search(exclude, PurePosixPath(m).name, re.I))
    ]
    if len(hits) != 1:
        listing = ", ".join(sorted(names)) or "(empty)"
        raise FirmwareError(
            f"{name}: expected one image matching {pattern}, found {len(hits)} "
            f"({', '.join(hits) or 'none'}). Contents: {listing}. Use --file to pick one."
        )
    return hits[0]


def extract(
    archive: bytes, name: str, pattern: str, exclude: str | None = None
) -> tuple[str, bytes]:
    """(member path, content) of the one member matching `pattern`. Nothing is
    written to disk here, so paths inside the archive cannot escape anywhere."""
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(archive)) as zf:
            names = [i.filename for i in zf.infolist() if not i.is_dir()]
            hit = _pick(names, name, pattern, exclude)
            return hit, zf.read(hit)
    if name.endswith((".tar.xz", ".tar.gz", ".tar")):
        with tarfile.open(fileobj=io.BytesIO(archive)) as tf:
            files = {i.name: i for i in tf.getmembers() if i.isfile()}
            hit = _pick(list(files), name, pattern, exclude)
            fh = tf.extractfile(files[hit])
            if fh is None:
                raise FirmwareError(f"{name}: cannot read {hit}")
            return hit, fh.read()
    raise FirmwareError(f"{name}: unknown archive type")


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
) -> Image:
    """Download, verify and unpack the official image into the cache."""
    rel = release(target, tag, fetcher)
    data = fetcher(rel.url)
    checks = verify(rel, data, expected)
    member, blob = extract(data, rel.asset, member_re or target.member, target.exclude)
    dest = (dest or cache_dir()) / target.name / rel.tag
    dest.mkdir(parents=True, exist_ok=True)
    (dest / rel.asset).write_bytes(data)
    out = dest / PurePosixPath(member).name
    out.write_bytes(blob)
    return Image(target, out, sha256(blob), f"{target.repo} {rel.tag} {rel.asset}!{member}", checks)


# ---------------------------------------------------------------- flashing


def plan(target: Target, image: Path, radio: Radio, backup: Path | None) -> list[list[str]]:
    """The commands the vendor's guide gives, for one radio."""
    steps: list[list[str]] = []
    if target.tool == "hackrf_spiflash":
        dev = ["-d", radio.serial] if radio.serial else []
        if backup:
            steps.append(["hackrf_spiflash", *dev, "-r", str(backup)])
        steps.append(["hackrf_spiflash", *dev, "-w", str(image)])
        steps.append(["hackrf_spiflash", *dev, "-R"])
    else:
        dev = ["-s", radio.serial] if radio.serial else []
        if backup:
            size = image.stat().st_size if image.exists() else 0
            steps.append(["airspy_spiflash", *dev, "-r", str(backup), "-l", str(size)])
        steps.append(["airspy_spiflash", *dev, "-w", str(image)])
    return steps


def pick_radio(radios: list[Radio], target: Target, serial: str | None) -> Radio:
    kind = "airspy" if target.name == "airspy" else "hackrf"
    found = [r for r in radios if r.kind == kind]
    if serial:
        found = [r for r in found if r.serial.lower().endswith(serial.lower())]
    if not found:
        hint = (
            " in DFU mode: run `sdrbox firmware recover`"
            if any(r.kind == "hackrf-dfu" for r in radios)
            else ""
        )
        raise FirmwareError(f"no {kind} found{' with serial ' + serial if serial else ''}{hint}")
    if len(found) > 1:
        raise FirmwareError(
            f"{len(found)} {kind} radios found; choose one with --serial "
            f"({', '.join(r.serial for r in found)})"
        )
    return found[0]


def guard(target: Target, radio: Radio, replace_mayhem: bool) -> list[str]:
    """Refusals and warnings for this image on this radio."""
    warnings = []
    if target.name == "hackrf" and radio.mayhem is not False and not replace_mayhem:
        what = "runs Mayhem" if radio.mayhem else "may run Mayhem (version not recognised)"
        raise FirmwareError(
            f"this HackRF {what} ({radio.firmware}). Stock firmware would remove the PortaPack "
            "screen and apps. Update Mayhem instead (`sdrbox firmware flash mayhem`), or pass "
            "--replace-mayhem if you really want stock firmware."
        )
    if target.name == "mayhem":
        warnings.append(
            "Put the PortaPack in HackRF mode first (HackRF icon on its main menu); the PC "
            "then sees a normal HackRF."
        )
        warnings.append(
            "Update the SD card to the same release afterwards (COPY_TO_SDCARD zip from the "
            "release page): external apps only run with matching firmware."
        )
    if target.tool == "hackrf_spiflash" and radio.revision.lower() in {"r9", "r10"}:
        warnings.append(
            f"Hardware {radio.revision}: needs hackrf tools of 2023.01.1 or newer; Mayhem's "
            "guide reports broken older distribution packages for r9."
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


# ---------------------------------------------------------------- commands


def cmd_status(args, out, runner: Runner = run, fetcher: Fetcher = fetch) -> int:
    radios, notes = detect(runner)
    latest: dict[str, str] = {}
    if not args.offline:
        for name in {r.target for r in radios if r.target}:
            try:
                latest[name] = release(TARGETS[name], fetcher=fetcher).tag
            except Exception as exc:  # network, rate limit: the report still helps
                notes.append(f"latest {name} release unknown: {exc}")
    rows = []
    for r in radios:
        new = latest.get(r.target or "", "")
        if r.kind == "hackrf-dfu":
            action = "recover (sdrbox firmware recover)"
        elif r.target is None:
            action = "report only"
        elif not new:
            action = "?" if not args.offline else ""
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
                "notes": r.notes,
            }
        )
    if args.json:
        out.write(json.dumps({"radios": rows, "notes": notes}, indent=2) + "\n")
        return 0
    if not rows:
        out.write("No HackRF or Airspy found.\n")
    for row in rows:
        out.write(
            f"{row['board'] or row['kind']}  serial {row['serial'] or '-'}"
            f"{'  ' + row['revision'] if row['revision'] else ''}\n"
            f"  firmware {row['firmware'] or '-'}"
            f"{' (' + row['flavour'] + ')' if row['flavour'] else ''}"
            f"{'  latest ' + row['latest'] if row['latest'] else ''}"
            f"  -> {row['action'] or 'offline'}\n"
        )
        for n in row["notes"]:
            out.write(f"  note: {n}\n")
    for n in notes:
        out.write(f"note: {n}\n")
    return 0


def cmd_fetch(args, out, fetcher: Fetcher = fetch) -> int:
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


def cmd_flash(
    args,
    out,
    runner: Runner = run,
    fetcher: Fetcher = fetch,
    ask: Ask | None = None,
) -> int:
    target = TARGETS[args.target]
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    try:
        radios, _ = detect(runner)
        radio = pick_radio(radios, target, args.serial)
        warnings = guard(target, radio, args.replace_mayhem)
        if args.file:
            path = Path(args.file)
            blob = path.read_bytes()
            got = sha256(blob)
            if not args.sha256 or got != args.sha256.lower():
                raise FirmwareError(
                    f"{path}: SHA-256 is {got}; a local file needs --sha256 with the value "
                    "from the vendor's release page"
                )
            img = Image(target, path, got, str(path), ["--sha256"])
        else:
            img = get_image(target, args.tag, args.sha256, fetcher, member_re=args.member)
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1

    backup = None
    if not args.no_backup:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = Path(args.backup_dir or cache_dir() / "backups") / (
            f"{radio.kind}-{radio.serial[-8:] or 'unknown'}-{stamp}.bin"
        )
    steps = plan(target, img.path, radio, backup)

    out.write(
        f"{target.title}\n"
        f"  radio    {radio.board} serial {radio.serial} {radio.revision}\n"
        f"  now      {radio.firmware or '?'}\n"
        f"  image    {img.source}\n"
        f"           SHA-256 {img.sha256} ({', '.join(img.checks)})\n"
        f"  guide    {target.guide}\n"
    )
    for w in warnings:
        out.write(f"  warning: {w}\n")
    out.write("  steps:\n" + "".join(f"    {' '.join(s)}\n" for s in steps))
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
    if backup:
        backup.parent.mkdir(parents=True, exist_ok=True)
    for step in steps:
        out.write(f"$ {' '.join(step)}\n")
        code, text = runner(step, 300.0)
        if text:
            out.write(text + "\n")
        if code != 0:
            out.write(f"error: {step[0]} exit {code}\n")
            if "-w" in step:
                out.write(
                    "The radio may not boot. HackRF: `sdrbox firmware recover`. "
                    f"Airspy: replug and retry, then see {target.guide}.\n"
                )
            return 1
    out.write("Written. Unplug and replug the radio, then run: sdrbox firmware status\n")
    if backup:
        out.write(f"Previous flash content: {backup}\n")
    return 0


RECOVER_TEXT = """HackRF DFU recovery (Great Scott Gadgets guide:
https://hackrf.readthedocs.io/en/latest/updating_firmware.html):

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
    if not args.run:
        out.write(RECOVER_TEXT)
        return 0
    if ask is None and sys.stdin.isatty():
        ask = _tty_ask
    radios, _ = detect(runner)
    if not any(r.kind == "hackrf-dfu" for r in radios):
        out.write("error: no HackRF in DFU mode (1fc9:000c) on USB. Step 1:\n" + RECOVER_TEXT)
        return 1
    target = TARGETS["hackrf"]
    try:
        img = get_image(target, args.tag, args.sha256, fetcher, member_re=target.dfu_member)
    except (FirmwareError, OSError, ValueError, KeyError) as exc:
        out.write(f"error: {exc}\n")
        return 1
    step = ["dfu-util", "--device", "1fc9:000c", "--alt", "0", "--download", str(img.path)]
    out.write(
        f"image {img.source} SHA-256 {img.sha256} ({', '.join(img.checks)})\n$ {' '.join(step)}\n"
    )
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
        help="check and update HackRF (stock or Mayhem) and Airspy firmware",
        description=__doc__.split("\n\n")[0],
    )
    fsub = fw.add_subparsers(dest="firmware_command", required=True)

    st = fsub.add_parser("status", help="installed firmware and the vendors' latest releases")
    st.add_argument("--offline", action="store_true", help="do not look up the latest releases")
    st.add_argument("--json", action="store_true")
    st.set_defaults(func=cmd_status)

    def common(p, targets):
        p.add_argument("target", choices=targets)
        p.add_argument("--tag", help="release tag (default: latest stable release)")
        p.add_argument("--sha256", help="expected SHA-256 of the release asset (or of --file)")
        p.add_argument("--member", help=argparse.SUPPRESS)

    fe = fsub.add_parser("fetch", help="download and verify the official image, write nothing")
    common(fe, sorted(TARGETS))
    fe.set_defaults(func=cmd_fetch)

    fl = fsub.add_parser("flash", help="write the official image after you confirm")
    common(fl, sorted(TARGETS))
    fl.add_argument("--file", help="flash this local image instead (needs --sha256)")
    fl.add_argument("--serial", help="which radio, when several are connected (suffix is enough)")
    fl.add_argument(
        "--confirm",
        metavar="SERIAL",
        help="last 4+ characters of the serial, instead of the prompt",
    )
    fl.add_argument(
        "--replace-mayhem",
        action="store_true",
        help="allow stock HackRF firmware over Mayhem (removes the PortaPack UI)",
    )
    fl.add_argument("--dry-run", action="store_true", help="show the steps, write nothing")
    fl.add_argument("--no-backup", action="store_true", help="do not read the old flash first")
    fl.add_argument("--backup-dir", help="where the old flash content goes")
    fl.set_defaults(func=cmd_flash)

    rc = fsub.add_parser("recover", help="HackRF DFU recovery steps (--run loads stock into RAM)")
    rc.add_argument("--run", action="store_true", help="run dfu-util with the verified .dfu")
    rc.add_argument("--tag", help="stock release tag (default: latest)")
    rc.add_argument("--sha256", help="expected SHA-256 of the release asset")
    rc.add_argument("--confirm", metavar="DFU", help="type DFU here instead of at the prompt")
    rc.set_defaults(func=cmd_recover)

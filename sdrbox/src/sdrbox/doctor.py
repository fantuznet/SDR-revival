"""`sdrbox doctor`: one report with everything needed to debug the box.

Collects versions, USB layout, what SoapySDR and each radio's own tool see,
recent kernel and service logs, the health log and the stations file into a
single text file that can be pasted into an issue or a chat. It only reads:
nothing is started, stopped, flashed or transmitted. Missing tools are noted,
never fatal. Run it with sudo for the kernel log and full USB details. On Windows
it asks fewer things: there is no kernel log, package or service to look at.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import __version__, components, oscompat
from .paths import native
from .processio import run_control

TIMEOUT = 20.0
MAX_LINES = 300


@dataclass(frozen=True)
class Probe:
    title: str
    argv: Sequence[str]
    timeout: float = TIMEOUT
    # Only the lines matching this (case-insensitive) are kept, when set.
    grep: str | None = None


RADIO_TOOLS = ("SoapySDRUtil", "rtl_test", "airspy_info", "hackrf_info", "bladeRF-cli")

# Read-only commands. Device tools are the ones that only query: no
# transfers, flashing or TX (hackrf_info, airspy_info, bladeRF-cli -p/-e
# version, rtl_test -t, SoapySDRUtil --find/--info).
PROBES: tuple[Probe, ...] = (
    Probe("Operating system", ["cat", "/etc/os-release"]),
    Probe("Kernel", ["uname", "-a"]),
    Probe("Board (Raspberry Pi model, if any)", ["sdrbox", "board"]),
    Probe("Raspberry Pi power and throttling", ["vcgencmd", "get_throttled"]),
    Probe("Uptime and load", ["uptime"]),
    Probe("Memory", ["free", "-h"]),
    Probe("Disks", ["df", "-h", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs"]),
    Probe("USB devices", ["lsusb"]),
    Probe("USB tree (speed per port)", ["lsusb", "-t"]),
    Probe("usbfs buffer limit (MB)", ["cat", "/sys/module/usbcore/parameters/usbfs_memory_mb"]),
    Probe("System limits for SDR (sdrbox tune)", ["sdrbox", "tune"]),
    Probe("CPU SIMD, numpy, VOLK, CUDA and OpenCL (sdrdsp cpu)", ["sdrdsp", "cpu"], timeout=60),
    Probe("GPU, driver and Vulkan (sdrdsp accel)", ["sdrdsp", "accel", "--no-check"], timeout=40),
    Probe("NVIDIA GPU state (sdrbox gpu)", ["sdrbox", "gpu", "status"]),
    Probe("SoapySDR modules", ["SoapySDRUtil", "--info"]),
    Probe("SoapySDR devices", ["SoapySDRUtil", "--find"], timeout=40),
    Probe("RTL-SDR", ["rtl_test", "-t"], timeout=15),
    Probe("Airspy", ["airspy_info"]),
    Probe("HackRF", ["hackrf_info"]),
    Probe("bladeRF", ["bladeRF-cli", "-p"]),
    Probe("bladeRF versions", ["bladeRF-cli", "-e", "version"]),
    # hackrf_clock -i, airspy_si5351c, bladeRF-cli print, gpsd ?WATCH: reads only
    Probe("Clock reference and GPSDO (sdrbox clock)", ["sdrbox", "clock"], timeout=120),
    Probe("Kernel modules that grab SDRs", ["lsmod"], grep=r"rtl28|dvb|hackrf|airspy|e4000"),
    Probe(
        "Kernel log, USB and SDR lines",
        ["dmesg", "--ctime"],
        grep=r"usb|rtl|airspy|hackrf|blade|nuand|dvb|xhci|ehci|reset|disconnect",
    ),
    Probe("sdrbox version", ["sdrbox", "--version"]),
    Probe("Installed sdr-box packages", ["dpkg-query", "-W", "sdr-box", "sdrbox", "sdrdsp"]),
    Probe(
        "Service state",
        [
            "systemctl",
            "is-active",
            "sdrbox.service",
            "sdrbox-firstboot.service",
            "sdr-healthcheck.timer",
            "docker.service",
        ],
    ),
    Probe("sdrbox service log", ["journalctl", "-u", "sdrbox", "-n", "150", "--no-pager"]),
    Probe(
        "Containers",
        ["docker", "ps", "-a", "--format", "{{.Names}}\t{{.Image}}\t{{.Status}}"],
    ),
    Probe("Time sync", ["timedatectl", "show", "-p", "NTPSynchronized", "-p", "Timezone"]),
)

STATIONS = "/etc/sdrbox/stations.yaml"
FILES: tuple[tuple[str, str], ...] = (
    ("Health log (last lines)", "/var/log/sdr-box/health.log"),
    ("Stations file", STATIONS),
    ("Box settings", "/etc/sdr-box.conf"),
)

# The box's own commands go through Python: the launchers there are .cmd files, which only a
# shell starts.
WINDOWS_PROBES: tuple[Probe, ...] = (
    Probe("Windows", ["cmd", "/c", "ver"]),
    Probe("Radios and their drivers (sdrbox drivers)", [sys.executable, "-m", "sdrbox", "drivers"]),
    Probe(
        "CPU SIMD, numpy, VOLK, CUDA and OpenCL (sdrdsp cpu)",
        [sys.executable, "-m", "sdrdsp", "cpu"],
        timeout=60,
    ),
    *(p for p in PROBES if p.argv[0] in RADIO_TOOLS),
    Probe(
        "Clock reference and GPSDO (sdrbox clock)",
        [sys.executable, "-m", "sdrbox", "clock"],
        timeout=120,
    ),
)

# What rtl_test, hackrf_info and bladeRF-cli say, with an exit code of their own, when there
# is no such radio: not a fault of the tool.
NO_RADIO_RE = re.compile(
    r"(?i)\bno (?:(?:supported|hackrf|bladerf) )?(?:devices?|device\(s\)|boards?)"
    r"(?: are)? (?:found|available)\b"
)

# Never copied into a report, whatever file or command they appear in.
SECRET_RE = re.compile(r"(?i)(token|password|passwd|secret|api[_-]?key)(\s*[:=]\s*)\S+")
# Reports are pasted into public issues: not where the antenna is, nor who the user is.
PLACE_RE = re.compile(
    r"(?i)(\b(?:lat|lon|latitude|longitude|locator)[\"']?(?:\s*[:=]\s*|\s+)[\"']?)"
    r"(?:-?\d+(?:\.\d+)?|[A-R]{2}\d{2}(?:[A-X]{2}(?:\d{2})?)?\b)"
)
USER_RE = re.compile(  # a name in Windows may have a space
    r"(?i)([\\/](?:users|home)[\\/]+)(?!public\b)"
    r"(?:[^\\/\"':;,<>|\r\n]{1,40}(?=[\\/])|[^\\/\s\"':;,<>|]+)"
)
# Computer names that say nothing, and are words of a report as well.
COMMON = frozenset({"localhost", "debian", "ubuntu", "raspberrypi", "sdr", "sdrbox"})


Runner = Callable[[Sequence[str], float], tuple[int, str]]

# USB ids of the radios (as in system/udev-60-sdr-box.rules) and the link they want.
SDR_USB = {
    ("0bda", "2838"): ("RTL-SDR", 480),
    ("0bda", "2832"): ("RTL-SDR", 480),
    ("1d50", "60a1"): ("Airspy R2", 480),
    ("03eb", "800c"): ("Airspy HF+", 480),
    ("1d50", "6089"): ("HackRF One", 480),
    ("1fc9", "000c"): ("HackRF One in DFU recovery", 12),
    ("2cf0", "5246"): ("bladeRF 1 (x40/x115)", 5000),
    ("2cf0", "5250"): ("bladeRF 2.0 micro", 5000),
    ("1d50", "6066"): ("bladeRF (old FX3 firmware)", 5000),
    ("1df7", "2500"): ("SDRplay RSP", 480),  # RSP1
    ("1df7", "3000"): ("SDRplay RSP", 480),  # RSP1A
    ("1df7", "3010"): ("SDRplay RSP", 480),  # RSP2
    ("1df7", "3020"): ("SDRplay RSP", 480),  # RSPduo
    ("1df7", "3030"): ("SDRplay RSP", 480),  # RSPdx
    ("1df7", "3050"): ("SDRplay RSP", 480),  # RSP1B
    ("1df7", "3060"): ("SDRplay RSP", 480),  # RSPdx-R2
}


# Radios whose SoapySDR driver is a component of its own (components.txt).
DRIVER_COMPONENTS = {"Airspy HF+": "airspy-hf", "SDRplay RSP": "sdrplay"}


def local_overrides(root: Path = Path("/")) -> str:
    """Report installer shadows by name only. Never open local override files."""
    pairs = [
        ("etc/modprobe.d", "usr/lib/modprobe.d", "sdr-box-blacklist.conf"),
        ("etc/udev/rules.d", "usr/lib/udev/rules.d", "60-sdr-box.rules"),
        ("usr/local/bin", "usr/bin", "sdr-record"),
        ("usr/local/bin", "usr/bin", "sdr-check"),
    ]
    for unit in (
        "sdr-healthcheck.service",
        "sdr-healthcheck.timer",
        "sdr-box-firewall.service",
        "sdrbox-backup.service",
        "sdrbox-backup.timer",
    ):
        pairs.append(("etc/systemd/system", "usr/lib/systemd/system", unit))

    lines = []
    for local_dir, package_dir, name in pairs:
        local, packaged = root / local_dir / name, root / package_dir / name
        try:
            packaged.stat()
            local.lstat()
        except FileNotFoundError:
            continue
        except OSError:
            lines.append(f"WARN: could not check {local} against {packaged}")
            continue
        try:
            if local.samefile(packaged):
                continue
        except OSError:
            # A local dangling link can also stop a service from loading.
            pass
        lines.append(f"WARN: review {local} before relying on updates to {packaged}")
    return "\n".join(lines) or "No local installer overrides found."


def usb_links(sysfs: Path = Path("/sys/bus/usb/devices")) -> str:
    """Each radio's USB port and negotiated speed, with a warning when it is too slow."""
    lines = []
    try:
        entries = sorted(sysfs.iterdir())
    except OSError:
        return "(no USB information in sysfs)"
    for d in entries:
        try:
            vid = (d / "idVendor").read_text().strip()
            pid = (d / "idProduct").read_text().strip()
        except OSError:
            continue
        known = SDR_USB.get((vid, pid))
        if known is None:
            continue
        label, want = known
        try:
            speed = int(float((d / "speed").read_text().strip()))
        except (OSError, ValueError):
            speed = 0
        line = f"{label} at port {d.name}: {speed} Mbit/s"
        if speed and speed < want:
            if want >= 5000:
                line += (
                    "  WARN: on a USB 2 link. Use a USB 3 port and cable: 40 MS/s needs it, "
                    "and the XB-300 amplifier draws more current than USB 2 supplies"
                )
            else:
                line += "  WARN: slower than High Speed; move it off this hub or port"
        holder = usb_holder(d)
        if holder in KERNEL_SDR_DRIVERS:
            line += (
                f"  WARN: kernel driver '{holder}' holds it, so the radio's own tools and "
                f"SoapySDR cannot open it. Run: sudo modprobe -r {holder} "
                "(sdr-box-blacklist.conf keeps it off from the next boot)"
            )
        elif holder == "usbfs":
            line += "  (open by a program: OpenWebRX+, an sdrbox job or a capture)"
        driver = DRIVER_COMPONENTS.get(label)
        if driver and not components.installed(driver):
            line += (
                "  WARN: its SoapySDR driver is missing, so sdrbox cannot see it. "
                f"Run: {components.add_hint(driver)}"
            )
        lines.append(line)
    return "\n".join(lines) or "(no radio found on the USB bus)"


# Kernel drivers that bind a radio and keep libusb tools away from it; the
# sdr-box blacklist (system/modprobe-sdr-box-blacklist.conf) keeps them unloaded.
KERNEL_SDR_DRIVERS = frozenset({"airspy", "hackrf", "dvb_usb_rtl28xxu", "rtl2832_sdr", "msi2500"})


def usb_holder(dev: Path) -> str:
    """Driver bound to interface 0 of a USB device: "", "usbfs" (a program) or a kernel driver."""
    try:
        return os.readlink(dev / f"{dev.name}:1.0" / "driver").rsplit("/", 1)[-1]
    except OSError:
        return ""


def run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    if shutil.which(argv[0]) is None:
        return 127, f"({argv[0]} is not installed)"
    try:
        proc = run_control(argv, timeout)
    except subprocess.TimeoutExpired:
        return 124, f"(no answer after {timeout:g} s)"
    except OSError as exc:
        return 126, f"(cannot run: {exc})"
    return proc.returncode, (proc.stdout + proc.stderr).rstrip()


def redact(text: str) -> str:
    text = SECRET_RE.sub(r"\1\2<redacted>", text)
    text = PLACE_RE.sub(r"\1<redacted>", text)
    return USER_RE.sub(r"\1<user>", text)


def _names(config: str) -> dict[str, str]:
    """This computer and the boxes it is paired with, and what a report calls them."""
    out = {platform.node(): "<this-box>"}
    try:
        remotes = yaml.safe_load(Path(config).read_text(encoding="utf-8")).get("remotes")
        rows = list(remotes.items())
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        rows = []
    for number, (name, entry) in enumerate(rows, 1):
        out[str(name)] = f"<box-{number}>"
        if isinstance(entry, dict):
            for key in ("host", "dashboard_pin"):
                out[str(entry.get(key) or "")] = f"<{key}-{number}>"
    return {name: other for name, other in out.items() if len(name) > 2 and name not in COMMON}


def _unnamed(text: str, names: dict[str, str]) -> str:
    if not names:
        return text
    words = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    return re.sub(rf"(?<![\w-])({words})(?![\w-])", lambda m: names[m[0]], text)


def _exit_code(code: int) -> int:
    """Windows gives -1 as 4294967295."""
    return code - (1 << 32) if code >= 1 << 31 else code


def _tail(text: str, grep: str | None = None, limit: int = MAX_LINES) -> str:
    lines = text.splitlines()
    if grep:
        rx = re.compile(grep, re.IGNORECASE)
        lines = [ln for ln in lines if rx.search(ln)]
    if len(lines) > limit:
        lines = [f"... {len(lines) - limit} earlier lines left out", *lines[-limit:]]
    return "\n".join(lines)


def _section(title: str, body: str, note: str = "") -> str:
    head = f"## {title}" + (f"  [{note}]" if note else "")
    return f"{head}\n\n```text\n{body.strip() or '(empty)'}\n```\n"


def _wear() -> str:
    from . import wear

    return wear.report()


def _clean() -> str:
    from . import clean

    return clean.doctor_text()


def report(
    runner: Runner = run,
    probes: Sequence[Probe] | None = None,
    files: Sequence[tuple[str, str]] | None = None,
    stations_check: Callable[[], str] | None = None,
    computed: Sequence[tuple[str, Callable[[], str]]] | None = None,
) -> str:
    windows = oscompat.WINDOWS
    if probes is None:
        probes = WINDOWS_PROBES if windows else PROBES
    if files is None:
        files = [(title, str(native(path))) for title, path in FILES[: 2 if windows else None]]
    who = "a normal user" if windows else "a normal user (run with sudo for more)"
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        who = "root"
    started, commit = time.strftime("%Y-%m-%d %H:%M:%S %z"), oscompat.build_commit()
    out = [
        f"# sdrbox doctor report, {platform.node()}, {started}\n",
        f"sdrbox {__version__}{f' (commit {commit})' if commit else ''}, Python {platform.python_version()}, running as {who}\n",
        "Nothing was changed, started, stopped, flashed or transmitted; the tools of the radios\n"
        "open each free one for a moment. A radio that a station uses cannot be opened: the tools\n"
        "then find none, or ask for permissions, and nothing is wrong.\n",
        "Secrets, positions, and the names of the user and the boxes are left out.\n",
    ]
    summary: list[str] = []
    for p in probes:
        code, text = runner(p.argv, p.timeout)
        note = "" if code == 0 else ("missing" if code == 127 else f"exit {_exit_code(code)}")
        if code not in (0, 127) and p.argv[0] in RADIO_TOOLS and NO_RADIO_RE.search(text):
            note = "none found"
        if note:
            summary.append(f"- {p.title}: {note}")
        out.append(_section(p.title, redact(_tail(text, p.grep)), note))
    for title, path in files:
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            note = ""
        except FileNotFoundError:
            text, note = f"({path} does not exist)", "missing"
        except PermissionError:
            text, note = f"({path} is not readable; run with sudo)", "no access"
        if note:
            summary.append(f"- {title}: {note}")
        out.append(_section(f"{title}: {path}", redact(_tail(text, limit=80)), note))
    default = (
        ("USB link per radio", usb_links),
        ("Local installer overrides", local_overrides),
        ("Storage and flash wear", _wear),
        ("Disk space and housekeeping", _clean),
    )
    if computed is None:  # those four read Linux' own files
        computed = () if windows else default
    for title, fn in computed:
        body = fn()
        if "WARN" in body:
            summary.append(f"- {title}: warning")
        out.append(_section(title, body))
    if stations_check:
        out.append(_section("Stations file check", stations_check()))
    head = "\n".join(summary) if summary else "- every probe answered"
    out.insert(3, f"## Summary\n\n{head}\n")
    return _unnamed("\n".join(out), _names(str(native(STATIONS))))


def _check_stations(config_path: str) -> Callable[[], str]:
    def check() -> str:
        from . import config as cfg

        try:
            conf = cfg.load(config_path)
        except cfg.ConfigError as exc:
            return f"error: {exc}"
        return f"{config_path}: {len(conf.devices)} devices, {len(conf.stations)} stations, OK"

    return check


def cmd_doctor(args, out) -> int:
    text = report(stations_check=_check_stations(args.config))
    if args.stdout:
        out.write(text)
        return 0
    path = Path(
        args.output or f"sdrbox-doctor-{platform.node()}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    )
    path.write_text(text, encoding="utf-8")
    out.write(
        f"Wrote {path} ({len(text.splitlines())} lines). Attach it to an issue or paste it.\n"
    )
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("doctor", help="write a read-only diagnostic report of the whole box")
    p.add_argument("-o", "--output", help="report file (default sdrbox-doctor-<host>-<time>.md)")
    p.add_argument("--stdout", action="store_true", help="print the report instead")
    p.set_defaults(func=cmd_doctor)

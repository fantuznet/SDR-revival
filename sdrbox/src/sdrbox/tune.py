"""`sdrbox tune`: system limits for an SDR box, checked and (on request) set.

    sdrbox tune                    every setting: current value, wanted value, why
    sdrbox tune --json             the same for scripts (sdrbox doctor uses the text)
    sudo sdrbox tune apply ID...   turn on proposed settings (files under /etc)
    sudo sdrbox tune revert ID...  remove them again

Three kinds of setting (docs/system-tuning.md):

  default   on in every install already (packages, 04-workstation.sh): only checked
  proposed  safe, but a choice: off until `sdrbox tune apply ID`
  manual    needs a reboot or a kernel option: the command is printed, never run

Read-only unless `apply` or `revert` is given.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .processio import run_control

Runner = Callable[[Sequence[str], float], tuple[int, str]]


def _run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    if shutil.which(argv[0]) is None:
        return 127, ""
    try:
        p = run_control(argv, timeout)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return p.returncode, (p.stdout + p.stderr).strip()


@dataclass
class Env:
    root: Path = Path("/")
    runner: Runner = _run

    def read(self, path: str) -> str | None:
        try:
            return (self.root / path.lstrip("/")).read_text().strip()
        except OSError:
            return None

    def num(self, path: str) -> int | None:
        v = self.read(path)
        try:
            return int(v) if v is not None else None
        except ValueError:
            return None

    def exists(self, path: str) -> bool:
        return (self.root / path.lstrip("/")).exists()


@dataclass
class Setting:
    id: str
    kind: str  # default | proposed | manual
    title: str
    want: str
    why: str
    check: Callable[[Env], tuple[str, str]]  # -> (ok | off | n/a, current value)
    files: dict[str, str] = field(default_factory=dict)  # proposed: path -> content
    after: tuple[tuple[str, ...], ...] = ()  # commands run after writing the files
    how: str = ""  # manual: what to do


# -- checks -------------------------------------------------------------------


def _usbfs(env: Env) -> tuple[str, str]:
    v = env.num("/sys/module/usbcore/parameters/usbfs_memory_mb")
    if v is None:
        return "n/a", "no usbcore"
    return ("ok" if v == 0 or v >= 1000 else "off"), f"{v} MB" + (" (unlimited)" if v == 0 else "")


def _autosuspend(env: Env) -> tuple[str, str]:
    v = env.num("/sys/module/usbcore/parameters/autosuspend")
    if v is None:
        return "n/a", "no usbcore"
    return ("ok" if v < 0 else "off"), f"{v}"


def _netbuf(env: Env) -> tuple[str, str]:
    r = env.num("/proc/sys/net/core/rmem_max")
    w = env.num("/proc/sys/net/core/wmem_max")
    if r is None or w is None:
        return "n/a", "not readable"
    ok = r >= 100 * 2**20 * 0.99 and w >= 100 * 2**20 * 0.99
    return ("ok" if ok else "off"), f"rmem_max {r // 2**20} MiB, wmem_max {w // 2**20} MiB"


def _governor(env: Env) -> tuple[str, str]:
    g = env.read("/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor")
    if g is None:
        return "n/a", "no cpufreq (VM or fixed clock)"
    return ("ok" if g == "performance" else "off"), g


def _zram(env: Env) -> tuple[str, str]:
    swaps = env.read("/proc/swaps") or ""
    z = [ln.split()[0] for ln in swaps.splitlines()[1:] if ln.startswith("/dev/zram")]
    return ("ok", ", ".join(z)) if z else ("off", "no zram swap")


def _service_limits(env: Env) -> tuple[str, str]:
    code, out = env.runner(
        ["systemctl", "show", "-p", "LimitNOFILE", "-p", "LimitRTPRIO", "sdrbox.service"], 10
    )
    if code != 0 or "=" not in out:
        return "n/a", "systemd not available"
    vals = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        nofile = int(vals.get("LimitNOFILE", "0"))
        rt = int(vals.get("LimitRTPRIO", "0"))
    except ValueError:
        return "off", out.replace("\n", ", ")
    return ("ok" if nofile >= 65536 and rt >= 50 else "off"), f"nofile {nofile}, rtprio {rt}"


def _gpu_persistence(env: Env) -> tuple[str, str]:
    if not env.exists("/proc/driver/nvidia/version"):
        return "n/a", "no NVIDIA driver"
    code, out = env.runner(
        ["nvidia-smi", "--query-gpu=persistence_mode", "--format=csv,noheader"], 10
    )
    if code != 0:
        return "n/a", "nvidia-smi failed"
    modes = [m.strip() for m in out.splitlines() if m.strip()]
    return ("ok" if modes and all(m == "Enabled" for m in modes) else "off"), ", ".join(modes)


def _nvidia_pin(env: Env) -> tuple[str, str]:
    if not env.exists("/proc/driver/nvidia/version"):
        return "n/a", "no NVIDIA driver"
    try:
        from sdrdsp import gpuinfo
    except ImportError:
        return "n/a", "sdrdsp not installed"
    gens = {g.generation for g in gpuinfo.pci_gpus(env.root / "sys/bus/pci/devices") if g.is_nvidia}
    if not gens & set(gpuinfo.LAST_BRANCH):
        return "n/a", "card supported by current drivers"
    pin = env.exists("/etc/apt/preferences.d/sdr-box-nvidia-legacy")
    return ("ok" if pin else "off"), "pinned" if pin else "not pinned"


def _file_state(path: str, current: Callable[[Env], str]) -> Callable[[Env], tuple[str, str]]:
    def check(env: Env) -> tuple[str, str]:
        return ("ok" if env.exists(path) else "off"), current(env)

    return check


def _cmdline(word: str) -> Callable[[Env], tuple[str, str]]:
    def check(env: Env) -> tuple[str, str]:
        line = env.read("/proc/cmdline") or ""
        hit = [w for w in line.split() if w.startswith(word)]
        return ("ok", hit[0]) if hit else ("off", "not on the kernel command line")

    return check


def _irqbalance(env: Env) -> tuple[str, str]:
    code, out = env.runner(["systemctl", "is-active", "irqbalance.service"], 10)
    if code == 0:
        return "ok", "active"
    word = out.split()[0] if out and len(out.split()) == 1 else ""
    return ("off", word) if word else ("n/a", "systemd not available")


def _gpu_power(env: Env) -> tuple[str, str]:
    if not env.exists("/proc/driver/nvidia/version"):
        return "n/a", "no NVIDIA driver"
    conf = env.read("/etc/default/sdrbox-gpu") or ""
    lines = [ln for ln in conf.splitlines() if ln.strip().startswith("SDRBOX_GPU_POWER_LIMIT_W=")]
    return ("ok", lines[-1].split("=", 1)[1]) if lines else ("off", "not set")


LIMITS_FILE = "/etc/security/limits.d/95-sdr-box.conf"
WRITEBACK_FILE = "/etc/sysctl.d/61-sdr-box-writeback.conf"

SETTINGS: tuple[Setting, ...] = (
    Setting(
        "usbfs",
        "default",
        "USB buffer limit (usbfs_memory_mb)",
        "0 (unlimited) or >= 1000 MB",
        "the 16 MB default starves an Airspy, HackRF and bladeRF streaming at once",
        _usbfs,
    ),
    Setting(
        "usb-autosuspend",
        "default",
        "USB autosuspend",
        "-1 (off)",
        "an idle radio put to sleep comes back with a reset and lost samples",
        _autosuspend,
    ),
    Setting(
        "net-buffers",
        "default",
        "Socket buffer maximums",
        "rmem_max and wmem_max 100 MiB",
        "SoapyRemote, rtl_tcp and Pi edge nodes stream tens of MB/s over UDP/TCP",
        _netbuf,
    ),
    Setting(
        "cpu-governor",
        "default",
        "CPU frequency governor",
        "performance",
        "frequency changes under bursty DSP load cause overflows (CPU_PERFORMANCE in /etc/sdr-box.conf)",
        _governor,
    ),
    Setting(
        "zram",
        "default",
        "Compressed swap in RAM",
        "zram swap active",
        "headroom for decoders and the dashboard without touching a slow disk",
        _zram,
    ),
    Setting(
        "service-limits",
        "default",
        "sdrbox.service limits",
        "LimitNOFILE 65536, LimitRTPRIO 50",
        "many jobs, pipes and dashboard streams; lets receivers ask for real-time priority",
        _service_limits,
    ),
    Setting(
        "gpu-persistence",
        "default",
        "NVIDIA persistence mode",
        "Enabled",
        "keeps the driver loaded between receivers: no 1-2 s GPU start-up per receiver, steady clocks",
        _gpu_persistence,
    ),
    Setting(
        "nvidia-pin",
        "default",
        "NVIDIA driver kept on a supporting branch",
        "apt pin below 590 (Maxwell, Pascal, Volta)",
        "590 and newer drop these cards; an upgrade would leave the box without its GPU",
        _nvidia_pin,
    ),
    Setting(
        "rt-users",
        "proposed",
        "Real-time priority for group plugdev",
        "rtprio 95, memlock 512 MiB, nice -10",
        "GNU Radio Companion, gqrx and SDR++ run by people (not sdrbox) can then use real-time "
        "scheduling; any plugdev member could also starve the box",
        _file_state(LIMITS_FILE, lambda e: "set" if e.exists(LIMITS_FILE) else "default limits"),
        files={
            LIMITS_FILE: (
                "# sdrbox tune apply rt-users (docs/system-tuning.md): real-time priority and\n"
                "# locked memory for interactive SDR programs run by group plugdev.\n"
                "@plugdev - rtprio 95\n"
                "@plugdev - memlock 524288\n"
                "@plugdev - nice -10\n"
            )
        },
    ),
    Setting(
        "writeback",
        "proposed",
        "Smaller dirty-page bursts",
        "dirty_background 64 MiB, dirty 256 MiB",
        "long IQ recordings (40-160 MB/s) otherwise flush gigabytes at once and stall the "
        "receivers on a slow disk; costs a little bulk-copy speed",
        lambda e: (
            ("ok" if (e.num("/proc/sys/vm/dirty_bytes") or 0) == 256 * 2**20 else "off"),
            f"dirty_bytes {e.num('/proc/sys/vm/dirty_bytes')}, "
            f"dirty_ratio {e.num('/proc/sys/vm/dirty_ratio')}%",
        ),
        files={
            WRITEBACK_FILE: (
                "# sdrbox tune apply writeback (docs/system-tuning.md): flush recordings in\n"
                "# small steps instead of multi-GB bursts that stall the receivers.\n"
                "vm.dirty_background_bytes = 67108864\n"
                "vm.dirty_bytes = 268435456\n"
            )
        },
        after=(("sysctl", "-q", "-p", WRITEBACK_FILE),),
    ),
    Setting(
        "irqbalance",
        "proposed",
        "Spread device interrupts over the cores",
        "irqbalance running",
        "with several USB controllers and a GPU, one core otherwise takes every interrupt",
        _irqbalance,
        after=(
            ("apt-get", "install", "-y", "-q", "irqbalance"),
            ("systemctl", "enable", "--now", "irqbalance.service"),
        ),
    ),
    Setting(
        "preempt-full",
        "manual",
        "Fully preemptible kernel",
        "preempt=full",
        "lower worst-case latency for audio and decoders (Debian 13 and Ubuntu 26.04 kernels "
        "switch at boot)",
        _cmdline("preempt="),
        how="add preempt=full to GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub, "
        "then sudo update-grub and reboot",
    ),
    Setting(
        "cstates",
        "manual",
        "Shallow CPU idle states",
        "intel_idle.max_cstate=1",
        "only if USB overflows remain with the performance governor: deep idle can delay USB "
        "interrupts; costs 5-15 W at idle",
        _cmdline("intel_idle.max_cstate"),
        how="add intel_idle.max_cstate=1 to GRUB_CMDLINE_LINUX_DEFAULT, update-grub, reboot",
    ),
    Setting(
        "gpu-power-cap",
        "manual",
        "NVIDIA power limit",
        "SDRBOX_GPU_POWER_LIMIT_W",
        "quieter, cooler card; Maxwell GeForce (GTX 745/750) has no settable limit",
        _gpu_power,
        how="echo SDRBOX_GPU_POWER_LIMIT_W=40 | sudo tee -a /etc/default/sdrbox-gpu; "
        "sudo systemctl restart sdrbox-gpu",
    ),
)

BY_ID = {s.id: s for s in SETTINGS}


def check_all(env: Env | None = None) -> list[dict[str, Any]]:
    env = env or Env()
    out = []
    for s in SETTINGS:
        try:
            state, current = s.check(env)
        except Exception as exc:  # a broken probe must not hide the others
            state, current = "n/a", f"{type(exc).__name__}: {exc}"
        out.append(
            {
                "id": s.id,
                "kind": s.kind,
                "title": s.title,
                "state": state,
                "current": current,
                "want": s.want,
                "why": s.why,
                **({"how": s.how} if s.how else {}),
            }
        )
    return out


def apply(ids: Sequence[str], env: Env | None = None) -> list[str]:
    env = env or Env()
    lines = []
    for i in ids:
        s = BY_ID.get(i)
        if s is None or s.kind != "proposed":
            lines.append(f"{i}: not a proposed setting (see `sdrbox tune`)")
            continue
        for path, content in s.files.items():
            p = env.root / path.lstrip("/")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)
            lines.append(f"{i}: wrote {path}")
        for argv in s.after:
            code, out = env.runner(argv, 600)
            lines.append(f"{i}: {' '.join(argv)}" + ("" if code == 0 else f" FAILED: {out[:200]}"))
    return lines


def revert(ids: Sequence[str], env: Env | None = None) -> list[str]:
    env = env or Env()
    lines = []
    for i in ids:
        s = BY_ID.get(i)
        if s is None or s.kind != "proposed":
            lines.append(f"{i}: not a proposed setting")
            continue
        if not s.files:
            lines.append(f"{i}: nothing written by sdrbox; undo by hand ({s.want})")
        for path in s.files:
            p = env.root / path.lstrip("/")
            if p.exists():
                p.unlink()
                lines.append(f"{i}: removed {path} (takes effect at next boot or login)")
    return lines


def render(rows: list[dict]) -> str:
    mark = {"ok": "OK ", "off": "-- ", "n/a": "n/a"}
    out = []
    for kind, head in (
        ("default", "On by default (checked)"),
        ("proposed", "Proposed: sudo sdrbox tune apply ID"),
        ("manual", "Manual: needs a kernel option or a value"),
    ):
        out.append(f"{head}")
        for r in rows:
            if r["kind"] != kind:
                continue
            out.append(
                f"  {mark.get(r['state'], r['state'])} {r['id']:<16} {r['title']}: {r['current']}"
            )
            if r["state"] == "off":
                out.append(f"      want {r['want']}: {r['why']}")
                if r.get("how"):
                    out.append(f"      how: {r['how']}")
        out.append("")
    return "\n".join(out)


def cmd_tune(args, out) -> int:
    env = Env(root=Path(args.root))
    action = args.action
    if action in ("apply", "revert"):
        if not args.ids:
            out.write("name one or more settings, e.g. sudo sdrbox tune apply writeback\n")
            return 2
        if not hasattr(os, "geteuid"):
            out.write(
                "sdrbox tune changes settings of the Linux kernel; Windows has none of them\n"
            )
            return 1
        if os.geteuid() != 0 and str(env.root) == "/":
            out.write("needs root: sudo sdrbox tune " + action + "\n")
            return 1
        lines = (apply if action == "apply" else revert)(args.ids, env)
        out.write("\n".join(lines) + "\n")
        return 1 if any("not a proposed" in ln or "FAILED" in ln for ln in lines) else 0
    rows = check_all(env)
    out.write(json.dumps(rows, indent=2) + "\n" if args.json else render(rows))
    return 0


def add_commands(sub) -> None:
    p = sub.add_parser("tune", help="system limits for SDR: check, apply proposals, revert")
    p.add_argument("action", nargs="?", choices=["check", "apply", "revert"], default="check")
    p.add_argument("ids", nargs="*", help="setting ids for apply/revert")
    p.add_argument("--json", action="store_true")
    p.add_argument("--root", default="/", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_tune)

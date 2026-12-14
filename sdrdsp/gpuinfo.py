"""What GPU this box has, which driver drives it, and what to install.

Standard library only, so the installer can run it from a checkout before
anything else is installed:

    python3 -m sdrdsp.gpuinfo            human-readable report and advice
    python3 -m sdrdsp.gpuinfo --json     the same for scripts
    python3 -m sdrdsp.gpuinfo --shell    KEY=value lines for 01-install.sh --nvidia

`sdrdsp accel` shows the same report next to the Vulkan devices. The NVIDIA
facts (which branch is the last for which generation) are in docs/nvidia.md.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

NVIDIA = 0x10DE
AMD = 0x1002
INTEL = 0x8086

# NVIDIA PCI device-id ranges per generation (from the PCI id database).
# Enough to choose a driver branch; unknown ids fall through to "unknown".
NVIDIA_RANGES: tuple[tuple[int, int, str], ...] = (
    (0x06C0, 0x06FF, "fermi"),
    (0x0DC0, 0x0EFF, "fermi"),
    (0x1040, 0x10FF, "fermi"),
    (0x1200, 0x127F, "fermi"),
    (0x0FC0, 0x0FFF, "kepler"),
    (0x1000, 0x103F, "kepler"),
    (0x1180, 0x11FF, "kepler"),
    (0x1280, 0x12FF, "kepler"),
    (0x1340, 0x13BF, "maxwell1"),  # GM108, GM107: GTX 745, 750, 750 Ti
    (0x13C0, 0x143F, "maxwell2"),  # GM204, GM206: GTX 950-980
    (0x17C0, 0x17FF, "maxwell2"),  # GM200: GTX 980 Ti, Titan X
    (0x15F0, 0x15FF, "pascal"),
    (0x1B00, 0x1D7F, "pascal"),  # GP102-GP108: GTX 10 series
    (0x1D80, 0x1DBF, "volta"),
    (0x1E00, 0x1FFF, "turing"),
    (0x2180, 0x21FF, "turing"),
)

GENERATIONS = {
    "fermi": "Fermi (2010)",
    "kepler": "Kepler (2012)",
    "maxwell1": "Maxwell, first generation (2014)",
    "maxwell2": "Maxwell, second generation (2014)",
    "pascal": "Pascal (2016)",
    "volta": "Volta (2017)",
    "turing": "Turing (2018)",
    "ampere+": "Ampere or newer (2020+)",
    "unknown": "unknown NVIDIA generation",
}

# Last NVIDIA driver branch that supports each generation (None: still supported).
LAST_BRANCH = {
    "fermi": 390,
    "kepler": 470,
    "maxwell1": 580,
    "maxwell2": 580,
    "pascal": 580,
    "volta": 580,
}

# Cards worth knowing by name. bandwidth in GB/s; the fast-convolution
# channelizer is limited by memory bandwidth, so `relative` (GTX 750 = 1.0)
# is the expected GPU channelizer speed against a GTX 750.
MODELS: dict[int, dict] = {
    0x1382: {
        "name": "GeForce GTX 745",
        "chip": "GM107",
        "cores": 384,
        "memory": "4 GB DDR3",
        "vram_gb": 4,
        "bandwidth": 28.8,
        "tdp_w": 55,
    },
    0x1381: {
        "name": "GeForce GTX 750",
        "chip": "GM107",
        "cores": 512,
        "memory": "1 or 2 GB GDDR5",
        "vram_gb": 1,
        "bandwidth": 80.0,
        "tdp_w": 55,
    },
    0x1380: {
        "name": "GeForce GTX 750 Ti",
        "chip": "GM107",
        "cores": 640,
        "memory": "2 GB GDDR5",
        "vram_gb": 2,
        "bandwidth": 86.4,
        "tdp_w": 60,
    },
}
for _m in MODELS.values():
    _m["relative"] = round(_m["bandwidth"] / MODELS[0x1381]["bandwidth"], 2)

# Mesa enables NVK on Maxwell, Pascal and Volta by default from 25.1.
NVK_PRE_TURING_MESA = (25, 1)


def nvidia_generation(device_id: int) -> str:
    for lo, hi, gen in NVIDIA_RANGES:
        if lo <= device_id <= hi:
            return gen
    return "ampere+" if device_id >= 0x2200 else "unknown"


def decode_driver_version(vendor: int, v: int) -> str:
    """Vulkan driverVersion as people write it (NVIDIA packs it its own way)."""
    if vendor == NVIDIA:
        return f"{v >> 22}.{(v >> 14) & 0xFF}.{(v >> 6) & 0xFF:02d}"
    return f"{v >> 22}.{(v >> 12) & 0x3FF}.{v & 0xFFF}"


@dataclass
class Gpu:
    slot: str
    vendor: int
    device: int
    driver: str | None  # kernel driver bound to it: nvidia, nouveau, amdgpu, i915, xe...
    generation: str = ""
    model: dict | None = None
    advice: list[tuple[str, str]] = field(default_factory=list)

    @property
    def is_nvidia(self) -> bool:
        return self.vendor == NVIDIA

    @property
    def label(self) -> str:
        if self.model:
            return f"NVIDIA {self.model['name']} ({self.model['chip']})"
        if self.is_nvidia:
            return f"NVIDIA [10de:{self.device:04x}] {GENERATIONS.get(self.generation, '')}".strip()
        vendor = {AMD: "AMD", INTEL: "Intel"}.get(self.vendor, f"{self.vendor:04x}")
        return f"{vendor} GPU [{self.vendor:04x}:{self.device:04x}]"

    def as_dict(self) -> dict:
        d = asdict(self)
        d["vendor"] = f"{self.vendor:04x}"
        d["device"] = f"{self.device:04x}"
        d["label"] = self.label
        d["advice"] = [{"level": lv, "text": t} for lv, t in self.advice]
        d["last_branch"] = LAST_BRANCH.get(self.generation) if self.is_nvidia else None
        return d


def pci_gpus(sysfs: Path = Path("/sys/bus/pci/devices")) -> list[Gpu]:
    """Display controllers (PCI class 0x03) and the kernel driver bound to each."""
    out = []
    try:
        devs = sorted(sysfs.iterdir())
    except OSError:
        return out
    for d in devs:
        try:
            cls = int((d / "class").read_text().strip(), 16)
            vendor = int((d / "vendor").read_text().strip(), 16)
            device = int((d / "device").read_text().strip(), 16)
        except (OSError, ValueError):
            continue
        if cls >> 16 != 0x03:
            continue
        drv = d / "driver"
        driver = drv.resolve().name if drv.exists() else None
        g = Gpu(slot=d.name, vendor=vendor, device=device, driver=driver)
        if vendor == NVIDIA:
            g.generation = nvidia_generation(device)
            g.model = MODELS.get(device)
        out.append(g)
    return out


@dataclass
class NvidiaModule:
    version: str  # "580.95.05"
    major: int
    open: bool  # the open kernel modules (Turing and newer only)


def nvidia_module(path: Path = Path("/proc/driver/nvidia/version")) -> NvidiaModule | None:
    try:
        text = path.read_text()
    except OSError:
        return None
    m = re.search(r"Kernel Module(?:\s+for\s+\S+)?\s+(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not m:
        return None
    ver = ".".join(x for x in m.groups() if x)
    return NvidiaModule(version=ver, major=int(m.group(1)), open="Open Kernel Module" in text)


def mesa_version(runner=None) -> tuple[int, int] | None:
    """Version of Debian/Ubuntu's mesa-vulkan-drivers, None when not installed."""
    argv = ["dpkg-query", "-W", "-f", "${Version}", "mesa-vulkan-drivers"]
    try:
        if runner:
            out = runner(argv)
        else:
            out = subprocess.run(
                argv, capture_output=True, text=True, timeout=10, check=False
            ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.match(r"(?:\d+:)?(\d+)\.(\d+)", out.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def nvidia_smi(fields: list[str], runner=None, timeout: float = 5.0) -> list[dict[str, str]]:
    """One dict per NVIDIA GPU from `nvidia-smi --query-gpu` ([] without the tool).
    Maxwell GeForce cards answer "[N/A]" or "[Not Supported]" for several
    fields (power draw, clocks they cannot set); those come back as ""."""
    argv = ["nvidia-smi", f"--query-gpu={','.join(fields)}", "--format=csv,noheader,nounits"]
    try:
        if runner:
            out = runner(argv)
        else:
            out = subprocess.run(
                argv, capture_output=True, text=True, timeout=timeout, check=False
            ).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.splitlines():
        vals = [v.strip() for v in line.split(",")]
        if len(vals) != len(fields):
            continue
        rows.append(
            {f: ("" if v.startswith("[") else v) for f, v in zip(fields, vals, strict=True)}
        )
    return rows


def nvidia_free_mib(runner=None) -> float | None:
    """Free VRAM on the first NVIDIA GPU in MiB, None when nvidia-smi can't tell."""
    rows = nvidia_smi(["memory.free"], runner=runner)
    try:
        return float(rows[0]["memory.free"]) if rows else None
    except ValueError:
        return None


def os_release(path: Path = Path("/etc/os-release")) -> dict[str, str]:
    out = {}
    try:
        for line in path.read_text().splitlines():
            k, _, v = line.partition("=")
            out[k] = v.strip().strip('"')
    except OSError:
        pass
    return out


def install_hint(gen: str, os_id: str) -> str:
    """The command that installs the right NVIDIA driver on this distribution."""
    last = LAST_BRANCH.get(gen)
    if last is not None and last < 580:
        return ""
    if os_id == "ubuntu":
        if last:
            return f"sudo ubuntu-drivers install nvidia:{last}   (or: sudo apt install nvidia-driver-{last}, never -open)"
        return "sudo ubuntu-drivers install"
    if os_id in ("debian", "raspbian"):
        return (
            "enable 'non-free' in apt sources, then: sudo apt install nvidia-kernel-dkms "
            "nvidia-vulkan-icd nvidia-smi nvidia-persistenced"
        )
    return "scripts/01-install.sh --nvidia (Debian 13 or Ubuntu 26.04)"


def advise(
    g: Gpu,
    module: NvidiaModule | None,
    mesa: tuple[int, int] | None,
    os_id: str = "",
    vulkan_vendors: set[int] | None = None,
) -> list[tuple[str, str]]:
    """(level, text) pairs, level ok | info | warn | fail."""
    adv: list[tuple[str, str]] = []
    if not g.is_nvidia:
        if g.driver is None:
            adv.append(("warn", "no kernel driver bound to this GPU"))
        return adv
    gen = g.generation
    last = LAST_BRANCH.get(gen)
    hint = install_hint(gen, os_id)
    seen_by_vulkan = vulkan_vendors is not None and NVIDIA in vulkan_vendors
    if gen in ("fermi",):
        adv.append(
            (
                "warn",
                "Fermi has no Vulkan driver at all (NVIDIA 390 is long gone, NVK starts "
                "at Kepler): sdrdsp runs on the CPU",
            )
        )
        return adv
    if gen == "kepler":
        adv.append(
            (
                "warn",
                "NVIDIA's last driver for Kepler (470) is end of life and not packaged "
                "for Debian 13 or Ubuntu 26.04: only Mesa's NVK, at boot clocks. "
                "Compare it with the CPU (sdrdsp accel)",
            )
        )
    if last:
        adv.append(
            (
                "info",
                f"NVIDIA driver {last} is the last branch for {GENERATIONS[gen]}: 590 and "
                "newer do not load on this card. Debian 13's own 550 works too",
            )
        )
    if g.driver == "nvidia" and module:
        if last and module.major > last:
            adv.append(
                (
                    "fail",
                    f"NVIDIA {module.version} is loaded but supports this card only up to "
                    f"branch {last}",
                )
            )
        elif module.open and gen in LAST_BRANCH:
            adv.append(
                (
                    "fail",
                    "the NVIDIA *open* kernel modules are loaded; they need Turing or newer. "
                    f"Install the proprietary ones: {hint}",
                )
            )
        else:
            adv.append(("ok", f"NVIDIA driver {module.version} loaded"))
        if vulkan_vendors is not None and not seen_by_vulkan:
            pkg = (
                ("libnvidia-gl-" + str(last or "580")) if os_id == "ubuntu" else "nvidia-vulkan-icd"
            )
            adv.append(
                (
                    "warn",
                    f"the NVIDIA driver is loaded but Vulkan does not see the card: install {pkg}",
                )
            )
    elif g.driver == "nouveau":
        if (
            gen in ("maxwell1", "maxwell2", "pascal", "volta")
            and mesa
            and mesa < NVK_PRE_TURING_MESA
        ):
            adv.append(
                (
                    "warn",
                    f"Mesa {mesa[0]}.{mesa[1]} (Debian 13) hides {GENERATIONS[gen]} cards "
                    "from NVK (enabled from Mesa 25.1): no GPU until NVIDIA's driver is "
                    f"installed. {hint}",
                )
            )
        else:
            adv.append(
                (
                    "warn",
                    "nouveau + NVK: works, but pre-Turing cards stay at boot clocks, often "
                    f"slower than the CPU path. For full speed: {hint}",
                )
            )
    elif g.driver is None:
        adv.append(
            (
                "warn",
                f"no kernel driver bound (nouveau blacklisted, NVIDIA's not installed?): {hint}",
            )
        )
    return adv


def report(
    sysfs: Path = Path("/sys/bus/pci/devices"),
    proc_version: Path = Path("/proc/driver/nvidia/version"),
    osrel: Path = Path("/etc/os-release"),
    mesa_runner=None,
    vulkan_vendors: set[int] | None = None,
) -> dict:
    gpus = pci_gpus(sysfs)
    module = nvidia_module(proc_version)
    mesa = mesa_version(mesa_runner)
    os_id = os_release(osrel).get("ID", "")
    for g in gpus:
        g.advice = advise(g, module, mesa, os_id, vulkan_vendors)
    nv = next((g for g in gpus if g.is_nvidia), None)
    return {
        "gpus": [g.as_dict() for g in gpus],
        "nvidia_module": asdict(module) if module else None,
        "mesa": f"{mesa[0]}.{mesa[1]}" if mesa else None,
        "os": os_id,
        "install_hint": install_hint(nv.generation, os_id) if nv else "",
    }


def shell(rep: dict) -> str:
    """KEY=value lines about the first NVIDIA GPU, for scripts/01-install.sh."""
    nv = next((g for g in rep["gpus"] if g["vendor"] == f"{NVIDIA:04x}"), None)
    if nv is None:
        return "NV_PRESENT=0\n"
    mod = rep.get("nvidia_module") or {}
    vals = {
        "NV_PRESENT": "1",
        "NV_DEVICE": nv["device"],
        "NV_NAME": nv["label"],
        "NV_GENERATION": nv["generation"],
        "NV_LAST_BRANCH": str(nv["last_branch"] or ""),
        "NV_DRIVER": nv["driver"] or "",
        "NV_MODULE": mod.get("version", ""),
        "NV_MODULE_OPEN": "1" if mod.get("open") else "0",
    }
    return "".join(f"{k}={_quote(v)}\n" for k, v in vals.items())


def _quote(v: str) -> str:
    return "'" + v.replace("'", "'\\''") + "'"


def print_report(rep: dict, out=sys.stdout) -> None:
    if not rep["gpus"]:
        print("GPU:      none on the PCI bus", file=out)
    for g in rep["gpus"]:
        print(
            f"GPU:      {g['label']} at {g['slot']}, kernel driver {g['driver'] or 'none'}",
            file=out,
        )
        m = g.get("model")
        if m:
            print(
                f"          {m['cores']} cores, {m['memory']} ({m['bandwidth']:g} GB/s), {m['tdp_w']} W; "
                f"channelizer speed about {m['relative']:g}x a GTX 750",
                file=out,
            )
        for a in g["advice"]:
            print(f"          {a['level'].upper()}: {a['text']}", file=out)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    rep = report()
    if "--json" in args:
        json.dump(rep, sys.stdout, indent=2)
        print()
    elif "--shell" in args:
        sys.stdout.write(shell(rep))
    else:
        print_report(rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())

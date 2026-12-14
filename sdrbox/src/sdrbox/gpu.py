"""`sdrbox gpu`: NVIDIA GPU telemetry, health and limits (docs/nvidia.md).

    sdrbox gpu status [--json]   temperature, load, memory, power, clocks and
                                 what this card lets us cap
    sudo sdrbox gpu apply        persistence mode, and the power limit from
                                 /etc/default/sdrbox-gpu when the card allows
                                 one (sdrbox-gpu.service runs it at boot)

The same numbers feed /metrics (sdrbox_gpu_*) and the health checks. All of
it comes from nvidia-smi, which ships with NVIDIA's driver; without it (Mesa,
nouveau, no GPU) everything here is silent. Maxwell GeForce cards such as the
GTX 745 and GTX 750 report several fields as "[N/A]": no power reading, no
power limit, no clock locking. Those are left out, never guessed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

FIELDS = (
    "index",
    "name",
    "pci.bus_id",
    "driver_version",
    "pstate",
    "temperature.gpu",
    "utilization.gpu",
    "utilization.memory",
    "memory.total",
    "memory.used",
    "power.draw",
    "power.limit",
    "power.min_limit",
    "power.max_limit",
    "clocks.sm",
    "clocks.mem",
    "clocks.max.sm",
    "fan.speed",
    "persistence_mode",
)
TEMP_WARN = 83.0  # GM107 slows itself down from about 90-95 C
TEMP_FAIL = 92.0
MEM_WARN = 0.95
CONFIG = Path("/etc/default/sdrbox-gpu")

Runner = Callable[[Sequence[str], float], tuple[int, str]]


def _run(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    if shutil.which(argv[0]) is None:
        return 127, ""
    try:
        p = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return p.returncode, p.stdout + p.stderr


def _num(v: str) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def query(runner: Runner = _run, timeout: float = 5.0) -> list[dict[str, Any]]:
    """One dict per NVIDIA GPU; numbers as floats, "[N/A]" fields as None."""
    code, out = runner(
        ["nvidia-smi", f"--query-gpu={','.join(FIELDS)}", "--format=csv,noheader,nounits"],
        timeout,
    )
    if code != 0:
        return []
    gpus = []
    for line in out.splitlines():
        vals = [v.strip() for v in line.split(",")]
        if len(vals) != len(FIELDS):
            continue
        row: dict[str, Any] = {}
        for f, v in zip(FIELDS, vals, strict=True):
            if v.startswith("[") or v == "":
                row[f] = None
            elif f in ("name", "pci.bus_id", "driver_version", "pstate", "persistence_mode"):
                row[f] = v
            else:
                row[f] = _num(v)
        gpus.append(row)
    return gpus


def can_cap_power(g: dict) -> bool:
    lo, hi = g.get("power.min_limit"), g.get("power.max_limit")
    return g.get("power.limit") is not None and lo is not None and hi is not None and hi > lo


class Telemetry:
    """nvidia-smi at most every max_age seconds (it takes ~50 ms and wakes the GPU)."""

    def __init__(self, runner: Runner = _run, max_age: float = 15.0):
        self.runner = runner
        self.max_age = max_age
        self._at = -1e9
        self._gpus: list[dict] = []

    def gpus(self) -> list[dict]:
        now = time.monotonic()
        if now - self._at >= self.max_age:
            self._at = now
            self._gpus = query(self.runner)
        return self._gpus

    def health(self) -> list[tuple[str, str, str, str]]:
        """(device, check, PASS|WARN|FAIL, detail) for each problem found."""
        out = []
        for g in self.gpus():
            dev = f"gpu{int(g['index'] or 0)}"
            t = g.get("temperature.gpu")
            if t is not None and t >= TEMP_FAIL:
                out.append((dev, "temperature", "FAIL", f"{t:.0f} C: check the fan and airflow"))
            elif t is not None and t >= TEMP_WARN:
                out.append((dev, "temperature", "WARN", f"{t:.0f} C"))
            total, used = g.get("memory.total"), g.get("memory.used")
            if total and used is not None and used / total >= MEM_WARN:
                out.append(
                    (
                        dev,
                        "memory",
                        "WARN",
                        f"{used:.0f} of {total:.0f} MiB used: new receivers fall back to the CPU",
                    )
                )
        return out

    def metrics(self, add: Callable[..., None]) -> None:
        """add(name, kind, help, value, **labels), as metrics.Exposition.add."""
        series = (
            ("temperature.gpu", "sdrbox_gpu_temperature_celsius", "GPU temperature", 1),
            ("utilization.gpu", "sdrbox_gpu_utilization_ratio", "GPU busy share", 0.01),
            (
                "utilization.memory",
                "sdrbox_gpu_memory_bandwidth_ratio",
                "share of time the GPU memory was read or written",
                0.01,
            ),
            ("memory.total", "sdrbox_gpu_memory_total_bytes", "GPU memory", 2**20),
            ("memory.used", "sdrbox_gpu_memory_used_bytes", "GPU memory in use", 2**20),
            ("power.draw", "sdrbox_gpu_power_watts", "GPU power draw", 1),
            ("power.limit", "sdrbox_gpu_power_limit_watts", "GPU power limit", 1),
            ("clocks.sm", "sdrbox_gpu_clock_hertz", "GPU core clock", 1e6),
            ("clocks.mem", "sdrbox_gpu_memory_clock_hertz", "GPU memory clock", 1e6),
            ("fan.speed", "sdrbox_gpu_fan_ratio", "GPU fan speed", 0.01),
        )
        for g in self.gpus():
            gpu = str(int(g["index"] or 0))
            add(
                "sdrbox_gpu_info",
                "gauge",
                "NVIDIA GPU and driver",
                1,
                gpu=gpu,
                model=g.get("name") or "",
                driver=g.get("driver_version") or "",
            )
            ps = g.get("pstate") or ""
            if ps.startswith("P") and ps[1:].isdigit():
                add(
                    "sdrbox_gpu_pstate",
                    "gauge",
                    "performance state (0 fastest, 8 idle)",
                    int(ps[1:]),
                    gpu=gpu,
                )
            for field, name, help_, scale in series:
                v = g.get(field)
                if v is not None:
                    add(name, "gauge", help_, v * scale, gpu=gpu)


# -- capping ----------------------------------------------------------------


def read_config(path: Path = CONFIG) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def apply(
    config: dict[str, str], runner: Runner = _run, gpus: list[dict] | None = None
) -> list[str]:
    """Set persistence and the power limit. Returns one line per action."""
    gpus = query(runner) if gpus is None else gpus
    if not gpus:
        return ["no NVIDIA GPU or no nvidia-smi: nothing to do"]
    lines = []
    if config.get("SDRBOX_GPU_PERSISTENCE", "1") == "1":
        code, _ = runner(["systemctl", "cat", "nvidia-persistenced.service"], 10)
        if code == 0:
            code, out = runner(["systemctl", "enable", "--now", "nvidia-persistenced.service"], 30)
            what = "nvidia-persistenced enabled"
        else:
            code, out = runner(["nvidia-smi", "-pm", "1"], 15)
            what = "persistence mode on (nvidia-smi -pm 1)"
        lines.append(what if code == 0 else f"persistence: failed: {out.strip()[:200]}")
    watts = _num(config.get("SDRBOX_GPU_POWER_LIMIT_W", ""))
    for g in gpus:
        idx = str(int(g["index"] or 0))
        if watts is None:
            continue
        if not can_cap_power(g):
            lines.append(
                f"gpu{idx} {g.get('name')}: the card offers no power limit (Maxwell GeForce cards "
                "such as the GTX 745 and 750 don't); SDRBOX_GPU_POWER_LIMIT_W ignored"
            )
            continue
        w = min(max(watts, g["power.min_limit"]), g["power.max_limit"])
        code, out = runner(["nvidia-smi", "-i", idx, "-pl", f"{w:g}"], 15)
        lines.append(
            f"gpu{idx}: power limit {w:g} W" if code == 0 else f"gpu{idx}: -pl failed: {out[:200]}"
        )
    return lines


# -- command ----------------------------------------------------------------


def _fmt(g: dict) -> str:
    def v(field, unit="", fmt="{:.0f}"):
        x = g.get(field)
        return "n/a" if x is None else fmt.format(x) + unit

    lines = [
        f"gpu{int(g['index'] or 0)}: {g.get('name')}  driver {g.get('driver_version')}  "
        f"bus {g.get('pci.bus_id')}",
        f"  state {g.get('pstate') or 'n/a'}, {v('temperature.gpu', ' C')}, fan {v('fan.speed', '%')}",
        f"  load {v('utilization.gpu', '%')}, memory bandwidth {v('utilization.memory', '%')}",
        f"  memory {v('memory.used')} of {v('memory.total', ' MiB')}",
        f"  clocks core {v('clocks.sm')} of {v('clocks.max.sm', ' MHz')}, memory {v('clocks.mem', ' MHz')}",
        f"  power {v('power.draw', ' W', '{:.1f}')}, limit {v('power.limit', ' W')}"
        + ("" if can_cap_power(g) else " (cannot be changed on this card)"),
        f"  persistence {g.get('persistence_mode') or 'n/a'}",
    ]
    return "\n".join(lines)


def cmd_status(args, out) -> int:
    gpus = query()
    if args.json:
        out.write(json.dumps({"gpus": gpus}, indent=2) + "\n")
        return 0
    if not gpus:
        out.write(
            "No NVIDIA GPU reachable through nvidia-smi (no card, Mesa/nouveau, or the driver "
            "is not installed). `sdrdsp accel` shows what Vulkan sees.\n"
        )
        return 0
    out.write("\n".join(_fmt(g) for g in gpus) + "\n")
    return 0


def cmd_apply(args, out) -> int:
    lines = apply(read_config(Path(args.config)))
    out.write("\n".join(lines) + "\n")
    return 1 if any("failed" in line for line in lines) else 0


def add_commands(sub) -> None:
    p = sub.add_parser("gpu", help="NVIDIA GPU: status, persistence and power limit")
    psub = p.add_subparsers(dest="gpu_command", required=True)
    s = psub.add_parser("status", help="temperature, load, memory, power, clocks")
    s.add_argument("--json", action="store_true")
    s.set_defaults(func=cmd_status)
    a = psub.add_parser("apply", help="persistence mode and power limit (root)")
    a.add_argument("--config", default=str(CONFIG))
    a.set_defaults(func=cmd_apply)

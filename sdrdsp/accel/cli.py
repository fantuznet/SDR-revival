"""`sdrdsp accel`: what GPU acceleration this machine has, checked for real.

    sdrdsp accel            devices, the one auto mode would use, and a check
                            that the GPU channelizer matches the CPU one
    sdrdsp accel --json     the same for scripts (sdrbox doctor)
    sdrdsp accel --sweep    GPU vs CPU channelizer speed for 8 to 64 channels

It also names the GPU on the PCI bus, the kernel driver bound to it and,
for NVIDIA cards, the last driver branch that supports them (sdrdsp.gpuinfo).

Exit code 0 when the selected mode works (CPU fallback counts as working:
the receivers run either way), 1 when --require-gpu is given and no GPU passed.
"""

from __future__ import annotations

import json
import sys
import time

import numpy as np

from . import probe, resolve_mode
from .engine import CpuBackend, Engine
from .plan import ChannelSpec, FastConvPlan

TOLERANCE = 1e-4  # max |GPU - CPU| on unit-level signals


def check(rate: float = 10e6, channels: int = 8, batches: int = 4) -> dict:
    """Run CPU and GPU channelizers on the same noise + tones; compare and time them."""
    from .vulkan import VulkanBackend, VulkanError, plan_memory

    offs = np.linspace(-0.4, 0.4, channels) * rate
    plan = FastConvPlan(rate, [ChannelSpec(o + 1234.5, 48000, 10.4e3) for o in offs])
    rng = np.random.default_rng(7)
    n = plan.batch_samples * batches
    x = (0.1 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))).astype(np.complex64)
    t = np.arange(n)
    for o in offs:
        x += (0.3 * np.exp(2j * np.pi * (o + 2000) * t / rate)).astype(np.complex64)
    res = {
        "plan": plan.describe(),
        "samples": n,
        "rate": rate,
        "channels": channels,
        "gpu_memory": plan_memory(plan),
    }

    def run(backend):
        eng = Engine(plan, backend, fallback=False)
        outs = []
        t0 = time.perf_counter()
        for i in range(batches):
            outs.append(eng.process(x[i * plan.batch_samples : (i + 1) * plan.batch_samples]))
        dt = time.perf_counter() - t0
        eng.close()
        return [np.concatenate(c) for c in zip(*outs, strict=True)], dt

    cpu, dt_cpu = run(CpuBackend(plan))
    res["cpu_realtime"] = round(n / rate / dt_cpu, 2)
    try:
        gpu, dt_gpu = run(VulkanBackend(plan))
    except VulkanError as e:
        res["gpu_error"] = str(e)
        return res
    err = max(float(np.abs(a - b).max()) for a, b in zip(cpu, gpu, strict=True))
    res.update(gpu_realtime=round(n / rate / dt_gpu, 2), max_error=err, gpu_ok=err < TOLERANCE)
    return res


SWEEP = (8, 16, 32, 64)


def cmd_accel(args) -> int:
    from .. import gpuinfo

    mode = resolve_mode(args.mode)
    info = probe(refresh=True)
    info["mode"] = mode
    vendors = {d.get("vendor_id") for d in info.get("devices") or [] if d.get("type") != "cpu"}
    info["hardware"] = gpuinfo.report(vulkan_vendors=vendors if info.get("library") else None)
    if info.get("selected") and not args.no_check:
        info["check"] = check(channels=args.channels)
        if args.sweep:
            info["sweep"] = [check(channels=c) for c in SWEEP]
    gpu_ok = bool(info.get("check", {}).get("gpu_ok"))
    if mode == "off":
        use = "GNU Radio per-channel filters (accel off)"
    elif mode == "cpu":
        use = "numpy FFT channelizer on the CPU"
    elif info.get("selected") and (gpu_ok or args.no_check):
        use = f"Vulkan on {info['selected']['name']}"
    else:
        use = (
            "numpy FFT channelizer on the CPU"
            if mode == "vulkan"
            else "GNU Radio per-channel filters"
        )
    info["multi_channel"] = use
    if args.json:
        json.dump(info, sys.stdout, indent=2)
        print()
    else:
        print(f"Library:  {info.get('library') or 'not installed (apt install sdrdsp-vulkan)'}")
        devs = info.get("devices") or []
        if not devs:
            print("Devices:  none")
        for d in devs:
            soft = (
                "  (software, used only with SDRDSP_VULKAN_SOFTWARE=1)"
                if d["type"] == "cpu"
                else ""
            )
            mem = f", {d['vram'] / 2**20:.0f} MiB" if d.get("vram") else ""
            drv = f", driver {d['driver_version']}" if d.get("driver_version") else ""
            print(
                f"Device {d['index']}: {d['name']}  [{d['type']}, Vulkan {d['api']}{drv}{mem}]{soft}"
            )
        gpuinfo.print_report(info["hardware"])
        if info.get("error"):
            print(f"GPU:      not used: {info['error']}")
        c = info.get("check")
        if c:
            print(f"Check:    {c['plan']}")
            if "gpu_error" in c:
                print(f"          GPU failed: {c['gpu_error']}")
            else:
                verdict = "matches the CPU" if c["gpu_ok"] else "DOES NOT match the CPU"
                print(f"          GPU {verdict} (max error {c['max_error']:.2e})")
                print(
                    f"          speed: GPU {c['gpu_realtime']}x realtime, CPU {c['cpu_realtime']}x "
                    f"(10 MS/s, {c['channels']} channels, {c['gpu_memory'] / 2**20:.0f} MiB on the GPU)"
                )
        if info.get("sweep"):
            print("Sweep:    channels  GPU x realtime  CPU x realtime  GPU MiB")
            for c in info["sweep"]:
                g = c.get("gpu_realtime", "failed")
                print(
                    f"          {c['channels']:>8}  {g!s:>14}  {c['cpu_realtime']!s:>14}"
                    f"  {c['gpu_memory'] / 2**20:>7.0f}"
                )
        print(f"Mode:     {mode} -> multi-channel receivers use {use}")
    if args.require_gpu and not gpu_ok:
        return 1
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("accel", help="GPU (Vulkan) acceleration: devices, check, speed")
    p.add_argument(
        "--mode",
        choices=["auto", "vulkan", "cpu", "off"],
        help="mode to report (default: $SDRDSP_ACCEL or auto)",
    )
    p.add_argument("--json", action="store_true")
    p.add_argument(
        "--no-check", action="store_true", help="only list devices, run nothing on the GPU"
    )
    p.add_argument("--channels", type=int, default=8)
    p.add_argument(
        "--sweep",
        action="store_true",
        help=f"also time {', '.join(map(str, SWEEP))} channels (GPU vs CPU, memory per plan)",
    )
    p.add_argument(
        "--require-gpu", action="store_true", help="exit 1 unless a GPU passed the check"
    )
    p.set_defaults(fn=lambda a: sys.exit(cmd_accel(a)))

"""Optional GPU acceleration for sdrdsp, with automatic CPU fallback.

    mode     where the multi-channel channelizer runs
    auto     CUDA (only when CuPy is installed and its check passes), else a
             Vulkan GPU if one works; else the numpy channelizer for receivers
             with many channels (AUTO_CPU_CHANNELS), per-channel filters for
             the rest (default)
    cuda     NVIDIA GPU through CuPy/cuFFT, else the numpy channelizer
    vulkan   Vulkan GPU, else the numpy channelizer (says why)
    cpu      numpy fast-convolution channelizer (no GPU)
    off      GNU Radio's per-channel filters, as before

Choose with --accel, `accel = "..."` in receivers.toml or $SDRDSP_ACCEL.
`sdrdsp accel` shows what this machine has. docs/gpu.md explains it all.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .engine import CpuBackend, CudaBackend, Engine
from .plan import ChannelSpec, FastConvPlan

MODES = ("auto", "cuda", "vulkan", "cpu", "off")
# Without a GPU, `auto` shares one CPU channelizer from this many channels on
# a receiver: below it GNU Radio's per-channel filters (one core each, in
# parallel) are as fast or faster; above it they fall behind, because every
# channel filters the full rate and the FFT costs the same for 1 or 100
# channels (docs/benchmarks.md). $SDRDSP_FASTCONV_MIN overrides it.
AUTO_CPU_CHANNELS = 12
PROBE_TIMEOUT = 20
_probe_cache: dict | None = None
_cuda_cache: dict | None = None

__all__ = [
    "AUTO_CPU_CHANNELS",
    "MODES",
    "ChannelSpec",
    "CpuBackend",
    "CudaBackend",
    "Engine",
    "FastConvPlan",
    "make_engine",
    "probe",
    "resolve_mode",
    "use_fastconv",
]


def resolve_mode(mode: str | None = None) -> str:
    m = (mode or os.environ.get("SDRDSP_ACCEL") or "auto").strip().lower()
    if m not in MODES:
        raise ValueError(f"accel mode {m!r}: use one of {', '.join(MODES)}")
    return m


def probe(refresh: bool = False, timeout: float = PROBE_TIMEOUT) -> dict:
    """Ask a child process what Vulkan offers (cached per process)."""
    global _probe_cache
    if _probe_cache is not None and not refresh:
        return _probe_cache
    from .vulkan import library_path

    lib = library_path()
    if lib is None or not lib.exists():
        # Nothing to probe: skip starting a child process (waterfalls ask often).
        _probe_cache = {
            "library": None,
            "devices": [],
            "selected": None,
            "error": "libsdrdsp-vk.so not installed (apt install sdrdsp-vulkan)",
        }
        return _probe_cache
    env = dict(os.environ)
    root = str(Path(__file__).resolve().parents[2])
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        r = subprocess.run(
            [sys.executable, "-m", "sdrdsp.accel.probe"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        if r.returncode != 0:
            tail = (r.stderr.strip().splitlines() or [f"exit code {r.returncode}"])[-1]
            res = {"devices": [], "selected": None, "error": f"Vulkan probe crashed: {tail}"}
        else:
            res = json.loads(r.stdout)
    except subprocess.TimeoutExpired:
        res = {
            "devices": [],
            "selected": None,
            "error": f"Vulkan probe did not finish in {timeout:g} s (driver hang?)",
        }
    except (OSError, ValueError) as e:
        res = {"devices": [], "selected": None, "error": f"Vulkan probe failed: {e}"}
    _probe_cache = res
    return res


def probe_cuda(refresh: bool = False) -> dict:
    """CUDA via CuPy, checked in a child process (cached). No CuPy, no process."""
    global _cuda_cache
    if _cuda_cache is None or refresh:
        from ..hostcaps import cuda

        _cuda_cache = cuda()
    return _cuda_cache


def gpu_available() -> bool:
    return probe().get("selected") is not None or bool(probe_cuda().get("available"))


def use_fastconv(mode: str, nchannels: int) -> bool:
    """Should a receiver with this many channels use the shared channelizer?"""
    mode = resolve_mode(mode)
    if mode == "off":
        return False
    if mode in ("cpu", "vulkan", "cuda"):
        return True
    if nchannels < 2:
        return False
    return nchannels >= auto_cpu_channels() or gpu_available()


def auto_cpu_channels() -> int:
    env = os.environ.get("SDRDSP_FASTCONV_MIN", "").strip()
    return max(2, int(env)) if env else AUTO_CPU_CHANNELS


def make_engine(plan: FastConvPlan, mode: str = "auto") -> Engine:
    """An Engine on the GPU when mode allows and one works, else on the CPU."""
    mode = resolve_mode(mode)
    reason = None
    if mode in ("auto", "cuda"):
        info = probe_cuda()
        if info.get("available"):
            from .engine import CudaBackend

            try:
                return Engine(plan, CudaBackend(plan))
            except Exception as e:  # any CuPy/driver error: fall through to Vulkan/CPU
                reason = f"CUDA: {e}"
        else:
            reason = f"CUDA: {info.get('error') or 'not available'}"
        if mode == "cuda":
            print(f"sdrdsp: CUDA unavailable ({reason}); channelizer on the CPU", file=sys.stderr)
    if mode in ("auto", "vulkan"):
        info = probe()
        if info.get("selected"):
            from .vulkan import VulkanBackend, VulkanError

            try:
                return Engine(plan, VulkanBackend(plan))
            except VulkanError as e:
                reason = str(e)
        else:
            reason = info.get("error") or "no Vulkan device"
        if mode == "vulkan":
            print(f"sdrdsp: Vulkan unavailable ({reason}); channelizer on the CPU", file=sys.stderr)
    eng = Engine(plan, CpuBackend(plan))
    eng.failure = reason
    return eng

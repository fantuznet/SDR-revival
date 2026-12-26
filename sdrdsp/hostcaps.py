"""What this computer's CPU and GPU can do for DSP, found at run time.

Nothing here is assumed at build time: the same packages run on a Pi 3
(Cortex-A53, NEON), an old Core i5 without AVX and a new PC with AVX-512, so
every fast path is picked when the program starts and every one has a plain
fallback. This module only looks; it never needs a feature to be present.

    cpu_report()    model, x86-64 level or Arm features, SIMD flags
    numpy_simd()    what numpy dispatches to on this CPU
    opencl()        OpenCL platforms and devices (reported, not used for DSP)
    cuda()          CUDA through CuPy, when installed (optional channelizer)
    report()        all of it, plus VOLK and Vulkan, with advice

`sdrdsp cpu` prints it; `sdrbox doctor` includes it. docs/acceleration.md
explains what each line means and what uses it.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import importlib.util
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from . import procio

# x86-64 micro-architecture levels (the psABI levels compilers target),
# as Linux names the flags in /proc/cpuinfo (sse3 = "pni", lzcnt = "abm").
X86_LEVELS = (
    ("x86-64-v2", ("cx16", "lahf_lm", "popcnt", "pni", "sse4_1", "sse4_2", "ssse3")),
    ("x86-64-v3", ("avx", "avx2", "bmi1", "bmi2", "f16c", "fma", "abm", "movbe", "xsave")),
    ("x86-64-v4", ("avx512f", "avx512bw", "avx512cd", "avx512dq", "avx512vl")),
)
# The flags worth showing, oldest first. Linux spells SSE3 "pni".
X86_SIMD = (
    ("sse2", "sse2"),
    ("pni", "sse3"),
    ("ssse3", "ssse3"),
    ("sse4_1", "sse4.1"),
    ("sse4_2", "sse4.2"),
    ("avx", "avx"),
    ("fma", "fma"),
    ("avx2", "avx2"),
    ("avx512f", "avx512f"),
    ("avx512bw", "avx512bw"),
    ("avx512vl", "avx512vl"),
    ("avx512_vnni", "avx512vnni"),
    ("avx512_fp16", "avx512fp16"),
)
# Arm: 64-bit kernels say "asimd" (NEON is mandatory there), 32-bit say "neon".
ARM_SIMD = (
    ("neon", "neon"),
    ("asimd", "neon/asimd"),
    ("fphp", "fp16"),
    ("asimdhp", "asimd-fp16"),
    ("asimddp", "dotprod"),
    ("i8mm", "i8mm"),
    ("sve", "sve"),
    ("sve2", "sve2"),
)
ARM_PARTS = {
    "0xb76": "ARM1176 (Pi 1/Zero)",
    "0xc07": "Cortex-A7 (Pi 2)",
    "0xd03": "Cortex-A53 (Pi 3, Pi Zero 2)",
    "0xd08": "Cortex-A72 (Pi 4)",
    "0xd0b": "Cortex-A76 (Pi 5)",
    "0xd0c": "Neoverse-N1",
    "0xd40": "Neoverse-V1",
    "0xd49": "Neoverse-N2",
    "0xd4f": "Neoverse-V2",
}
# How numpy spells the flags. It asks the CPU itself, so this works on Windows too.
NUMPY_FLAGS = {
    "SSE3": "pni",
    "SSE41": "sse4_1",
    "SSE42": "sse4_2",
    "FMA3": "fma",
    "LAHF": "lahf_lm",
    "BMI": "bmi1",
    "LZCNT": "abm",
    "AVX512VNNI": "avx512_vnni",
    "AVX512FP16": "avx512_fp16",
}
CHILD_TIMEOUT = 20.0


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return ""


def parse_cpuinfo(text: str) -> dict:
    """Model name, flags and Arm part numbers from /proc/cpuinfo text."""
    model = ""
    flags: set[str] = set()
    parts: set[str] = set()
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if not sep:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key in ("model name", "cpu model") and not model:
            model = value
        elif key in ("flags", "features"):
            flags.update(value.split())
        elif key == "cpu part":
            parts.add(value.lower())
    return {"model": model, "flags": flags, "parts": parts}


def x86_level(flags: set[str]) -> str:
    """The highest x86-64 level whose flags are all present (v1 = SSE2 only)."""
    level = "x86-64-v1" if "sse2" in flags else "x86 (no SSE2)"
    for name, need in X86_LEVELS:
        if all(f in flags for f in need):
            level = name
        else:
            break
    return level


def cpu_report(
    cpuinfo: str | None = None, machine: str | None = None, model_file: Path | None = None
) -> dict:
    """The CPU, its SIMD features and the family they put it in."""
    text = _read(Path("/proc/cpuinfo")) if cpuinfo is None else cpuinfo
    machine = (machine or platform.machine()).lower()  # Windows writes AMD64
    info = parse_cpuinfo(text)
    flags = info["flags"]
    if not flags and cpuinfo is None:
        flags = {NUMPY_FLAGS.get(f, f.lower()) for f in _numpy_flags()}
        if "avx" in flags:
            flags.add("xsave")  # AVX needs it, but numpy does not list it
    out: dict = {"arch": machine, "cores": _cores()}
    if machine in ("x86_64", "amd64", "i686", "i386"):
        out["family"] = "x86"
        out["level"] = x86_level(flags)
        out["simd"] = [label for flag, label in X86_SIMD if flag in flags]
        out["model"] = info["model"] or platform.processor() or machine
    elif machine.startswith(("arm", "aarch64")):
        out["family"] = "arm"
        simd = [label for flag, label in ARM_SIMD if flag in flags]
        # A 64-bit Arm CPU always has Advanced SIMD; some kernels do not list it.
        if machine == "aarch64" and "neon/asimd" not in simd:
            simd.insert(0, "neon/asimd")
        out["simd"] = simd
        out["level"] = "armv8-a" if machine == "aarch64" else "armv7 32-bit"
        names = [ARM_PARTS.get(p, p) for p in sorted(info["parts"])]
        out["model"] = info["model"] or ", ".join(names) or machine
        board = _read(model_file or Path("/proc/device-tree/model")).strip("\x00\n ")
        if board:
            out["board"] = board
    else:
        out["family"] = machine
        out["level"] = machine
        out["simd"] = sorted(flags)[:12]
        out["model"] = info["model"] or machine
    return out


def _cores() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def _numpy_core():
    for name in ("numpy._core._multiarray_umath", "numpy.core._multiarray_umath"):
        try:
            return __import__(name, fromlist=["_"])
        except ImportError:
            continue
    return None


def _numpy_flags() -> list[str]:
    features = getattr(_numpy_core(), "__cpu_features__", {}) or {}
    return [name for name, there in features.items() if there]


def numpy_simd() -> dict:
    """numpy's compiled-in baseline and the extra targets it dispatches to here."""
    import numpy as np

    out: dict = {"version": np.__version__}
    mod = _numpy_core()
    if mod is None:
        return out
    feats = getattr(mod, "__cpu_features__", {}) or {}
    out["baseline"] = list(getattr(mod, "__cpu_baseline__", []) or [])
    dispatch = list(getattr(mod, "__cpu_dispatch__", []) or [])
    out["dispatch_used"] = [d for d in dispatch if feats.get(d)]
    out["dispatch_missing"] = [d for d in dispatch if not feats.get(d)]
    return out


def scipy_fft() -> dict:
    try:
        import scipy
        import scipy.fft
    except ImportError:
        return {"available": False, "note": "numpy.fft (no scipy): slower, double precision"}
    return {"available": True, "version": scipy.__version__}


def _child(code: str, timeout: float = CHILD_TIMEOUT) -> dict:
    """Run a probe in a child process: a broken driver can crash or hang it, not us."""
    try:
        r = procio.run_bounded([sys.executable, "-c", code], timeout=timeout)
    except subprocess.TimeoutExpired:
        return {
            "available": False,
            "error": f"probe did not finish in {timeout:g} s (driver hang?)",
        }
    except OSError as e:
        return {"available": False, "error": str(e)}
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or [f"exit code {r.returncode}"])[-1]
        return {"available": False, "error": f"probe crashed: {tail}"}
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"available": False, "error": "probe printed no answer"}


_OPENCL_PROBE = r"""
import ctypes, ctypes.util, json
name = ctypes.util.find_library("OpenCL")
if not name:
    print(json.dumps({"available": False, "error": "no OpenCL loader (libOpenCL.so)"})); raise SystemExit
cl = ctypes.CDLL(name)
n = ctypes.c_uint(0)
if cl.clGetPlatformIDs(0, None, ctypes.byref(n)) != 0 or n.value == 0:
    print(json.dumps({"available": False, "error": "OpenCL loader present, no driver (ICD) installed"})); raise SystemExit
ids = (ctypes.c_void_p * n.value)()
cl.clGetPlatformIDs(n.value, ids, None)
def text(fn, obj, what):
    size = ctypes.c_size_t(0)
    fn(ctypes.c_void_p(obj), what, 0, None, ctypes.byref(size))
    buf = ctypes.create_string_buffer(size.value or 1)
    fn(ctypes.c_void_p(obj), what, size.value, buf, None)
    return buf.value.decode(errors="replace").strip()
CL_PLATFORM_NAME, CL_DEVICE_NAME, CL_DEVICE_TYPE_ALL = 0x0902, 0x102B, 0xFFFFFFFF
plats = []
for p in ids:
    nd = ctypes.c_uint(0)
    devs = []
    if cl.clGetDeviceIDs(ctypes.c_void_p(p), ctypes.c_ulonglong(CL_DEVICE_TYPE_ALL), 0, None, ctypes.byref(nd)) == 0 and nd.value:
        d = (ctypes.c_void_p * nd.value)()
        cl.clGetDeviceIDs(ctypes.c_void_p(p), ctypes.c_ulonglong(CL_DEVICE_TYPE_ALL), nd.value, d, None)
        devs = [text(cl.clGetDeviceInfo, x, CL_DEVICE_NAME) for x in d]
    plats.append({"platform": text(cl.clGetPlatformInfo, p, CL_PLATFORM_NAME), "devices": devs})
print(json.dumps({"available": True, "platforms": plats}))
"""


def opencl(timeout: float = CHILD_TIMEOUT) -> dict:
    """OpenCL platforms and devices. Shown for information: sdrdsp's GPU path is Vulkan."""
    if not ctypes.util.find_library("OpenCL"):
        return {"available": False, "error": "no OpenCL loader (libOpenCL.so)"}
    return _child(_OPENCL_PROBE, timeout)


_CUDA_PROBE = r"""
import json
import cupy as cp
n = cp.cuda.runtime.getDeviceCount()
p = cp.cuda.runtime.getDeviceProperties(0)
name = p["name"].decode() if isinstance(p["name"], bytes) else str(p["name"])
x = cp.exp(2j * cp.pi * 0.125 * cp.arange(4096)).astype(cp.complex64)
peak = int(cp.argmax(cp.abs(cp.fft.fft(x))).get())
free, total = cp.cuda.runtime.memGetInfo()
print(json.dumps({"available": peak == 512, "devices": n, "name": name,
    "compute_capability": f"{p['major']}.{p['minor']}", "vram": int(total), "free": int(free),
    "cupy": cp.__version__, "runtime": cp.cuda.runtime.runtimeGetVersion(),
    "error": None if peak == 512 else "cuFFT test gave a wrong answer"}))
"""


def cuda(timeout: float = CHILD_TIMEOUT) -> dict:
    """CUDA through CuPy: optional, never shipped in the images (docs/acceleration.md)."""
    if os.environ.get("SDRDSP_CUDA", "").strip() == "0":
        return {"available": False, "error": "turned off (SDRDSP_CUDA=0)"}
    if importlib.util.find_spec("cupy") is None:
        return {"available": False, "error": "CuPy not installed (optional: docs/acceleration.md)"}
    return _child(_CUDA_PROBE, timeout)


def advice(rep: dict) -> list[str]:
    """Short, actionable lines from a report."""
    tips = []
    cpu = rep.get("cpu", {})
    volk = rep.get("volk", {})
    if volk.get("installed") and not volk.get("profiled"):
        tips.append(
            "VOLK is not profiled for this CPU yet: GNU Radio uses generic choices. "
            + (
                "Once, while no radio runs: sdrdsp volk profile"
                if sys.platform == "win32"
                else "It runs by itself at boot (sdrdsp-volk.service); now: sudo sdrdsp volk profile"
            )
        )
    if cpu.get("family") == "x86" and cpu.get("level") in ("x86-64-v1", "x86-64-v2"):
        tips.append(
            f"{cpu['level']} CPU (no AVX2/FMA): fine for a few receivers; for many channels "
            "the shared channelizer (--accel cpu, or a Vulkan GPU) saves the most"
        )
    if cpu.get("family") == "arm" and "Cortex-A53" in cpu.get("model", ""):
        tips.append(
            "Cortex-A53 (Pi 3 class): best as a remote receiver or 1-2 narrow decoders; "
            "keep wide multi-channel DSP on the PC"
        )
    np_ = rep.get("numpy", {})
    if (
        cpu.get("family") == "x86"
        and "AVX2" in np_.get("dispatch_missing", [])
        and ("avx2" in cpu.get("simd", []))
    ):
        tips.append("numpy does not use AVX2 here although the CPU has it (old numpy build?)")
    gpu = rep.get("gpu", {})
    vk = gpu.get("vulkan") or {}
    if not vk.get("selected") and not (gpu.get("cuda") or {}).get("available"):
        tips.append(
            "No GPU in use: multi-channel receivers run on the CPU (auto picks the fastest CPU path)"
        )
    return tips


def report(gpu: bool = True) -> dict:
    """Everything above, plus VOLK and Vulkan, as one JSON-able dict."""
    from . import volk

    rep: dict = {"cpu": cpu_report(), "numpy": numpy_simd(), "scipy_fft": scipy_fft()}
    rep["volk"] = volk.status()
    if gpu:
        from .accel import probe

        vk = probe()
        rep["gpu"] = {
            "vulkan": {
                "selected": (vk.get("selected") or {}).get("name"),
                "devices": [d.get("name") for d in vk.get("devices") or []],
                "error": vk.get("error"),
            },
            "cuda": cuda(),
            "opencl": opencl(),
        }
    rep["advice"] = advice(rep)
    return rep


def print_report(rep: dict, out=None) -> None:
    out = out or sys.stdout
    cpu = rep["cpu"]
    w = lambda s: print(s, file=out)  # noqa: E731
    w(f"CPU:      {cpu['model']}  ({cpu['arch']}, {cpu['cores']} cores usable)")
    if cpu.get("board"):
        w(f"Board:    {cpu['board']}")
    w(f"Level:    {cpu['level']}")
    w(f"SIMD:     {', '.join(cpu['simd']) or 'none found'}")
    np_ = rep.get("numpy", {})
    if np_:
        used = ", ".join(np_.get("dispatch_used", [])) or "baseline only"
        w(
            f"numpy:    {np_.get('version')} (baseline {' '.join(np_.get('baseline', [])) or '?'}; uses {used})"
        )
    sf = rep.get("scipy_fft", {})
    w(f"FFT:      {'scipy.fft ' + sf['version'] if sf.get('available') else sf.get('note')}")
    v = rep.get("volk", {})
    if not v.get("installed"):
        w("VOLK:     not installed (GNU Radio pulls it in: apt install gnuradio)")
    else:
        prof = (
            f"profiled {v.get('info', {}).get('date', '')} ({v.get('config')})"
            if v.get("profiled")
            else "NOT profiled for this CPU"
        )
        w(f"VOLK:     {v.get('version') or ''} machine {v.get('machine') or '?'}, {prof}")
    g = rep.get("gpu")
    if g:
        vk = g["vulkan"]
        w(f"Vulkan:   {vk['selected'] or 'not used: ' + str(vk.get('error') or 'no GPU')}")
        c = g["cuda"]
        if c.get("available"):
            w(
                f"CUDA:     {c['name']} (compute {c['compute_capability']}, "
                f"{c['vram'] / 2**20:.0f} MiB, CuPy {c['cupy']})"
            )
        else:
            w(f"CUDA:     not used: {c.get('error')}")
        o = g["opencl"]
        if o.get("available"):
            devs = "; ".join(
                f"{p['platform']}: {', '.join(p['devices']) or 'no devices'}"
                for p in o["platforms"]
            )
            w(f"OpenCL:   {devs} (information only)")
        else:
            w(f"OpenCL:   {o.get('error')}")
    for tip in rep.get("advice", []):
        w(f"Advice:   {tip}")


def cmd_cpu(args) -> int:
    rep = report(gpu=not args.no_gpu)
    if args.json:
        json.dump(rep, sys.stdout, indent=2, default=sorted)
        print()
    else:
        print_report(rep)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("cpu", help="CPU SIMD, numpy, VOLK and GPU features this machine offers")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-gpu", action="store_true", help="skip the GPU probes (fast)")
    p.set_defaults(fn=lambda a: sys.exit(cmd_cpu(a)))

"""ctypes binding to libsdrdsp-vk.so (native/vulkan, package sdrdsp-vulkan).

The library is looked for in $SDRDSP_VK_LIB, /usr/lib/sdrdsp (the package),
then native/vulkan/build in a source checkout. Device choice follows
$SDRDSP_VULKAN_DEVICE (index from `sdrdsp accel`), and software renderers
such as lavapipe are only used with SDRDSP_VULKAN_SOFTWARE=1 (tests, CI).
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path

import numpy as np

from .plan import FastConvPlan

ABI = 1
TIMEOUT_MS = 5000
SEARCH = [
    Path("/usr/lib/sdrdsp/libsdrdsp-vk.so"),
    Path(__file__).resolve().parents[2] / "native/vulkan/build/libsdrdsp-vk.so",
]


class VulkanError(RuntimeError):
    pass


_lib = None


def library_path() -> Path | None:
    env = os.environ.get("SDRDSP_VK_LIB")
    if env:
        return Path(env)
    return next((p for p in SEARCH if p.exists()), None)


def load():
    """Load and type the library (once); raise VulkanError when unavailable."""
    global _lib
    if _lib is not None:
        return _lib
    path = library_path()
    if path is None:
        raise VulkanError("libsdrdsp-vk.so not installed (apt install sdrdsp-vulkan)")
    try:
        lib = ctypes.CDLL(str(path))
    except OSError as e:
        raise VulkanError(f"cannot load {path}: {e} (is libvulkan1 installed?)") from e
    P, N, C = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
    sig = {
        "sdrvk_abi": (N, []),
        "sdrvk_last_error": (C, []),
        "sdrvk_list": (N, [C, N]),
        "sdrvk_open": (P, [N, N]),
        "sdrvk_info": (N, [P, C, N]),
        "sdrvk_close": (None, [P]),
        "sdrvk_chan_new": (P, [P, N, N, N, N, P, P, P]),
        "sdrvk_psd_new": (P, [P, N, N, N, P]),
        "sdrvk_run": (N, [P, P, P, N]),
        "sdrvk_plan_free": (None, [P]),
    }
    for name, (res, args) in sig.items():
        f = getattr(lib, name)
        f.restype, f.argtypes = res, args
    if lib.sdrvk_abi() != ABI:
        raise VulkanError(
            f"{path} has ABI {lib.sdrvk_abi()}, sdrdsp needs {ABI}: reinstall sdrdsp-vulkan"
        )
    _lib = lib
    return lib


def last_error() -> str:
    return (load().sdrvk_last_error() or b"").decode(errors="replace")


def list_devices() -> list[dict]:
    lib = load()
    buf = ctypes.create_string_buffer(8192)
    if lib.sdrvk_list(buf, len(buf)) < 0:
        raise VulkanError(last_error())
    out = []
    for line in buf.value.decode(errors="replace").splitlines():
        idx, kind, name, api, driver, compute = line.split("\t")
        out.append(
            {
                "index": int(idx),
                "type": kind,
                "name": name,
                "api": api,
                "driver": int(driver),
                "compute": compute == "compute",
            }
        )
    return out


def software_allowed() -> bool:
    return os.environ.get("SDRDSP_VULKAN_SOFTWARE", "") in ("1", "yes", "true")


class Context:
    """An open Vulkan device. Plans made from it share its queue."""

    def __init__(self, index: int | None = None, allow_software: bool | None = None):
        lib = load()
        if index is None:
            env = os.environ.get("SDRDSP_VULKAN_DEVICE", "")
            index = int(env) if env.strip() else -1
        soft = software_allowed() if allow_software is None else allow_software
        self.lib = lib
        self.ptr = lib.sdrvk_open(index, int(soft))
        if not self.ptr:
            raise VulkanError(last_error())
        buf = ctypes.create_string_buffer(1024)
        lib.sdrvk_info(self.ptr, buf, len(buf))
        kind, name, api, driver, maxbuf = buf.value.decode(errors="replace").split("\t")
        self.info = {
            "type": kind,
            "name": name,
            "api": api,
            "driver": int(driver),
            "max_buffer": int(maxbuf),
        }

    @property
    def label(self) -> str:
        return f"{self.info['name']} ({self.info['type']}, Vulkan {self.info['api']})"

    def close(self) -> None:
        if getattr(self, "ptr", None):
            self.lib.sdrvk_close(self.ptr)
            self.ptr = None

    def __del__(self):
        self.close()


def _ptr(a: np.ndarray):
    return a.ctypes.data_as(ctypes.c_void_p)


class VulkanBackend:
    """FastConvPlan on the GPU: one submission per batch of plan.blocks blocks."""

    def __init__(self, plan: FastConvPlan, ctx: Context | None = None):
        self.plan = plan
        self.ctx = ctx or Context()
        self.name = f"vulkan: {self.ctx.label}"
        chans = plan.channels
        k = np.array([c.k for c in chans], dtype=np.int32)
        lm = np.array([c.log2m for c in chans], dtype=np.int32)
        h = np.ascontiguousarray(np.concatenate([c.h for c in chans]).astype(np.complex64))
        self.ptr = self.ctx.lib.sdrvk_chan_new(
            self.ctx.ptr,
            plan.n.bit_length() - 1,
            plan.blocks,
            plan.hop,
            len(chans),
            _ptr(k),
            _ptr(lm),
            _ptr(h),
        )
        if not self.ptr:
            raise VulkanError(last_error())
        self.inbuf = np.zeros(plan.overlap + plan.blocks * plan.hop, dtype=np.complex64)
        self.msum = sum(c.m for c in chans)
        self.outbuf = np.zeros(plan.blocks * self.msum, dtype=np.complex64)

    def run(self, stream: np.ndarray, nb: int) -> list[np.ndarray]:
        if not self.ptr:
            raise VulkanError("plan closed")
        n = len(stream)
        self.inbuf[:n] = stream
        self.inbuf[n:] = 0
        r = self.ctx.lib.sdrvk_run(self.ptr, _ptr(self.inbuf), _ptr(self.outbuf), TIMEOUT_MS)
        if r != 0:
            raise VulkanError(last_error())
        if not np.isfinite(self.outbuf[:64]).all():
            raise VulkanError("GPU returned non-finite samples")
        out, off, B = [], 0, self.plan.blocks
        for c in self.plan.channels:
            out.append(self.outbuf[B * off : B * (off + c.m)].reshape(B, c.m)[:nb].copy())
            off += c.m
        return out

    def close(self) -> None:
        if getattr(self, "ptr", None):
            self.ctx.lib.sdrvk_plan_free(self.ptr)
            self.ptr = None


class Spectrum:
    """Averaged power spectra on the GPU: rows x frames FFTs of n points."""

    def __init__(
        self, n: int, rows: int, frames: int, window: np.ndarray, ctx: Context | None = None
    ):
        self.ctx = ctx or Context()
        self.n, self.rows, self.frames = n, rows, frames
        w = np.ascontiguousarray(window, dtype=np.float32)
        self.ptr = self.ctx.lib.sdrvk_psd_new(
            self.ctx.ptr, n.bit_length() - 1, rows, frames, _ptr(w)
        )
        if not self.ptr:
            raise VulkanError(last_error())

    def run(self, frames: np.ndarray) -> np.ndarray:
        """frames: (rows*frames, n) complex64 -> (rows, n) summed |FFT|², FFT order."""
        x = np.ascontiguousarray(frames, dtype=np.complex64).reshape(-1)
        if x.size != self.rows * self.frames * self.n:
            raise ValueError("wrong number of samples for this spectrum plan")
        out = np.empty(self.rows * self.n, dtype=np.float32)
        if self.ctx.lib.sdrvk_run(self.ptr, _ptr(x), _ptr(out), TIMEOUT_MS * 4) != 0:
            raise VulkanError(last_error())
        return out.reshape(self.rows, self.n)

    def close(self) -> None:
        if getattr(self, "ptr", None):
            self.ctx.lib.sdrvk_plan_free(self.ptr)
            self.ptr = None

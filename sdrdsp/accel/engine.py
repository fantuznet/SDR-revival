"""Run a FastConvPlan on the CPU (numpy) or on a GPU (Vulkan), with fallback.

Both engines keep the same state (the last n - hop input samples and the
block counter), so when the GPU fails mid-stream the CPU carries on from
the same sample with no gap: the GPU result for that batch is recomputed.
"""

from __future__ import annotations

import logging
import os
import sys

import numpy as np

from .plan import FastConvPlan

log = logging.getLogger("sdrdsp.accel")


def _fft_module():
    """scipy.fft when installed (complex64 maths, threads), else numpy.fft."""
    try:
        import scipy.fft as sfft
    except ImportError:
        return np.fft, {}
    return sfft, {"workers": fft_threads(), "overwrite_x": True}


def fft_threads() -> int:
    """Threads for the shared forward FFT: $SDRDSP_FFT_THREADS, else up to 4.

    The receive chains after the channelizer run in their own GNU Radio
    threads, so the FFT leaves them some cores.
    """
    env = os.environ.get("SDRDSP_FFT_THREADS", "").strip()
    if env:
        return max(1, int(env))
    try:  # the cores this process may use (taskset, containers), not all of them
        cores = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cores = os.cpu_count() or 1
    return max(1, min(4, cores))


class CpuBackend:
    """The plan on the CPU: copy the batch's windows into a reused buffer,
    one forward FFT, then for every group of channels sharing a decimation
    one gather, one multiply and one batched inverse FFT (no Python loop
    per channel)."""

    name = "cpu"

    def __init__(self, plan: FastConvPlan):
        self.plan = plan
        self.fft, self.kw = _fft_module()
        groups: dict[int, list[int]] = {}
        for i, c in enumerate(plan.channels):
            groups.setdefault(c.m, []).append(i)
        self.groups = []
        for m, members in groups.items():
            off = np.fft.fftfreq(m, 1 / m).astype(np.int64)
            idx = np.stack([(plan.channels[i].k + off) % plan.n for i in members])
            # Unnormalised inverse, as on the GPU: h carries the 1/n, so * m here.
            h = np.stack([plan.channels[i].h for i in members]).astype(np.complex64) * m
            self.groups.append((members, idx, h))
        self.work = np.empty((plan.blocks, plan.n), dtype=np.complex64)

    def run(self, stream: np.ndarray, nb: int) -> list[np.ndarray]:
        p = self.plan
        win = np.lib.stride_tricks.sliding_window_view(stream, p.n)[:: p.hop][:nb]
        work = self.work[:nb]
        np.copyto(work, win)
        spec = self.fft.fft(work, axis=1, **self.kw)
        if spec.dtype != np.complex64:  # numpy < 2 computes in double
            spec = spec.astype(np.complex64)
        out: list = [None] * len(p.channels)
        for members, idx, h in self.groups:
            sub = spec[:, idx]  # (blocks, channels, m)
            sub *= h
            y = self.fft.ifft(sub, axis=2, **self.kw)
            if y.dtype != np.complex64:
                y = y.astype(np.complex64)
            for j, i in enumerate(members):
                out[i] = y[:, j, :]
        return out

    def close(self) -> None:
        pass


class CudaBackend:
    """The same maths as CpuBackend on an NVIDIA GPU through CuPy (cuFFT).

    Optional: CuPy is never shipped in the images (docs/acceleration.md).
    `xp` and `fft` can be numpy for tests, so the logic is checked without a GPU.
    The input batch goes to the GPU once; each channel's decimated output
    comes back (a few kHz to a few hundred kHz each, small next to the input).
    """

    name = "cuda"

    def __init__(self, plan: FastConvPlan, xp=None, fft=None):
        if xp is None:
            import cupy as xp
        self.xp = xp
        self.fft = fft if fft is not None else xp.fft
        self.plan = plan
        groups: dict[int, list[int]] = {}
        for i, c in enumerate(plan.channels):
            groups.setdefault(c.m, []).append(i)
        self.groups = []
        for m, members in groups.items():
            off = np.fft.fftfreq(m, 1 / m).astype(np.int64)
            idx = np.stack([(plan.channels[i].k + off) % plan.n for i in members])
            h = np.stack([plan.channels[i].h for i in members]).astype(np.complex64) * m
            self.groups.append((members, xp.asarray(idx), xp.asarray(h)))
        # Window start offsets: block b reads stream[b*hop : b*hop + n].
        self.win = xp.asarray(
            np.arange(plan.blocks, dtype=np.int64)[:, None] * plan.hop
            + np.arange(plan.n, dtype=np.int64)[None, :]
        )

    def _host(self, a) -> np.ndarray:
        get = getattr(a, "get", None)
        return np.asarray(get() if get is not None else a, dtype=np.complex64)

    def run(self, stream: np.ndarray, nb: int) -> list[np.ndarray]:
        xp = self.xp
        dev = xp.asarray(stream, dtype=xp.complex64)
        spec = self.fft.fft(dev[self.win[:nb]], axis=1).astype(xp.complex64, copy=False)
        out: list = [None] * len(self.plan.channels)
        for members, idx, h in self.groups:
            y = self.fft.ifft(spec[:, idx] * h, axis=2)
            y = self._host(y)
            for j, i in enumerate(members):
                out[i] = y[:, j, :]
        return out

    def close(self) -> None:
        self.groups = []
        self.win = None


class Engine:
    """Feed whole hops of input; get each channel's decimated output.

    process(x): len(x) a multiple of plan.hop, at most plan.batch_samples.
    """

    def __init__(self, plan: FastConvPlan, backend, fallback: bool = True):
        self.plan = plan
        self.backend = backend
        self.fallback = fallback
        # [overlap samples kept from the last call | this call's input]
        self.buf = np.zeros(plan.overlap + plan.batch_samples, dtype=np.complex64)
        self.block = 0
        self.failure: str | None = None
        # Block b starts at input sample b*hop - overlap; its bins are mixed
        # relative to that start, so multiply by exp(-2πi k (b*hop - overlap) / n)
        # (kept as exact integers mod n) to make one continuous mixer.
        self._kh = np.array([(c.k * plan.hop) % plan.n for c in plan.channels], dtype=np.int64)
        self._kv = np.array([(c.k * plan.overlap) % plan.n for c in plan.channels], dtype=np.int64)
        self._cut = [(plan.overlap // c.decim, plan.hop // c.decim) for c in plan.channels]

    @property
    def name(self) -> str:
        return self.backend.name

    def process(self, x: np.ndarray) -> list[np.ndarray]:
        p = self.plan
        nb = len(x) // p.hop
        if nb * p.hop != len(x) or nb > p.blocks:
            raise ValueError(f"input must be 1..{p.blocks} hops of {p.hop} samples, got {len(x)}")
        ov = p.overlap
        self.buf[ov : ov + len(x)] = x
        stream = self.buf[: ov + len(x)]
        try:
            raw = self.backend.run(stream, nb)
        except Exception as e:
            if not self.fallback or self.backend.name == "cpu":
                raise
            self.failure = f"{self.backend.name}: {e}"
            print(f"sdrdsp: GPU channelizer failed ({e}); continuing on the CPU", file=sys.stderr)
            log.warning("GPU channelizer failed, CPU from now on: %s", e)
            self.backend.close()
            self.backend = CpuBackend(p)
            raw = self.backend.run(stream, nb)
        self.buf[:ov] = stream[-ov:]  # copies: the slices do not overlap (len(x) >= hop > ov)
        b = (self.block + np.arange(nb, dtype=np.int64)) % p.n  # exact, and no overflow
        self.block += nb
        # One exp for every channel and block: (nb, channels) mixer phases.
        turns = (b[:, None] * self._kh[None, :] - self._kv[None, :]) % p.n
        ph = np.exp((-2j * np.pi / p.n) * turns).astype(np.complex64)
        outs = []
        for i, (y, (disc, keep)) in enumerate(zip(raw, self._cut, strict=True)):
            outs.append((y[:, disc : disc + keep] * ph[:, i, None]).reshape(-1))
        return outs

    def close(self) -> None:
        close = getattr(self.backend, "close", None)
        if close:
            close()

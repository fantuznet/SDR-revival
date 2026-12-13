"""Run a FastConvPlan on the CPU (numpy) or on a GPU (Vulkan), with fallback.

Both engines keep the same state (the last n - hop input samples and the
block counter), so when the GPU fails mid-stream the CPU carries on from
the same sample with no gap: the GPU result for that batch is recomputed.
"""

from __future__ import annotations

import logging
import sys

import numpy as np

from .plan import FastConvPlan

log = logging.getLogger("sdrdsp.accel")


class CpuBackend:
    name = "cpu"

    def __init__(self, plan: FastConvPlan):
        self.plan = plan
        self.idx = [
            (c.k + np.fft.fftfreq(c.m, 1 / c.m).astype(np.int64)) % plan.n for c in plan.channels
        ]

    def run(self, stream: np.ndarray, nb: int) -> list[np.ndarray]:
        p = self.plan
        win = np.lib.stride_tricks.sliding_window_view(stream, p.n)[:: p.hop][:nb]
        spec = np.fft.fft(win, axis=1)
        out = []
        for c, idx in zip(p.channels, self.idx, strict=True):
            # Unnormalised inverse, as on the GPU: h carries the 1/n.
            out.append(np.fft.ifft(spec[:, idx] * c.h, axis=1) * c.m)
        return out

    def close(self) -> None:
        pass


class Engine:
    """Feed whole hops of input; get each channel's decimated output.

    process(x): len(x) a multiple of plan.hop, at most plan.batch_samples.
    """

    def __init__(self, plan: FastConvPlan, backend, fallback: bool = True):
        self.plan = plan
        self.backend = backend
        self.fallback = fallback
        self.hist = np.zeros(plan.overlap, dtype=np.complex64)
        self.block = 0
        self.failure: str | None = None
        # Block b starts at input sample b*hop - overlap; its bins are mixed
        # relative to that start, so multiply by exp(-2πi k (b*hop - overlap) / n)
        # (kept as exact integers mod n) to make one continuous mixer.
        self._kh = [
            ((c.k * plan.hop) % plan.n, (c.k * plan.overlap) % plan.n) for c in plan.channels
        ]

    @property
    def name(self) -> str:
        return self.backend.name

    def process(self, x: np.ndarray) -> list[np.ndarray]:
        p = self.plan
        nb = len(x) // p.hop
        if nb * p.hop != len(x) or nb > p.blocks:
            raise ValueError(f"input must be 1..{p.blocks} hops of {p.hop} samples, got {len(x)}")
        stream = np.concatenate([self.hist, np.asarray(x, dtype=np.complex64)])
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
        self.hist = stream[-p.overlap :].copy()
        b = self.block + np.arange(nb, dtype=np.int64)
        self.block += nb
        outs = []
        for c, y, (kh, kv) in zip(p.channels, raw, self._kh, strict=True):
            disc = p.overlap // c.decim
            keep = p.hop // c.decim
            ph = np.exp(-2j * np.pi * ((b * kh - kv) % p.n) / p.n).astype(np.complex64)
            outs.append((y[:, disc : disc + keep] * ph[:, None]).astype(np.complex64).reshape(-1))
        return outs

    def close(self) -> None:
        close = getattr(self.backend, "close", None)
        if close:
            close()

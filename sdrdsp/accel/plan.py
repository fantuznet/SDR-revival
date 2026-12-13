"""Fast-convolution channelizer plan: the shared maths of the CPU and GPU paths.

    wide IQ ─► blocks of n samples, hop apart ─► FFT(n) ─┬─ bins around k₁ × H₁ ─► IFFT(m₁) ─► channel 1
               (overlap n - hop = filter memory)          ├─ bins around k₂ × H₂ ─► IFFT(m₂) ─► channel 2
                                                          └─ ...

One forward FFT serves every channel; each channel then costs a few
hundred multiplies and one small inverse FFT per block, so 8 or 32
channels cost little more than one (overlap-save "fast convolution
filter bank"). Each channel comes out decimated by a power of two
(d = n / m) at in_rate / d, with its centre rounded to the nearest FFT bin;
the remaining offset (under half a bin) is left for the receive chain's
own fine tuning (chains.Receiver at the low rate).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

STOP_DB = 80.0  # stopband of the channel filters (Kaiser design)
MIN_FFT = 1 << 12
MAX_FFT = 1 << 17


@dataclass(frozen=True)
class ChannelSpec:
    """offset: Hz from the stream centre; min_rate: lowest output rate the
    channel accepts; keep: passband the filter must leave flat (Hz)."""

    offset: float
    min_rate: float
    keep: float


@dataclass
class Channel:
    spec: ChannelSpec
    k: int  # centre bin, 0..n-1
    residual: float  # Hz still to shift after the channelizer
    decim: int
    m: int
    out_rate: float
    taps: int
    h: np.ndarray  # m complex64 filter values, FFT order, scaled by 1/n

    @property
    def log2m(self) -> int:
        return self.m.bit_length() - 1


def kaiser_taps(trans_hz: float, rate: float, stop_db: float = STOP_DB) -> int:
    """Odd tap count for a Kaiser-window low-pass with this transition width."""
    dw = 2 * math.pi * trans_hz / rate
    n = math.ceil((stop_db - 7.95) / (2.285 * dw)) + 1
    return n | 1


def lowpass(ntaps: int, cutoff: float, rate: float, stop_db: float = STOP_DB) -> np.ndarray:
    beta = 0.1102 * (stop_db - 8.7)
    t = np.arange(ntaps) - (ntaps - 1) / 2
    h = 2 * cutoff / rate * np.sinc(2 * cutoff / rate * t) * np.kaiser(ntaps, beta)
    return h / h.sum()


def choose_decimation(in_rate: float, spec: ChannelSpec) -> tuple[int, float]:
    """Largest power-of-two decimation that keeps min_rate and the passband
    (passband up to 42% of the output rate, the rest is the filter skirt)."""
    d = 1
    while True:
        nxt = d * 2
        out = in_rate / nxt
        if out < spec.min_rate or 0.42 * out < spec.keep:
            break
        d = nxt
    out = in_rate / d
    if out < spec.min_rate:
        raise ValueError(f"input rate {in_rate:g} below the channel rate {spec.min_rate:g}")
    return d, min(spec.keep, 0.42 * out)


class FastConvPlan:
    """Plan for one wide stream and several channels.

    blocks: FFT blocks per batch (the GPU works on one batch per submission).
    """

    def __init__(self, in_rate: float, specs, blocks: int = 16, fft_size: int | None = None):
        self.in_rate = float(in_rate)
        self.blocks = int(blocks)
        specs = list(specs)
        if not specs:
            raise ValueError("a channelizer needs at least one channel")
        designs = []
        for s in specs:
            d, keep = choose_decimation(self.in_rate, s)
            out = self.in_rate / d
            if abs(s.offset) + out / 2 > self.in_rate / 2:
                raise ValueError(
                    f"channel at offset {s.offset / 1e3:.1f} kHz is outside "
                    f"the {self.in_rate / 1e6:g} MS/s stream"
                )
            # Flat to `keep`, at least STOP_DB down by out/2: nothing beyond
            # the m bins kept per channel matters, so dropping them is exact
            # to the stopband level.
            cutoff = (keep + out / 2) / 2
            taps = kaiser_taps(out / 2 - keep, self.in_rate)
            designs.append((s, d, out, cutoff, taps))
        max_taps = max(t for *_, t in designs)
        max_d = max(d for _, d, *_ in designs)
        n = fft_size or max(MIN_FFT, 1 << (4 * max_taps - 1).bit_length(), 4 * max_d)
        if n > MAX_FFT or n & (n - 1):
            raise ValueError(f"FFT size {n} not a power of two up to {MAX_FFT}")
        if n < 4 * max_taps or n < 4 * max_d:
            raise ValueError(f"FFT size {n} too small for {max_taps} taps / decimation {max_d}")
        self.n = n
        self.overlap = n // 4  # >= taps - 1, and a multiple of every decimation
        self.hop = n - self.overlap
        self.channels: list[Channel] = []
        bin_hz = self.in_rate / n
        for s, d, out, cutoff, taps in designs:
            m = n // d
            k = round(s.offset / bin_hz)
            h = np.zeros(n, dtype=np.float64)
            h[:taps] = lowpass(taps, cutoff, self.in_rate)
            hf = np.fft.fft(h)
            idx = np.fft.fftfreq(m, 1 / m).astype(np.int64) % n  # FFT-order offsets
            self.channels.append(
                Channel(
                    spec=s,
                    k=k % n,
                    residual=s.offset - k * bin_hz,
                    decim=d,
                    m=m,
                    out_rate=out,
                    taps=taps,
                    h=(hf[idx] / n).astype(np.complex64),
                )
            )

    @property
    def batch_samples(self) -> int:
        return self.blocks * self.hop

    def describe(self) -> str:
        chans = ", ".join(
            f"{c.spec.offset / 1e3:+.1f} kHz→{c.out_rate / 1e3:g} kS/s" for c in self.channels
        )
        return f"FFT {self.n} (hop {self.hop}) x{self.blocks}: {chans}"

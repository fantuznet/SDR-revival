"""Fast FFTs and filters for scans and pictures: scipy's FFT when installed, else numpy's.

scipy keeps complex64 samples in single precision, where numpy before 2.0
computes in double, and spreads a stack of transforms over several cores.
The dashboard's own Python may have numpy alone (`sdrdsp waterfall` runs
there), so scipy stays optional. Both give the same result within the
rounding of single precision, about 140 dB below the strongest signal.
"""

from __future__ import annotations

import os
from functools import lru_cache

import numpy as np


def threads() -> int:
    """Cores for one stack of FFTs: $SDRDSP_FFT_THREADS, else up to 4.

    Never all of a large machine: receivers of other stations share it.
    """
    env = os.environ.get("SDRDSP_FFT_THREADS", "").strip()
    if env:
        return max(1, int(env))
    try:  # the cores this process may use (taskset, containers), not all of them
        cores = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        cores = os.cpu_count() or 1
    return max(1, min(4, cores))


def backend():
    """(module, keywords): scipy.fft with threads, or numpy.fft."""
    try:
        import scipy.fft as sfft
    except ImportError:
        return np.fft, {}
    return sfft, {"workers": threads(), "overwrite_x": True}


@lru_cache(maxsize=1)
def _chosen():
    module, keywords = backend()
    return module, {k: v for k, v in keywords.items() if k != "overwrite_x"}


def _run(name: str, x: np.ndarray, axis: int) -> np.ndarray:
    module, keywords = _chosen()
    single = x.dtype in (np.complex64, np.float32)
    y = getattr(module, name)(x, axis=axis, **keywords)
    return y.astype(np.complex64) if single and y.dtype != np.complex64 else y


def fft(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """Forward transform. complex64 in, complex64 out."""
    return _run("fft", x, axis)


def ifft(x: np.ndarray, axis: int = -1) -> np.ndarray:
    return _run("ifft", x, axis)


def rfft(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """Of real samples: float32 in, complex64 out."""
    return _run("rfft", x, axis)


def irfft(x: np.ndarray, n: int, axis: int = -1) -> np.ndarray:
    """Back to n real samples: complex64 in, float32 out."""
    module, keywords = _chosen()
    y = module.irfft(x, n, axis=axis, **keywords)
    return y.astype(np.float32) if x.dtype == np.complex64 else y


def good_size(n: int) -> int:
    """The next length that transforms fast (2^a 3^b 5^c). One with a large prime
    factor takes ten times as long, or more."""
    best = 1 << max(0, n - 1).bit_length()
    five = 1
    while five < best:
        three = five
        while three < best:
            two = three << max(0, -(-n // three) - 1).bit_length()
            best = min(best, two)
            three *= 3
        five *= 5
    return best


def power(x: np.ndarray, axis: int = -1) -> np.ndarray:
    """|FFT|^2 along an axis, without the square root np.abs would take."""
    y = fft(x, axis)
    return y.real**2 + y.imag**2


def filter_same(x: np.ndarray, taps: np.ndarray) -> np.ndarray:
    """np.convolve(x, taps, "same") with real taps.

    For complex samples numpy would multiply complex by complex. Filtering the
    two parts one by one gives the same numbers in about a quarter of the time.
    """
    if not np.iscomplexobj(x):
        return np.convolve(x, taps, mode="same")
    out = np.empty(max(len(x), len(taps)), complex)
    out.real = np.convolve(x.real, taps, mode="same")
    out.imag = np.convolve(x.imag, taps, mode="same")
    return out

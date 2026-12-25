"""Bounded single-channel SigMF reader for the DMR monitor."""

import math
from pathlib import Path

import numpy as np

from .. import iqscan
from ..units import parse_hz
from .receiver import CHANNEL_HALF_HZ, MAX_SAMPLES, MAX_SECONDS, analyse

BLOCK = 262_144


def _channel(f, size, datatype, rate, offset):
    """Mix to zero and decimate in blocks with a two-stage moving average."""
    count = min(iqscan.sample_count(size, datatype), MAX_SAMPLES, int(MAX_SECONDS * rate))
    factor = max(1, int(rate / 48_000))
    output = np.empty(count // factor, dtype=np.complex64)
    # Each output is a triangular sum across two blocks of factor samples.
    ramp = np.arange(1, factor + 1, dtype=np.float32) / factor
    tail = 0j
    for i in range(0, len(output), BLOCK // factor):
        n = min(len(output) - i, BLOCK // factor)
        samples = iqscan.read_samples(f, n * factor, datatype)
        if offset:
            index = np.arange(i * factor, (i + n) * factor, dtype=float)
            samples *= np.exp((-2j * np.pi * offset / rate) * index)
        if factor == 1:
            output[i : i + n] = samples
            continue
        groups = samples.reshape(n, factor)
        rising = np.sum(groups * ramp, axis=1)
        falling = groups.sum(axis=1) - rising
        falling[0] += tail
        falling[1:] += rising[:-1]
        tail = rising[-1]
        output[i : i + n] = falling / factor
    return output, rate / factor


def scan(path: str | Path, frequency=None) -> dict:
    """Read a bounded prefix of one regular SigMF IQ pair."""
    try:
        with iqscan.open_pair(path) as (mf, data, size):
            datatype, rate, centre = iqscan.read_metadata(mf)
            freq = centre if frequency is None else parse_hz(frequency)
            offset = freq - centre
            if freq <= 0 or not math.isfinite(offset) or abs(offset) + CHANNEL_HALF_HZ > rate / 2:
                raise ValueError("The full 12.5 kHz channel must fit in the recording")
            iq, rate = _channel(data, size, datatype, rate, offset)
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None
    return analyse(iq, rate, freq, "recording")

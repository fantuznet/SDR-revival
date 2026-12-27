"""How to read a HackRF below 8 MS/s without stations that are not there.

A HackRF has one analogue filter in front of its converter, and the one that comes with
a rate is nearly as wide as the rate. What is just beside the band folds into it: at
4 MS/s a station 2.4 MHz off the middle came only 8 dB weaker, 1.6 MHz off on the other
side (issue 444). Measured on a HackRF One, level against the middle in dB:

    filter     1.3 MHz off   1.6   1.9   2.4   2.65   3.0
    3.5 MHz         0          0    -2    -8    -12   -19
    2.5 MHz        -1         -5   -12   -24    -29   -34
    1.75 MHz       -9        -19   -28   -39    -43

So plan() takes the narrowest filter that is as wide as what the caller uses. Where that
still lets something fold into it, the radio runs at two or four times the rate and the
samples are brought down here, with a filter that keeps the rest out. The makers advise
8 MS/s or more for the same reason.
"""

from __future__ import annotations

import ctypes
import ctypes.util
from types import SimpleNamespace

import numpy as np

from . import streamloss

# Widths of the filter in the radio (MAX2837), Hz.
FILTERS_HZ = (1.75e6, 2.5e6, 3.5e6, 5e6, 5.5e6, 6e6, 7e6, 8e6, 9e6, 10e6, 12e6, 14e6, 15e6,
              20e6, 24e6, 28e6)  # fmt: skip
CLEAR = 1.2  # filter widths from the middle: from here on 34 dB or more are gone
MOST = 8e6  # the radio is not run faster than this for a lower rate: 16 MB/s over USB


def plan(rate: float, used: float | None = None) -> tuple[int, float]:
    """(how many times `rate` the radio runs at, its filter in Hz or 0 for its own choice).

    used: how much of the band around the tuned frequency is looked at, Hz; the whole
    band without it. What folds in comes from at least times * rate - used / 2 away."""
    need = min(used or rate, rate)
    width = next((f for f in FILTERS_HZ if f >= need), FILTERS_HZ[-1])
    times = 1
    while times * rate - need / 2 < CLEAR * width and 2 * times * rate <= MOST:
        times *= 2
    return times, width if width < times * rate else 0.0


# A filter that halves the rate: flat to 0.4 of the new rate, 43 dB down from 0.6 on. Every
# second tap is 0 but the middle one, and it is the same from both ends: 8 products a sample.
# scipy.signal.firwin(31, 0.5, window=("kaiser", 5.0))
HALF_SIDE = (-0.00078, 0.00294, -0.0072, 0.01468, -0.02725, 0.04936, -0.09697, 0.3152)
HALF_MORE = 30  # samples it needs beyond two for each that comes out
HALF_STEP = 1 << 15  # samples at a time: they stay in the processor's cache


def halve(raw: np.ndarray) -> np.ndarray:
    """Every second sample of `raw`, without what would fold in. 2 n + HALF_MORE give n."""
    n = (len(raw) - HALF_MORE) // 2
    even, half = raw[::2].copy(), len(HALF_SIDE)
    out = raw[2 * half - 1 : 2 * (half + n) - 1 : 2] * np.float32(1 - 2 * sum(HALF_SIDE))
    pair = np.empty(n, np.complex64)
    for k, tap in enumerate(HALF_SIDE):
        other = 2 * half - 1 - k
        np.add(even[k : k + n], even[other : other + n], out=pair)
        pair *= np.float32(tap)
        out += pair
    return out


def half_taps() -> list[float]:
    """The same filter as a list of taps, for GNU Radio."""
    side = [tap for one in HALF_SIDE for tap in (one, 0.0)][:-1]
    return [*side, 1 - 2 * sum(HALF_SIDE), *reversed(side)]


class Halved:
    """A SoapySDR device that runs at twice the wanted rate: readStream gives half the samples."""

    def __init__(self, dev):
        self.dev = dev
        self.raw = np.empty(HALF_MORE + 2 * HALF_STEP, np.complex64)
        self.have = 0  # samples in raw that wait for the next ones

    def readStream(self, stream, buffs, n, timeoutUs=100_000):
        """At most `n` samples into buffs[0], as SoapySDR's own. An answer that says that
        samples were lost says so here too."""
        want = HALF_MORE + 2 * min(n, HALF_STEP)
        flags = 0
        while self.have < HALF_MORE + 2:
            part = self.raw[self.have : want]
            sr = self.dev.readStream(stream, [part], len(part), timeoutUs=timeoutUs)
            if sr.ret <= 0:
                return sr
            flags |= streamloss.END_ABRUPT if streamloss.told(sr) else 0
            self.have += sr.ret
        out = halve(self.raw[: self.have])
        buffs[0][: len(out)] = out
        left = self.raw[2 * len(out) : self.have].copy()
        self.raw[: len(left)] = left
        self.have = len(left)
        return SimpleNamespace(ret=len(out), flags=flags)


def reader(dev, times: int):
    """The device, or one that brings its samples down `times` times (a power of two)."""
    while times > 1:
        dev, times = Halved(dev), times // 2
    return dev


MIXER_SETTINGS = 31  # registers of the mixer (RFFC5072) that its firmware sets


def library():
    """The maker's library, which the SoapySDR driver uses as well, or None."""
    name = ctypes.util.find_library("hackrf")
    try:
        return ctypes.CDLL(name) if name else None
    except OSError:
        return None


def restore_mixer(serial: str | None = None, lib=None) -> bool:
    """Write the settings of the mixer again, as the radio's firmware knows them.

    A gain that is set just after a start can spoil one of them. The firmware writes the
    last byte of the mixer's frequency only when it starts, so the radio then tunes 850 Hz
    beside every frequency until it is unplugged (issue 508). The radio must be closed.
    True when all were written. Nothing is stored in the radio: this is what it does itself
    when it gets power."""
    lib = lib or library()
    if lib is None:
        return False
    radio, value = ctypes.c_void_p(), ctypes.c_uint16()
    # Never hackrf_exit(): the SoapySDR driver in this process still needs the library.
    if lib.hackrf_init() or lib.hackrf_open_by_serial(
        serial.encode() if serial else None, ctypes.byref(radio)
    ):
        return False
    try:
        return not any(
            lib.hackrf_rffc5071_read(radio, ctypes.c_uint8(n), ctypes.byref(value))
            or lib.hackrf_rffc5071_write(radio, ctypes.c_uint8(n), value)
            for n in range(MIXER_SETTINGS)
        )
    finally:
        lib.hackrf_close(radio)


def restore_for(spec) -> bool:
    """restore_mixer for the radio of a device spec, when it is a HackRF on this computer."""
    given = dict(pair.partition("=")[::2] for pair in spec.args.split(",") if pair)
    if spec.kind != "hackrf" or "remote" in given:
        return False
    return restore_mixer(given.get("serial"))

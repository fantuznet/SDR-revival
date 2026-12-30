"""Satellites without a recorded pass: Orbcomm at 137 MHz, Iridium and Inmarsat above 1.5 GHz.

This says what was heard and when, not from whom: a satellite is told by its Doppler shift,
and that needs the orbits, which sdrbox has (knownsky.py). Only what the signals look
like is used. Nothing they carry is read.

    Orbcomm   4800 symbols a second, 137.2 to 137.8 MHz: the middle of each, every 2 s
    Iridium   the ring alert on 1626.27 MHz, sent to everybody: a burst of some ms, which
              begins with 2.5 ms of plain carrier. That carrier gives the frequency.
    Inmarsat  the common channel of Inmarsat-C in each ocean region, 1200 symbols a
              second, always on, from a satellite that stands still
"""

from __future__ import annotations

import math
from functools import partial

import numpy as np

from .. import fastfft, iqscan
from ._tools import channel, db, whole

ORBCOMM = {"rate": 4800.0, "half": 4500.0, "step_s": 2.0}
RING_HZ = 1_626_270_833
RING_REACH = 45e3  # 37 kHz of Doppler shift and the radio's own error
MOST_BURSTS = 400
# Ocean region, Hz, where its satellite stands (IMO NCSR 11/5, 2024).
INMARSAT = (
    ("Atlantic Ocean West", 1_537_700_000, -98.0),
    ("Atlantic Ocean East", 1_541_450_000, -54.0),
    ("Indian Ocean", 1_537_100_000, 25.0),
    ("Pacific Ocean", 1_541_450_000, 143.0),
)


def _line(power: np.ndarray, rate: float, hz: float, slip: float = 3.0) -> float:
    """A line at `hz` in a spectrum of what was squared, over what lies around it."""
    f = np.fft.fftfreq(power.size, 1 / rate)
    d = np.abs(f - hz)
    near, beside = power[d <= slip], power[(d > 5 * slip) & (d < 60 * slip)]
    return float(near.max(initial=0) / (np.median(beside) + 1e-30)) if beside.size else 0.0


def _orbcomm(path, centre: float) -> dict:
    x, rate = whole(path, spike=False)
    n = round(rate / 200)  # lines of 200 Hz
    x = x[: x.size // n * n]
    if x.size < rate:
        return {"senders": []}
    step = int(ORBCOMM["step_s"] * rate) // n
    window = np.hanning(n).astype(np.float32)
    rows = np.concatenate([
        np.fft.fftshift(np.abs(np.fft.fft(x[a : a + 256 * n].reshape(-1, n) * window)) ** 2, axes=1)
        .astype(np.float32) for a in range(0, x.size, 256 * n)
    ])  # fmt: skip
    mean = rows.mean(axis=0)
    hz = (np.arange(n) - n // 2) * rate / n
    out = []
    for off, level in iqscan.signals(mean, rate / n, 4000):
        if abs(off) > 0.39 * rate or len(out) >= 12:
            continue
        cutout = channel(x, rate, off, 6e3, 24e3)
        power = np.abs(np.fft.fft(np.abs(cutout) ** 2 - np.mean(np.abs(cutout) ** 2))) ** 2
        # Of 4800 symbols a second the strength beats with that rate.
        if _line(power, 24e3, ORBCOMM["rate"]) < 25:
            continue
        near = np.abs(hz - off) <= ORBCOMM["half"] + 2000
        floor = float(np.median(mean[np.abs(hz) < 0.39 * rate]))
        points = []
        for a in range(0, len(rows) - step // 2, step):
            part = np.clip(rows[a : a + step, near].mean(axis=0) - floor, 0, None)
            for _ in range(3):  # its middle, then again around it
                mid = float((part * hz[near]).sum() / (part.sum() + 1e-30))
                part = part * (np.abs(hz[near] - mid) <= ORBCOMM["half"])
            points.append([round((a + step / 2) * n / rate, 1), round(centre + mid)])
        out.append({"frequency_hz": points[len(points) // 2][1], "level_db": round(level, 1),
                    "track": points})  # fmt: skip
    return {"senders": out}


def _iridium(path, centre: float) -> dict:
    x, rate = whole(path)
    n = 1 << round(math.log2(rate * 0.002))  # 2 ms, inside the plain carrier
    hop = n // 4
    window = np.hanning(n).astype(np.float32)
    count = (x.size - n) // hop + 1
    f = np.fft.fftfreq(n, 1 / rate)
    keep = np.flatnonzero(np.abs(f + centre - RING_HZ) <= RING_REACH)
    if count < 100 or keep.size < 8:
        raise ValueError("tune to 1626.27 MHz with 250 kS/s or more, for a second or longer")
    peaks = np.zeros(count, np.float32)
    lines = np.zeros(count, np.int64)
    at = np.zeros(count, np.float32)
    rows = np.zeros((count, keep.size), np.float32)
    keep = keep[np.argsort(f[keep])]
    for a in range(0, count, 2048):
        b = min(count, a + 2048)
        frames = np.lib.stride_tricks.sliding_window_view(x[a * hop : (b - 1) * hop + n], n)[::hop]
        p = np.abs(fastfft.fft((frames * window).astype(np.complex64))[:, keep]) ** 2
        k = np.argmax(p, axis=1)
        i = np.arange(b - a)
        left, right = p[i, np.maximum(k - 1, 0)], p[i, np.minimum(k + 1, keep.size - 1)]
        # A line of a Hann window: its place between two bins by the neighbours' strength.
        ratio = np.sqrt(np.maximum(left, right) / (p[i, k] + 1e-30))
        shift = np.clip((2 * ratio - 1) / (1 + ratio), 0, 0.5) * np.where(right > left, 1, -1)
        peaks[a:b], at[a:b] = p[i, k], f[keep[k]] + shift * rate / n
        lines[a:b], rows[a:b] = k, p
    line = float(np.median(rows)) / math.log(2)  # of noise in one bin
    ms = rate / hop / 1000  # rows
    wide = round(15e3 * n / rate)
    spread = float((window**2).sum() / window.sum() ** 2) * rate / 25e3
    out: list[list[float]] = []
    a = round(6 * ms)
    while a < count - round(8 * ms):
        if peaks[a] < 25 * line:
            a += 1
            continue
        # The strongest moment of the carrier that begins here.
        k = a + int(np.argmax(peaks[a : a + max(1, round(2.5 * ms))]))
        near = slice(max(0, lines[k] - 1), lines[k] + 2)
        before = float(rows[k - round(6 * ms) : k - round(3 * ms), near].mean())
        band = slice(max(0, lines[k] - wide), lines[k] + wide + 1)
        data = rows[k + round(3 * ms) : k + round(6 * ms), band]
        after = rows[k + round(22 * ms) : k + round(25 * ms), band]
        # The same strength as the carrier's, now over the width of 25000 symbols a second.
        level = float(data.mean()) / line - 1
        due = float(peaks[k]) / line * spread
        if (before < 6 * line and level > 0.3 * due
                and (not after.size or after.mean() < (1 + 0.3 * level) * line)):  # fmt: skip
            out.append([round(float(k * hop + n / 2) / rate, 3), round(centre + float(at[k])),
                        round(db(level * 30 / 25), 1)])  # fmt: skip
            a = k + round(8 * ms)
        else:
            a = k + max(1, round(ms))
    kept = out[:MOST_BURSTS]
    return {"senders": [{"time": t, "frequency_hz": hz, "level_db": lv} for t, hz, lv in kept],
            "bursts": len(out)}  # fmt: skip


def _inmarsat(path, centre: float) -> dict:
    x, rate = whole(path)
    out = []
    for hz in sorted({c[1] for c in INMARSAT}):
        if abs(hz - centre) > 0.3 * rate:
            continue
        base = channel(x, rate, hz - centre, 5e3, 24e3)
        squared = np.fft.fft(base * base)
        power = np.abs(squared) ** 2
        f = np.fft.fftfreq(power.size, 1 / 24e3)
        off = float(f[int(np.argmax(np.where(np.abs(f) < 8e3, power, 0)))])
        # Two phases, squared, leave a line at twice the offset and one symbol rate beside it.
        # A plain carrier leaves the first alone.
        around = float(np.median(power[np.abs(f - off) < 3000])) + 1e-30
        sides = min(_line(power, 24e3, off + 1200), _line(power, 24e3, off - 1200))
        top = float(power[np.abs(f - off) < 3].max(initial=0))
        if top / around < 100 or sides < 25 or top > 1e4 * sides * around:
            continue
        spec = np.abs(np.fft.fft(base)) ** 2
        inside = np.abs(f - off / 2) < 1000
        beside = (np.abs(f - off / 2) > 2000) & (np.abs(f) < 3800)
        noise = float(np.median(spec[beside])) / math.log(2)
        out.append({"frequency_hz": hz, "error_hz": round(off / 2),
                    "level_db": round(db(float(spec[inside].mean()) / noise - 1), 1),
                    "regions": [{"name": r, "lon": lon} for r, h, lon in INMARSAT if h == hz]})  # fmt: skip
    return {"senders": out}


def read(path, centre: float, t0=None, memory=None) -> dict:
    from . import look_at

    how = {"orbcomm": _orbcomm, "iridium": _iridium, "inmarsat": _inmarsat}[look_at(centre).kind]
    return {"t0": t0, **partial(how, path)(centre)}


def simulate(kind: str, rate: float, seconds: float, sent: list, seed: int = 1) -> np.ndarray:
    """Made-up. sent: (offset in Hz as a number or a function of the time, dB, and for
    Iridium the times of the bursts)."""
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64)
    t = np.arange(n) / rate
    wide, symbols = {"orbcomm": (4800, 4800), "iridium": (31e3, 25e3), "inmarsat": (2500, 1200)}[
        kind
    ]
    for offset, level, *rest in sent:
        f = offset(t) if callable(offset) else np.full(n, float(offset))
        turn = np.exp(2j * np.pi * np.cumsum(f) / rate)
        k = np.floor(t * symbols).astype(np.int64)
        phases = (1, -1) if kind == "inmarsat" else (1, 1j, -1, -1j)
        z = rng.choice(np.array(phases, np.complex64), int(k[-1]) + 1)[k]
        half = max(1, round(rate / symbols / 2))  # softer edges, as a filter makes them
        z = np.convolve(z, np.ones(half) / half, "same")
        if kind == "iridium":
            gate = np.zeros(n, np.float32)
            for a in rest[0]:
                i = round(a * rate)
                gate[i : i + round(0.0086 * rate)] = 1
                z[i : i + round(0.00256 * rate)] = 1
            z = z * gate
        x += (10 ** (level / 20) * math.sqrt(2 * wide / rate) * z * turn).astype(np.complex64)
    return x

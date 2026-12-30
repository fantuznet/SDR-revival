"""The 18 short-wave beacons of the NCDXF and the IARU: who is heard, and at which power.

One after the other they send for ten seconds on a frequency: their call in Morse at 22
words a minute with 100 W, then four dashes of a second with 100 W, 10 W, 1 W and 0.1 W
(ncdxf.org/beacon). The clock says who is due, so the call need not be read by itself:
what arrives is compared with what that beacon sends, key down for key down.

The weakest dash that is still heard is a level that needs no calibration: 30 dB lie
between the first and the last.
"""

from __future__ import annotations

import time
from functools import cache

import numpy as np

from .. import beacons, morse
from ._tools import channel, db, place_of, whole

WPM = 22
RATE = 1000.0
HALF_HZ = 200.0  # what the radio may be off, at 28 MHz 7 ppm
WATTS = (100.0, 10.0, 1.0, 0.1)
STEP_S = 0.02
SLIP_S = 1.0  # what the clock of the box may be off
MATCH = 0.45  # of the call with what arrived, 1 is perfect; noise stays below 0.3
OVER = 5.0  # a dash is heard: so much over the noise, dB


def template(call: str) -> tuple[np.ndarray, list[tuple[float, float]]]:
    """(key down or not, every STEP_S from the start of the slot; the four dashes)."""
    env = morse.envelope(call, WPM, 1 / STEP_S * 10, rise=0.0)
    head = env[: env.size // 10 * 10].reshape(-1, 10).mean(axis=1)
    gap = 0.16  # three dots
    t = head.size * STEP_S + gap
    dashes = []
    for _ in WATTS:
        dashes.append((t, t + 1.0))
        t += 1.0 + gap
    out = np.zeros(int(beacons.SLOT_S / STEP_S))
    out[: head.size] = head
    return out, dashes


@cache
def _pattern(call: str) -> np.ndarray:
    """The call and the first dash, which has the same power, around their mean."""
    head = np.trim_zeros(template(call)[0], "b")
    row = np.concatenate([head, np.zeros(round(0.16 / STEP_S)), np.ones(round(1.0 / STEP_S))])
    return row - row.mean()


def _match(amp: np.ndarray, call: str) -> tuple[float, int]:
    """(how well a slot fits what this beacon sends, 1 is perfect; the step it begins at)."""
    pattern = _pattern(call)
    best = (0.0, 0)
    for s in range(0, round(2 * SLIP_S / STEP_S) + 1):
        part = amp[s : s + pattern.size]
        if part.size < pattern.size:
            break
        part = part - part.mean()
        r = float((part * pattern).sum() / np.sqrt((part**2).sum() * (pattern**2).sum() + 1e-30))
        best = max(best, (r, s))
    return best


def _slot(base: np.ndarray, call: str) -> dict | None:
    """What one slot (with SLIP_S before and after) holds of a beacon."""
    n = base.size
    lines = np.abs(np.fft.fft(base * np.hanning(n))) ** 2
    freqs = np.fft.fftfreq(n, 1 / RATE)
    lines[np.abs(freqs) > HALF_HZ] = 0
    smooth = np.convolve(lines, np.ones(9) / 9, "same")
    off = float(freqs[int(np.argmax(smooth))])
    x = base * np.exp(-2j * np.pi * off * np.arange(n) / RATE)
    step = round(STEP_S * RATE)
    width = 2 * step  # 40 ms, a good half of a dot
    total = np.cumsum(np.concatenate(([0], x)))
    power = (np.abs(total[width:] - total[:-width]) ** 2 / width**2)[::step]
    amp = np.sqrt(power)
    match, s = _match(amp, call)
    # Any beacon looks a little like any other: the one that is due must fit best.
    if match < MATCH or any(_match(amp, c[0])[0] > match for c in beacons.BEACONS):
        return None
    key, dashes = template(call)
    head = np.trim_zeros(key, "b")
    # Noise: the lines beside the carrier, brought to the width of these sums.
    beside = (np.abs(freqs - off) > 60) & (np.abs(freqs) < HALF_HZ + 60)
    spec = np.abs(np.fft.fft(base)) ** 2
    noise = float(np.median(spec[beside])) / np.log(2) / n / width
    strengths, heard = [], []
    for a, b in dashes:
        i, j = s + round((a + 0.1) / STEP_S), s + round((b - 0.1) / STEP_S)
        z = total[min(j * step, n)] - total[min(i * step, n)]
        length = (j - i) * step
        level = abs(z) ** 2 / length**2 / (noise * width / length)
        strengths.append(level)
        heard.append(db(level) >= OVER + 5)  # one narrow sum of noise reaches 10 dB rarely
    steps = next((i for i, ok in enumerate(heard) if not ok), len(heard))
    if not steps:
        return None
    on = float(power[s : s + head.size][head > 0.9].mean())
    return {
        "match": round(match, 2), "offset_hz": round(off), "clock_s": round(s * STEP_S - SLIP_S, 2),
        "steps": steps, "watts": WATTS[steps - 1],
        "level_db": round(db(on / (noise * width / RATE * 500)), 1),
    }  # fmt: skip


def read(path, centre: float, t0=None, memory=None) -> dict:
    if t0 is None:
        from datetime import datetime

        from ..sigmf_io import read_meta

        when = read_meta(path).get("datetime")
        if not when:
            raise ValueError("the recording must say when it began: the clock tells the beacons")
        t0 = datetime.fromisoformat(str(when).replace("Z", "+00:00")).timestamp()
    band = min(range(len(beacons.BANDS)), key=lambda b: abs(beacons.BANDS[b] - centre))
    hz = beacons.BANDS[band]
    x, rate = whole(path)
    x = channel(x, rate, hz - centre, HALF_HZ + 100, RATE)
    out, slots = [], 0
    first = int(-(-t0 // beacons.SLOT_S))
    for slot in range(first, int((t0 + x.size / RATE) // beacons.SLOT_S)):
        a = round((slot * beacons.SLOT_S - SLIP_S - t0) * RATE)
        part = x[max(0, a) : a + round((beacons.SLOT_S + 2 * SLIP_S) * RATE)]
        if a < 0:
            part = np.concatenate([np.zeros(-a, x.dtype), part])
        slots += 1
        call, name, square = beacons.BEACONS[(slot - band) % len(beacons.BEACONS)]
        got = _slot(part, call)
        if got is None:
            continue
        lat, lon = place_of(square.upper())
        out.append({"frequency_hz": hz, "call": call, "name": name, "locator": square,
                    "lat": round(lat, 5), "lon": round(lon, 5),
                    "time": round(slot * beacons.SLOT_S), **got})  # fmt: skip
    return {"band_hz": hz, "slots": slots, "senders": out,
            "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t0))}  # fmt: skip


def simulate(t0: float, seconds: float, hz: int, heard: dict[str, float], rate: float = 8000.0,
             late: float = 0.1, off: float = 20.0, seed: int = 1) -> np.ndarray:  # fmt: skip
    """Made-up: noise, and the beacons in `heard` with their dB in 500 Hz at 100 W."""
    rng = np.random.default_rng(seed)
    n = round(seconds * rate)
    x = (rng.normal(size=n) + 1j * rng.normal(size=n)).astype(np.complex64)
    band = beacons.BANDS.index(hz)
    one = np.sqrt(2 * 500 / rate)
    for slot in range(int(-(-t0 // 10)), int((t0 + seconds) // 10)):
        call = beacons.BEACONS[(slot - band) % len(beacons.BEACONS)][0]
        if call not in heard:
            continue
        env = morse.envelope(call, WPM, rate)
        _, dashes = template(call)
        key = np.zeros(round(10 * rate))
        key[: env.size] = env
        for (a, b), watts in zip(dashes, WATTS, strict=True):
            key[round(a * rate) : round(b * rate)] = np.sqrt(watts / 100)
        a = round((slot * 10 + late - t0) * rate)
        part = key[: n - a]
        turn = np.exp(2j * np.pi * off * np.arange(a, a + part.size) / rate)
        x[a : a + part.size] += (10 ** (heard[call] / 20) * one * part * turn).astype(np.complex64)
    return x

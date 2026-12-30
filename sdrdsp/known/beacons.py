"""Amateur beacons from 10 m to 23 cm, by the callsign they send in Morse.

A beacon is always on, at a published place. Many send their call and their locator in
Morse and then a steady carrier; newer ones a minute of digital data (PI4) with the
Morse call after it. A carrier alone is taken for nothing: only a call that was read is
a beacon. The locator, where it was sent, is the place, so no list is needed.

1. A spectrum a tenth of a second long finds every line that comes and goes. A beacon
   that shifts its frequency instead of switching off (F1A) has two of them.
2. Each is cut out, 150 Hz to either side, and read by the reader for satellites (cw.py).
"""

from __future__ import annotations

import numpy as np

from .. import cw, fastfft
from ._tools import CALL, LOCATOR, cut, db, place_of, whole

LINE_HZ = 10.0
HALF_HZ = 150.0
OVER = 6.0  # dB of a line over the noise in LINE_HZ
SAME_HZ = 60.0
MOST = 24
LETTERS = 4  # the shortest call; what is read must be one
LEVEL_HZ = 500.0  # the level is told against the noise in this width
SPIKE_HZ = 30.0  # beside the tuned frequency


def _lines(x: np.ndarray, rate: float) -> tuple[list[float], float]:
    """(offsets of the lines that come and go, the noise in one line)."""
    n = round(rate / LINE_HZ)
    hop = n // 2
    window = np.hanning(n).astype(np.float32)
    rows = []
    for a in range(0, x.size - n + 1, hop * 64):
        part = [x[k : k + n] * window for k in range(a, min(a + 64 * hop, x.size - n + 1), hop)]
        rows.append(fastfft.power(np.array(part, np.complex64)[None]).reshape(len(part), -1))
    if not rows:
        return [], 0.0
    power = np.fft.fftshift(np.concatenate(rows), axes=1)
    freqs = np.fft.fftshift(np.fft.fftfreq(n, 1 / rate))
    inside = (np.abs(freqs) < 0.4 * rate) & (np.abs(freqs) > SPIKE_HZ)
    high = np.percentile(power, 90, axis=0)
    noise = float(np.median(power[:, inside])) / np.log(2)
    high[~inside] = 0
    out: list[float] = []
    for k in np.argsort(-high):
        if len(out) >= MOST or high[k] < noise * (2.3 + 10 ** (OVER / 10)):
            break
        if all(abs(freqs[k] - o) > SAME_HZ for o in out):
            out.append(float(freqs[k]))
    return out, noise


def _alone(spec: np.ndarray, k: int, wide: int, m: int, noise: float) -> np.ndarray:
    """One line with what is close to it, in fresh noise as strong as that of the band:
    the reader looks for the noise beside the line, and must not find the next beacon."""
    n = spec.size
    rng = np.random.default_rng(abs(k))
    out = np.sqrt(noise / 2) * (rng.normal(size=m) + 1j * rng.normal(size=m))
    at = np.arange(-wide, wide + 1)
    out[at % m] = spec[(k + at) % n]
    return (fastfft.ifft(out.astype(np.complex64)[None])[0] * (m / n)).astype(np.complex64)


def who(texts: list[str]) -> tuple[str | None, str | None]:
    """(callsign, locator) of what one beacon sent."""
    words = " ".join(texts).replace("/", " ").split()
    calls = [w for w in words if CALL.fullmatch(w)]
    # Joined words and lost letters happen: a call read twice is surer than a longer one.
    call = max(calls, key=lambda c: (calls.count(c), len(c)), default=None)
    squares = [w for w in words if LOCATOR.fullmatch(w) and w != call]
    return call, max(squares, key=lambda c: (squares.count(c), len(c)), default=None)


def read(path, centre: float, t0=None, memory=None) -> dict:
    x, rate = whole(path)
    lines, _ = _lines(x, rate)
    # A length that splits well: every line is cut out of one long spectrum.
    m = int(x.size * cw.RATE / rate) // 4096 * 4096
    if not m:
        return {"senders": [], "lines": 0}
    x = x[: round(m * rate / cw.RATE)]
    spec = fastfft.fft(x[None])[0]
    noise = float(np.median(np.abs(spec) ** 2)) / np.log(2)
    out: list[dict] = []
    for off in lines:
        k = round(off * x.size / rate)
        said = cw.decode(
            _alone(spec, k, round(HALF_HZ * x.size / rate), m, noise), cw.RATE, LETTERS
        )
        said = [s for s in said if abs(s["offset_hz"]) <= HALF_HZ]
        call, square = who([s["text"] for s in said])
        if call is None:
            continue
        hz = centre + off + float(np.median([s["offset_hz"] for s in said]))
        # Key down fills a line; the noise is that of as many lines as LEVEL_HZ holds.
        base = cut(spec, k, round(SAME_HZ * x.size / rate), m)
        on = float(np.percentile(np.abs(base) ** 2, 90))
        level = on / (noise * LEVEL_HZ / rate / x.size)
        one = {"frequency_hz": round(hz), "call": call, "locator": square,
               "text": max((s["text"] for s in said), key=len)[:60],
               "level_db": round(db(level), 1)}  # fmt: skip
        if square:
            lat, lon = place_of(square)
            one |= {"lat": round(lat, 5), "lon": round(lon, 5)}
        twin = next((o for o in out if o["call"] == call and abs(o["frequency_hz"] - hz) < 2000),
                    None)  # fmt: skip
        if twin is None:
            out.append(one)
        elif square and not twin["locator"]:  # the other line of the same beacon
            twin |= {k: one[k] for k in ("locator", "lat", "lon", "text")}
    if memory is not None:  # a locator that is sent once in a while
        for s in out:
            if s["locator"]:
                memory[s["call"]] = {k: s[k] for k in ("locator", "lat", "lon")}
            else:
                s |= memory.get(s["call"], {})
    return {"senders": sorted(out, key=lambda s: s["frequency_hz"]), "lines": len(lines)}

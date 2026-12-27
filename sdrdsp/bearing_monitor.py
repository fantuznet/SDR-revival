"""Single-window activity checks for free-running SigMF receivers."""

import math

import numpy as np

from . import sigmf_io


def _miss(reason):
    return {"detected": False, "offset_hz": None, "level_dbfs": None, "reason": reason}


def measure(f, datatype, start, count, rate, centre, freq, search_hz=2500):
    """Find a narrow peak within ±search_hz. Offset is relative to requested RF.

    A stationary spur in the search band can also pass. Never use these
    observations as phase, transmitter identification or a velocity estimate.
    """
    if type(start) is not int or start < 0 or type(count) is not int or not 1024 <= count <= 262144:
        raise ValueError("use a nonnegative start and 1024 to 262144 samples")
    if datatype not in sigmf_io.DATATYPES:
        raise ValueError("unsupported SigMF datatype")
    if not all(math.isfinite(x) for x in (rate, centre, freq, search_hz)) or rate <= 0:
        raise ValueError("use finite frequencies and a positive sample rate")
    if not 1 <= search_hz <= 100000:
        raise ValueError("monitor search must be 1 to 100000 Hz")
    offset = freq - centre
    resolution = rate / count
    if abs(offset) - search_hz < 4 * resolution:
        raise ValueError("keep the entire monitor search band at least four FFT bins from DC")
    if abs(offset) + search_hz > rate / 2 - 2 * resolution:
        raise ValueError("keep the entire monitor search band two FFT bins inside the sampled band")

    size, dtype = sigmf_io.DATATYPES[datatype]
    f.seek(start * size)
    block = f.read(count * size)
    if len(block) != count * size:
        raise ValueError("incomplete sample window")
    raw = np.frombuffer(block, dtype=dtype).astype(np.float64)
    if datatype == "cu8":
        raw -= 127.5
    limit = {"cf32_le": 1, "ci16_le": 32767, "ci8": 127, "cu8": 127.5}[datatype]
    if not np.isfinite(raw).all() or np.max(np.abs(raw)) >= limit:
        return _miss("invalid or clipped samples")
    samples = (raw[::2] + 1j * raw[1::2]) / limit
    samples -= samples.mean()

    # Pad at least 2x for sub-bin interpolation, with a cap of 524288 points.
    nfft = 1 << (2 * count - 1).bit_length()
    step = rate / nfft
    window = np.hanning(count)
    spectrum = np.fft.fftshift(np.fft.fft(samples * window, nfft))
    db = 20 * np.log10(np.maximum(np.abs(spectrum) / window.sum(), 1e-12))
    lo = nfft // 2 + math.floor((offset - search_hz) / step)
    hi = nfft // 2 + math.ceil((offset + search_hz) / step)
    # Require an actual local maximum, including both neighbours at the edges.
    band = db[lo : hi + 1]
    peaks = lo + np.flatnonzero((band >= db[lo - 1 : hi]) & (band > db[lo + 1 : hi + 2]))
    a, b, c = db[peaks - 1], db[peaks], db[peaks + 1]
    delta = 0.5 * (a - c) / (a - 2 * b + c)
    offsets = (peaks + delta - nfft // 2) * step - offset
    levels = b - 0.25 * (a - c) * delta
    inside = np.flatnonzero(np.abs(offsets) <= search_hz)
    if not inside.size:
        return _miss("no resolved peak in search band")
    best = inside[np.argmax(levels[inside])]
    level = float(levels[best])
    # Include nearby bins for narrow searches. The first Hann sidelobe is
    # around -31 dBc, so reject peaks that might be leakage from a blocker.
    floor = np.median(db[max(0, lo - 128) : hi + 129])
    if level < floor + 18 or level < db.max() - 28:
        return _miss("weak peak or possible sidelobe")
    return {"detected": True, "offset_hz": float(offsets[best]), "level_dbfs": level}

"""Detect repeated ETSI TS 102 361-1 base-station sync on a single channel.

Only sync and the two adjacent five-symbol slot type halves are inspected.
A downlink slot spans 144 symbols, including the common announcement channel.
"""

import numpy as np

from .. import fastfft

SYMBOL_RATE = 4800
SPS = 8
SLOT = 144 * SPS
CHANNEL_HALF_HZ = 6250
MAX_SECONDS = 2
MAX_SAMPLES = 16_000_000
MIN_SYNCS = 3

# Dibits 01 and 11 mean +3 and -3 respectively. The base station data
# and voice patterns are opposites, hence the need for conventional I/Q.
BS_DATA = 0xDFF57D75DF5D
SYNC = np.array([1 - 2 * ((BS_DATA >> i) & 1) for i in range(47, 0, -2)], dtype=float)


def _golay(info: int) -> int:
    """Systematic shortened Golay (20,8) with even parity, MSB first."""
    remainder = info << 11
    for i in range(18, 10, -1):
        if remainder & (1 << i):
            remainder ^= 0xC75 << (i - 11)
    word = (info << 11) | remainder
    return word << 1 | (word.bit_count() & 1)


def _colour(symbols: np.ndarray) -> int | None:
    """Accept exact slot types only. No nearest-codeword guesses."""
    word = 0
    for symbol in symbols:
        nominal = 1 if abs(symbol) > 2 / 3 else 1 / 3
        if abs(abs(symbol) - nominal) > 0.25:
            return None
        word = (word << 2) | (int(symbol < 0) << 1) | int(abs(symbol) > 2 / 3)
    if word != _golay(word >> 12):
        return None
    return word >> 16


def _matched_filter(rate: float) -> np.ndarray:
    """DMR root raised cosine, roll-off 0.2, truncated after five symbols."""
    n = round(5 * rate / SYMBOL_RATE)
    t = np.arange(-n, n + 1) * (SYMBOL_RATE / rate)
    # sinc(0) = 1. At t = ±1.25 the remaining singularity is removable.
    den = 1 - (0.8 * t) ** 2
    num = 0.8 * (np.sinc(0.8 * t) + np.cos(1.2 * np.pi * t) / np.pi)
    limit = -0.2
    h = np.divide(num, den, out=np.full_like(t, limit), where=np.abs(den) > 1e-9)
    return h / h.sum()


def _discriminator(iq: np.ndarray, rate: float) -> np.ndarray:
    # Narrow to one 12.5 kHz channel before FM detection. The reader
    # limits the input to <96 kS/s and two seconds, including filter taps.
    n = round(rate / 1600)
    taps = np.sinc((11_000 / rate) * np.arange(-n, n + 1)) * np.hamming(2 * n + 1)
    x = fastfft.filter_same(iq, taps / taps.sum())
    hz = np.angle(x[1:] * x[:-1].conj()) * (rate / (2 * np.pi))
    filtered = np.convolve(hz, _matched_filter(rate), mode="same")
    times = np.arange(0, len(filtered), rate / (SYMBOL_RATE * SPS))
    return np.interp(times, np.arange(len(filtered)), filtered)


def _bursts(hz: np.ndarray) -> list[tuple[int, bool, int | None]]:
    """Fit frequency error and level from each 24-symbol sync candidate."""
    # Evaluate eight timing phases. Only O(duration) vectors are retained.
    phases = np.arange(len(SYNC)) * SPS
    valid = len(hz) - phases[-1]
    windows = np.lib.stride_tricks.sliding_window_view(hz, phases[-1] + 1)[:, ::SPS]
    pattern = SYNC - SYNC.mean()
    amplitude = (windows @ pattern) / (pattern @ pattern)
    centre = windows.mean(axis=1) - SYNC.mean() * amplitude
    candidates = np.flatnonzero(
        (np.abs(amplitude) >= 1400) & (np.abs(amplitude) <= 2550) & (np.abs(centre) <= 1800)
    )
    if not candidates.size:
        return []
    err = windows[candidates] - centre[candidates, None] - amplitude[candidates, None] * SYNC
    rms = np.sqrt((err**2).mean(axis=1))
    # Express the match quality in Hz. Keep at most one timing phase per burst.
    quality = np.zeros(valid)
    quality[candidates] = np.maximum(0, 660 - rms)
    peaks = candidates[quality[candidates] > 0]
    if not peaks.size:
        return []
    # Count maximum support on a common 30 ms grid. A single pulse must
    # never count several times, even on oversampled input.
    maxima = np.lib.stride_tricks.sliding_window_view(np.pad(quality, SPS), 2 * SPS + 1)
    peaks = peaks[np.argmax(maxima[peaks], axis=1) == SPS]
    if len(peaks) < MIN_SYNCS:
        return []
    tolerance = 10  # 260 us allows phase uncertainty and 100 ppm drift in two seconds
    hist = np.bincount(peaks % SLOT, minlength=SLOT)
    support = np.convolve(np.pad(hist, tolerance, mode="wrap"), np.ones(2 * tolerance + 1), "valid")
    phase = int(np.argmax(support))
    distance = (peaks - phase + SLOT // 2) % SLOT - SLOT // 2
    aligned = peaks[np.abs(distance) <= tolerance]
    best = {}
    for idx in aligned:
        slot = (idx - phase + SLOT // 2) // SLOT
        if slot not in best or quality[idx] > quality[best[slot]]:
            best[slot] = idx
    if len(best) < MIN_SYNCS:
        return []
    first = min(best)
    result = []
    for slot, idx in best.items():
        data = amplitude[idx] > 0
        colour = None
        if data and idx >= 5 * SPS and idx + 28 * SPS < len(hz):
            fields = hz[idx + np.r_[-5:0, 24:29] * SPS]
            colour = _colour((fields - centre[idx]) / amplitude[idx])
        result.append((int((slot - first) % 2), bool(data), colour))
    return result


def analyse(iq: np.ndarray, rate: float, freq: float, source: str) -> dict:
    """Observe a filtered, centred channel and publish aggregate metadata only."""
    if not 24_000 <= rate <= 96_000 or len(iq) > MAX_SECONDS * rate:
        raise ValueError("DMR channel outside analysis limits")
    if len(iq) < 0.07 * rate:
        raise ValueError("DMR needs at least 70 ms of IQ; try 0.4 s or longer")
    from .decoder import decode

    bursts = _bursts(_discriminator(iq, rate))
    colours = [c for _, _, c in bursts if c is not None]
    data = sum(is_data for _, is_data, _ in bursts)
    channel = decode(iq, rate)
    if bursts:
        note = "Repeated base-station sync. A and B are relative slots, counts exclude bursts without sync."
    elif channel:
        note = "Repeated sync of a radio without a repeater. The marker counts cover base stations only."
    else:
        note = "No repeated DMR sync verified. Check tuning or try a longer recording."
    return {
        "dmr": bool(bursts or channel),
        "source": source,
        "frequency_hz": freq,
        "seconds": round(len(iq) / rate, 6),
        "sync_count": len(bursts),
        "slot_syncs": [sum(slot == i for slot, _, _ in bursts) for i in range(2)],
        "data_syncs": data,
        "voice_syncs": len(bursts) - data,
        "colour_code": colours[0] if len(colours) >= 2 and len(set(colours)) == 1 else None,
        "channel": channel,
        "note": note,
    }

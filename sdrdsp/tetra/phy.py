"""TETRA downlink physical layer: bursts, pi/4-DQPSK, timing and frequency.

Continuous downlink (a base station's main carrier): 18 000 symbols/s,
two bits per symbol, 255 symbols (510 bits) per timeslot, four timeslots
per 56.67 ms frame, 18 frames per multiframe (frame 18 carries the
synchronisation bursts). Root-raised-cosine pulses with roll-off 0.35 fill
the 25 kHz channel. ETSI EN 300 392-2 clauses 5 and 9.

Two burst shapes matter for monitoring:

* synchronisation burst (SB): frequency-correction run, BSCH (60 bits of
  network identity, readable by anyone), the 38-bit sync training
  sequence, the access-assignment field and one half-slot block (usually
  the BNCH system information);
* normal burst (NDB): two 216-bit halves around a 22-bit training
  sequence, which says whether the halves form one full-slot block (or
  traffic) or two independent half-slot blocks.
"""

from __future__ import annotations

import math

import numpy as np

SYMBOL_RATE = 18_000.0
SLOT_BITS = 510
SLOT_SYMBOLS = 255
ROLLOFF = 0.35

# Training sequences (9.4.4.3).
Q = np.array([1,0, 1,1, 0,1, 1,1, 0,0, 0,0, 0,1, 1,0, 1,0, 1,1, 0,1], np.uint8)  # fmt: skip
N_TS = np.array([1,1, 0,1, 0,0, 0,0, 1,1, 1,0, 1,0, 0,1, 1,1, 0,1, 0,0], np.uint8)  # fmt: skip
P_TS = np.array([0,1, 1,1, 1,0, 1,0, 0,1, 0,0, 0,0, 1,1, 0,1, 1,1, 1,0], np.uint8)  # fmt: skip
Y_TS = np.array([1,1, 0,0, 0,0, 0,1, 1,0, 0,1, 1,1, 0,0, 1,1, 1,0, 1,0,
                 0,1, 1,1, 0,0, 0,0, 0,1, 1,0, 0,1, 1,1], np.uint8)  # fmt: skip
F_BITS = np.zeros(80, np.uint8)
F_BITS[:8] = 1
F_BITS[72:] = 1

# Bit positions inside a 510-bit continuous downlink slot.
SB_BLK1 = slice(94, 214)  # 120 scrambled BSCH bits
SB_Y = slice(214, 252)
SB_BB = slice(252, 282)  # 30 access-assignment bits
SB_BLK2 = slice(282, 498)  # 216 bits, one half-slot block
ND_BLK1 = slice(14, 230)
ND_BB1 = slice(230, 244)
ND_TS = slice(244, 266)
ND_BB2 = slice(266, 282)
ND_BLK2 = slice(282, 498)

# Phase adjustment symbol ranges (1-based symbol numbers, 9.4.5.2).
_HA, _HB, _HC, _HD = (8, 122), (123, 249), (8, 108), (109, 249)

# Gray mapping of a bit pair to the phase step in units of pi/4 (5.5.2.3).
_STEP = {(0, 0): 1, (0, 1): 3, (1, 1): -3, (1, 0): -1}
_PAIR = {v: k for k, v in _STEP.items()}


def _phase_adjust(bits: np.ndarray, rng: tuple[int, int]) -> np.ndarray:
    """Two bits whose phase step cancels the summed steps of symbols rng."""
    a, b = rng
    pairs = bits[2 * (a - 1) : 2 * b].reshape(-1, 2)
    total = sum(_STEP[(int(x), int(y))] for x, y in pairs)
    adj = -(total % 8)
    if adj < -3:
        adj += 8
    return np.array(_PAIR[adj], np.uint8)


def sync_burst(blk1: np.ndarray, bb: np.ndarray, blk2: np.ndarray) -> np.ndarray:
    """510 bits of a continuous downlink synchronisation burst (scrambled blocks in)."""
    s = np.zeros(SLOT_BITS, np.uint8)
    s[0:12] = Q[10:22]
    s[14:94] = F_BITS
    s[SB_BLK1], s[SB_Y], s[SB_BB], s[SB_BLK2] = blk1, Y_TS, bb, blk2
    s[500:510] = Q[0:10]
    s[12:14] = _phase_adjust(s, _HC)
    s[498:500] = _phase_adjust(s, _HD)
    return s


def normal_burst(blk1: np.ndarray, bb: np.ndarray, blk2: np.ndarray, split: bool) -> np.ndarray:
    """510 bits of a continuous downlink normal burst; split = two half-slot blocks."""
    s = np.zeros(SLOT_BITS, np.uint8)
    s[0:12] = Q[10:22]
    s[ND_BLK1], s[ND_BB1] = blk1, bb[:14]
    s[ND_TS] = P_TS if split else N_TS
    s[ND_BB2], s[ND_BLK2] = bb[14:], blk2
    s[500:510] = Q[0:10]
    s[12:14] = _phase_adjust(s, _HA)
    s[498:500] = _phase_adjust(s, _HB)
    return s


# --- Modulation -----------------------------------------------------------


def rrc_taps(sps: int, span: int = 10, rolloff: float = ROLLOFF) -> np.ndarray:
    t = np.arange(-span * sps, span * sps + 1) / sps
    taps = np.empty_like(t)
    for i, x in enumerate(t):
        if abs(x) < 1e-9:
            taps[i] = 1 - rolloff + 4 * rolloff / math.pi
        elif abs(abs(x) - 1 / (4 * rolloff)) < 1e-9:
            taps[i] = (rolloff / math.sqrt(2)) * (
                (1 + 2 / math.pi) * math.sin(math.pi / (4 * rolloff))
                + (1 - 2 / math.pi) * math.cos(math.pi / (4 * rolloff))
            )
        else:
            num = math.sin(math.pi * x * (1 - rolloff)) + 4 * rolloff * x * math.cos(
                math.pi * x * (1 + rolloff)
            )
            taps[i] = num / (math.pi * x * (1 - (4 * rolloff * x) ** 2))
    return taps / math.sqrt(np.sum(taps**2))


def bits_to_steps(bits: np.ndarray) -> np.ndarray:
    pairs = np.asarray(bits, np.uint8).reshape(-1, 2)
    lut = np.array([[1, 3], [-1, -3]])  # [b1][b2]
    return lut[pairs[:, 0], pairs[:, 1]]


def modulate(bits: np.ndarray, sps: int = 8, phase0: float = 0.0) -> np.ndarray:
    """pi/4-DQPSK baseband at sps samples per symbol, unit mean power."""
    phases = phase0 + np.cumsum(bits_to_steps(bits)) * (math.pi / 4)
    up = np.zeros(len(phases) * sps, complex)
    up[::sps] = np.exp(1j * phases)
    return np.convolve(up, rrc_taps(sps), mode="same") * math.sqrt(sps)


# --- Demodulation ---------------------------------------------------------


def resample_band(x: np.ndarray, rate: float, offset_hz: float, out_rate: float) -> np.ndarray:
    """Shift offset_hz to 0, keep +-out_rate/2 and resample, in one FFT."""
    return band_from_spectrum(np.fft.fft(x), rate, offset_hz, out_rate)


def band_from_spectrum(spec: np.ndarray, rate: float, offset_hz: float, out_rate: float):
    """resample_band from an FFT already taken (one FFT, many channels)."""
    n = len(spec)
    m = max(1, round(n * out_rate / rate))
    shift = round(offset_hz * n / rate)
    spec = np.roll(spec, -shift)
    keep = np.zeros(m, complex)
    half = min(m, n) // 2
    keep[:half] = spec[:half]
    keep[-half:] = spec[-half:]
    return np.fft.ifft(keep) * (m / n)


def coarse_offset(x: np.ndarray, rate: float, search_hz: float) -> float:
    """Centre of the strongest 25 kHz-wide energy within +-search_hz (Hz)."""
    nfft = 1 << math.ceil(math.log2(max(64, rate / 100)))
    frames = max(1, len(x) // nfft)
    seg = x[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    p = np.fft.fftshift((np.abs(np.fft.fft(seg, axis=1)) ** 2).mean(axis=0))
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    width = max(1, round(22_000 / (rate / nfft)))
    box = np.convolve(p, np.ones(width), mode="same")
    ok = np.abs(f) <= search_hz
    if not ok.any():
        return 0.0
    i = int(np.argmax(np.where(ok, box, -1)))
    lo, hi = max(0, i - width // 2), min(len(p), i + width // 2 + 1)
    w = p[lo:hi]
    return float(np.sum(w * f[lo:hi]) / max(np.sum(w), 1e-30))


def demod_symbols(x8: np.ndarray, sps: int = 8) -> tuple[np.ndarray, float, float]:
    """Matched filter, timing and fine frequency on sps-oversampled baseband.

    Returns (differential phases per symbol, residual frequency Hz, quality
    0..1). The quality is the magnitude of the 4th-power line of the phase
    steps: 1.0 for a clean pi/4-DQPSK signal, near 0 for noise or other
    modulations.
    """
    y = np.convolve(x8, rrc_taps(sps), mode="same")
    best = (-1.0, 0, 0.0)
    for k in range(sps):
        s = y[k::sps]
        d = s[1:] * np.conj(s[:-1])
        line = np.mean(np.exp(4j * np.angle(d))) if len(d) else 0
        if abs(line) > best[0]:
            best = (abs(line), k, float(np.angle(-line)) / 4)
    q, k, step = best
    s = y[k::sps]
    d = np.angle(s[1:] * np.conj(s[:-1])) - step
    d = (d + math.pi) % (2 * math.pi) - math.pi
    return d, step * SYMBOL_RATE / (2 * math.pi), float(q)


def soft_bits(dphi: np.ndarray) -> np.ndarray:
    """Phase steps -> soft bit pairs (positive = 1), two per symbol."""
    out = np.empty(2 * len(dphi))
    out[0::2] = -np.sin(dphi) * math.sqrt(2)
    out[1::2] = -np.cos(dphi) * math.sqrt(2)
    return out

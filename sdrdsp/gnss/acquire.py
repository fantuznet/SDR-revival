"""Find GPS satellites in a short L1 recording and measure their Doppler finely.

Coarse search: the FFT circular correlation of sdrdsp.inventions.gps_tof
(every PRN against a grid of Doppler shifts, 500 Hz steps). Fine Doppler:
with the code phase known, the recording is despread over most of a second
in half-millisecond blocks; squaring those removes the 50 bit/s navigation
data, and the frequency of what is left (an FFT, then a parabola through the
peak) is twice the remaining offset. That gives each satellite's Doppler to
well under a hertz at 45 dB-Hz, a few parts per billion of L1.
"""

from __future__ import annotations

import math

import numpy as np

from ..inventions import gps_tof
from ..inventions.gps_tof import CHIP_RATE, CODE_LEN, L1

BLOCK_S = 0.5e-3  # despreading block: squared tone stays inside +-1 kHz


def coarse(
    iq: np.ndarray,
    rate: float,
    prns=range(1, 33),
    search_hz: float = 10_000.0,
    centre_hz: float = 0.0,
    ms: int = 10,
    threshold: float = 2.5,
) -> tuple[list[dict], np.ndarray, float]:
    """Acquisition around centre_hz +- search_hz. Returns (found, decimated iq, its rate)."""
    x, r = gps_tof.decimate(np.asarray(iq, np.complex128), rate)
    # Only the coarse search uses the shifted window. Fine Doppler needs
    # the original IQ and absolute frequencies, including the clock error.
    window = x[: ms * round(r * 1e-3)]
    if centre_hz:
        window = window * np.exp(-2j * np.pi * centre_hz * np.arange(len(window)) / r)
    found = gps_tof.acquire(
        window, r, prns=prns, ms=ms, search_hz=search_hz, step_hz=500.0, threshold=threshold
    )
    if centre_hz:
        for s in found:
            s["doppler_hz"] += centre_hz
    return found, x, r


def _replica(prn: int, rate: float, n: int, delay_s: float, doppler: float) -> np.ndarray:
    """The satellite's code as it arrives: delayed and stretched by the Doppler."""
    chips_per_s = CHIP_RATE * (1 + doppler / L1)
    t = np.arange(n) / rate
    idx = np.floor(((t - delay_s) * chips_per_s) % CODE_LEN).astype(np.int64)
    return gps_tof.ca_code(prn)[idx]


def fine(
    x: np.ndarray, rate: float, prn: int, doppler: float, delay_us: float, seconds: float = 0.8
) -> dict:
    """Refine one satellite's Doppler from up to `seconds` of IQ.

    Returns doppler_hz (refined), its 1-sigma estimate and the C/N0 the
    despread blocks show."""
    blk = round(rate * BLOCK_S)
    nb = min(int(seconds / BLOCK_S), len(x) // blk)
    if nb < 40:
        raise ValueError("need at least 20 ms of IQ for the fine Doppler")
    n = nb * blk
    t = np.arange(n) / rate
    best = doppler
    for _ in range(2):  # the second pass re-centres the code rate and wipe-off
        code = _replica(prn, rate, n, delay_us * 1e-6, best)
        y = x[:n] * code * np.exp(-2j * np.pi * best * t)
        p = y.reshape(nb, blk).sum(axis=1)
        sq = p * p  # data bits (+-1) gone; tone at twice the remaining offset
        nfft = 1 << max(14, math.ceil(math.log2(nb * 8)))
        spec = np.abs(np.fft.fft(sq * np.hanning(nb), nfft)) ** 2
        f = np.fft.fftfreq(nfft, BLOCK_S)
        k = int(np.argmax(spec))
        a, b, c = spec[(k - 1) % nfft], spec[k], spec[(k + 1) % nfft]
        den = a - 2 * b + c
        frac = 0.5 * (a - c) / den if den < 0 else 0.0
        resid = (f[k] + frac / (nfft * BLOCK_S)) / 2
        best += resid
    # C/N0 from the despread blocks: signal power over the noise of a block.
    pw = np.abs(p) ** 2
    m2, m4 = float(np.mean(pw)), float(np.mean(pw**2))
    sig = math.sqrt(max(2 * m2 * m2 - m4, 0.0))
    noise = max(m2 - sig, 1e-30)
    snr = sig / noise
    cn0 = 10 * math.log10(max(snr, 1e-9) / BLOCK_S)
    T = nb * BLOCK_S
    # Cramer-Rao-like bound for a tone of this SNR over T (squared: x2 noise, /2 freq).
    sigma = math.sqrt(6 / max(snr * nb, 1e-9)) / (2 * math.pi * T) if snr > 0 else float("inf")
    return {"doppler_hz": best, "doppler_sigma_hz": sigma, "cn0_dbhz": cn0, "seconds": T}


def satellites(
    iq: np.ndarray,
    rate: float,
    prns=range(1, 33),
    search_hz: float = 10_000.0,
    centre_hz: float = 0.0,
    fine_seconds: float = 0.8,
    min_cn0: float = 33.0,
) -> list[dict]:
    """Coarse acquisition, then the fine Doppler for every satellite found."""
    found, x, r = coarse(iq, rate, prns, search_hz, centre_hz)
    out = []
    for s in found:
        try:
            f = fine(x, r, s["prn"], s["doppler_hz"], s["code_delay_us"], fine_seconds)
        except ValueError:
            f = {}
        sat = {
            "prn": s["prn"],
            "doppler_hz": f.get("doppler_hz", s["doppler_hz"]),
            "doppler_coarse_hz": s["doppler_hz"],
            "doppler_sigma_hz": f.get("doppler_sigma_hz"),
            "code_phase_chips": s["code_phase_chips"],
            "code_delay_us": s["code_delay_us"],
            "peak_ratio": s["peak_ratio"],
            "cn0_dbhz": f.get("cn0_dbhz", s["cn0_dbhz"]),
        }
        # A false alarm despreads to noise: its blocks show no carrier.
        sat["weak"] = bool(sat["cn0_dbhz"] < min_cn0)
        out.append(sat)
    return sorted(out, key=lambda s: -s["cn0_dbhz"])

"""Passive radar: see aircraft and cars in the echoes of a broadcast transmitter.

A DVB-T or DAB+ transmitter is a free, powerful, wideband illuminator. One
channel listens to the transmitter (reference), a second listens to the
sky (surveillance). A moving target shows up as a weak, delayed and
Doppler-shifted copy of the reference: the cross-ambiguity function (CAF)
over delay and Doppler turns it into a peak.

Pipeline here: least-squares removal of the direct signal and static
clutter (a few delay taps), then the batched CAF: for each delay, multiply
surveillance by the conjugated delayed reference, integrate in blocks and
FFT across blocks. Receive only; the illuminator is a public broadcast.
"""

from __future__ import annotations

import numpy as np

from ._common import C, cnoise, rng

META = {
    "name": "passive-radar",
    "title": "Passive radar on DAB+/DVB-T",
    "hardware": "Two coherent channels: two RTL sticks on one clock (GPSDO or shared crystal) or bladeRF/Airspy with a splitter trick; Yagi on the transmitter, second antenna on the airport",
    "input": "two SigMF recordings (reference, surveillance), same clock",
    "inventiveness": 5,
    "usefulness": 3,
    "difficulty": 5,
    "summary": "Range and speed of aircraft on approach from the echoes of a DAB+ transmitter",
    "references": [
        ("Passive radar (Wikipedia)", "https://en.wikipedia.org/wiki/Passive_radar"),
        ("KrakenSDR documentation", "https://github.com/krakenrf/krakensdr_docs/wiki"),
    ],
}


def cancel_direct(ref: np.ndarray, surv: np.ndarray, taps: int = 8) -> np.ndarray:
    """Remove the direct path and static clutter: least squares over `taps` delays."""
    n = len(surv)
    cols = [np.concatenate([np.zeros(k, complex), ref[: n - k]]) for k in range(taps)]
    a = np.stack(cols, axis=1)
    w, *_ = np.linalg.lstsq(a, surv, rcond=None)
    return surv - a @ w


def caf(
    ref: np.ndarray, surv: np.ndarray, rate: float, max_delay: int, max_doppler: float
) -> tuple[np.ndarray, np.ndarray]:
    """Cross-ambiguity surface |CAF|^2 [delay, doppler] and the Doppler axis (Hz)."""
    if not max_doppler >= 0.01 or max_delay < 1:
        raise ValueError("max_doppler (Hz) and max_delay (samples) must be positive")
    block = max(1, int(rate / (2 * max_doppler)))
    usable = (len(surv) - max_delay) // block * block
    nblk = usable // block
    out = np.empty((max_delay, nblk))
    for d in range(max_delay):
        prod = surv[d : d + usable] * np.conj(ref[:usable])
        sums = prod.reshape(nblk, block).sum(axis=1)
        out[d] = np.abs(np.fft.fftshift(np.fft.fft(sums))) ** 2
    dop = np.fft.fftshift(np.fft.fftfreq(nblk, block / rate))
    return out, dop


def detect(
    surface: np.ndarray, dop: np.ndarray, rate: float, carrier: float, guard_hz: float = 2.0
) -> dict:
    """Strongest non-zero-Doppler peak as bistatic range, Doppler and speed."""
    s = surface.copy()
    s[:, np.abs(dop) < guard_hz] = 0
    d, k = np.unravel_index(int(np.argmax(s)), s.shape)
    noise = float(np.median(s[s > 0]))
    lam = C / carrier if carrier else 0.0
    return {
        "delay_samples": int(d),
        "bistatic_range_m": d * C / rate,
        "doppler_hz": float(dop[k]),
        "bistatic_speed_ms": -float(dop[k]) * lam if lam else None,
        "snr_db": 10 * np.log10(s[d, k] / noise),
    }


def process(ref, surv, rate, carrier, max_delay=64, max_doppler=200.0, taps=8) -> dict:
    clean = cancel_direct(ref, surv, taps)
    surface, dop = caf(ref, clean, rate, max_delay, max_doppler)
    return detect(surface, dop, rate, carrier)


def simulate(seed=1, n=1 << 17, rate=200e3, delay=23, doppler=37.0, echo_db=-35.0):
    r = rng(seed)
    tx = cnoise(r, n + 64)  # OFDM looks like Gaussian noise
    t = np.arange(n) / rate

    def shifted(k):
        return tx[64 - k : 64 - k + n]

    ref = shifted(0) + cnoise(r, n, 1e-3)
    surv = (
        shifted(0)
        + 0.3 * shifted(2)  # a building
        + 10 ** (echo_db / 20) * shifted(delay) * np.exp(2j * np.pi * doppler * t)
        + cnoise(r, n, 1e-2)
    )
    return ref, surv


def demo(seed: int = 1) -> dict:
    rate, carrier, delay, doppler = 200e3, 195.936e6, 23, 37.0  # DAB block 8B
    ref, surv = simulate(seed, rate=rate, delay=delay, doppler=doppler)
    found = process(ref, surv, rate, carrier)
    ok = found["delay_samples"] == delay and abs(found["doppler_hz"] - doppler) < 3
    return {
        "truth": {"delay_samples": delay, "doppler_hz": doppler},
        "found": found,
        "ok": bool(ok and found["snr_db"] > 10),
    }


def run(path: str, opts: dict) -> dict:
    """`path` is the reference recording; opts['surv'] the surveillance one."""
    from ._common import read_iq

    ref, rate, freq = read_iq(path)
    surv, rate2, _ = read_iq(opts["surv"])
    if rate2 != rate:
        raise ValueError("reference and surveillance need the same sample rate")
    n = min(len(ref), len(surv), int(float(opts.get("samples", 1 << 18))))
    return process(
        ref[:n],
        surv[:n],
        rate,
        float(opts.get("carrier", freq)),
        max_delay=int(opts.get("max_delay", 64)),
        max_doppler=float(opts.get("max_doppler", 200)),
    )

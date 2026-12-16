"""GPS time of flight: find the satellites and how long their signal travelled.

Every GPS satellite sends a 1023-chip C/A code once a millisecond at
1575.42 MHz, 20 dB below the noise. Correlating a recording with each
satellite's code (FFT circular correlation, for a grid of Doppler shifts)
pulls it out: the peak's position is the code phase, the sub-millisecond
part of the signal's time of flight (the whole flight is 67-86 ms; one
millisecond of code is 299.79 km of range), and its frequency is the
Doppler, the satellite's speed towards you (up to about 800 m/s) plus your
radio's own clock error. That is the first step of every GPS receiver,
done by hand with an Airspy R2 or a HackRF and an active GPS antenna
powered by the radio's bias tee.

Receive only: GPS is a public broadcast.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import C, cnoise, read_iq, rng

META = {
    "name": "gps-tof",
    "title": "GPS satellites and their signal's time of flight",
    "hardware": "Airspy R2 or HackRF, active GPS antenna on the bias tee (biastee=true)",
    "input": "SigMF recording at 1575.42 MHz, 2 MS/s or more, a few seconds",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 3,
    "summary": "Which GPS satellites you hear, their Doppler, and the sub-millisecond time of flight",
    "references": [
        ("GPS signals (Wikipedia)", "https://en.wikipedia.org/wiki/GPS_signals"),
        ("Gold code (Wikipedia)", "https://en.wikipedia.org/wiki/Gold_code"),
    ],
}

L1 = 1575.42e6
CHIP_RATE = 1.023e6
CODE_LEN = 1023
# G2 phase-selector taps for PRN 1-32 (IS-GPS-200, table 3-Ia).
TAPS = {
    1: (2, 6), 2: (3, 7), 3: (4, 8), 4: (5, 9), 5: (1, 9), 6: (2, 10), 7: (1, 8), 8: (2, 9),
    9: (3, 10), 10: (2, 3), 11: (3, 4), 12: (5, 6), 13: (6, 7), 14: (7, 8), 15: (8, 9),
    16: (9, 10), 17: (1, 4), 18: (2, 5), 19: (3, 6), 20: (4, 7), 21: (5, 8), 22: (6, 9),
    23: (1, 3), 24: (4, 6), 25: (5, 7), 26: (6, 8), 27: (7, 9), 28: (8, 10), 29: (1, 6),
    30: (2, 7), 31: (3, 8), 32: (4, 9),
}  # fmt: skip


def ca_code(prn: int) -> np.ndarray:
    """The 1023 chips of a satellite's C/A code as +1/-1."""
    if prn not in TAPS:
        raise ValueError(f"PRN {prn} is not a GPS satellite (1-32)")
    g1 = [1] * 10
    g2 = [1] * 10
    t1, t2 = TAPS[prn]
    out = np.empty(CODE_LEN, np.int8)
    for i in range(CODE_LEN):
        out[i] = g1[9] ^ g2[t1 - 1] ^ g2[t2 - 1]
        f1 = g1[2] ^ g1[9]
        f2 = g2[1] ^ g2[2] ^ g2[5] ^ g2[7] ^ g2[8] ^ g2[9]
        g1 = [f1, *g1[:9]]
        g2 = [f2, *g2[:9]]
    return (1 - 2 * out).astype(np.float64)  # chip 0 -> +1, 1 -> -1


def sampled_code(prn: int, rate: float, n: int, phase_chips: float = 0.0) -> np.ndarray:
    idx = np.floor((np.arange(n) * CHIP_RATE / rate + phase_chips) % CODE_LEN).astype(int)
    return ca_code(prn)[idx]


def decimate(x: np.ndarray, rate: float, target: float = 2.5e6) -> tuple[np.ndarray, float]:
    """Bring a wideband recording down to about `target` S/s (GPS needs only 2 MHz)."""
    d = int(rate // target)
    if d <= 1:
        return x, rate
    n = len(x) // d * d
    spec = np.fft.fft(x[:n])
    f = np.fft.fftfreq(n, 1 / rate)
    spec[np.abs(f) > rate / d * 0.45] = 0
    return np.fft.ifft(spec)[::d], rate / d


def acquire(
    iq: np.ndarray,
    rate: float,
    prns=range(1, 33),
    ms: int = 10,
    search_hz: float = 10_000.0,
    step_hz: float = 500.0,
    threshold: float = 2.2,
) -> list[dict]:
    """Satellites found: PRN, Doppler (Hz), code phase (chips, us), peak ratio."""
    iq, rate = decimate(np.asarray(iq, np.complex128), rate)
    n = round(rate * 1e-3)  # samples per code period
    ms = min(ms, len(iq) // n)
    if ms < 1:
        raise ValueError(f"need at least 1 ms of IQ ({n} samples), got {len(iq)}")
    x = iq[: ms * n].reshape(ms, n)
    x = x - x.mean()
    t = np.arange(ms * n).reshape(ms, n) / rate
    dopplers = np.arange(-search_hz, search_hz + step_hz / 2, step_hz)
    # Wipe each Doppler off once, then correlate every PRN against the same spectra.
    spectra = np.empty((len(dopplers), ms, n), np.complex128)
    for i, fd in enumerate(dopplers):
        spectra[i] = np.fft.fft(x * np.exp(-2j * np.pi * fd * t), axis=1)
    found = []
    for prn in prns:
        code_f = np.conj(np.fft.fft(sampled_code(prn, rate, n)))
        power = (np.abs(np.fft.ifft(spectra * code_f, axis=2)) ** 2).sum(axis=1)  # (dopplers, n)
        di, ci = np.unravel_index(int(np.argmax(power)), power.shape)
        peak = power[di, ci]
        row = power[di].copy()
        guard = max(2, int(rate / CHIP_RATE) + 1)
        for k in range(-guard, guard + 1):
            row[(ci + k) % n] = 0
        ratio = float(peak / max(row.max(), 1e-30))
        if ratio < threshold:
            continue
        # Sub-step Doppler and sub-sample code phase: parabolas through the peak.
        fd = float(dopplers[di])
        if 0 < di < len(dopplers) - 1:
            a, b, c = power[di - 1, ci], peak, power[di + 1, ci]
            den = a - 2 * b + c
            if den < 0:
                fd += 0.5 * (a - c) / den * step_hz
        a, b, c = power[di, (ci - 1) % n], peak, power[di, (ci + 1) % n]
        den = a - 2 * b + c
        frac = 0.5 * (a - c) / den if den < 0 else 0.0
        delay_samples = (ci + frac) % n  # how far the received code lags ours
        delay_us = delay_samples / rate * 1e6
        found.append(
            {
                "prn": prn,
                "doppler_hz": fd,
                "radial_speed_ms": -fd * C / L1,
                "code_phase_chips": (delay_samples * CHIP_RATE / rate) % CODE_LEN,
                "code_delay_us": delay_us,
                "range_mod_km": delay_us * 1e-6 * C / 1000,
                "peak_ratio": ratio,
                "cn0_dbhz": _cn0(peak, power[di]),
            }
        )
    return sorted(found, key=lambda s: -s["peak_ratio"])


def _cn0(peak: float, row: np.ndarray) -> float:
    """Rough carrier to noise density from the correlation peak over the noise floor."""
    noise = float(np.median(row))
    if noise <= 0:
        return float("nan")
    snr = max(peak / noise - 1.0, 1e-9)  # per 1 ms coherent block (sums scale alike)
    return 10 * math.log10(snr) + 30.0  # coherent 1 ms = 30 dB-Hz bandwidth


def summary(sats: list[dict]) -> dict:
    out = {
        "satellites": sats,
        "count": len(sats),
        "time_of_flight": "67-86 ms for every satellite; the code phase is the part below 1 ms",
    }
    if len(sats) >= 2:
        d = [s["doppler_hz"] for s in sats]
        out["clock_offset_hint_hz"] = float(np.median(d))  # satellites average out near 0
        out["clock_offset_hint_ppm"] = float(np.median(d)) / L1 * 1e6
    return out


def simulate(seed=1, rate=2.048e6, ms=20, cn0=46.0, ppm=0.4):
    """IQ with four satellites at random code phases and Dopplers, below the noise."""
    r = rng(seed)
    n = int(rate * ms / 1000)
    prns = sorted(int(p) for p in r.choice(np.arange(1, 33), 4, replace=False))
    noise_power = 1.0
    x = cnoise(r, n, noise_power)
    t = np.arange(n) / rate
    truth = []
    clock = ppm * 1e-6 * L1
    for prn in prns:
        fd = float(r.uniform(-4000, 4000)) + clock
        phase = float(r.uniform(0, CODE_LEN))
        amp = math.sqrt(noise_power * 10 ** (cn0 / 10) / rate)
        bits = np.repeat(r.choice([-1.0, 1.0], ms // 20 + 1), int(rate * 0.02))[:n]
        if len(bits) < n:
            bits = np.concatenate([bits, np.ones(n - len(bits))])
        code = sampled_code(prn, rate, n, phase)
        x += amp * bits * code * np.exp(2j * np.pi * (fd * t + r.uniform()))
        truth.append(
            {"prn": prn, "doppler_hz": fd, "code_phase_chips": (CODE_LEN - phase) % CODE_LEN}
        )
    return x, rate, truth


def demo(seed: int = 1) -> dict:
    x, rate, truth = simulate(seed)
    res = summary(acquire(x, rate))
    got = {s["prn"]: s for s in res["satellites"]}
    ok = set(got) == {t["prn"] for t in truth}
    for t in truth:
        s = got.get(t["prn"])
        if not s:
            continue
        dc = abs(
            (s["code_phase_chips"] - t["code_phase_chips"] + CODE_LEN / 2) % CODE_LEN - CODE_LEN / 2
        )
        ok = ok and abs(s["doppler_hz"] - t["doppler_hz"]) < 300 and dc < 0.6
    res["truth"] = truth
    res["ok"] = bool(ok)
    return res


def run(path: str, opts: dict) -> dict:
    iq, rate, centre = read_iq(path, None)
    if rate < 1.9e6:
        raise ValueError(f"sample rate {rate:g} S/s is too low: GPS C/A needs 2 MS/s or more")
    # Off-centre is fine while L1 stays well inside the band (a quarter of the
    # rate off, as a DC-dodging capture does, still leaves most of the main lobe).
    if centre and abs(centre - L1) > rate / 2 - 0.4e6:
        raise ValueError(
            f"recording is centred at {centre / 1e6:.3f} MHz; GPS L1 is 1575.42 MHz (record there)"
        )
    skip = int(float(opts.get("skip", 0.1)) * rate)  # let the radio settle
    ms = int(opts.get("ms", 10))
    iq = iq[skip : skip + int(rate * (ms + 2) / 1000)]
    if centre:  # shift L1 to 0 Hz if recorded off-centre
        iq = iq * np.exp(-2j * np.pi * (L1 - centre) * np.arange(len(iq)) / rate)
    sats = acquire(
        iq,
        rate,
        ms=ms,
        search_hz=float(opts.get("search", 10000)),
        step_hz=float(opts.get("step", 500)),
        threshold=float(opts.get("threshold", 2.2)),
    )
    return summary(sats)

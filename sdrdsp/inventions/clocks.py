"""Clock metrology: Allan deviation of each radio against the 10 MHz GPSDO.

Feed a GPSDO-derived carrier (a harmonic of the 10 MHz, or a beacon whose
own clock is disciplined) into one receiver at a time and track its
frequency once a second. The Allan deviation of the fractional frequency
over averaging times tau tells the story of the oscillator: white noise
falls as 1/sqrt(tau), a floor (flicker) shows how stable it can be, a
rise means drift (temperature). The RTL Blog V3's TCXO, the NooElec's
crystal, the Airspy R2 and the bladeRF's VCTCXO all land at very different
places: a physics lab experiment with what is on the desk, and the numbers
tell which radio to give the TDOA or the hydrogen-line job.
"""

from __future__ import annotations

import numpy as np

from ._common import read_csv2, rng

META = {
    "name": "clocks",
    "title": "Allan deviation of every radio vs the GPSDO",
    "hardware": "10 MHz GPSDO (its harmonic as test carrier) and each radio in turn",
    "input": "CSV of t, frequency (Hz) of the tracked carrier, or a SigMF recording",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "Which radio's oscillator is best, for how long, and how much it drifts",
    "references": [
        ("Allan variance (Wikipedia)", "https://en.wikipedia.org/wiki/Allan_variance"),
    ],
}


def adev(y: np.ndarray, tau0: float, taus: list[int] | None = None) -> list[dict]:
    """Overlapping Allan deviation of fractional frequency samples y (spacing tau0)."""
    n = len(y)
    if taus is None:
        taus = [m for m in (2**k for k in range(20)) if m <= n // 3]
    x = np.concatenate([[0.0], np.cumsum(y)]) * tau0  # phase (s)
    out = []
    for m in taus:
        d = x[2 * m :] - 2 * x[m:-m] + x[: -2 * m]
        if len(d) < 1:
            break
        var = np.mean(d**2) / (2 * (m * tau0) ** 2)
        out.append({"tau_s": m * tau0, "adev": float(np.sqrt(var)), "n": len(d)})
    return out


def carrier_frequency(iq: np.ndarray, rate: float, block_s: float = 1.0) -> np.ndarray:
    """Frequency of the strongest carrier per block from its phase slope (sub-Hz)."""
    n = int(rate * block_s)
    blocks = len(iq) // n
    spec = np.abs(np.fft.fft(iq[:n]))
    f0 = np.fft.fftfreq(n, 1 / rate)[int(np.argmax(spec))]
    t = np.arange(len(iq)) / rate
    z = iq * np.exp(-2j * np.pi * f0 * t)
    dec = z[: blocks * n].reshape(blocks, -1).reshape(blocks, 100, -1).mean(axis=2).ravel()
    ph = np.unwrap(np.angle(dec))
    dt = block_s / 100
    return f0 + np.array([np.polyfit(np.arange(100) * dt, ph[i * 100 : (i + 1) * 100], 1)[0] for i in range(blocks)]) / (2 * np.pi)  # fmt: skip


def summary(freq_hz: np.ndarray, nominal: float, tau0: float = 1.0) -> dict:
    y = freq_hz / nominal - 1
    curve = adev(y, tau0)
    best = min(curve, key=lambda r: r["adev"]) if curve else None
    drift = np.polyfit(np.arange(len(y)) * tau0, y, 1)[0] * 3600 * 1e9 if len(y) > 2 else 0.0
    return {
        "offset_ppm": float(np.mean(y) * 1e6),
        "drift_ppb_per_hour": float(drift),
        "adev": curve,
        "best": best,
    }


def simulate(seed=1, seconds=4000, white=2e-9, walk=6e-11, ppm=1.3):
    """Fractional frequency: offset + white FM + random walk FM."""
    r = rng(seed)
    y = ppm * 1e-6 + r.normal(0, white, seconds) + np.cumsum(r.normal(0, walk, seconds))
    return y


def demo(seed: int = 1) -> dict:
    nominal = 100e6
    res = summary(nominal * (1 + simulate(seed)), nominal)
    a = {round(r["tau_s"]): r["adev"] for r in res["adev"]}
    # white FM: adev(1 s) ~ white; it falls first, then random walk turns it up
    falling = a[16] < a[1] / 3
    rising = max(v for k, v in a.items() if k >= 256) > res["best"]["adev"] * 1.15
    res["adev"] = res["adev"][::2]
    res["ok"] = bool(abs(res["offset_ppm"] - 1.3) < 0.01 and falling and rising)
    return res


def run(path: str, opts: dict) -> dict:
    nominal = float(opts.get("nominal", 0))
    if str(path).endswith(".csv"):
        t, f = read_csv2(path)
        tau0 = float(np.median(np.diff(t))) if len(t) > 1 else 1.0
    else:
        from ._common import read_iq

        iq, rate, centre = read_iq(path)
        f = centre + carrier_frequency(iq, rate)
        tau0 = 1.0
    return summary(f, nominal or float(np.median(f)), tau0)

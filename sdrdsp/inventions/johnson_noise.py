"""Johnson noise thermometer: your radio's noise figure from a resistor in hot and cold water.

Every resistor hisses: its noise power is k T B, proportional to its
absolute temperature (Johnson-Nyquist noise). Put a 50 ohm terminator on
the radio's input, dip it (in a sealed bag) in ice water, then at room
temperature, then in hot water, and record a few seconds each time. The
noise the radio reports is

    P = G k B (T + T_rx)

a straight line in T. Its slope is the radio's gain, and where it
crosses zero is -T_rx: the radio's own noise temperature, so the noise
figure is 10 log10(1 + T_rx / 290 K). A perfect radio's line would cross
zero at absolute zero (-273.15 C); yours crosses lower, by exactly its
noise temperature. The Airspy R2 (about 3.5 dB) shows the hot water
clearly; a HackRF without its amplifier is near 10 dB and needs its amp on
(and longer recordings) to see 100 degrees in its own hiss.

Receive only: nothing is connected but a resistor.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ._common import cnoise, read_iq, rng

META = {
    "name": "johnson-noise",
    "title": "Johnson noise thermometer: noise figure from a hot and cold resistor",
    "hardware": "Airspy R2 or HackRF, a 50 ohm terminator, ice water and hot water, a thermometer",
    "input": "CSV of temperature (C), noise power (dB) or recording path, one row per temperature",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "Thermal noise is a straight line in temperature: its zero crossing is your radio's noise",
    "references": [
        (
            "Johnson-Nyquist noise (Wikipedia)",
            "https://en.wikipedia.org/wiki/Johnson%E2%80%93Nyquist_noise",
        ),
        ("Y-factor (Wikipedia)", "https://en.wikipedia.org/wiki/Y-factor"),
    ],
}

T0 = 290.0
ZERO_C = 273.15


def noise_power_db(iq: np.ndarray, rate: float, nfft: int = 4096) -> float:
    """Noise power density (dB, arbitrary units) from the middle of the band, ignoring
    the DC spike and spurs (median of an averaged spectrum)."""
    n = min(nfft, len(iq))
    if n < 64:
        raise ValueError("recording too short to measure noise")
    segs = len(iq) // n
    w = np.hanning(n)
    spec = (np.abs(np.fft.fft(iq[: segs * n].reshape(segs, n) * w, axis=1)) ** 2).mean(axis=0)
    f = np.abs(np.fft.fftfreq(n))
    keep = (f > 0.02) & (f < 0.4)  # away from DC and the filter edges
    return float(10 * math.log10(np.median(spec[keep]) / (w**2).sum()))


def fit(temps_c: np.ndarray, power_db: np.ndarray) -> dict:
    """Straight line P = g (T + T_rx) through the points (P linear, T kelvin)."""
    t = np.asarray(temps_c, float) + ZERO_C
    p = 10 ** (np.asarray(power_db, float) / 10)
    if len(t) < 2 or np.ptp(t) < 5:
        raise ValueError("need at least two temperatures, 5 degrees or more apart")
    g, c = np.polyfit(t, p, 1)
    if g <= 0:
        raise ValueError("noise did not rise with temperature: is the terminator on the input?")
    t_rx = c / g
    resid = p - (g * t + c)
    out = {
        "points": len(t),
        "receiver_noise_temp_k": float(t_rx),
        "noise_figure_db": float(10 * math.log10(1 + t_rx / T0)) if t_rx > -T0 else None,
        "zero_crossing_c": float(-t_rx - ZERO_C),
        "linearity_percent": float(100 * np.sqrt(np.mean(resid**2)) / np.mean(p)),
        "gain_db_per_k": float(10 * math.log10(g)),
    }
    if len(t) >= 2:  # the classic two-point Y-factor between the coldest and hottest
        i, j = int(np.argmin(t)), int(np.argmax(t))
        y = p[j] / p[i]
        out["y_factor_db"] = float(10 * math.log10(y))
        out["y_factor_noise_temp_k"] = float((t[j] - y * t[i]) / (y - 1))
    if t_rx < 0:
        out["note"] = (
            "negative noise temperature: the readings moved for another reason (gain drift?)"
        )
    return out


def simulate(seed=1, t_rx=450.0, temps=(0.0, 22.0, 60.0, 98.0), rate=2.5e6, seconds=0.5):
    """Recordings of a terminator at each temperature through a radio with noise t_rx."""
    r = rng(seed)
    n = int(rate * seconds)
    rows = []
    for tc in temps:
        power = 1e-3 * (tc + ZERO_C + t_rx)
        x = cnoise(r, n, power)
        rows.append((tc, noise_power_db(x, rate)))
    return rows


def demo(seed: int = 1) -> dict:
    rows = simulate(seed)
    res = fit(np.array([a for a, _ in rows]), np.array([b for _, b in rows]))
    truth_nf = 10 * math.log10(1 + 450.0 / T0)
    res["truth"] = {"receiver_noise_temp_k": 450.0, "noise_figure_db": truth_nf}
    res["ok"] = bool(abs(res["noise_figure_db"] - truth_nf) < 0.35)
    return res


def read_table(path: str) -> tuple[np.ndarray, np.ndarray]:
    """Rows of `temperature, power_db` or `temperature, recording.sigmf-meta`."""
    base = Path(path).parent
    temps, power = [], []
    for line in Path(path).read_text().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 2 or line.lstrip().startswith("#"):
            continue
        try:
            tc = float(parts[0])
        except ValueError:
            continue  # header
        if not math.isfinite(tc):
            continue
        try:
            pdb = float(parts[1])
        except ValueError:
            rec = Path(parts[1])
            rec = rec if rec.is_absolute() else base / rec
            iq, rate, _ = read_iq(rec)
            pdb = noise_power_db(iq, rate)
        if math.isfinite(pdb):
            temps.append(tc)
            power.append(pdb)
    return np.array(temps), np.array(power)


def run(path: str, opts: dict) -> dict:
    t, p = read_table(path)
    return fit(t, p)

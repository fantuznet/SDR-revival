"""The "photon detector": 21 cm hydrogen line and Sun radiometry.

Neutral hydrogen in the Milky Way emits at 1420.405751768 MHz. With a small
dish (or a horn), an LNA and the Airspy R2 the line shows up after a few
minutes of averaging as a bump a few percent above the noise. Its Doppler
shift gives the gas's radial velocity: pointing along the galactic plane
and repeating at several longitudes traces the rotation curve of the Milky
Way (and hints at dark matter).

The same code is a total-power radiometer: Y-factor system temperature
(hot = trees, cold = sky), and drift scans of the Sun through a satellite
dish (Ku band LNB, 10-12 GHz, into the Airspy or HackRF at 1-2 GHz IF)
give the dish's beamwidth. And because this is a photon detector after
all: `photons_per_second` turns a received power into photons per second.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import C, read_csv2, rng

H_PLANCK = 6.62607015e-34
K_BOLTZ = 1.380649e-23
F_HI = 1_420_405_751.768  # Hz

META = {
    "name": "hydrogen",
    "title": "Photon detector: 21 cm hydrogen line, Sun drift scans",
    "hardware": "Airspy R2 + LNA + 1420 MHz filter + dish or horn; the satellite dish with its LNB for Sun scans; GPSDO helps long averages",
    "input": "SigMF recording near 1420.4 MHz (or a drift-scan CSV of t, power)",
    "inventiveness": 5,
    "usefulness": 3,
    "difficulty": 3,
    "summary": "Detect galactic hydrogen, measure its velocity, count photons, measure the dish on the Sun",
    "references": [
        ("Hydrogen line (Wikipedia)", "https://en.wikipedia.org/wiki/Hydrogen_line"),
        ("Society of Amateur Radio Astronomers", "https://www.radio-astronomy.org/"),
    ],
}


def photons_per_second(power_dbm: float, freq_hz: float = F_HI) -> float:
    """How many photons a received power is: P / (h f)."""
    return 10 ** (power_dbm / 10) * 1e-3 / (H_PLANCK * freq_hz)


def noise_power_dbm(t_kelvin: float, bandwidth_hz: float) -> float:
    """kTB in dBm."""
    return 10 * math.log10(K_BOLTZ * t_kelvin * bandwidth_hz / 1e-3)


def y_factor_tsys(p_hot: float, p_cold: float, t_hot=290.0, t_cold=10.0) -> float:
    """System temperature (K) from linear powers on a hot and a cold load."""
    y = p_hot / p_cold
    return (t_hot - y * t_cold) / (y - 1)


def average_spectrum(iq: np.ndarray, nfft: int = 1024) -> np.ndarray:
    """Mean power spectrum over all full frames (Welch, Hann window), DC centred."""
    frames = len(iq) // nfft
    x = iq[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    return np.fft.fftshift((np.abs(np.fft.fft(x, axis=1)) ** 2).mean(axis=0))


def find_line(
    spec: np.ndarray,
    rate: float,
    centre: float,
    rest: float = F_HI,
    mask_hz: float = 300e3,
    smooth_hz: float = 40e3,
) -> dict:
    """Flatten the band shape with a polynomial fitted away from the line; find the line.

    The line is tens of kHz wide, so the flattened spectrum is smoothed over
    `smooth_hz` before the search: noise drops, the line stays.
    """
    n = len(spec)
    f = centre + (np.arange(n) - n // 2) * rate / n
    edge = int(0.08 * n)  # analogue filter roll-off
    keep = np.zeros(n, bool)
    keep[edge : n - edge] = True
    fit_on = keep & (np.abs(f - rest) > mask_hz)
    x = (f - centre) / rate
    if fit_on.sum() < 24:
        raise ValueError(
            f"the recording is too narrow ({rate:g} S/s) to see the line and the band around it: record 2.4 MS/s"
        )
    coef = np.polyfit(x[fit_on], spec[fit_on], 5)
    rel = spec / np.polyval(coef, x) - 1
    width = max(1, int(smooth_hz / (rate / n))) // 2 * 2 + 1  # odd: no shift
    rel = np.convolve(rel, np.ones(width) / width, mode="same")
    rel[~keep] = 0
    noise = float(np.std(rel[fit_on]))
    k = int(np.argmax(np.where(np.abs(f - rest) <= mask_hz, rel, -np.inf)))
    lo, hi = max(k - 6, 0), min(k + 7, n)
    w = np.clip(rel[lo:hi], 0, None)
    f_peak = float((f[lo:hi] * w).sum() / w.sum()) if w.sum() > 0 else float(f[k])
    return {
        "peak_hz": f_peak,
        "excess_percent": 100 * float(rel[k]),
        "snr": float(rel[k] / noise) if noise else None,
        "radial_velocity_kms": C * (rest - f_peak) / rest / 1e3,
        "detected": bool(noise and rel[k] / noise > 5),
    }


def drift_beamwidth(t_s: np.ndarray, power: np.ndarray, dec_deg: float) -> dict:
    """FWHM (degrees) of a source drifting through the beam: Gaussian fit in log power."""
    p = power - np.median(power[: max(3, len(power) // 10)])
    k = int(np.argmax(p))
    top = p > 0.5 * p[k]
    coef = np.polyfit(t_s[top] - t_s[k], np.log(p[top]), 2)
    sigma_s = math.sqrt(-1 / (2 * coef[0]))
    fwhm_s = 2.3548 * sigma_s
    deg_per_s = 360 / 86164.0905 * math.cos(math.radians(dec_deg))
    return {"transit_s": float(t_s[k]), "fwhm_s": fwhm_s, "beamwidth_deg": fwhm_s * deg_per_s}


def simulate(seed=1, rate=2.4e6, centre=F_HI + 200e3, nfft=256, frames=30000, v_kms=25.0):
    """Band-shaped noise with a 5 % hydrogen bump (galactic plane, 1-2 m dish) receding at `v_kms`."""
    r = rng(seed)
    f = centre + (np.arange(nfft) - nfft // 2) * rate / nfft
    shape = 1 + 0.3 * np.cos(2 * np.pi * (f - centre) / rate) + 0.1 * ((f - centre) / rate)
    f_line = F_HI * (1 - v_kms * 1e3 / C)
    shape *= 1 + 0.05 * np.exp(-0.5 * ((f - f_line) / 25e3) ** 2)
    spec = np.fft.ifftshift(np.sqrt(shape))
    z = r.normal(size=(frames, nfft)) + 1j * r.normal(size=(frames, nfft))
    return np.fft.ifft(z * spec, axis=1).ravel()


def demo(seed: int = 1) -> dict:
    rate, centre, v = 2.4e6, F_HI + 200e3, 25.0
    iq = simulate(seed, rate, centre, v_kms=v)
    line = find_line(average_spectrum(iq, 256), rate, centre)
    t = np.arange(0, 1800, 5.0)  # a 30 min Sun drift scan, 1.6 deg beam
    sun = 1 + 4 * np.exp(-0.5 * ((t - 900) / (1.6 / 2.3548 / (360 / 86164 * 0.92))) ** 2)
    beam = drift_beamwidth(t, sun + rng(seed).normal(0, 0.02, len(t)), dec_deg=-23.2)
    return {
        "truth": {"radial_velocity_kms": v, "excess_percent": 5.0, "beamwidth_deg": 1.6},
        "line": line,
        "sun_scan": beam,
        "photons_per_second_at_minus_100_dbm": photons_per_second(-100),
        "tsys_k_example": y_factor_tsys(2.0, 1.0),
        "ok": bool(
            line["detected"]
            and abs(line["radial_velocity_kms"] - v) < 2
            and abs(beam["beamwidth_deg"] - 1.6) < 0.1
        ),
    }


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".csv"):
        t, p = read_csv2(path)
        return drift_beamwidth(t, p, float(opts.get("dec", 0)))
    from ._common import read_iq

    iq, rate, freq = read_iq(path)
    nfft = int(float(opts.get("nfft", 1024)))
    if not 64 <= nfft <= len(iq):
        raise ValueError(f"nfft={nfft}: give 64 up to the recording length ({len(iq)})")
    return find_line(average_spectrum(iq, nfft), rate, float(opts.get("centre", freq)))

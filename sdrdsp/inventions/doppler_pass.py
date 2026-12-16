"""Satellite Doppler: measure a satellite's closest approach (and your dongle's error).

A satellite beacon sweeps from above to below its nominal frequency as it
passes: the S-curve's height is its speed, its steepness at the middle is
how close it came. Fitting a straight-line pass to the curve,

    f(t) = f0 * (1 - v^2 (t - t0) / (c * sqrt(d^2 + v^2 (t - t0)^2)))

gives the time of closest approach t0, the minimum distance d, the
relative speed v and the true centre f0. If the beacon's frequency is
published, f0 minus that is your receiver's error: a GPS-free ppm check
with a $30 stick. With the GPSDO on the Airspy or HackRF the fit becomes
precise enough to check the orbital elements (TLE) by yourself.

Peak tracking works on any recording (CW or FM beacon, e.g. cubesats on
435-438 MHz, NOAA/Meteor on 137 MHz).
"""

from __future__ import annotations

import numpy as np

from ._common import C, read_csv2, rng

META = {
    "name": "doppler-pass",
    "title": "Satellite closest approach from Doppler",
    "hardware": "Any receiver + the satellite/UHF antenna; GPSDO makes it metrology",
    "input": "SigMF recording of a pass (beacon near the centre), or a CSV of t, f",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 3,
    "summary": "Time and distance of closest approach and your receiver's ppm error from one satellite pass",
    "references": [
        ("SatNOGS", "https://satnogs.org/"),
        ("CelesTrak orbital elements", "https://celestrak.org/"),
    ],
}


def track_peak(iq: np.ndarray, rate: float, frame_s: float = 1.0, centre: float = 0.0):
    """Strongest frequency (Hz, absolute if `centre` given) once per frame."""
    nfft = int(rate * frame_s)
    if nfft < 16:
        raise ValueError(f"frame={frame_s:g} s is too short at {rate:g} S/s")
    frames = len(iq) // nfft
    x = iq[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    p = np.abs(np.fft.fft(x, axis=1)) ** 2
    f = np.fft.fftfreq(nfft, 1 / rate)
    k = p.argmax(axis=1)
    t = (np.arange(frames) + 0.5) * frame_s
    return t, centre + f[k]


def model(p: np.ndarray, t: np.ndarray) -> np.ndarray:
    f0, t0, v, d = p
    dt = t - t0
    return f0 * (1 - v * v * dt / (C * np.sqrt(d * d + v * v * dt * dt)))


def fit(t: np.ndarray, f: np.ndarray, iters: int = 50) -> dict:
    """Gauss-Newton fit of the straight-line pass; robust starting point from the curve."""
    ok = np.isfinite(t) & np.isfinite(f)
    t, f = np.asarray(t)[ok], np.asarray(f)[ok]
    if len(t) < 8 or np.ptp(t) <= 0:
        raise ValueError(f"only {len(t)} frequency points: record the whole pass (minutes)")
    f0 = (f.max() + f.min()) / 2
    v = (f.max() - f.min()) / 2 / f0 * C
    k = int(np.argmin(np.abs(f - f0)))
    slope = np.gradient(f, t)[max(1, min(k, len(t) - 2))]
    d = abs(f0 * v * v / (C * slope)) if slope else 1e6
    p = np.array([f0, t[k], v, d], float)
    scale = np.array([1.0, 1.0, 100.0, 1e4])
    for _ in range(iters):
        r = f - model(p, t)
        jac = np.empty((len(t), 4))
        for i in range(4):
            dp = np.zeros(4)
            dp[i] = 1e-4 * scale[i]
            jac[:, i] = (model(p + dp, t) - model(p - dp, t)) / (2 * dp[i])
        step, *_ = np.linalg.lstsq(jac, r, rcond=None)
        p = p + step
        p[3] = abs(p[3])
        if np.all(np.abs(step) < 1e-6 * scale):
            break
    rms = float(np.sqrt(np.mean((f - model(p, t)) ** 2)))
    return {
        "f0_hz": float(p[0]),
        "tca_s": float(p[1]),
        "speed_kms": float(p[2]) / 1e3,
        "closest_km": float(p[3]) / 1e3,
        "residual_hz": rms,
    }


def simulate(seed=1, f_nominal=437.8e6, ppm=12.0, v=7300.0, d=650e3, tca=300.0):
    r = rng(seed)
    t = np.arange(0, 600, 2.0)
    true = model(np.array([f_nominal * (1 + ppm * 1e-6), tca, v, d]), t)
    return t, true + r.normal(0, 30, len(t))


def demo(seed: int = 1) -> dict:
    t, f = simulate(seed)
    res = fit(t, f)
    res["ppm_vs_nominal"] = (res["f0_hz"] / 437.8e6 - 1) * 1e6
    res["truth"] = {"tca_s": 300, "closest_km": 650, "speed_kms": 7.3, "ppm": 12}
    res["ok"] = bool(
        abs(res["tca_s"] - 300) < 2
        and abs(res["closest_km"] - 650) < 30
        and abs(res["ppm_vs_nominal"] - 12) < 0.3
    )
    return res


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".csv"):
        t, f = read_csv2(path)
    else:
        from ._common import read_iq

        iq, rate, freq = read_iq(path)
        t, f = track_peak(iq, rate, float(opts.get("frame", 1.0)), freq)
    res = fit(t, f)
    if opts.get("nominal"):
        res["ppm_vs_nominal"] = (res["f0_hz"] / float(opts["nominal"]) - 1) * 1e6
    return res

"""Solar flares from your desk: sudden ionospheric disturbances (SID) on VLF.

Military VLF transmitters (e.g. DHO38 in Germany on 23.4 kHz, ICV in
Sardinia on 20.27 kHz, both continuous) reach Switzerland by bouncing off the
ionosphere's D layer. During the day the Sun's X-rays thicken that layer;
when a solar flare goes off, the received amplitude jumps within minutes
and relaxes over half an hour or more. Logging the carrier level all day
shows sunrise and sunset steps and every C, M and X class flare, to compare
with the GOES satellites' X-ray curve. Stanford's SuperSID network does
exactly this with a sound card; here the bladeRF XB-200 or the sound card
feeds the same physics.

Only the carrier's strength is measured; the content (encrypted anyway)
is never touched.
"""

from __future__ import annotations

import numpy as np

from ._common import fft_filter, read_csv2, rng

META = {
    "name": "sid",
    "title": "Solar flare detector (VLF sudden ionospheric disturbances)",
    "hardware": "bladeRF x115 + XB-200 or the sound card, a 1 m loop or long wire; GPSDO adds phase",
    "input": "CSV of t (s), amplitude (dB) of a VLF carrier, or a SigMF recording",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 2,
    "summary": "Catch solar flares as sudden jumps in a distant VLF transmitter's strength",
    "references": [
        ("Stanford SuperSID", "http://solar-center.stanford.edu/SID/"),
        ("NOAA SWPC GOES X-ray flux", "https://www.swpc.noaa.gov/products/goes-x-ray-flux"),
    ],
}


def carrier_level(iq: np.ndarray, rate: float, offset: float, step_s: float = 10.0):
    """Carrier amplitude (dB) at `offset` Hz every `step_s` seconds."""
    x = fft_filter(iq, rate, offset - 50, offset + 50)
    n = int(rate * step_s)
    if n < 1:
        raise ValueError(f"step={step_s:g} s is shorter than one sample")
    k = len(x) // n
    p = (np.abs(x[: k * n]) ** 2).reshape(k, n).mean(axis=1)
    return np.arange(k) * step_s, 10 * np.log10(p + 1e-30)


def flares(t: np.ndarray, level_db: np.ndarray, rise_db: float = 3.0, rise_s: float = 900.0):
    """Sudden rises: level climbs >= rise_db within rise_s, above the slow daily trend."""
    dt = float(np.median(np.diff(t)))
    w = max(3, int(3 * 3600 / dt))  # 3 h running median: sunrise/sunset trend
    pad = np.pad(level_db, w // 2, mode="edge")
    trend = np.array([np.median(pad[i : i + w]) for i in range(len(level_db))])
    resid = level_db - trend
    lag = max(1, int(rise_s / dt))
    jump = resid[lag:] - resid[:-lag]
    out, i = [], 0
    while i < len(jump):
        if jump[i] >= rise_db:
            j = i + lag + int(np.argmax(resid[i + lag : i + 3 * lag]))
            peak = resid[j]
            half = (
                j + int(np.argmax(resid[j:] < peak / 2))
                if np.any(resid[j:] < peak / 2)
                else len(t) - 1
            )
            out.append(
                {
                    "start_s": float(t[i]),
                    "peak_s": float(t[j]),
                    "rise_db": float(peak - resid[i]),
                    "decay_half_s": float(t[half] - t[j]),
                }
            )
            i = half + lag
        else:
            i += 1
    return out


def simulate(seed=1, step=10.0):
    """24 h of a VLF carrier: night level, day level, sunrise/sunset steps, two flares."""
    r = rng(seed)
    t = np.arange(0, 86400, step)
    h = t / 3600
    day = 1 / (1 + np.exp(-(h - 7.5) * 3)) - 1 / (1 + np.exp(-(h - 16.8) * 3))
    level = -60 + 6 * day + r.normal(0, 0.3, len(t))
    truth = []
    for start, amp in ((10.25 * 3600, 6.0), (14.0 * 3600, 4.0)):
        rise = np.clip((t - start) / 300, 0, 1)
        decay = np.exp(-np.clip(t - start - 300, 0, None) / 1800)
        level += amp * rise * decay
        truth.append(start)
    return t, level, truth


def demo(seed: int = 1) -> dict:
    t, level, truth = simulate(seed)
    found = flares(t, level)
    hits = sum(any(abs(f["start_s"] - s) < 900 for f in found) for s in truth)
    return {"truth_start_s": truth, "flares": found, "ok": bool(hits == 2 and len(found) == 2)}


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".csv"):
        t, level = read_csv2(path)
    else:
        from ._common import read_iq

        iq, rate, _ = read_iq(path)
        t, level = carrier_level(iq, rate, float(opts.get("offset", 0)), float(opts.get("step", 1)))
    return {"flares": flares(t, level, float(opts.get("rise", 3)))}

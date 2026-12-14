"""Meteor scatter counter on the GRAVES space-surveillance radar (143.050 MHz).

GRAVES, near Dijon (a few hundred km from western Switzerland), transmits a continuous
carrier on 143.050 MHz towards the southern sky. Normally it is below the
horizon from here; when a meteor burns up ~100 km high, its ionised trail
reflects the carrier for 0.1 to several seconds: a "ping". Tune a USB
receiver 1 kHz below (143.049 MHz) and pings appear as short tones near
1 kHz, Doppler-shifted by the trail's motion.

Counting pings per hour shows the daily cycle (more after midnight, when
our side of the Earth faces forward) and the meteor showers: the Geminids
peak around 13-14 December, the Perseids around 12 August.
"""

from __future__ import annotations

import numpy as np

from ._common import cnoise, rng

META = {
    "name": "meteors",
    "title": "Meteor scatter counter (GRAVES radar)",
    "hardware": "Any receiver + a 2 m Yagi or the VHF vertical pointed at Dijon; GPSDO optional for Doppler",
    "input": "SigMF recording tuned 1 kHz below 143.050 MHz (or any CW illuminator)",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "Count meteors day and night; watch the Geminids and Perseids rise and fall",
    "references": [
        ("GRAVES (Wikipedia)", "https://en.wikipedia.org/wiki/Graves_(system)"),
        ("International Meteor Organization", "https://www.imo.net/"),
    ],
}


def pings(
    iq: np.ndarray,
    rate: float,
    tone: float = 1000.0,
    span: float = 300.0,
    frame_s: float = 0.05,
    snr_db: float = 14.0,
    merge_s: float = 0.6,
) -> list[dict]:
    """Meteor pings near `tone` Hz: start, duration, peak SNR and Doppler offset.

    Frames above `snr_db` form a ping; pieces closer than `merge_s` (the
    fading tail of one trail) are one ping.
    """
    nfft = int(rate * frame_s)
    frames = len(iq) // nfft
    x = iq[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    p = np.abs(np.fft.fftshift(np.fft.fft(x, axis=1), axes=1)) ** 2
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    band = np.abs(f - tone) <= span
    floor = np.median(p[:, band], axis=0)  # per bin: steady carriers and birdies go away
    snr = 10 * np.log10(p[:, band] / (floor + 1e-30) + 1e-30)
    peak = snr.max(axis=1)
    hot = peak > snr_db
    out, start = [], None
    for i in range(frames + 1):
        if i < frames and hot[i]:
            start = i if start is None else start
        elif start is not None:
            seg = snr[start:i]
            k = np.unravel_index(int(np.argmax(seg)), seg.shape)
            if out and start * frame_s - (out[-1]["t_s"] + out[-1]["duration_s"]) < merge_s:
                out[-1]["duration_s"] = i * frame_s - out[-1]["t_s"]
                start = None
                continue
            out.append(
                {
                    "t_s": start * frame_s,
                    "duration_s": (i - start) * frame_s,
                    "peak_snr_db": float(seg[k]),
                    "doppler_hz": float(f[band][k[1]] - tone),
                }
            )
            start = None
    return out


def hourly(events: list[dict], t0_unix: float = 0.0) -> dict[str, int]:
    """Counts per UTC hour ("HH")."""
    import time

    out: dict[str, int] = {}
    for e in events:
        h = time.strftime("%H", time.gmtime(t0_unix + e["t_s"]))
        out[h] = out.get(h, 0) + 1
    return out


def simulate(seed=1, seconds=120.0, rate=8000.0, count=6):
    r = rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = cnoise(r, n)
    x += 3.0 * np.exp(2j * np.pi * 1180 * t)  # a birdie that never stops
    truth = []
    starts = 5 + np.cumsum(r.uniform(6, (seconds - 15) / count, count))  # pings apart
    for t0 in starts:
        dur = float(r.uniform(0.2, 3.0))
        dop = float(r.normal(0, 40))
        amp = 10 ** (r.uniform(18, 30) / 20)
        env = np.exp(-np.clip(t - t0, 0, None) / (dur / 3)) * (t >= t0)
        x += amp * env * np.exp(2j * np.pi * (1000 + dop) * t)
        truth.append({"t_s": float(t0), "doppler_hz": dop})
    return x, truth


def demo(seed: int = 1) -> dict:
    x, truth = simulate(seed)
    found = pings(x, 8000.0)
    matched = sum(any(abs(f["t_s"] - tr["t_s"]) < 0.2 for f in found) for tr in truth)
    return {
        "truth": truth,
        "found": found,
        "ok": bool(matched == len(truth) and len(found) == len(truth)),
    }


def run(path: str, opts: dict) -> dict:
    from ._common import read_iq

    iq, rate, _ = read_iq(path)
    ev = pings(iq, rate, float(opts.get("tone", 1000)), snr_db=float(opts.get("snr", 14)))
    return {"pings": ev, "count": len(ev), "per_hour": hourly(ev, float(opts.get("t0", 0)))}

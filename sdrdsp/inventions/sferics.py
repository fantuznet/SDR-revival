"""Lightning sferics: hear thunderstorms 1000 km away at very low frequency.

A lightning stroke radiates a huge impulse that travels around the globe in
the Earth-ionosphere waveguide below 30 kHz. A long wire or a loop into
the bladeRF's XB-200 transverter (it tunes down to 60 kHz; set 10 kHz and
take the baseband) or into a PC sound card records "sferics": sharp clicks
a millisecond long, dozens per second when a storm is active.

This counts them (impulses well above the median envelope, with a dead
time), gives a rate per minute and a strength histogram. With two or more
GPSDO-timed nodes the arrival times feed the TDOA solver, as the
Blitzortung network does across Europe.
"""

from __future__ import annotations

import numpy as np

from ._common import fft_filter, rng

META = {
    "name": "sferics",
    "title": "Lightning sferics counter (VLF)",
    "hardware": "bladeRF x115 + XB-200 (or the sound card) and a 10-30 m wire or a 1 m loop; GPSDO for multi-node timing",
    "input": "SigMF recording (real or complex) or a WAV, 20-200 kS/s",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 2,
    "summary": "Count lightning strokes from storms across Europe; clock them with the GPSDO for location",
    "references": [
        ("Blitzortung", "https://www.blitzortung.org/"),
        (
            "Radio atmospheric signal (Wikipedia)",
            "https://en.wikipedia.org/wiki/Radio_atmospheric_signal",
        ),
    ],
}


def strokes(x: np.ndarray, rate: float, k: float = 12.0, dead_s: float = 0.005) -> list[dict]:
    """Impulses above k x median envelope (after cutting mains hum below 1 kHz)."""
    if np.iscomplexobj(x):
        x = x.real
    y = fft_filter(x - x.mean(), rate, 1000.0, min(rate / 2, 40e3))
    env = np.abs(y)
    thr = k * np.median(env)
    above = np.flatnonzero(env > thr)
    out = []
    last = -np.inf
    dead = int(dead_s * rate)
    for i in above:
        if i - last > dead:
            j = min(len(env), i + dead)
            p = i + int(np.argmax(env[i:j]))
            out.append({"t_s": p / rate, "strength_db": 20 * np.log10(env[p] / thr)})
            last = i
    return out


def summary(ev: list[dict], seconds: float) -> dict:
    hist = np.histogram([e["strength_db"] for e in ev], bins=[0, 3, 6, 10, 20, 100])[0]
    return {
        "strokes": len(ev),
        "per_minute": 60 * len(ev) / seconds if seconds else None,
        "strength_histogram_db": dict(
            zip(["0-3", "3-6", "6-10", "10-20", "20+"], [int(h) for h in hist], strict=True)
        ),
        "first": ev[:5],
    }


def simulate(seed=1, seconds=30.0, rate=48000.0, count=40):
    r = rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    x = r.normal(0, 0.01, n) + 0.3 * np.sin(2 * np.pi * 50 * t) + 0.1 * np.sin(2 * np.pi * 150 * t)
    times = np.sort(r.uniform(0.5, seconds - 0.5, count))
    for t0 in times:
        i = int(t0 * rate)
        m = int(0.002 * rate)
        tt = np.arange(m) / rate
        f = r.uniform(5e3, 12e3)
        x[i : i + m] += r.uniform(0.3, 2) * np.exp(-tt / 3e-4) * np.sin(2 * np.pi * f * tt)
    return x, times


def demo(seed: int = 1) -> dict:
    x, times = simulate(seed)
    ev = strokes(x, 48000.0)
    found = np.array([e["t_s"] for e in ev])
    hits = sum(bool(len(found) and np.min(np.abs(found - t)) < 0.003) for t in times)
    res = summary(ev, 30.0)
    res["truth"] = len(times)
    res["ok"] = bool(hits >= len(times) - 2 and len(ev) <= len(times) + 2)
    return res


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".wav"):
        import wave

        with wave.open(str(path)) as w:
            rate = float(w.getframerate())
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
            x = x[:: w.getnchannels()]
    else:
        from ._common import read_iq

        x, rate, _ = read_iq(path)
    return summary(strokes(x, rate, float(opts.get("k", 12))), len(x) / rate)

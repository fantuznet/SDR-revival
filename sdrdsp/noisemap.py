"""Noise floor and gain map of one radio and antenna across bands.

For every band and every gain it steps the radio across the band, records a
short burst at each step and measures:

    floor_db    median spectrum level (dBFS per FFT bin): the noise the radio
                and antenna deliver; it rises with gain until the antenna's
                own noise dominates
    peak_db     strongest signal
    signals     channels standing 10 dB or more over the floor
    clip_pct    samples at full scale: above ~0.01 % the gain is too high

and suggests a gain per band: the highest one that does not clip and keeps
sample peaks 1 dB under full scale. Run it once per antenna on the
same radio and `sdrbox calibrate antennas` ranks the antennas per band.

    sdrdsp noisemap rtlsdr:serial=00000001 --bands 88M:108M,144M:146M --gains 0,20,40
    sdrdsp noisemap simulate --bands 144M:146M,430M:440M              no radio needed

One JSON line per band and gain on stdout. Nothing is transmitted.
"""

from __future__ import annotations

import json
import math

import numpy as np

NFFT = 1024
EDGE = 0.1  # fraction of each capture's edges ignored (filter roll-off)
CLIP = 0.99


def parse_bands(text: str) -> list[tuple[float, float]]:
    from .units import parse_hz

    out = []
    for part in text.split(","):
        lo, sep, hi = part.partition(":")
        if not sep:
            raise ValueError(f"band {part!r} must be start:stop, e.g. 144M:146M")
        a, b = parse_hz(lo), parse_hz(hi)
        if b <= a:
            raise ValueError(f"band {part!r}: stop must be above start")
        out.append((a, b))
    return out


def centres(lo: float, hi: float, rate: float) -> list[float]:
    """Tuning steps that cover lo..hi with the usable middle of each capture."""
    usable = rate * (1 - 2 * EDGE)
    n = max(1, math.ceil((hi - lo) / usable))
    return [lo + usable * (i + 0.5) for i in range(n)]


def analyse(x: np.ndarray) -> dict:
    """Floor, peak, signal count and clipping of one capture."""
    nfft = min(NFFT, len(x))
    blocks = len(x) // nfft
    win = np.hanning(nfft).astype(np.float32)
    acc = np.zeros(nfft)
    for i in range(blocks):
        acc += np.abs(np.fft.fft(x[i * nfft : (i + 1) * nfft] * win)) ** 2
    acc = np.fft.fftshift(acc / max(blocks, 1) / (np.sum(win**2) * nfft))
    db = 10 * np.log10(acc + 1e-30)
    cut = int(nfft * EDGE)
    mid = np.concatenate([db[cut : nfft // 2 - 2], db[nfft // 2 + 3 : nfft - cut]])
    floor = float(np.median(mid))
    over = mid > floor + 10
    # Count runs of bins over the threshold: one run is one signal.
    signals = int(np.sum(over[1:] & ~over[:-1]) + (1 if len(over) and over[0] else 0))
    top = float(np.max(np.abs(x))) if len(x) else 0.0
    clip = float(np.mean((np.abs(x.real) >= CLIP) | (np.abs(x.imag) >= CLIP)) * 100)
    return {
        "floor_db": floor,
        "peak_db": float(mid.max()),
        "signals": signals,
        "clip_pct": clip,
        "top_dbfs": 20 * math.log10(top) if top > 0 else -200.0,
    }


def suggest_gain(rows: list[dict]) -> float | None:
    """Highest gain that does not clip and keeps sample peaks 1 dB under full scale."""
    ok = [r["gain"] for r in rows if r["clip_pct"] < 0.01 and r["top_dbfs"] < -1]
    return max(ok) if ok else None


def simulated(freq: float, rate: float, gain: float, seconds: float, seed: int) -> np.ndarray:
    """Noise that rises with gain, a few carriers, and clipping when overdriven."""
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    floor = -75 + 0.7 * gain + 6 * math.sin(freq / 37e6)  # dBFS of the noise
    sigma = 10 ** (floor / 20) / math.sqrt(2)
    x = rng.normal(0, sigma, n) + 1j * rng.normal(0, sigma, n)
    t = np.arange(n) / rate
    for k in range(int(freq / 7e6) % 4 + 1):
        amp = 10 ** ((-55 + gain + 4 * k) / 20)
        x += amp * np.exp(2j * np.pi * (rate * (0.3 * k - 0.35)) * t)
    x = np.clip(x.real, -1, 1) + 1j * np.clip(x.imag, -1, 1)
    return x.astype(np.complex64)


def sweep(grab, bands, gains, rate: float, dwell: float) -> list[dict]:
    rows = []
    for lo, hi in bands:
        for g in gains:
            parts = [analyse(grab(f, g, dwell)) for f in centres(lo, hi, rate)]
            rows.append(
                {
                    "event": "noisemap",
                    "band": [lo, hi],
                    "gain": g,
                    "steps": len(parts),
                    "floor_db": round(float(np.median([p["floor_db"] for p in parts])), 1),
                    "peak_db": round(max(p["peak_db"] for p in parts), 1),
                    "signals": sum(p["signals"] for p in parts),
                    "clip_pct": round(max(p["clip_pct"] for p in parts), 4),
                    "top_dbfs": round(max(p["top_dbfs"] for p in parts), 1),
                }
            )
    for lo, hi in bands:
        band_rows = [r for r in rows if r["band"] == [lo, hi]]
        best = suggest_gain(band_rows)
        for r in band_rows:
            r["suggested_gain"] = best
    return rows


def cmd_noisemap(args) -> int:
    from .units import parse_hz

    bands = parse_bands(args.bands)
    gains = [float(g) for g in args.gains.split(",")]
    rate = parse_hz(args.rate)
    if args.device == "simulate":

        def grab(f, g, secs):
            return simulated(f, rate, g, secs, seed=int(f) % 9973)
    else:
        from .bench import stream_soapy
        from .devices import parse_spec

        spec = parse_spec(args.device)
        dev = spec.device
        settings = dict(dev.settings)
        for pair in args.setting or []:
            k, _, v = pair.partition("=")
            settings[k] = v

        def grab(f, g, secs):
            _, data = stream_soapy(
                spec.soapy_args(), f, rate, g, settings, secs, keep=int(secs * rate)
            )
            return data

    for row in sweep(grab, bands, gains, rate, args.dwell):
        row.update(device=args.device, antenna=args.antenna, rate=rate)
        print(json.dumps(row), flush=True)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("noisemap", help="noise floor, signals and best gain per band")
    p.add_argument("device", help="rtlsdr[:serial=..], airspy, hackrf, bladerf, or simulate")
    p.add_argument("--bands", required=True, help="start:stop list, e.g. 88M:108M,144M:146M")
    p.add_argument("--gains", default="0,10,20,30,40", help="gains to try (dB)")
    p.add_argument("--rate", default="2.4M")
    p.add_argument("--dwell", type=float, default=0.1, help="seconds per step")
    p.add_argument("--antenna", default="", help="label stored with the results")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_noisemap)

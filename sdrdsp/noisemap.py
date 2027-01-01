"""Noise floor and gain map of one radio and antenna across bands.

For every band and every gain it steps the radio across the band, records a
short burst at each step and measures:

    floor_dbfs_hz   estimated noise density
    peak_dbfs       strongest Welch bin (tone scale)
    floor_db    median spectrum level (dBFS per FFT bin): the noise the radio
                and antenna deliver; it rises with gain until the antenna's
                own noise dominates
    peak_db     strongest signal
    signals     channels standing 10 dB or more over the floor
    clip_pct    samples at full scale: above ~0.01 % the gain is too high
    adc_limited the floor is the radio's own 8-bit steps, not the antenna's
                noise: the gain is too low to judge the antenna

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

from .spectrum import MAX_BINS, MIN_BINS, enbw_bins, levels

NFFT = 1024
EDGE = 0.1  # fraction of each capture's edges ignored (filter roll-off)
CLIP = 0.99
ADC_BITS = {"hackrf": 8, "rtlsdr": 8}  # radios whose sample steps can hide the band noise
ADC_MARGIN_DB = 4.0
MAX_BANDS = 64
MAX_GAINS = 64
MAX_CAPTURES = 1024
MAX_BURST_SAMPLES = 1 << 22  # 32 MiB complex64
MAX_SWEEP_SAMPLES = 1 << 28
MAX_SWEEP_SECONDS = 300  # requested dwell time, excluding warm-up and retunes
AIRSPY_HINT = "Try --rate 3M for an Airspy Mini or --rate 2.5M for an R2."


def parse_bands(text: str) -> list[tuple[float, float]]:
    from .units import parse_hz

    if len(text) > 4096 or text.count(",") >= MAX_BANDS:
        raise ValueError(f"choose up to {MAX_BANDS} bands")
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
    if not 0 <= lo < hi <= 6e9 or not 1 <= rate <= 40e6:
        raise ValueError("choose a band within 0–6 GHz and a rate up to 40 MS/s")
    usable = rate * (1 - 2 * EDGE)
    n = max(1, math.ceil((hi - lo) / usable))
    if n > MAX_CAPTURES:
        raise ValueError(f"more than {MAX_CAPTURES} tuning steps, choose a narrower band")
    width = (hi - lo) / n
    # For a narrow single-frequency survey, leave the target clear of
    # receiver DC without tuning beyond the band (especially at high rates).
    offset = min(width / 4, (usable - width) / 2) if n == 1 else 0.0
    return [lo + width * (i + 0.5) + offset for i in range(n)]


def analyse(
    x: np.ndarray,
    low: float = -0.4,
    high: float = 0.4,
    *,
    rate: float | None = None,
    bins: int = NFFT,
) -> dict:
    """Measure the selected FFT interval (cycles/sample) and ADC clipping.

    Supply the sample rate for comparable density and tone measurements.
    """
    if not MIN_BINS <= bins <= MAX_BINS:
        raise ValueError("invalid noise FFT size")
    if not bins <= len(x) <= MAX_BURST_SAMPLES or not np.isfinite(x).all() or not x.any():
        raise ValueError("noise capture was short, oversized, non-finite or silent")
    nfft = bins
    blocks = len(x) // nfft
    win = np.hanning(nfft).astype(np.float32)
    acc = np.zeros(nfft)
    for i in range(blocks):
        acc += np.abs(np.fft.fft(x[i * nfft : (i + 1) * nfft] * win)) ** 2
    acc = np.fft.fftshift(acc / max(blocks, 1) / (np.sum(win**2) * nfft))
    db = 10 * np.log10(acc + 1e-30)
    offsets = np.arange(nfft) - nfft // 2
    selected = (offsets >= low * nfft) & (offsets < high * nfft) & (np.abs(offsets) > 2)
    if not selected.any():
        raise ValueError("band too narrow for the FFT at this rate, widen it or lower --rate")
    floor = float(np.median(db[selected]))
    reading = {}
    if rate is not None:
        enbw = enbw_bins(win)
        coherent = 10 * np.log10(acc[selected] * enbw + 1e-20)
        reading = levels(coherent, rate, nfft, enbw, blocks)
    over = selected & (db > floor + 10)
    # Count runs of bins over the threshold: one run is one signal.
    signals = int(np.sum(over[1:] & ~over[:-1]) + (1 if len(over) and over[0] else 0))
    top = float(np.max(np.abs(x))) if len(x) else 0.0
    clip = float(np.mean((np.abs(x.real) >= CLIP) | (np.abs(x.imag) >= CLIP)) * 100)
    return {
        **reading,
        "floor_db": floor,
        "peak_db": float(db[selected].max()),
        "signals": signals,
        "clip_pct": clip,
        "top_dbfs": 20 * math.log10(top) if top > 0 else -200.0,
    }


def suggest_gain(rows: list[dict]) -> float | None:
    """Highest gain that does not clip and keeps sample peaks 1 dB under full scale."""
    ok = [r["gain"] for r in rows if r["clip_pct"] < 0.01 and r["top_dbfs"] < -1]
    return max(ok) if ok else None


def adc_floor_db(bits: int, bins: int = NFFT) -> float:
    """Level per FFT bin of the rounding to `bits` in I and Q, in dBFS."""
    step = 2.0 ** (1 - bits)
    return 10 * math.log10(2 * step**2 / 12 / bins)


def _burst_samples(rate: float, dwell: float) -> int:
    if not 1 <= rate <= 40e6 or not 0 < dwell <= 5:
        raise ValueError("choose a positive rate up to 40 MS/s and dwell up to 5 seconds")
    samples = int(rate * dwell)
    if not NFFT <= samples <= MAX_BURST_SAMPLES:
        raise ValueError(
            f"choose --rate and --dwell for {NFFT}–{MAX_BURST_SAMPLES} samples per step"
        )
    return samples


def simulated(freq: float, rate: float, gain: float, seconds: float, seed: int) -> np.ndarray:
    """Noise that rises with gain, a few carriers, and clipping when overdriven."""
    rng = np.random.default_rng(seed)
    n = _burst_samples(rate, seconds)
    floor = -75 + 0.7 * gain + 6 * math.sin(freq / 37e6)  # dBFS of the noise
    sigma = 10 ** (floor / 20) / math.sqrt(2)
    x = np.empty(n, dtype=np.complex64)
    # Bound the temporary complex128 arrays independently of the sample rate.
    for start in range(0, n, 65536):
        part = x[start : start + 65536]
        part.real = rng.normal(0, sigma, len(part))
        part.imag = rng.normal(0, sigma, len(part))
        t = np.arange(start, start + len(part)) / rate
        for k in range(int(freq / 7e6) % 4 + 1):
            amp = 10 ** ((-55 + gain + 4 * k) / 20)
            part += amp * np.exp(2j * np.pi * (rate * (0.3 * k - 0.35)) * t)
    np.clip(x.real, -1, 1, out=x.real)
    np.clip(x.imag, -1, 1, out=x.imag)
    return x


def sweep(grab, bands, gains, rate: float, dwell: float, *, bits: int | None = None) -> list[dict]:
    if not 1 <= len(bands) <= MAX_BANDS or not 1 <= len(gains) <= MAX_GAINS:
        raise ValueError(f"choose 1–{MAX_BANDS} bands and 1–{MAX_GAINS} gains")
    if any(not -120 <= g <= 120 for g in gains):
        raise ValueError("choose finite gains between -120 and 120 dB")
    samples = _burst_samples(rate, dwell)
    plan, count = [], 0
    for lo, hi in bands:
        steps = centres(lo, hi, rate)
        count += len(steps) * len(gains)
        if (
            count > MAX_CAPTURES
            or count * samples > MAX_SWEEP_SAMPLES
            or count * dwell > MAX_SWEEP_SECONDS
        ):
            raise ValueError("noise sweep too large, reduce the bands, gains or dwell time")
        plan.append((lo, hi, steps))
    rows = []
    for lo, hi, steps in plan:
        width = (hi - lo) / len(steps)
        for g in gains:
            parts = []
            for i, f in enumerate(steps):
                # Attribute each bin to one step, excluding the neighbouring
                # spectrum on narrow surveys and the overlap between steps.
                low = (lo + i * width - f) / rate
                parts.append(analyse(grab(f, g, dwell), low, low + width / rate, rate=rate))
            rows.append(
                {
                    "event": "noisemap",
                    "band": [lo, hi],
                    "gain": g,
                    "steps": len(parts),
                    "rate": rate,
                    "bins": NFFT,
                    "enbw_bins": round(enbw_bins(np.hanning(NFFT)), 4),
                    "floor_dbfs_hz": round(
                        float(np.median([p["floor_dbfs_hz"] for p in parts])), 1
                    ),
                    "peak_dbfs": round(max(p["peak_dbfs"] for p in parts), 1),
                    "floor_db": round(float(np.median([p["floor_db"] for p in parts])), 1),
                    "peak_db": round(max(p["peak_db"] for p in parts), 1),
                    "signals": sum(p["signals"] for p in parts),
                    "clip_pct": round(max(p["clip_pct"] for p in parts), 4),
                    "top_dbfs": round(max(p["top_dbfs"] for p in parts), 1),
                }
            )
            if bits is not None:
                # At this level the floor is the radio's own, whatever antenna is on it.
                limit = adc_floor_db(bits) + ADC_MARGIN_DB
                rows[-1]["adc_limited"] = rows[-1]["floor_db"] < limit
    for lo, hi in bands:
        band_rows = [r for r in rows if r["band"] == [lo, hi]]
        best = suggest_gain(band_rows)
        for r in band_rows:
            r["suggested_gain"] = best
    return rows


def default_gains(kind: str) -> list[float]:
    """The gains a noise map tries on this radio when none are named."""
    if kind == "airspy":  # steps of its linearity preset
        return [0, 5, 10, 15, 20]
    if kind == "airspyhf":  # its attenuator, open at 0
        return [-24, -18, -12, -6, 0]
    if kind == "sdrplay":  # its IF gain
        return [0, 10, 20, 30, 39]
    if kind == "hackrf":  # 68 is LNA 40, VGA 28: the start of every tool (gainenv.py)
        return [0, 20, 40, 48, 56, 62, 68]
    return [0, 10, 20, 30, 40]


def cmd_noisemap(args) -> int:
    from .units import parse_hz

    if len(args.device) > 1024 or len(args.antenna) > 256:
        raise ValueError("radio argument or antenna label too long")
    bands = parse_bands(args.bands)
    gains = default_gains(args.device.partition(":")[0].lower())
    if args.gains is not None:
        if len(args.gains) > 1024 or args.gains.count(",") >= MAX_GAINS:
            raise ValueError(f"choose up to {MAX_GAINS} gains")
        gains = [float(g) for g in args.gains.split(",")]
    rate = parse_hz(args.rate) if args.rate is not None else None
    bits = None
    stages: dict[float, str] = {}  # what a gain meant on this radio, stage by stage
    if args.device == "simulate":
        if rate is None:
            rate = 2.4e6

        def grab(f, g, secs):
            return simulated(f, rate, g, secs, seed=int(f) % 9973)
    else:
        from . import gainenv
        from .bench import stream_soapy
        from .devices import airspy_rate, check_tuning, parse_spec

        spec = parse_spec(args.device)
        if spec.kind == "file":
            raise ValueError("noisemap needs a radio or simulate")
        dev = spec.device
        bits = ADC_BITS.get(spec.kind)
        if gainenv.from_env():
            raise ValueError(f"unset {gainenv.ENV} so fixed stage gains do not override the sweep")
        gmin, gmax = dev.gain_range
        if any(not gmin <= g <= gmax for g in gains):
            raise ValueError(f"{spec.kind} gains must be between {gmin:g} and {gmax:g} dB")
        settings = dict(dev.settings)
        if len(args.setting or []) > 64:
            raise ValueError("too many radio settings")
        for pair in args.setting or []:
            k, sep, v = pair.partition("=")
            if not sep or not k or len(pair) > 1024:
                raise ValueError("--setting needs a short key=value")
            settings[k] = v
        hint = f" {AIRSPY_HINT}" if spec.kind == "airspy" else ""
        try:
            if rate is None:
                rate = airspy_rate(spec.soapy_args()) if spec.kind == "airspy" else dev.default_rate
            for lo, hi in bands:
                check_tuning(spec, lo, rate, settings)
                check_tuning(spec, hi, rate, settings)
        except ValueError as exc:
            raise ValueError(f"{exc}{hint}") from None

        def grab(f, g, secs):
            count = _burst_samples(rate, secs)
            try:
                stats, data = stream_soapy(
                    spec.soapy_args(), f, rate, g, settings, secs, keep=count
                )
            except (RuntimeError, OSError, ImportError) as exc:
                raise ValueError(f"Noise capture failed at {f / 1e6:g} MHz: {exc}{hint}") from None
            if stats.gain_stages:
                stages[g] = stats.gain_stages
            actual = stats.rate_configured
            if actual is None or not abs(actual - rate) <= 1:
                raise ValueError(f"Requested {rate:g} S/s, driver reported {actual} S/s.{hint}")
            if stats.errors or stats.overflows or stats.timeouts or len(data) < count * 0.9:
                raise ValueError(
                    f"Interrupted noise capture at {f / 1e6:g} MHz. "
                    f"Received {len(data)}/{count} samples, {stats.errors} errors, "
                    f"{stats.overflows} overflows, {stats.timeouts} timeouts. Check USB load."
                )
            return data

    for row in sweep(grab, bands, gains, rate, args.dwell, bits=bits):
        row.update(device=args.device, antenna=args.antenna, rate=rate)
        if row["gain"] in stages:
            row["gain_stages"] = stages[row["gain"]]
        print(json.dumps(row, allow_nan=False), flush=True)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("noisemap", help="noise floor, signals and best gain per band")
    p.add_argument(
        "device", help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, or simulate"
    )
    p.add_argument("--bands", required=True, help="start:stop list, e.g. 88M:108M,144M:146M")
    p.add_argument(
        "--gains",
        help="gains to try in dB (Airspy: steps 0 to 21, by default 0,5,10,15,20; Airspy HF+: -24 to 0, its attenuator; others 0,10,20,30,40, HackRF also 48)",
    )
    p.add_argument("--rate", help="native rate by default, e.g. 2.5M on Airspy R2, 3M on Mini")
    p.add_argument("--dwell", type=float, default=0.1, help="seconds per step")
    p.add_argument("--antenna", default="", help="label stored with the results")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_noisemap)

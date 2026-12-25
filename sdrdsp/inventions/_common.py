"""Small helpers shared by the inventions: filters, geometry, input files."""

from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np

C = 299_792_458.0  # speed of light (m/s)
EARTH_R = 6_371_000.0  # mean Earth radius (m)


def rng(seed: int | None) -> np.random.Generator:
    return np.random.default_rng(seed)


def cnoise(r: np.random.Generator, n: int, power: float = 1.0) -> np.ndarray:
    """Complex white Gaussian noise of mean power `power`."""
    s = math.sqrt(power / 2)
    return (r.normal(0, s, n) + 1j * r.normal(0, s, n)).astype(np.complex128)


def fft_filter(x: np.ndarray, rate: float, lo: float, hi: float) -> np.ndarray:
    """Zero-phase brick-wall filter keeping lo <= f <= hi (Hz).

    Real input keeps the band on both sides of 0 Hz and returns real output;
    complex input keeps exactly [lo, hi]. No group delay, so phases measured
    after it are the phases of the input.
    """
    n = len(x)
    if np.isrealobj(x):
        spec = np.fft.rfft(x)
        f = np.fft.rfftfreq(n, 1 / rate)
        spec[(f < lo) | (f > hi)] = 0
        return np.fft.irfft(spec, n)
    spec = np.fft.fft(x)
    f = np.fft.fftfreq(n, 1 / rate)
    spec[(f < lo) | (f > hi)] = 0
    return np.fft.ifft(spec)


def analytic(x: np.ndarray) -> np.ndarray:
    """Analytic signal of a real array (Hilbert transform through the FFT)."""
    n = len(x)
    spec = np.fft.fft(x)
    h = np.zeros(n)
    h[0] = 1
    if n % 2 == 0:
        h[n // 2] = 1
        h[1 : n // 2] = 2
    else:
        h[1 : (n + 1) // 2] = 2
    return np.fft.ifft(spec * h)


def tone_phasor(x: np.ndarray, rate: float, freq: float) -> complex:
    """Complex amplitude of a tone at `freq` in x (single-bin DFT, any length)."""
    t = np.arange(len(x)) / rate
    return complex(2 * np.mean(x * np.exp(-2j * np.pi * freq * t)))


def haversine_m(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def bearing_deg(lat1, lon1, lat2, lon2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return math.degrees(math.atan2(y, x)) % 360


def offset_latlon(lat, lon, east_m, north_m) -> tuple[float, float]:
    """Move a point by a few kilometres (flat approximation, fine for a town)."""
    dlat = north_m / EARTH_R
    dlon = east_m / (EARTH_R * math.cos(math.radians(lat)))
    return lat + math.degrees(dlat), lon + math.degrees(dlon)


MIN_RATE, MAX_RATE = 1000.0, 250e6  # S/s any SDR here can produce
MIN_SAMPLES = 64


def read_iq(
    path: str | Path, count: int | None = None, min_samples: int = MIN_SAMPLES
) -> tuple[np.ndarray, float, float]:
    """Samples, sample rate and centre frequency of a SigMF recording.

    Refuses (ValueError, which the CLI turns into a sentence) what no radio
    records: an impossible sample rate, an empty recording, NaN samples.
    """
    from .. import sigmf_io

    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    if not math.isfinite(rate) or not MIN_RATE <= rate <= MAX_RATE:
        raise ValueError(
            f"sample rate {rate:g} S/s is not a radio's (1 kS/s to 250 MS/s): check core:sample_rate"
        )
    if count is not None:
        count = max(int(count), min_samples)
    samples = sigmf_io.read_samples(path, 0, count).astype(np.complex128)
    if len(samples) < min_samples:
        raise ValueError(
            f"only {len(samples)} samples in the recording: it is empty or stopped at once"
        )
    if not np.isfinite(samples).all():
        raise ValueError("the recording holds NaN or infinite samples: a damaged file?")
    return samples, rate, float(meta.get("frequency") or 0.0)


def read_jsonl(path: str | Path) -> list[dict]:
    out = []
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                out.append(obj)
    return out


def rounded(obj, digits: int = 3):
    """JSON-friendly copy: numpy scalars to Python, floats rounded (a position to a metre)."""
    if isinstance(obj, dict):
        return {k: rounded(v, max(digits, 5 * (k in ("lat", "lon")))) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [rounded(v, digits) for v in obj]
    if isinstance(obj, np.ndarray):
        return rounded(obj.tolist(), digits)
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, complex):
        return [rounded(obj.real, digits), rounded(obj.imag, digits)]
    if isinstance(obj, float):
        return round(obj, digits) if math.isfinite(obj) else None
    return obj


def aircraft_snapshots(path: str | Path) -> list[dict]:
    """readsb's aircraft.json: one file, a folder of them, or a log with one per line."""
    p = Path(path)
    files = sorted(p.glob("*.json")) if p.is_dir() else [p]
    snaps = []
    for f in files:
        text = f.read_text(errors="replace")
        lines = text.splitlines() if f.suffix != ".json" else [text]
        for line in lines:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                snap = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(snap, dict) and isinstance(snap.get("aircraft"), list):
                snaps.append(snap)
    return snaps


def home_of(opts: dict) -> tuple[float, float] | None:
    """The antenna's place: the option home=LAT:LON, else the box's own, else None."""
    from .. import site

    text = opts.get("home")
    if text is None:
        try:
            return site.resolve()
        except (SystemExit, ValueError):
            return None
    try:
        lat, lon = (float(v) for v in str(text).split(":"))
    except ValueError:
        raise ValueError("home must be LAT:LON in degrees, such as 46.5:7.0") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("home must be LAT:LON in degrees, such as 46.5:7.0")
    return lat, lon


def read_csv2(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """First two numeric columns of a CSV (header and comment lines skipped)."""
    rows = []
    for line in Path(path).read_text().splitlines():
        parts = line.split(",")
        try:
            rows.append((float(parts[0]), float(parts[1])))
        except (ValueError, IndexError):
            continue
    a = np.array(rows, float).reshape(-1, 2)
    a = a[np.isfinite(a).all(axis=1)]  # "nan" and "inf" parse as floats; they are not readings
    return a[:, 0], a[:, 1]

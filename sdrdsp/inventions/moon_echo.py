"""Moon echo of the GRAVES radar: 2.5 seconds of time of flight, found by its Doppler.

GRAVES, the French space surveillance radar near Dijon, lights the southern
sky at 143.050 MHz with megawatts. When the Moon is in its beam, a little
of that comes back to Europe after travelling about 770 000 km: a time of
flight of 2.5 s. The echo is far too weak to see directly, but its
frequency is known in advance: the path length changes as the Earth turns
and the Moon moves, so the echo arrives shifted by

    f_doppler = -(f / c) * d(|Moon - GRAVES| + |Moon - you|) / dt

which swings by hundreds of hertz over a day. This module computes the
Moon's position (a low-precision lunar theory, good to a fraction of a
degree), predicts that bistatic Doppler for every second of a recording,
removes it, and stacks the spectra: a weak line that follows the
prediction is the Moon. Meteor pings and aircraft reflections do not
follow it.

An Airspy R2 or a HackRF on 143.049 MHz (the same set-up as `meteors`),
a 2 m Yagi pointed at the Moon, and patience. Receive only.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime

import numpy as np

from ._common import C, cnoise, read_iq, rng

META = {
    "name": "moon-echo",
    "title": "Moon echo of the GRAVES radar, found by its predicted Doppler",
    "hardware": "Airspy R2 or HackRF at 143.049 MHz, a 2 m Yagi aimed at the Moon",
    "input": "SigMF recording at 143.049 MHz with its start time, your position as an option",
    "inventiveness": 5,
    "usefulness": 2,
    "difficulty": 4,
    "summary": "Predict the Moon's bistatic Doppler and dig its radar echo out of the noise",
    "references": [
        ("GRAVES (Wikipedia)", "https://en.wikipedia.org/wiki/Graves_(system)"),
        (
            "Earth-Moon-Earth communication (Wikipedia)",
            "https://en.wikipedia.org/wiki/Earth%E2%80%93Moon%E2%80%93Earth_communication",
        ),
    ],
}

GRAVES_HZ = 143.050e6
GRAVES_SITE = (47.348, 5.515, 200.0)  # transmitter field near Dijon (public), lat, lon, m
HOME = (46.5, 7.0, 500.0)  # arbitrary example position
ARCSEC = math.pi / (180 * 3600)


def julian(unix: float) -> float:
    return unix / 86400.0 + 2440587.5


def moon_ecliptic(jd: float) -> tuple[float, float, float]:
    """Geocentric ecliptic longitude, latitude (rad, equinox of date) and distance (m)."""
    t = (jd - 2451545.0) / 36525.0

    def frac(x):
        return x - math.floor(x)

    l0 = frac(0.606433 + 1336.855225 * t)
    lm = 2 * math.pi * frac(0.374897 + 1325.552410 * t)  # Moon's mean anomaly
    ls = 2 * math.pi * frac(0.993133 + 99.997361 * t)  # Sun's mean anomaly
    d = 2 * math.pi * frac(0.827361 + 1236.853086 * t)  # elongation
    f = 2 * math.pi * frac(0.259086 + 1342.227825 * t)  # argument of latitude
    dl = (
        22640 * math.sin(lm) - 4586 * math.sin(lm - 2 * d) + 2370 * math.sin(2 * d)
        + 769 * math.sin(2 * lm) - 668 * math.sin(ls) - 412 * math.sin(2 * f)
        - 212 * math.sin(2 * lm - 2 * d) - 206 * math.sin(lm + ls - 2 * d)
        + 192 * math.sin(lm + 2 * d) - 165 * math.sin(ls - 2 * d) - 125 * math.sin(d)
        - 110 * math.sin(lm + ls) + 148 * math.sin(lm - ls) - 55 * math.sin(2 * f - 2 * d)
    )  # fmt: skip
    s = f + (dl + 412 * math.sin(2 * f) + 541 * math.sin(ls)) * ARCSEC
    h = f - 2 * d
    n = (
        -526 * math.sin(h) + 44 * math.sin(lm + h) - 31 * math.sin(-lm + h)
        - 23 * math.sin(ls + h) + 11 * math.sin(-ls + h) - 25 * math.sin(-2 * lm + f)
        + 21 * math.sin(-lm + f)
    )  # fmt: skip
    lon = 2 * math.pi * frac(l0 + dl / 1296000.0)
    lat = (18520 * math.sin(s) + n) * ARCSEC
    r_km = (
        385000.56 - 20905.355 * math.cos(lm) - 3699.111 * math.cos(2 * d - lm)
        - 2955.968 * math.cos(2 * d) - 569.925 * math.cos(2 * lm) + 48.888 * math.cos(ls)
        - 3.149 * math.cos(2 * f) + 246.158 * math.cos(2 * d - 2 * lm)
        - 152.138 * math.cos(2 * d - ls - lm) - 170.733 * math.cos(2 * d + lm)
        - 204.586 * math.cos(2 * d - ls) - 129.620 * math.cos(ls - lm)
        + 108.743 * math.cos(d) + 104.755 * math.cos(ls + lm)
    )  # fmt: skip
    return lon, lat, r_km * 1000.0


def moon_ecef(unix: float) -> np.ndarray:
    """Moon position in Earth-fixed coordinates (m)."""
    jd = julian(unix)
    lon, lat, r = moon_ecliptic(jd)
    t = (jd - 2451545.0) / 36525.0
    eps = math.radians(23.43929111 - 0.0130042 * t)
    x = r * math.cos(lat) * math.cos(lon)
    y = r * math.cos(lat) * math.sin(lon)
    z = r * math.sin(lat)
    ye, ze = y * math.cos(eps) - z * math.sin(eps), y * math.sin(eps) + z * math.cos(eps)
    gmst = math.radians((280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360)
    return np.array(
        [x * math.cos(gmst) + ye * math.sin(gmst), -x * math.sin(gmst) + ye * math.cos(gmst), ze]
    )


def site_ecef(lat: float, lon: float, h: float = 0.0) -> np.ndarray:
    a, e2 = 6378137.0, 6.69437999014e-3
    p, q = math.radians(lat), math.radians(lon)
    n = a / math.sqrt(1 - e2 * math.sin(p) ** 2)
    return np.array(
        [
            (n + h) * math.cos(p) * math.cos(q),
            (n + h) * math.cos(p) * math.sin(q),
            (n * (1 - e2) + h) * math.sin(p),
        ]
    )


def elevation(site: tuple, unix: float) -> tuple[float, float]:
    """Moon elevation and azimuth (degrees) seen from a site."""
    lat, lon = math.radians(site[0]), math.radians(site[1])
    d = moon_ecef(unix) - site_ecef(*site)
    e = -math.sin(lon) * d[0] + math.cos(lon) * d[1]
    n = (
        -math.sin(lat) * math.cos(lon) * d[0]
        - math.sin(lat) * math.sin(lon) * d[1]
        + math.cos(lat) * d[2]
    )
    u = (
        math.cos(lat) * math.cos(lon) * d[0]
        + math.cos(lat) * math.sin(lon) * d[1]
        + math.sin(lat) * d[2]
    )
    return math.degrees(math.atan2(u, math.hypot(e, n))), math.degrees(math.atan2(e, n)) % 360


def path_m(unix: float, home=HOME, tx=GRAVES_SITE) -> float:
    m = moon_ecef(unix)
    return float(np.linalg.norm(m - site_ecef(*tx)) + np.linalg.norm(m - site_ecef(*home)))


def doppler(unix: float, home=HOME, tx=GRAVES_SITE, freq: float = GRAVES_HZ) -> float:
    """Bistatic Doppler shift (Hz) of the Moon echo at a moment."""
    rate = (path_m(unix + 0.5, home, tx) - path_m(unix - 0.5, home, tx)) / 1.0
    return -freq * rate / C


def next_window(start: float, home=HOME, hours: float = 36.0, min_el: float = 10.0) -> float | None:
    """First moment the Moon is up for both GRAVES and you, and in GRAVES' southern sky."""
    for k in range(int(hours * 12)):
        t = start + k * 300
        el_h, _ = elevation(home, t)
        el_t, az_t = elevation(GRAVES_SITE, t)
        if el_h > min_el and min_el < el_t < 40 and 90 < az_t < 270:
            return t
    return None


def stack(
    iq: np.ndarray,
    rate: float,
    t0: float,
    offset_hz: float,
    home=HOME,
    seg_s: float = 1.0,
    search_hz: float = 30.0,
) -> dict:
    """Remove the predicted Doppler, average 1 s spectra, look near offset_hz."""
    n = len(iq)
    grid = np.arange(0, n / rate + 2, 1.0)
    fd = np.array([doppler(t0 + g, home) for g in grid])
    t = np.arange(n) / rate
    phase = 2 * np.pi * np.cumsum(np.interp(t, grid, fd)) / rate
    z = iq * np.exp(-1j * phase)
    m = int(rate * seg_s)
    segs = n // m
    if segs < 4:
        raise ValueError(f"recording too short ({n / rate:.1f} s): an echo needs a minute or more")
    w = np.hanning(m)
    spec = (np.abs(np.fft.fft(z[: segs * m].reshape(segs, m) * w, axis=1)) ** 2).mean(axis=0)
    f = np.fft.fftfreq(m, 1 / rate)
    near = np.abs(f - offset_hz) <= search_hz
    ring = (np.abs(f - offset_hz) > search_hz) & (np.abs(f - offset_hz) <= 8 * search_hz)
    floor = float(np.median(spec[ring]))
    i = int(np.argmax(np.where(near, spec, -1)))
    snr = 10 * math.log10(max(spec[i] / floor, 1e-12))
    return {
        "residual_hz": float(f[i] - offset_hz),
        "snr_db": snr,
        "found": bool(snr > 6.0),
        "doppler_start_hz": float(fd[0]),
        "doppler_end_hz": float(fd[min(len(fd) - 1, int(n / rate))]),
    }


def analyse(iq, rate, t0, tuned_hz, home=HOME) -> dict:
    el, az = elevation(home, t0)
    el_tx, az_tx = elevation(GRAVES_SITE, t0)
    res = stack(iq, rate, t0, GRAVES_HZ - tuned_hz, home)
    res.update(
        {
            "start_utc": datetime.fromtimestamp(t0, UTC).strftime("%Y-%m-%d %H:%M:%S"),
            "moon_elevation_deg": el,
            "moon_azimuth_deg": az,
            "moon_elevation_at_graves_deg": el_tx,
            "moon_azimuth_at_graves_deg": az_tx,
            "path_km": path_m(t0, home) / 1000,
            "time_of_flight_s": path_m(t0, home) / C,
        }
    )
    if el < 0 or el_tx < 0:
        res["note"] = "the Moon was below the horizon for you or for GRAVES: no echo possible"
    elif not (90 < az_tx < 270):
        res["note"] = "GRAVES lights only the southern sky; the Moon was outside its beam"
    return res


def simulate(seed=1, seconds=90.0, rate=4000.0, snr_db=-18.0):
    """A weak echo that follows the predicted Doppler, in noise, tuned 1 kHz below GRAVES."""
    r = rng(seed)
    start = 1_765_670_400.0 + float(r.integers(0, 60)) * 86400 + float(r.integers(0, 24)) * 3600
    t0 = next_window(start)  # Dec 2025 onwards
    while t0 is not None and abs(doppler(t0)) < 60:  # keep the decoy outside the search
        t0 = next_window(t0 + 1800)
    assert t0 is not None
    n = int(seconds * rate)
    grid = np.arange(0, seconds + 2, 1.0)
    fd = np.array([doppler(t0 + g) for g in grid])
    t = np.arange(n) / rate
    phase = 2 * np.pi * np.cumsum(1000.0 + np.interp(t, grid, fd)) / rate
    amp = 10 ** (snr_db / 20)
    x = amp * np.exp(1j * (phase + r.uniform(0, 6.3))) + cnoise(r, n)
    # A decoy: a steady carrier with no lunar Doppler (direct path or a local spur).
    x += 0.2 * np.exp(2j * np.pi * (1000.0 + r.uniform(-3, 3)) * t)
    return x, rate, t0, GRAVES_HZ - 1000.0


def demo(seed: int = 1) -> dict:
    x, rate, t0, tuned = simulate(seed)
    res = analyse(x, rate, t0, tuned)
    res["ok"] = bool(
        res["found"] and abs(res["residual_hz"]) <= 1.5 and 7.0e8 < res["path_km"] * 1e3 < 8.2e8
    )
    return res


def _home(opts: dict) -> tuple[float, float, float]:
    raw = str(opts.get("home", ""))
    if not raw:
        raise ValueError("moon-echo needs your position: --set home=LAT:LON (degrees)")
    parts = [float(p) for p in raw.replace(",", ":").split(":")]
    return parts[0], parts[1], parts[2] if len(parts) > 2 else 0.0


def run(path: str, opts: dict) -> dict:
    from .. import sigmf_io

    home = _home(opts)
    iq, rate, centre = read_iq(path)
    t0 = float(opts.get("t0", 0))
    if not t0:
        caps = sigmf_io.read_meta(path)["raw"].get("captures") or [{}]
        stamp = caps[0].get("core:datetime")
        if not stamp:
            raise ValueError(
                "no start time: the recording has no core:datetime; give --set t0=<unix>"
            )
        t0 = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).timestamp()
    if not centre:
        raise ValueError("the recording has no centre frequency (core:frequency)")
    if abs(GRAVES_HZ - centre) > rate / 2:
        raise ValueError(
            f"GRAVES (143.050 MHz) is outside this recording ({centre / 1e6:.4f} MHz +- {rate / 2e3:g} kHz)"
        )
    return analyse(iq, rate, t0, centre, home)

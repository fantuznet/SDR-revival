"""Find the FM stations in a band slice, name them, and say how far away they are.

An FM station sends its name and a country code beside its sound (sdrdsp.rds).
In normal conditions that names the stations of the region. When the troposphere
or the ionosphere opens, stations from hundreds of kilometres away come in, and
their codes give them away. The distance comes from the official transmitter
registers kept for the RF map where they know the station. Elsewhere the country
tells how far it is at least.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from . import iqscan, rds
from .inventions._common import bearing_deg, haversine_m
from .rfmap.sources import NORTH_AMERICA

BAND = (87.5e6, 108.0e6)
RASTER_HZ = 50_000
HALF_HZ = 125_000  # what one station needs beside its centre
MIN_RATE = 240_000
CHANNEL_RATE = 256_000
MIN_SECONDS, MAX_SECONDS = 1.0, 10.0
MAX_SAMPLES = 80_000_000
DEFAULT_STATIONS, MAX_STATIONS = 48, 128
BATCH = 8  # stations cut out at once
LEVEL_DB = 8.0
FAR_KM = 250.0
# Where a code means another country than in Europe: Mexico has the same rules.
AMERICAN_CODES = (*NORTH_AMERICA, (14.5, -118.5, 24.5, -86.7))
TROPO_KM = 800.0  # further than this it is the ionosphere
SAME_NAME = 0.6
NOTHING = (
    "No FM station found. They are between 87.5 and 108 MHz: check the frequency and the gain."
)

# A circle that holds the whole country: centre and radius (km). Islands far
# out are left out, they are further away still.
CIRCLES = {
    "AD": (42.55, 1.58, 30), "AL": (41.1, 20.1, 190), "AM": (40.3, 44.9, 200),
    "AT": (47.6, 13.4, 330), "AZ": (40.3, 47.8, 320), "BA": (44.2, 17.8, 210),
    "BE": (50.6, 4.7, 180), "BG": (42.7, 25.3, 310), "BY": (53.6, 28.0, 380),
    "CH": (46.8, 8.2, 200), "CY": (35.1, 33.2, 140), "CZ": (49.8, 15.3, 290),
    "DE": (51.2, 10.4, 500), "DK": (56.0, 10.5, 340), "DZ": (33.0, 3.0, 1000),
    "EE": (58.7, 25.5, 250), "EG": (27.5, 30.5, 850), "ES": (40.0, -3.5, 720),
    "FI": (64.8, 26.0, 660), "FR": (46.5, 2.6, 740), "GB": (54.5, -3.0, 760),
    "GE": (42.2, 43.5, 330), "GI": (36.13, -5.35, 10), "GR": (38.6, 23.8, 580),
    "HR": (44.6, 16.2, 370), "HU": (47.2, 19.4, 300), "IE": (53.3, -8.0, 280),
    "IL": (31.4, 35.0, 270), "IQ": (33.0, 43.7, 650), "IS": (64.9, -18.7, 330),
    "IT": (41.8, 12.5, 780), "JO": (31.2, 36.8, 330), "KG": (41.4, 74.6, 550),
    "KZ": (48.0, 67.0, 1700), "LB": (33.9, 35.9, 120), "LI": (47.15, 9.55, 20),
    "LT": (55.3, 23.9, 240), "LU": (49.8, 6.1, 60), "LV": (56.9, 24.8, 270),
    "LY": (28.0, 17.5, 1100), "MA": (32.0, -6.5, 800), "MC": (43.74, 7.42, 10),
    "MD": (47.2, 28.5, 240), "ME": (42.8, 19.3, 130), "MK": (41.6, 21.7, 130),
    "MT": (35.95, 14.4, 40), "NL": (52.2, 5.5, 220), "NO": (64.8, 14.5, 980),
    "PL": (52.1, 19.4, 440), "PS": (31.9, 35.0, 110), "PT": (39.6, -8.0, 340),
    "RO": (45.9, 25.0, 430), "RS": (44.2, 20.9, 290), "RU": (56.0, 38.0, 1250),
    "SE": (62.3, 16.3, 850), "SI": (46.1, 14.8, 150), "SK": (48.7, 19.5, 240),
    "SM": (43.94, 12.46, 10), "SY": (35.0, 38.5, 440), "TN": (34.0, 9.5, 450),
    "TR": (39.0, 35.2, 860), "UA": (48.9, 31.4, 740), "VA": (41.9, 12.45, 5),
    "XK": (42.6, 20.9, 100),
}  # fmt: skip


def at_least_km(home: tuple[float, float], country: str) -> float | None:
    """How far the nearest point of a country is at least. 0: it can be next door."""
    if country not in CIRCLES:
        return None
    lat, lon, radius = CIRCLES[country]
    return max(0.0, haversine_m(*home, lat, lon) / 1000 - radius)


def _plain(name: str | None) -> str:
    return "".join(c for c in (name or "").upper() if c.isalnum())


def _same_name(a: str | None, b: str | None) -> bool:
    a, b = _plain(a), _plain(b)
    if min(len(a), len(b)) < 3:
        return False
    return a in b or b in a or SequenceMatcher(None, a, b).ratio() >= SAME_NAME


def _transmitter(station: dict, home, emitters: list[dict]) -> dict | None:
    """The register's transmitter this most likely is: same code, else same name,
    else one of the same country on the same channel. Of several, the strongest here."""
    ranked = []
    for e in emitters:
        for hz, name, code in e.get("stations", ()):
            if abs(hz - station["frequency_hz"]) >= RASTER_HZ:
                continue
            if code:
                if code != station["pi"]:
                    if not _same_name(name, station["name"]):
                        continue
                    grade = 1
                else:
                    grade = 2
            elif _same_name(name, station["name"]):
                grade = 1
            elif str(e.get("source", ""))[:2].upper() in station["countries"]:
                grade = 0
            else:
                continue
            km = haversine_m(*home, e["lat"], e["lon"]) / 1000
            ranked.append((grade, e["eirp_dbm"] - 20 * math.log10(max(km, 0.1)), km, e))
    return max(ranked, key=lambda r: r[:2])[3] if ranked else None


def origin(
    station: dict, home: tuple[float, float] | None, emitters: list[dict], far_km: float = FAR_KM
) -> dict:
    """Where a station is: its transmitter, or how far its country is at least."""
    out: dict = {"transmitter": None, "km": None, "bearing_deg": None, "at_least": False,
                 "distant": None}  # fmt: skip
    if home is None or station["pi"] is None:
        return out
    if e := _transmitter(station, home, emitters):
        km = haversine_m(*home, e["lat"], e["lon"]) / 1000
        bearing = bearing_deg(*home, e["lat"], e["lon"])
        return {"transmitter": e["name"], "km": round(km), "bearing_deg": round(bearing),
                "at_least": False, "distant": km >= far_km}  # fmt: skip
    known = [km for c in station["countries"] if (km := at_least_km(home, c)) is not None]
    if not known or len(known) < len(station["countries"]):
        return out
    near = round(min(known))
    if not near:
        return {**out, "distant": False}  # next door, or in the same country: no figure to give
    return {**out, "km": near, "at_least": True, "distant": near >= far_km}


def _read_locally(said: dict, home: tuple[float, float] | None) -> tuple[list[str], str]:
    """(countries, programme type) of a code: North America has its own tables."""
    if home and any(s <= home[0] <= n and w <= home[1] <= e for s, w, n, e in AMERICAN_CODES):
        kind = rds.AMERICAN_TYPES[rds.TYPES.index(said["type"])]
        return rds.american_country(said["pi"]) if said["pi"] else [], kind
    return rds.country(said["pi"], said["ecc"]) if said["pi"] else [], said["type"]


def _candidates(power: np.ndarray, bin_hz: float, centre: float) -> list[tuple[float, float]]:
    """[(Hz, dB over the noise)] of the places on the 50 kHz raster that look like a station."""
    n = len(power)
    wide = np.convolve(power, np.ones(w := round(100_000 / bin_hz)) / w, mode="same")
    floor = float(np.percentile(wide, 5)) or 1e-30
    reach = n / 2 * bin_hz - HALF_HZ
    low, high = max(BAND[0], centre - reach), min(BAND[1], centre + reach)
    # Two places more on either side, to see whether a peak ends at the edge or goes on.
    first, last = math.ceil(low / RASTER_HZ), math.floor(high / RASTER_HZ)
    grid = np.arange(first - 2, last + 3) * RASTER_HZ
    at = np.round((grid - centre) / bin_hz).astype(int) + n // 2
    level = 10 * np.log10(wide[np.clip(at, 0, n - 1)] / floor + 1e-30)
    out = []
    for i, hz in list(enumerate(grid))[2:-2]:
        around = level[i - 2 : i + 3]
        if level[i] >= LEVEL_DB and level[i] >= around.max():
            out.append((float(hz), float(level[i])))
    return out


def _demodulate(iq: np.ndarray, rate: float) -> np.ndarray:
    return np.angle(iq[1:] * iq[:-1].conj()) * (rate / (2 * np.pi))


def _survey(f, count, bps, datatype, rate, centre, most, home, emitters, far_km) -> dict:
    start = f.tell()
    power, bin_hz, constant = iqscan.spectrum(f, start, count, bps, datatype, rate)
    found = _candidates(power, bin_hz, centre)
    picked = sorted(sorted(found, key=lambda s: -s[1])[:most])
    stations = []
    for i in range(0, len(picked), BATCH):
        batch = picked[i : i + BATCH]
        iq, out_rate, _ = iqscan.extract(
            f, start, count, datatype, rate, [hz - centre for hz, _ in batch], constant,
            out_hz=CHANNEL_RATE, keep_hz=90_000, stop_hz=HALF_HZ,
        )  # fmt: skip
        for x, (hz, level) in zip(iq, batch, strict=True):
            said = rds.station(_demodulate(x, out_rate), out_rate)
            if not said["stereo"] and said["pi"] is None:
                continue  # noise, the edge of a strong station, or one we cannot tell from them
            countries, kind = _read_locally(said, home)
            row = {
                "frequency_hz": round(hz),
                "level_db": round(level, 1),
                **{k: said[k] for k in ("stereo", "pi", "name", "blocks_good")},
                "type": kind,
                "countries": countries,
            }
            stations.append({**row, **origin(row, home, emitters, far_km)})
    distant = [
        {"name": s["name"] or s["pi"], **{k: s[k] for k in ("frequency_hz", "countries", "km")}}
        for s in stations
        if s["distant"]
    ]
    return {
        "centre_hz": centre,
        "rate": rate,
        "seconds": round(count / rate, 3),
        "examined": len(picked),
        "capped": len(found) > most,
        "stations": stations,
        "distant": distant,
        "opening": _opening(distant),
        "note": "" if stations else NOTHING,
    }


def _opening(distant: list[dict]) -> str:
    """What carries that far."""
    if not distant:
        return ""
    if max(s["km"] for s in distant) >= TROPO_KM:
        return "ionosphere (sporadic E): 800 to 2,200 km, mostly May to August"
    return "troposphere: a layer of warm air bends the signal, often at high pressure"


def survey(
    path: str | Path,
    max_stations: int = DEFAULT_STATIONS,
    home: tuple[float, float] | None = None,
    emitters: list[dict] | None = None,
    far_km: float = FAR_KM,
) -> dict:
    """Scan a bounded prefix of one regular SigMF I/Q recording of the FM band."""
    if not 1 <= max_stations <= MAX_STATIONS:
        raise ValueError(f"Choose 1 to {MAX_STATIONS} stations")
    try:
        with iqscan.open_pair(path) as (mf, data, size):
            datatype, rate, centre = iqscan.read_metadata(mf)
            if rate < MIN_RATE:
                raise ValueError("An FM station needs 240 kS/s or more")
            if centre + rate / 2 < BAND[0] or centre - rate / 2 > BAND[1]:
                raise ValueError("FM stations are between 87.5 and 108 MHz: this is another band")
            total = iqscan.sample_count(size, datatype)
            count = min(total, math.floor(MAX_SECONDS * rate), MAX_SAMPLES)
            if count < MIN_SECONDS * rate:
                raise ValueError("Need at least 1 s: a station sends its name about once a second")
            bps = size // max(1, total)
            return _survey(
                data, count, bps, datatype, rate, centre, max_stations, home, emitters or [], far_km
            )
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None


# -- a made-up band ----------------------------------------------------------


@dataclass(frozen=True)
class Sent:
    frequency: float
    bits: np.ndarray | None  # None: a station without RDS
    level_db: float = 0.0


def scene(
    stations: list[Sent], centre_hz: float, rate: float, seconds: float, snr_db=40.0, seed=1
) -> np.ndarray:
    """FM stations in one recording. The SNR is that of a 0 dB station in 200 kHz."""
    n = round(seconds * rate)
    spectrum = np.zeros(n, complex)
    base_rate = 512_000
    for i, s in enumerate(stations):
        mpx = rds.synth(s.bits, base_rate, seconds=seconds, seed=seed + i)
        base = np.fft.fft(np.exp(2j * np.pi / base_rate * np.cumsum(mpx)))
        half, at = min(len(base), n) // 2, round((s.frequency - centre_hz) * n / rate)
        gain = 10 ** (s.level_db / 20) * n / len(base)
        spectrum[np.arange(at, at + half) % n] += base[:half] * gain
        spectrum[np.arange(at - half, at) % n] += base[-half:] * gain
    r = np.random.default_rng(seed)
    sigma = math.sqrt(10 ** (-snr_db / 10) * rate / 200_000 / 2)
    x = np.fft.ifft(spectrum) + sigma * (r.normal(size=n) + 1j * r.normal(size=n))
    return (x / np.abs(x).max()).astype(np.complex64)

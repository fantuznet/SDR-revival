"""Find the FM stations in a band slice, name them, and say how far away they are.

An FM station sends its name and a country code beside its sound (sdrdsp.rds).
In normal conditions that names the stations of the region. When the troposphere
or the ionosphere opens, stations from hundreds of kilometres away come in, and
their codes give them away. The distance comes from the official transmitter
registers kept for the RF map where they know the station, or from your own list
of transmitters. Elsewhere the country tells how far it is at least.

The band and the meaning of the codes are those of the country it runs in
(sdrdsp.broadcastbands): that of the position, or the one asked for.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

from . import broadcastbands, iqscan, rds
from .broadcastbands import FM_ANYWHERE, fm_band
from .countries.reach import at_least_km, country_at, whole
from .inventions._common import bearing_deg, haversine_m
from .localbands import ITU
from .rfmap.registers import REGISTERS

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
TROPO_KM = 800.0  # further than this it is the ionosphere
HOP_KM = 2200.0  # the furthest that one reflection in the E layer carries
SAME_NAME = 0.6


def _mhz(band: tuple[float, float]) -> str:
    return f"between {band[0] / 1e6:g} and {band[1] / 1e6:g} MHz"


def _plain(name: str | None) -> str:
    return "".join(c for c in (name or "").upper() if c.isalnum())


def _same_name(a: str | None, b: str | None) -> bool:
    a, b = _plain(a), _plain(b)
    if min(len(a), len(b)) < 3:
        return False
    return a in b or b in a or SequenceMatcher(None, a, b).ratio() >= SAME_NAME


def _country_of(e: dict) -> str | None:
    """A register's name begins with its country. In your own list the place tells it."""
    source = str(e.get("source", ""))
    own = source == "list"
    return whole(country_at(e["lat"], e["lon"]) if own else source[:2].upper())


def _transmitter(station: dict, home, emitters: list[dict]) -> dict | None:
    """The register's transmitter this most likely is: same code, else same name,
    else one of the same country on the same channel. Of several, the strongest here."""
    ranked = []
    countries = {whole(c) for c in station["countries"]}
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
            elif _country_of(e) in countries:
                grade = 0
            else:
                continue
            km = haversine_m(*home, e["lat"], e["lon"]) / 1000
            ranked.append((grade, e["eirp_dbm"] - 20 * math.log10(max(km, 0.1)), km, e))
    return max(ranked, key=lambda r: r[:2])[3] if ranked else None


def origin(
    station: dict, home: tuple[float, float] | None, emitters: list[dict], far_km: float = FAR_KM
) -> dict:
    """Where a station is: its transmitter, or how far its country is at least.

    `credit` names the register that knows the transmitter. Its licence asks for that
    wherever its data is shown.
    """
    out: dict = {"transmitter": None, "credit": None, "km": None, "bearing_deg": None,
                 "at_least": False, "distant": None}  # fmt: skip
    if home is None or station["pi"] is None:
        return out
    if e := _transmitter(station, home, emitters):
        km = haversine_m(*home, e["lat"], e["lon"]) / 1000
        bearing = bearing_deg(*home, e["lat"], e["lon"])
        credit = REGISTERS.get(e.get("source"), {}).get("credit")
        return {"transmitter": e["name"], "credit": credit, "km": round(km),
                "bearing_deg": round(bearing), "at_least": False, "distant": km >= far_km}  # fmt: skip
    known = [km for c in station["countries"] if (km := at_least_km(home, c)) is not None]
    if not known or len(known) < len(station["countries"]):
        return out
    near = round(min(known))
    if not near:
        return {**out, "distant": False}  # next door, or in the same country: no figure to give
    return {**out, "km": near, "at_least": True, "distant": near >= far_km}


def _countries(pi: str, ecc: int | None, here: str | None, home) -> list[str]:
    """The countries that a code can come from.

    Without the extended code the same digit stands for a dozen countries around the
    world. Then it is one of the tables that this part of the world uses, or a country
    from where one reflection in the ionosphere reaches here.
    """
    if here in broadcastbands.AMERICAN_CODES:
        return rds.american_country(pi)
    if ecc in rds.COUNTRIES or here is None:
        return rds.country(pi, ecc)
    tables = {ecc >> 4 for ecc, row in rds.COUNTRIES.items() if whole(here) in row.split()}

    def near(c: str) -> bool:
        km = at_least_km(home, c) if home else None
        return km is not None and km <= HOP_KM

    found = [c for ecc, c in rds.candidates(pi) if ecc >> 4 in tables or near(c)]
    return list(dict.fromkeys(found))


def _type(said: dict, here: str | None) -> str:
    """The programme type: North America numbers them in another way."""
    if here in broadcastbands.AMERICAN_CODES:
        return rds.AMERICAN_TYPES[rds.TYPES.index(said["type"])]
    return said["type"]


def _candidates(
    power: np.ndarray, bin_hz: float, centre: float, band: tuple[float, float]
) -> list[tuple[float, float]]:
    """[(Hz, dB over the noise)] of the places on the 50 kHz raster that look like a station."""
    n = len(power)
    wide = np.convolve(power, np.ones(w := round(100_000 / bin_hz)) / w, mode="same")
    floor = float(np.percentile(wide, 5)) or 1e-30
    reach = n / 2 * bin_hz - HALF_HZ
    low, high = max(band[0], centre - reach), min(band[1], centre + reach)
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


def _survey(f, count, bps, datatype, rate, centre, most, home, here, emitters, far_km) -> dict:
    start = f.tell()
    power, bin_hz, constant = iqscan.spectrum(f, start, count, bps, datatype, rate)
    band = fm_band(here)
    found = _candidates(power, bin_hz, centre, band)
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
            row = {
                "frequency_hz": round(hz),
                "level_db": round(level, 1),
                **{k: said[k] for k in ("stereo", "pi", "name", "blocks_good")},
                "type": _type(said, here),
                "countries": _countries(said["pi"], said["ecc"], here, home) if said["pi"] else [],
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
        "note": ""
        if stations
        else f"No FM station found. They are {_mhz(band)}: check the frequency and the gain.",
    }


def _opening(distant: list[dict]) -> str:
    """What carries that far."""
    if not distant:
        return ""
    if max(s["km"] for s in distant) >= TROPO_KM:
        return "ionosphere (sporadic E): 800 to 2,200 km, mostly May to August"
    return "troposphere: a layer of warm air bends the signal, often at high pressure"


def _hint(centre: float) -> str:
    if not FM_ANYWHERE[0] <= centre / 1e6 < FM_ANYWHERE[1]:
        return ""
    return ". In Japan and Brazil they start at 76 MHz: set the position, or country=JP"


def survey(
    path: str | Path,
    max_stations: int = DEFAULT_STATIONS,
    home: tuple[float, float] | None = None,
    emitters: list[dict] | None = None,
    far_km: float = FAR_KM,
    country: str | None = None,
) -> dict:
    """Scan a bounded prefix of one regular SigMF I/Q recording of the FM band.

    `country` says whose stations are there, if it is not the country of `home`: an
    ISO code, or ITU1 to ITU3, which tells the band only.
    `overflows` and `lost_s` come from the metadata: a gap can cost a station its name.
    """
    if not 1 <= max_stations <= MAX_STATIONS:
        raise ValueError(f"Choose 1 to {MAX_STATIONS} stations")
    here = country or broadcastbands.here(home)
    band = fm_band(here)
    here = None if here in ITU else here  # its countries number their stations in other ways
    try:
        with iqscan.open_pair(path) as (mf, data, size):
            datatype, rate, centre = iqscan.read_metadata(mf)
            if rate < MIN_RATE:
                raise ValueError("An FM station needs 240 kS/s or more")
            if centre + rate / 2 < band[0] or centre - rate / 2 > band[1]:
                raise ValueError(
                    f"FM stations are {_mhz(band)}: this is another band{_hint(centre)}"
                )
            total = iqscan.sample_count(size, datatype)
            count = min(total, math.floor(MAX_SECONDS * rate), MAX_SAMPLES)
            if count < MIN_SECONDS * rate:
                raise ValueError("Need at least 1 s: a station sends its name about once a second")
            bps = size // max(1, total)
            res = _survey(
                data, count, bps, datatype, rate, centre, max_stations, home, here, emitters or [],
                far_km,
            )  # fmt: skip
            return {**res, **iqscan.read_lost(mf)}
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

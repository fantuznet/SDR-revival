"""GPS broadcast ephemeris: read RINEX navigation files, place the satellites.

GNSS-SDR writes the navigation message it decoded as a RINEX file (2.11 or
3.0x) next to every position fix. With it, where the box is and roughly what
time it is, the Doppler shift of every satellite can be predicted to a
fraction of a hertz. A short recording then tells the radio's own clock
error: the difference between the Doppler it measured and the one predicted
is the same for every satellite, and that common part is the radio's
crystal (docs/gps.md, "clock reference").

Orbit equations from IS-GPS-200 (table 20-IV); velocities by central
difference. Pure numpy, no network.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

MU = 3.986005e14  # WGS-84 gravitational constant (m^3/s^2)
OMEGA_E = 7.2921151467e-5  # Earth rotation (rad/s)
C = 299_792_458.0
L1 = 1575.42e6
GPS_EPOCH = datetime(1980, 1, 6, tzinfo=UTC)
WEEK_S = 604_800.0
# GPS - UTC (leap seconds), from the date each step took effect.
LEAPS = (
    (datetime(2017, 1, 1, tzinfo=UTC), 18),
    (datetime(2015, 7, 1, tzinfo=UTC), 17),
    (datetime(2012, 7, 1, tzinfo=UTC), 16),
    (datetime(2009, 1, 1, tzinfo=UTC), 15),
    (datetime(2006, 1, 1, tzinfo=UTC), 14),
)
WGS84_A = 6_378_137.0
WGS84_F = 1 / 298.257223563


def leap_seconds(when: datetime) -> int:
    for start, n in LEAPS:
        if when >= start:
            return n
    return 13


def gps_seconds(when: datetime) -> float:
    """Seconds since the GPS epoch (continuous, no week roll-over) of a UTC time."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return (when - GPS_EPOCH).total_seconds() + leap_seconds(when)


def utc_of(gps_s: float) -> datetime:
    t = GPS_EPOCH + timedelta(seconds=gps_s)
    return t - timedelta(seconds=leap_seconds(t))


@dataclass(frozen=True)
class Ephemeris:
    prn: int
    toc: float  # clock reference, GPS seconds (continuous)
    af0: float
    af1: float
    af2: float
    crs: float
    dn: float
    m0: float
    cuc: float
    e: float
    cus: float
    sqrt_a: float
    toe: float  # ephemeris reference, GPS seconds (continuous)
    cic: float
    omega0: float
    cis: float
    i0: float
    crc: float
    omega: float
    omega_dot: float
    idot: float
    health: int = 0

    def age(self, t: float) -> float:
        return t - self.toe

    def position(self, t: float) -> np.ndarray:
        """ECEF position (m) at GPS time t (seconds, continuous)."""
        a = self.sqrt_a**2
        tk = t - self.toe
        n = math.sqrt(MU / a**3) + self.dn
        m = self.m0 + n * tk
        ecc = m
        for _ in range(30):
            nxt = m + self.e * math.sin(ecc)
            if abs(nxt - ecc) < 1e-13:
                ecc = nxt
                break
            ecc = nxt
        nu = math.atan2(math.sqrt(1 - self.e**2) * math.sin(ecc), math.cos(ecc) - self.e)
        phi = nu + self.omega
        s2, c2 = math.sin(2 * phi), math.cos(2 * phi)
        u = phi + self.cus * s2 + self.cuc * c2
        r = a * (1 - self.e * math.cos(ecc)) + self.crs * s2 + self.crc * c2
        i = self.i0 + self.cis * s2 + self.cic * c2 + self.idot * tk
        xp, yp = r * math.cos(u), r * math.sin(u)
        toe_week = self.toe % WEEK_S
        big = self.omega0 + (self.omega_dot - OMEGA_E) * tk - OMEGA_E * toe_week
        return np.array(
            [
                xp * math.cos(big) - yp * math.cos(i) * math.sin(big),
                xp * math.sin(big) + yp * math.cos(i) * math.cos(big),
                yp * math.sin(i),
            ]
        )

    def velocity(self, t: float, h: float = 0.5) -> np.ndarray:
        return (self.position(t + h) - self.position(t - h)) / (2 * h)


def _num(text: str) -> float:
    text = text.strip().replace("D", "E").replace("d", "e")
    return float(text) if text else 0.0


def _fields(line: str, start: int, count: int = 4) -> list[float]:
    return [_num(line[start + 19 * k : start + 19 * (k + 1)]) for k in range(count)]


def _toc(y: int, mo: int, d: int, h: int, mi: int, s: float) -> float:
    if y < 100:
        y += 2000 if y < 80 else 1900
    when = datetime(y, mo, d, h, mi, tzinfo=UTC) + timedelta(seconds=s)
    # Epochs in a GPS nav file are GPS time already: no leap seconds.
    return (when - GPS_EPOCH).total_seconds()


def parse_rinex_nav(text: str) -> list[Ephemeris]:
    """GPS ephemerides from RINEX 2.xx or 3.0x navigation text (other systems skipped)."""
    lines = text.splitlines()
    try:
        end = next(i for i, ln in enumerate(lines) if "END OF HEADER" in ln)
    except StopIteration:
        raise ValueError("not a RINEX navigation file (no END OF HEADER)") from None
    head = lines[0] if lines else ""
    try:
        version = float(head[:9])
    except ValueError:
        version = 3.0
    v3 = version >= 3
    out: list[Ephemeris] = []
    i = end + 1
    while i < len(lines):
        first = lines[i]
        if not first.strip():
            i += 1
            continue
        if v3:
            system = first[0]
            if system not in "GRECJIS" or len(first) < 23:
                i += 1
                continue
            rows = {"G": 7, "E": 7, "C": 7, "J": 7, "I": 7, "R": 3, "S": 3}.get(system, 7)
            if system != "G":
                i += 1 + rows
                continue
            prn = int(first[1:3])
            y, mo, d, h, mi = (
                int(first[a:b]) for a, b in ((4, 8), (9, 11), (12, 14), (15, 17), (18, 20))
            )
            s = float(first[21:23])
            clock = _fields(first, 23, 3)
            start = 4
        else:
            prn = int(first[0:2])
            y, mo, d, h, mi = (
                int(first[a:b]) for a, b in ((2, 5), (5, 8), (8, 11), (11, 14), (14, 17))
            )
            s = float(first[17:22])
            clock = _fields(first, 22, 3)
            start = 3
        body: list[float] = []
        for k in range(1, 8):
            ln = lines[i + k] if i + k < len(lines) else ""
            body += _fields(ln.ljust(start + 76), start)
        i += 8
        # Rows of four: IODE Crs dn M0 | Cuc e Cus sqrtA | Toe Cic OMEGA0 Cis |
        # i0 Crc omega OMEGAdot | IDOT L2codes week L2P | accuracy health TGD IODC
        week = body[18]
        toe = week * WEEK_S + body[8]
        out.append(
            Ephemeris(
                prn=prn,
                toc=_toc(y, mo, d, h, mi, s),
                af0=clock[0],
                af1=clock[1],
                af2=clock[2],
                crs=body[1],
                dn=body[2],
                m0=body[3],
                cuc=body[4],
                e=body[5],
                cus=body[6],
                sqrt_a=body[7],
                toe=toe,
                cic=body[9],
                omega0=body[10],
                cis=body[11],
                i0=body[12],
                crc=body[13],
                omega=body[14],
                omega_dot=body[15],
                idot=body[16],
                health=int(body[21]),
            )
        )
    return out


def load_nav(paths) -> list[Ephemeris]:
    """Every GPS ephemeris in the given RINEX navigation files (unreadable ones skipped)."""
    out: list[Ephemeris] = []
    for p in paths:
        try:
            out += parse_rinex_nav(Path(p).read_text(errors="replace"))
        except (OSError, ValueError, IndexError):
            continue
    return out


def best(ephs: list[Ephemeris], t: float) -> dict[int, Ephemeris]:
    """Per PRN, the healthy ephemeris whose reference time is nearest t."""
    out: dict[int, Ephemeris] = {}
    for e in ephs:
        if e.health:
            continue
        old = out.get(e.prn)
        if old is None or abs(e.age(t)) < abs(old.age(t)):
            out[e.prn] = e
    return out


def ecef(lat: float, lon: float, alt: float = 0.0) -> np.ndarray:
    """WGS-84 geodetic (degrees, metres) to ECEF (m)."""
    la, lo = math.radians(lat), math.radians(lon)
    e2 = WGS84_F * (2 - WGS84_F)
    n = WGS84_A / math.sqrt(1 - e2 * math.sin(la) ** 2)
    return np.array(
        [
            (n + alt) * math.cos(la) * math.cos(lo),
            (n + alt) * math.cos(la) * math.sin(lo),
            (n * (1 - e2) + alt) * math.sin(la),
        ]
    )


def look(rx: np.ndarray, lat: float, lon: float, sat: np.ndarray) -> tuple[float, float]:
    """Azimuth and elevation (degrees) of a satellite seen from rx."""
    la, lo = math.radians(lat), math.radians(lon)
    d = sat - rx
    east = -math.sin(lo) * d[0] + math.cos(lo) * d[1]
    north = (
        -math.sin(la) * math.cos(lo) * d[0]
        - math.sin(la) * math.sin(lo) * d[1]
        + math.cos(la) * d[2]
    )
    up = (
        math.cos(la) * math.cos(lo) * d[0]
        + math.cos(la) * math.sin(lo) * d[1]
        + math.sin(la) * d[2]
    )
    az = math.degrees(math.atan2(east, north)) % 360
    el = math.degrees(math.atan2(up, math.hypot(east, north)))
    return az, el


def predict(
    ephs: list[Ephemeris], when: datetime, lat: float, lon: float, alt: float = 0.0
) -> list[dict]:
    """Every satellite with an ephemeris: azimuth, elevation, Doppler (Hz) at L1.

    The Doppler is what a perfect receiver standing still at (lat, lon, alt)
    would see. Signal travel time (about 70 ms) is allowed for; the Earth
    turning during it changes the Doppler by microhertz and is left out.
    """
    t = gps_seconds(when)
    rx = ecef(lat, lon, alt)
    out = []
    for prn, e in sorted(best(ephs, t).items()):
        pos = e.position(t)
        tau = float(np.linalg.norm(pos - rx)) / C
        pos = e.position(t - tau)
        vel = e.velocity(t - tau)
        los = pos - rx
        rng = float(np.linalg.norm(los))
        rate = float(np.dot(vel, los / rng))  # m/s, positive = moving away
        az, el = look(rx, lat, lon, pos)
        out.append(
            {
                "prn": prn,
                "azimuth": round(az, 1),
                "elevation": round(el, 1),
                "doppler_hz": -rate * L1 / C,
                "range_km": rng / 1e3,
                "ephemeris_age_h": round(e.age(t) / 3600, 2),
            }
        )
    return out

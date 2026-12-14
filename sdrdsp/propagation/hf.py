"""A rough ionosphere for planning: MUF and LUF over a path, hour by hour.

This is a planning model, not a forecast service. It uses:

    sunspot number from the 10.7 cm solar flux     ITU-R P.371 relation
    solar zenith angle at the path's control point  NOAA approximation
    foF2 from sunspots, season and zenith angle    smooth mid-latitude fit
    MUF = foF2 x obliquity factor for a 300 km F2 layer
    D-layer absorption                             George & Bradley (as in ITU-R P.533)
    X-ray flares and geomagnetic storms            extra absorption, lower foF2

At mid-latitudes it lands within a few MHz of ionosonde values on quiet
days. When a measured foF2 is available (an ionosonde near the control
point, e.g. via prop.kc2g.com) pass it in and the model only scales it to
the path. docs/propagation.md has the details and the limits.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

R_EARTH_KM = 6371.0
H_F2_KM = 300.0
H_D_KM = 100.0


def ssn_from_flux(f107: float) -> float:
    """ITU-R P.371: flux = 63.7 + 0.728 R + 0.00089 R^2, solved for R."""
    a, b, c = 0.00089, 0.728, 63.7 - f107
    disc = b * b - 4 * a * c
    return max(0.0, (-b + math.sqrt(max(disc, 0))) / (2 * a))


def solar_cos_zenith(lat: float, lon: float, when: datetime) -> float:
    when = when.astimezone(UTC)
    doy = when.timetuple().tm_yday
    hours = when.hour + when.minute / 60 + when.second / 3600
    g = 2 * math.pi / 365 * (doy - 1 + (hours - 12) / 24)
    decl = (
        0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g)
    )  # fmt: skip
    eqt = 229.18 * (
        0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g)
    )  # fmt: skip
    solar_time = hours * 60 + eqt + 4 * lon
    ha = math.radians(solar_time / 4 - 180)
    la = math.radians(lat)
    return math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)


def fof2(lat: float, lon: float, when: datetime, ssn: float, kp: float = 2.0) -> float:
    """Critical frequency of the F2 layer (MHz), smooth mid-latitude fit."""
    cz = solar_cos_zenith(lat, lon, when)
    month = when.astimezone(UTC).month
    north = lat >= 0
    winter = month in (11, 12, 1, 2) if north else month in (5, 6, 7, 8)
    summer = month in (5, 6, 7, 8) if north else month in (11, 12, 1, 2)
    noon = 4.3 + 0.06 * ssn
    noon *= 1.15 if winter else (0.9 if summer else 1.0)  # winter anomaly
    night = 2.5 + 0.017 * ssn
    if summer:
        night *= 1.25  # short nights keep the F2 layer up
    # Ionisation builds from just before sunrise; decays slowly after sunset.
    day = max(0.0, min(1.0, (cz + 0.1) / 1.1)) ** 0.6
    f = night + (noon - night) * day
    if kp > 4:  # storm-time negative phase at mid-latitudes
        f *= max(0.6, 1 - 0.05 * (kp - 4))
    return f


def _elevation_and_incidence(hop_km: float, layer_km: float) -> tuple[float, float]:
    """Take-off elevation and angle of incidence at the layer for one hop of hop_km."""
    half = hop_km / (2 * R_EARTH_KM)  # half the central angle
    r, rl = R_EARTH_KM, R_EARTH_KM + layer_km
    # Triangle: Earth centre, ground point, reflection point.
    elev = math.atan2(math.cos(half) - r / rl, math.sin(half))
    inc = math.asin(min(1.0, r / rl * math.cos(elev)))
    return elev, inc


def hops(distance_km: float, min_elev_deg: float = 3.0) -> int:
    """Fewest F2 hops for the distance with take-off elevation above min_elev_deg."""
    n = 1
    while n < 20:
        elev, _ = _elevation_and_incidence(distance_km / n, H_F2_KM)
        if math.degrees(elev) >= min_elev_deg:
            return n
        n += 1
    return n


def muf(fo_f2: float, distance_km: float) -> float:
    n = hops(distance_km)
    _, inc = _elevation_and_incidence(distance_km / n, H_F2_KM)
    # Secant law with a curved-Earth correction factor (1.1) used in practice.
    return fo_f2 / math.cos(inc) * (1.1 if distance_km > 1500 else 1.0)


def absorption_db(freq_mhz: float, cos_zenith: float, ssn: float, distance_km: float,
                  xray_wm2: float = 1e-7) -> float:  # fmt: skip
    """D-layer absorption over the path (George & Bradley), with flare enhancement."""
    if cos_zenith <= 0:
        return 0.5 * hops(distance_km)  # night: residual
    n = hops(distance_km)
    _, inc = _elevation_and_incidence(distance_km / n, H_D_KM)
    chi = math.acos(max(-1.0, min(1.0, cos_zenith)))
    per_hop = (
        677.2 / math.cos(inc) * (1 + 0.0037 * ssn) * max(math.cos(0.881 * chi), 0) ** 1.3
        / ((freq_mhz + 1.2) ** 1.98 + 10.2)
    )  # fmt: skip
    flare = max(1.0, math.sqrt(xray_wm2 / 1e-6))  # C1 = 1x, M1 ~3x, X1 ~10x
    return per_hop * n * flare


def luf(cos_zenith: float, ssn: float, distance_km: float, xray_wm2: float = 1e-7,
        budget_db: float = 20.0) -> float:  # fmt: skip
    """Lowest frequency (MHz) whose absorption stays under budget_db."""
    lo, hi = 0.5, 60.0
    if absorption_db(lo, cos_zenith, ssn, distance_km, xray_wm2) <= budget_db:
        return lo
    for _ in range(40):
        mid = (lo + hi) / 2
        if absorption_db(mid, cos_zenith, ssn, distance_km, xray_wm2) > budget_db:
            lo = mid
        else:
            hi = mid
    return hi


@dataclass
class Ionosphere:
    fof2_mhz: float
    muf_mhz: float
    luf_mhz: float
    hops: int
    cos_zenith: float


def path_ionosphere(lat: float, lon: float, distance_km: float, when: datetime, f107: float,
                    kp: float = 2.0, xray_wm2: float = 1e-7,
                    measured_fof2: float | None = None) -> Ionosphere:  # fmt: skip
    """MUF and LUF for a path of distance_km whose control point is (lat, lon)."""
    ssn = ssn_from_flux(f107)
    cz = solar_cos_zenith(lat, lon, when)
    fo = measured_fof2 if measured_fof2 else fof2(lat, lon, when, ssn, kp)
    return Ionosphere(
        fo, muf(fo, distance_km), luf(cz, ssn, distance_km, xray_wm2), hops(distance_km), cz
    )

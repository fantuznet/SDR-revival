"""Radio refractivity of the lower atmosphere: bending, ducting, k-factor.

Radio waves bend with the refractivity gradient of the air. Warm dry air
over cool moist air (high pressure, calm nights, autumn mornings, over the
sea and lakes) bends them back towards the ground: VHF and UHF then reach
hundreds of kilometres ("tropo"). This turns weather data (pressure,
temperature and humidity at several heights, e.g. from Open-Meteo pressure
levels or a radiosonde) into the numbers that matter:

    N  = 77.6 / T (P + 4810 e / T)       refractivity (ITU-R P.453)
    M  = N + 0.157 h                     modified refractivity; dM/dh < 0 traps
    dN/dh per km:  > 0 sub-refractive, 0..-79 normal, -79..-157 super, < -157 ducting
    k  = 157 / (157 + dN/dh)             effective Earth radius factor
    lambda_max = 2.5 d sqrt(dM 1e-6)     longest wavelength a duct of thickness d traps
"""

from __future__ import annotations

import contextlib
import math
from dataclasses import dataclass

import numpy as np

C = 299_792_458.0


def vapour_pressure(t_c: float, rh_pct: float) -> float:
    """Water vapour partial pressure (hPa) from temperature and relative humidity (Magnus)."""
    es = 6.1121 * math.exp(17.502 * t_c / (240.97 + t_c))
    return es * rh_pct / 100.0


def refractivity(p_hpa: float, t_c: float, rh_pct: float) -> float:
    t = t_c + 273.15
    e = vapour_pressure(t_c, rh_pct)
    return 77.6 / t * (p_hpa + 4810 * e / t)


def classify(grad_per_km: float) -> str:
    if grad_per_km > 0:
        return "sub-refractive"
    if grad_per_km > -79:
        return "normal"
    if grad_per_km > -157:
        return "super-refractive"
    return "ducting"


def k_factor(grad_per_km: float) -> float:
    """Effective Earth radius factor; infinite or negative means the ray follows or beats curvature."""
    den = 157 + grad_per_km
    return 157 / den if den > 1e-6 else math.inf


@dataclass
class Duct:
    bottom_m: float
    top_m: float
    delta_m: float  # M units lost across the trapping layer
    min_freq_hz: float  # lowest frequency the duct traps

    @property
    def thickness_m(self) -> float:
        return self.top_m - self.bottom_m


def ducts(heights_m, n_units) -> list[Duct]:
    """Trapping layers (M decreasing with height) in a refractivity profile."""
    h = np.asarray(heights_m, float)
    n = np.asarray(n_units, float)
    order = np.argsort(h)
    h, n = h[order], n[order]
    m = n + 0.157 * h
    out = []
    i = 0
    while i < len(h) - 1:
        if m[i + 1] < m[i]:
            j = i + 1
            while j < len(h) - 1 and m[j + 1] < m[j]:
                j += 1
            top, dm = h[j], m[i] - m[j]
            # The duct extends down to where M equals its value at the top.
            below = np.flatnonzero(m[: i + 1] <= m[j])
            bottom = float(h[below[-1]]) if len(below) else float(h[0])
            thick = top - bottom
            lam = 2.5 * thick * math.sqrt(max(dm, 0) * 1e-6)
            out.append(Duct(bottom, float(top), float(dm), C / lam if lam > 0 else math.inf))
            i = j
        else:
            i += 1
    return out


@dataclass
class Tropo:
    surface_n: float
    gradient_per_km: float  # over the lowest kilometre (ITU-R P.453 dN1)
    steepest_per_km: float  # steepest layer, which is what traps
    k: float
    state: str  # from the steepest layer
    ducts: list[Duct]


def analyse(levels) -> Tropo:
    """levels: (height_m, pressure_hPa, temperature_C, rh_pct) tuples, any order."""
    lv = sorted(levels)
    h = np.array([x[0] for x in lv], float)
    n = np.array([refractivity(x[1], x[2], x[3]) for x in lv], float)
    top = h[0] + 1000
    j = int(np.argmin(np.abs(h - top))) if len(h) > 1 else 0
    if j == 0 and len(h) > 1:
        j = 1
    grad = (n[j] - n[0]) / max((h[j] - h[0]) / 1000, 1e-6) if len(h) > 1 else -40.0
    layers = np.diff(n) / np.maximum(np.diff(h) / 1000, 1e-6) if len(h) > 1 else np.array([grad])
    steep = float(np.min(layers))
    return Tropo(float(n[0]), float(grad), steep, k_factor(steep), classify(steep), ducts(h, n))


# Open-Meteo pressure levels (hPa) and the variable names it uses.
OPEN_METEO_LEVELS = (1000, 975, 950, 925, 900, 850, 800, 700)


def from_open_meteo(data: dict) -> list[dict]:
    """Per-hour tropo analysis from an Open-Meteo forecast with pressure-level data.

    Needs hourly temperature_<p>hPa, relative_humidity_<p>hPa and
    geopotential_height_<p>hPa for the levels above, plus surface_pressure,
    temperature_2m and relative_humidity_2m with the station elevation.
    """
    hourly = data.get("hourly", {})
    times = hourly.get("time", [])
    elev = float(data.get("elevation", 0.0))
    out = []
    for i, t in enumerate(times):
        levels = []
        with contextlib.suppress(KeyError, TypeError, IndexError):
            levels.append(
                (
                    elev + 2,
                    float(hourly["surface_pressure"][i]),
                    float(hourly["temperature_2m"][i]),
                    float(hourly["relative_humidity_2m"][i]),
                )
            )
        for p in OPEN_METEO_LEVELS:
            try:
                z = hourly[f"geopotential_height_{p}hPa"][i]
                tc = hourly[f"temperature_{p}hPa"][i]
                rh = hourly[f"relative_humidity_{p}hPa"][i]
            except (KeyError, IndexError):
                continue
            if None in (z, tc, rh) or z <= elev + 2:
                continue  # below ground at this site
            levels.append((float(z), float(p), float(tc), float(rh)))
        if len(levels) < 2:
            continue
        a = analyse(levels)
        out.append(
            {
                "time": t,
                "surface_n": a.surface_n,
                "gradient_per_km": a.gradient_per_km,
                "steepest_per_km": a.steepest_per_km,
                "k": a.k if math.isfinite(a.k) else None,
                "state": a.state,
                "ducts": [
                    {
                        "bottom_m": d.bottom_m,
                        "top_m": d.top_m,
                        "delta_m": d.delta_m,
                        "min_freq_hz": d.min_freq_hz,
                    }
                    for d in a.ducts
                ],
                "pressure_hpa": levels[0][1],
            }
        )
    return out

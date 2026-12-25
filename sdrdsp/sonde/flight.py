"""What every make has in common: a flight out of the places one sonde sent."""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import Protocol

MAX_TRACK = 200  # points of a flight in the answer
WEATHER = {"temperature_c": None, "humidity_pct": None, "pressure_hpa": None}
NOWHERE = ("time", "lat", "lon", "alt_m", "climb_ms", "wind_ms", "wind_from_deg")


class Fix(Protocol):
    """Where a sonde was. All of it is known, or `lat` is None."""

    time: float | None
    lat: float | None
    lon: float | None
    alt: float | None  # metres
    speed: float | None  # m/s over the ground, which is the wind
    heading: float | None  # the direction it drifts to
    climb: float | None
    satellites: int | None


def rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def weather(
    temperature: float | None = None, humidity: float | None = None, pressure: float | None = None
) -> dict:
    return {
        "temperature_c": rounded(temperature, 1),
        "humidity_pct": rounded(humidity, 0),
        "pressure_hpa": rounded(pressure, 1),
    }


def _point(f: Fix) -> dict:
    return {
        "time": rounded(f.time, 1),
        "lat": round(f.lat, 5),
        "lon": round(f.lon, 5),
        "alt_m": round(f.alt),
        "climb_ms": round(f.climb, 1),
        "wind_ms": round(f.speed, 1),
        "wind_from_deg": round((f.heading + 180) % 360, 1),
    }


def _phase(f: Fix) -> str:
    if abs(f.climb) < 1:
        return "level"
    return "climbing" if f.climb > 0 else "falling"


def describe(fixes: list, measured: Callable[..., dict], last=None) -> dict:
    """The newest place, the phase and the track.

    `measured` gives the weather one fix or frame carried. `last` is the
    newest frame, for the weather of a sonde that has no fix.
    """
    placed = [f for f in fixes if f.lat is not None]
    step = max(1, math.ceil(len(placed) / (MAX_TRACK - 1)))
    kept = placed[::step]
    if placed and kept[-1] is not placed[-1]:
        kept.append(placed[-1])
    track = [_point(f) | measured(f) for f in kept]
    nowhere = dict.fromkeys(NOWHERE) | (WEATHER if last is None else measured(last))
    return {
        **(track[-1] if track else nowhere),
        "phase": _phase(placed[-1]) if placed else None,
        "satellites": placed[-1].satellites if placed else None,
        "track": track,
    }

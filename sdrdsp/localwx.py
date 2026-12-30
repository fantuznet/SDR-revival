"""Local weather at the antennas, with what it means for radio.

One Open-Meteo forecast (no key, free for non-commercial use, CC BY 4.0)
gives the Ham info panel and `sdrdsp spacewx`:

    now: temperature, feels-like, dew point, humidity, pressure and its 3-hour
         tendency, wind and gusts, cloud, precipitation, visibility, weather
    next 24 h per hour, next 3 days per day
    radio hints: thunderstorms (QRN, unplug antennas), gusts (masts, beams),
         icing, heavy rain (10 GHz rain scatter and loss), fog/inversions and
         the tropospheric ducting outlook from the pressure-level profile
         (sdrdsp.propagation.tropo)

Weather data by Open-Meteo.com (https://open-meteo.com/).
"""

from __future__ import annotations

import math
import urllib.parse
from datetime import UTC, datetime, timedelta

URL = "https://api.open-meteo.com/v1/forecast"
CURRENT = (
    "temperature_2m", "relative_humidity_2m", "apparent_temperature", "dew_point_2m",
    "precipitation", "weather_code", "cloud_cover", "pressure_msl", "surface_pressure",
    "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m", "is_day",
)  # fmt: skip
HOURLY = (
    "temperature_2m", "relative_humidity_2m", "dew_point_2m", "precipitation_probability",
    "precipitation", "weather_code", "pressure_msl", "surface_pressure", "cloud_cover",
    "visibility", "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m", "cape",
    "lightning_potential",
)  # fmt: skip
DAILY = (
    "weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_sum",
    "precipitation_probability_max", "wind_gusts_10m_max", "uv_index_max",
)  # fmt: skip
LEVELS = (1000, 975, 950, 925, 900, 850, 800, 700)

# WMO weather interpretation codes (Open-Meteo documentation).
WMO = {
    0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog",
    48: "rime fog", 51: "light drizzle", 53: "drizzle", 55: "dense drizzle",
    56: "freezing drizzle", 57: "dense freezing drizzle", 61: "light rain", 63: "rain",
    65: "heavy rain", 66: "freezing rain", 67: "heavy freezing rain", 71: "light snow",
    73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
    82: "violent showers", 85: "snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail",
}  # fmt: skip
COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
           "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")  # fmt: skip


def url(lat: float, lon: float, days: int = 3) -> str:
    hourly = list(HOURLY)
    for p in LEVELS:
        hourly += [
            f"temperature_{p}hPa",
            f"relative_humidity_{p}hPa",
            f"geopotential_height_{p}hPa",
        ]
    # Two decimals, about 1 km: the forecast's grid is no finer, and it need not know the house.
    q = {
        "latitude": f"{lat:.2f}", "longitude": f"{lon:.2f}", "current": ",".join(CURRENT),
        "hourly": ",".join(hourly), "daily": ",".join(DAILY), "forecast_days": days,
        "past_days": 1, "timezone": "UTC", "wind_speed_unit": "kmh",
    }  # fmt: skip
    return URL + "?" + urllib.parse.urlencode(q)


def _num(v) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _t(s: str) -> datetime:
    t = datetime.fromisoformat(str(s).replace("Z", ""))
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t


def code_text(code) -> str:
    c = _num(code)
    return WMO.get(int(c), f"code {int(c)}") if c is not None else "—"


def compass(deg) -> str:
    d = _num(deg)
    return COMPASS[round(d / 22.5) % 16] if d is not None else "—"


def tendency(dp: float | None) -> str:
    """WMO wording for the 3-hour pressure change (hPa)."""
    if dp is None:
        return "unknown"
    a = abs(dp)
    if a < 0.1:
        return "steady"
    word = "rising" if dp > 0 else "falling"
    if a <= 1.5:
        return f"{word} slowly"
    if a <= 3.5:
        return word
    if a <= 6:
        return f"{word} quickly"
    return f"{word} very rapidly"


def _hourly_rows(data: dict) -> list[dict]:
    h = data.get("hourly") or {}
    times = h.get("time") or []
    rows = []
    for i, t in enumerate(times):
        row = {"t": _t(t)}
        for k in HOURLY:
            vals = h.get(k) or []
            row[k] = _num(vals[i]) if i < len(vals) else None
        rows.append(row)
    return rows


def hints(now_row: dict, ahead: list[dict], tropo: list[dict]) -> list[dict]:
    """What the weather means at the station over the next 24 h."""
    out = []
    storm = [r for r in ahead if (r.get("weather_code") or 0) >= 95]
    cape = max((r.get("cape") or 0 for r in ahead), default=0)
    lpi = max((r.get("lightning_potential") or 0 for r in ahead), default=0)
    if storm:
        out.append({"level": "fail" if storm[0]["t"] - ahead[0]["t"] <= timedelta(hours=3) else "warn",
                    "text": f"Thunderstorm forecast from {storm[0]['t']:%H:%M}Z: heavy QRN on LF/HF; "
                            "disconnect and ground antennas before it arrives"})  # fmt: skip
    elif cape >= 1000 or lpi >= 1:
        out.append({"level": "info",
                    "text": f"Unstable air (CAPE up to {cape:.0f} J/kg): thunderstorms possible, watch for static crashes"})  # fmt: skip
    gust = max((r.get("wind_gusts_10m") or 0 for r in ahead), default=0)
    if gust >= 75:
        out.append(
            {
                "level": "fail",
                "text": f"Gusts up to {gust:.0f} km/h: lower masts, park beams into the wind",
            }
        )
    elif gust >= 50:
        out.append(
            {"level": "warn", "text": f"Gusts up to {gust:.0f} km/h: check guys and rotator brakes"}
        )
    ice = [
        r for r in ahead
        if r.get("temperature_2m") is not None and -6 <= r["temperature_2m"] <= 1
        and ((r.get("relative_humidity_2m") or 0) >= 92 or (r.get("weather_code") or 0) in (48, 56, 57, 66, 67))
    ]  # fmt: skip
    if ice:
        out.append({"level": "warn",
                    "text": f"Icing possible from {ice[0]['t']:%H:%M}Z: antennas detune and SWR rises; ice loads masts"})  # fmt: skip
    rain = max((r.get("precipitation") or 0 for r in ahead), default=0)
    if rain >= 5:
        out.append({"level": "info",
                    "text": f"Heavy rain (up to {rain:.0f} mm/h): rain scatter on 10 GHz and up, extra path loss above 10 GHz"})  # fmt: skip
    fog = [
        r
        for r in ahead
        if (r.get("weather_code") or 0) in (45, 48) or (r.get("visibility") or 1e9) < 1000
    ]
    if fog:
        out.append(
            {
                "level": "info",
                "text": "Fog or low visibility: often a sign of a temperature inversion (VHF/UHF tropo)",
            }
        )
    duct = [x for x in tropo if x.get("ducts")]
    super_ = [x for x in tropo if x.get("state") in ("super-refractive", "ducting")]
    if duct:
        d = duct[0]["ducts"][0]
        out.append({"level": "info",
                    "text": f"Tropo duct forecast from {_t(duct[0]['time']):%H:%M}Z "
                            f"({d['bottom_m']:.0f}-{d['top_m']:.0f} m): VHF/UHF/SHF DX beyond the horizon likely"})  # fmt: skip
    elif super_:
        out.append({"level": "info",
                    "text": f"Super-refraction forecast from {_t(super_[0]['time']):%H:%M}Z: enhanced 2 m / 70 cm range"})  # fmt: skip
    return out


def summary(data: dict, now: datetime) -> dict:
    """Panel data from an Open-Meteo reply (see url())."""
    if not isinstance(data, dict) or "hourly" not in data:
        return {}
    rows = _hourly_rows(data)
    cur = data.get("current") or {}
    past = [r for r in rows if r["t"] <= now]
    here = past[-1] if past else (rows[0] if rows else {})
    before = [r for r in rows if r["t"] <= now - timedelta(hours=3)]

    def val(k):
        v = _num(cur.get(k))
        return v if v is not None else here.get(k)

    p_now = val("pressure_msl")
    p_3h = before[-1].get("pressure_msl") if before else None
    dp = (p_now - p_3h) if p_now is not None and p_3h is not None else None
    ahead = [r for r in rows if now - timedelta(minutes=30) <= r["t"] <= now + timedelta(hours=24)]

    tropo: list[dict] = []
    try:
        from .propagation import tropo as tr

        tropo = [
            x
            for x in tr.from_open_meteo(data)
            if now - timedelta(hours=1) <= _t(x["time"]) <= now + timedelta(hours=24)
        ]
    except Exception:
        tropo = []

    d = data.get("daily") or {}
    days = []
    for i, day in enumerate(d.get("time") or []):

        def dv(k, i=i):
            vals = d.get(k) or []
            return _num(vals[i]) if i < len(vals) else None

        if day < now.strftime("%Y-%m-%d"):
            continue
        days.append(
            {
                "date": day,
                "code": dv("weather_code"),
                "text": code_text(dv("weather_code")),
                "t_max": dv("temperature_2m_max"),
                "t_min": dv("temperature_2m_min"),
                "rain_mm": dv("precipitation_sum"),
                "rain_pct": dv("precipitation_probability_max"),
                "gust_max": dv("wind_gusts_10m_max"),
                "uv_max": dv("uv_index_max"),
            }
        )
    now_out = {
        "time": cur.get("time") or (here["t"].isoformat() if here else None),
        "temp_c": val("temperature_2m"),
        "feels_c": _num(cur.get("apparent_temperature")),
        "dew_c": val("dew_point_2m"),
        "rh_pct": val("relative_humidity_2m"),
        "pressure_hpa": p_now,
        "station_pressure_hpa": val("surface_pressure"),
        "tendency_hpa_3h": dp,
        "tendency": tendency(dp),
        "wind_kmh": val("wind_speed_10m"),
        "wind_dir": val("wind_direction_10m"),
        "wind_from": compass(val("wind_direction_10m")),
        "gust_kmh": val("wind_gusts_10m"),
        "cloud_pct": val("cloud_cover"),
        "rain_mm": val("precipitation"),
        "visibility_m": here.get("visibility") if here else None,
        "code": val("weather_code"),
        "text": code_text(val("weather_code")),
        "is_day": _num(cur.get("is_day")),
    }
    best = min(tropo, key=lambda x: x["steepest_per_km"]) if tropo else None
    return {
        "elevation_m": _num(data.get("elevation")),
        "grid": {"lat": _num(data.get("latitude")), "lon": _num(data.get("longitude"))},
        "now": now_out,
        "hours": [
            {
                "t": r["t"].isoformat(),
                "temp_c": r["temperature_2m"],
                "rain_pct": r["precipitation_probability"],
                "rain_mm": r["precipitation"],
                "gust_kmh": r["wind_gusts_10m"],
                "pressure_hpa": r["pressure_msl"],
                "cape": r["cape"],
                "code": r["weather_code"],
            }
            for r in ahead
        ],
        "days": days[:3],
        "tropo": {
            "hours": [
                {
                    "t": x["time"],
                    "state": x["state"],
                    "k": x["k"],
                    "gradient": x["steepest_per_km"],
                    "ducts": len(x["ducts"]),
                }
                for x in tropo
            ],
            "best": {
                "t": best["time"],
                "state": best["state"],
                "gradient": best["steepest_per_km"],
                "surface_n": best["surface_n"],
            }
            if best
            else None,
        },
        "hints": hints(here, ahead, tropo) if ahead else [],
        "attribution": "Weather data by Open-Meteo.com (CC BY 4.0)",
    }

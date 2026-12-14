"""Environmental data that explains (or fails to explain) what the radios hear.

Every source has a URL builder and a parser that turns the provider's
format into plain records:

    events  {"kind": "quake", "t": ISO time, "lat", "lon", "mag", "depth_km", "place", "source"}
    series  {"kind": "kp" | "f107" | "xray" | ..., "t": ISO time, "value": float, "source"}

Parsers are tested against saved responses in tests/fixtures/context, so
CI never needs the network; `sdrdsp context fetch` calls the live services.

Sources and their terms (check them before heavy use):

    usgs        USGS earthquake catalogue (public domain)
    emsc        EMSC seismic portal, FDSN event service (free, credit EMSC)
    kp          NOAA SWPC planetary K index, observed and forecast (public domain)
    f107        NOAA SWPC 10.7 cm solar radio flux (public domain)
    xray        NOAA SWPC GOES X-ray flux, flares (public domain)
    weather     Open-Meteo forecast: storms, CAPE, pressure levels for tropo
                (free for non-commercial use, CC BY 4.0: credit Open-Meteo)
    ionosonde   prop.kc2g.com station list: measured foF2 and MUF (free, credit KC2G)

Lightning has no built-in fetcher: Blitzortung's data is for its
participants and their own private use, so it is read from a file you
export as a participant, or from this box's own sferics counter
(`sdrdsp invent run sferics`). See docs/environment.md.
"""

from __future__ import annotations

import json
import math
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

USER_AGENT = "sdrdsp-context/1 (+https://github.com/fantuznet/sdr-revival)"


def iso(t: datetime) -> str:
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(v) -> datetime:
    if isinstance(v, int | float):
        return datetime.fromtimestamp(v / 1000 if v > 1e11 else v, UTC)
    s = str(v).strip().replace(" ", "T")
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = datetime.fromisoformat(s)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


# ------------------------------------------------------------------ URLs


def url_usgs(lat, lon, start, end, radius_km=500, min_mag=2.5) -> str:
    q = {
        "format": "geojson", "starttime": iso(start), "endtime": iso(end), "latitude": lat,
        "longitude": lon, "maxradiuskm": radius_km, "minmagnitude": min_mag, "orderby": "time",
    }  # fmt: skip
    return "https://earthquake.usgs.gov/fdsnws/event/1/query?" + urllib.parse.urlencode(q)


def url_emsc(lat, lon, start, end, radius_km=500, min_mag=2.0) -> str:
    q = {
        "format": "json", "start": iso(start), "end": iso(end), "lat": lat, "lon": lon,
        "maxradius": round(radius_km / 111.2, 3), "minmag": min_mag, "limit": 500,
    }  # fmt: skip
    return "https://www.seismicportal.eu/fdsnws/event/1/query?" + urllib.parse.urlencode(q)


SWPC = "https://services.swpc.noaa.gov"
URL_KP = SWPC + "/products/noaa-planetary-k-index.json"
URL_KP_FORECAST = SWPC + "/products/noaa-planetary-k-index-forecast.json"
URL_F107 = SWPC + "/json/f107_cm_flux.json"
URL_XRAY = SWPC + "/json/goes/primary/xrays-3-day.json"
URL_KC2G = "https://prop.kc2g.com/api/stations.json"

WEATHER_HOURLY = (
    "temperature_2m", "relative_humidity_2m", "surface_pressure", "weather_code", "cape",
    "precipitation", "wind_gusts_10m", "lightning_potential",
)  # fmt: skip
LEVELS = (1000, 975, 950, 925, 900, 850, 800, 700)


def url_weather(lat, lon, days=3) -> str:
    hourly = list(WEATHER_HOURLY)
    for p in LEVELS:
        hourly += [
            f"temperature_{p}hPa",
            f"relative_humidity_{p}hPa",
            f"geopotential_height_{p}hPa",
        ]
    q = {
        "latitude": lat, "longitude": lon, "hourly": ",".join(hourly), "forecast_days": days,
        "past_days": 1, "timezone": "UTC",
    }  # fmt: skip
    return "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(q)


# ------------------------------------------------------------------ parsers


def parse_usgs(data: dict) -> list[dict]:
    out = []
    for f in data.get("features", []):
        p, g = f.get("properties", {}), f.get("geometry", {}).get("coordinates", [None, None, None])
        if p.get("time") is None or g[0] is None:
            continue
        out.append(
            {
                "kind": "quake", "t": iso(parse_time(p["time"])), "lat": float(g[1]), "lon": float(g[0]),
                "depth_km": float(g[2] or 0), "mag": float(p.get("mag") or 0), "place": p.get("place") or "",
                "source": "usgs",
            }
        )  # fmt: skip
    return out


def parse_emsc(data: dict) -> list[dict]:
    out = []
    for f in data.get("features", []):
        p = f.get("properties", {})
        if "time" not in p:
            continue
        out.append(
            {
                "kind": "quake", "t": iso(parse_time(p["time"])), "lat": float(p["lat"]), "lon": float(p["lon"]),
                "depth_km": float(p.get("depth") or 0), "mag": float(p.get("mag") or 0),
                "place": p.get("flynn_region") or "", "source": "emsc",
            }
        )  # fmt: skip
    return out


def _rows(data) -> list[dict]:
    """SWPC 'products' come as a header row plus rows; 'json' as objects. Accept both."""
    if isinstance(data, list) and data and isinstance(data[0], list):
        head = [str(h) for h in data[0]]
        return [dict(zip(head, r, strict=False)) for r in data[1:]]
    return [r for r in data if isinstance(r, dict)] if isinstance(data, list) else []


def parse_kp(data, forecast: bool = False) -> list[dict]:
    out = []
    for r in _rows(data):
        v = r.get("Kp", r.get("kp", r.get("kp_index", r.get("estimated_kp"))))
        t = r.get("time_tag")
        if v in (None, "") or t is None:
            continue
        kind = "kp"
        if forecast and str(r.get("observed", "")).lower() == "predicted":
            kind = "kp_forecast"
        out.append({"kind": kind, "t": iso(parse_time(t)), "value": float(v), "source": "swpc"})
    return out


def parse_f107(data) -> list[dict]:
    out = []
    for r in _rows(data):
        v, t = r.get("flux"), r.get("time_tag")
        if v in (None, "") or t is None:
            continue
        out.append({"kind": "f107", "t": iso(parse_time(t)), "value": float(v), "source": "swpc"})
    return out


def parse_xray(data, every_min: int = 10) -> list[dict]:
    """Long-channel (0.1-0.8 nm) X-ray flux, thinned to one point per `every_min` (the max)."""
    buckets: dict[str, float] = {}
    for r in _rows(data):
        if r.get("energy") not in ("0.1-0.8nm", None) or r.get("flux") in (None, ""):
            continue
        t = parse_time(r["time_tag"])
        t = t.replace(minute=t.minute - t.minute % every_min, second=0, microsecond=0)
        k = iso(t)
        buckets[k] = max(buckets.get(k, 0.0), float(r["flux"]))
    return [
        {"kind": "xray", "t": k, "value": v, "source": "swpc"} for k, v in sorted(buckets.items())
    ]


def flares(xray: list[dict], threshold: float = 1e-5) -> list[dict]:
    """Flare events from an X-ray series: each run above threshold (M1 by default)."""
    out, cur = [], None
    for r in sorted(xray, key=lambda r: r["t"]):
        if r["value"] >= threshold:
            if cur is None:
                cur = {"kind": "flare", "t": r["t"], "end": r["t"], "peak": r["value"]}
            cur["end"] = r["t"]
            if r["value"] > cur["peak"]:
                cur["peak"], cur["peak_t"] = r["value"], r["t"]
        elif cur:
            out.append(cur)
            cur = None
    if cur:
        out.append(cur)
    for f in out:
        f["class"] = flare_class(f["peak"])
        f["source"] = "swpc"
    return out


def flare_class(w: float) -> str:
    for letter, base in (("X", 1e-4), ("M", 1e-5), ("C", 1e-6), ("B", 1e-7)):
        if w >= base:
            return f"{letter}{w / base:.1f}"
    return "A"


STORM_CODES = {95: "thunderstorm", 96: "thunderstorm with hail", 99: "thunderstorm with heavy hail"}


def parse_weather(data: dict) -> list[dict]:
    """Hourly weather as series records plus storm events (WMO codes 95-99)."""
    h = data.get("hourly", {})
    out = []
    for i, t in enumerate(h.get("time", [])):
        ts = iso(parse_time(t))
        for key, kind in (
            ("cape", "cape"), ("precipitation", "rain_mm"), ("wind_gusts_10m", "gust_kmh"),
            ("surface_pressure", "pressure_hpa"), ("temperature_2m", "temp_c"),
            ("lightning_potential", "lightning_potential"),
        ):  # fmt: skip
            vals = h.get(key)
            if vals and i < len(vals) and vals[i] is not None:
                out.append({"kind": kind, "t": ts, "value": float(vals[i]), "source": "open-meteo"})
        codes = h.get("weather_code") or []
        if i < len(codes) and codes[i] in STORM_CODES:
            out.append(
                {"kind": "storm", "t": ts, "what": STORM_CODES[codes[i]], "lat": data.get("latitude"),
                 "lon": data.get("longitude"), "source": "open-meteo"}
            )  # fmt: skip
    return out


def parse_kc2g(data, lat: float, lon: float, max_km: float = 1500) -> list[dict]:
    """Ionosonde readings (foF2, MUF(3000)) of the stations within max_km, nearest first."""
    from ..propagation.terrain import distance_m

    out = []
    for r in data if isinstance(data, list) else []:
        st = r.get("station") or {}
        try:
            slat, slon = float(st["latitude"]), float(st["longitude"])
        except (KeyError, TypeError, ValueError):
            continue
        slon = (slon + 180) % 360 - 180
        d = float(distance_m(lat, lon, slat, slon)) / 1000
        if d > max_km or r.get("fof2") is None:
            continue
        out.append(
            {
                "kind": "ionosonde", "t": iso(parse_time(r["time"])), "station": st.get("name", ""),
                "distance_km": round(d), "fof2": float(r["fof2"]),
                "mufd": float(r["mufd"]) if r.get("mufd") is not None else None,
                "confidence": r.get("cs"), "source": "kc2g",
            }
        )  # fmt: skip
    out.sort(key=lambda r: r["distance_km"])
    return out


def parse_strikes(text: str) -> list[dict]:
    """Lightning strikes from JSON lines or CSV (time, lat, lon[, ...]) you exported yourself."""
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            if line.startswith("{"):
                r = json.loads(line)
                t, la, lo = r.get("time", r.get("t")), r.get("lat"), r.get("lon")
            else:
                parts = [p.strip() for p in line.split(",")]
                t, la, lo = parts[0], float(parts[1]), float(parts[2])
            out.append(
                {
                    "kind": "lightning",
                    "t": iso(parse_time(t)),
                    "lat": float(la),
                    "lon": float(lo),
                    "source": "file",
                }
            )
        except (ValueError, IndexError, TypeError, json.JSONDecodeError):
            continue  # header or a malformed line
    return out


# ------------------------------------------------------------------ fetching


def get_json(url: str, opener: Callable | None = None, timeout: float = 30.0):
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


SOURCES = ("usgs", "emsc", "kp", "f107", "xray", "weather", "ionosonde")


def fetch(source: str, lat: float, lon: float, days: float = 7, radius_km: float = 500,
          opener: Callable | None = None, now: datetime | None = None) -> list[dict]:  # fmt: skip
    """Records from one live source (see SOURCES)."""
    now = now or datetime.now(UTC)
    start = now - timedelta(days=days)
    if source == "usgs":
        return parse_usgs(get_json(url_usgs(lat, lon, start, now, radius_km), opener))
    if source == "emsc":
        return parse_emsc(get_json(url_emsc(lat, lon, start, now, radius_km), opener))
    if source == "kp":
        return parse_kp(get_json(URL_KP, opener)) + parse_kp(
            get_json(URL_KP_FORECAST, opener), True
        )
    if source == "f107":
        return parse_f107(get_json(URL_F107, opener))
    if source == "xray":
        xr = parse_xray(get_json(URL_XRAY, opener))
        return xr + flares(xr)
    if source == "weather":
        return parse_weather(
            get_json(url_weather(lat, lon, max(1, min(7, math.ceil(days)))), opener)
        )
    if source == "ionosonde":
        return parse_kc2g(get_json(URL_KC2G, opener), lat, lon)
    raise ValueError(f"unknown source {source!r}; known: {', '.join(SOURCES)}")

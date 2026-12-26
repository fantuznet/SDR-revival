"""Sensors panel: what the ISM sensors around the box report.

rtl_433 decodes weather stations, thermometers, soil probes, power meters,
air-quality sensors and many more on 433/868/915 MHz. Every decode lands
in the message store (kind ``ism``); this panel groups them per sensor
(model + id + channel) and shows its readings in common units:

    temperature  °C (from _C, _F or _K)   humidity  %
    pressure     hPa (from hPa, kPa, PSI) wind, gust km/h (from km/h, m/s, mph)
    wind dir     °                        rain      mm, mm/h (from in, in/h)
    UV index, light lux, soil moisture %, power W, energy kWh, CO2 ppm,
    PM2.5 / PM10 µg/m³, battery (ok / low / V), RSSI and SNR (rtl_433 -M level)

with the lowest and highest value in the window, the trend over the last
hour, and a small chart of the main reading. Other numbers a sensor sends
are shown as they come.

Passers-by stay out of the way: a sensor heard fewer than ``min_count``
times in the window is hidden, and so are tyre-pressure sensors (TPMS,
other people's cars) unless asked for. Give a sensor a name ("Garden",
"Freezer") or hide it from the dashboard; names are kept in
/var/lib/sdrbox/sensors.json.

    GET  /api/sensors?window=24h&min_count=3&tpms=0
    POST /api/sensors/name   {"key": "...", "name": "Garden", "hidden": false}
    sdrbox sensors [--window 24h] [--all] [--json]
"""

from __future__ import annotations

import itertools
import json
import statistics
import threading
import time
from collections.abc import Callable
from typing import Any

from .store import parse_time

Conv = Callable[[float], float] | None


def _f2c(v: float) -> float:
    return (v - 32) * 5 / 9


def _k2c(v: float) -> float:
    return v - 273.15


def _times(k: float) -> Callable[[float], float]:
    return lambda v: v * k


# metric -> (label, unit, [(rtl_433 field, conversion to the unit)]), the names in
# the decoders of rtl_433 23.11 and of its main branch in December 2026.
METRICS: dict[str, tuple[str, str, list[tuple[str, Conv]]]] = {
    "temp": (
        "Temperature",
        "°C",
        [
            ("temperature_C", None),
            ("temperature_F", _f2c),
            ("temperature_1_C", None),
            ("temperature_1_F", _f2c),
            ("temperature_K", _k2c),
            ("temp_C", None),
            ("temp1_C", None),
        ],
    ),
    "temp2": (
        "Temperature 2",
        "°C",
        [("temperature_2_C", None), ("temperature_2_F", _f2c), ("temp2_C", None)],
    ),
    "humidity": ("Humidity", "%", [("humidity", None), ("humidity_1", None)]),
    "pressure": (
        "Pressure",
        "hPa",
        [
            ("pressure_hPa", None),
            ("pressure_kPa", _times(10)),
            ("pressure_PSI", _times(68.9476)),
            ("pressure_psi", _times(68.9476)),
        ],
    ),
    "wind": (
        "Wind",
        "km/h",
        [
            ("wind_avg_km_h", None),
            ("wind_avg_m_s", _times(3.6)),
            ("wind_avg_mi_h", _times(1.609344)),
            ("wind_spd_km_h", None),
            ("wind_speed_km_h", None),
            ("wind_speed_m_s", _times(3.6)),
        ],
    ),
    "gust": (
        "Gust",
        "km/h",
        [
            ("wind_max_km_h", None),
            ("wind_max_m_s", _times(3.6)),
            ("wind_max_mi_h", _times(1.609344)),
            ("wind_gust_km_h", None),
            ("gust_speed_km_h", None),
            ("gust_speed_m_s", _times(3.6)),
        ],
    ),
    "wind_dir": ("Wind direction", "°", [("wind_dir_deg", None)]),
    "rain": ("Rain total", "mm", [("rain_mm", None), ("rain_in", _times(25.4))]),
    "rain_rate": (
        "Rain rate",
        "mm/h",
        [("rain_rate_mm_h", None), ("rain_rate_in_h", _times(25.4))],
    ),
    "uv": ("UV index", "", [("uvi", None), ("uv_index", None), ("uv", None)]),
    "light": ("Light", "lux", [("light_lux", None), ("lux", None), ("light_klx", _times(1000))]),
    "moisture": ("Soil moisture", "%", [("moisture", None)]),
    "power": ("Power", "W", [("power_W", None), ("power0_W", None), ("power_kW", _times(1000))]),
    "energy": (
        "Energy",
        "kWh",
        [
            ("energy_kWh", None),
            ("total_kWh", None),
            ("cumulative_kWh", None),
            ("reading_kWh", None),
        ],
    ),
    "current": ("Current", "A", [("current_A", None)]),
    "voltage": ("Voltage", "V", [("voltage_V", None)]),
    "co2": ("CO₂", "ppm", [("co2_ppm", None)]),
    "pm25": ("PM2.5", "µg/m³", [("pm2_5_ug_m3", None), ("pm_2_5_ug_m3", None)]),
    "pm10": (
        "PM10",
        "µg/m³",
        [
            ("pm10_ug_m3", None),
            ("pm10_0_ug_m3", None),
            ("pm_10_ug_m3", None),
            ("estimated_pm10_0_ug_m3", None),
        ],
    ),
    "depth": ("Depth", "cm", [("depth_cm", None)]),
    "battery_v": ("Battery", "V", [("battery_V", None), ("battery_mV", _times(0.001))]),
    "rssi": ("RSSI", "dB", [("rssi", None)]),
    "snr": ("SNR", "dB", [("snr", None)]),
}
# The reading a sensor's chart shows: the first of these it has.
PRIMARY = ("temp", "humidity", "power", "pressure", "moisture", "co2", "pm25", "wind", "light")
# Fields that say who sent it or how, not what it measured.
NOT_READINGS = {
    "id",
    "channel",
    "subtype",
    "mic",
    "time",
    "model",
    "protocol",
    "mod",
    "freq",
    "freq1",
    "freq2",
    "noise",
    "battery_ok",
    "battery_pct",
    "button",
    "sequence",
    "flags",
    "status",
    "type",
    "msg_type",
    "message_type",
}
KNOWN_FIELDS = {f for _, _, fields in METRICS.values() for f, _ in fields}
REPEAT_S = 2.0  # rtl_433 prints each repeat of a burst; readings closer than this are one
CHART_POINTS = 96
TPMS_WORDS = ("tpms", "tyre", "tire")


def sensor_key(data: dict) -> str:
    """model/id/channel: what tells two sensors of the same kind apart."""
    parts = [str(data.get("model") or "?")]
    if "id" in data:
        parts.append(str(data["id"]))
    if "channel" in data:
        parts.append("ch" + str(data["channel"]))
    return "/".join(parts)


def is_tpms(data: dict) -> bool:
    """A tyre sensor. rtl_433 names it after the car ("Toyota") and says so in ``type``."""
    text = f"{data.get('model', '')} {data.get('type', '')}".lower()
    return any(w in text for w in TPMS_WORDS)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, int | float):
        try:
            v = float(str(v).strip().split()[0])
        except (ValueError, IndexError):
            return None
    v = float(v)
    return v if v == v and abs(v) != float("inf") else None


def readings(data: dict) -> dict[str, float]:
    """Every metric this message carries, in the panel's units."""
    out: dict[str, float] = {}
    for metric, (_, _, fields) in METRICS.items():
        for field, conv in fields:
            if field in data:
                v = _num(data[field])
                if v is not None:
                    out[metric] = round(conv(v) if conv else v, 2)
                    break
    return out


def battery(data: dict) -> str | None:
    """ok / low / 40 % from battery_ok (rtl_433 sends 1, 0 or a 0..1 level) and battery_pct."""
    v, percent = _num(data.get("battery_ok")), _num(data.get("battery_pct"))
    if v == 0:
        return "low"
    if percent is not None:
        return f"{min(100, max(0, round(percent)))} %"  # one sensor counts up to 255
    if v is None:
        return None
    return "ok" if v == 1 else f"{round(v * 100)} %"


def extras(data: dict) -> dict[str, Any]:
    """Other values the sensor sent (codes, counters, states), shown as they are."""
    out = {}
    for k, v in data.items():
        if k in NOT_READINGS or k in KNOWN_FIELDS:
            continue
        if isinstance(v, bool | int | float | str) and len(str(v)) <= 40:
            out[k] = v
    return out


def _chart(points: list[tuple[float, float]], since: float, now: float) -> list[list[float]]:
    """At most CHART_POINTS (time, value): the last value of each slice of the window."""
    if not points:
        return []
    width = max((now - since) / CHART_POINTS, 1.0)
    buckets: dict[int, tuple[float, float]] = {}
    for t, v in points:
        buckets[int((t - since) // width)] = (t, v)
    return [[round(t), v] for _, (t, v) in sorted(buckets.items())]


def summarize(
    rows: list[tuple], since: float, now: float, names: dict[str, dict] | None = None
) -> list[dict]:
    """Group store rows (ts, station, ident, label, data JSON) per sensor."""
    names = names or {}
    sensors: dict[str, dict] = {}
    for ts, station, _ident, _label, raw in rows:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        key = sensor_key(data)
        s = sensors.get(key)
        if s is None:
            s = sensors[key] = {
                "key": key,
                "model": str(data.get("model") or "?"),
                "id": data.get("id"),
                "channel": data.get("channel"),
                "first": ts,
                "stations": set(),
                "series": {},
                "times": [],
            }
        s["stations"].add(station)
        if s["times"] and ts - s["times"][-1] < REPEAT_S:
            s["last"] = ts
            s["data"] = data
            continue  # a repeat of the same burst
        s["times"].append(ts)
        s["last"] = ts
        s["data"] = data
        for metric, value in readings(data).items():
            s["series"].setdefault(metric, []).append((ts, value))

    out = []
    for key, s in sensors.items():
        data = s.pop("data")
        series = s.pop("series")
        times = s.pop("times")
        latest = readings(data)
        metrics = {}
        for metric, pts in series.items():
            label, unit, _ = METRICS[metric]
            vals = [v for _, v in pts]
            entry: dict[str, Any] = {
                "label": label,
                "unit": unit,
                "value": latest.get(metric, vals[-1]),
                "min": min(vals),
                "max": max(vals),
            }
            hour_ago = [v for t, v in pts if t <= pts[-1][0] - 3600]
            if hour_ago:
                entry["trend_1h"] = round(vals[-1] - hour_ago[-1], 2)
            metrics[metric] = entry
        primary = next((m for m in PRIMARY if m in series), None)
        gaps = [b - a for a, b in itertools.pairwise(times)]
        meta = names.get(key) or {}
        out.append(
            {
                **s,
                "stations": sorted(s["stations"]),
                "name": meta.get("name") or "",
                "hidden": bool(meta.get("hidden")),
                "tpms": is_tpms(data),
                "readings": len(times),
                "interval_s": round(statistics.median(gaps)) if gaps else None,
                "battery": battery(data),
                "metrics": metrics,
                "extras": extras(data),
                "primary": primary,
                "chart": _chart(series[primary], since, now) if primary else [],
            }
        )
    out.sort(key=lambda x: (x["hidden"], not x["name"], -x["last"]))
    return out


def pick(sensors: list[dict], min_count: int = 3, tpms: bool = False, hidden: bool = False):
    """(shown, how many were left out) under the panel's filters."""
    shown = [
        s
        for s in sensors
        if s["readings"] >= min_count and (tpms or not s["tpms"]) and (hidden or not s["hidden"])
    ]
    return shown, len(sensors) - len(shown)


class Sensors:
    """The panel's data: store rows grouped per sensor, cached for a while."""

    CACHE_S = 20.0

    def __init__(self, store_of: Callable[[], Any], names: Any):
        self.store_of = store_of
        self.names = names
        self._cache: dict[float, tuple[float, list]] = {}
        self._lock = threading.Lock()

    def all(self, window_s: float, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        store = self.store_of()
        if store is None:
            return []
        with self._lock:
            hit = self._cache.get(window_s)
            if hit and now - hit[0] < self.CACHE_S:
                return hit[1]
        since = now - window_s
        result = summarize(store.rows("ism", since), since, now, self.names.load())
        with self._lock:
            self._cache[window_s] = (now, result)
        return result

    def forget(self) -> None:
        with self._lock:
            self._cache.clear()


def window_seconds(text: str | None, default: float = 86400) -> float:
    if not text:
        return default
    since = parse_time(text, now=0.0)
    if since is None or since >= 0:
        raise ValueError(f"bad window {text!r}: use 1h, 24h, 7d")
    return min(-since, 31 * 86400)


def make_extension(args, config, manager):
    from .extensions import Extension
    from .userdata import JsonFile, default_file

    names = JsonFile(default_file("sensors.json", getattr(args, "sensor_names", None)))

    class SensorsPanel(Extension):
        name = "sensors"
        script = "sensors.js"
        page = "decode"

        def __init__(self):
            self.manager = manager
            self.data = Sensors(lambda: getattr(self.manager, "message_store", None), names)

        def attach(self, m):
            self.manager = m

        def routes(self, app):
            from fastapi import Body, HTTPException

            @app.get("/api/sensors")
            def get_sensors(
                window: str = "24h", min_count: int = 3, tpms: bool = False, hidden: bool = False
            ):
                try:
                    w = window_seconds(window)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                store = getattr(self.manager, "message_store", None)
                if store is None:
                    return {"available": False, "why": "the message store is off (--no-store)"}
                every = self.data.all(w)
                shown, left_out = pick(every, max(1, min_count), tpms, hidden)
                return {
                    "available": True,
                    "window_s": w,
                    "sensors": shown,
                    "left_out": left_out,
                    "total": len(every),
                }

            @app.post("/api/sensors/name")
            def name_sensor(body: dict = Body(...)):  # noqa: B008
                key = str(body.get("key") or "").strip()
                if not key or len(key) > 200:
                    raise HTTPException(400, "key is required")
                name = str(body.get("name") or "").strip()[:60]
                entry = {
                    k: v for k, v in (("name", name), ("hidden", bool(body.get("hidden")))) if v
                }
                names.update(key, entry)
                self.data.forget()
                return {"key": key, **entry}

    return SensorsPanel()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--sensor-names", help="where the dashboard keeps sensor names (default /var/lib/sdrbox)"
    )


# -- CLI ------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("sensors", help="ISM sensors heard (temperature, humidity, ...)")
    p.add_argument("--window", default="24h", help="how far back: 1h, 24h, 7d (default 24h)")
    p.add_argument("--all", action="store_true", help="also one-off and tyre-pressure sensors")
    p.add_argument("--json", action="store_true", help="one JSON object per sensor")
    p.add_argument("--db", help="database file (default from stations file)")
    p.set_defaults(func=cmd_sensors)


def _fmt(m: dict) -> str:
    unit = m["unit"]
    return f"{m['value']:g}{unit}" if unit in ("", "°", "°C") else f"{m['value']:g} {unit}"


def cmd_sensors(args, out) -> int:
    from .store import _open_for_cli
    from .userdata import JsonFile, default_file

    try:
        w = window_seconds(args.window)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    store = _open_for_cli(args)
    if store is None:
        out.write("No message database yet (sdrbox serve creates it).\n")
        return 1
    now = time.time()
    every = summarize(
        store.rows("ism", now - w), now - w, now, JsonFile(default_file("sensors.json")).load()
    )
    shown, left_out = pick(every, 1 if args.all else 3, args.all, args.all)
    if args.json:
        for s in shown:
            out.write(json.dumps(s) + "\n")
        return 0
    if not shown:
        out.write("No sensors heard in that window (add a decoder: rtl_433 station).\n")
        return 1
    from .cli import _table

    rows = [["SENSOR", "NAME", "LAST", "READINGS", "BATTERY", "VALUES"]]
    for s in shown:
        values = ", ".join(
            f"{m['label'].lower()} {_fmt(m)}"
            for k, m in s["metrics"].items()
            if k not in ("rssi", "snr")
        )
        last = time.strftime("%H:%M", time.localtime(s["last"]))
        rows.append(
            [s["key"], s["name"], last, str(s["readings"]), s["battery"] or "", values[:70]]
        )
    _table(rows, out)
    if left_out:
        out.write(f"{left_out} more (one-off or tyre sensors): --all shows them\n")
    return 0

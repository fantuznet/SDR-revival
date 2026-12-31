"""What OpenWebRX+ decodes, in the words of the box's own decoders.

OpenWebRX+ can report each decode to an MQTT broker (Settings, "Spotting and reporting"),
as JSON on `<its topic>/<mode>`. convert() turns such a report into the message that the
box's own decoder of that kind would have made, so that the message log, the map, the
tracks and the callsign log need no second way to read it:

    APRS                        as from Dire Wolf        ADSB, UAT       as from readsb
    AIS                         as from AIS-catcher      ACARS, VDL2,
    ISM                         as from rtl_433            HFDL          as from acarsdec
    SONDE                       as the box's balloon     FT8, FT4, WSPR and the other
                                reader                     WSJT-X modes  a spot (kind "spot")

The names and units of its fields are those of OpenWebRX+ 1.2.134, the version that the box
installs: speeds of ships in km/h, of aircraft in knots, heights in feet, times in ms.

Only these modes are read. The same broker also carries who is connected to OpenWebRX+,
with addresses, and the chat (CLIENT, RX), and pager messages; none of that is kept.

A report comes from the network, so every field is checked before it is used.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

SPOT_MODES = frozenset(
    ("FT8", "FT4", "JT65", "JT9", "FST4", "FST4W", "WSPR", "Q65", "MSK144", "JS8")
)
AIRCRAFT_MODES = frozenset(("ADSB", "UAT"))
TEXT_MODES = frozenset(("ACARS", "VDL2", "HFDL"))
MODES = SPOT_MODES | AIRCRAFT_MODES | TEXT_MODES | {"APRS", "AIS", "ISM", "SONDE"}
# An aircraft or ship reports every few seconds; the log keeps one a minute (store.py).
EVERY_S = {"ADSB": 60.0, "UAT": 60.0, "AIS": 60.0, "SONDE": 10.0}
MAX_TEXT = 500
MAX_FIELDS = 64
MAX_TOLD = 8000  # characters of a decoder's own words that are kept beside ours
MAX_AGE_S, MAX_AHEAD_S = 3600.0, 120.0

_CALL = re.compile(r"(?=.*\d)(?=.*[A-Z])[A-Z0-9/]{3,14}")
_LOCATOR = re.compile(r"[A-R]{2}\d{2}(?:[A-X]{2})?", re.I)
_HEX = re.compile(r"[0-9A-F]{6}", re.I)
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


def _text(v: Any, most: int = MAX_TEXT) -> str | None:
    if not isinstance(v, str | int | float) or isinstance(v, bool):
        return None
    return _CONTROL.sub(" ", str(v)[:most]).strip() or None


def _num(v: Any, low: float = -math.inf, high: float = math.inf) -> float | None:
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            return None
    if isinstance(v, bool) or not isinstance(v, int | float):
        return None
    try:
        v = float(v)
    except OverflowError:
        return None
    return v if math.isfinite(v) and low <= v <= high else None


def _put(out: dict, **fields: Any) -> dict:
    out.update({k: v for k, v in fields.items() if v is not None})
    return out


def _place(d: dict) -> dict[str, float]:
    lat, lon = _num(d.get("lat"), -90, 90), _num(d.get("lon"), -180, 180)
    return {} if lat is None or lon is None or (lat == 0 and lon == 0) else {"lat": lat, "lon": lon}


def _mhz(d: dict) -> float | None:
    hz = _num(d.get("freq"), 1e3, 3e11)
    return round(hz / 1e6, 6) if hz else None


def _spot(mode: str, d: dict) -> dict | None:
    call = (_text(d.get("callsign"), 20) or "").upper()
    if not _CALL.fullmatch(call):
        return None
    locator = _text(d.get("locator"), 6)
    if locator is not None and not _LOCATOR.fullmatch(locator):
        locator = None
    dbm = _num(d.get("dbm"), -60, 80)
    return _put(
        {"type": "ham_spot", "mode": mode, "callsign": call},
        locator=locator and locator[:4].upper() + locator[4:].lower(),
        snr=_num(d.get("db"), -60, 60),
        freq=_mhz(d),
        dbm=None if dbm is None else round(dbm),
        text=_text(d.get("msg"), 60),
    )


def _aprs(d: dict) -> dict | None:
    call, info = _text(d.get("source"), 12), _text(d.get("data"))
    if call is None or info is None:
        return None
    path = d.get("path")
    path = [p for p in (_text(x, 12) for x in path[:10]) if p] if isinstance(path, list) else []
    return _put({"from": call, "path": path, "info": info}, to=_text(d.get("destination"), 12),
                freq=_mhz(d))  # fmt: skip


def _ais(d: dict) -> dict | None:
    """Dire Wolf hears ships there, and gives each as an APRS object named by its MMSI."""
    mmsi = _text(d.get("object"), 9)
    if mmsi is None or not re.fullmatch(r"\d{9}", mmsi, re.ASCII):
        return None
    kmh = _num(d.get("speed"), 0, 190)
    return _put(
        {"mmsi": int(mmsi), **_place(d)},
        speed=None if kmh is None else round(kmh / 1.852, 1),
        course=_num(d.get("course"), 0, 360),
        comment=_text(d.get("comment"), 120),
        freq=_mhz(d),
    )


def _aircraft(mode: str, d: dict) -> dict | None:
    icao = _text(d.get("icao"), 6)
    if icao is None or not _HEX.fullmatch(icao):
        return None
    flight = d.get("flight")
    if mode == "UAT" and isinstance(d.get("data"), dict):
        flight = d["data"].get("callsign")
    return _put(
        {"hex": icao.lower(), **_place(d)},
        flight=_text(flight, 10),
        r=_text(d.get("aircraft"), 12) if mode == "ADSB" else None,
        alt_geom=_num(d.get("altitude"), -2000, 150_000),
        gs=_num(d.get("speed"), 0, 3000),
        track=_num(d.get("course"), 0, 360),
        squawk=_text(d.get("squawk"), 4),
        category=_text(d.get("category"), 4),
        rssi=_num(d.get("rssi"), -100, 10),
    )


def _acars(mode: str, d: dict) -> dict | None:
    tail, flight = _text(d.get("aircraft"), 12), _text(d.get("flight"), 10)
    icao, what = _text(d.get("icao"), 6), _text(d.get("type"), 60)
    text = _text(d.get("message")) or what
    if not (tail or flight or icao) or text is None:
        return None
    out = _put(
        {"label": what or mode, "link": mode, **_place(d)},
        tail=tail,
        flight=flight,
        icao=icao,
        text=text,
        freq=_mhz(d),
    )
    # What acarsdec, dumpvdl2 or dumphfdl printed. Positions in ADS-C reports are in there.
    told = d.get("data")
    if isinstance(told, dict) and len(json.dumps(told)) <= MAX_TOLD:
        if mode != "ACARS":
            out[mode.lower()] = told
        else:
            out["label"] = _text(told.get("label"), 4) or out["label"]
            if "libacars" in told:
                out["libacars"] = told["libacars"]
    return out


def _ism(d: dict) -> dict | None:
    if _text(d.get("model"), 80) is None:
        return None
    out: dict[str, Any] = {}
    # A field named "mode" would say OpenWebRX+'s, not the sensor's.
    for k, v in list(d.items())[:MAX_FIELDS]:
        if k in ("mode", "timestamp", "color", "freq") or not isinstance(k, str) or len(k) > 40:
            continue
        if isinstance(v, bool | int | float):
            out[k] = v
        elif isinstance(v, str):
            out[k] = _text(v, 80) or ""
    return _put(out, freq=_mhz(d))


def _sonde(d: dict) -> dict | None:
    data = d["data"] if isinstance(d.get("data"), dict) else {}
    serial = _text(d.get("source"), 20)
    place = _place(d)
    if serial is None or not place:
        return None
    hz = _num(d.get("freq"), 1e5, 3e11)
    if hz and hz < 1e7:  # the decoder's own number, in kHz
        hz *= 1000
    battery = _num(d.get("battery"), 0, 30)
    return _put(
        {"type": "radiosonde", "serial": serial, **place},
        make=_text(data.get("type"), 20),
        model=_text(d.get("device"), 20),
        alt=_num(d.get("altitude"), -500, 60_000),
        heading=_num(d.get("course"), 0, 360),
        vel_h=_num(data.get("vel_h"), 0, 200),
        vel_v=_num(d.get("vspeed"), -200, 200),
        temperature_c=_num(data.get("temp"), -120, 80),
        humidity_pct=_num(data.get("humidity"), 0, 100),
        pressure_hpa=_num(data.get("pressure"), 0.1, 1100),
        satellites=_num(d.get("sats"), 0, 100),
        battery_v=battery,
        freq=hz,
    )


def convert(mode: str, d: dict) -> dict | None:
    """One report as the box's own message, or None when it is of no use."""
    if mode in SPOT_MODES:
        out = _spot(mode, d)
    elif mode in AIRCRAFT_MODES:
        out = _aircraft(mode, d)
    elif mode in TEXT_MODES:
        out = _acars(mode, d)
    else:
        make = {"APRS": _aprs, "AIS": _ais, "ISM": _ism, "SONDE": _sonde}.get(mode)
        out = make(d) if make else None
    return {**out, "via": "OpenWebRX+"} if out else None


def when(mode: str, d: dict, now: float) -> float:
    """When it was heard. A clock that is far off, or none, means now. In APRS and AIS
    the time is what the packet says, not when it came."""
    if mode in ("APRS", "AIS"):
        return now
    ms = _num(d.get("timestamp"), 0, 1e14)
    at = ms / 1000 if ms else now
    return at if now - MAX_AGE_S <= at <= now + MAX_AHEAD_S else now


def who(data: dict) -> str:
    """What tells one sender from another, within its mode."""
    return str(data.get("hex") or data.get("mmsi") or data.get("serial") or "")


def parse(topic: str, base: str, payload: bytes) -> tuple[str, dict] | None:
    """(mode, report) of a message on `<base>/<mode>`, None for any other."""
    if not topic.startswith(base + "/"):
        return None
    mode = topic[len(base) + 1 :].upper()
    if mode not in MODES:
        return None
    try:
        d = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    return (mode, d) if isinstance(d, dict) else None

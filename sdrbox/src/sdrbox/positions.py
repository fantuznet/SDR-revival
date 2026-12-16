"""Where a decoded message came from: one place to turn any decode into a position.

    position_of(kind, data)  ->  {"lat", "lon", ...} or None

Used by the traffic map (trafficmap.py) and anything else that needs the
position of a decode (the antenna survey). Pure functions, no I/O.

What each kind carries:

- adsb: readsb / dump1090 aircraft rows (lat, lon, alt_baro or alt_geom in
  feet, gs in knots, track).
- ais: AIS-catcher JSON (lat, lon, speed in knots, course, heading). 91/181
  mean "not available" in AIS and are dropped.
- aprs: Dire Wolf's frame (src, dst, path, info). Plain, compressed, Mic-E,
  objects and items are decoded here; the store's own lat/lon (plain only)
  is the fallback. An object's position belongs to the object, not the
  sender: `ident` says which.
- anything else (rtl_433 sensors with a GPS, radiosondes, ACARS position
  reports, future decoders): lat/lon (or latitude/longitude) fields.
- a Maidenhead locator (WSPR, FT8): maidenhead() gives the square's centre
  and size, so the map can draw the square instead of a fake exact point.
"""

from __future__ import annotations

import math
import re
from typing import Any

FT_TO_M = 0.3048
KN_TO_KMH = 1.852


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def valid(lat: float | None, lon: float | None) -> bool:
    """A real place: in range and not the 0,0 a decoder prints for "no fix"."""
    if lat is None or lon is None:
        return False
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return False
    return not (abs(lat) < 1e-6 and abs(lon) < 1e-6)


# -- Maidenhead locators --------------------------------------------------

LOCATOR = re.compile(r"^[A-R]{2}(?:\d{2}(?:[A-X]{2}(?:\d{2})?)?)?$", re.I)


def maidenhead(loc: str) -> dict | None:
    """Centre and size (degrees) of a 2, 4, 6 or 8 character locator."""
    loc = (loc or "").strip()
    if not LOCATOR.match(loc) or len(loc) % 2:
        return None
    loc = loc[:2].upper() + loc[2:4] + loc[4:6].lower() + loc[6:8]
    lon, lat = -180.0, -90.0
    w, h = 20.0, 10.0
    lon += (ord(loc[0]) - 65) * w
    lat += (ord(loc[1]) - 65) * h
    if len(loc) >= 4:
        w, h = w / 10, h / 10
        lon += int(loc[2]) * w
        lat += int(loc[3]) * h
    if len(loc) >= 6:
        w, h = w / 24, h / 24
        lon += (ord(loc[4]) - 97) * w
        lat += (ord(loc[5]) - 97) * h
    if len(loc) >= 8:
        w, h = w / 10, h / 10
        lon += int(loc[6]) * w
        lat += int(loc[7]) * h
    return {
        "lat": round(lat + h / 2, 6),
        "lon": round(lon + w / 2, 6),
        "width_deg": w,
        "height_deg": h,
        "locator": loc,
    }


def locator_of(lat: float, lon: float, chars: int = 6) -> str:
    """The locator of a place (the inverse of maidenhead)."""
    lon, lat = lon + 180, lat + 90
    out = chr(65 + int(lon // 20)) + chr(65 + int(lat // 10))
    lon, lat = lon % 20, lat % 10
    if chars >= 4:
        out += str(int(lon // 2)) + str(int(lat // 1))
        lon, lat = lon % 2, lat % 1
    if chars >= 6:
        out += chr(97 + int(lon * 12)) + chr(97 + int(lat * 24))
    return out


# -- APRS -----------------------------------------------------------------

_POS = re.compile(r"^(\d{2})([\d ]{2}\.[\d ]{2})([NS])(.)(\d{3})([\d ]{2}\.[\d ]{2})([EW])(.)")
_CSE_SPD = re.compile(r"^(\d{3})/(\d{3})")
_ALT = re.compile(r"/A=(-?\d{6})")
_COMPRESSED_TABLE = "/\\ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"


def _b91(s: str) -> int:
    v = 0
    for ch in s:
        c = ord(ch) - 33
        if not 0 <= c < 91:
            raise ValueError(ch)
        v = v * 91 + c
    return v


def _plain(body: str) -> dict | None:
    m = _POS.match(body)
    if not m:
        return None
    # Position ambiguity: spaces stand for digits the sender hid; take the middle.
    lat_min = float(m[2].replace(" ", "5"))
    lon_min = float(m[6].replace(" ", "5"))
    lat = int(m[1]) + lat_min / 60
    lon = int(m[5]) + lon_min / 60
    out: dict[str, Any] = {
        "lat": -lat if m[3] == "S" else lat,
        "lon": -lon if m[7] == "W" else lon,
        "symbol": m[4] + m[8],
    }
    rest = body[m.end() :]
    cs = _CSE_SPD.match(rest)
    if cs and out["symbol"][1] != "_":  # weather stations put the wind there
        course, speed = int(cs[1]), int(cs[2])
        if 0 < course <= 360:
            out["course"] = course % 360
        out["speed_kmh"] = round(speed * KN_TO_KMH, 1)
        rest = rest[cs.end() :]
    out["rest"] = rest
    return out


def _compressed(body: str) -> dict | None:
    if len(body) < 13 or body[0] not in _COMPRESSED_TABLE:
        return None
    try:
        lat = 90 - _b91(body[1:5]) / 380926
        lon = -180 + _b91(body[5:9]) / 190463
    except ValueError:
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon, "symbol": body[0] + body[9]}
    c, s, t = body[10], body[11], body[12]
    if c != " ":
        try:
            if (ord(t) - 33) & 0x18 == 0x10:  # GGA source: cs is altitude
                out["alt_m"] = round(1.002 ** _b91(c + s) * FT_TO_M, 1)
            elif "!" <= c <= "z" and c != "{":
                out["course"] = ((ord(c) - 33) * 4) % 360
                out["speed_kmh"] = round((1.08 ** (ord(s) - 33) - 1) * KN_TO_KMH, 1)
        except ValueError:
            pass
    out["rest"] = body[13:]
    return out


def _mic_e(dest: str, info: str) -> dict | None:
    """Mic-E: latitude in the destination callsign, longitude and motion in the info."""
    dest = dest.split("-")[0]
    if len(dest) != 6 or len(info) < 9:
        return None
    digits = []
    for ch in dest:
        if ch.isdigit():
            digits.append(int(ch))
        elif "A" <= ch <= "J":
            digits.append(ord(ch) - 65)
        elif "P" <= ch <= "Y":
            digits.append(ord(ch) - 80)
        elif ch in "KLZ":
            digits.append(0)
        else:
            return None
    lat = (
        digits[0] * 10
        + digits[1]
        + (digits[2] * 10 + digits[3] + (digits[4] * 10 + digits[5]) / 100) / 60
    )
    north = "P" <= dest[3] <= "Z"
    offset = 100 if "P" <= dest[4] <= "Z" else 0
    west = "P" <= dest[5] <= "Z"
    d = ord(info[1]) - 28 + offset
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    m = ord(info[2]) - 28
    if m >= 60:
        m -= 60
    h = ord(info[3]) - 28
    lon = d + (m + h / 100) / 60
    sp, dc, se = ord(info[4]) - 28, ord(info[5]) - 28, ord(info[6]) - 28
    speed = sp * 10 + dc // 10
    if speed >= 800:
        speed -= 800
    course = (dc % 10) * 100 + se
    if course >= 400:
        course -= 400
    out: dict[str, Any] = {
        "lat": lat if north else -lat,
        "lon": -lon if west else lon,
        "symbol": info[8] + info[7],
        "speed_kmh": round(speed * KN_TO_KMH, 1),
        "rest": info[9:],
    }
    if 0 < course <= 360:
        out["course"] = course % 360
    # Altitude: three base-91 characters and a closing "}" (metres + 10000).
    alt = re.search(r"(.{3})\}", out["rest"])
    if alt:
        try:
            out["alt_m"] = float(_b91(alt[1]) - 10000)
            out["rest"] = out["rest"].replace(alt[0], "", 1)
        except ValueError:
            pass
    return out


def aprs(data: dict) -> dict | None:
    """Position of an APRS frame: {lat, lon, symbol, course, speed_kmh, alt_m,
    comment, object, digipeated}, or None when it carries no position."""
    info = data.get("info")
    if not isinstance(info, str) or not info:
        return None
    dst = str(data.get("dst") or data.get("to") or "")
    t, body = info[0], info[1:]
    name = None
    pos: dict | None = None
    if t == ";" and len(body) >= 17:  # object: name(9) live/killed(1) time(7) position
        name, body = body[:9].strip(), body[17:]
        pos = _plain(body) or _compressed(body)
    elif t == ")" and any(c in body[:10] for c in "!_"):  # item: name(3-9) ! or _ position
        cut = min(i for i in (body.find("!"), body.find("_")) if i >= 0)
        name, body = body[:cut].strip(), body[cut + 1 :]
        pos = _plain(body) or _compressed(body)
    elif t in "/@" and len(body) >= 7:  # timestamp first
        body = body[7:]
        pos = _plain(body) or _compressed(body)
    elif t in "!=":
        pos = _plain(body) or _compressed(body)
    elif t in "`'":
        pos = _mic_e(dst, info)
    elif "!" in info[:40]:
        # Some trackers put text before the "!" (allowed within 40 characters).
        i = info.find("!")
        pos = _plain(info[i + 1 :]) or _compressed(info[i + 1 :])
    if pos is None:
        lat, lon = _num(data.get("lat")), _num(data.get("lon"))
        if not valid(lat, lon):
            return None
        pos = {"lat": lat, "lon": lon, "rest": ""}
    rest = pos.pop("rest", "") or ""
    alt = _ALT.search(rest)
    if alt and "alt_m" not in pos:
        pos["alt_m"] = round(int(alt[1]) * FT_TO_M, 1)
    rest = _ALT.sub("", rest).strip()
    if rest and pos.get("symbol", "  ")[1:] != "_":
        pos["comment"] = rest[:120]
    if name:
        pos["object"] = name
    path = data.get("path") or []
    if isinstance(path, list):
        pos["digipeated"] = any(str(p).endswith("*") for p in path)
    pos["lat"], pos["lon"] = round(pos["lat"], 6), round(pos["lon"], 6)
    return pos if valid(pos["lat"], pos["lon"]) else None


# -- the rest -------------------------------------------------------------


def _adsb(data: dict) -> dict | None:
    lat, lon = _num(data.get("lat")), _num(data.get("lon"))
    if not valid(lat, lon):
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon}
    alt = _num(data.get("alt_geom"))
    if alt is None:
        alt = _num(data.get("alt_baro"))  # "ground" is a string: stays None
    if alt is not None:
        out["alt_m"] = round(alt * FT_TO_M)
    if data.get("alt_baro") == "ground":
        out["ground"] = True
    gs = _num(data.get("gs"))
    if gs is not None:
        out["speed_kmh"] = round(gs * KN_TO_KMH)
    track = _num(data.get("track"))
    if track is not None:
        out["course"] = round(track) % 360
    for k in ("squawk", "category"):
        if data.get(k):
            out[k] = str(data[k])
    return out


def _ais(data: dict) -> dict | None:
    lat, lon = _num(data.get("lat")), _num(data.get("lon"))
    # 91 / 181: "not available" in AIS.
    if lat is None or lon is None or abs(lat) > 90 or abs(lon) > 180 or not valid(lat, lon):
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon}
    speed = _num(data.get("speed"))
    if speed is not None and speed < 102.3:
        out["speed_kmh"] = round(speed * KN_TO_KMH, 1)
    course = _num(data.get("course"))
    heading = _num(data.get("heading"))
    if heading is not None and heading < 360:
        out["course"] = round(heading)
    elif course is not None and course < 360:
        out["course"] = round(course)
    for k in ("shiptype_text", "destination", "callsign", "status_text"):
        if data.get(k):
            out[k] = str(data[k])
    return out


def _generic(data: dict) -> dict | None:
    lat = _num(data.get("lat", data.get("latitude")))
    lon = _num(data.get("lon", data.get("lng", data.get("longitude"))))
    if not valid(lat, lon):
        return None
    out: dict[str, Any] = {"lat": lat, "lon": lon}
    alt = _num(data.get("alt", data.get("altitude", data.get("alt_m"))))
    if alt is not None:
        out["alt_m"] = round(alt, 1)
    for src, dst in (("heading", "course"), ("course", "course"), ("vel_h", "speed_ms")):
        v = _num(data.get(src))
        if v is not None and dst not in out:
            out[dst] = round(v, 1)
    return out


def position_of(kind: str, data: dict) -> dict | None:
    """Where a decoded message says its sender is, or None."""
    if not isinstance(data, dict):
        return None
    if kind == "adsb":
        return _adsb(data)
    if kind == "ais":
        return _ais(data)
    if kind == "aprs":
        return aprs(data)
    return _generic(data)


# -- geometry the map and the survey both want ---------------------------


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * 6371.0088 * math.asin(min(1.0, math.sqrt(h)))


def bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    y = math.sin(lo2 - lo1) * math.cos(la2)
    x = math.cos(la1) * math.sin(la2) - math.sin(la1) * math.cos(la2) * math.cos(lo2 - lo1)
    return math.degrees(math.atan2(y, x)) % 360

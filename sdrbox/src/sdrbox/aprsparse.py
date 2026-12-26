"""APRS packets: every position format, weather, objects, status and paths.

One parser for the information field of an APRS packet, after the APRS
Protocol Reference 1.0.1 and the 1.1/1.2 addenda. sdrdsp (the APRS
invention, the hub) and sdrbox (the traffic map, the store) both use it. The
two copies, sdrdsp/aprsparse.py and sdrbox/src/sdrbox/aprsparse.py, are the
same file: sdrbox/tests/test_consistency.py fails when they differ. It uses
the standard library only, so either package works without the other.

    parse(src, dst, path, info)  ->  dict

Always in the result: from, to, path, via (digipeaters that repeated it),
digipeated, kind. kind is one of position, object, item, weather, status,
message, telemetry, query, capabilities, other, unknown (looked like a
position but was not one) or empty.

A position adds lat, lon, symbol and, when the packet says so: course,
speed_kmh, alt_m, ambiguity (0 to 4 hidden digits; the position is then the
middle of the box), range_km, phg, comment, locator (a Maidenhead square:
lat/lon is its centre), timestamp (as sent), mic_e (the Mic-E message),
nmea (the sentence type). Objects and items add object and killed.
Weather adds weather: {wind_dir_deg, wind_kmh, gust_kmh, temp_c,
rain_1h_mm, rain_24h_mm, rain_midnight_mm, humidity, pressure_hpa,
luminosity_wm2, snow_24h_cm, rain_counter}.

Paths: TCPIP* and TCPXX* are internet hops, not digipeaters, and nothing
after a q-construct (qAR, qAC, ...) is a digipeater either; the station
after qAR, qAO or qAo is the igate that heard it (igate). Packets an igate
received from the internet carry internet: True.

Third-party packets (`}`) are unwrapped once: the result is the inner
packet with third_party: {from, path} for the station that relayed it, and
the outer path decides via and digipeated.

Dire Wolf prints a control character as <0x1c>. A Mic-E position is full of
them (9 degrees east, a speed or a hundredth of a minute of zero), so they are
turned back into characters first, as Dire Wolf's own tools do.

Message contents are not kept (kind message only). Input is bounded:
MAX_INFO characters of information field, MAX_PATH path elements.
"""

from __future__ import annotations

import math
import re
from typing import Any

MAX_INFO = 512  # an APRS-IS line is at most 512 bytes; an AX.25 frame 256
MAX_PATH = 12  # 8 digipeaters, a q-construct, its igate and some slack
MAX_COMMENT = 200

KN_TO_KMH = 1.852
MPH_TO_KMH = 1.609344
FT_TO_M = 0.3048
MI_TO_KM = 1.609344
HUNDREDTH_INCH_MM = 0.254

HEADER = re.compile(
    r"^([A-Za-z0-9-]{1,9})>([A-Za-z0-9-]{1,9})((?:,[A-Za-z0-9*-]{1,9})*):(.*)$", re.S
)
_ALIAS = re.compile(r"^(WIDE|RELAY|TRACE|ECHO|GATE|TEMP|NOGATE|RFONLY)\d*(-\d{1,2})?$")
_Q = re.compile(r"^q[A-Z][A-Za-z]$")
_RF_IGATE = {"qAR", "qAO", "qAo"}
_INTERNET = {"qAC", "qAX", "qAU", "qAS"}

_PLAIN = re.compile(
    r"^(\d{2})([\d ]{2}\.[\d ]{2})([NS])(.)(\d{3})([\d ]{2}\.[\d ]{2})([EW])(.)", re.S
)
_COMPRESSED_TABLE = "/\\ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij"
_CSE_SPD = re.compile(r"^(\d{3}|\.{3}| {3})/(\d{3}|\.{3}| {3})")
_PHG = re.compile(r"^PHG(\d)([0-9:;<=>?@A-Z])(\d)(\d)")
_RNG = re.compile(r"^RNG(\d{4})")
_DFS = re.compile(r"^DFS\d{4}")
_ALT = re.compile(r"/A=(-\d{5}|\d{6})")
_DAO = re.compile(r"!([Ww])([\x21-\x7b])([\x21-\x7b])!")
_LOCATOR = re.compile(r"^([A-Ra-r]{2}\d{2}(?:[A-Xa-x]{2})?)$")
_STATUS_LOCATOR = re.compile(r"^([A-Ra-r]{2}\d{2}(?:[A-Xa-x]{2})?)([/\\].)(?: (.*))?$", re.S)
_PRINTED = re.compile(r"<0x([0-9a-f]{2})>")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_TIMESTAMP = re.compile(r"^\d{6}[zh/]")
_MIC_E_TYPES = "`'\x1c\x1d"

# Mic-E standard messages, by the three message bits (1 = P..Z or A..K).
_MIC_E_STD = ["Emergency", "Priority", "Special", "Committed",
              "Returning", "In Service", "En Route", "Off Duty"]  # fmt: skip

# Weather fields after the position (or the positionless timestamp): width.
_WX_WIDTH = {"c": 3, "s": 3, "g": 3, "t": 3, "r": 3, "p": 3, "P": 3,
             "h": 2, "b": 5, "L": 3, "l": 3, "#": 3}  # fmt: skip


def _valid(lat: float, lon: float) -> bool:
    return math.isfinite(lat) and math.isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180


def _b91(s: str) -> int:
    v = 0
    for ch in s:
        c = ord(ch) - 33
        if not 0 <= c < 91:
            raise ValueError(ch)
        v = v * 91 + c
    return v


def path_info(path: list[str]) -> dict:
    """via, digipeated, igate and internet for a TNC2 path (see the module doc)."""
    used: list[str] = []
    seen: list[str] = []
    out: dict[str, Any] = {}
    for i, p in enumerate(path[:MAX_PATH]):
        if _Q.match(p):
            if p in _RF_IGATE and i + 1 < len(path):
                out["igate"] = path[i + 1].rstrip("*")
            if p in _INTERNET:
                out["internet"] = True
            break
        bare = p.rstrip("*")
        if bare in ("TCPIP", "TCPXX"):
            out["internet"] = True
            continue
        seen.append(bare)
        if p.endswith("*"):
            used = list(seen)  # everything up to the last * has repeated it
    via = [c for c in used if not _ALIAS.match(c)]
    return {"via": via, "digipeated": bool(used), **out}


# -- positions ------------------------------------------------------------


def _ambiguous(minutes: str, hidden: int) -> float:
    """Minutes "MM.mm" with `hidden` digits blanked from the right: the middle."""
    digits = minutes.replace(".", "")
    known = digits[: 4 - hidden].ljust(4, "0")
    return float(known[:2] + "." + known[2:]) + (0.0, 0.05, 0.5, 5.0, 30.0)[hidden]


def _hidden(minutes: str) -> int | None:
    digits = minutes.replace(".", "")
    n = len(digits) - len(digits.rstrip(" "))
    return None if " " in digits.rstrip(" ") else n


def plain(body: str) -> dict | None:
    """Uncompressed `DDMM.mmN/DDDMM.mmE>` with ambiguity, and what follows it."""
    m = _PLAIN.match(body)
    if not m:
        return None
    h_lat, h_lon = _hidden(m[2]), _hidden(m[6])
    if h_lat is None or h_lon is None:
        return None
    hidden = max(h_lat, h_lon)  # the longitude follows the latitude's ambiguity
    lat_min, lon_min = _ambiguous(m[2], hidden), _ambiguous(m[6], hidden)
    if lat_min >= 60 or lon_min >= 60:
        return None
    lat = int(m[1]) + lat_min / 60
    lon = int(m[5]) + lon_min / 60
    out: dict[str, Any] = {
        "lat": -lat if m[3] == "S" else lat,
        "lon": -lon if m[7] == "W" else lon,
        "symbol": m[4] + m[8],
    }
    if hidden:
        out["ambiguity"] = hidden
    out["rest"] = body[m.end() :]
    return out


def compressed(body: str) -> dict | None:
    """Compressed `/YYYYXXXX$csT`: base-91 position, course/speed, range or altitude."""
    if len(body) < 13 or body[0] not in _COMPRESSED_TABLE:
        return None
    try:
        lat = 90 - _b91(body[1:5]) / 380926
        lon = -180 + _b91(body[5:9]) / 190463
    except ValueError:
        return None
    table = body[0]
    if "a" <= table <= "j":  # numeric overlays are sent as a..j
        table = chr(ord(table) - ord("a") + ord("0"))
    out: dict[str, Any] = {"lat": lat, "lon": lon, "symbol": table + body[9]}
    c, s, t = body[10], body[11], body[12]
    if c != " " and "!" <= s <= "{" and "!" <= t <= "{":
        if (ord(t) - 33) & 0x18 == 0x10:  # the fix came from GGA: cs is altitude
            out["alt_m"] = 1.002 ** _b91(c + s) * FT_TO_M
        elif "!" <= c <= "z":
            out["course"] = ((ord(c) - 33) * 4) % 360
            out["speed_kmh"] = (1.08 ** (ord(s) - 33) - 1) * KN_TO_KMH
        elif c == "{":
            out["range_km"] = 2 * 1.08 ** (ord(s) - 33) * MI_TO_KM
    out["rest"] = body[13:]
    return out


def _extension(pos: dict) -> None:
    """The 7-byte data extension after a plain position: course/speed, PHG, RNG."""
    rest = pos["rest"]
    weather_station = pos["symbol"][1:] == "_"
    cs = _CSE_SPD.match(rest)
    if cs:
        if not weather_station and cs[1].isdigit() and cs[2].isdigit():
            course, speed = int(cs[1]), int(cs[2])
            if 0 < course <= 360:
                pos["course"] = course % 360
            pos["speed_kmh"] = speed * KN_TO_KMH
        if not weather_station:
            pos["rest"] = rest[7:]
        return
    phg = _PHG.match(rest)
    if phg:
        d = int(phg[4])
        pos["phg"] = {
            "power_w": int(phg[1]) ** 2,
            "height_m": round(10 * 2 ** (ord(phg[2]) - 48) * FT_TO_M, 1),
            "gain_db": int(phg[3]),
            "direction_deg": d * 45 if 0 < d < 9 else None,
        }
        pos["rest"] = rest[7:]
        return
    rng = _RNG.match(rest)
    if rng:
        pos["range_km"] = int(rng[1]) * MI_TO_KM
        pos["rest"] = rest[7:]
    elif _DFS.match(rest):
        pos["rest"] = rest[7:]


def _dao(pos: dict) -> None:
    """!DAO! adds a third decimal of minutes (APRS 1.2) to a plain or Mic-E position."""
    m = _DAO.search(pos.get("rest", ""))
    if not m or pos.get("ambiguity"):
        return
    if m[1] == "W":
        if not (m[2].isdigit() and m[3].isdigit()):
            return
        dlat, dlon = int(m[2]) / 1000, int(m[3]) / 1000
    else:
        dlat, dlon = (ord(m[2]) - 33) / 91 / 100, (ord(m[3]) - 33) / 91 / 100
    pos["lat"] += math.copysign(dlat / 60, pos["lat"])
    pos["lon"] += math.copysign(dlon / 60, pos["lon"])
    pos["rest"] = pos["rest"].replace(m[0], "", 1)


def mic_e(dest: str, info: str) -> dict | None:
    """Mic-E: latitude and message in the destination, the rest in the info field."""
    dest = dest.split("-")[0]
    if len(dest) != 6 or len(info) < 9:
        return None
    digits: list[int | None] = []
    for ch in dest:
        if ch.isdigit():
            digits.append(int(ch))
        elif "A" <= ch <= "J":
            digits.append(ord(ch) - 65)
        elif "P" <= ch <= "Y":
            digits.append(ord(ch) - 80)
        elif ch in "KLZ":
            digits.append(None)  # an ambiguous (hidden) digit
        else:
            return None
    if any(d is None for d in digits[:2]):
        return None
    tail = digits[2:]
    hidden = 0
    while hidden < 4 and tail[3 - hidden] is None:
        hidden += 1
    if any(d is None for d in tail[: 4 - hidden]):
        return None
    minutes = "".join(str(d) for d in tail[: 4 - hidden]).ljust(4, " ")
    lat_min = _ambiguous(minutes[:2] + "." + minutes[2:], hidden)
    lat = digits[0] * 10 + digits[1] + lat_min / 60  # type: ignore[operator]
    north = "P" <= dest[3] <= "Z"
    offset = 100 if "P" <= dest[4] <= "Z" else 0
    west = "P" <= dest[5] <= "Z"
    if any(ord(ch) < 28 or ord(ch) > 127 for ch in info[1:7]):
        return None
    d = ord(info[1]) - 28 + offset
    if 180 <= d <= 189:
        d -= 80
    elif 190 <= d <= 199:
        d -= 190
    m = ord(info[2]) - 28
    if m >= 60:
        m -= 60
    h = ord(info[3]) - 28
    if m >= 60 or h >= 100:
        return None
    lon = d + _ambiguous(f"{m:02d}.{h:02d}", hidden) / 60  # same ambiguity as latitude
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
        "speed_kmh": speed * KN_TO_KMH,
    }
    if 0 < course <= 360:
        out["course"] = course % 360
    if hidden:
        out["ambiguity"] = hidden
    bits = [1 if ("A" <= c <= "K" or "P" <= c <= "Z") else 0 for c in dest[:3]]
    code = bits[0] * 4 + bits[1] * 2 + bits[2]
    custom = any("A" <= c <= "K" for c in dest[:3])
    standard = any("P" <= c <= "Z" for c in dest[:3])
    if code == 0:
        out["mic_e"] = "Emergency"
    elif custom and standard:
        out["mic_e"] = "Unknown"
    else:
        out["mic_e"] = f"Custom-{7 - code}" if custom else _MIC_E_STD[code]
    rest = info[9:].rstrip("\r\n")  # some radios end the packet like a line
    lead = rest[:1]
    if lead in (">", "]", "`", "'"):
        rest = rest[1:]
    alt = re.match(r"^([\x21-\x7b]{3})\}", rest)
    if alt:
        out["alt_m"] = float(_b91(alt[1]) - 10000)
        rest = rest[4:]
    if lead in ("`", "'") and len(rest) >= 2:
        rest = rest[:-2]  # a two-character radio type at the end
    elif lead in (">", "]") and rest[-1:] in ("=", "^"):
        rest = rest[:-1]  # Kenwood TH-D72 / TM-D710 marker
    out["rest"] = rest
    return out


def nmea(sentence: str) -> dict | None:
    """Raw GPS sentences ($GPRMC, $GPGGA, $GPGLL, also $GN..): position, motion, altitude."""
    body = sentence.split("*", 1)[0]
    f = body.split(",")
    kind = f[0][3:] if len(f[0]) == 6 else ""

    def latlon(lat: str, ns: str, lon: str, ew: str) -> tuple[float, float] | None:
        try:
            la = int(lat[:2]) + float(lat[2:]) / 60
            lo = int(lon[:3]) + float(lon[3:]) / 60
        except (ValueError, IndexError):
            return None
        if ns not in "NS" or ew not in "EW" or not ns or not ew:
            return None
        return (-la if ns == "S" else la, -lo if ew == "W" else lo)

    out: dict[str, Any] = {"nmea": kind}
    try:
        if kind == "RMC" and len(f) >= 9 and f[2] == "A":
            ll = latlon(f[3], f[4], f[5], f[6])
            if f[7]:
                out["speed_kmh"] = float(f[7]) * KN_TO_KMH
            if f[8]:
                out["course"] = round(float(f[8])) % 360
        elif kind == "GGA" and len(f) >= 10 and f[6] not in ("", "0"):
            ll = latlon(f[2], f[3], f[4], f[5])
            if f[9]:
                out["alt_m"] = float(f[9])
        elif kind == "GLL" and len(f) >= 5 and (len(f) < 7 or f[6] in ("A", "")):
            ll = latlon(f[1], f[2], f[3], f[4])
        else:
            return None
    except ValueError:
        return None
    if ll is None:
        return None
    out["lat"], out["lon"] = ll
    out["symbol"] = "/>"
    out["rest"] = ""
    return out


def maidenhead(locator: str) -> tuple[float, float] | None:
    """Centre of a 4- or 6-character Maidenhead square."""
    if not _LOCATOR.match(locator):
        return None
    lon = (ord(locator[0].upper()) - 65) * 20 - 180 + int(locator[2]) * 2
    lat = (ord(locator[1].upper()) - 65) * 10 - 90 + int(locator[3])
    if len(locator) == 6:
        lon += (ord(locator[4].lower()) - 97) * 5 / 60 + 2.5 / 60
        lat += (ord(locator[5].lower()) - 97) * 2.5 / 60 + 1.25 / 60
    else:
        lon += 1
        lat += 0.5
    return lat, lon


# -- weather --------------------------------------------------------------


def weather(text: str) -> dict:
    """APRS weather fields: wind (ccc/sss or c s g), t, r, p, P, h, b, L, l, snow, #."""
    out: dict[str, Any] = {}
    cs = _CSE_SPD.match(text)
    if cs:  # course/speed in front = wind direction/speed
        if cs[1].isdigit():
            out["wind_dir_deg"] = int(cs[1]) % 360
        if cs[2].isdigit():
            out["wind_kmh"] = round(int(cs[2]) * MPH_TO_KMH, 1)
        text = text[7:]
    wind_done = bool(cs)
    i = 0
    while i < len(text) and text[i] in _WX_WIDTH:
        k = text[i]
        w = _WX_WIDTH[k]
        v = text[i + 1 : i + 1 + w]
        i += 1 + w
        if k not in "csg":
            wind_done = True
        if len(v) < w or not (v.isdigit() or (k == "t" and v[:1] == "-" and v[1:].isdigit())):
            continue  # "..." or spaces: not measured
        n = int(v)
        if k == "c":
            out["wind_dir_deg"] = n % 360
        elif k == "s" and not wind_done:
            out["wind_kmh"] = round(n * MPH_TO_KMH, 1)
        elif k == "s":
            out["snow_24h_cm"] = round(n * 2.54, 1)
        elif k == "g":
            out["gust_kmh"] = round(n * MPH_TO_KMH, 1)
        elif k == "t":
            out["temp_c"] = round((n - 32) * 5 / 9, 1)
        elif k == "r":
            out["rain_1h_mm"] = round(n * HUNDREDTH_INCH_MM, 1)
        elif k == "p":
            out["rain_24h_mm"] = round(n * HUNDREDTH_INCH_MM, 1)
        elif k == "P":
            out["rain_midnight_mm"] = round(n * HUNDREDTH_INCH_MM, 1)
        elif k == "h":
            out["humidity"] = 100 if n == 0 else n
        elif k == "b":
            out["pressure_hpa"] = n / 10
        elif k == "L":
            out["luminosity_wm2"] = n
        elif k == "l":
            out["luminosity_wm2"] = n + 1000
        elif k == "#":
            out["rain_counter"] = n
    return out


# -- the packet -----------------------------------------------------------


def _comment(text: str) -> str:
    """Free text for people: no control characters."""
    return _CONTROL.sub(" ", text).strip()[:MAX_COMMENT]


def _finish(out: dict, pos: dict) -> dict:
    """Merge a decoded position into the result: weather, altitude, comment, rounding."""
    _dao(pos)
    rest = pos.pop("rest", "") or ""
    if pos["symbol"][1:] == "_":
        out["kind"] = "weather"
        out["weather"] = weather(rest)
        rest = ""
    alt = _ALT.search(rest)
    if alt and "alt_m" not in pos:
        pos["alt_m"] = int(alt[1]) * FT_TO_M
    if comment := _comment(_ALT.sub("", rest, count=1)):
        pos["comment"] = comment
    pos["lat"], pos["lon"] = round(pos["lat"], 6), round(pos["lon"], 6)
    for k in ("speed_kmh", "alt_m", "range_km"):
        if k in pos:
            pos[k] = round(pos[k], 1)
    if not _valid(pos["lat"], pos["lon"]):
        return out | {"kind": "unknown"}
    return out | pos


def _position(out: dict, body: str, kind: str = "position") -> dict:
    pos = plain(body)
    if pos:
        _extension(pos)
    else:
        pos = compressed(body)
    if not pos:
        return out | {"kind": "unknown"}
    return _finish(out | {"kind": kind}, pos)


def parse(src: str, dst: str, path: list[str], info: str, _depth: int = 0) -> dict:
    """One APRS packet (source, destination, path, information field) to a dict."""
    path = [str(p) for p in path[:MAX_PATH]]
    out: dict[str, Any] = {"from": src, "to": dst, "path": path, **path_info(path)}
    if "<0x" in info:
        info = _PRINTED.sub(lambda m: chr(int(m[1], 16)), info[: 6 * MAX_INFO])
    info = info[:MAX_INFO]
    if not info:
        return out | {"kind": "empty"}
    t, body = info[0], info[1:]
    if t == "}":
        m = HEADER.match(body)
        if not m or _depth:
            return out | {"kind": "other"}
        inner = parse(m[1], m[2], [p for p in m[3].split(",") if p], m[4], _depth + 1)
        inner["third_party"] = {"from": src, "path": path}
        inner["via"], inner["digipeated"] = out["via"], out["digipeated"]
        return inner
    if t in "!=":
        if body.startswith("!"):  # "!!": Ultimeter weather logging
            return out | {"kind": "other"}
        return _position(out, body)
    if t in "/@":
        if len(body) < 8 or not _TIMESTAMP.match(body):
            return out | {"kind": "unknown"}
        return _position(out | {"timestamp": body[:7]}, body[7:])
    if t == ";":  # object: name(9) live */killed _ time(7) position
        if len(body) < 18 or body[9] not in "*_":
            return out | {"kind": "unknown"}
        name = body[:9].strip()
        res = _position(
            out | {"object": name, "killed": body[9] == "_", "timestamp": body[10:17]},
            body[17:],
            "object",
        )
        return res
    if t == ")":  # item: name(3-9) live !/killed _ position
        cuts = [i for i in (body.find("!", 3), body.find("_", 3)) if 3 <= i <= 9]
        if not cuts:
            return out | {"kind": "unknown"}
        cut = min(cuts)
        return _position(
            out | {"object": body[:cut], "killed": body[cut] == "_"}, body[cut + 1 :], "item"
        )
    if t in _MIC_E_TYPES:
        pos = mic_e(dst, info)
        if not pos:
            return out | {"kind": "unknown"}
        return _finish(out | {"kind": "position"}, pos)
    if t == "$":
        if info.startswith(("$GP", "$GN", "$GL", "$GA", "$BD")):
            pos = nmea(info)
            if pos:
                return _finish(out | {"kind": "position"}, pos)
            return out | {"kind": "unknown"}
        return out | {"kind": "other"}  # $ULTW weather and others
    if t == "[":
        loc = body.split("]", 1)
        ll = maidenhead(loc[0]) if len(loc) == 2 else None
        if not ll:
            return out | {"kind": "unknown"}
        res = out | {"kind": "position", "lat": round(ll[0], 6), "lon": round(ll[1], 6)}
        res["locator"] = loc[0]
        if comment := _comment(loc[1]):
            res["comment"] = comment
        return res
    if t == "_":  # positionless weather: MDHM timestamp, then c s g t ...
        if len(body) < 8 or not body[:8].isdigit():
            return out | {"kind": "unknown"}
        return out | {"kind": "weather", "timestamp": body[:8], "weather": weather(body[8:])}
    if t == ">":
        text = body
        if len(text) >= 7 and text[:6].isdigit() and text[6] == "z":
            out["timestamp"], text = text[:7], text[7:]
        loc = _STATUS_LOCATOR.match(text)
        if loc:
            ll = maidenhead(loc[1])
            if ll:
                out |= {"lat": round(ll[0], 6), "lon": round(ll[1], 6), "locator": loc[1]}
                out["symbol"] = loc[2]
                text = loc[3] or ""
        out["kind"] = "status"
        if comment := _comment(text):
            out["comment"] = comment
        return out
    if t == ":":
        if (
            len(body) >= 10
            and body[9] == ":"
            and body[10:].startswith(("PARM.", "UNIT.", "EQNS.", "BITS."))
        ):
            return out | {"kind": "telemetry"}  # channel names for the sender's telemetry
        return out | {"kind": "message"}  # counted, contents not kept
    if info.startswith("T#"):
        return out | _telemetry(info[2:])
    if t == "?":
        return out | {"kind": "query"}
    if t == "<":
        return out | {"kind": "capabilities"}
    i = info.find("!", 1, 41)
    if i > 0:  # text before the "!" is allowed within 40 characters
        res = _position(dict(out), info[i + 1 :])
        if res["kind"] != "unknown":
            return res
    return out | {"kind": "other"}


def _telemetry(body: str) -> dict:
    """T#sss,a1,a2,a3,a4,a5,bbbbbbbb: sequence, up to five values, eight bits."""
    f = body.split(",")
    out: dict[str, Any] = {"kind": "telemetry", "seq": f[0][:5]}
    values = []
    for v in f[1:6]:
        try:
            x = float(v)
        except ValueError:
            break
        if not math.isfinite(x):
            break
        values.append(x)
    out["values"] = values
    if len(f) > 6 and re.fullmatch(r"[01]{8}", f[6][:8]):
        out["bits"] = f[6][:8]
    return out


def parse_line(line: str) -> dict | None:
    """A TNC2 line (Dire Wolf, APRS-IS: `SRC>DST,PATH:info`) to parse(); None if not one."""
    line = line.strip()
    if line.startswith("["):  # Dire Wolf's channel and time prefix: "[0.3] "
        line = line.split("]", 1)[-1].lstrip()
    m = HEADER.match(line[: 6 * MAX_INFO + 120])  # as printed: see parse()
    if not m:
        return None
    return parse(m[1], m[2], [p for p in m[3].split(",") if p], m[4])

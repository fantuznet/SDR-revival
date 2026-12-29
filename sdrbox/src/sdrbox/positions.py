"""Where a decoded message came from: one place to turn any decode into a position.

    position_of(kind, data)  ->  {"lat", "lon", ...} or None

Used by the traffic map (trafficmap.py) and anything else that needs the
position of a decode (the antenna survey). Pure functions, no I/O.

What each kind carries:

- adsb: readsb / dump1090 aircraft rows (lat, lon, alt_baro or alt_geom in
  feet, gs in knots, track).
- ais: AIS-catcher JSON (lat, lon, speed in knots, course, heading). 91/181
  mean "not available" in AIS and are dropped.
- aprs: Dire Wolf's frame (src, dst, path, info), read by aprsparse.py
  (shared with sdrdsp): plain with ambiguity, compressed, Mic-E, objects,
  items, raw GPS sentences, Maidenhead squares; the frame's own lat/lon is
  the fallback. An object's position belongs to the object, not the sender,
  and a third-party packet's to the station inside it (`ident`).
- acars: ADS-C basic reports decoded by libacars, including its event reports.
- anything else (rtl_433 sensors with a GPS, radiosondes, future decoders):
  lat/lon (or latitude/longitude) fields.
- a Maidenhead locator (WSPR, FT8): maidenhead() gives the square's centre
  and size, so the map can draw the square instead of a fake exact point.
"""

from __future__ import annotations

import math
import re
from collections import OrderedDict
from typing import Any

from . import aprsparse

FT_TO_M = 0.3048
KN_TO_KMH = 1.852


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError, OverflowError):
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

_APRS_KEYS = ("lat", "lon", "symbol", "course", "speed_kmh", "alt_m", "range_km", "comment",
              "object", "killed", "ambiguity", "locator", "mic_e")  # fmt: skip


def aprs(data: dict) -> dict | None:
    """Position of an APRS frame: {lat, lon, symbol, course, speed_kmh, alt_m,
    comment, object, killed, ambiguity, locator, mic_e, ident, digipeated}, or
    None when it carries no position. aprsparse (shared with sdrdsp) reads the
    packet; ident is the real sender of a third-party packet."""
    info = data.get("info")
    if not isinstance(info, str) or not info:
        return None
    path = data.get("path") or []
    path = [str(p) for p in path] if isinstance(path, list) else []
    src = str(data.get("src") or data.get("from") or "")
    dst = str(data.get("dst") or data.get("to") or "")
    p = aprsparse.parse(src, dst, path, info)
    if "lat" in p:
        pos: dict[str, Any] = {k: p[k] for k in _APRS_KEYS if k in p}
    else:
        lat, lon = _num(data.get("lat")), _num(data.get("lon"))
        if not valid(lat, lon):
            return None
        pos = {"lat": lat, "lon": lon}
    if "comment" in pos:
        pos["comment"] = pos["comment"][:120]
    if "third_party" in p and p.get("from"):
        pos["ident"] = p["from"]
    pos["digipeated"] = p["digipeated"]
    pos["lat"], pos["lon"] = round(pos["lat"], 6), round(pos["lon"], 6)
    return pos if valid(pos["lat"], pos["lon"]) else None


# -- ACARS ----------------------------------------------------------------

# libacars/adsc.c uses the basic report format for these six tags (7, 9, 10,
# 18, 19 and 20). Projected waypoints have lat/lon too, but are not fixes.
ADSC_REPORTS = (
    "basic_report",
    "emerg_basic_report",
    "lat_dev_change_event",
    "vspd_chg_event",
    "alt_range_event",
    "wpt_change_event",
)
MAX_ADSC_TAGS = 64
MAX_ADSC_CODE = 16  # aircraft registration or flight number


def adsc_frame(data: dict) -> dict | None:
    """The libacars frame around an ADS-C message, only at known decoder paths."""
    if "vdl2" in data:  # dumpvdl2
        path = ("vdl2", "avlc", "acars")
    elif "hfdl" in data:  # dumphfdl
        path = ("hfdl", "lpdu", "hfnpdu", "acars")
    elif "libacars" in data:  # acarsdec
        path = ("libacars",)
    elif "acars" in data:  # the libacars protocol tree on its own
        path = ("acars",)
    else:
        path = ()
    frame = data
    for key in path:
        frame = frame.get(key)
        if not isinstance(frame, dict):
            return None
    arinc = frame.get("arinc622")
    if isinstance(arinc, dict) and isinstance(arinc.get("adsc"), dict):
        return frame
    return None


def adsc_sender(frame: dict) -> tuple[str | None, str | None]:
    """Registration and flight from a wrapped libacars frame."""

    def code(key: str) -> str | None:
        value = frame.get(key)
        if isinstance(value, str) and len(value) <= MAX_ADSC_CODE:
            return value.strip().lstrip(".") or None
        return None

    flight = code("flight")
    return code("reg") or flight, flight


def _adsc(frame: dict) -> dict | None:
    arinc = frame["arinc622"]
    adsc = arinc["adsc"]
    tags = adsc.get("tags")
    if (
        frame.get("err")
        or frame.get("crc_ok", True) is not True
        or arinc.get("msg_type", "adsc_msg") != "adsc_msg"
        or arinc.get("crc_ok", True) is not True
        or adsc.get("err")
        or not isinstance(tags, list)
    ):
        return None
    for tag in tags[:MAX_ADSC_TAGS]:
        if not isinstance(tag, dict) or len(tag) != 1:
            continue
        name, report = next(iter(tag.items()))
        if name not in ADSC_REPORTS or not isinstance(report, dict):
            continue
        lat, lon = _num(report.get("lat")), _num(report.get("lon"))
        accuracy = _num(report.get("pos_accuracy_nm", 0))
        if not valid(lat, lon) or accuracy is None or accuracy < 0:  # -1: navigation lost
            continue
        # libacars reports one of seven upper bounds in nautical miles.
        # A missing field or an unfamiliar code is not a precision estimate.
        limit = accuracy if accuracy in (0.05, 0.25, 1, 4, 8, 15, 30) else None
        pos: dict[str, Any] = {"lat": lat, "lon": lon, "adsc": {"below_nm": limit}}
        alt = _num(report.get("alt"))  # signed 16-bit value in steps of four feet
        if alt is not None and -131_072 <= alt <= 131_068:
            pos["alt_m"] = round(alt * FT_TO_M)
        # Older logs have no sender column for the VDL2 and HFDL wrappers.
        if ident := adsc_sender(frame)[0]:
            pos["ident"] = ident
        return pos
    return None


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
    if kind in ("acars", "other") and (frame := adsc_frame(data)) is not None:
        return _generic(data) or _adsc(frame)
    return _generic(data)


# readsb "type" of rows whose position did not come out of the aircraft's own
# signal: rebroadcast by a ground station (ADS-R, TIS-B), sent over satellite
# (ADS-C) or computed by a network of other receivers (MLAT).
RELAYED_ADSB = ("adsr", "tisb", "adsc", "mlat")


def heard_direct(kind: str, data: dict) -> bool:
    """Did this antenna hear the thing at that position itself?

    False when the position was relayed (an APRS digipeater or gateway, an AIS
    repeater, TIS-B, MLAT) or belongs to something else than the sender (an
    APRS object, a virtual AIS buoy). Such a decode says nothing about how far
    or in which direction the antenna hears."""
    if kind in ("acars", "other") and adsc_frame(data) is not None:
        return False  # an ADS-C report can reach us by relay or satellite
    if kind == "adsb":
        if str(data.get("type") or "").lower().startswith(RELAYED_ADSB):
            return False
        # readsb and dump1090 list the fields that came from MLAT or TIS-B.
        return not any(
            isinstance(data.get(k), list) and ("lat" in data[k] or "lon" in data[k])
            for k in ("mlat", "tisb")
        )
    if kind == "ais":
        return not (_num(data.get("repeat")) or data.get("virtual_aid") is True)
    if kind == "aprs":
        path = data.get("path") or []
        info = str(data.get("info") or "")
        if any("*" in str(p) for p in path) or info.startswith(("}", ";", ")")):
            return False
        pos = aprs(data)
        return pos is None or not (pos["digipeated"] or pos.get("object") or pos.get("ident"))
    return True


_ALIAS = re.compile(
    r"(WIDE|TRACE|RELAY|GATE|ECHO|TEMP|RFONLY|NOGATE|TCPIP|TCPXX|q[A-Z]{2})\d*(-\d+)?$"
)


def heard_station(data: dict) -> str | None:
    """The callsign whose transmission of an APRS frame reached this antenna: the
    last digipeater that repeated it, or its sender. None when that one kept its
    callsign out of the path."""
    path = data.get("path") or []
    path = [str(p).strip() for p in path] if isinstance(path, list) else []
    last = max((i for i, p in enumerate(path) if p.endswith("*")), default=None)
    if last is None:
        return str(data.get("src") or data.get("from") or "").strip().upper() or None
    # A digipeater writes its call in front of the alias it used up: HB9AB-1,WIDE1*.
    for p in path[last::-1][:2]:
        call = p.rstrip("*").upper()
        if not _ALIAS.match(call):
            return call or None
    return None


class Senders:
    """Where the senders are whose message does not say it. A digipeater stands where
    its own beacon puts it. An aircraft that sends a text by ACARS is where its
    transponder says at that moment."""

    MOST = 5000
    FIXED_S = 86400.0  # a digipeater: it was there within a day
    MOBILE_S = 1800.0  # another station: it may have driven on
    AIRCRAFT_S = 120.0  # stored once a minute

    def __init__(self) -> None:
        self._last: OrderedDict[tuple[str, str], tuple[float, dict, dict]] = OrderedDict()

    def _keep(self, kind: str, name: str, ts: float, pos: dict, data: dict) -> None:
        key = (kind, name)
        if key in self._last and self._last[key][0] > ts:
            return
        self._last[key] = (ts, pos, data)
        self._last.move_to_end(key)
        while len(self._last) > self.MOST:
            self._last.popitem(last=False)

    @staticmethod
    def _tail(text: Any) -> str:
        return re.sub(r"[^A-Z0-9]", "", str(text or "").upper())

    def learn(self, ts: float, kind: str, data: dict) -> None:
        if kind not in ("adsb", "aprs"):
            return
        pos = position_of(kind, data)
        if pos is None:
            return
        if kind == "aprs":
            call = pos.get("ident") or data.get("src") or data.get("from")
            if call and not pos.get("object"):
                self._keep(kind, str(call).strip().upper(), ts, pos, {})
        elif "alt_m" in pos:
            fact = {k: data.get(k) for k in ("alt_baro", "alt_geom", "gs", "track")}
            for name in (str(data.get("hex") or "").upper(), self._tail(data.get("r"))):
                if name:
                    self._keep(kind, name, ts, pos, fact)

    def find(self, ts: float, kind: str, data: dict) -> tuple[str, dict] | None:
        """(who was heard, a decode that says where it was), or None."""
        if kind == "aprs":
            call = heard_station(data)
            if call is None:
                return None
            own = not any(str(p).endswith("*") for p in data.get("path") or [])
            got = self._last.get((kind, call))
            if got is None or abs(ts - got[0]) > (self.MOBILE_S if own else self.FIXED_S):
                return None
            return call, {k: got[1][k] for k in ("lat", "lon", "alt_m") if k in got[1]}
        if kind != "acars" or not heard_direct(kind, data):
            return None
        for name in (str(data.get("icao") or "").upper(), self._tail(data.get("tail"))):
            got = self._last.get(("adsb", name)) if name else None
            if got is None or abs(ts - got[0]) > self.AIRCRAFT_S:
                continue
            pos, fact = got[1], got[2]
            gs, track = _num(fact["gs"]), _num(fact["track"])
            km = (gs or 0.0) * KN_TO_KMH * (ts - got[0]) / 3600
            way = math.radians(track or 0.0)
            lat = pos["lat"] + km * math.cos(way) / 111.2
            lon = pos["lon"] + km * math.sin(way) / (111.2 * math.cos(math.radians(pos["lat"])))
            return name, {"lat": lat, "lon": lon, "alt_m": pos["alt_m"], **fact}
        return None


def position_ident(pos: dict, ident: str | None) -> str | None:
    """The owner of a fix. Relayed packets and APRS objects have their own map keys."""
    if pos.get("object"):
        return f"obj:{pos['object']}"
    return pos.get("ident") or ident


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

"""APRS: positions, weather stations and digipeater paths on 144.800 MHz.

APRS is the amateur radio packet network: cars, hikers, balloons, weather
stations and digipeaters send short AX.25 packets on 144.800 MHz (Europe)
with position, course, altitude and weather. The box decodes them with
Dire Wolf; this module reads Dire Wolf's TNC2 lines
(`HB9XYZ-9>APRS,WIDE1-1:!4700.00N/00800.00E>comment`), decodes the four
position formats (plain, compressed, Mic-E, objects) and weather reports,
and builds a station table: last position, distance from home, heard
direct or through a digipeater, temperature, wind, pressure, humidity.

APRS is public by design (amateur radio may not be encrypted). Feeding
packets you hear to APRS-IS (an "igate") is opt-in, see
docs/data-sharing.md.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict

from ._common import bearing_deg, haversine_m

META = {
    "name": "aprs",
    "title": "APRS station, track and weather map",
    "hardware": "An RTL stick on 144.800 MHz with the VHF antenna; Dire Wolf (already a decoder station)",
    "input": "Dire Wolf / TNC2 text lines (or APRS-IS lines from `sdrdsp hub fetch aprs-is`)",
    "inventiveness": 2,
    "usefulness": 5,
    "difficulty": 1,
    "summary": "Every APRS station heard: where, how (direct or digipeated), and its weather",
    "references": [
        ("APRS Protocol Reference 1.0.1", "http://www.aprs.org/doc/APRS101.PDF"),
        ("Dire Wolf", "https://github.com/wb2osz/direwolf"),
        ("APRS-IS", "https://www.aprs-is.net/"),
    ],
}

LINE = re.compile(
    r"^(?:\[[^\]]*\]\s*)?([A-Z0-9-]{1,9})>([A-Z0-9-]{1,9})((?:,[A-Za-z0-9*-]+)*):(.*)$"
)
POS = re.compile(r"^(\d{2})(\d{2}\.\d{2})([NS])(.)(\d{3})(\d{2}\.\d{2})([EW])(.)")
WX = re.compile(r"([cgtrpPhbsL])(-?\d{2,5}|\.{2,5}| {2,5})")


def _b91(s: str) -> int:
    v = 0
    for ch in s:
        v = v * 91 + ord(ch) - 33
    return v


def _uncompressed(body: str) -> dict | None:
    m = POS.match(body)
    if not m:
        return None
    lat = int(m[1]) + float(m[2]) / 60
    lon = int(m[5]) + float(m[6]) / 60
    return {
        "lat": -lat if m[3] == "S" else lat,
        "lon": -lon if m[7] == "W" else lon,
        "symbol": m[4] + m[8],
        "rest": body[m.end() :],
    }


def _compressed(body: str) -> dict | None:
    if len(body) < 13 or body[0] not in "/\\ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghij":
        return None
    try:
        lat = 90 - _b91(body[1:5]) / 380926
        lon = -180 + _b91(body[5:9]) / 190463
    except ValueError:
        return None
    out = {"lat": lat, "lon": lon, "symbol": body[0] + body[9], "rest": body[13:]}
    cs = body[10:12]
    if cs[0] != " " and (ord(body[12]) - 33) & 0x18 == 0x10:  # altitude
        out["alt_m"] = 1.002 ** _b91(cs) * 0.3048
    elif cs[0] != " " and "!" <= cs[0] <= "z":
        out["course"] = (ord(cs[0]) - 33) * 4
        out["speed_kmh"] = (1.08 ** (ord(cs[1]) - 33) - 1) * 1.852
    return out


def _mic_e(dest: str, info: str) -> dict | None:
    """Mic-E: latitude in the destination field, longitude and speed in the info field."""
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
    return {
        "lat": lat if north else -lat,
        "lon": -lon if west else lon,
        "symbol": info[8] + info[7],
        "speed_kmh": speed * 1.852,
        "course": course,
        "rest": info[9:],
    }


def weather(text: str) -> dict:
    """APRS weather fields (after the position): c, s, g, t, r, p, P, h, b."""
    out = {}
    if re.match(r"^\d{3}/\d{3}", text):  # course/speed in front = wind direction/speed
        out["wind_dir_deg"] = int(text[:3])
        out["wind_kmh"] = round(int(text[4:7]) * 1.609, 1)
        text = text[7:]
    for k, v in WX.findall(text):
        if not v.strip(" .").lstrip("-").isdigit():
            continue
        n = int(v)
        if k == "c":
            out["wind_dir_deg"] = n
        elif k == "s":
            out["wind_kmh"] = round(n * 1.609, 1)
        elif k == "g":
            out["gust_kmh"] = round(n * 1.609, 1)
        elif k == "t":
            out["temp_c"] = round((n - 32) * 5 / 9, 1)
        elif k == "r":
            out["rain_1h_mm"] = round(n * 0.254, 1)
        elif k == "p":
            out["rain_24h_mm"] = round(n * 0.254, 1)
        elif k == "h":
            out["humidity"] = 100 if n == 0 else n
        elif k == "b":
            out["pressure_hpa"] = n / 10
    return out


def decode(line: str) -> dict | None:
    """One TNC2 line to a dict with source, path, kind and the decoded fields."""
    m = LINE.match(line.strip())
    if not m:
        return None
    src, dst, path, info = m[1], m[2], [p for p in m[3].split(",") if p], m[4]
    out: dict = {
        "from": src,
        "to": dst,
        "path": path,
        "digipeated": any(p.endswith("*") for p in path),
    }
    if not info:
        return out | {"kind": "empty"}
    t, body = info[0], info[1:]
    name = None
    if t == ";" and len(body) >= 17:  # object: name(9) * timestamp(7) position
        name, body, t = body[:9].strip(), body[17:], "!"
    if t in "/@" and len(body) >= 7:  # timestamp in front
        body, t = body[7:], "!"
    if t in "!=":
        pos = _uncompressed(body) or _compressed(body)
        if not pos:
            return out | {"kind": "unknown"}
        out |= {"kind": "object" if name else "position", "object": name}
        rest = pos.pop("rest")
        out |= pos
        if pos["symbol"][1] == "_":
            out["kind"] = "weather"
            out["weather"] = weather(rest)
        else:
            alt = re.search(r"/A=(-?\d{6})", rest)
            if alt:
                out["alt_m"] = int(alt[1]) * 0.3048
            out["comment"] = re.sub(r"/A=-?\d{6}", "", rest).strip()
        return out
    if t in "`'":
        pos = _mic_e(dst, info)
        if pos:
            pos.pop("rest")
            return out | {"kind": "position"} | pos
    if t == "_":
        return out | {"kind": "weather", "weather": weather(body[8:])}
    if t == ">":
        return out | {"kind": "status", "comment": body}
    if t == ":":
        return out | {"kind": "message"}  # counted, contents not kept
    if info.startswith("T#"):
        return out | {"kind": "telemetry"}
    return out | {"kind": "other"}


def stations(lines: list[str], home: tuple[float, float] | None = None) -> dict:
    table: dict[str, dict] = {}
    kinds: dict[str, int] = defaultdict(int)
    for line in lines:
        p = decode(line)
        if not p:
            continue
        kinds[p["kind"]] += 1
        key = p.get("object") or p["from"]
        s = table.setdefault(key, {"call": key, "packets": 0, "direct": 0, "digipeated": 0})
        s["packets"] += 1
        s["digipeated" if p["digipeated"] else "direct"] += 1
        if "lat" in p:
            if s.get("lat") is not None:
                s["moved_m"] = s.get("moved_m", 0) + haversine_m(
                    s["lat"], s["lon"], p["lat"], p["lon"]
                )
            s.update(lat=p["lat"], lon=p["lon"], symbol=p["symbol"])
            for k in ("alt_m", "speed_kmh", "course"):
                if k in p:
                    s[k] = p[k]
            if home:
                s["km"] = haversine_m(*home, p["lat"], p["lon"]) / 1e3
                s["bearing"] = bearing_deg(*home, p["lat"], p["lon"])
        if p.get("weather"):
            s["weather"] = p["weather"]
    rows = sorted(table.values(), key=lambda s: -s["packets"])
    wx = [s for s in rows if "weather" in s]
    return {
        "stations": len(rows),
        "packets": dict(kinds),
        "table": rows,
        "weather_stations": len(wx),
        "temperatures_c": {s["call"]: s["weather"].get("temp_c") for s in wx},
    }


# ------------------------------------------------------------ encoders (simulation)


def enc_uncompressed(lat: float, lon: float, sym: str = "/>") -> str:
    la, lo = abs(lat), abs(lon)
    return (
        f"{int(la):02d}{(la % 1) * 60:05.2f}{'N' if lat >= 0 else 'S'}{sym[0]}"
        f"{int(lo):03d}{(lo % 1) * 60:05.2f}{'E' if lon >= 0 else 'W'}{sym[1]}"
    )


def _to_b91(v: int, n: int = 4) -> str:
    out = ""
    for _ in range(n):
        out = chr(v % 91 + 33) + out
        v //= 91
    return out


def enc_compressed(lat: float, lon: float, sym: str = "/O", alt_ft: float | None = None) -> str:
    y = _to_b91(round(380926 * (90 - lat)))
    x = _to_b91(round(190463 * (180 + lon)))
    if alt_ft is None:
        return f"{sym[0]}{y}{x}{sym[1]}  !"
    cs = _to_b91(round(math.log(alt_ft) / math.log(1.002)), 2)
    return f"{sym[0]}{y}{x}{sym[1]}{cs}{chr(33 + 0x10)}"


def enc_mic_e(
    lat: float, lon: float, speed_kn: int = 0, course: int = 0, sym: str = ">/"
) -> tuple[str, str]:
    la = abs(lat)
    mm = round((la % 1) * 6000)
    digits = f"{int(la):02d}{mm // 100:02d}{mm % 100:02d}"
    lo = abs(lon)
    d = int(lo)
    offset = d >= 100 or d < 10
    dest = ""
    for i, ch in enumerate(digits):
        flag = (i == 3 and lat >= 0) or (i == 4 and offset) or (i == 5 and lon < 0)
        dest += chr(ord(ch) + 32) if flag else ch  # '0'+32 = 'P'
    if d < 10:
        dd = d + 90
    elif d < 100:
        dd = d
    elif d < 110:
        dd = d - 20
    else:
        dd = d - 100
    m100 = round((lo % 1) * 6000)
    mins, hund = divmod(m100, 100)
    sp_hi, sp_lo = divmod(speed_kn, 10)
    info = (
        "`" + chr(dd + 28) + chr(mins + 28) + chr(hund + 28)
        + chr(sp_hi + 28) + chr(sp_lo * 10 + course // 100 + 28) + chr(course % 100 + 28)
        + sym[0] + sym[1]
    )  # fmt: skip
    return dest, info


def simulate(home=(46.5, 7.0)):
    from ._common import offset_latlon

    p1 = offset_latlon(*home, 3000, 4000)
    p2 = offset_latlon(*home, -12000, 2000)
    p3 = offset_latlon(*home, 500, -25000)
    p4 = offset_latlon(*home, 8000, 8000)
    dest, info = enc_mic_e(*p3, speed_kn=45, course=270)
    lines = [
        f"[0.5] N0CALL-9>APRS,WIDE1-1:!{enc_uncompressed(*p1)}Driving /A=001234",
        f"N0WX>APRS,RELAY*,WIDE2-1:@141200z{enc_uncompressed(*p2, '/_')}220/004g010t041r000p012h85b10132",
        f"N0MIC-7>{dest},WIDE1-1:{info}",
        f"N0BAL-11>APRS:={enc_compressed(*p4, '/O', alt_ft=12000.0)}Balloon",
        f"N0OBJ>APRS:;EVENT    *141200z{enc_uncompressed(*p1, '/E')}Field day",
        "N0STA>APRS:>On the air",
        "N0MSG>APRS::N0CALL-9 :hello{1",
        "not an aprs line",
    ]
    truth = {"N0CALL-9": p1, "N0WX": p2, "N0MIC-7": p3, "N0BAL-11": p4, "EVENT": p1}
    return lines, truth


def demo(seed: int = 1) -> dict:
    home = (46.5, 7.0)
    lines, truth = simulate(home)
    res = stations(lines, home)
    by = {s["call"]: s for s in res["table"]}
    ok = all(
        call in by and haversine_m(by[call]["lat"], by[call]["lon"], *p) < 30
        for call, p in truth.items()
    )
    ok = ok and abs(by["N0WX"]["weather"]["temp_c"] - 5.0) < 0.1
    ok = (
        ok and abs(by["N0BAL-11"]["alt_m"] - 3657.6) < 20 and abs(by["N0MIC-7"]["course"] - 270) < 1
    )
    res["ok"] = bool(ok and by["N0WX"]["digipeated"] == 1)
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    home = None
    if opts.get("home"):
        lat, lon = str(opts["home"]).split(":")
        home = (float(lat), float(lon))
    lines = [tnc2(line) for line in Path(path).read_text(errors="replace").splitlines()]
    return stations(lines, home)


def tnc2(line: str) -> str:
    """A frame as sdrbox's feed stores it (JSON: src, dst, path, info) back to TNC2."""
    if not line.lstrip().startswith("{"):
        return line
    try:
        m = json.loads(line)
    except ValueError:
        return line
    if not isinstance(m, dict) or not (m.get("src") or m.get("from")):
        return line
    path = m.get("path") or []
    if isinstance(path, str):
        path = [p for p in path.split(",") if p]
    head = ",".join([str(m.get("dst") or m.get("to") or "APRS"), *map(str, path)])
    return f"{m.get('src') or m.get('from')}>{head}:{m.get('info', '')}"

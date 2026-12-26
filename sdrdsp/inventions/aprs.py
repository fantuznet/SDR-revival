"""APRS: positions, weather stations and digipeater paths on 144.800 MHz.

APRS is the amateur radio packet network: cars, hikers, balloons, weather
stations and digipeaters send short AX.25 packets on 144.800 MHz (Europe;
144.390 MHz in North America, others elsewhere: `sdrdsp invent show aprs`)
with position, course, altitude and weather. The box decodes them with
Dire Wolf; this module reads Dire Wolf's TNC2 lines
(`HB9XYZ-9>APRS,WIDE1-1:!4700.00N/00800.00E>comment`) with the shared
parser in sdrdsp/aprsparse.py (plain with ambiguity, compressed, Mic-E,
objects, items, raw GPS sentences, Maidenhead squares, weather, status,
telemetry, third-party packets) and builds a station table: last position,
distance from home, heard direct or through a digipeater (APRS-IS hops do
not count), temperature, wind, pressure, humidity.

APRS is public by design (amateur radio may not be encrypted). Feeding
packets you hear to APRS-IS (an "igate") is opt-in, see
docs/data-sharing.md.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict

from .. import aprsparse
from ..aprsparse import weather  # noqa: F401  (the public helper)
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


def decode(line: str) -> dict | None:
    """One TNC2 line to a dict with source, path, kind and the decoded fields
    (sdrdsp/aprsparse.py: every position format, weather, objects, items,
    status, telemetry, third-party packets and APRS-IS paths)."""
    return aprsparse.parse_line(line)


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
    lat: float, lon: float, speed_kn: int = 0, course: int = 0, sym: str = ">/", msg: int = 7
) -> tuple[str, str]:
    """Mic-E destination and info. msg: the standard message bits, 7 = Off Duty
    (0 would be Emergency)."""
    la = abs(lat)
    mm = round((la % 1) * 6000)
    digits = f"{int(la):02d}{mm // 100:02d}{mm % 100:02d}"
    lo = abs(lon)
    d = int(lo)
    offset = d >= 100 or d < 10
    dest = ""
    for i, ch in enumerate(digits):
        flag = (
            (i < 3 and msg >> (2 - i) & 1)
            or (i == 3 and lat >= 0)
            or (i == 4 and offset)
            or (i == 5 and lon < 0)
        )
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

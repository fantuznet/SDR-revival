"""Official transmitter registers: which site radiates what, from the regulator.

OpenStreetMap knows that a mast stands somewhere. A regulator's register
knows its power and channels. Each register is one file for the whole country,
so a download tells the server nothing about where the box is.

    ch-broadcast   radio and TV transmitters in Switzerland (OFCOM): FM, DAB+
                   and DVB-T channels, power per site
    ch-mobile      mobile base stations in Switzerland (OFCOM): position,
                   power class and generations (2G to 5G)
    at-broadcast   radio and TV transmitters in Austria (RTR): frequency or
                   channel and power of every programme, RDS code

The Swiss ones are GeoJSON in the Swiss grid (LV95) on data.geo.admin.ch, open
use with the source named (opendata.swiss). The Austrian one is a table of
RTR's open data interface, free to reuse with the source named (www.rtr.at).
What is kept is the map's own compact form:

    <folder>/register_<id>.json    {"id", "time", "sites", "emitters": [...]}
"""

from __future__ import annotations

import codecs
import gzip
import http.client
import itertools
import json
import math
import re
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from ..dabcal import CHANNELS as DAB
from . import sources

BASE = "https://data.geo.admin.ch"
OPENDATA = "https://opendata.swiss/en/organization/bundesamt-fur-kommunikation-bakom"
SWISS = (45.7, 5.8, 47.9, 10.6)  # south, west, north, east
AUSTRIA = (46.3, 9.5, 49.1, 17.2)

MAX_BYTES = 160 << 20  # unpacked
MAX_FEATURE = 256 << 10
MAX_EMITTERS = 60_000
CHUNK = 1 << 16
TIMEOUT_S = 60
STALE_DAYS = 180
NAME = 64
INFO = 160

ERP_TO_EIRP_DB = 2.15
DAB_HALF_HZ = 0.768e6
FM_HALF_HZ = 0.15e6
# Half of each power class of the mobile register (ERP): a site seldom runs
# at the top of what it may.
CLASS_WATTS = ((5000, 7500.0), (500, 2500.0), (6, 250.0), (0, 3.0))
# An official site speaks for the masts mapped this close to it.
SAME_SITE_M = {"mobile": 150.0, "broadcast": 500.0}
BROADCAST = ("fm", "dab", "tv")


def lv95(east: float, north: float) -> tuple[float, float] | None:
    """Swiss grid (LV95) to WGS84 degrees: swisstopo's approximate formulas, good to 1 m."""
    if not (2_400_000 <= east <= 2_900_000 and 1_000_000 <= north <= 1_350_000):
        return None
    y, x = (east - 2_600_000) / 1e6, (north - 1_200_000) / 1e6
    lon = 2.6779094 + 4.728982 * y + 0.791484 * y * x + 0.1306 * y * x * x - 0.0436 * y**3
    lat = (
        16.9023892
        + 3.238272 * x
        - 0.270978 * y * y
        - 0.002528 * x * x
        - 0.0447 * y * y * x
        - 0.0140 * x**3
    )
    return lat * 100 / 36, lon * 100 / 36


def _text(value, limit: int) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return "".join(c for c in text if c.isprintable())[:limit]


def _watts(value) -> float | None:
    match = re.fullmatch(r"([0-9]+(?:[.,][0-9]+)?) *([mk]?W)", _text(value, 32))
    if not match:
        return None
    watts = float(match[1].replace(",", ".")) * {"mW": 1e-3, "W": 1.0, "kW": 1e3}[match[2]]
    return watts if 0 < watts <= 1e7 else None


def _eirp(watts: float) -> float:
    return round(10 * math.log10(watts * 1000) + ERP_TO_EIRP_DB, 1)


def _channel(text: str) -> tuple[str, list[float]] | None:
    """A register's channel ("106 MHz", "12A", "34") as (service, [low, high] in Hz)."""
    fm = re.fullmatch(r"([0-9]{2,3}(?:\.[0-9]{1,3})?) *MHz", text)
    if fm and 87 <= float(fm[1]) <= 108:
        hz = round(float(fm[1]) * 1e6)
        return "fm", [hz - FM_HALF_HZ, hz + FM_HALF_HZ]
    if text.upper() in DAB:
        hz = round(DAB[text.upper()] * 1e6)
        return "dab", [hz - DAB_HALF_HZ, hz + DAB_HALF_HZ]
    if re.fullmatch(r"[0-9]{2}", text) and 21 <= int(text) <= 48:
        hz = (306 + 8 * int(text)) * 1e6
        return "tv", [hz - 4e6, hz + 4e6]
    return None


def broadcast(props: dict, lat: float, lon: float) -> list[dict]:
    """One emitter per service of a site, on exactly the channels it uses.

    FM sites keep `stations`, [Hz, name, RDS code or None], for the station finder.
    """
    watts = _watts(props.get("power"))
    if watts is None:
        return []
    services: dict[str, dict] = {}
    channels = _text(props.get("freqchan"), 2000).split(",")
    programmes = _text(props.get("program"), 4000).split(",")
    named = len(programmes) == len(channels)
    for text, programme in itertools.zip_longest(channels, programmes if named else ()):
        found = _channel(text.strip())
        if found:
            service = services.setdefault(found[0], {"bands": [], "info": [], "stations": []})
            service["bands"].append(found[1])
            service["info"].append(("channel " if found[0] == "tv" else "") + text.strip())
            if found[0] == "fm" and named and programme.strip():
                hz = round(sum(found[1]) / 2)
                service["stations"].append([hz, programme.strip()[:NAME], None])
    name = _text(props.get("name"), NAME)
    return [
        {"kind": kind, "lat": lat, "lon": lon, "name": name, "eirp_dbm": _eirp(watts),
         "bands": s["bands"], "info": ", ".join(s["info"])[:INFO],
         **({"stations": s["stations"]} if s["stations"] else {})}
        for kind, s in services.items()
    ]  # fmt: skip


def _number(value) -> float | None:
    """A JSON number, or one written as text with a point or a comma."""
    if type(value) in (int, float):
        return float(value)
    text = _text(value, 32).replace(",", ".")
    return float(text) if re.fullmatch(r"[0-9]+(\.[0-9]+)?", text) else None


def _degrees(value) -> float | None:
    """Decimal degrees, or the licences' own way to write them: 013E12 30."""
    dms = re.fullmatch(r"([0-9]{1,3})[NE] ?([0-9]{1,2}) ([0-9]{1,2})", _text(value, 32))
    if dms:
        degrees, minutes, seconds = map(int, dms.groups())
        return degrees + minutes / 60 + seconds / 3600
    return _number(value)


def austria(row: dict) -> list[dict]:
    """One programme or multiplex of a transmitter, in RTR's table."""
    lat, lon = _degrees(row.get("funkst_nord")), _degrees(row.get("funkst_ost"))
    kilowatts, mhz = _number(row.get("funkst_leistung_kw")), _number(row.get("funkst_frequenz"))
    if lat is None or lon is None or not kilowatts or not 0 < kilowatts <= 1e4:
        return []
    south, west, north, east = AUSTRIA
    if not (south <= lat <= north and west <= lon <= east):
        return []
    label = _text(row.get("funkst_channel"), 8)
    found = _channel(label)
    if not found and mhz:
        label = f"{mhz:g} MHz"
        hz = round(mhz * 1e6)
        found = _channel(label)
        for kind, low, high, half in (("dab", 174, 240, DAB_HALF_HZ), ("tv", 470, 790, 4e6)):
            if low <= mhz <= high:
                found = kind, [hz - half, hz + half]
    if not found:
        return []
    programme, code = _text(row.get("programm_liste"), NAME), _text(row.get("funkst_rds"), 4)
    out = {
        "kind": found[0], "lat": round(lat, 5), "lon": round(lon, 5),
        "name": _text(row.get("funkst_name"), NAME), "eirp_dbm": _eirp(kilowatts * 1000),
        "bands": [found[1]], "info": f"{programme}, {label}".lstrip(", ")[:INFO],
    }  # fmt: skip
    if found[0] == "fm" and programme:
        rds = code.upper() if re.fullmatch(r"[0-9A-Fa-f]{4}", code) else None
        out["stations"] = [[round(sum(found[1]) / 2), programme, rds]]
    return [out]


def _swiss(read: Callable) -> Callable[[dict], list[dict]]:
    """Reader for a GeoJSON feature in the Swiss grid."""

    def feature(item: dict) -> list[dict]:
        place, props = _place(item), item.get("properties")
        return read(props, *place) if place and isinstance(props, dict) else []

    return feature


def mobile(props: dict, lat: float, lon: float) -> list[dict]:
    """A base station. Its bands are not in the register: emitters() adds the usual ones."""
    if not _text(props.get("typ_en"), 64).lower().startswith("outdoor"):
        return []  # indoor and tunnel cells stay inside
    text = _text(props.get("power_en"), 96) or _text(props.get("power_de"), 96)
    bound = re.search(r"([0-9][0-9']*) *W", text)
    if not bound:
        return []
    limit = int(bound[1].replace("'", ""))
    # "up to N W" is the top of its class, "over N W" the bottom of the last one.
    over = re.search(r"over|more|über|ueber|>", text, re.I) is not None
    watts = next(w for low, w in CLASS_WATTS if limit > low or (over and limit >= low))
    info = ", ".join(re.findall(r"[2-6]G", _text(props.get("techno_en"), 96)))
    return [
        {"kind": "mobile", "lat": lat, "lon": lon, "name": "", "eirp_dbm": _eirp(watts),
         "info": info}
    ]  # fmt: skip


REGISTERS = {
    "ch-broadcast": {
        "title": "Swiss radio and TV transmitters",
        "url": f"{BASE}/ch.bakom.radio-fernsehsender/radio-fernsehsender/radio-fernsehsender_2056_en.json",
        "credit": "Radio and TV transmitters: OFCOM, opendata.swiss",
        "link": OPENDATA,
        "box": SWISS,
        "rows": "features",
        "read": _swiss(broadcast),
    },
    "ch-mobile": {
        "title": "Swiss mobile base stations",
        "url": f"{BASE}/ch.bakom.standorte-mobilfunkanlagen/standorte-mobilfunkanlagen/standorte-mobilfunkanlagen_2056.json",
        "credit": "Mobile base stations: OFCOM, opendata.swiss",
        "link": OPENDATA,
        "box": SWISS,
        "rows": "features",
        "read": _swiss(mobile),
    },
    "at-broadcast": {
        "title": "Austrian radio and TV transmitters",
        "url": "https://data.rtr.at/api/v1/tables/MedienFrequenzbuch.json",
        "credit": "Radio and TV transmitters: RTR, www.rtr.at",
        "link": "https://www.rtr.at/rtr/service/opendata/Open_Data.en.html",
        "box": AUSTRIA,
        "rows": "data",
        "read": austria,
    },
}


def features(stream, rows: str = "features") -> Iterator[dict]:
    """The records in the list `rows` of a JSON file (GeoJSON's features) one at
    a time: a whole country as Python objects would not fit a small box's memory."""
    decode = codecs.getincrementaldecoder("utf-8-sig")()
    parse = json.JSONDecoder().raw_decode
    text, total, started = "", 0, False
    while True:
        data = stream.read(CHUNK)
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError(f"the register is larger than {MAX_BYTES >> 20} MiB")
        text += decode.decode(data, not data)
        if not started:
            head = re.search(rf'"{rows}"\s*:\s*\[', text)
            if not head:
                if not data or len(text) > MAX_FEATURE:
                    raise ValueError("this is not the register's file")
                continue
            text, started = text[head.end() :], True
        at = 0
        while True:
            while at < len(text) and text[at] in " \t\r\n,":
                at += 1
            if at == len(text):
                break
            if text[at] == "]":
                return
            try:
                item, at = parse(text, at)
            except ValueError:
                break  # cut by the end of the chunk
            if isinstance(item, dict):
                yield item
        text = text[at:]
        if len(text) > MAX_FEATURE:
            raise ValueError("a record in the register is too large")
        if not data:
            raise ValueError("the download is incomplete")


def _path(folder: Path, ident: str) -> Path:
    if ident not in REGISTERS:
        raise ValueError(f"no register called {ident!r}: {', '.join(REGISTERS)}")
    return folder / f"register_{ident}.json"


def _place(item: dict) -> tuple[float, float] | None:
    shape = item.get("geometry")
    at = shape.get("coordinates") if isinstance(shape, dict) else None
    if not isinstance(at, list) or len(at) < 2:
        return None
    if not all(type(v) in (int, float) for v in at[:2]):
        return None
    place = lv95(at[0], at[1])
    return place and (round(place[0], 5), round(place[1], 5))


def fetch(
    folder: Path, ident: str, opener: Callable | None = None, now: float | None = None
) -> dict:
    """Download one register and keep it; a bad download leaves the old copy."""
    from .store import _write

    path, register = _path(folder, ident), REGISTERS[ident]
    request = urllib.request.Request(
        register["url"], headers={"User-Agent": sources.USER_AGENT, "Accept-Encoding": "gzip"}
    )
    emitters: list[dict] = []
    sites = 0
    try:
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_S) as reply:
            packed = (reply.headers.get("Content-Encoding") or "").lower() == "gzip"
            stream = gzip.GzipFile(fileobj=reply) if packed else reply
            for item in features(stream, register["rows"]):
                got = register["read"](item)
                emitters += got
                sites += bool(got)
                if len(emitters) > MAX_EMITTERS:
                    raise ValueError(f"the register holds more than {MAX_EMITTERS} transmitters")
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"the register's server answered HTTP {exc.code}") from None
    except (EOFError, zlib.error, http.client.HTTPException):
        raise ValueError("the download is incomplete") from None
    if not emitters:
        raise ValueError("no usable transmitters in the register: has its format changed?")
    t = now if now is not None else time.time()
    _write(path, {"id": ident, "time": t, "sites": sites, "emitters": emitters})
    return {"id": ident, "sites": sites, "emitters": len(emitters)}


def forget(folder: Path, ident: str) -> bool:
    path = _path(folder, ident)
    if not path.is_file():
        return False
    path.unlink()
    return True


def _load(folder: Path, ident: str) -> dict | None:
    from .store import _read

    data = _read(_path(folder, ident))
    return data if isinstance(data, dict) and isinstance(data.get("emitters"), list) else None


def status(
    folder: Path, lat: float | None = None, lon: float | None = None, now: float | None = None
) -> list[dict]:
    """Every register, whether it covers this place, and whether it is kept."""
    t = now if now is not None else time.time()
    out = []
    for ident, r in REGISTERS.items():
        south, west, north, east = r["box"]
        data = _load(folder, ident)
        row = {
            "id": ident,
            **{k: r[k] for k in ("title", "credit", "link")},
            "here": None
            if lat is None or lon is None
            else south <= lat <= north and west <= lon <= east,
            "kept": data is not None,
        }
        if data is not None:
            age = (t - float(data.get("time") or 0)) / 86400
            row |= {
                "sites": data.get("sites"),
                "fetched": data.get("time"),
                "age_days": round(age, 1),
                "stale": age > STALE_DAYS,
            }
        out.append(row)
    return out


def emitters(folder: Path) -> list[dict]:
    """Every transmitter of the registers kept, marked with its register."""
    out = []
    for ident in REGISTERS:
        data = _load(folder, ident)
        for e in (data or {}).get("emitters", []):
            out.append({"bands": sources.BANDS[e["kind"]], **e, "source": ident})
    return out


def without_guesses(mapped: list[dict], official: list[dict]) -> list[dict]:
    """mapped (OpenStreetMap, OpenCelliD) less what the registers list better.

    A mast of unknown use next to an official site is that site. A mast mapped
    as FM next to a mobile site is not: that register does not list broadcasting.
    """
    if not official:
        return mapped
    # A grid of cells no smaller than the longest distance, so only neighbours count.
    size = max(SAME_SITE_M.values()) / 111_000
    near: dict[tuple[int, int], list[dict]] = {}
    lat0 = official[0]["lat"]
    kx = max(math.cos(math.radians(lat0)), 0.2)

    def cell(e):
        return math.floor(e["lat"] / size), math.floor(e["lon"] * kx / size)

    for e in official:
        near.setdefault(cell(e), []).append(e)

    def listed(m) -> bool:
        a, b = cell(m)
        for i in (a - 1, a, a + 1):
            for j in (b - 1, b, b + 1):
                for e in near.get((i, j), ()):
                    group = "broadcast" if e["kind"] in BROADCAST else "mobile"
                    same = m["kind"] == "comms" or (
                        m["kind"] in BROADCAST if group == "broadcast" else m["kind"] == "mobile"
                    )
                    north = (m["lat"] - e["lat"]) * 111_000
                    east = (m["lon"] - e["lon"]) * 111_000 * kx
                    if same and math.hypot(north, east) <= SAME_SITE_M[group]:
                        return True
        return False

    return [m for m in mapped if not listed(m)]

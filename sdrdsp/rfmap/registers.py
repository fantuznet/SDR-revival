"""Official transmitter registers: which site radiates what, from the regulator.

OpenStreetMap knows that a mast stands somewhere. A regulator's register
knows its power and channels. Each register is one file for the whole country,
so a download tells the server nothing about where the box is.

    ch-broadcast   radio and TV transmitters in Switzerland (OFCOM): FM, DAB+
                   and DVB-T channels, power per site
    ch-mobile      mobile base stations in Switzerland (OFCOM): position,
                   power class and generations (2G to 5G)

Both are GeoJSON in the Swiss grid (LV95) on data.geo.admin.ch, open use with
the source named (opendata.swiss). What is kept is the map's own compact form:

    <folder>/register_<id>.json    {"id", "time", "sites", "emitters": [...]}
"""

from __future__ import annotations

import codecs
import gzip
import http.client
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
    """One emitter per service of a site, on exactly the channels it uses."""
    watts = _watts(props.get("power"))
    if watts is None:
        return []
    services: dict[str, dict] = {}
    for text in _text(props.get("freqchan"), 2000).split(","):
        found = _channel(text.strip())
        if found:
            service = services.setdefault(found[0], {"bands": [], "info": []})
            service["bands"].append(found[1])
            service["info"].append(("channel " if found[0] == "tv" else "") + text.strip())
    name = _text(props.get("name"), NAME)
    return [
        {"kind": kind, "lat": lat, "lon": lon, "name": name, "eirp_dbm": _eirp(watts),
         "bands": s["bands"], "info": ", ".join(s["info"])[:INFO]}
        for kind, s in services.items()
    ]  # fmt: skip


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
        "read": broadcast,
    },
    "ch-mobile": {
        "title": "Swiss mobile base stations",
        "url": f"{BASE}/ch.bakom.standorte-mobilfunkanlagen/standorte-mobilfunkanlagen/standorte-mobilfunkanlagen_2056.json",
        "credit": "Mobile base stations: OFCOM, opendata.swiss",
        "link": OPENDATA,
        "box": SWISS,
        "read": mobile,
    },
}


def features(stream) -> Iterator[dict]:
    """The features of a GeoJSON file one at a time: a whole country as Python
    objects would not fit a small box's memory."""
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
            head = re.search(r'"features"\s*:\s*\[', text)
            if not head:
                if not data or len(text) > MAX_FEATURE:
                    raise ValueError("this is not the register's GeoJSON")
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
            for item in features(gzip.GzipFile(fileobj=reply) if packed else reply):
                place, props = _place(item), item.get("properties")
                got = register["read"](props, *place) if place and isinstance(props, dict) else []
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

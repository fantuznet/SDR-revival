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
    fr-transmitters  radio, TV and mobile sites in France (ANFR): the bands of
                   every site, no power and no radio or TV channels
    gb-radio       FM, DAB+ and TV transmitters in the United Kingdom (Ofcom):
                   frequency or channel, power, station name and RDS code
    it-broadcast   radio and TV transmitters in Italy (AGCOM): frequency or
                   channel, power, station name
    us-broadcast   radio and TV transmitters in the United States (FCC): the
                   same, and the RDS code that goes with the call sign
    ca-broadcast   radio and TV transmitters in Canada (ISED): the same
    au-broadcast   FM, DAB+ and TV transmitters in Australia (ACMA): frequency
                   or channel, power, call sign

The Swiss ones are GeoJSON in the Swiss grid (LV95) on data.geo.admin.ch, open
use with the source named (opendata.swiss). The Austrian one is a table of
RTR's open data interface, free to reuse with the source named (www.rtr.at).
The French one is a new zip of tables every month on data.gouv.fr (Licence
Ouverte 2.0), so its address is looked up first. The American one is the FCC's
own search with the whole country as the question, a work of the US government
and so in the public domain. The Canadian one is a zip with a table (Open
Government Licence - Canada, open.canada.ca). The Australian one is a zip with
spreadsheets (CC BY, Commonwealth of Australia) whose address changes with every
edition, so it is looked up as well. Its real file could not be read when this
was written, so its columns are found by several names (AUSTRALIAN_COLUMNS).

Two come by hand only (BY_HAND, `rfmap import`). The British one is two CSV files and
a spreadsheet, free to reproduce with Ofcom named, on a site that turns programs
away. The Italian one is what a person exports from AGCOM's public register,
which has no file of the whole country. Italian law counts public data without
a licence as open (Codice dell'amministrazione digitale, art. 52).

Germany and Spain have no register that a program may read: docs/rf-map.md.
What is kept is the map's own compact form:

    <folder>/register_<id>.json    {"id", "time", "sites", "emitters": [...]}
"""

from __future__ import annotations

import codecs
import collections
import contextlib
import csv
import functools
import gzip
import http.client
import io
import itertools
import json
import math
import re
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

from ..dabcal import CHANNELS as DAB
from ..rds import call_code
from . import grids, sources, xlsx

BASE = "https://data.geo.admin.ch"
OPENDATA = "https://opendata.swiss/en/organization/bundesamt-fur-kommunikation-bakom"
ANFR = "https://www.data.gouv.fr/api/1/datasets/551d4ff3c751df55da0cd89f/"
FCC = "https://transition.fcc.gov/fcc-bin/"
# The licensed stations of the whole country as text (list=4), a part of the
# band at a time: the FCC looks them up while the box waits.
FCC_PARTS = tuple(
    f"{query}&list=4&size=9"
    for query in (
        "fmq?vac=3&freq=87.9&fre2=91.9", "fmq?vac=3&freq=92.1&fre2=97.1",
        "fmq?vac=3&freq=97.3&fre2=102.7", "fmq?vac=3&freq=102.9&fre2=107.9",
        "tvq?type=3&chan=2&cha2=20", "tvq?type=3&chan=21&cha2=36",
    )
)  # fmt: skip
# ACMA's own page has the newest edition; the government's data site can lag behind.
ACMA = "https://www.acma.gov.au/list-transmitters-licence-broadcast"
ACMA_DATA = (
    "https://data.gov.au/data/api/3/action/package_show?id=d8c576fa-47b3-470a-9e83-672bf54e8a80"
)
# Rectangles that a country lies in: south, west, north, east.
SWISS = ((45.7, 5.8, 47.9, 10.6),)
AUSTRIA = ((46.3, 9.5, 49.1, 17.2),)
BRITAIN = ((49.8, -6.5, 51.2, 1.8), (51.2, -5.5, 54.0, 1.8), (54.0, -8.2, 60.9, 1.8))
FRANCE = (
    (47.4, -5.2, 51.1, 8.3), (45.8, -5.2, 47.4, 7.2), (42.3, -2.0, 45.8, 7.8),
    (41.3, 8.5, 43.1, 9.7),
)  # fmt: skip
ITALY = (
    (43.7, 6.6, 45.95, 8.6), (45.9, 7.9, 46.47, 8.6), (43.4, 8.5, 46.7, 13.9),
    (46.4, 10.3, 47.2, 12.6), (41.2, 10.0, 43.6, 14.9), (37.9, 12.9, 42.1, 18.6),
    (35.4, 11.9, 38.9, 15.7), (38.8, 8.1, 41.4, 9.9),
)  # fmt: skip
USA = (
    (24.4, -124.9, 49.1, -95.1), (24.4, -95.2, 49.4, -89.0), (24.4, -89.1, 47.6, -82.4),
    (24.4, -82.5, 43.3, -79.0), (24.4, -79.1, 45.1, -71.4), (41.0, -71.5, 47.5, -66.9),
    (51.2, -180.0, 71.5, -140.9), (54.6, -141.0, 60.4, -129.9), (51.2, 172.0, 53.1, 180.0),
    (18.8, -160.4, 22.4, -154.7), (17.6, -67.4, 18.6, -64.5), (13.2, 144.6, 20.6, 146.1),
    (-14.6, -171.1, -11.0, -168.1),
)  # fmt: skip
CANADA = (
    (48.2, -141.1, 70.1, -95.1), (47.9, -95.2, 70.1, -79.0), (41.6, -83.2, 48.0, -74.3),
    (44.9, -79.5, 62.7, -57.0), (43.3, -66.5, 47.2, -59.6), (46.5, -59.7, 60.5, -52.5),
    (60.0, -141.1, 83.2, -61.0),
)  # fmt: skip
# With Torres Strait and the islands far out, without Papua New Guinea.
AUSTRALIA = (
    (-43.9, 112.7, -10.6, 145.5), (-43.9, 145.4, -14.0, 153.8), (-10.7, 141.9, -9.2, 144.3),
    (-31.7, 158.9, -31.4, 159.3), (-29.2, 167.8, -28.9, 168.1), (-10.7, 105.5, -10.3, 105.8),
    (-12.3, 96.7, -11.7, 97.0),
)  # fmt: skip

MAX_BYTES = 160 << 20  # of a download; JSON and CSV unpacked
MAX_TABLE = 800 << 20  # of one table in the French zip, read line by line
MAX_INDEX = 4 << 20
MAX_FEATURE = 256 << 10  # one record or line
MAX_EMITTERS = 120_000
MAX_CHANNELS = 5_000  # different ones in the French register
MAX_HEAD = 40  # rows above the table in a spreadsheet
MAX_BOOK = 64 << 20  # of one spreadsheet in the Australian zip
MAX_BOOKS = 8
CHUNK = 1 << 16
TIMEOUT_S = 60
STALE_DAYS = 180
NAME = 64
INFO = 160
NAMES = 400  # characters of a list of names in an error

ERP_TO_EIRP_DB = 2.15
DAB_HALF_HZ = 0.768e6
FM_HALF_HZ = 0.15e6
# Half of each power class of the mobile register (ERP): a site seldom runs
# at the top of what it may.
CLASS_WATTS = ((5000, 7500.0), (500, 2500.0), (6, 250.0), (0, 3.0))
# An official site speaks for the masts mapped this close to it.
SAME_SITE_M = {"mobile": 150.0, "broadcast": 500.0}
BROADCAST = ("fm", "dab", "tv")
# TV in the Americas: 6 MHz each, from the lower edge of the first channel of a row.
AMERICAN_TV = ((2, 4, 54), (5, 6, 76), (7, 13, 174), (14, 36, 470))
# TV in Australia: 7 MHz each. 9A is a DAB+ block today, and channel 10 follows it.
AUSTRALIAN_TV = {
    "6": 174, "7": 181, "8": 188, "9": 195, "9A": 202, "10": 209, "11": 216, "12": 223,
    **{str(n): 526 + 7 * (n - 28) for n in range(28, 52)},
}  # fmt: skip
# What base stations send on in Europe. The French register also lists what they hear.
MOBILE_MHZ = {
    700: (758, 788), 800: (791, 821), 900: (925, 960), 1500: (1452, 1492), 1800: (1805, 1880),
    2100: (2110, 2170), 2600: (2570, 2690), 3500: (3400, 3800),
}  # fmt: skip
# How the French register writes broadcasting: always the band, never the channel.
FRENCH_BROADCAST = {"fm": (87, 108), "dab": (174, 240), "tv": (470, 790)}
# The French register has no power. A mast this high is taken as one of the big
# sites (sources.EIRP_DBM), a lower one as a local transmitter.
HIGH_MAST_M, LOW_MAST_DB = 50.0, -10.0


class OtherFormat(ValueError):
    """The file has other tables than its reader knows. `holds` names them, for who
    has to correct the reader."""

    def __init__(self, text: str, holds: list[str]):
        self.holds = ", ".join(t for name in holds if (t := _text(name, 32)))[:NAMES]
        super().__init__(f"{text} {self.holds or 'nothing'}")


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
    """Decimal degrees, or the licences' own way to write them: 013E12 30 or 45N2735."""
    dms = re.fullmatch(
        r"([0-9]{1,3})[NE] ?(?:([0-9]{1,2}) ([0-9]{1,2})|([0-9]{2})([0-9]{2}))", _text(value, 32)
    )
    if dms:
        degrees, minutes, seconds = (int(n) for n in dms.groups() if n is not None)
        return degrees + minutes / 60 + seconds / 3600
    return _number(value)


def _named(label: str, mhz: float | None) -> tuple[str, tuple[str, list[float]] | None]:
    """What to call a channel, and _channel() of it. Without a known one its frequency counts."""
    found = _channel(label)
    if not found and mhz:
        label = f"{mhz:g} MHz"
        hz = round(mhz * 1e6)
        found = _channel(label)
        for kind, low, high, half in (("dab", 174, 240, DAB_HALF_HZ), ("tv", 470, 790, 4e6)):
            if low <= mhz <= high:
                found = kind, [hz - half, hz + half]
    return label, found


def _inside(boxes: tuple, lat: float, lon: float) -> bool:
    return any(s <= lat <= n and w <= lon <= e for s, w, n, e in boxes)


def austria(row: dict) -> list[dict]:
    """One programme or multiplex of a transmitter, in RTR's table."""
    lat, lon = _degrees(row.get("funkst_nord")), _degrees(row.get("funkst_ost"))
    kilowatts, mhz = _number(row.get("funkst_leistung_kw")), _number(row.get("funkst_frequenz"))
    if lat is None or lon is None or not kilowatts or not 0 < kilowatts <= 1e4:
        return []
    if not _inside(AUSTRIA, lat, lon):
        return []
    label, found = _named(_text(row.get("funkst_channel"), 8), mhz)
    if not found:
        return []
    programme = _text(row.get("programm_liste"), INFO).split("|")[0].strip()[:NAME]
    code = _text(row.get("funkst_rds"), 4)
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


def _lines(stream) -> Iterator[str]:
    """The lines of a text file of a sane size."""
    total = 0
    buffered = io.BufferedReader(stream, CHUNK)
    while line := buffered.readline(MAX_FEATURE):
        total += len(line)
        if len(line) == MAX_FEATURE:
            raise ValueError("a record in the register is too large")
        if total > MAX_TABLE:
            raise ValueError(f"the register is larger than {MAX_TABLE >> 20} MiB")
        try:
            yield line.decode()
        except UnicodeDecodeError:
            yield line.decode("cp1252", "replace")


def _plain(name: str) -> str:
    """A column's name without case, spaces and signs."""
    return re.sub("[^a-z0-9]", "", name.lower())


def _table(stream, separator: str, *names: str) -> Iterator[list[str]]:
    """The named columns of a CSV file, line by line. Names count without case and signs.

    A column that goes by one of several names is given as "one|other".
    """
    yield from _picked(csv.reader(_lines(stream), delimiter=separator), *names)


def _picked(rows: Iterator[list[str]], *names: str) -> Iterator[list[str]]:
    """The named columns of rows that begin with the names. "tiimain*?" is a column whose
    name begins so, and "" where the file has none."""
    head = [_plain(name) for name in next(rows, [])]

    def find(name: str) -> int | None:
        if name.endswith("*?"):
            return next((i for i, h in enumerate(head) if h.startswith(name[:-2])), None)
        return next((head.index(n) for n in name.split("|") if n in head), -1)

    at = [find(name) for name in names]
    if -1 in at:
        raise ValueError("this is not the register's file")
    for row in rows:
        if len(row) > max(i for i in at if i is not None):
            yield ["" if i is None else row[i] for i in at]


def _json(rows: str, read: Callable[[dict], list[dict]]) -> Callable:
    """Reader of a register that is one JSON file with a list of records."""

    def sites(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
        with get(url) as stream:
            for item in features(stream, rows):
                yield read(item)

    return sites


def _british(kind: str, row: list[str]) -> list[dict]:
    """One station (FM) or multiplex (DAB+) at one site, in Ofcom's tables."""
    label, site, mhz, lat, lon, code, *powers = row
    tii = None
    if kind == "dab":
        *powers, main, sub = powers
        tii = tii_code(main, sub, 16)
    lat, lon = _signed(lat), _signed(lon)
    # Kilowatts written as 0.025,000. A station may send in both polarisations.
    watts = 1000 * sum(_number(p.replace(",", "")) or 0 for p in powers)
    mhz = _number(mhz)
    if lat is None or lon is None or not mhz or not 0 < watts <= 1e7:
        return []
    found = _channel(f"{mhz:g} MHz" if kind == "fm" else code)
    if not found or found[0] != kind or not _inside(BRITAIN, lat, lon):
        return []
    label = _text(label, NAME)
    out = {
        "kind": kind, "lat": round(lat, 5), "lon": round(lon, 5), "name": _text(site, NAME),
        "eirp_dbm": _eirp(watts), "bands": [found[1]],
        "info": ", ".join(t for t in (label, f"{mhz:g} MHz" if kind == "fm" else code) if t),
    }  # fmt: skip
    if kind == "fm" and label:
        rds = code.upper() if re.fullmatch(r"[0-9A-Fa-f]{4}", code) else None
        out["stations"] = [[round(mhz * 1e6), label, rds]]
    if tii:
        out["tii"] = tii
    return [out]


def tii_code(main: str, sub: str, base: int = 10) -> str | None:
    """The code of a DAB+ transmitter, "12-3" (ETSI EN 300 401: main 0 to 69, sub 1 to 23)."""
    try:
        a, b = int(main.strip(), base), int(sub.strip(), base)
    except ValueError:
        return None
    return f"{a}-{b}" if 0 <= a <= 69 and 1 <= b <= 23 else None


BRITISH_TABLES = {
    "fm": ("station", "site", "frequency", "lat", "long", "rdspi", "inuseerphp", "inuseerpvp"),
    "dab": (
        "ensemble",
        "site",
        "freq",
        "lat",
        "long",
        "block",
        "inuseerptotal",
        "tiimain*?",
        "tiisub*?",
    ),  # hexadecimal, as in the ensemble
}


def _british_tv(sheets: Iterator[list[list[str]]]) -> list[dict]:
    """TV sites in Ofcom's spreadsheet of the digital TV network.

    A site has a channel and an ERP (kW) per multiplex, side by side, under names
    that can take two rows. So a channel's column goes with the next ERP column.
    """
    sites: dict[tuple[float, float], tuple[str, dict[int, float]]] = {}
    for rows in sheets:
        head = next(
            (i for i, row in enumerate(rows[:MAX_HEAD]) if "gbngrx" in map(_plain, row)), None
        )
        if head is None:
            continue  # notes
        names = [_plain(name) for name in rows[head]]
        around = rows[max(0, head - 1) : head + 2]
        wide = ["".join(map(_plain, c)) for c in itertools.zip_longest(*around, fillvalue="")]
        channels = [i for i, name in enumerate(wide) if "channel" in name]
        powers = [i for i, name in enumerate(wide) if "erp" in name]
        pairs = []
        for i, following in itertools.pairwise((*channels, len(wide))):
            pairs += [(i, j) for j in powers if i < j < following][:1]
        for row in rows[head + 1 :]:
            site = dict(zip(names, row, strict=False))
            place = _british_place(site)
            if not place:
                continue
            _, used = sites.setdefault(place, (_text(site.get("sitename"), NAME), {}))
            for i, j in pairs:
                number = re.match(r"[0-9]{2}(?![0-9.])", row[i].strip()) if j < len(row) else None
                watts = 1000 * (_number(row[j]) or 0) if number else 0
                if 0 < watts <= 1e7 and _channel(number[0]):
                    used[int(number[0])] = watts
    return [
        {"kind": "tv", "lat": lat, "lon": lon, "name": name, "eirp_dbm": _eirp(max(used.values())),
         "bands": [_channel(str(n))[1] for n in sorted(used)],
         "info": ", ".join(f"channel {n}" for n in sorted(used))[:INFO]}
        for (lat, lon), (name, used) in sites.items() if used
    ]  # fmt: skip


def _british_place(site: dict) -> tuple[float, float] | None:
    """Northern Ireland has a grid of its own."""
    for grid, x, y in (
        (grids.BRITISH, "gbngrx", "gbngry"),
        (grids.IRISH, "irishgrx", "irishgry"),
    ):
        east, north = _number(site.get(x)), _number(site.get(y))
        if east and north and east < 1e6 and north < 1.3e6:
            lat, lon = grids.degrees(grid, east, north)
            if _inside(BRITAIN, lat, lon):
                return round(lat, 5), round(lon, 5)
    return None


def _ofcom(data: bytes) -> list[dict]:
    """TxParamsVHF.csv, TxParamsDAB.csv or the spreadsheet of the TV transmitters."""
    if data[:4] == b"PK\x03\x04":
        return _british_tv(xlsx.sheets(data))
    for kind, columns in BRITISH_TABLES.items():
        with contextlib.suppress(ValueError):  # not this one
            rows = list(_table(io.BytesIO(data), ",", *columns))
            return [e for row in rows for e in _british(kind, row)]
    raise ValueError(
        "this is neither TxParamsVHF.csv nor TxParamsDAB.csv nor the TV spreadsheet from Ofcom"
    )


# As in the city of Milan's extract of the register (CC BY 4.0, dati.comune.milano.it).
ITALIAN_COLUMNS = (
    "tipo", "ubicazione", "canale", "bouquet", "erpmaxh", "erpmaxv",
    "freqcentraleportante|frequenza", "laty4326|lat|latitudine", "longx4326|long|longitudine",
)  # fmt: skip
# As AGCOM describes its public list, whose export holds the same: one column for both
# coordinates (45N2735 009E1122) and one for the power (guida_0.pdf, agcom.it, 2024).
ITALIAN_EXPORT = (
    "tipo", "ubicazione", "canale", "bouquet", "operatore", "erpmax", "frequenza", "latlong",
)  # fmt: skip
ITALIAN_KINDS = {"FM": "fm", "RD": "dab", "TD": "tv"}


def _italian(row: list[str]) -> list[dict]:
    """One programme (FM) or multiplex (DAB+, TV) at one site. Its power is in dBW."""
    kind, site, channel, programme, across, upright, mhz, lat, lon = row
    lat, lon = _degrees(lat), _degrees(lon)
    powers = [p for p in map(_signed, (across, upright)) if p is not None and p <= 70]
    if lat is None or lon is None or not powers or not _inside(ITALY, lat, lon):
        return []
    label, found = _named(_text(channel, 8).upper(), _number(mhz))
    if not found or found[0] != ITALIAN_KINDS.get(kind.strip()[:2].upper()):
        return []
    programme = _text(programme, NAME)
    label = f"channel {label}" if label.isdecimal() else label
    out = {
        "kind": found[0], "lat": round(lat, 5), "lon": round(lon, 5), "name": _text(site, NAME),
        "eirp_dbm": _eirp(sum(10 ** (p / 10) for p in powers)), "bands": [found[1]],
        "info": f"{programme}, {label}".lstrip(", "),
    }  # fmt: skip
    if found[0] == "fm" and programme:
        out["stations"] = [[round(sum(found[1]) / 2), programme, None]]
    return [out]


def _italian_export(row: list[str]) -> list[str]:
    """The same in the order of ITALIAN_COLUMNS."""
    kind, site, channel, programme, operator, power, mhz, place = row
    angle = r"[0-9]{1,3}[NE] ?[0-9]{1,2} ?[0-9]{1,2}|[0-9]{1,2}[.,][0-9]+"
    lat, lon, *_ = *re.findall(angle, place), "", ""
    # One value, or one for each polarisation.
    powers = re.findall(r"-?[0-9]+(?:[.,][0-9]+)?", power)
    across, upright, *_ = *powers, "", ""
    return [kind, site, channel, programme.strip() or operator, across, upright, mhz, lat, lon]


def _agcom(data: bytes) -> list[dict]:
    if data[:4] == b"PK\x03\x04":
        tables = list(xlsx.sheets(data))
    else:
        head = data[: data.find(b"\n")]
        separator = max(";,\t", key=lambda sign: head.count(sign.encode()))
        tables = [list(csv.reader(_lines(io.BytesIO(data)), delimiter=separator))]
    for table in tables:
        with contextlib.suppress(ValueError):  # not the one with these columns
            return [e for r in _picked(iter(table), *ITALIAN_COLUMNS) for e in _italian(r)]
        with contextlib.suppress(ValueError):
            rows = map(_italian_export, _picked(iter(table), *ITALIAN_EXPORT))
            return [e for r in rows for e in _italian(r)]
    raise ValueError(
        "this is not a table from AGCOM's register: save its export (.xls) as CSV or .xlsx, with "
        "the first row that names the columns (TIPO, UBICAZIONE, CANALE, BOUQUET, ERP MAX, ...)"
    )


def _american_channel(number: int) -> list[float] | None:
    for first, last, mhz in AMERICAN_TV:
        if first <= number <= last:
            low = (mhz + 6 * (number - first)) * 1e6
            return [low, low + 6e6]
    return None


def _american(line: str) -> list[dict]:
    """One licensed station in the FCC's text list: call, MHz, service, channel, ... LIC,
    city, state, country, file, ERP ..., N, 40, 42, 46.0, W, 74, 0, 47.0, licensee, ...

    The columns in between differ for radio and TV, so they are found by what they hold.
    """
    cells = [_text(c, NAME) for c in line.split("|")]
    cells = cells[1:] if not cells[0] else cells  # each line starts with the separator
    at = next(
        (i for i in range(6, len(cells) - 7)
         if cells[i] in ("N", "S") and cells[i + 4] in ("E", "W")), None,
    )  # fmt: skip
    if at is None or "LIC" not in cells[4:at] or "US" not in cells[6:at]:
        return []
    call, mhz, service, channel = cells[:4]
    angles = [_loose(cells[at + i]) for i in (1, 2, 3, 5, 6, 7)]
    powers = [_loose(c[:-2]) or 0 for c in cells[6:at] if c.endswith("kW")]
    if None in angles or not 0 < sum(powers) <= 1e4 or service == "FS":  # FS: a standby
        return []
    lat, lon = (round(d + m / 60 + s / 3600, 5) for d, m, s in (angles[:3], angles[3:]))
    lat, lon = -lat if cells[at] == "S" else lat, -lon if cells[at + 4] == "W" else lon
    if not _inside(USA, lat, lon):
        return []
    town = cells.index("US", 6)
    out = {
        "kind": "fm", "lat": lat, "lon": lon, "name": f"{cells[town - 2].title()}, {cells[town - 1]}",
        "eirp_dbm": _eirp(1000 * sum(powers)),
    }  # fmt: skip
    found = _channel(f"{_loose(mhz.removesuffix('MHz')) or 0:g} MHz")
    if found:
        # The RDS code follows from the call sign. A relay sends the code of its main station.
        station = [round(sum(found[1]) / 2), call, call_code(call) if service == "FM" else None]
        return [out | {"bands": [found[1]], "info": f"{call}, {sum(found[1]) / 2e6:g} MHz",
                       "stations": [station]}]  # fmt: skip
    band = _american_channel(int(channel)) if re.fullmatch("[0-9]{1,2}", channel) else None
    return (
        [out | {"kind": "tv", "bands": [band], "info": f"{call}, channel {channel}"}]
        if band
        else []
    )


def _loose(text: str) -> float | None:
    """A number as the FCC writes it: 6. or 0.25 or 40."""
    return _number(text.strip().rstrip("."))


def america(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
    seen: set[int] = set()
    for part in FCC_PARTS:
        count = 0
        with get(url + part) as stream:
            for line in _lines(_Limited(stream, MAX_BYTES)):
                if hash(line) not in seen and (found := _american(line)):
                    seen.add(hash(line))
                    count += 1
                    yield found
        if not count:  # every part of the band is in use somewhere: do not keep the rest
            raise ValueError("the FCC lists no station for a part of the band: has it changed?")


def _fcc(data: bytes) -> list[dict]:
    """The same list, saved with a browser."""
    return [e for line in _lines(io.BytesIO(data)) for e in _american(line)]


# Columns of the Canadian table, which has no line with names, counted from 1 as in
# ISED's description (tafl_description_ltaf.pdf).
CANADIAN_COLUMNS = {
    "way": 1, "mhz": 2, "erp_dbw": 15, "site": 32, "call": 34, "lat": 41, "lon": 42,
    "state": 57, "across": 59, "upright": 60,
}  # fmt: skip
# Allotments, plans, applications, refusals and standby transmitters (ISED's Broadcast
# Database Extract Manual). Anything else may be on the air.
CANADIAN_SILENT = {"AL", "AX", "CP", "IC", "PC", "RE", "TD", "TP", "UC", "UN", "UX"}


def _canadian(row: list[str]) -> list[dict]:
    if len(row) < max(CANADIAN_COLUMNS.values()):
        return []
    r = {k: row[n - 1].strip() for k, n in CANADIAN_COLUMNS.items()}
    mhz, lat, lon = _number(r["mhz"]), _number(r["lat"]), _signed(r["lon"])
    if not mhz or lat is None or lon is None or r["way"].upper() == "RX":
        return []
    lon = -abs(lon)
    watts = (_number(r["across"]) or 0) + (_number(r["upright"]) or 0)
    if not watts and (dbw := _signed(r["erp_dbw"])):  # 0 stands for unknown
        watts = 10 ** (min(dbw, 100) / 10)
    if not 0 < watts <= 1e7 or r["state"].upper() in CANADIAN_SILENT:
        return []
    if not _inside(CANADA, lat, lon):
        return []
    call = _text(r["call"], NAME)
    out = {
        "kind": "fm", "lat": round(lat, 5), "lon": round(lon, 5), "name": _text(r["site"], NAME),
        "eirp_dbm": _eirp(watts),
    }  # fmt: skip
    if mhz >= 87.8 and (found := _channel(f"{mhz:g} MHz")):
        # As in the USA, a relay sends the code of its main station.
        named = {"stations": [[round(mhz * 1e6), call, call_code(call)]]} if call else {}
        info = f"{call}, {mhz:g} MHz".lstrip(", ")
        return [out | {"bands": [found[1]], "info": info} | named]
    for number in range(2, 37):
        low, high = _american_channel(number)
        if low <= mhz * 1e6 < high:
            info = f"{call}, channel {number}".lstrip(", ")
            return [out | {"kind": "tv", "bands": [[low, high]], "info": info}]
    return []


def canada(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
    with _archive(get, url, folder) as archive:
        inside = next((i for i in archive.infolist() if i.filename.lower().endswith(".csv")), None)
        if inside is None:
            raise ValueError("this is not the register's file")
        with archive.open(inside) as stream:
            for row in csv.reader(_lines(stream)):
                yield _canadian(row)


# Names a column can have, without case, spaces and signs; more words can follow. Those
# of ACMA's stations book come first. The files themselves could not be read.
AUSTRALIAN_COLUMNS = {
    "call": ("callsign",),
    "place": ("sitename", "transmittersite", "sitedescription", "areaserved"),
    "area": ("areaserved",),
    "mhz": ("frequency",),
    "channel": ("chnl", "channel", "tvchannel"),
    "watts": ("maximumerp", "maxerp", "erp", "power", "maximumpower"),
    "lat": ("latitude",),
    "lon": ("longitude",),
}


def _australian_head(row: list[str]) -> dict[str, int]:
    names = [_plain(name) for name in row]
    out = {}
    for key, wanted in AUSTRALIAN_COLUMNS.items():
        for name in wanted:
            exact = [i for i, n in enumerate(names) if n == name]
            begun = [i for i, n in enumerate(names) if n.startswith(name) and not n.endswith("id")]
            if at := exact or begun:
                out[key] = at[0]
                break
    return out


def _southern(text: str) -> float | None:
    """Degrees as decimals, or as -33 49 12. South is negative."""
    parts = re.fullmatch(r"(-?)([0-9]{1,3}) ([0-9]{1,2}) ([0-9]{1,2}(?:\.[0-9]+)?)", text.strip())
    if not parts:
        return _signed(text)
    value = int(parts[2]) + int(parts[3]) / 60 + float(parts[4]) / 3600
    return -value if parts[1] else value


def _australian_channel(channel: str, mhz: float | None) -> tuple[str, str, list[float]] | None:
    """(service, label, [low, high] in Hz). AM is in kHz there, so 612 can be a radio
    station: only a row with a channel is TV."""
    channel = channel.strip().upper().removesuffix(".0")
    if mhz and 87 <= mhz <= 108:
        return "fm", f"{mhz:g} MHz", _channel(f"{mhz:g} MHz")[1]
    # 9A is a DAB+ block and a TV channel: the frequency decides.
    if mhz and (block := next((b for b, at in DAB.items() if abs(mhz - at) < 0.02), None)):
        return "dab", block, _channel(block)[1]
    low = AUSTRALIAN_TV.get(channel)
    if low is None or (mhz and not low <= mhz <= low + 7):
        return None
    return "tv", f"channel {channel}", [low * 1e6, (low + 7) * 1e6]


def _australian(row: dict[str, str], kilo: bool) -> list[dict]:
    """One transmitter in ACMA's tables."""
    lat, lon = _southern(row["lat"]), _southern(row["lon"])
    power = re.fullmatch(r"([0-9.,]+) *(k?)W?", row["watts"].strip(), re.I)
    watts = _number(power[1].replace(",", "")) if power else None
    if lat is None or lon is None or not watts or not _inside(AUSTRALIA, lat, lon):
        return []
    watts *= 1000 if kilo or power[2] else 1
    found = _australian_channel(row.get("channel", ""), _number(row.get("mhz", "")))
    if not found or watts > 1e7:
        return []
    kind, label, band = found
    call = _text(row["call"], NAME)
    info = ", ".join(t for t in (call, label, _text(row.get("area", ""), NAME)) if t)
    out = {
        "kind": kind, "lat": round(lat, 5), "lon": round(lon, 5),
        "name": _text(row.get("place", ""), NAME), "eirp_dbm": _eirp(watts), "bands": [band],
        "info": info[:INFO],
    }  # fmt: skip
    if kind == "fm" and call:
        out["stations"] = [[round(sum(band) / 2), call, None]]
    return [out]


def _australian_table(rows: list[list[str]]) -> tuple[dict[str, int], int] | None:
    """Which column holds what, and in which row the table begins."""
    for i, row in enumerate(rows[:MAX_HEAD]):
        at = _australian_head(row)
        if {"call", "watts", "lat", "lon"} <= set(at) and {"mhz", "channel"} & set(at):
            return at, i + 1
    return None


def _australian_book(data: bytes) -> list[dict]:
    """The transmitters in one spreadsheet, whatever else its sheets hold."""
    out: list[dict] = []
    known, widest = False, []
    for rows in xlsx.sheets(data):
        if (table := _australian_table(rows)) is None:
            widest = max([widest, *rows[:MAX_HEAD]], key=len)
            continue
        known, (at, first) = True, table
        kilo = _plain(rows[first - 1][at["watts"]]).endswith("kw")
        for cells in rows[first:]:
            row = {k: cells[n] if n < len(cells) else "" for k, n in at.items()}
            out += _australian(row, kilo)
    if not known:
        raise OtherFormat(
            "this spreadsheet has no table with a call sign, a frequency, an ERP, a latitude "
            "and a longitude. Its columns:", widest,
        )  # fmt: skip
    return out


def _australian_books(archive: zipfile.ZipFile) -> Iterator[list[dict]]:
    """The spreadsheets in ACMA's zip, one after the other."""
    names = [i for i in archive.infolist() if not i.is_dir()]
    books = [i for i in names if i.filename.lower().endswith(".xlsx")]
    if not books:
        raise OtherFormat(
            "no .xlsx file in the register's zip: save its tables as .xlsx, then `rfmap import "
            "acma FILE`. It holds", [i.filename for i in names],
        )  # fmt: skip
    if len(books) > MAX_BOOKS or any(b.file_size > MAX_BOOK for b in books):
        raise ValueError(f"more than {MAX_BOOKS} spreadsheets, or one over {MAX_BOOK >> 20} MiB")
    for book in books:
        yield _australian_book(archive.read(book))


def _newest_australian(text: str) -> str | None:
    """The address of the last edition, from a page or a list that links to it."""
    found = re.findall(
        r"/sites/default/files/([0-9]{4}-[0-9]{2})/(broadcast[a-z0-9_%.-]{0,40}excel[a-z0-9_%.-]{0,40}\.zip)",
        text, re.I,
    )  # fmt: skip
    if not found:
        return None
    return "https://www.acma.gov.au/sites/default/files/{}/{}".format(*max(found))


def australia(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
    refused = None
    for index in (url, ACMA_DATA):
        try:
            with get(index) as stream:
                newest = _newest_australian(stream.read(MAX_INDEX).decode("utf-8", "replace"))
        except OSError as exc:  # its own site turns some programs away
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
            refused = refused or exc
            continue
        if newest:
            with _archive(get, newest, folder) as archive:
                yield from _australian_books(archive)
            return
    if refused:
        raise refused
    raise ValueError("no current file in the register's list: has its name changed?")


def _acma(data: bytes) -> list[dict]:
    """The zip, or one of the spreadsheets in it."""
    if data[:4] == b"\xd0\xcf\x11\xe0":
        raise ValueError("this is an old Excel file (.xls): save it as .xlsx first")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if "xl/workbook.xml" not in archive.namelist():
                return [e for found in _australian_books(archive) for e in found]
    except zipfile.BadZipFile:
        raise ValueError("this is not ACMA's zip or one of its spreadsheets") from None
    return _australian_book(data)


def _signed(text: str) -> float | None:
    text = text.strip()
    value = _number(text.removeprefix("-"))
    return -value if value is not None and text.startswith("-") else value


@functools.lru_cache(1 << 12)
def _french_band(low: str, high: str, unit: str) -> tuple[str, float, float] | None:
    """(service, Hz, Hz) of what a site sends, None for links, company radio and reception.

    Radio and TV are listed with the whole band they may use, base stations
    with the operator's own part of it.
    """
    scale = {"K": 1e-3, "M": 1.0, "G": 1e3}.get(unit.strip().upper()[:1])
    lo, hi = _number(low), _number(high)
    if scale is None or lo is None or hi is None or lo > hi:
        return None
    lo, hi = lo * scale, hi * scale
    for kind, (low_mhz, high_mhz) in FRENCH_BROADCAST.items():
        if (
            low_mhz <= lo
            and hi <= high_mhz
            and lo < sources.BANDS[kind][0][1] / 1e6
            and hi - lo > 1
        ):
            return kind, *sources.BANDS[kind][0]
    for low_mhz, high_mhz in MOBILE_MHZ.values():
        if low_mhz <= lo and hi <= high_mhz:
            return "mobile", round(lo * 1e6), round(hi * 1e6)
    return None


def _band_names(bands: list[list[float]]) -> str:
    """What a base station's bands are called: 800, 900 MHz."""
    middles = [(lo + hi) / 2e6 for lo, hi in bands]
    names = [n for n, (lo, hi) in MOBILE_MHZ.items() if any(lo <= m <= hi for m in middles)]
    return ", ".join(map(str, names)) + " MHz"


def _joined(bands: list[tuple[float, float]]) -> list[list[float]]:
    """The same bands, those that touch as one."""
    out: list[list[float]] = []
    for lo, hi in sorted(bands):
        if out and lo <= out[-1][1]:
            out[-1][1] = max(out[-1][1], hi)
        else:
            out.append([lo, hi])
    return out


def _newest_french(stream) -> str:
    """The address of the last month's tables, from the data set's own list of files."""
    try:
        files = json.loads(stream.read(MAX_INDEX))["resources"]
        urls = [f["url"] for f in files if isinstance(f.get("url"), str)]
    except (ValueError, KeyError, TypeError, AttributeError):
        raise ValueError("this is not the register's list of files") from None
    site = r"https://static\.data\.gouv\.fr/resources/[A-Za-z0-9_./-]+/"
    dated = [
        (m[1], u) for u in urls if (m := re.fullmatch(site + r"(\d{8})-export-etalab-data\.zip", u))
    ]
    if not dated:
        raise ValueError("no current file in the register's list: has its name changed?")
    return max(dated)[1]


@contextlib.contextmanager
def _archive(get: Callable, url: str, folder: Path) -> Iterator[zipfile.ZipFile]:
    """A zip, downloaded to a file that is gone afterwards."""
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=folder) as copy:
        with get(url) as stream:
            shutil.copyfileobj(_Limited(stream, MAX_BYTES), copy, CHUNK)
        try:
            archive = zipfile.ZipFile(copy)
        except zipfile.BadZipFile:
            raise ValueError("this is not the register's file") from None
        with archive:
            yield archive


def france(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
    """Sites from two tables: which bands an installation uses, and where it stands.

    Millions of lines, so an installation is one number here, a bit per band.
    """
    with get(url) as stream:
        newest = _newest_french(stream)
    with _archive(get, newest, folder) as archive:
        bits: dict[tuple, int] = {}
        sends: dict[str, int] = {}
        lines: dict[tuple[str, str], int] = {}  # transmitters of a broadcast station
        columns = "stanmanfr", "bannbfdeb", "bannbffin", "banfgunite"
        for station, *band in _french_table(archive, "SUP_BANDE.txt", *columns):
            if (known := _french_band(*band)) is None:
                continue
            bit = bits.setdefault(known, len(bits))
            if bit > MAX_CHANNELS:
                raise ValueError(f"the register holds more than {MAX_CHANNELS} channels")
            sends[station] = sends.get(station, 0) | 1 << bit
            if known[0] != "mobile":
                at = station, known[0]
                lines[at] = lines.get(at, 0) + 1
        yield from _french_sites(archive, list(bits), sends, lines)


def _french_table(archive: zipfile.ZipFile, name: str, *columns: str) -> Iterator[list[str]]:
    inside = next((i for i in archive.infolist() if i.filename.split("/")[-1] == name), None)
    if inside is None:
        raise ValueError("this is not the register's file")
    with archive.open(inside) as stream:
        yield from _table(stream, ";", *columns)


def _french_sites(
    archive: zipfile.ZipFile, channels: list[tuple], sends: dict[str, int], lines: dict
) -> Iterator[list[dict]]:
    """One emitter per service of a place: the operators on one mast are one."""
    masts: dict[tuple[float, float], list] = {}
    dms = [f"cor{c}{axis}" for axis in ("lat", "lon") for c in ("nbdg", "nbmn", "nbsc")]
    columns = "stanmanfr", *dms, "corcdnslat", "corcdewlon", "supnmhaut", "adrlblieu"
    for station, *angles, ns, ew, high, name in _french_table(archive, "SUP_SUPPORT.txt", *columns):
        numbers = [_number(a) for a in angles]
        if station not in sends or None in numbers:
            continue
        lat, lon = (round(d + m / 60 + s / 3600, 5) for d, m, s in (numbers[:3], numbers[3:]))
        lat, lon = -lat if ns.strip() == "S" else lat, lon if ew.strip() == "E" else -lon
        if not _inside(FRANCE, lat, lon):
            continue
        mast = masts.setdefault((lat, lon), [0, collections.Counter(), 0.0, _text(name, NAME)])
        mask = sends.pop(station)  # an installation on two masts of a site counts once
        mast[0] |= mask
        for kind in {channels[i][0] for i in _set_bits(mask)}:
            mast[1][kind] += lines.get((station, kind), 1)
        mast[2] = max(mast[2], _number(high) or 0.0)
    for (lat, lon), (mask, count, high, name) in masts.items():
        services: dict[str, list] = {}
        for i in _set_bits(mask):
            kind, lo, hi = channels[i]
            services.setdefault(kind, []).append((lo, hi))
        site = []
        for kind, found in services.items():
            bands = _joined(found)
            power = sources.EIRP_DBM[kind]
            if kind == "mobile":
                power += round(10 * math.log10(count[kind]), 1)
                info = _band_names(bands)
            else:
                power += LOW_MAST_DB if high < HIGH_MAST_M else 0
                info = f"{count[kind]} {kind.upper()} transmitter{'s' * (count[kind] > 1)}"
            site.append(
                {"kind": kind, "lat": lat, "lon": lon, "name": name, "eirp_dbm": power,
                 "bands": bands, "info": info}
            )  # fmt: skip
        yield site


def _set_bits(mask: int) -> Iterator[int]:
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


class _Limited(io.RawIOBase):
    """A stream that ends with an error once it has given `most` bytes."""

    def __init__(self, stream, most: int):
        self.stream, self.most, self.total = stream, most, 0

    def read(self, n: int = -1) -> bytes:
        data = self.stream.read(n)
        self.total += len(data)
        if self.total > self.most:
            raise ValueError(f"the register is larger than {self.most >> 20} MiB")
        return data

    def readable(self) -> bool:
        return True

    def readinto(self, into) -> int:
        data = self.read(len(into))
        into[: len(data)] = data
        return len(data)


REGISTERS = {
    "ch-broadcast": {
        "title": "Swiss radio and TV transmitters",
        "url": f"{BASE}/ch.bakom.radio-fernsehsender/radio-fernsehsender/radio-fernsehsender_2056_en.json",
        "credit": "Radio and TV transmitters: OFCOM, opendata.swiss",
        "link": OPENDATA,
        "boxes": SWISS,
        "sites": _json("features", _swiss(broadcast)),
    },
    "ch-mobile": {
        "title": "Swiss mobile base stations",
        "url": f"{BASE}/ch.bakom.standorte-mobilfunkanlagen/standorte-mobilfunkanlagen/standorte-mobilfunkanlagen_2056.json",
        "credit": "Mobile base stations: OFCOM, opendata.swiss",
        "link": OPENDATA,
        "boxes": SWISS,
        "sites": _json("features", _swiss(mobile)),
    },
    "at-broadcast": {
        "title": "Austrian radio and TV transmitters",
        "url": "https://data.rtr.at/api/v1/tables/MedienFrequenzbuch.json",
        "credit": "Radio and TV transmitters: RTR, www.rtr.at",
        "link": "https://www.rtr.at/rtr/service/opendata/Open_Data.en.html",
        "boxes": AUSTRIA,
        "sites": _json("data", austria),
    },
    "fr-transmitters": {
        "title": "French radio, TV and mobile sites (60 MB)",
        "url": ANFR,
        "credit": "Radio installations over 5 W: ANFR, data.gouv.fr",
        "link": "https://www.data.gouv.fr/datasets/551d4ff3c751df55da0cd89f",
        "boxes": FRANCE,
        "sites": france,
    },
    "gb-radio": {
        "title": "British radio and TV transmitters",
        "credit": "Technical parameters for broadcast radio and TV transmitters: © Ofcom",
        "link": "https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/radio-tech-parameters",
        "boxes": BRITAIN,
        "by_hand": "ofcom",  # the import type: its site answers browsers only
    },
    "it-broadcast": {
        "title": "Italian radio and TV transmitters",
        "credit": "Radio and TV transmitters: AGCOM, Catasto nazionale delle frequenze",
        "link": "https://catastofrequenze.agcom.it/",
        "boxes": ITALY,
        "by_hand": "agcom",
    },
    "us-broadcast": {
        "title": "US radio and TV transmitters",
        "url": FCC,
        "credit": "Radio and TV transmitters: FCC, FM Query and TV Query",
        "link": "https://www.fcc.gov/media/radio/fm-query",
        "boxes": USA,
        "sites": america,
        "timeout": 180,  # each question is a search through all stations
        "by_hand": "fcc",  # if its site does not answer the box
    },
    "ca-broadcast": {
        "title": "Canadian radio and TV transmitters",
        "url": "https://www.ic.gc.ca/engineering/SMS_TAFL_Files/TAFL_Broadcast-LTAF_RadioDiff.zip",
        "credit": "Radio and TV transmitters: ISED, Open Government Licence - Canada",
        "link": "https://open.canada.ca/data/en/dataset/508040d7-6fa9-46e4-afbc-aa61f3ca317e",
        "boxes": CANADA,
        "sites": canada,
    },
    "au-broadcast": {
        "title": "Australian radio and TV transmitters",
        "url": ACMA,
        "credit": "Broadcast transmitters: © Commonwealth of Australia (ACMA), CC BY",
        "link": ACMA,
        "boxes": AUSTRALIA,
        "sites": australia,
        "by_hand": "acma",  # if its site does not answer the box
    },
}
# What `rfmap import` takes for a register: its reader, and whether a file holds
# all there is of its services. Otherwise it adds to what is kept.
BY_HAND = {
    "ofcom": ("gb-radio", _ofcom, True),
    "agcom": ("it-broadcast", _agcom, False),
    "fcc": ("us-broadcast", _fcc, False),
    "acma": ("au-broadcast", _acma, True),
}


def import_file(
    folder: Path, kind: str, data: bytes, replace: bool = False, now: float | None = None
) -> dict:
    """Read a file that a person downloaded from a register's site."""
    from .store import _write

    ident, read, whole = BY_HAND[kind]
    added = read(data)
    if not added:
        raise ValueError("no usable transmitters in this file")
    if whole:
        services = {e["kind"] for e in added}
        keep = emitters(folder, lambda e: e["kind"] not in services, only=ident)
    elif replace:
        keep = []
    else:
        new = set(map(_same, added))
        keep = emitters(folder, lambda e: _same(e) not in new, only=ident)
    both = [{k: v for k, v in e.items() if k != "source"} for e in keep] + added
    if len(both) > MAX_EMITTERS:
        raise ValueError(f"the register holds more than {MAX_EMITTERS} transmitters")
    t = now if now is not None else time.time()
    path = _path(folder, ident)
    _write(path, {"id": ident, "time": t, "sites": len(both), "emitters": both})
    return {"kind": kind, "added": len(added), "total": len(both), "file": path.name}


def _same(e: dict) -> tuple:
    """What makes two records the same transmitter."""
    return e["kind"], e["lat"], e["lon"], tuple(map(tuple, e["bands"]))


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
    by_hand = (
        f"get its files from {register['link']} with a browser, "
        f"then `rfmap import {register['by_hand']} FILE`"
        if "by_hand" in register
        else ""
    )
    if "url" not in register:
        raise ValueError(f"no program can download this register: {by_hand}")

    @contextlib.contextmanager
    def get(url: str):
        request = urllib.request.Request(
            url, headers={"User-Agent": sources.USER_AGENT, "Accept-Encoding": "gzip"}
        )
        wait = register.get("timeout", TIMEOUT_S)
        with (opener or urllib.request.urlopen)(request, timeout=wait) as reply:
            packed = (reply.headers.get("Content-Encoding") or "").lower() == "gzip"
            yield gzip.GzipFile(fileobj=reply) if packed else reply

    emitters: list[dict] = []
    sites = 0
    try:
        for got in register["sites"](get, register["url"], folder):
            emitters += got
            sites += bool(got)
            if len(emitters) > MAX_EMITTERS:
                raise ValueError(f"the register holds more than {MAX_EMITTERS} transmitters")
    except urllib.error.HTTPError as exc:
        exc.close()
        hint = f". Or {by_hand}" if by_hand else ""
        raise ValueError(f"the register's server answered HTTP {exc.code}{hint}") from None
    except (EOFError, zlib.error, zipfile.BadZipFile, http.client.HTTPException):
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


def _about(folder: Path, ident: str) -> dict | None:
    """The kept register without its transmitters: they come last in the file."""
    try:
        with open(_path(folder, ident), encoding="utf-8") as f:
            head, found, _ = f.read(1 << 10).partition('"emitters": [')
        about = json.loads(head.rstrip(", ") + "}") if found else None
    except (OSError, ValueError):
        return None
    return about if isinstance(about, dict) else None


def status(
    folder: Path, lat: float | None = None, lon: float | None = None, now: float | None = None
) -> list[dict]:
    """Every register, whether it covers this place, and whether it is kept."""
    t = now if now is not None else time.time()
    out = []
    for ident, r in REGISTERS.items():
        data = _about(folder, ident)
        row = {
            "id": ident,
            **{k: r[k] for k in ("title", "credit", "link")},
            "here": None if lat is None or lon is None else _inside(r["boxes"], lat, lon),
            "kept": data is not None,
            "by_hand": None if "url" in r else r["by_hand"],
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


def emitters(
    folder: Path, wanted: Callable[[dict], bool] | None = None, only: str | None = None
) -> list[dict]:
    """The transmitters of the registers kept, marked with their register.

    `wanted` picks them one by one, so a whole country is never in memory.
    """
    out = []
    for ident in (only,) if only else REGISTERS:
        found = []
        try:
            with open(_path(folder, ident), "rb") as f:
                for e in features(f, "emitters"):
                    if wanted is None or wanted(e):
                        found.append({"bands": sources.BANDS[e["kind"]], **e, "source": ident})
        except (OSError, ValueError, KeyError):
            continue  # none kept, or a damaged copy
        out += found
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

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
    gb-radio       FM and DAB+ transmitters in the United Kingdom (Ofcom):
                   frequency, power, station name and RDS code

The Swiss ones are GeoJSON in the Swiss grid (LV95) on data.geo.admin.ch, open
use with the source named (opendata.swiss). The Austrian one is a table of
RTR's open data interface, free to reuse with the source named (www.rtr.at).
The French one is a new zip of tables every month on data.gouv.fr (Licence
Ouverte 2.0), so its address is looked up first. The British one is two CSV
files, free to reproduce with Ofcom named. Ofcom's site turns programs away, so
a person downloads them and `rfmap import ofcom` reads them.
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
from . import sources

BASE = "https://data.geo.admin.ch"
OPENDATA = "https://opendata.swiss/en/organization/bundesamt-fur-kommunikation-bakom"
ANFR = "https://www.data.gouv.fr/api/1/datasets/551d4ff3c751df55da0cd89f/"
# Rectangles that a country lies in: south, west, north, east.
SWISS = ((45.7, 5.8, 47.9, 10.6),)
AUSTRIA = ((46.3, 9.5, 49.1, 17.2),)
BRITAIN = ((49.8, -6.5, 51.2, 1.8), (51.2, -5.5, 54.0, 1.8), (54.0, -8.2, 60.9, 1.8))
FRANCE = (
    (47.4, -5.2, 51.1, 8.3), (45.8, -5.2, 47.4, 7.2), (42.3, -2.0, 45.8, 7.8),
    (41.3, 8.5, 43.1, 9.7),
)  # fmt: skip

MAX_BYTES = 160 << 20  # of a download; JSON and CSV unpacked
MAX_TABLE = 800 << 20  # of one table in the French zip, read line by line
MAX_INDEX = 4 << 20
MAX_FEATURE = 256 << 10  # one record or line
MAX_EMITTERS = 120_000
MAX_CHANNELS = 5_000  # different ones in the French register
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


def _table(stream, separator: str, *names: str) -> Iterator[list[str]]:
    """The named columns of a CSV file, line by line. Names count without case and signs."""

    def lines() -> Iterator[str]:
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

    rows = csv.reader(lines(), delimiter=separator)
    head = [re.sub("[^a-z0-9]", "", name.lower()) for name in next(rows, [])]
    if not all(name in head for name in names):
        raise ValueError("this is not the register's file")
    at = [head.index(name) for name in names]
    for row in rows:
        if len(row) > max(at):
            yield [row[i] for i in at]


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
    return [out]


BRITISH_TABLES = {
    "fm": ("station", "site", "frequency", "lat", "long", "rdspi", "inuseerphp", "inuseerpvp"),
    "dab": ("ensemble", "site", "freq", "lat", "long", "block", "inuseerptotal"),
}


def import_ofcom(folder: Path, data: bytes, now: float | None = None) -> dict:
    """Read TxParamsVHF.csv or TxParamsDAB.csv; the other half that is kept stays."""
    from .store import _write

    tables = {}
    for kind, columns in BRITISH_TABLES.items():
        with contextlib.suppress(ValueError):  # not this one
            tables[kind] = list(_table(io.BytesIO(data), ",", *columns))
    if not tables:
        raise ValueError("this is neither TxParamsVHF.csv nor TxParamsDAB.csv from Ofcom")
    ((kind, rows), *_) = tables.items()
    added = [e for row in rows for e in _british(kind, row)]
    if not added:
        raise ValueError("no usable transmitters in this file")
    keep = emitters(folder, lambda e: e["kind"] != kind, only="gb-radio")
    both = [{k: v for k, v in e.items() if k != "source"} for e in keep] + added
    t = now if now is not None else time.time()
    path = _path(folder, "gb-radio")
    _write(path, {"id": "gb-radio", "time": t, "sites": len(both), "emitters": both})
    return {"kind": "ofcom", "added": len(added), "total": len(both), "file": path.name}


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


def france(get: Callable, url: str, folder: Path) -> Iterator[list[dict]]:
    """Sites from two tables: which bands an installation uses, and where it stands.

    Millions of lines, so an installation is one number here, a bit per band.
    """
    with get(url) as stream:
        newest = _newest_french(stream)
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=folder) as copy:
        with get(newest) as stream:
            shutil.copyfileobj(_Limited(stream, MAX_BYTES), copy, CHUNK)
        try:
            archive = zipfile.ZipFile(copy)
        except zipfile.BadZipFile:
            raise ValueError("this is not the register's file") from None
        with archive:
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


class _Limited:
    """A stream that ends with an error once it has given `most` bytes."""

    def __init__(self, stream, most: int):
        self.stream, self.most, self.total = stream, most, 0

    def read(self, n: int = -1) -> bytes:
        data = self.stream.read(n)
        self.total += len(data)
        if self.total > self.most:
            raise ValueError(f"the register is larger than {self.most >> 20} MiB")
        return data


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
        "title": "British FM and DAB+ transmitters",
        "credit": "Technical parameters for broadcast radio transmitters: © Ofcom",
        "link": "https://www.ofcom.org.uk/tv-radio-and-on-demand/coverage-and-transmitters/radio-tech-parameters",
        "boxes": BRITAIN,
        "by_hand": "ofcom",  # the import type: its site answers browsers only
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
    if "by_hand" in register:
        raise ValueError(
            f"this register's site answers browsers only: download its files from "
            f"{register['link']}, then `rfmap import {register['by_hand']} FILE`"
        )

    @contextlib.contextmanager
    def get(url: str):
        request = urllib.request.Request(
            url, headers={"User-Agent": sources.USER_AGENT, "Accept-Encoding": "gzip"}
        )
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_S) as reply:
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
        raise ValueError(f"the register's server answered HTTP {exc.code}") from None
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
            "by_hand": r.get("by_hand"),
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

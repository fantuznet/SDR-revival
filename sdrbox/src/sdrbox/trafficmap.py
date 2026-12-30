"""Traffic map: everything the box decoded that says where it is, on one map.

The dashboard's Map page (/map) draws one layer per kind of traffic:

    aprs       APRS stations, objects and their tracks (Dire Wolf)
    adsb       aircraft (readsb / dump1090), live from aircraft.json plus
               the store's history for trails
    ais        ships (AIS-catcher)
    ism        rtl_433 sensors that send a position (trackers, some
               weather stations); most have none and are left out
    other      any other decode with lat/lon (radiosondes, ACARS position
               reports, future decoders)
    wspr       WSPR spots from the WSPR log, drawn as their locator square
    ft8        stations heard on FT8 and FT4 by WSJT-X or JTDX (their
               ALL.TXT), drawn the same way
    sats       satellites the box schedules, plus `map: satellites:`:
               where they are now, their footprint and ground track

    GET /map                    the page
    GET /api/map/traffic        tracks per layer for a time window
         ?window=3600           seconds back from `until` (max 7 days)
         &until=<unix>          end of the window (default now)
         &layers=aprs,adsb      which layers (default all)
         &boxes=1               also what the other boxes of the fleet heard in
                                the last hour (fleet.py)
         &area=46,6,47,8        what is in view (south,west,north,east): when the
                                window holds more decodes than one answer may
                                read, only those from there (places.py)
    GET /api/map/satellites     where the satellites are, their footprints
                                and ground tracks (-30 .. +90 min)

The positions come from the message store (store.py, kept 30 days by
default) through positions.position_of. The base map tiles come from
/api/basemap (basemap.py); receivers, edge and TDOA nodes from
/api/location (rfmap.py); measured antenna coverage from /api/survey/layer,
ADS-B range per receiver from /api/adsb/compare, the aircraft it misses from
/api/adsb/online and the received points of
the last 30 days from /api/reception/layer, the bearings of a fox hunt from
/api/fox/layer, when those exist.
"""

from __future__ import annotations

import contextlib
import json
import math
import re
import threading
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from . import faults, landing, places, regions
from .adsb import read_json
from .fileio import FileBoundaryError, find_line_back
from .paths import native
from .positions import bearing_deg, distance_km, maidenhead, position_ident, position_of

STORE_KINDS = ("aprs", "adsb", "ais", "ism", "acars", "other")
LAYERS = ("aprs", "adsb", "ais", "ism", "other", "wspr", "ft8")
SQUARE_LAYERS = ("wspr", "ft8")  # locator squares from a log, not tracks from the store
FT8_LOG = native("/var/lib/sdrbox/wsjtx")  # a folder: ALL.TXT, or one per month
MAX_WINDOW_S = 7 * 86400
# Newest rows read from the store per request: a busy ADS-B day is ~100k
# rows; the newest 25k give every aircraft of the last hours its trail.
MAX_ROWS = 25_000
MAX_POINTS_PER_TRACK = 400
LIVE_ADSB_S = 60.0
DEFAULT_SATELLITES = ("ISS",)
SAT_REFRESH_S = 6 * 3600
EARTH_KM = 6371.0


# -- tracks ---------------------------------------------------------------


def _layer(kind: str) -> str:
    return kind if kind in ("aprs", "adsb", "ais", "ism") else "other"


def _thin(points: list[list], limit: int = MAX_POINTS_PER_TRACK) -> list[list]:
    """Drop repeats of the same spot and keep at most `limit` points
    (evenly, always the first and the newest)."""
    out: list[list] = []
    for p in points:
        if out and out[-1][1] == p[1] and out[-1][2] == p[2]:
            out[-1] = p
            continue
        out.append(p)
    if len(out) <= limit:
        return out
    step = (len(out) - 1) / (limit - 1)
    return [out[round(i * step)] for i in range(limit)]


LAST_FIELDS = (
    "symbol",
    "course",
    "speed_kmh",
    "alt_m",
    "ground",
    "comment",
    "digipeated",
    "squawk",
    "category",
    "shiptype_text",
    "destination",
    "callsign",
    "status_text",
    "killed",
    "ambiguity",
    "locator",
    "mic_e",
)


def build_tracks(
    items: list[dict], home: tuple[float, float] | None = None, now: float | None = None
) -> dict[str, list[dict]]:
    """Store rows (any order) -> {layer: [track, ...]}, newest track first.

    A track: id, kind, ident, label, stations, first, last, count, points
    [[t, lat, lon, alt_m|None], ...] oldest first, the newest position's
    fields (course, speed_kmh, symbol, ...), and km / bearing from home. A
    weather balloon also gets `landing`, where it will come down (landing.py).
    """
    groups: dict[tuple[str, str], dict] = {}
    for it in sorted(items, key=lambda i: i.get("time") or 0):
        kind = it.get("kind") or "other"
        data = it.get("data") or {}
        pos = it.get("pos") or position_of(kind, data)  # "pos": read by another box
        if pos is None:
            continue
        layer = _layer(kind)
        key = position_ident(pos, it.get("ident")) or f"{it.get('station')}:{it.get('label') or ''}"
        t = float(it.get("time") or 0)
        # ACARS and generic decodes share the "other" layer, not an identity.
        g = groups.get((kind, key))
        if g is None:
            g = groups[(kind, key)] = {
                "id": f"{kind}:{key}",
                "kind": kind,
                "layer": layer,
                "ident": pos.get("object") or pos.get("ident") or it.get("ident") or key,
                "label": None,
                "stations": [],
                "first": t,
                "points": [],
                "count": 0,
            }
        g["count"] += 1
        g["last"] = t
        st = it.get("station")
        if st and st not in g["stations"]:
            g["stations"].append(st)
        if it.get("box") and it["box"] not in g.setdefault("boxes", []):
            g["boxes"].append(it["box"])
        label = it.get("label")
        if kind == "aprs":
            label = pos.get("comment") or label
            if pos.get("object") or pos.get("ident"):
                g["sender"] = it.get("ident")
        if label:
            g["label"] = str(label)[:120]
        g["points"].append([t, round(pos["lat"], 5), round(pos["lon"], 5), pos.get("alt_m")])
        # The bound belongs to this fix only. A later generic position for
        # the same registration must not inherit the earlier ADS-C report.
        if "adsc" in pos:
            g["adsc"] = pos["adsc"]
        else:
            g.pop("adsc", None)
        if data.get("type") == "radiosonde":
            g["sonde"] = True
        for f in LAST_FIELDS:
            if f in pos:
                g[f] = pos[f]
    out: dict[str, list[dict]] = {}
    for g in groups.values():
        if g.pop("killed", False):  # an APRS object or item its owner deleted
            continue
        if g.pop("sonde", False) and (fall := landing.predict(g["points"])):
            g["landing"] = fall
            if home:
                fall["km"] = round(distance_km(home, (fall["lat"], fall["lon"])), 1)
                fall["bearing"] = round(bearing_deg(home, (fall["lat"], fall["lon"])))
        g["points"] = _thin(g["points"])
        last = g["points"][-1]
        if home:
            g["km"] = round(distance_km(home, (last[1], last[2])), 1)
            g["bearing"] = round(bearing_deg(home, (last[1], last[2])))
        out.setdefault(g["layer"], []).append(g)
    for tracks in out.values():
        tracks.sort(key=lambda g: -g["last"])
    return out


def adsb_paths(manager: Any) -> dict[str, Path]:
    """The aircraft.json of every ADS-B station."""
    from .commands import live_json_dir
    from .config import decoder_name
    from .store import ADSB_DECODERS

    s, conf = getattr(manager, "settings", None), getattr(manager, "config", None)
    out: dict[str, Path] = {}
    for name, st in (getattr(conf, "stations", None) or {}).items() if s is not None else ():
        if decoder_name(st.decoder or "") in ADSB_DECODERS:
            with contextlib.suppress(Exception):
                out[name] = live_json_dir(s, name) / "aircraft.json"
    return out


def live_aircraft(paths: dict[str, Path], now: float) -> list[dict]:
    """Store-shaped rows from each ADS-B station's aircraft.json (seconds old):
    the store keeps one row a minute per aircraft, the map wants it now."""
    rows = []
    for station, path in paths.items():
        doc = read_json(path)
        if doc is None:
            continue
        try:
            base = float(doc.get("now", now))
        except (TypeError, ValueError):
            base = now
        if not math.isfinite(base):
            base = now
        aircraft = doc.get("aircraft", [])
        if not isinstance(aircraft, list):
            continue
        for ac in aircraft:
            if not isinstance(ac, dict) or not ac.get("hex") or "lat" not in ac:
                continue
            try:
                seen = float(ac.get("seen_pos", ac.get("seen", 0)) or 0)
            except (TypeError, ValueError):
                continue
            if not math.isfinite(seen) or seen < 0 or seen > LIVE_ADSB_S:
                continue
            flight = ac.get("flight")
            rows.append(
                {
                    "time": base - seen,
                    "station": station,
                    "kind": "adsb",
                    "ident": str(ac["hex"]).lower().lstrip("~"),
                    "label": flight.strip() if isinstance(flight, str) else None,
                    "data": ac,
                }
            )
    return rows


# -- WSPR spots -----------------------------------------------------------


def wspr_spots(lines: list[str], since: float, until: float, wspr: Any) -> list[dict]:
    out = []
    for ln in lines:
        s = wspr.parse_all_wspr(ln)
        if not s or not (since <= s["time"] < until):
            continue
        sq = maidenhead(s["tx_loc"])
        if not sq:
            continue
        out.append(
            {
                "time": s["time"],
                "call": s["tx_call"],
                "locator": sq["locator"],
                "lat": sq["lat"],
                "lon": sq["lon"],
                "width_deg": sq["width_deg"],
                "height_deg": sq["height_deg"],
                "snr": s["snr"],
                "dbm": s["dbm"],
                "mhz": s["mhz"],
                "band": wspr.band(s["mhz"]),
            }
        )
    return out


def ham_spots(rows: Iterable[tuple], wspr: bool) -> list[dict]:
    """The spots of OpenWebRX+ in the message log (mqtt.py): those of WSPR, or all others,
    in the form that wspr_spots and ft8_spots give. The newest of each station in a
    quarter of an hour, as for FT8."""
    out: dict[tuple, dict] = {}
    for ts, _station, call, _label, raw in rows:
        try:
            d = json.loads(raw)
        except (TypeError, ValueError):
            continue
        mode = d.get("mode")
        sq = maidenhead(str(d.get("locator") or ""))
        if not sq or (mode in ("WSPR", "FST4W")) != wspr or (wspr and d.get("dbm") is None):
            continue
        mhz = d.get("freq")
        band = None if mhz is None else WsprLite.band(mhz)
        spot = {
            "time": ts,
            "call": call,
            "locator": sq["locator"],
            "lat": sq["lat"],
            "lon": sq["lon"],
            "width_deg": sq["width_deg"],
            "height_deg": sq["height_deg"],
            "snr": d.get("snr"),
            "mhz": mhz,
            "band": band,
            **({"dbm": d["dbm"]} if wspr else {"mode": mode}),
        }
        out[call, sq["locator"], mode, band, ts // FT8_REPEAT_S] = spot
    return list(out.values())


class WsprLite:
    """ALL_WSPR.TXT lines without the sdrdsp package (which reads more variants)."""

    BANDS = ((0.13, 0.14, "2200m"), (0.47, 0.48, "630m"), (1.8, 2.0, "160m"), (3.5, 4.0, "80m"),
             (5.2, 5.5, "60m"), (7.0, 7.3, "40m"), (10.1, 10.15, "30m"), (14.0, 14.35, "20m"),
             (18.06, 18.17, "17m"), (21.0, 21.45, "15m"), (24.89, 24.99, "12m"), (28.0, 29.7, "10m"),
             (50.0, 54.0, "6m"), (144.0, 146.0, "2m"))  # fmt: skip
    CALL = re.compile(r"(?=.*\d)[A-Z0-9/]{3,12}")

    @staticmethod
    def band(mhz: float) -> str:
        return next((b for lo, hi, b in WsprLite.BANDS if lo <= mhz <= hi), "other")

    @staticmethod
    def parse_all_wspr(line: str) -> dict | None:
        tok = line.split()
        if len(tok) < 7 or not (re.fullmatch(r"\d{6}", tok[0]) and re.fullmatch(r"\d{4}", tok[1])):
            return None
        snr = None
        for i, t in enumerate(tok[2:], 2):
            if re.fullmatch(r"\d{1,3}\.\d{4,7}", t):
                rest = tok[i + 1 :]
                for j in range(len(rest) - 2):
                    call = rest[j].strip("<>")  # "<PJ4/K1ABC>": sent as a hash
                    if (WsprLite.CALL.fullmatch(call) and maidenhead(rest[j + 1])
                            and re.fullmatch(r"\d{1,2}", rest[j + 2])):  # fmt: skip
                        when = datetime.strptime(tok[0] + tok[1], "%y%m%d%H%M").replace(tzinfo=UTC)
                        return {"time": when.timestamp(), "snr": snr, "mhz": float(t),
                                "tx_call": call, "tx_loc": rest[j + 1], "dbm": int(rest[j + 2])}  # fmt: skip
                return None
            if snr is None and re.fullmatch(r"[+-]?\d{1,2}", t):
                snr = int(t)
        return None


# -- FT8 and FT4 spots ----------------------------------------------------

# WSJT-X 2.1 to 3.0, one line per message: UTC, dial frequency (MHz), Rx or Tx, mode
# (FT8_SH while listening for a SuperFox), SNR (dB), time offset (s), audio frequency
# (Hz), message. The columns touch when a number needs all of its room.
#   261225_120000    14.074 Rx FT8    -12  0.3 1234 CQ K1ABC FN42
_FT8_LINE = re.compile(
    r"(?P<time>\d{6}_\d{6})\s*(?P<mhz>\d{1,6}\.\d{1,6}) Rx (?P<mode>FT[48])(?:_S[FH])?\s+"
    r"(?P<snr>[+-]?\d{1,2})\s+-?\d{1,2}\.\d\s+\d{1,5}\s+(?P<message>\S.*)"
)
_WSJTX_LINE = re.compile(r"\d{6}_\d{4,6}\s*\d{1,6}\.\d{1,6} [A-Z][a-z] ")  # any mode

# JTDX 2.2: UTC, SNR (dB), time offset (s), audio frequency (Hz), ~ for FT8 or : for FT4,
# 26 characters of message and one that says how it was decoded. The frequency and the
# mode have a line of their own when JTDX starts, when they change and after midnight.
#   20261226_120000  14.074 MHz  FT8 JTDX v2.2.159
#   20261226_120000 -12  0.3 1234 ~ CQ K1ABC FN42
_JTDX_LINE = re.compile(
    r"(?P<time>\d{8}_\d{6})\s*(?P<snr>[+-]?\d{1,3})\s*-?\d{1,3}\.\d\s*\d{1,5} (?P<mode>[~:]) "
    r"(?P<message>\S.{0,25})"
)
_JTDX_DIAL = re.compile(r"\d{8}_\d{6}  (?P<mhz>\d{1,6}(?:\.\d{1,6})?) MHz  \S")
_JTDX_DIAL_BYTES = re.compile(_JTDX_DIAL.pattern.encode())
_JTDX_ANY = re.compile(r"\d{8}_\d{4}(?:\d\d)?[ .]")  # any line, in any mode
_JTDX_NAME = re.compile(r"\d{6}_ALL\.TXT")
_JTDX_MODES = {"~": "FT8", ":": "FT4"}
# Before the part of a log that is read, for the last line with the frequency: more than
# a day of messages on the busiest band, and JTDX writes one each day.
DIAL_BYTES = 20_000_000
_FT8_CALL = re.compile(r"(?=.*\d)(?=.*[A-Z])[A-Z0-9/]{3,11}")
_FT8_SQUARE = re.compile(r"[A-R]{2}\d{2}")
_FT8_SUBSQUARE = re.compile(r"[A-R]{2}\d{2}[A-X]{2}")
_FT8_SERIAL = re.compile(r"\d{6}")  # report and number, in the European VHF contests
_FT8_REMARK = re.compile(r"\?|a\d{1,2}|q\d")  # how sure WSJT-X is, after the message
FT8_REPEAT_S = 900  # a station calling for an hour is a few spots, not a hundred


class Heard(NamedTuple):
    """One message of an FT8 log. The band is unknown while `mhz` is None."""

    time: float
    mode: str
    mhz: float | None
    snr: int
    message: str


def ft8_heard(lines: Iterable[str], mhz: float | None = None) -> Iterator[Heard]:
    """The FT8 and FT4 messages of a log of WSJT-X or JTDX, in its order.

    `mhz` is the frequency of a JTDX log at its first line."""
    for line in lines:
        if m := _FT8_LINE.match(line):
            when, mode, dial = _ft8_utc(m["time"]), m["mode"], float(m["mhz"])
        elif m := _JTDX_LINE.match(line):
            when, mode, dial = _ft8_utc(m["time"][2:]), _JTDX_MODES[m["mode"]], mhz
        else:
            if m := _JTDX_DIAL.match(line):
                mhz = float(m["mhz"])
            continue
        if when is not None:
            yield Heard(when, mode, dial, int(m["snr"]), m["message"])


@lru_cache(maxsize=4096)  # up to 60 messages share a time
def _ft8_utc(text: str) -> float | None:
    try:
        return datetime.strptime(text, "%y%m%d_%H%M%S").replace(tzinfo=UTC).timestamp()
    except ValueError:
        return None


def ft8_sender(message: str) -> tuple[str, str] | None:
    """(callsign, locator) of the station that sent an FT8 or FT4 message.

    The locator comes last, right after the sender's call: "CQ K1ABC FN42",
    "HB9XYZ K1ABC FN42" or, in contests, "HB9XYZ K1ABC R FN42" and
    "<HB9XYZ> <G4ABC/P> R 590003 IO91NP", of which the square is kept. Most other
    messages carry none, and a call that WSJT-X does not know yet is "<...>".
    """
    words = message.split()
    while words and _FT8_REMARK.fullmatch(words[-1]):
        words.pop()
    if len(words) < 3 or words[-1] == "RR73":
        return None
    locator, before = words[-1], words[:-1]
    if _FT8_SUBSQUARE.fullmatch(locator) and _FT8_SERIAL.fullmatch(before[-1]):
        locator = locator[:4]
        before.pop()
    if not _FT8_SQUARE.fullmatch(locator):
        return None
    if before[-1] == "R":
        before.pop()
    call = before[-1].strip("<>") if len(before) > 1 else ""
    return (call, locator) if _FT8_CALL.fullmatch(call) else None


def _right_days(heard: list[Heard]) -> list[Heard]:
    """JTDX puts the day on which it writes a message before the time at which that was
    sent: one of 23:59:45, written after midnight, is a day late. The next ones tell."""
    out, after = [], None
    for h in reversed(heard):
        if h.time % 86400 < 86340:
            after = h.time
        elif after is not None and h.time > after:
            h = h._replace(time=h.time - 86400)
        out.append(h)
    return out[::-1]


def ft8_spots(
    lines: Iterable[str], since: float, until: float, mhz: float | None = None
) -> list[dict]:
    """Stations heard with a locator: the newest message of each in a quarter of an hour."""
    out: dict[tuple, dict] = {}
    for h in _right_days(list(ft8_heard(lines, mhz))):
        sender = ft8_sender(h.message) if since <= h.time < until else None
        if sender is None:
            continue
        call, locator = sender
        band = None if h.mhz is None else WsprLite.band(h.mhz)
        sq = maidenhead(locator)
        out[call, locator, h.mode, band, h.time // FT8_REPEAT_S] = {
            "time": h.time,
            "call": call,
            "locator": locator,
            "lat": sq["lat"],
            "lon": sq["lon"],
            "width_deg": sq["width_deg"],
            "height_deg": sq["height_deg"],
            "snr": h.snr,
            "mhz": h.mhz,
            "band": band,
            "mode": h.mode,
        }
    return list(out.values())


def of_jtdx(log: Path) -> bool:
    return _JTDX_NAME.fullmatch(log.name) is not None


def ft8_files(path: Path) -> list[Path]:
    """The logs to read, each program's newest first: `path`, or the ...ALL.TXT files of a
    folder.

    WSJT-X can start a new file every month or year, and JTDX does so every month. The one
    before it still holds the last hours when that happens, so there are up to two."""
    if not path.is_dir():
        return [path]
    logs = []
    for p in path.glob("*ALL.TXT"):
        with contextlib.suppress(OSError):
            logs.append((p.stat().st_mtime, p))
    newest = [p for _, p in sorted(logs, reverse=True)]
    return [p for jtdx in (False, True) for p in [q for q in newest if of_jtdx(q) == jtdx][:2]]


def dial_before(logs: list[Path], start: int) -> float | None:
    """The frequency (MHz) that JTDX noted last before byte `start` of the first log, or
    else at the end of the next, which is older. None when DIAL_BYTES do not reach it."""
    before: int | None = start
    for log in logs:
        try:
            m = find_line_back(log, b" MHz  ", _JTDX_DIAL_BYTES, DIAL_BYTES, before)
        except (FileBoundaryError, OSError):
            return None
        if m:
            return float(m["mhz"])
        if before is None or before > DIAL_BYTES:
            return None  # it may be in the part that was not read
        before = None
    return None


def ft8_log_spots(path: Path, since: float, until: float, notes: list[str]) -> list[dict]:
    """The FT8 and FT4 spots of the logs of WSJT-X and JTDX at `path` (ft8_files)."""
    logs, spots = ft8_files(path), []
    for jtdx in (False, True):
        older = [log for log in logs if of_jtdx(log) == jtdx]
        spots += _ft8_log(older, since, until, notes) if older else []
    return spots


def _ft8_log(older: list[Path], since: float, until: float, notes: list[str]) -> list[dict]:
    """The spots of one program: from its newest log and, if needed, the one before."""
    from .radiolog import TAIL_BYTES, TAIL_RECORDS, tail_from

    lines: list[str] = []
    while older:
        log = older.pop(0)
        start, newest = tail_from(log)
        lines = newest + lines
        if newest and not any(_WSJTX_LINE.match(x) or _JTDX_ANY.match(x) for x in newest):
            notes.append(
                f"{log.name} is not written as WSJT-X 2.1, JTDX 2.2 or newer do, so the "
                "FT8 spots in it are not on the map."
            )
        first = next((h.time for h in ft8_heard(lines)), None)
        if first and first <= since:
            break  # the file before this one is older still
        with contextlib.suppress(OSError):
            if len(lines) >= TAIL_RECORDS or log.stat().st_size > TAIL_BYTES:
                if first:
                    notes.append(
                        f"Busy FT8 log: only its newest {len(lines):,} messages are on "
                        f"the map, from {datetime.fromtimestamp(first, UTC):%H:%M} UTC on."
                    )
                break
    told = next((x for x in lines if _JTDX_LINE.match(x) or _JTDX_DIAL.match(x)), "")
    mhz = dial_before([log, *older], start) if _JTDX_LINE.match(told) else None
    spots = ft8_spots(lines, since, until, mhz)
    if lost := sum(s["band"] is None for s in spots):
        notes.append(
            f"The band of {lost:,} FT8 spots is unknown: {log.name} has no line with the "
            f"frequency in the {DIAL_BYTES // 1_000_000} MB before them."
        )
    return spots


def log_paths(args: Any) -> tuple[Path, Path]:
    """(the log of WSPR, that of FT8 or its folder), as `sdrbox serve` was told."""
    from .radiolog import WSPR_LOG

    return (
        Path(getattr(args, "wspr_log", None) or WSPR_LOG),
        Path(getattr(args, "ft8_log", None) or FT8_LOG),
    )


def _wspr_reader() -> Any:
    try:
        from sdrdsp.inventions import wspr
    except ImportError:
        return WsprLite
    return wspr


def wspr_log_spots(path: Path, since: float, until: float) -> list[dict]:
    """The spots of an ALL_WSPR.TXT."""
    from .radiolog import tail_lines

    return wspr_spots(tail_lines(path), since, until, _wspr_reader())


# -- satellites -----------------------------------------------------------


def subpoint(orbit: Any, when: datetime) -> tuple[float, float, float]:
    """(lat, lon, altitude km) under a satellite, spherical Earth."""
    from .satpass import gmst

    x, y, z = orbit.teme(when)
    g = gmst(when)
    xe = math.cos(g) * x + math.sin(g) * y
    ye = -math.sin(g) * x + math.cos(g) * y
    r = math.sqrt(xe * xe + ye * ye + z * z)
    lat = math.degrees(math.atan2(z, math.hypot(xe, ye)))
    lon = (math.degrees(math.atan2(ye, xe)) + 540) % 360 - 180
    return lat, lon, r - EARTH_KM


def footprint_km(alt_km: float, min_elevation: float = 0.0) -> float:
    """Ground radius within which the satellite is above min_elevation."""
    if alt_km <= 0:
        return 0.0
    e = math.radians(min_elevation)
    lam = math.acos(EARTH_KM / (EARTH_KM + alt_km) * math.cos(e)) - e
    return EARTH_KM * lam


def satellite_view(orbits: dict[str, Any], now: float, home: tuple | None = None) -> list[dict]:
    out = []
    t0 = datetime.fromtimestamp(now, UTC)
    for name, orb in sorted(orbits.items()):
        try:
            lat, lon, alt = subpoint(orb, t0)
            track = []
            for m in range(-30, 91, 2):
                la, lo, _ = subpoint(orb, t0 + timedelta(minutes=m))
                track.append([round(now + m * 60), round(la, 3), round(lo, 3)])
        except Exception as exc:  # propagation errors (decayed, bad elements)
            out.append({"name": name, "error": str(exc)})
            continue
        row = {
            "name": name,
            "lat": round(lat, 4),
            "lon": round(lon, 4),
            "alt_km": round(alt, 1),
            "footprint_km": round(footprint_km(alt)),
            "track": track,
        }
        if home:
            row["km"] = round(distance_km(home, (lat, lon)))
            row["visible"] = row["km"] < row["footprint_km"]
        out.append(row)
    return out


# -- demo traffic ---------------------------------------------------------


def _offset(home: tuple[float, float], km_n: float, km_e: float) -> tuple[float, float]:
    lat = home[0] + km_n / 111.2
    lon = home[1] + km_e / (111.2 * max(0.2, math.cos(math.radians(home[0]))))
    return round(lat, 5), round(lon, 5)


def demo_rows(home: tuple[float, float], since: float, until: float) -> list[dict]:
    """Made-up traffic that moves, for --simulate demo (and the browser tests):
    an APRS car on a loop, a fixed digipeater, a balloon climbing, aircraft
    crossing, two ships, a GPS sensor and a radiosonde."""
    rows: list[dict] = []
    start = max(since, until - 2 * 3600)
    t = start - (start % 60)
    while t < until:
        a = (t / 1800) % 1 * 2 * math.pi
        lat, lon = _offset(home, 6 * math.sin(a), 9 * math.cos(a))
        info = "!{:02d}{:05.2f}{}/{:03d}{:05.2f}{}>{:03d}/{:03d}Demo car".format(
            int(abs(lat)),
            abs(lat) % 1 * 60,
            "N" if lat >= 0 else "S",
            int(abs(lon)),
            abs(lon) % 1 * 60,
            "E" if lon >= 0 else "W",
            round(math.degrees(-a)) % 360 or 360,
            30,
        )
        rows.append(
            _demo(
                t,
                "aprs",
                "HB9DMO-9",
                {"src": "HB9DMO-9", "dst": "APRS", "path": ["WIDE1-1"], "info": info},
            )
        )
        blat, blon = _offset(home, -20 + (t - start) / 600, 15 + (t - start) / 400)
        rows.append(
            _demo(
                t,
                "aprs",
                "HB9BAL-11",
                {
                    "src": "HB9BAL-11",
                    "dst": "APRS",
                    "path": ["WIDE2-1*"],
                    "lat": blat,
                    "lon": blon,
                    "info": "!"
                    + _aprs_latlon(blat, blon, "/O")
                    + f"Balloon /A={int(3000 + (t - start) * 2):06d}",
                },
            )
        )
        for i, (n0, e0, dn, de, alt, hexid, flight) in enumerate(
            (
                (-60, -80, 0.10, 0.18, 11000, "4b18a1", "SWR287"),
                (50, -40, -0.12, 0.05, 9500, "3c65a2", "DLH4AB"),
                (-30, 70, 0.06, -0.14, 3500, "4b1aa3", "EZS91DM"),
            )
        ):
            # Each aircraft crosses in 2 h, then a new one starts: only the current crossing.
            phase = (t / 60 + i * 37) % 120
            if (t / 60 + i * 37) // 120 != (until / 60 + i * 37) // 120:
                continue
            lat, lon = _offset(home, n0 + dn * phase * 12, e0 + de * phase * 12)
            rows.append(
                _demo(
                    t,
                    "adsb",
                    hexid,
                    {
                        "hex": hexid,
                        "flight": flight,
                        "lat": lat,
                        "lon": lon,
                        "alt_baro": round(alt / 0.3048),
                        "gs": 430,
                        "track": round(math.degrees(math.atan2(de, dn))) % 360,
                    },
                    label=flight,
                )
            )
        for mmsi, n0, e0, de in ((269000111, -38, -30, 0.012), (269000777, -42, -10, -0.008)):
            lat, lon = _offset(home, n0, e0 + de * ((t - start) / 60))
            rows.append(
                _demo(
                    t,
                    "ais",
                    str(mmsi),
                    {
                        "mmsi": mmsi,
                        "lat": lat,
                        "lon": lon,
                        "speed": 7.5,
                        "heading": 90 if de > 0 else 270,
                    },
                )
            )
        if int(t) % 300 == 0:
            lat, lon = _offset(home, 1.2, -0.8)
            rows.append(
                _demo(
                    t, "ism", "77", {"model": "Demo-GPS-Tracker", "id": 77, "lat": lat, "lon": lon}
                )
            )
            k = (t - start) / 60
            lat, lon = _offset(home, 12 + k * 0.15, -25 + k * 0.3)
            rows.append(
                _demo(
                    t,
                    "other",
                    "S1234567",
                    {
                        "type": "radiosonde",
                        "serial": "S1234567",
                        "lat": lat,
                        "lon": lon,
                        "alt": round(300 + k * 300),
                    },
                )
            )
        t += 60
    return rows


def _aprs_latlon(lat: float, lon: float, sym: str) -> str:
    return "{:02d}{:05.2f}{}{}{:03d}{:05.2f}{}{}".format(
        int(abs(lat)),
        abs(lat) % 1 * 60,
        "N" if lat >= 0 else "S",
        sym[0],
        int(abs(lon)),
        abs(lon) % 1 * 60,
        "E" if lon >= 0 else "W",
        sym[1],
    )


def _demo(t: float, kind: str, ident: str, data: dict, label: str | None = None) -> dict:
    return {
        "time": t,
        "station": "demo",
        "kind": kind,
        "ident": ident,
        "label": label,
        "data": data,
    }


DEMO_HOME = (47.37, 8.54)
# For demo mode only (no download): an ISS element set from December 2026.
DEMO_ISS = (
    "ISS (ZARYA)",
    "1 25544U 98067A   26349.50000000  .00016717  00000-0  30000-3 0  9990",
    "2 25544  51.6400 120.0000 0003000  90.0000 270.0000 15.50000000400000",
)


# -- the feature ----------------------------------------------------------


def _parse_layers(raw: str | None) -> set[str]:
    if not raw:
        return set(LAYERS)
    return {x for x in raw.split(",") if x in LAYERS}


def make_extension(args, config, manager):
    from .extensions import Extension

    wspr_log, ft8_log = log_paths(args)
    sections = getattr(config, "sections", None) or {}
    map_conf = sections.get("map") if isinstance(sections.get("map"), dict) else {}

    def settings():
        return getattr(manager, "settings", None)

    def home() -> tuple[float, float] | None:
        return getattr(settings(), "location", None)

    def demo() -> bool:
        return bool(getattr(settings(), "demo", False))

    def satellite_names() -> list[str]:
        names = set(map_conf.get("satellites") or DEFAULT_SATELLITES)
        for e in (sections.get("schedules") or {}).values():
            if isinstance(e, dict):
                sats = e.get("satellites", e.get("satellite"))
                if isinstance(sats, str):
                    sats = [sats]
                names.update(str(s) for s in sats or [])
        return sorted(names)

    class TrafficMap(Extension):
        name = "trafficmap"

        def __init__(self):
            self.orbits: dict[str, Any] = {}
            self.sat_errors: list[str] = []
            self._stop = threading.Event()
            self._thread: threading.Thread | None = None

        def attach(self, m) -> None:
            m.traffic_map = self

        # satellites: elements fetched in the background, never on a request
        def _refresh_orbits(self) -> None:
            from .scheduler import element_source

            try:
                src = element_source(config)
                self.orbits = src.orbits(satellite_names()) or self.orbits
                self.sat_errors = list(src.errors)
            except Exception as exc:
                self.sat_errors = [str(exc)]

        def _loop(self) -> None:
            if self._stop.wait(5):  # let the box start first
                return
            while True:
                with faults.guard(manager, "trafficmap", "satellites are not renewed"):
                    self._refresh_orbits()
                if self._stop.wait(SAT_REFRESH_S):
                    return

        def start(self) -> None:
            if demo() and not map_conf.get("satellites"):
                # No downloads in demo mode: a stored ISS element set instead.
                with contextlib.suppress(Exception):
                    from .satpass import Orbit

                    self.orbits = {"ISS": Orbit.from_tle(*DEMO_ISS)}
                return
            self._thread = threading.Thread(target=self._loop, name="trafficmap", daemon=True)
            self._thread.start()

        def stop(self) -> None:
            self._stop.set()

        @staticmethod
        def _stored(store, asked: dict, area: places.Area | None) -> tuple[dict, bool, list[str]]:
            """The newest decodes that `asked` finds, whether they are only those in the
            area, and what to say about them. All of them as long as there is room: a map
            that has them can be moved without asking again. Only those that say where they
            came from: the looks of the network watch are thousands a day, and none does."""
            advice, where, whole = "Pick a shorter time.", " with a place", 0
            if store.places_known_from(asked["since"]) is not None:
                # For some minutes after an update, until the index by place is made.
                where, among = "", None
            else:
                among = places.EVERYWHERE
                if area:
                    whole = store.search(**asked, limit=0, area=among)["total"]
            if in_view := whole > MAX_ROWS:
                advice, where, among = "Zoom in or pick a shorter time.", " in view", area
            found = store.search(**asked, limit=MAX_ROWS, area=among)
            read, total = len(found["items"]), found["total"]
            if total > read:
                note = (
                    f"only the newest {read:,} of {total:,} decodes{where} are on the map. {advice}"
                )
            elif in_view:
                note = f"of {whole:,} decodes with a place, the {total:,} in view are on the map."
            else:
                return found, False, []
            return found, in_view, [f"Busy window: {note}"]

        def traffic(
            self,
            window: float,
            until: float | None,
            layers: set[str],
            boxes: bool = False,
            area: places.Area | None = None,
        ) -> dict:
            now = time.time()
            live = until is None
            until = now if until is None else min(float(until), now)
            window = max(60.0, min(float(window), MAX_WINDOW_S))
            since = until - window
            here = home() or (DEMO_HOME if demo() else None)
            notes: list[str] = []
            rows: list[dict] = []
            kinds = [k for k in STORE_KINDS if _layer(k) in layers]
            store = getattr(manager, "message_store", None)
            truncated = in_view = False
            if store is None:
                notes.append(
                    "The message store is off, so there is no history: live aircraft only."
                )
            elif kinds:
                # Store end times are exclusive. Include this clock tick in a live
                # view without moving the reported window or admitting future rows.
                end = math.nextafter(now, math.inf) if live else until
                asked = {"kind": ",".join(kinds), "since": since, "until": end}
                res, in_view, notes = self._stored(store, asked, area)
                rows = res["items"]
                truncated = res["total"] > len(rows)
            if "adsb" in layers and until >= now - 5:
                rows += live_aircraft(adsb_paths(manager), now)
            if demo():
                rows += [r for r in demo_rows(here, since, until) if _layer(r["kind"]) in layers]
            fleet = getattr(manager, "fleet", None)
            if boxes and live and fleet is not None:
                rows += [
                    r for r in fleet.places() if r["time"] >= since and _layer(r["kind"]) in layers
                ]
            tracks = build_tracks(rows, here, now)
            out: dict[str, Any] = {
                "time": now,
                "since": since,
                "until": until,
                "window": window,
                "home": {"lat": here[0], "lon": here[1]} if here else None,
                "demo": demo(),
                "units": regions.units(manager.config),
                "truncated": truncated,
                "area": {k: getattr(area, k) for k in ("south", "west", "north", "east")}
                if in_view
                else None,
                "layers": {
                    k: tracks.get(k, []) for k in LAYERS if k in layers and k not in SQUARE_LAYERS
                },
                "notes": notes,
            }
            if "wspr" in layers:
                out["layers"]["wspr"] = self._from_box(self._wspr(since, until), here)
            if "ft8" in layers:
                out["layers"]["ft8"] = self._from_box(self._ft8(since, until, notes), here)
            return out

        @staticmethod
        def _from_box(spots: list[dict], here) -> list[dict]:
            if here:
                for s in spots:
                    s["km"] = round(distance_km(here, (s["lat"], s["lon"])))
                    s["bearing"] = round(bearing_deg(here, (s["lat"], s["lon"])))
            return spots

        def _ft8(self, since: float, until: float, notes: list[str]) -> list[dict]:
            if demo():
                return ft8_spots(_demo_ft8(until), since, until)
            return ft8_log_spots(ft8_log, since, until, notes) + self._ham(since, until, False)

        def _ham(self, since: float, until: float, wspr: bool) -> list[dict]:
            store = getattr(manager, "message_store", None)
            return ham_spots(store.rows("ham", since, until=until), wspr) if store else []

        def _wspr(self, since: float, until: float) -> list[dict]:
            if demo():
                return wspr_spots(_demo_wspr(until), since, until, _wspr_reader())
            return wspr_log_spots(wspr_log, since, until) + self._ham(since, until, True)

        def satellites(self) -> dict:
            now = time.time()
            here = home() or (DEMO_HOME if demo() else None)
            try:
                view = satellite_view(self.orbits, now, here)
            except Exception as exc:  # sgp4 missing
                return {"time": now, "satellites": [], "errors": [str(exc)]}
            return {
                "time": now,
                "satellites": view,
                "wanted": satellite_names(),
                "errors": self.sat_errors[-5:],
            }

        def routes(self, app):
            from fastapi import HTTPException, Query
            from fastapi.responses import FileResponse

            from .web import STATIC

            @app.get("/map", include_in_schema=False)
            def map_page():
                return FileResponse(STATIC / "map.html")

            def extras() -> dict:
                # Layers other features serve, asked for only when they exist
                # (a 404 would be an error in the browser's console).
                paths = {getattr(r, "path", "") for r in app.routes}
                fleet = getattr(manager, "fleet", None)
                return {
                    "fleet": fleet is not None and fleet.others(),
                    "survey": "/api/survey/layer" in paths,
                    "adsbrange": "/api/adsb/compare" in paths,
                    "online": "/api/adsb/online" in paths,
                    "reception": "/api/reception/layer" in paths,
                    "fox": "/api/fox/layer" in paths,
                    "digital": "/api/map/digital" in paths,
                }

            @app.get("/api/map/traffic")
            def traffic(
                window: float = Query(3600, allow_inf_nan=False),
                until: float | None = Query(None, allow_inf_nan=False),
                layers: str | None = None,
                boxes: bool = False,
                area: str | None = None,
            ):
                try:
                    view = places.read_area(inside=area)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None
                found = self.traffic(window, until, _parse_layers(layers), boxes, view)
                return {**found, "extras": extras()}

            @app.get("/api/map/satellites")
            def satellites():
                return self.satellites()

    return TrafficMap()


def _demo_wspr(until: float) -> list[str]:
    """A few ALL_WSPR.TXT lines from the last hour, for demo mode."""
    calls = (
        ("G4ABC", "IO91", -18),
        ("EA8XYZ", "IL18", -24),
        ("K1JT", "FN20", -27),
        ("OH6XX", "KP22", -12),
        ("VK2AB", "QF56", -29),
        ("DL1ZZ", "JO62", -8),
    )
    out = []
    for i in range(30):
        t = until - 120 * (i + 1)
        call, loc, snr = calls[i % len(calls)]
        stamp = datetime.fromtimestamp(t - t % 120, UTC).strftime("%y%m%d %H%M")
        out.append(f"{stamp} {snr:4d}   0.2 {14.0971 + i * 0.000005:11.6f} 0  {call} {loc} 37")
    return out


def _demo_ft8(until: float) -> list[str]:
    """A few lines of WSJT-X's ALL.TXT from the last 20 minutes, for demo mode."""
    calls = (
        ("I2ABC", "JN45", -3),
        ("F5XYZ", "JN18", -7),
        ("SP9AAA", "KO00", -11),
        ("EA3BBB", "JN11", -5),
        ("SM0CCC", "JO89", -14),
        ("W3DDD", "FM19", -19),
        ("JA1EEE", "PM95", -22),
        ("LZ1FFF", "KN22", -9),
    )
    out = []
    for i in range(80):
        t = until - 15 * (i + 1)
        call, square, snr = calls[i % len(calls)]
        stamp = datetime.fromtimestamp(t - t % 15, UTC).strftime("%y%m%d_%H%M%S")
        text = f"CQ {call} {square}" if i % 3 else f"HB9XYZ {call} {snr:+03d}"
        out.append(f"{stamp}    14.074 Rx FT8 {snr:6d}  0.2 {600 + 31 * i:4d} {text}")
    return out[::-1]


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--ft8-log",
        default=str(FT8_LOG),
        help="ALL.TXT of WSJT-X or JTDX, or its folder: FT8 and FT4 spots on the Map page",
    )

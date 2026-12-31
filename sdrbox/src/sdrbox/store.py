"""Decoded-message store: every decode in SQLite, searchable from the API.

Each message a decoder prints is classified (adsb, ais, aprs, pager, ism,
acars, ham, other), its key fields go into indexed columns and the whole message is
kept as JSON. Text search uses SQLite FTS5 when the library has it and
falls back to LIKE. readsb and dump1090 write aircraft.json files rather
than printing lines, so a poller reads those; Direwolf and multimon-ng
print text, which small parsers here turn into messages.

The messages of paired boxes (fleetlog.py) are in a table of their own. Every
question here is about what this box received itself, unless it names a `box`:
a reader that knows nothing of other boxes never counts theirs as its own, and
nor does an older sdrbox that opens the file.
"""

from __future__ import annotations

import contextlib
import csv
import hashlib
import heapq
import io
import itertools
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import access, aprsparse, clocks, logroom, places, safejson, silence, storecare
from .extensions import Extension
from .fileio import FileBoundaryError, read_json_object, read_only_uri
from .paths import native
from .positions import adsc_frame, adsc_sender, heard_direct

DEFAULT_DB = native("/var/lib/sdrbox/messages.db")
KINDS = ("adsb", "ais", "aprs", "pager", "ism", "acars", "ham", "other")
NO_CALLS = "no-calls"  # among the kinds asked for: leave recorded calls out (access.py)
DECODER_KIND = {
    "readsb": "adsb",
    "dump1090": "adsb",
    "rtl_433": "ism",
    "direwolf": "aprs",
    "multimon": "pager",
    "ais-catcher": "ais",
    "aiscatcher": "ais",
    "ais": "ais",
    "acarsdec": "acars",
    "acars": "acars",
}
ADSB_DECODERS = ("readsb", "dump1090")
MAX_LIMIT = 1000
CSV_PIECE = 1 << 16  # characters
MAX_EXPORT = 100_000
MAX_MATERIALIZED = 25_000
MAX_PANEL_ROWS = 50_000
READERS = 4  # searches and panels that may read the file at the same time
NEWEST_ROWS = 20_000  # a text search looks here first: enough for any common word
AIRCRAFT_JSON_MAX_BYTES = 8 << 20

# Messages of other boxes (fleetlog.py), beside this box's own.
ALL_BOXES = "*"  # `box` of a search: this box and every other one
MAX_BOX_BYTES = 500_000_000  # all of them together; the oldest of the fullest box go first
# What a message takes on disk, measured: its details once, its text up to four times
# (the row, the copy in the search index and the words there), columns, indexes and place.
BOX_ROW_BYTES = 175
BOX_TEXT_TIMES = 4
BOX_MERGE_PAGES = 1000  # of the search index put in order after a deletion, at most
BOX_TRIM_ROWS = 500  # deleted in one go, so that a decoder never waits long to store
RESUME_BEFORE = 3600.0  # after a new or restored database: looked at again from this long before
OUT_OF_ORDER = 600.0  # an aircraft is stored up to a minute late: no sign of another database
MAX_FOLLOWED_DATA = 32 << 10  # longer details of a message are not handed to another box
ROOM_SAMPLES = 200  # messages looked at to tell how long they are
BUSY_WAIT = 5.0  # seconds a write waits while another program writes to the file
# Decodes that wait in memory while another program holds the database for longer.
MAX_WAITING = 20_000
MAX_WAITING_BYTES = 16 << 20
WAITING_STEP = 500  # of them in one transaction
LOST_SHOWN = 3600.0  # seconds for which the health check tells of decodes that were lost
# What a message takes: its text is in the row, in the search index and there as words.
ROW_ROOM = "175 + 4 * length(text) + length(data)"
DEAD_WORDS = "dead_words"  # in store_meta: deleted messages whose words are in the index
DELETED_TO = "deleted_to"  # in store_meta: when the newest deleted own message came in
MAX_EXAMINED = 5000  # rows looked at for one page, replayed recordings included
OWN_COLUMNS = "m.id, m.ts, m.station, m.kind, m.ident, m.label, m.data, m.run_id, '' AS box"
BOX_COLUMNS = "m.id, m.ts, m.station, m.kind, m.ident, m.label, m.data, NULL AS run_id, m.box"


# -- classification -------------------------------------------------------


def _s(v: Any) -> str | None:
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def classify(data: dict, decoder: str | None = None) -> tuple[str, str | None, str | None]:
    """(kind, ident, label) for a decoded message.

    ident is the thing that sent it (ICAO hex, MMSI, callsign, pager
    address, sensor id) and label its human name or text (flight, ship
    name, APRS comment, page text, sensor model).
    """
    if data.get("type") == "radiosonde":  # sdrdsp invent live radiosonde
        return "other", _s(data.get("serial")), _s(data.get("model"))
    if data.get("type") == "ham_spot":  # FT8, WSPR and the like, from OpenWebRX+ (mqtt.py)
        said = (data.get("mode"), data.get("locator"), data.get("text"))
        return "ham", _s(data.get("callsign")), " ".join(str(x) for x in said if x)
    if data.get("event") == "call" and data.get("system"):  # sdrdsp calls live
        hz = data.get("frequency_hz")
        where = f"{hz / 1e6:.5f} MHz" if isinstance(hz, int | float) else ""
        text = data.get("kind") == "text"
        what = f"text message {where}" if text else f"call {where}, {data.get('seconds')} s"
        return "other", None, f"{_s(data['system'])} {what}"
    kind = DECODER_KIND.get(decoder or "")
    # An imported acarsdec record can include an ICAO address. That does
    # not make its relayed position an ADS-B observation.
    if kind is None and "libacars" in data and adsc_frame(data) is not None:
        kind = "acars"
    # VDL2 and HFDL also carry other protocols and messages from ground sites.
    if (
        kind in (None, "acars")
        and ("vdl2" in data or "hfdl" in data or "acars" in data)
        and (frame := adsc_frame(data)) is not None
    ):
        return "acars", *adsc_sender(frame)
    if kind is None:
        if "mmsi" in data:
            kind = "ais"
        elif (
            "label" in data
            and "model" not in data
            and ("tail" in data or "flight" in data or "text" in data)
        ):  # before adsb: such a message can name the ICAO address too
            kind = "acars"
        elif "hex" in data or "icao" in data:
            kind = "adsb"
        elif "model" in data:
            kind = "ism"
        elif "address" in data and ("message" in data or "protocol" in data):
            kind = "pager"
        elif ("src" in data or "from" in data) and ("info" in data or "path" in data):
            kind = "aprs"
        else:
            kind = "other"
    if kind == "adsb":
        ident = _s(data.get("hex") or data.get("icao"))
        return kind, ident.lower() if ident else None, _s(data.get("flight"))
    if kind == "ais":
        return kind, _s(data.get("mmsi")), _s(data.get("shipname") or data.get("name"))
    if kind == "aprs":
        return (
            kind,
            _s(data.get("src") or data.get("from")),
            _s(data.get("comment") or data.get("info")),
        )
    if kind == "acars":
        tail = _s(data.get("tail"))
        ident = tail.lstrip(".") if tail else _s(data.get("flight") or data.get("icao"))
        return kind, ident, _s(data.get("text") or data.get("flight"))
    if kind == "pager":
        return kind, _s(data.get("address")), _s(data.get("message"))
    if kind == "ism":
        return (
            kind,
            _s(data.get("id") if "id" in data else data.get("channel")),
            _s(data.get("model")),
        )
    return kind, None, None


def _search_text(station: str, kind: str, data: dict) -> str:
    parts = [station, kind]
    for k, v in data.items():
        if isinstance(v, str | int | float) and not isinstance(v, bool):
            parts.append(f"{k} {v}")
    return " ".join(parts)


# -- text decoders --------------------------------------------------------

_DIREWOLF = re.compile(
    r"^(?:\[[\d.]+\]\s*)?(?P<src>[A-Za-z0-9]{1,6}(?:-[A-Za-z0-9]{1,2})?)>"
    r"(?P<dst>[A-Za-z0-9-]+)(?P<path>(?:,[A-Za-z0-9*-]+)*):(?P<info>.*)$"
)
# multimon-ng lines start with its mode name, after an optional --label and
# --timestamp prefix ("2026-12-18 21:10:04: POCSAG1200: Address: ...").
_MM_START = re.compile(
    r"(POCSAG\d+: |FLEX_NEXT\||FLEX\||FLEX: |(?:ZVEI[123]|DZVEI|PZVEI|EEA|EIA|CCIR): ?[0-9A-F])"
)
_POCSAG = re.compile(
    r"^(?P<protocol>POCSAG\d+):\s+Address:\s*(?P<address>\d+|-)\s+Function:\s*(?P<function>\d+|-)"
    r"\s*(?:Certainty:\s*-?\d+\s+)?(?:(?P<type>Alpha|Numeric|Skyper):(?P<message>.*))?$"
)
# The padding multimon-ng puts after "Alpha:", "Numeric:" and "Skyper:".
_POCSAG_PAD = {"alpha": 3, "numeric": 1, "skyper": 2}
_TRAILING_FILL = re.compile(r"(?:<(?:NUL|EOT|ETX)>)+$")
_FLEX_SPEED = re.compile(
    r"^(?P<baud>\d{3,4})/(?P<levels>\d)(?:/(?P<frag>[A-Z]))?(?:/(?P<phase>[A-D]))?$"
)
_FLEX_COLON = re.compile(
    r"^FLEX:\s+(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\s+)?(?P<speed>\d{3,4}/\d(?:/[A-Z])*)\s+"
    r"(?P<cf>\d+\.\d+)\s+\[(?P<cap>[\d ]+)\]\s+(?P<type>[A-Z]{3})(?: (?P<message>.*))?$"
)
_FLEX_TYPES = {
    "ALN": "alpha",
    "NUM": "numeric",
    "SNUM": "numeric",
    "NNUM": "numeric",
    "TON": "tone",
    "BIN": "binary",
    "HEX": "binary",
    "UNK": "unknown",
}
_SELCALL = re.compile(
    r"^(?P<protocol>ZVEI[123]|DZVEI|PZVEI|EEA|EIA|CCIR):\s*(?P<tones>[0-9A-F]+)\s*$"
)


def parse_direwolf(line: str) -> dict | None:
    """An APRS frame as Direwolf prints it: [0.3] SRC>DST,PATH:info"""
    m = _DIREWOLF.match(line.strip())
    if not m:
        return None
    out: dict[str, Any] = {
        "src": m["src"].upper(),
        "dst": m["dst"].upper(),
        "path": [p for p in m["path"].split(",") if p],
        "info": m["info"],
    }
    # Every position format (aprsparse.py, shared with sdrdsp), not just plain.
    pos = aprsparse.parse(out["src"], out["dst"], out["path"], out["info"])
    if "lat" in pos:
        out["lat"], out["lon"] = round(pos["lat"], 5), round(pos["lon"], 5)
    return out


def _flex_speed(text: str) -> dict:
    m = _FLEX_SPEED.match(text.strip())
    if not m:
        return {}
    out: dict[str, Any] = {"protocol": f"FLEX{m['baud']}", "levels": int(m["levels"])}
    if m["phase"] or (m["frag"] and not m["phase"] and len(text.split("/")) == 3):
        out["phase"] = m["phase"] or m["frag"]
    return out


def _flex_type(tag: str, info: str = "") -> str:
    tag = tag.strip()
    if tag == "SMSG":  # FLEX_NEXT short message: "K.TON" or "K.NUM" in the next field
        return "tone" if info.endswith("TON") else "numeric"
    if tag.startswith("SEC:"):
        return "secure"
    if tag.startswith(("OPR/", "SYS:")):
        return "system"
    return _FLEX_TYPES.get(tag, tag.lower())


def _capcodes(field: str) -> list[int]:
    return [int(c) for c in field.strip("[] ").split() if c.isdigit()]


def _flex_page(head: dict, caps: list[int], kind: str, message: str) -> dict | None:
    if not caps or not head:
        return None
    out = {**head, "address": caps[0], "type": kind, "message": message.rstrip()}
    if len(caps) > 1:
        out["capcodes"] = caps  # a group page: every member capcode
    return out


def _parse_flex(line: str) -> dict | None:
    """Every FLEX line multimon-ng prints (FLEX and FLEX_NEXT, with or without time)."""
    if line.startswith("FLEX: "):
        m = _FLEX_COLON.match(line)
        if not m:
            return None
        head = _flex_speed(m["speed"])
        return _flex_page(head, _capcodes(m["cap"]), _flex_type(m["type"]), m["message"] or "")
    parts = line.split("|")
    if parts[0] == "FLEX_NEXT":
        # FLEX_NEXT|time|1600/2|07.120.A|capcodes|addr|type|fragment|message
        if len(parts) < 8 or parts[6] == "FLEXTIME":  # the network's clock, not a page
            return None
        head = _flex_speed(parts[2])
        if head:
            head["phase"] = parts[3].rsplit(".", 1)[-1]
        kind = _flex_type(parts[6], parts[7])
        if "PARTIAL" in parts[7]:
            head = {**head, "partial": True}
        return _flex_page(head, _capcodes(parts[4]), kind, "|".join(parts[8:]))
    # FLEX|[time|]1600/2/K/A|07.120|capcode[ capcode ...]|ALN|message
    # FLEX|1600/2/A|07.120|[capcode]|NUM 0123
    i = 2 if len(parts) > 1 and re.match(r"\d{4}-\d\d-\d\d", parts[1]) else 1
    if len(parts) < i + 4:
        return None
    head = _flex_speed(parts[i])
    caps = _capcodes(parts[i + 2])
    rest = parts[i + 3 :]
    tag, _, first = rest[0].partition(" ")
    message = "|".join(rest[1:]) if not first and len(rest) > 1 else "|".join([first, *rest[1:]])
    return _flex_page(head, caps, _flex_type(tag), message)


def expand_selcall(tones: str) -> str:
    """5-tone digits as sent: "E" repeats the digit before it (1E345 is 11345)."""
    out = []
    for t in tones:
        out.append(out[-1] if t == "E" and out else t)
    return "".join(out)


def parse_multimon(line: str) -> dict | None:
    """A POCSAG, FLEX, FLEX_NEXT or 5-tone (ZVEI, CCIR, EEA ...) line from multimon-ng."""
    start = _MM_START.search(line)
    if not start:
        return None
    line = line[start.start() :].strip()
    m = _POCSAG.match(line)
    if m:
        out: dict[str, Any] = {
            "protocol": m["protocol"],
            "address": int(m["address"]) if m["address"] != "-" else None,
            "function": int(m["function"]) if m["function"] != "-" else None,
        }
        if m["type"]:
            kind = m["type"].lower()
            msg = m["message"]
            pad = _POCSAG_PAD[kind]
            msg = msg[pad:] if msg[:pad] == " " * pad else msg.lstrip(" ")
            out["type"] = kind
            out["message"] = _TRAILING_FILL.sub("", msg.rstrip())
        return out
    if line.startswith("FLEX"):
        return _parse_flex(line)
    m = _SELCALL.match(line)
    if m:
        return {
            "protocol": m["protocol"],
            "address": expand_selcall(m["tones"]),
            "tones": m["tones"],
            "type": "tone",
            "message": "",
        }
    return None


# sdrdsp rx --meter emits one diagnostic per second on stderr, alongside
# multimon-ng's lines. This is a snapshot of the filtered channel, not RSSI
# for a particular address. Several pages can share the same reading.
_CHANNEL_LEVEL = re.compile(r"level +(-?[0-9]{1,3}\.[0-9]) dBFS")
CHANNEL_LEVEL_TTL_S = 1.5


class MultimonLines:
    """Live multimon-ng with at most one recent channel reading per run."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._reading: tuple[float, float] | None = None

    def __call__(self, line: str) -> dict | None:
        text = line.strip()
        if text.startswith("level "):
            self._reading = None
            m = _CHANNEL_LEVEL.fullmatch(text)
            if m and (value := float(m[1])) > -200:  # sdrdsp's zero-power floor
                self._reading = self.clock(), value
                return None
        page = parse_multimon(line)
        if page is None:
            return None
        page["channel_dbfs"] = None
        if self._reading is not None:
            when, value = self._reading
            age = self.clock() - when
            if 0 <= age <= CHANNEL_LEVEL_TTL_S:
                page.update(channel_dbfs=value, channel_age_s=round(age, 3))
            else:
                self._reading = None
        return page


# Dire Wolf prints how loud each frame was on the line just before it:
#   HB9XYZ-9 audio level = 45(12/10)   [NONE]   ___|||||
#   Digipeater WIDE2 (probably HB9AA-2) audio level = 28(10/6)   [SINGLE]   __|||
# (heard: who was actually received; mark/space: the two tones; [..]: bits
# Dire Wolf had to fix). The scale is Dire Wolf's own, about 50 is ideal.
_DW_LEVEL = re.compile(
    r"^(?:\[[\d.]+\]\s*)?(?:Digipeater )?(?P<heard>[A-Za-z0-9-]{1,10})"
    r"(?: \(probably (?P<probably>[A-Za-z0-9-]{1,10})\))? audio level = (?P<level>[0-9]{1,3})"
    r"(?:\((?P<mark>[+-]?[0-9]{1,3})/(?P<space>[+-]?[0-9]{1,3})\))?"
    r"(?:\s+\[(?P<fix>[^\]]{1,16})\])?(?=\s|$)"
)
DIREWOLF_LEVEL_TTL_S = 2.0  # a level line goes with a frame printed this soon after


class DirewolfLines:
    """Dire Wolf's frames (parse_direwolf), each with the audio level printed before it.

    One instance per station: it keeps only the last level line, for at most
    DIREWOLF_LEVEL_TTL_S, and hands it to the next frame (APRS half of #113)."""

    def __init__(self, ttl: float = DIREWOLF_LEVEL_TTL_S, clock=time.monotonic):
        self.ttl, self.clock = ttl, clock
        self._pending: tuple[float, dict] | None = None

    def __call__(self, line: str) -> dict | None:
        m = _DW_LEVEL.match(line.strip())
        if m:
            level: dict[str, Any] = {"audio_level": int(m["level"]), "heard": m["heard"].upper()}
            if m["probably"]:
                level["heard"] = m["probably"].upper()  # a WIDEn-N digipeater: its last hop
            if m["mark"] is not None:
                level["audio_mark"], level["audio_space"] = int(m["mark"]), int(m["space"])
            if m["fix"]:
                level["fixed"] = m["fix"].strip()
            self._pending = (self.clock(), level)
            return None
        frame = parse_direwolf(line)
        if frame is None:
            # Above 110 and below 5 Dire Wolf prints advice between the level and
            # its frame: one line up to 1.7, three since 1.8. Only a frame uses
            # the level up; the time and the callsign keep it off a wrong one.
            if " audio level = " in line:
                self._pending = None  # a newer level, but one we cannot read
            return None
        pending, self._pending = self._pending, None
        if pending and 0 <= self.clock() - pending[0] <= self.ttl:
            heard = pending[1]["heard"]
            if heard == frame["src"] or any(p.rstrip("*").upper() == heard for p in frame["path"]):
                frame.update(pending[1])
        return frame


TEXT_PARSERS = {"direwolf": parse_direwolf, "multimon": parse_multimon}
# Decoders whose lines need a little memory (one parser per station or run).
LINE_PARSERS = {"direwolf": DirewolfLines}


def line_parser(decoder: str | None, *, live: bool = False):
    """A parser for one station's (or one replay's) lines, or None."""
    if live and decoder == "multimon":
        return MultimonLines()
    factory = LINE_PARSERS.get(decoder or "")
    return factory() if factory else TEXT_PARSERS.get(decoder or "")


# -- times ----------------------------------------------------------------

_REL = re.compile(r"^(\d+(?:\.\d+)?)\s*([smhd])$")


def parse_time(value: str | float | None, now: float | None = None) -> float | None:
    """Epoch seconds from a number, an ISO 8601 time, or "15m"/"2h"/"7d" ago."""
    if value is None or value == "":
        return None
    if isinstance(value, int | float) and not isinstance(value, bool):
        if not math.isfinite(value):
            raise ValueError(f"bad time {value!r}")
        return float(value)
    v = str(value).strip()
    with contextlib.suppress(ValueError):
        f = float(v)
        if math.isfinite(f):
            return f
    m = _REL.match(v)
    if m:
        mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}[m[2]]
        return (time.time() if now is None else now) - float(m[1]) * mult
    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"bad time {value!r}: use epoch seconds, ISO 8601 or 15m/2h/7d") from None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# -- the store ------------------------------------------------------------


def is_busy(exc: BaseException) -> bool:
    """Whether another program holds the database: the same write works a little later."""
    code = getattr(exc, "sqlite_errorcode", None)
    if not isinstance(exc, sqlite3.OperationalError) or code is None:
        return False
    return code & 0xFF in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def _not_ours_to_write(exc: sqlite3.OperationalError) -> bool:
    """Whether the file belongs to another user, who may let us read it all the same."""
    code = getattr(exc, "sqlite_errorcode", None) or 0
    return code & 0xFF in (sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN)


class Unreadable(PermissionError):
    """The message log cannot be opened, with a sentence for the user."""


def open_to_read(path: str | Path) -> Store | None:
    """The database for a command that only looks things up; None when there is none yet.

    An installed box keeps it for its own user (`sdr`), and the group plugdev may read it.
    So a user of the box looks at it without sudo, also while the box writes to it."""
    path = Path(path)
    try:
        path.stat()  # exists() says "no" from Python 3.14 on when the folder is closed to us
        try:
            return Store(path)
        except sqlite3.OperationalError as exc:
            if not _not_ours_to_write(exc):
                raise
            return Store(path, read_only=True)
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (sqlite3.DatabaseError, OSError) as exc:
        why = exc.strerror if isinstance(exc, OSError) else exc
        # Only the service repairs it: it knows whether somebody else writes there.
        more = " (docs/troubleshooting.md)" if storecare.is_damaged(exc) else ""
        raise Unreadable(f"cannot read the message log {path}: {why}{more}") from exc


class Store:
    """Thread-safe SQLite message store (WAL).

    One connection and one lock for writing. Reads have connections of their
    own: a search through a month of messages takes a second or two, and the
    decoders and the live status must not wait for it.
    """

    def __init__(
        self, path: str | Path = DEFAULT_DB, fts: bool | None = None, *, read_only: bool = False
    ):
        """read_only: only look at a database that is there, and change nothing in it."""
        self.path = str(path)
        self._uri = read_only_uri(self.path) if read_only else None
        self._lock = threading.Lock()
        self._want_fts = fts
        self.box_bytes = MAX_BOX_BYTES
        self.box_days = 0.0  # how old a message may be here; 0: any age (StoreExtension)
        self._count: tuple[int, int] | None = None  # (data version, messages)
        self._idle: list[sqlite3.Connection] = []  # guarded by _idle_lock, as is _closed
        self._idle_lock = threading.Lock()
        self._readers = threading.BoundedSemaphore(READERS)
        self._closed = False
        self._files = 0  # grows with every file opened: connections to an old one go
        # What SQLite said when it found the file damaged (storecare.py repairs it).
        self.damage: str | None = None
        if not read_only:
            self._db, self._wal, self.fts = self._open(self.path)
            return
        self._db = self._connect(self.path, BUSY_WAIT)
        try:
            self._wal = True  # every read on a connection of its own
            self.fts = self._want_fts is not False and self._has_fts(self._db)
        except BaseException:
            self._db.close()
            raise

    # -- the file --------------------------------------------------------
    def _connect(self, path: str, timeout: float = 5.0) -> sqlite3.Connection:
        db = sqlite3.connect(
            self._uri or path,
            timeout=timeout,
            check_same_thread=False,
            isolation_level=None,
            uri=self._uri is not None,
        )
        db.row_factory = sqlite3.Row
        places.functions(db)
        return db

    @staticmethod
    def _has_fts(db: sqlite3.Connection) -> bool:
        """Whether both search tables are in the file and this SQLite can read them."""
        try:
            for table in ("messages_fts", "box_messages_fts"):
                db.execute(f"SELECT rowid FROM {table} LIMIT 1").fetchone()
        except sqlite3.OperationalError as exc:
            if _not_ours_to_write(exc):
                raise
            return False
        return True

    def _open(self, path: str) -> tuple[sqlite3.Connection, bool, bool]:
        """A connection to write with, whether readers can work beside it, and whether
        it has a search index."""
        if path != storecare.MEMORY:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        db = self._connect(path, BUSY_WAIT)
        try:
            # Two processes opening a new database at once (the service and a
            # `sdrbox messages` export) race to switch it to WAL, and SQLite
            # answers "database is locked" at once instead of waiting.
            for attempt in range(50):
                try:
                    return db, *self._setup(db, path)
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc) or attempt == 49:
                        raise
                    time.sleep(0.05 + 0.01 * attempt)
        except BaseException:
            db.close()
            raise

    def open_file(self, path: str) -> None:
        """Go on with the database at `path`. Messages kept in memory move there. If it
        cannot be opened, or they cannot be written, this one stays."""
        with self._lock:
            db, wal, fts = self._open(path)
            try:
                if self.path == storecare.MEMORY and self._db is not None:
                    self._move(self._db, db, fts)
            except BaseException:
                db.close()
                raise
            old, self._db = self._db, db
            self.path, self._wal, self.fts = path, wal, fts
            self._count, self.damage = None, None
            if old is not None:
                old.close()
        self._forget_readers()

    @staticmethod
    def _move(old: sqlite3.Connection, new: sqlite3.Connection, fts: bool) -> None:
        # Without their runs: those are numbered anew in each database.
        new.execute("BEGIN IMMEDIATE")
        for row in old.execute(
            "SELECT ts, station, kind, ident, label, text, data FROM messages ORDER BY id"
        ):
            Store._insert(new, (*row, None), fts)
        new.execute("COMMIT")

    def shut(self) -> None:
        """Let go of the file, so that it can be moved. Until `open_file`, reading and
        writing fail as they do with a file that is not there."""
        with self._lock:
            if self._db is not None:
                self._db.close()
            self._db = None
        self._forget_readers()

    def _forget_readers(self) -> None:
        with self._idle_lock:
            self._files += 1
            while self._idle:
                self._idle.pop().close()

    @contextlib.contextmanager
    def _noticing(self) -> Iterator[None]:
        """Remember that the file is damaged, whoever comes across it."""
        try:
            yield
        except sqlite3.DatabaseError as exc:
            if storecare.is_damaged(exc):
                self.damage = str(exc)
            raise

    def _writer(self) -> sqlite3.Connection:
        """The connection to write with; under _lock."""
        if self._db is None:
            gone = sqlite3.OperationalError("the message log is being repaired")
            gone.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
            raise gone
        return self._db

    @staticmethod
    def _use_wal(db: sqlite3.Connection) -> bool:
        return db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"

    def _setup(self, db: sqlite3.Connection, path: str) -> tuple[bool, bool]:
        wal = False
        if path != storecare.MEMORY:
            # Readers and the writer can work side by side then.
            wal = self._use_wal(db)
            db.execute("PRAGMA synchronous=NORMAL")
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY,
                ts REAL NOT NULL,
                station TEXT NOT NULL,
                kind TEXT NOT NULL,
                ident TEXT,
                label TEXT,
                text TEXT NOT NULL,
                data TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS messages_ts ON messages(ts);
            CREATE INDEX IF NOT EXISTS messages_kind_ts ON messages(kind, ts);
            CREATE INDEX IF NOT EXISTS messages_station_ts ON messages(station, ts);
            CREATE INDEX IF NOT EXISTS messages_ident ON messages(ident);
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY,
                kind TEXT NOT NULL,          -- live | replay
                station TEXT NOT NULL,
                source TEXT NOT NULL,        -- radio (driver:serial) or recording path
                started REAL NOT NULL,
                ended REAL,
                state TEXT NOT NULL,         -- running | done | failed | stopped
                meta TEXT NOT NULL,          -- station settings, radio, machine, versions
                stats TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS runs_station ON runs(station, started);
            CREATE TABLE IF NOT EXISTS store_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS box_log (
                box TEXT PRIMARY KEY,        -- a paired box, by its name here
                source TEXT NOT NULL,        -- its database, and the last row taken from it
                after_id INTEGER NOT NULL,
                after_ts REAL,
                messages INTEGER NOT NULL DEFAULT 0,
                bytes INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS box_messages (
                id INTEGER PRIMARY KEY,
                box TEXT NOT NULL,
                ts REAL NOT NULL,            -- as that box gave it
                station TEXT NOT NULL,
                kind TEXT NOT NULL,
                ident TEXT,
                label TEXT,
                text TEXT NOT NULL,
                data TEXT NOT NULL,
                size INTEGER NOT NULL,
                mark BLOB NOT NULL           -- digest of what it says: the same one comes in once
            );
            CREATE UNIQUE INDEX IF NOT EXISTS box_messages_once ON box_messages(box, ts, mark);
            CREATE INDEX IF NOT EXISTS box_messages_ts ON box_messages(ts);
            CREATE INDEX IF NOT EXISTS box_messages_ident ON box_messages(ident);
            """
        )
        if not self._identity(db):
            db.execute(
                "INSERT OR IGNORE INTO store_meta VALUES ('identity', ?)", (secrets.token_hex(8),)
            )
        cols = {r[1] for r in db.execute("PRAGMA table_info(messages)")}
        if "run_id" not in cols:  # databases from sdrbox 0.4 and older
            try:
                db.execute("ALTER TABLE messages ADD COLUMN run_id INTEGER")
            except sqlite3.OperationalError as exc:  # another process just added it
                if "duplicate column" not in str(exc):
                    raise
        db.execute("CREATE INDEX IF NOT EXISTS messages_run ON messages(run_id, ts)")
        places.setup(db)
        return wal, self._setup_fts(db) if self._want_fts is not False else False

    @staticmethod
    def _setup_fts(db: sqlite3.Connection) -> bool:
        try:
            for table in ("messages_fts", "box_messages_fts"):
                db.execute(
                    f"CREATE VIRTUAL TABLE IF NOT EXISTS {table}"
                    " USING fts5(text, tokenize='unicode61')"
                )
        except sqlite3.OperationalError as exc:
            if "no such module" not in str(exc):  # a full disk says nothing about SQLite
                raise
            return False
        return True

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
        with self._idle_lock:
            self._closed = True
            while self._idle:
                self._idle.pop().close()

    @contextlib.contextmanager
    def _reading(self) -> Iterator[sqlite3.Connection]:
        """A connection to read from; every statement on it sees the same moment."""
        if not self._wal:
            with self._lock, self._noticing():
                yield self._writer()
            return
        with self._readers, self._noticing():
            with self._idle_lock:
                files = self._files
                if self._closed:
                    raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
                db = self._idle.pop() if self._idle else None
            if db is None:
                db = self._connect(self.path)
                db.execute("PRAGMA query_only=ON")
            keep = False
            try:
                db.execute("BEGIN")
                yield db
                db.execute("COMMIT")
                keep = True
            finally:
                # After an error nothing is known about the connection: a new one next time.
                with self._idle_lock:
                    if keep and not self._closed and files == self._files:
                        self._idle.append(db)
                    else:
                        db.close()

    # -- writing ---------------------------------------------------------
    @contextlib.contextmanager
    def writing(self) -> Iterator[sqlite3.Connection]:
        """One transaction, kept whole or not at all. Work out first what is to be
        written: other threads and programs that write wait until this ends.

        IMMEDIATE takes the turn to write at once. A transaction that reads before it
        writes would otherwise fail without any waiting when another program wrote in
        between, because it can no longer build on what it read."""
        with self._lock, self._noticing():
            db = self._writer()
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:  # left open, it would refuse every message from then on
                # A full or failing disk has ended it already, and that error counts.
                if db.in_transaction:
                    with contextlib.suppress(sqlite3.Error):
                        db.execute("ROLLBACK")
                self._count = None  # what was added to it did not happen
                raise

    def add(
        self,
        station: str,
        data: dict,
        received: float | None = None,
        decoder: str | None = None,
        run_id: int | None = None,
    ) -> int:
        return self.add_many([(station, data, received, decoder)], run_id=run_id)[0]

    def add_many(
        self,
        rows: list[tuple[str, dict, float | None, str | None]],
        run_id: int | None = None,
        patience: float = 0.0,
    ) -> list[int]:
        """Store messages, all of them or none. While another program holds the database
        it is tried again for `patience` seconds more: for work that can wait."""
        ready = []
        for station, data, received, decoder in rows:
            kind, ident, label = classify(data, decoder)
            text = _search_text(station, kind, data)
            when = time.time() if received is None else received
            saved = json.dumps(data, default=str)
            ready.append((when, station, kind, ident, label, text, saved, run_id))
        return self._patiently(lambda: self._add_ready(ready), patience)

    @staticmethod
    def _patiently(write: Callable[[], Any], patience: float) -> Any:
        end = time.monotonic() + patience
        while True:
            try:
                return write()
            except sqlite3.OperationalError as exc:
                if not is_busy(exc) or time.monotonic() >= end:
                    raise

    def _add_ready(self, ready: list[tuple]) -> list[int]:
        ids: list[int] = []
        with self.writing() as db:
            for row in ready:
                ids.append(self._insert(db, row, self.fts))
            self._counted(len(ids))
        return ids

    @staticmethod
    def _insert(db: sqlite3.Connection, row: tuple, fts: bool) -> int:
        cur = db.execute(
            "INSERT INTO messages(ts, station, kind, ident, label, text, data, run_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )
        if fts:
            db.execute(
                "INSERT INTO messages_fts(rowid, text) VALUES (?, ?)", (cur.lastrowid, row[5])
            )
        return cur.lastrowid

    def purge(self, older_than: float) -> int:
        """Delete messages received before the given epoch time, here or by another box."""
        with self.writing() as db:
            newest = "SELECT max(ts) FROM messages WHERE ts < ?"
            self._note_deleted(db.execute(newest, (older_than,)).fetchone()[0])
            if self.fts:
                db.execute(
                    "DELETE FROM messages_fts WHERE rowid IN"
                    " (SELECT id FROM messages WHERE ts < ?)",
                    (older_than,),
                )
            n = db.execute("DELETE FROM messages WHERE ts < ?", (older_than,)).rowcount
            self._counted(-n)
        return n + self._drop_of_boxes("ts < ?", (older_than,))

    def _counted(self, change: int) -> None:
        if self._count is not None:
            self._count = self._count[0], self._count[1] + change

    # -- room for this box's own messages (logroom.py) ------------------------
    def own_room(self) -> dict[str, Any]:
        """What this box's own messages take in the file (`bytes`), how many there are
        (`count`), when the oldest came in (`first`) and how many deleted ones the search
        index still holds the words of (`dead`).

        The file is measured, without the pages that deleted messages left free. The
        messages of other boxes are in it too: it is shared out by the length of the
        texts, from a sample of the own ones and one of theirs."""
        count = self.count()
        with self._reading() as db:
            pages, free, page = (
                db.execute(f"PRAGMA {name}").fetchone()[0]
                for name in ("page_count", "freelist_count", "page_size")
            )
            first = db.execute("SELECT min(ts) FROM messages").fetchone()[0]
            size = (pages - free) * page
            # Not counted by an older sdrbox: as many as it may be, so it is cleared once.
            dead = int(self._meta(db, DEAD_WORDS) or count) if self.fts else 0
            others = db.execute("SELECT sum(messages) FROM box_log").fetchone()[0] or 0
            if others > 0:
                own = count * self._mean_room(db, "messages")
                size = int(size * own / (own + others * self._mean_room(db, "box_messages")))
        return {"bytes": size, "count": count, "first": first, "dead": dead}

    @staticmethod
    def _mean_room(db, table: str) -> float:
        """What a row of `table` takes in the file, about, from a sample over all of them."""
        low, high = db.execute(
            f"SELECT (SELECT min(id) FROM {table}), (SELECT max(id) FROM {table})"
        ).fetchone()
        if low is None:
            return 0.0
        spread = {low + (high - low) * k // ROOM_SAMPLES for k in range(ROOM_SAMPLES)} | {high}
        return db.execute(
            f"SELECT avg({ROW_ROOM}) FROM {table} WHERE id IN ({','.join('?' * len(spread))})",
            (*spread,),
        ).fetchone()[0]

    def drop_oldest(self, rows: int, before: float | None = None) -> int:
        """Delete this box's oldest messages in one go, at most `rows` of them, and none
        received at `before` or later. The last one stored stays: SQLite would give its number
        to the next one, and whoever follows the log goes by the numbers."""
        with self.writing() as db:
            oldest = db.execute(
                "SELECT id, ts FROM messages WHERE ts < ? AND id < (SELECT max(id) FROM messages)"
                " ORDER BY ts, id LIMIT ?",
                (math.inf if before is None else before, rows),
            ).fetchall()
            ids = [(r["id"],) for r in oldest]
            self._note_deleted(oldest[-1]["ts"] if oldest else None)
            if self.fts:
                db.executemany("DELETE FROM messages_fts WHERE rowid = ?", ids)
            db.executemany("DELETE FROM messages WHERE id = ?", ids)
            if (dead := self._meta(db, DEAD_WORDS)) is not None:
                self._set_meta(DEAD_WORDS, str(int(dead) + len(ids)))
            self._counted(-len(ids))
        return len(ids)

    def tidy_search(self, pages: int, begin: bool = False) -> bool:
        """One step of about `pages` pages in clearing the search index of the words of
        deleted messages; False when there is nothing left to do. FTS5 only marks them as
        deleted, and the index can grow to the size of the messages with them.
        `begin` starts it, over the whole index."""
        if not self.fts:
            return False
        with self.writing() as db:
            before = db.total_changes
            db.execute(
                "INSERT INTO messages_fts(messages_fts, rank) VALUES ('merge', ?)",
                (-pages if begin else pages,),
            )
            worked = db.total_changes - before >= 2  # as the FTS5 manual says
            if begin:
                self._set_meta(DEAD_WORDS, "0")
        return worked

    def index_places(self, table: str, rows: int | None = None, new: int = 1) -> int:
        """One step in filling the index by place (places.py): how many messages it looked
        at, 0 when there is nothing left to do. They are read beside the decoders, which
        wait only while the places are written."""
        with self._reading() as db:
            step = places.look(db, table, rows, new)
        if step is None:
            return 0
        with self.writing() as db:
            places.keep(db, step)
        return step.looked

    def _note_deleted(self, newest: float | None) -> None:
        """The own messages up to `newest` go now: a run from that time is not whole."""
        if newest is not None and newest > self._deleted_to(self._writer()):
            self._set_meta(DELETED_TO, repr(newest))

    def _deleted_to(self, db) -> float:
        """When the newest message that was deleted came in."""
        kept = self._meta(db, DELETED_TO)
        return float(kept) if kept else -math.inf

    @staticmethod
    def _meta(db, key: str) -> str | None:
        found = db.execute("SELECT value FROM store_meta WHERE key = ?", (key,)).fetchone()
        return found[0] if found else None

    def meta(self, key: str) -> str | None:
        with self._reading() as db:
            return self._meta(db, key)

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._set_meta(key, value)

    def _set_meta(self, key: str, value: str) -> None:
        self._writer().execute("INSERT OR REPLACE INTO store_meta VALUES (?, ?)", (key, value))

    # -- reading ---------------------------------------------------------
    @staticmethod
    def _tokens(q: str | None) -> list[str]:
        return re.findall(r"[\w.:/-]+", q or "")

    def _where(self, q, kind, station, since, until, area=None, box=None) -> tuple[str, list]:
        """The filters on this box's own messages, or on those of another box
        (its name, or ALL_BOXES for every other one)."""
        clauses, params = [], []
        index = "box_messages_fts" if box else "messages_fts"
        if box and box != ALL_BOXES:
            clauses.append("m.box = ?")
            params.append(box)
        kinds = [k for k in str(kind or "").split(",") if k]
        if NO_CALLS in kinds:  # who called whom, without what was said (calls.py)
            kinds.remove(NO_CALLS)
            clauses.append("NOT (m.kind = 'other' AND instr(m.data, '\"event\": \"call\"'))")
        if area:  # with the kinds: it knows them without reading the messages
            clause, values = places.among(area, "box_messages" if box else "messages", kinds)
            clauses.append(clause)
            params += values
        elif kind:
            clauses.append(f"m.kind IN ({','.join('?' * len(kinds))})")
            params += kinds
        if station:
            clauses.append("m.station = ?")
            params.append(station)
        if since is not None:
            clauses.append("m.ts >= ?")
            params.append(since)
        if until is not None:
            clauses.append("m.ts < ?")
            params.append(until)
        tokens = self._tokens(q)
        if tokens and self.fts:
            clauses.append(f"m.id IN (SELECT rowid FROM {index} WHERE {index} MATCH ?)")
            params.append(self._match(tokens))
        else:
            for t in tokens:
                clauses.append("m.text LIKE ? ESCAPE '\\'")
                params.append("%" + re.sub(r"([%_\\])", r"\\\1", t) + "%")
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    @staticmethod
    def _match(tokens: list[str]) -> str:
        """The FTS5 query for messages with a word starting with each token."""
        return " ".join('"' + t.replace('"', "") + '"*' for t in tokens)

    def search(
        self,
        q: str | None = None,
        kind: str | None = None,
        station: str | None = None,
        since: float | None = None,
        until: float | None = None,
        limit: int = 100,
        offset: int = 0,
        box: str | None = None,
        area: places.Area | None = None,
    ) -> dict:
        """The newest messages that match. Without `box` only what this box received
        itself; the name of another box, or ALL_BOXES for this one and all others.

        With an `area` only those that say they came from there. While the index by place
        does not know the older messages yet, `complete_since` is the time from which on
        none is missing."""
        limit = max(0, min(int(limit), MAX_MATERIALIZED))
        offset = max(0, min(int(offset), 2**62))  # SQLite's numbers end at 2**63
        filters = (q, kind, station, since, until, area)
        if box:
            return self._search_boxes(box, filters, limit, offset)
        where, params = self._where(*filters)
        tokens = self._tokens(q) if self.fts else []
        with self._reading() as db:
            total = self._came_from(db, "messages", filters)
            if total is not None:  # so a place with few messages is not looked for to the end
                limit = min(limit, max(0, total - offset))
            elif tokens and all(value is None for value in filters[1:]):
                # The index alone knows how many: ten times faster than row by row.
                sql = "SELECT count(*) FROM messages_fts WHERE messages_fts MATCH ?"
                total = db.execute(sql, [self._match(tokens)]).fetchone()[0]
            else:
                sql = f"SELECT count(*) FROM messages m{where}"
                total = db.execute(sql, params).fetchone()[0]
            rows = None
            if tokens and 0 < limit <= MAX_LIMIT:
                others, values = self._where(None, *filters[1:])
                rows = self._newest(db, self._match(tokens), others, values, limit, offset)
            if rows is None:
                rows = db.execute(
                    f"SELECT * FROM messages m{where}"
                    " ORDER BY m.ts DESC, m.id DESC LIMIT ? OFFSET ?",
                    [*params, limit, offset],
                ).fetchall()
            known = self._known_from(db, since) if area else {}
        return {"total": total, "items": [self._row(r) for r in rows], **known}

    def _came_from(self, db, table: str, filters: tuple, box: str | None = None) -> int | None:
        """How many messages a search by place finds, from its index alone; None when it
        asks for more than that knows."""
        q, kind, station, since, until, area = filters
        if not area or station or self._tokens(q) or (box and box != ALL_BOXES):
            return None
        kinds = [k for k in str(kind or "").split(",") if k and k != NO_CALLS]
        return places.count(db, area, table, kinds, since, until)

    @staticmethod
    def _known_from(db, since: float | None, box: str | None = None) -> dict:
        """`complete_since` for a search by place that begins at `since`, if it needs one."""
        tables = [] if box and box != ALL_BOXES else ["messages"]
        tables += ["box_messages"] if box else []
        known = [t for table in tables if (t := places.complete_since(db, table)) is not None]
        if not known or (since is not None and since > max(known)):
            return {}
        return {"complete_since": max(known)}

    def places_known_from(self, since: float | None = None, box: str | None = None) -> float | None:
        """What `complete_since` of such a search would say now; None: nothing is missing."""
        with self._reading() as db:
            return self._known_from(db, since, box).get("complete_since")

    def _parts(self, box: str, filters: tuple) -> list[tuple[str, str, str, list]]:
        """(table, its columns, WHERE, values) of each table a search over boxes reads."""
        own = [("messages", OWN_COLUMNS, *self._where(*filters))] if box == ALL_BOXES else []
        return [*own, ("box_messages", BOX_COLUMNS, *self._where(*filters, box=box))]

    def _search_boxes(self, box: str, filters: tuple, limit: int, offset: int) -> dict:
        parts = self._parts(box, filters)
        tokens = self._tokens(filters[0]) if self.fts else []
        with self._reading() as db:
            total = 0
            for table, _, where, params in parts:
                sql = f"SELECT count(*) FROM {table} m{where}"
                n = self._came_from(db, table, filters, box)
                total += db.execute(sql, params).fetchone()[0] if n is None else n
            known = self._known_from(db, filters[3], box) if filters[-1] else {}
            if tokens and 0 < offset + limit <= MAX_LIMIT:
                found = [
                    self._newest(db, self._match(tokens), *rest[2:], offset + limit, 0, table=table)
                    for (table, *_), rest in zip(
                        parts, self._parts(box, (None, *filters[1:])), strict=True
                    )
                ]
                if all(rows is not None for rows in found):
                    rows = sorted(
                        (r for part in found for r in part), key=lambda r: (-r["ts"], -r["id"])
                    )
                    return {
                        "total": total,
                        "items": [self._box_row(r) for r in rows[offset : offset + limit]],
                        **known,
                    }
            rows = db.execute(
                " UNION ALL ".join(f"SELECT {cols} FROM {t} m{w}" for t, cols, w, _ in parts)
                + " ORDER BY ts DESC, id DESC LIMIT ? OFFSET ?",
                [*(v for *_, params in parts for v in params), limit, offset],
            ).fetchall()
        return {"total": total, "items": [self._box_row(r) for r in rows], **known}

    @staticmethod
    def _newest(
        db, match: str, where: str, params: list, limit: int, offset: int, table: str = "messages"
    ) -> list | None:
        """The page of matches if the newest rows hold it, else None.

        For a common word SQLite would otherwise fetch and sort every match,
        hundreds of thousands of rows, to show the first hundred."""
        ids = [
            r[0]
            for r in db.execute(
                f"SELECT m.id FROM {table} m{where} ORDER BY m.ts DESC, m.id DESC LIMIT ?",
                [*params, NEWEST_ROWS],
            )
        ]
        if not ids:
            return []
        found = {
            r[0]
            for r in db.execute(
                f"SELECT rowid FROM {table}_fts WHERE {table}_fts MATCH ?"
                " AND rowid BETWEEN ? AND ?",
                (match, min(ids), max(ids)),
            )
        }
        page = [i for i in ids if i in found][offset : offset + limit]
        if len(page) < limit and len(ids) >= NEWEST_ROWS:
            return None  # there are older ones to look at
        columns = OWN_COLUMNS if table == "messages" else BOX_COLUMNS
        return db.execute(
            f"SELECT {columns} FROM {table} m WHERE id IN ({','.join('?' * len(page))})"
            " ORDER BY ts DESC, id DESC",
            page,
        ).fetchall()

    @staticmethod
    def _row(r: sqlite3.Row) -> dict:
        return {
            "id": r["id"],
            "time": r["ts"],
            "iso": _iso(r["ts"]),
            "station": r["station"],
            "kind": r["kind"],
            "ident": r["ident"],
            "label": r["label"],
            "run": r["run_id"],
            "data": safejson.loads(r["data"]),
        }

    def _box_row(self, r: sqlite3.Row) -> dict:
        """`box` is empty for what this box received; `id` counts apart for the others."""
        return {**self._row(r), "box": r["box"]}

    # -- messages of other boxes (fleetlog.py) --------------------------------
    @staticmethod
    def _identity(db) -> str:
        found = db.execute("SELECT value FROM store_meta WHERE key = 'identity'").fetchone()
        return found[0] if found else ""

    @staticmethod
    def _goes_on(db, after: int, at: float | None, newest: int) -> bool:
        """Is row `after`, received at `at`, still the one it was? Not after a backup
        was restored or every message was too old: SQLite then gives the same numbers
        to other messages."""
        if after < 1 or after > newest or at is None:
            return False
        last = db.execute(
            "SELECT id, ts FROM messages WHERE id <= ? ORDER BY id DESC LIMIT 1", (after,)
        ).fetchone()
        if last is None:
            return True  # deleted for its age, with all before it
        return last["ts"] == at if last["id"] == after else last["ts"] <= at + OUT_OF_ORDER

    def follow(
        self,
        source: str,
        after: int,
        at: float | None,
        since: float,
        limit: int,
        longest: int = MAX_FOLLOWED_DATA,
    ) -> dict[str, Any]:
        """What this box received itself after the row where a reader of `source` (this
        database's identity) stopped, in the order it was stored: at most `limit` rows,
        none from before `since` and no replayed recordings. The details of a row that
        are longer than `longest` are None, and `size` says how long they are.

        `anew` says that the reader's row means nothing here: another database, an older
        copy of it, or one emptied meanwhile. The rows then begin some time before the
        reader's last one, so it may know the first of them already."""
        with self._reading() as db:
            identity = self._identity(db)
            newest = db.execute("SELECT max(id) FROM messages").fetchone()[0] or 0
            anew = source != identity or not self._goes_on(db, after, at, newest)
            if anew:
                after, since = 0, max(since, -math.inf if at is None else at - RESUME_BEFORE)
            if anew or at < since:
                first = db.execute("SELECT min(id) FROM messages WHERE ts >= ?", (since,))
                after = max(after, (first.fetchone()[0] or newest + 1) - 1)
                row = db.execute("SELECT ts FROM messages WHERE id = ?", (after,)).fetchone()
                at = row[0] if row else at
            rows = []
            for row in db.execute(
                "SELECT m.id, m.ts, m.station, m.kind, m.ident, m.label, length(m.data) AS size,"
                " CASE WHEN length(m.data) <= ? THEN m.data END AS data, r.kind AS run"
                " FROM messages m LEFT JOIN runs r ON r.id = m.run_id"
                " WHERE m.id > ? ORDER BY m.id LIMIT ?",
                (longest, after, MAX_EXAMINED),
            ):
                if len(rows) >= limit:
                    break
                after, at = row["id"], row["ts"]
                if row["run"] != "replay" and at >= since:
                    rows.append(row)
        return {
            "source": identity, "anew": anew, "rows": rows,
            "after": after, "at": at, "newest": newest,
        }  # fmt: skip

    def box_cursor(self, box: str) -> tuple[str, int, float | None]:
        """(its database, the last row taken from it, when it received that one)."""
        with self._reading() as db:
            row = db.execute(
                "SELECT source, after_id, after_ts FROM box_log WHERE box = ?", (box,)
            ).fetchone()
        return tuple(row) if row else ("", 0, None)

    def add_from_box(
        self, box: str, rows: list[dict], source: str, after: int, at: float | None
    ) -> int:
        """Store messages of another box and where to go on, both or neither. Rows:
        time, station, kind, ident, label, data. One that is here already stays one."""
        ready = []
        for r in rows:
            station, kind, data = r["station"], r["kind"], r["data"]
            text = f"{box} {_search_text(station, kind, data)}"
            saved = json.dumps(data)
            room = BOX_TEXT_TIMES * len(text.encode()) + len(saved) + BOX_ROW_BYTES
            said = json.dumps([station, kind, r["ident"], r["label"], data], sort_keys=True)
            mark = hashlib.blake2b(said.encode(), digest_size=8).digest()
            ready.append(
                (box, r["time"], station, kind, r["ident"], r["label"], text, saved, room, mark)
            )
        added = size = 0
        with self.writing() as db:
            db.execute(
                "INSERT INTO box_log(box, source, after_id, after_ts) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(box) DO UPDATE SET source = excluded.source,"
                " after_id = excluded.after_id, after_ts = coalesce(excluded.after_ts, after_ts)",
                (box, source, after, at),
            )
            for row in ready:
                cur = db.execute(
                    "INSERT OR IGNORE INTO box_messages"
                    "(box, ts, station, kind, ident, label, text, data, size, mark)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    row,
                )
                if cur.rowcount < 1:
                    continue
                added, size = added + 1, size + row[8]
                if self.fts:
                    db.execute(
                        "INSERT INTO box_messages_fts(rowid, text) VALUES (?, ?)",
                        (cur.lastrowid, row[6]),
                    )
            self._count_of_box(box, added, size)
        return added

    def _count_of_box(self, box: str, messages: int, size: int) -> None:
        self._writer().execute(
            "UPDATE box_log SET messages = messages + ?, bytes = bytes + ? WHERE box = ?",
            (messages, size, box),
        )

    def _drop_of_boxes(self, which: str, params: tuple) -> int:
        """Delete the messages of other boxes that the condition `which` selects."""
        with self._lock:
            any_ = f"SELECT 1 FROM box_messages WHERE {which} LIMIT 1"
            if self._writer().execute(any_, params).fetchone() is None:
                return 0
        with self.writing() as db:
            counts = db.execute(
                f"SELECT box, count(*), sum(size) FROM box_messages WHERE {which} GROUP BY box",
                params,
            ).fetchall()
            if counts and self.fts:
                db.execute(
                    "DELETE FROM box_messages_fts WHERE rowid IN"
                    f" (SELECT id FROM box_messages WHERE {which})",
                    params,
                )
                # Deleted words leave the index only when it is merged. Without this
                # it grows to several times the limit; the work goes with the size.
                db.execute(
                    "INSERT INTO box_messages_fts(box_messages_fts, rank) VALUES ('merge', ?)",
                    (-min(1 + sum(size for *_, size in counts) // 8192, BOX_MERGE_PAGES),),
                )
            if counts:
                db.execute(f"DELETE FROM box_messages WHERE {which}", params)
            for box, n, size in counts:
                self._count_of_box(box, -n, -size)
        return sum(n for _, n, _ in counts)

    def trim_boxes(self, times: int = 4) -> int:
        """Keep the other boxes within `box_bytes`: the oldest messages of the box that
        has the most go, so that a loud or broken one never pushes out the others."""
        dropped = 0
        for _ in range(times):
            with self._reading() as db:
                total = db.execute("SELECT sum(bytes) FROM box_log").fetchone()[0] or 0
                fullest = db.execute(
                    "SELECT box, messages, bytes FROM box_log WHERE messages > 0"
                    " ORDER BY bytes DESC LIMIT 1"
                ).fetchone()
            if total <= self.box_bytes or fullest is None:
                break
            box, messages, size = fullest
            wanted = int((total - self.box_bytes) * messages / size) + 1
            dropped += self._drop_of_boxes(
                "id IN (SELECT id FROM box_messages WHERE box = ? ORDER BY ts, id LIMIT ?)",
                (box, min(wanted, BOX_TRIM_ROWS)),
            )
        return dropped

    def boxes(self) -> dict[str, dict]:
        """How much is kept of each other box. Like count(), for the live status: it
        does not wait until a long search gives up its connection."""
        with self._lock:
            return self._boxes(self._writer())

    @staticmethod
    def _boxes(db) -> dict[str, dict]:
        rows = db.execute(
            "SELECT box, messages, bytes, (SELECT max(ts) FROM box_messages m WHERE m.box = b.box)"
            " FROM box_log b WHERE messages > 0 ORDER BY box"
        ).fetchall()
        return {r[0]: {"count": r[1], "bytes": r[2], "last": r[3]} for r in rows}

    # -- runs (capture workbench) -------------------------------------------
    def start_run(
        self, kind: str, station: str, source: str, meta: dict, started: float | None = None
    ) -> int:
        with self._lock:
            cur = self._writer().execute(
                "INSERT INTO runs(kind, station, source, started, state, meta)"
                " VALUES (?, ?, ?, ?, 'running', ?)",
                (kind, station, source, started or time.time(), json.dumps(meta, default=str)),
            )
            return cur.lastrowid

    def end_run(
        self, run_id: int, state: str, stats: dict | None = None, patience: float = 0.0
    ) -> None:
        row = (time.time(), state, json.dumps(stats or {}, default=str), run_id)

        def write() -> None:
            with self.writing() as db:
                db.execute("UPDATE runs SET ended = ?, state = ?, stats = ? WHERE id = ?", row)

        self._patiently(write, patience)

    def close_dangling_runs(self, keep: Iterable[int] = ()) -> int:
        """Runs left 'running' by a crash or restart of sdrbox; the ids in keep are live."""
        keep = [int(k) for k in keep]
        skip = f" AND id NOT IN ({','.join('?' * len(keep))})" if keep else ""
        with self._lock:
            return (
                self._writer()
                .execute(
                    "UPDATE runs SET state = 'interrupted', ended = coalesce(ended, ?)"
                    " WHERE state = 'running'" + skip,
                    (time.time(), *keep),
                )
                .rowcount
            )

    def drop_old_runs(self, before: float, most: int = 500) -> int:
        """Delete at most `most` runs that ended before the given time and have no
        messages (any more). The newest run stays: SQLite would give its number to the
        next one, and annotations in recordings name their run by it."""
        with self._lock:
            return (
                self._writer()
                .execute(
                    "DELETE FROM runs WHERE id IN (SELECT id FROM runs r"
                    " WHERE state != 'running' AND coalesce(ended, started) < ?"
                    " AND id < (SELECT max(id) FROM runs)"
                    " AND NOT EXISTS (SELECT 1 FROM messages m WHERE m.run_id = r.id) LIMIT ?)",
                    (before, most),
                )
                .rowcount
            )

    def _run_row(
        self, r: sqlite3.Row, counts: dict | None = None, deleted_to: float = -math.inf
    ) -> dict:
        """`deleted_to`: when decodes of this run were deleted already (for their age or
        for room), the time up to which that is so. A run that is whole has None."""
        left, stats = (counts or {}).get(r["id"], 0), json.loads(r["stats"] or "{}")
        # A replay counted what it stored; for others only the time says it.
        stored = stats.get("kinds") if r["kind"] == "replay" else None
        known = stored is not None
        whole = sum(stored.values()) <= left if known else r["started"] > deleted_to
        return {
            "id": r["id"],
            "kind": r["kind"],
            "station": r["station"],
            "source": r["source"],
            "started": r["started"],
            "ended": r["ended"],
            "state": r["state"],
            "meta": json.loads(r["meta"]),
            "stats": stats,
            "messages": left,
            "deleted_to": None if whole else max(deleted_to, r["started"]),
        }

    def runs(self, station: str | None = None, kind: str | None = None, limit: int = 100) -> list:
        clauses, params = [], []
        if station:
            clauses.append("station = ?")
            params.append(station)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._reading() as db:
            rows = db.execute(
                f"SELECT * FROM runs{where} ORDER BY started DESC, id DESC LIMIT ?",
                [*params, max(1, min(int(limit), 1000))],
            ).fetchall()
            ids = [r["id"] for r in rows]
            counts = {}
            if ids:
                counts = dict(
                    db.execute(
                        f"SELECT run_id, count(*) FROM messages WHERE run_id IN"
                        f" ({','.join('?' * len(ids))}) GROUP BY run_id",
                        ids,
                    ).fetchall()
                )
            deleted_to = self._deleted_to(db)
        return [self._run_row(r, counts, deleted_to) for r in rows]

    def run(self, run_id: int) -> dict | None:
        with self._reading() as db:
            r = db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if r is None:
                return None
            n = db.execute("SELECT count(*) FROM messages WHERE run_id = ?", (run_id,)).fetchone()[
                0
            ]
            deleted_to = self._deleted_to(db)
        return self._run_row(r, {run_id: n}, deleted_to)

    def run_messages(self, run_id: int, limit: int = MAX_MATERIALIZED) -> list[dict]:
        with self._reading() as db:
            rows = db.execute(
                "SELECT * FROM messages WHERE run_id = ? ORDER BY ts, id LIMIT ?",
                (run_id, max(1, min(int(limit), MAX_MATERIALIZED))),
            ).fetchall()
        return [self._row(r) for r in rows]

    def stats(self) -> dict:
        with self._reading() as db:
            kinds = db.execute(
                "SELECT kind, count(*) n, max(ts) last, count(DISTINCT ident) idents"
                " FROM messages GROUP BY kind ORDER BY kind"
            ).fetchall()
            stations = db.execute(
                "SELECT station, count(*) n, max(ts) last FROM messages GROUP BY station"
                " ORDER BY station"
            ).fetchall()
            first = db.execute("SELECT min(ts) FROM messages").fetchone()[0]
            boxes = self._boxes(db)
        return {
            "total": sum(r["n"] for r in kinds),
            "first": first,
            "kinds": {
                r["kind"]: {"count": r["n"], "last": r["last"], "distinct": r["idents"]}
                for r in kinds
            },
            "stations": {r["station"]: {"count": r["n"], "last": r["last"]} for r in stations},
            "boxes": boxes,  # of other boxes, and in none of the counts above
            "fts": self.fts,
        }

    def hourly(self, since: float) -> list[dict]:
        """Decodes per hour, kind and station since `since`, with distinct senders."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT CAST(ts / 3600 AS INTEGER) * 3600 hour, kind, station,"
                " count(*) n, count(DISTINCT ident) idents"
                " FROM messages WHERE ts >= ? GROUP BY hour, kind, station ORDER BY hour",
                (since,),
            ).fetchall()
        return [dict(r) for r in rows]

    # In the questions of the station report: what was heard, not what a recording gave again.
    _HEARD = "(run_id IS NULL OR run_id NOT IN (SELECT id FROM runs WHERE kind = 'replay'))"

    def counts(self, since: float, until: float) -> list[dict]:
        """Per station and kind in a period: messages, senders, hours with any, first, last."""
        with self._reading() as db:
            rows = db.execute(
                "SELECT station, kind, count(*) n, count(DISTINCT ident) senders,"
                " count(DISTINCT CAST(ts / 3600 AS INTEGER)) hours, min(ts) first, max(ts) last"
                f" FROM messages WHERE ts >= ? AND ts < ? AND {self._HEARD}"
                " GROUP BY station, kind ORDER BY station, kind",
                (since, until),
            ).fetchall()
        return [dict(r) for r in rows]

    def beginning(self) -> float | None:
        """The time of the oldest message."""
        with self._reading() as db:
            return db.execute("SELECT min(ts) FROM messages").fetchone()[0]

    def senders(self, kind: str, since: float, until: float, limit: int = 5) -> dict:
        """How many senders of a kind a period had, how many of them were not in the log
        before, and the names of the first `limit` of those."""
        heard = new = 0
        names = []
        with self._reading() as db:
            for r in db.execute(
                "SELECT ident, max(label) label, min(ts) first FROM messages"
                f" WHERE kind = ? AND ts >= ? AND ts < ? AND ident IS NOT NULL AND {self._HEARD}"
                " GROUP BY ident ORDER BY first",
                (kind, since, until),
            ):
                heard += 1
                before = db.execute(
                    # By sender: SQLite would else walk through all messages of the kind.
                    "SELECT 1 FROM messages WHERE ident = ? AND +kind = ? AND +ts < ? LIMIT 1",
                    (r["ident"], kind, since),
                )
                if before.fetchone() is None:
                    new += 1
                    if len(names) < limit:
                        names.append({"ident": r["ident"], "label": r["label"]})
        return {"heard": heard, "new": new, "names": names}

    def farthest(
        self, kind: str, since: float, until: float, here: tuple[float, float], most_km: float
    ) -> dict | None:
        """The farthest place that an antenna here heard something of a kind from by itself.
        Places beyond `most_km` are taken for errors in the message."""
        with self._reading() as db:
            for number, km in places.from_far(db, kind, since, until, here, most_km):
                r = db.execute(
                    "SELECT ts, station, ident, label, data FROM messages"
                    f" WHERE id = ? AND {self._HEARD}",
                    (number,),
                ).fetchone()
                data = safejson.loads(r["data"]) if r else None
                if isinstance(data, dict) and heard_direct(kind, data):
                    keys = ("station", "ident", "label")
                    return {"time": r["ts"], "km": round(km), **{k: r[k] for k in keys}}
        return None

    def rows(
        self,
        kind: str,
        since: float,
        limit: int = MAX_PANEL_ROWS,
        until: float = math.inf,
        newest: bool = False,
    ) -> list[tuple]:
        """(ts, station, ident, label, data JSON) of one kind from `since` until
        before `until`, oldest first (newest: the other way round, so that the
        limit drops the oldest).

        For panels that summarise a kind (sensors, callsigns): the raw JSON
        text, so the caller only parses what it needs.
        """
        order = "ts DESC, id DESC" if newest else "ts, id"
        with self._reading() as db:
            return db.execute(
                "SELECT ts, station, ident, label, data FROM messages"
                f" WHERE kind = ? AND ts >= ? AND ts < ? ORDER BY {order} LIMIT ?",
                (kind, since, until, max(1, min(int(limit), MAX_PANEL_ROWS))),
            ).fetchall()

    def scan(self, after: int, span: int, kinds: Iterable[str]) -> tuple[list[tuple], int, int]:
        """Rows in the order they were stored, for a feature that keeps its own
        long-term summary: (rows, cursor, newest id). Pass the cursor back as
        `after`; it has caught up once it equals the newest id.

        Looks at no more than `span` ids per call, whatever they hold, so a
        call is short even when none of the kinds match. Replayed recordings
        are left out: they were not received at that time. A row is
        (id, ts, station, kind, ident, data JSON)."""
        kinds = list(kinds)
        marks = ",".join("?" * len(kinds))
        with self._reading() as db:
            # One aggregate per SELECT: SQLite then reads the ends of the key.
            low, high = db.execute(
                "SELECT (SELECT min(id) FROM messages), (SELECT max(id) FROM messages)"
            ).fetchone()
            if high is None:
                return [], 0, 0
            start = max(int(after), low - 1)
            upto = min(start + max(1, int(span)), high)
            rows = db.execute(
                f"SELECT id, ts, station, kind, ident, data FROM messages"
                f" WHERE id > ? AND id <= ? AND kind IN ({marks}) AND (run_id IS NULL OR"
                f" run_id NOT IN (SELECT id FROM runs WHERE kind = 'replay')) ORDER BY id",
                (start, upto, *kinds),
            ).fetchall()
        return [tuple(r) for r in rows], upto, high

    def ids_between(self, since: float, until: float) -> tuple[int, int] | None:
        """(first, last) id of what was received between two times, for scan()."""
        with self._reading() as db:
            low, high = db.execute(
                "SELECT min(id), max(id) FROM messages WHERE ts BETWEEN ? AND ?", (since, until)
            ).fetchone()
        return None if low is None else (low, high)

    def idents(self, kind: str, since: float, q: str | None = None) -> list[dict]:
        """Per sender of one kind since `since`: count, first, last, stations, latest message."""
        where, params = "kind = ? AND ts >= ?", [kind, since]
        if q:
            where += " AND ident LIKE ? ESCAPE '\\'"
            params.append("%" + re.sub(r"([%_\\])", r"\\\1", q.upper()) + "%")
        with self._reading() as db:
            rows = db.execute(
                "SELECT m.ident, a.n, a.first, a.last, a.stations, m.station, m.label, m.data"
                " FROM (SELECT ident, count(*) n, min(ts) first, max(ts) last, max(id) latest,"
                "       group_concat(DISTINCT station) stations"
                "       FROM messages WHERE " + where + " AND ident IS NOT NULL GROUP BY ident) a"
                " JOIN messages m ON m.id = a.latest ORDER BY a.last DESC",
                params,
            ).fetchall()
        return [
            {
                "ident": r[0],
                "count": r[1],
                "first": r[2],
                "last": r[3],
                "stations": sorted((r[4] or "").split(",")) if r[4] else [],
                "station": r[5],
                "label": r[6],
                "data": safejson.loads(r[7]),
            }
            for r in rows
        ]

    def named(self, q: str, kind: str | None = None, limit: int = 100) -> list[tuple[str, str]]:
        """(kind, ident) of senders whose ident begins with `q`, then of those that the
        newest messages with that word come from (a flight number, a ship's name).
        `kind`: one or several with commas, and NO_CALLS, as for search()."""
        kinds = [k for k in kind.split(",") if k != NO_CALLS] if kind else list(KINDS)
        marks = ",".join("?" * len(kinds))
        found: dict[tuple[str, str], None] = {}
        with self._reading() as db:
            for form in dict.fromkeys((q, q.upper(), q.lower())):
                # A range, not LIKE: it goes through the index of the idents.
                rows = db.execute(
                    "SELECT DISTINCT ident, kind FROM messages WHERE ident >= ? AND ident < ?"
                    f" AND +kind IN ({marks}) LIMIT ?",
                    (form, form + "\U0010ffff", *kinds, limit),
                )
                found.update({(r["kind"], r["ident"]): None for r in rows})
        for m in self.search(q=q, kind=kind, limit=MAX_LIMIT)["items"]:
            if m["ident"]:
                found[(m["kind"], m["ident"])] = None
        return list(found)[:limit]

    def sender(self, kind: str, ident: str) -> dict | None:
        """One sender in the whole log: how often, first, last, stations, latest message."""
        with self._reading() as db:
            r = db.execute(
                "SELECT count(*) n, min(ts) first, max(ts) last, max(id) latest,"
                " group_concat(DISTINCT station) stations FROM messages"
                f" WHERE ident = ? AND +kind = ? AND {self._HEARD}",
                (ident, kind),
            ).fetchone()
            if not r["n"]:
                return None
            m = db.execute(
                "SELECT label, data FROM messages WHERE id = ?", (r["latest"],)
            ).fetchone()
        return {
            "count": r["n"],
            "first": r["first"],
            "last": r["last"],
            "stations": sorted(r["stations"].split(",")),
            "label": m["label"],
            "data": m["data"],
        }

    def of_sender(self, kind: str, ident: str, limit: int, page: int = 5000) -> Iterator[tuple]:
        """(ts, station, label, data JSON) of one sender, the message stored last first."""
        before = 2**62
        while limit > 0:
            with self._reading() as db:
                # By id: the index of the idents has them in that order, nothing is sorted.
                rows = db.execute(
                    "SELECT id, ts, station, label, data FROM messages"
                    f" WHERE ident = ? AND id < ? AND +kind = ? AND {self._HEARD}"
                    " ORDER BY id DESC LIMIT ?",
                    (ident, before, kind, min(page, limit)),
                ).fetchall()
            yield from (tuple(r)[1:] for r in rows)
            if len(rows) < page:
                return
            limit -= len(rows)
            before = rows[-1]["id"]

    def hours_of(self, kind: str, since: float) -> list[int]:
        """The hours (since 1970) in which anything of a kind was stored."""
        out: list[int] = []
        at = since
        with self._reading() as db:
            while True:  # from hour to hour through the index, not over every message
                r = db.execute(
                    "SELECT min(ts) FROM messages WHERE kind = ? AND ts >= ?", (kind, at)
                ).fetchone()
                if r[0] is None:
                    return out
                out.append(int(r[0] // 3600))
                at = (out[-1] + 1) * 3600

    def heard(self, station: str, since: float, until: float) -> bool:
        """Whether a message of this station came in from `since` until just before `until`."""
        with self._reading() as db:
            return (
                db.execute(
                    "SELECT 1 FROM messages WHERE station = ? AND ts >= ? AND ts < ? LIMIT 1",
                    (station, since, until),
                ).fetchone()
                is not None
            )

    def count(self) -> int:
        """Messages stored. The live status asks every second, so it is kept, and
        counted again only after another process has written to the file."""
        with self._lock:
            version = self._writer().execute("PRAGMA data_version").fetchone()[0]
            if self._count is None or self._count[0] != version:
                n = self._writer().execute("SELECT count(*) FROM messages").fetchone()[0]
                self._count = version, n
            return self._count[1]

    @staticmethod
    def _csv_cell(value: str) -> str:
        """Decoded text comes off the air: keep spreadsheets from running it as a formula."""
        return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value

    def export_csv(self, **filters) -> str:
        return "".join(self.iter_csv(**filters))

    def iter_csv(self, **filters) -> Iterator[str]:
        """Stream a bounded CSV view without holding a WAL snapshot open.

        The initial maximum id excludes later inserts. Keyset pages are short
        autocommit reads, so a stalled client holds neither a cursor nor a WAL
        snapshot; rows deleted during an export may consequently be absent.
        """
        limit = max(0, min(int(filters.pop("limit", MAX_EXPORT)), MAX_EXPORT))
        box = filters.get("box")
        names = ("q", "kind", "station", "since", "until", "area")
        wanted = tuple(filters.get(name) for name in names)
        parts = (
            self._parts(box, wanted) if box else [("messages", OWN_COLUMNS, *self._where(*wanted))]
        )
        # In pieces of many rows: the web server hands every piece from one thread to
        # another, and 80,000 of them took forty times as long as making them.
        buf = io.StringIO()
        w = csv.writer(buf)

        # The column of the box comes last and only when boxes were asked for: a
        # script that reads the older columns goes on working.
        w.writerow(["time", "station", "kind", "ident", "label", "data", *(["box"] if box else [])])
        # Each table is read newest first; merged, they are one list in that order.
        newest_first = heapq.merge(
            *(self._csv_rows(*part, limit) for part in parts), key=lambda r: (-r["ts"], -r["id"])
        )
        for r in itertools.islice(newest_first, limit):
            row = [
                _iso(r["ts"]),
                r["station"],
                r["kind"],
                r["ident"] or "",
                r["label"] or "",
                r["data"],
                *([r["box"]] if box else []),
            ]
            w.writerow([self._csv_cell(str(c)) for c in row])
            if buf.tell() >= CSV_PIECE:
                yield buf.getvalue()
                buf.seek(0)
                buf.truncate()
        yield buf.getvalue()

    def _csv_rows(
        self, table: str, columns: str, where: str, params: list, remaining: int
    ) -> Iterator[sqlite3.Row]:
        """The matching rows of one table, newest first, in short reads."""

        def read(sql: str, values: list) -> list[sqlite3.Row]:
            # StreamingResponse may advance a synchronous iterator on
            # different AnyIO worker threads. A connection is held for one
            # short page only, so a stalled network client keeps neither a
            # reader nor a snapshot between yields.
            with self._reading() as db:
                return db.execute(sql, values).fetchall()

        cutoff = read(f"SELECT max(id) AS id FROM {table}", [])[0]["id"]
        cursor: tuple[float, int] | None = None
        while cutoff is not None and remaining > 0:
            extra = ["m.id <= ?"]
            values = [*params, cutoff]
            if cursor is not None:
                extra.append("(m.ts < ? OR (m.ts = ? AND m.id < ?))")
                values.extend((cursor[0], cursor[0], cursor[1]))
            page_where = where + (" AND " if where else " WHERE ") + " AND ".join(extra)
            page = read(
                f"SELECT {columns} FROM {table} m{page_where} "
                "ORDER BY m.ts DESC, m.id DESC LIMIT ?",
                [*values, min(1000, remaining)],
            )
            if not page:
                break
            remaining -= len(page)
            cursor = (page[-1]["ts"], page[-1]["id"])
            yield from page


# -- readsb / dump1090 aircraft.json --------------------------------------


class AircraftPoller:
    """Store aircraft from readsb/dump1090 JSON output, without repeats.

    An aircraft is stored when first seen, when its flight or squawk
    changes, and otherwise at most every `interval` seconds while it keeps
    being heard.
    """

    def __init__(self, store: Store, interval: float = 60.0, max_seen: float = 60.0):
        self.store = store
        self.interval = interval
        self.max_seen = max_seen
        self._last: dict[tuple[str, str], tuple[float, tuple]] = {}
        self._mtimes: dict[Path, float] = {}
        self.add: Callable[[list], Any] = store.add_many
        # Called with the rows just stored: aircraft never pass through the
        # live feed, so rules (autopilot.py) hear about them here.
        self.on_rows: Any = None

    def poll_file(self, station: str, path: Path, now: float | None = None) -> int:
        try:
            mtime = path.stat(follow_symlinks=False).st_mtime_ns
            if self._mtimes.get(path) == mtime:
                return 0
            doc, identity = read_json_object(path, AIRCRAFT_JSON_MAX_BYTES)
            mtime = identity.st_mtime_ns
        except (OSError, FileBoundaryError):
            return 0
        self._mtimes[path] = mtime
        now = time.time() if now is None else now
        base = float(doc.get("now", now)) if isinstance(doc, dict) else now
        rows = []
        for ac in doc.get("aircraft", []) if isinstance(doc, dict) else []:
            if not isinstance(ac, dict) or not ac.get("hex"):
                continue
            seen = float(ac.get("seen", 0) or 0)
            if seen > self.max_seen:
                continue
            key = (station, str(ac["hex"]).lower())
            sig = (_s(ac.get("flight")), _s(ac.get("squawk")))
            prev = self._last.get(key)
            if prev and prev[1] == sig and now - prev[0] < self.interval:
                continue
            self._last[key] = (now, sig)
            data = {k: v for k, v in ac.items() if k not in ("seen", "seen_pos", "messages")}
            if isinstance(data.get("flight"), str):
                data["flight"] = data["flight"].strip()
            rows.append((station, data, base - seen, "readsb"))
        # forget aircraft not stored for a long time
        cutoff = now - max(self.interval * 10, 600)
        for k in [k for k, (t, _) in self._last.items() if t < cutoff]:
            del self._last[k]
        if rows:
            self.add(rows)
            if self.on_rows is not None:
                with contextlib.suppress(Exception):  # a broken listener must not stop storing
                    self.on_rows(rows)
        return len(rows)


# -- while another program holds the database ------------------------------


class Waiting:
    """Decodes on their way into the store. When another program holds the database for
    longer than a write waits (BUSY_WAIT), when the disk is full or the file damaged, they
    stay in memory, in their order, until `store` gets through. Meanwhile no decoder
    waits: a station whose output nobody reads loses samples.
    """

    def __init__(self, store: Store, most: int = MAX_WAITING, room: int = MAX_WAITING_BYTES):
        self.target = store
        self.most, self.room = most, room
        self._rows: deque[tuple[tuple, int | None, int]] = deque()  # (row, its run, its size)
        self._bytes = 0
        self._lost = 0
        self._lost_at = -math.inf
        self._why = ""  # they wait for something else than another program
        self._lock = threading.Lock()  # of the five above
        self._turn = threading.Lock()  # only one at a time finds out that the database is held

    def __len__(self) -> int:
        return len(self._rows)

    def _lose(self, n: int) -> None:
        now = time.monotonic()
        self._lost = n + (self._lost if now - self._lost_at < LOST_SHOWN else 0)
        self._lost_at = now

    def add(self, rows: list[tuple[str, dict, float | None, str | None]], run_id=None) -> None:
        with self._turn:
            if not self._rows:
                try:
                    self.target.add_many(rows, run_id=run_id)
                    return
                except sqlite3.DatabaseError as exc:
                    if not storecare.can_wait(exc):
                        raise
                    self._why = "" if is_busy(exc) else str(exc)
            now = time.time()
            with self._lock:
                for station, data, received, decoder in rows:
                    size = len(json.dumps(data, default=str))
                    if len(self._rows) >= self.most or self._bytes + size > self.room:
                        self._lose(1)
                        continue
                    when = now if received is None else received
                    self._rows.append(((station, data, when, decoder), run_id, size))
                    self._bytes += size

    def store(self) -> int:
        """Store what waits, as far as the database allows it: how many."""
        stored = 0
        while self._rows:
            with self._lock:
                run, some = self._rows[0][1], []
                for row, of, _ in itertools.islice(self._rows, WAITING_STEP):
                    if of != run:
                        break
                    some.append(row)
            try:
                self.target.add_many(some, run_id=run)
                stored += len(some)
            except sqlite3.DatabaseError as exc:
                if storecare.can_wait(exc):
                    self._why = "" if is_busy(exc) else str(exc)
                    break  # and what comes next, a clean-up of a full disk, has its turn
                self._drop(len(some))  # it is about these: they must not stand in the way
                with self._lock:
                    self._lose(len(some))
                raise
            self._drop(len(some))
        return stored

    def new_file(self) -> None:
        """The store has another database now, in which the runs have other numbers."""
        with self._lock:
            self._rows = deque((row, None, size) for row, _run, size in self._rows)

    def _drop(self, n: int) -> None:
        with self._lock:
            for _ in range(n):
                self._bytes -= self._rows.popleft()[2]

    def health(self) -> list:
        from .health import Result

        said = []
        if n := len(self):
            why = self._why or f"another program writes to {self.target.path} without a pause"
            said.append(f"{why}: {n} decodes wait in memory")
        if self._lost and time.monotonic() - self._lost_at < LOST_SHOWN:
            said.append(f"{self._lost} decodes could not be stored and are lost")
        return [Result("sdrbox", "message log", "WARN", "; ".join(said))] if said else []


# -- feature wiring -------------------------------------------------------


def _store_conf(config: Any) -> dict:
    raw = (getattr(config, "sections", None) or {}).get("store") or {}
    if not isinstance(raw, dict):
        raise ValueError("store: expected a mapping")
    return raw


def _boxes_max_mb(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 1 <= value <= 1e6:
        raise ValueError("store: boxes_max_mb must be a number of megabytes from 1")
    return float(value)


def check_limits(config: Any) -> None:
    """Raises ValueError when a size limit of the `store:` section makes no sense."""
    conf = _store_conf(config)
    logroom.limit_bytes(conf.get("max_mb"))
    _boxes_max_mb(conf.get("boxes_max_mb", MAX_BOX_BYTES / 1e6))


def default_path(config: Any = None, explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    conf = _store_conf(config) if config is not None else {}
    if conf.get("path"):
        return native(conf["path"])
    # On an SD card or a live session with a USB data disk plugged in, the
    # database lives on that disk (sdrbox storage, wear.py).
    from . import wear

    return wear.store_path()


def _usable(path: Path) -> bool:
    d = path.parent
    while not d.exists() and d != d.parent:
        d = d.parent
    return os.access(path if path.exists() else d, os.W_OK)


RUN_DAYS = 365  # a run without messages (any more) is kept this long, or as long as messages
CLOCK_SEEN = "clock_seen"  # in the database: the time at the last clean-up by age
MAX_LIVE_PARSERS = 256  # also bound station churn across configuration reloads


class StoreExtension(Extension):
    name = "store"
    script = "store.js"
    page = "decode"

    def __init__(
        self,
        store: Store,
        manager: Any = None,
        retention_days: float | None = 30,
        poll_interval: float = 5.0,
        aircraft_interval: float = 60.0,
        boxes_max_mb: float = MAX_BOX_BYTES / 1e6,
        max_mb: float | None = None,
        care: storecare.Care | None = None,
    ):
        self.store = store
        self.care = care or storecare.Care(store.path)
        self.clock = clocks.Ahead()
        self.room = logroom.LogRoom(store, logroom.limit_bytes(max_mb), retention_days)
        store.box_days = float(retention_days or 0)
        store.box_bytes = int(boxes_max_mb * 1e6)
        self.manager = manager
        self.retention_days = retention_days
        self.poll_interval = poll_interval
        self.poller = AircraftPoller(store, aircraft_interval)
        self.waiting = Waiting(store)
        self.poller.add = self.waiting.add
        self._stop = threading.Event()
        self.filler = places.PlaceFiller(store, self._stop.wait)
        self._thread: threading.Thread | None = None
        self._last_purge = 0.0
        self._too_old_left = False  # the last purge had no time for all of them
        self.errors = 0
        self._parsers: OrderedDict[str, tuple[tuple, Any]] = OrderedDict()
        self._parser_lock = threading.Lock()

    def _decoder(self, station: str) -> str | None:
        if self.manager is None:
            return None
        find = getattr(self.manager, "station", None)
        st = find(station) if find else self.manager.config.stations.get(station)
        return st.decoder if st else None

    # events
    def attach(self, manager: Any) -> None:
        self.manager = manager
        # Shared with the capture workbench (runs live in the same database).
        manager.message_store = self.store
        manager.message_room = self.room  # for the System page
        checks = getattr(manager, "health_checks", None)
        if checks is not None:
            checks.append(self.room.health)
            checks.append(self.waiting.health)
            checks.append(self.silent)
            checks.append(self.health)
        self.poller.on_rows = self._aircraft_decoded
        manager.subscribe("message", self.on_message)
        manager.subscribe("line", self.on_line)

    def _aircraft_decoded(self, rows: list) -> None:
        emit = getattr(self.manager, "emit", None)
        if emit is None or not getattr(self.manager, "_listeners", {}).get("decoded"):
            return
        for station, data, received, _decoder in rows:
            meta = {"kind": "adsb", "ident": str(data.get("hex", "")).lower()}
            if data.get("flight"):
                meta["label"] = str(data["flight"])[:80]
            item = {"station": station, "received": received, "data": data, "meta": meta}
            emit("decoded", item=item)

    def on_message(self, station: str, received: float, data: dict) -> None:
        run_id = (getattr(self.manager, "run_ids", None) or {}).get(station)
        self.waiting.add([(station, data, received, self._decoder(station))], run_id)

    def on_line(self, station: str, received: float, line: str) -> None:
        decoder = self._decoder(station) or ""
        if decoder not in TEXT_PARSERS:
            return
        # Automatic restarts reuse a Job. A new process must never inherit
        # the last reading of a previous receiver or frequency.
        supervisor = getattr(self.manager, "supervisor", None)
        job = supervisor.get(station) if supervisor else None
        run = (decoder, id(job), job.started_at, job.restarts) if job else (decoder,)
        with self._parser_lock:
            key, parser = self._parsers.pop(station, (None, None))
            if key != run:
                if len(self._parsers) >= MAX_LIVE_PARSERS:
                    self._parsers.popitem(last=False)
                parser = line_parser(decoder, live=True)
            self._parsers[station] = (run, parser)
        msg = parser(line)
        if msg is not None:
            # Through the manager so the feed and other features see it too;
            # on_message above then stores it.
            self.manager.publish(station, msg, received)

    # background work
    def poll_aircraft(self) -> int:
        if self.manager is None:
            return 0
        from .commands import live_json_dir

        n = 0
        settings = self.manager.settings
        for name, job in self.manager.supervisor.jobs().items():
            if job.state not in ("running", "restarting", "starting"):
                continue
            if self._decoder(name) in ADSB_DECODERS:
                path = live_json_dir(settings, name) / "aircraft.json"
                n += self.poller.poll_file(name, path)
        return n

    def silent(self) -> list:
        supervisor = getattr(self.manager, "supervisor", None)
        return silence.check(supervisor.jobs(), self.store.heard) if supervisor else []

    def health(self) -> list:
        from .health import Result

        out = self.care.health()
        if self.clock.by:
            out.append(
                Result(
                    "sdrbox",
                    "clock",
                    "WARN",
                    f"the clock is {self.clock.by / 86400:.0f} days after the last look at the"
                    " message log. If it is wrong, set it right: for a day no message is deleted"
                    " because of its age",
                )
            )
        return out

    def _time_is_right(self, now: float) -> bool:
        """Whether messages may be deleted by age. A clock that ran ahead would take all."""
        try:
            seen = float(self.store.meta(CLOCK_SEEN) or now)
        except ValueError:
            seen = now
        if not self.clock.trusted(now, seen):
            return False
        self.store.set_meta(CLOCK_SEEN, f"{now:.0f}")
        return True

    def purge(self, now: float | None = None) -> int:
        now = self._last_purge = time.time() if now is None else now
        self.store.trim_boxes(200)  # the limit may be lower than it was
        if not self.retention_days or not self._time_is_right(now):
            return 0
        before = now - float(self.retention_days) * 86400
        # The own ones in small steps, the decoders store in between; and for a few
        # seconds only, the next tick goes on.
        n, all_of_them = self.room.clear(before)
        self._too_old_left = not all_of_them
        if not all_of_them:
            return n
        n += self.store.purge(before)
        # One step an hour is plenty: a station that starts every ten minutes makes six.
        self.store.drop_old_runs(min(before, now - RUN_DAYS * 86400))
        return n

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        try:
            self._mend()
            self.waiting.store()
            self.poll_aircraft()
            if now - self._last_purge >= 3600 or self._too_old_left:
                self.purge(now)
            else:
                self.room.turn(now)
        except Exception:
            self.errors += 1

    def _mend(self) -> None:
        if self.care.turn(self.store):
            self.waiting.new_file()
            self.room.follow()
            emit = getattr(self.manager, "emit", None)
            if emit is not None:
                emit("new_log")

    def fill_places(self) -> None:
        """Go on with the index by place (places.py), after all that is more urgent."""
        try:
            self.filler.turn()
        except Exception as exc:
            self.errors += not is_busy(exc)  # another program writes: the next turn goes on

    def _loop(self) -> None:
        while not self._stop.wait(self.poll_interval):
            self.tick()
            self.fill_places()

    def start(self) -> None:
        self.tick()
        self._thread = threading.Thread(target=self._loop, name="store", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(5)
        with contextlib.suppress(sqlite3.Error):  # the last chance for what still waits
            self.waiting.store()
        with self._parser_lock:
            self._parsers.clear()

    def status(self) -> dict:
        return {
            "path": self.store.path,
            "count": self.store.count(),
            "fts": self.store.fts,
            "boxes": {name: kept["count"] for name, kept in self.store.boxes().items()},
        }

    def _here(self) -> tuple[float, float] | None:
        return getattr(getattr(self.manager, "settings", None), "location", None)

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException
        from fastapi.responses import StreamingResponse

        store = self.store

        def filters(q, kind, station, since, until, box, near, km, area) -> dict:
            if kind and any(k not in KINDS for k in kind.split(",")):
                raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
            if not access.sees_private():
                asked = kind.split(",") if kind else KINDS
                kind = ",".join([*(k for k in asked if k != "pager"), NO_CALLS])
            try:
                return {
                    "q": q,
                    "kind": kind,
                    "station": station,
                    "since": parse_time(since),
                    "until": parse_time(until),
                    "box": box or None,
                    "area": places.read_area(near, km, area, self._here()),
                }
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None

        @app.get("/api/messages")
        def messages(
            q: str | None = None,
            kind: str | None = None,
            station: str | None = None,
            since: str | None = None,
            until: str | None = None,
            limit: int = 100,
            offset: int = 0,
            box: str | None = None,
            near: str | None = None,
            km: float | None = None,
            area: str | None = None,
        ):
            f = filters(q, kind, station, since, until, box, near, km, area)
            return store.search(**f, limit=min(max(limit, 0), MAX_LIMIT), offset=offset)

        @app.get("/api/messages/stats")
        def message_stats():
            return store.stats()

        @app.get("/api/messages/export.csv")
        def export(
            q: str | None = None,
            kind: str | None = None,
            station: str | None = None,
            since: str | None = None,
            until: str | None = None,
            limit: int = MAX_EXPORT,
            box: str | None = None,
            near: str | None = None,
            km: float | None = None,
            area: str | None = None,
        ):
            f = filters(q, kind, station, since, until, box, near, km, area)
            return StreamingResponse(
                store.iter_csv(**f, limit=min(max(limit, 0), MAX_EXPORT)),
                media_type="text/csv",
                headers={"Content-Disposition": 'attachment; filename="messages.csv"'},
            )


def add_serve_args(parser) -> None:
    parser.add_argument("--db", help=f"decoded-message database (default {DEFAULT_DB})")
    parser.add_argument("--no-store", action="store_true", help="do not keep decoded messages")


def make_extension(args, config, manager) -> StoreExtension | None:
    if getattr(args, "no_store", False):
        return None
    conf = _store_conf(config)
    if conf.get("enabled") is False:
        return None
    explicit = getattr(args, "db", None) or conf.get("path")
    path = asked = default_path(config, getattr(args, "db", None))
    instead_of = ""
    if not explicit and not _usable(path):
        fallback = Path.home() / ".local/share/sdrbox/messages.db"
        print(f"sdrbox: {path} is not writable, keeping messages in {fallback}", file=sys.stderr)
        path = fallback
        instead_of = str(asked)
    care = storecare.Care(path)
    care.instead_of = instead_of
    return StoreExtension(
        care.open(Store),
        manager,
        retention_days=conf.get("retention_days", 30),
        poll_interval=float(conf.get("poll_interval", 5)),
        aircraft_interval=float(conf.get("aircraft_interval", 60)),
        boxes_max_mb=_boxes_max_mb(conf.get("boxes_max_mb", MAX_BOX_BYTES / 1e6)),
        max_mb=conf.get("max_mb"),
        care=care,
    )


# -- CLI ------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("messages", help="search and export stored decodes")
    msub = p.add_subparsers(dest="messages_command", required=True)
    s = msub.add_parser("search", help="find stored messages")
    s.add_argument("query", nargs="*", help="words to look for (all must match)")
    s.add_argument("--kind", choices=KINDS)
    s.add_argument("--station")
    boxes = s.add_mutually_exclusive_group()
    boxes.add_argument("--box", help="what this paired box received (docs/fleet.md)")
    boxes.add_argument(
        "--all-boxes",
        dest="box",
        action="store_const",
        const=ALL_BOXES,
        help="this box and every paired one",
    )
    s.add_argument("--since", help="epoch, ISO 8601, or 15m / 2h / 7d ago")
    s.add_argument("--until")
    s.add_argument(
        "--near",
        metavar="PLACE",
        help="only what was sent from around here: LAT,LON (--near=-33.9,18.4 with a minus),"
        " a locator, or box for where this box stands",
    )
    s.add_argument(
        "--km", type=float, help=f"how far from there at most (default {places.DEFAULT_KM:g})"
    )
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--offset", type=int, default=0)
    s.add_argument("--json", action="store_true", help="one JSON object per line")
    s.add_argument("--csv", action="store_true", help="CSV like /api/messages/export.csv")
    s.add_argument("--db", help=f"database file (default from stations file, else {DEFAULT_DB})")
    s.set_defaults(func=cmd_search)
    st = msub.add_parser("stats", help="counts per kind and station")
    st.add_argument("--db")
    st.set_defaults(func=cmd_stats)


def _config_for_cli(args) -> Any:
    with contextlib.suppress(Exception):
        from . import config as cfg

        return cfg.load(args.config)
    return None


def _open_for_cli(args) -> Store | None:
    return open_to_read(default_path(_config_for_cli(args), args.db))


def _fmt_ts(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") if ts else "-"


def _area_for_cli(args) -> places.Area | None:
    from .commands import location_of

    here = location_of(getattr(_config_for_cli(args), "sections", None) or {})
    return places.read_area(args.near, args.km, here=here)


def _read_places(store: Store, since: float | None, box: str | None) -> None:
    """Finish the index by place as far back as this search goes: the service may not
    have come that far, or never have run with this file."""
    if store.places_known_from(since, box) is None:
        return
    print("sdrbox: reading once where the older messages came from ...", file=sys.stderr)
    with contextlib.suppress(sqlite3.OperationalError):  # may not be written to: as far as it is
        while store.places_known_from(since, box) is not None:
            for table in places.TABLES:
                store.index_places(table)


def cmd_search(args, out) -> int:
    store = _open_for_cli(args)
    if store is None:
        out.write("No message database yet (sdrbox serve creates it).\n")
        return 1
    try:
        f = {
            "q": " ".join(args.query),
            "kind": args.kind,
            "station": args.station,
            "since": parse_time(args.since),
            "until": parse_time(args.until),
            "box": args.box,
            "area": _area_for_cli(args),
        }
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    if f["area"]:
        _read_places(store, f["since"], f["box"])
    if args.csv:
        out.write(store.export_csv(**f, limit=args.limit))
        return 0
    res = store.search(**f, limit=args.limit, offset=args.offset)
    if args.json:
        for m in res["items"]:
            out.write(json.dumps(m) + "\n")
        return 0
    if "complete_since" in res:
        since = _fmt_ts(res["complete_since"])
        print(f"sdrbox: messages before {since} are not in the index by place", file=sys.stderr)
    if not res["items"]:
        out.write("No messages match.\n")
        return 1
    from .cli import _table

    rows = [["TIME", *(["BOX"] if args.box else []), "STATION", "KIND", "IDENT", "LABEL"]]
    for m in res["items"]:
        label = (m["label"] or "")[:50]
        where = [m["box"] or "-"] if args.box else []
        rows.append([_fmt_ts(m["time"]), *where, m["station"], m["kind"], m["ident"] or "", label])
    _table(rows, out)
    out.write(f"{len(res['items'])} of {res['total']} shown\n")
    return 0


def cmd_stats(args, out) -> int:
    store = _open_for_cli(args)
    if store is None:
        out.write("No message database yet (sdrbox serve creates it).\n")
        return 1
    s = store.stats()
    from .cli import _table

    rows = [["KIND", "COUNT", "DISTINCT", "LAST"]]
    for k, v in s["kinds"].items():
        rows.append([k, str(v["count"]), str(v["distinct"]), _fmt_ts(v["last"])])
    rows.append(["", "", "", ""])
    rows.append(["STATION", "COUNT", "", "LAST"])
    for k, v in s["stations"].items():
        rows.append([k, str(v["count"]), "", _fmt_ts(v["last"])])
    if s["boxes"]:
        rows.append(["", "", "", ""])
        rows.append(["OTHER BOX", "COUNT", "", "LAST"])
        for k, v in s["boxes"].items():
            rows.append([k, str(v["count"]), "", _fmt_ts(v["last"])])
    _table(rows, out)
    out.write(f"{logroom.human(store.own_room()['bytes'])} in {store.path}\n")
    out.write(f"{s['total']} messages\n")
    return 0

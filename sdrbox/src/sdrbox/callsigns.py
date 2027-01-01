"""Callsign log: every station heard by callsign, across decoders.

One row per callsign with when it was first and last heard, how often,
by which sdrbox stations, its country (from the callsign prefix, see
callprefixes.py: F/HB9XYZ is in France with a Swiss licence), where it
last said it was and how far that is, and your own note. Sources:

    APRS   every packet Dire Wolf decoded (message store, kind aprs)
    WSPR   wsprd / WSJT-X ALL_WSPR.TXT (the radio log's --wspr-log): calls,
           locators, best SNR, bands
    FT8, WSPR and more that OpenWebRX+ decoded (message store, kind ham, see mqtt.py)

Callsigns are told apart from APRS objects and tactical names (WIDE1,
RELAY, BEACON) by their shape; the dashboard shows only real callsigns
unless asked. Besides amateur ones these are the Swiss call signs for data on
CB (HEZ999). They are no amateur licence and never count as one. Notes and stars live in /var/lib/sdrbox/callsigns.json, keyed
by the callsign without SSID, so HB9XYZ-9 and HB9XYZ share one note.

    GET  /api/callsigns?window=7d&q=HB9&all=0
    GET  /api/callsigns/HB9XYZ-9?window=30d     what that station sent
    GET  /api/callsigns/export.csv?window=30d
    POST /api/callsigns/note   {"call": "HB9XYZ", "note": "club", "star": true}
    sdrbox calls [list] [--window 7d] [--search HB9] [--csv]
    sdrbox calls show HB9XYZ-9
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from . import callprefixes, positions
from .sensors import window_seconds

HAM = re.compile(r"^(?:[A-Z0-9]{1,4}/)?[A-Z0-9]{0,2}[A-Z][0-9]{1,2}[A-Z]{1,4}(?:/[A-Z0-9]{1,4})?$")
# What OFCOM assigns for data on CB (AEFV, article 47c: six characters). No official
# text found gives the shape: HE, a letter and three digits is how assigned ones look.
CB_DATA = re.compile(r"^HE[A-Z][0-9]{3}$")
MAX_CALL = 20  # characters of a call in an address or with a note
PORTABLE = {"P", "M", "MM", "AM", "QRP", "A", "R"}


def base_call(call: str) -> str:
    """HB9XYZ-9 -> HB9XYZ (the APRS SSID says which radio, not who)."""
    return call.split("-", 1)[0].upper()


def split_call(call: str) -> tuple[str, str | None]:
    """(call the licence is for, call or prefix that says where the station is).

    A visitor puts the prefix of the country visited in front (F/HB9XYZ, the
    CEPT form) or behind (HB9XYZ/VE3). /P, /M, /QRP or a digit behind the call
    change nothing, and /MM (at sea) and /AM (in the air) are in no country:
    then the second value is None. In front of a call, M and MM are England
    and Scotland.
    """
    parts = [p for p in base_call(call).split("/") if p]
    if not parts:
        return "", None
    behind = [p for p in parts[1:] if p not in PORTABLE and not p.isdigit()]
    if not behind:
        return parts[0], None if {"MM", "AM"} & set(parts[1:]) else parts[0]
    a, b = parts[0], behind[0]
    # The visited prefix is the shorter part. VP2E/W1A is the exception: VP2E
    # looks like a call and is longer, but it is a known prefix.
    if (a in callprefixes.AREAS) == (b in callprefixes.AREAS):
        front = len(a) <= len(b)
    else:
        front = a in callprefixes.AREAS
    return (b, a) if front else (a, b)


def is_ham(call: str) -> bool:
    return bool(HAM.match(base_call(call)))


def is_cb_data(call: str) -> bool:
    """A Swiss call sign for data on CB, such as HEZ999-1."""
    return bool(CB_DATA.match(base_call(call)))


def service(call: str) -> str | None:
    """What a call sign is for: "amateur", "cb-data", or None for any other name."""
    return "amateur" if is_ham(call) else "cb-data" if is_cb_data(call) else None


def not_amateur(call: str) -> str:
    """Why a call is refused where an amateur licence is asked for."""
    if is_cb_data(call):
        return (
            f"{call!r} is a Swiss call sign for data on CB, not an amateur one: "
            "it gives no right to send on amateur bands, and this box never sends on CB"
        )
    return f"{call!r} does not look like an amateur call sign"


def identity(call: str) -> dict[str, Any]:
    """The service and country of a call, for the table and the history."""
    kind = service(call)
    return {
        "service": kind,
        "ham": kind == "amateur",
        "country": country(call) if kind else None,
        "iso": station_in(call) if kind else None,
        "licensed_in": licensed_in(call) if kind else None,
    }


def country(call: str) -> str | None:
    """The name of the country the station is in; at sea, that of its licence."""
    home, place = split_call(call)
    hit = callprefixes.lookup(place or home)
    return hit[1] if hit else None


def station_in(call: str) -> str | None:
    """ISO code of the country the call says the station is in: FR for F/HB9XYZ."""
    place = split_call(call)[1]
    hit = callprefixes.lookup(place) if place else None
    return hit[0] if hit else None


def licensed_in(call: str) -> str | None:
    """ISO code of the country that gave the operator the call: CH for F/HB9XYZ."""
    hit = callprefixes.lookup(split_call(call)[0])
    return hit[0] if hit else None


def licence_country(call: str) -> str | None:
    """What to write in `licence: country` for this call, as a suggestion.

    The same as licensed_in, but with the country whose rules apply where a
    place has none of its own: US for KP4ABC, GB for GM0ABC and MD0ABC.
    """
    iso = licensed_in(call)
    return callprefixes.LICENSED_BY.get(iso, iso) if iso else None


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def _wspr_parser():
    try:
        from sdrdsp.inventions import wspr
    except ImportError:
        return None
    return wspr


class WsprLog:
    """Spots per callsign from ALL_WSPR.TXT, re-read only when the file changes."""

    def __init__(self, path: Path | None):
        self.path = path
        self._cache: tuple[float, list[dict]] | None = None
        self._lock = threading.Lock()

    def spots(self) -> list[dict]:
        if self.path is None:
            return []
        wspr = _wspr_parser()
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return []
        if wspr is None:
            return []
        with self._lock:
            if self._cache and self._cache[0] == mtime:
                return self._cache[1]
        from .radiolog import tail_lines

        spots = [s for s in (wspr.parse_all_wspr(ln) for ln in tail_lines(self.path)) if s]
        for s in spots:
            s["band"] = wspr.band(s["mhz"])
        with self._lock:
            self._cache = (mtime, spots)
        return spots


def _aprs_entry(row: dict, home: tuple[float, float] | None) -> dict:
    data = row["data"]
    call = row["ident"]
    path = data.get("path") or []
    e: dict[str, Any] = {
        "call": call,
        "count": row["count"],
        "first": row["first"],
        "last": row["last"],
        "stations": row["stations"],
        "sources": ["aprs"],
        "last_text": str(data.get("comment") or data.get("info") or "")[:120],
        "via": [p for p in path if p.endswith("*")] if isinstance(path, list) else [],
    }
    # The packet is read again: one stored by an older sdrbox may carry a wrong
    # place. An object's place and one passed on for another station are not
    # where this callsign is.
    pos = positions.aprs(data)
    if pos and positions.position_ident(pos, call) == call:
        e["lat"], e["lon"] = pos["lat"], pos["lon"]
        if home:
            e["km"] = round(km_between(home, (e["lat"], e["lon"])), 1)
    return e


def merge_wspr(entries: dict[str, dict], spots: list[dict], since: float) -> None:
    for s in spots:
        if s["time"] < since:
            continue
        call = str(s["tx_call"]).upper()
        e = entries.get(call)
        if e is None:
            e = entries[call] = {
                "call": call,
                "count": 0,
                "first": s["time"],
                "last": s["time"],
                "stations": [],
                "sources": [],
                "last_text": "",
                "via": [],
            }
        source = s.get("source", "wspr")
        if source not in e["sources"]:
            e["sources"].append(source)
        e["count"] += 1
        e["first"] = min(e["first"], s["time"])
        if s["time"] >= e["last"]:
            e["last"] = s["time"]
            e["locator"] = s.get("tx_loc")
            if s.get("dbm") is not None:
                e["dbm"] = s["dbm"]
        if s.get("snr") is not None:
            e["best_snr"] = max(e.get("best_snr", -99), s["snr"])
        bands = set(e.get("bands", []))
        if s["band"]:
            bands.add(s["band"])
        e["bands"] = sorted(bands)


def ham_heard(store: Any, since: float) -> list[dict]:
    """What OpenWebRX+ decoded with a callsign, in the form of the WSPR spots."""
    from .trafficmap import WsprLite

    out = []
    for ts, station, call, _label, raw in store.rows("ham", since, newest=True):
        try:
            d = json.loads(raw)
        except (TypeError, ValueError):
            continue
        mhz = d.get("freq")
        out.append(
            {
                "time": ts,
                "station": station,
                "source": str(d.get("mode") or "ham").lower(),
                "tx_call": call or "",
                "tx_loc": d.get("locator"),
                "snr": d.get("snr"),
                "dbm": d.get("dbm"),
                "mhz": mhz,
                "band": WsprLite.band(mhz) if mhz else None,
                "text": d.get("text") or "",
            }
        )
    return out


class Callsigns:
    def __init__(self, store_of, wspr: WsprLog, notes: Any, home: tuple[float, float] | None):
        self.store_of = store_of
        self.wspr = wspr
        self.notes = notes
        self.home = home

    def table(
        self, window_s: float, q: str = "", known_only: bool = True, now: float | None = None
    ) -> dict:
        now = time.time() if now is None else now
        since = now - window_s
        q = (q or "").strip().upper()
        entries: dict[str, dict] = {}
        store = self.store_of()
        if store is not None:
            for row in store.idents("aprs", since, q or None):
                entries[row["ident"]] = _aprs_entry(row, self.home)
        spots = self.wspr.spots() + (ham_heard(store, since) if store is not None else [])
        merge_wspr(entries, [s for s in spots if q in str(s["tx_call"]).upper()], since)
        notes = self.notes.load()
        out, others = [], 0
        for call, e in entries.items():
            who = identity(call)
            if known_only and not who["service"]:
                others += 1
                continue
            n = notes.get(base_call(call)) or {}
            e.update(
                base=base_call(call),
                **who,
                note=n.get("note", ""),
                star=bool(n.get("star")),
            )
            out.append(e)
        out.sort(key=lambda e: (not e["star"], -e["last"]))
        return {
            "calls": out,
            "others": others,
            "countries": len({e["country"] for e in out if e.get("country")}),
            "wspr_log": str(self.wspr.path) if self.wspr.path else None,
            "store": store is not None,
        }

    def history(self, call: str, window_s: float, limit: int = 200, now: float | None = None):
        now = time.time() if now is None else now
        since = now - window_s
        call = call.strip().upper()
        items: list[dict] = []
        store = self.store_of()
        if store is not None:
            res = store.search(kind="aprs", since=since, q=call, limit=limit)
            for m in res["items"]:
                if (m["ident"] or "").upper() != call and base_call(m["ident"] or "") != call:
                    continue
                d = m["data"]
                pos = positions.aprs(d) or {}
                items.append(
                    {
                        "time": m["time"],
                        "source": "aprs",
                        "call": m["ident"],
                        "station": m["station"],
                        "text": d.get("info") or "",
                        "path": ",".join(d.get("path") or []),
                        "lat": pos.get("lat"),
                        "lon": pos.get("lon"),
                    }
                )
        for s in self.wspr.spots():
            sc = str(s["tx_call"]).upper()
            if s["time"] >= since and (sc == call or base_call(sc) == call):
                items.append(
                    {
                        "time": s["time"],
                        "source": "wspr",
                        "call": sc,
                        "station": "",
                        "text": f"{s['band']} {s['mhz']:.6f} MHz {s['tx_loc']} {s['dbm']} dBm",
                        "snr": s.get("snr"),
                    }
                )
        for s in ham_heard(store, since) if store is not None else []:
            if s["tx_call"] == call or base_call(s["tx_call"]) == call:
                where = f"{s['band']} {s['mhz']:.6f} MHz " if s["mhz"] else ""
                items.append(
                    {
                        "time": s["time"],
                        "source": s["source"],
                        "call": s["tx_call"],
                        "station": s["station"],
                        "text": f"{where}{s['tx_loc'] or ''} {s['text']}".strip(),
                        "snr": s["snr"],
                    }
                )
        items.sort(key=lambda i: -i["time"])
        n = self.notes.load().get(base_call(call)) or {}
        return {
            "call": call,
            "base": base_call(call),
            **identity(call),
            "note": n.get("note", ""),
            "star": bool(n.get("star")),
            "items": items[:limit],
        }


def to_csv(rows: list[dict]) -> str:
    from .store import Store

    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["call", "country", "first", "last", "count", "sources", "stations", "locator", "km"]
    w.writerow([*cols, "best_snr", "note", "last_text", "service"])
    for e in rows:
        vals = []
        for c in cols:
            v = e.get(c, "")
            if c in ("first", "last") and v:
                v = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(v))
            elif isinstance(v, list):
                v = " ".join(v)
            vals.append(v)
        vals += [e.get("best_snr", ""), e.get("note", ""), e.get("last_text", ""), e.get("service")]
        w.writerow([Store._csv_cell(str(v if v is not None else "")) for v in vals])
    return buf.getvalue()


def _home(args) -> tuple[float, float] | None:
    text = getattr(args, "radio_home", "") or ""
    try:
        lat, lon = str(text).split(":")
        return float(lat), float(lon)
    except ValueError:
        return None


def make_extension(args, config, manager):
    from .extensions import Extension
    from .radiolog import WSPR_LOG
    from .userdata import JsonFile, default_file

    notes = JsonFile(default_file("callsigns.json", getattr(args, "callsign_notes", None)))
    wspr = WsprLog(Path(getattr(args, "wspr_log", None) or WSPR_LOG))

    class CallsignPanel(Extension):
        name = "callsigns"
        script = "callsigns.js"
        page = "ham"

        def __init__(self):
            self.manager = manager
            self.calls = Callsigns(
                lambda: getattr(self.manager, "message_store", None), wspr, notes, _home(args)
            )

        def attach(self, m):
            self.manager = m

        def routes(self, app):
            from fastapi import Body, HTTPException
            from fastapi.responses import Response

            def win(w: str) -> float:
                try:
                    return window_seconds(w)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from None

            def check(call: str) -> None:
                if not call or len(call) > MAX_CALL:
                    raise HTTPException(400, "call is required")

            @app.get("/api/callsigns")
            def list_calls(window: str = "7d", q: str = "", all: bool = False):
                return self.calls.table(win(window), q, known_only=not all)

            @app.get("/api/callsigns/export.csv")
            def export(window: str = "30d", q: str = "", all: bool = False):
                rows = self.calls.table(win(window), q, known_only=not all)["calls"]
                return Response(
                    to_csv(rows),
                    media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="callsigns.csv"'},
                )

            @app.post("/api/callsigns/note")
            def note(body: dict = Body(...)):  # noqa: B008
                call = base_call(str(body.get("call") or "").strip())
                check(call)
                text = str(body.get("note") or "").strip()[:200]
                entry = {k: v for k, v in (("note", text), ("star", bool(body.get("star")))) if v}
                notes.update(call, entry)
                return {"call": call, **entry}

            # Last, and with :path. F/HB9XYZ is one call, and the server decodes
            # %2F before it looks for a route.
            @app.get("/api/callsigns/{call:path}")
            def one(call: str, window: str = "30d", limit: int = 200):
                check(call := call.strip())
                return self.calls.history(call, win(window), max(1, min(limit, 1000)))

    return CallsignPanel()


def add_serve_args(parser) -> None:
    parser.add_argument(
        "--callsign-notes",
        help="where the dashboard keeps callsign notes (default /var/lib/sdrbox)",
    )


# -- CLI ------------------------------------------------------------------------


def add_commands(sub) -> None:
    p = sub.add_parser("calls", help="callsigns heard (APRS, WSPR), with notes")
    csub = p.add_subparsers(dest="calls_command")
    ls = csub.add_parser("list", help="every callsign heard in a window (the default)")
    for q in (p, ls):
        q.add_argument("--window", default="7d", help="how far back: 1h, 24h, 7d, 30d")
        q.add_argument("--search", default="", help="only callsigns containing this")
        q.add_argument("--all", action="store_true", help="also APRS objects and tactical names")
        q.add_argument("--csv", action="store_true", help="CSV like /api/callsigns/export.csv")
        q.add_argument("--db", help="database file (default from stations file)")
        q.add_argument("--wspr-log", help="ALL_WSPR.TXT to include")
    p.set_defaults(func=cmd_list)
    ls.set_defaults(func=cmd_list)
    sh = csub.add_parser("show", help="what one callsign sent")
    sh.add_argument("call")
    sh.add_argument("--window", default="30d")
    sh.add_argument("--db")
    sh.add_argument("--wspr-log")
    sh.set_defaults(func=cmd_show)


def _cli_calls(args) -> Callsigns:
    from .radiolog import WSPR_LOG
    from .store import _open_for_cli
    from .userdata import JsonFile, box_file

    store = _open_for_cli(args)
    wspr = WsprLog(Path(args.wspr_log or WSPR_LOG))
    return Callsigns(lambda: store, wspr, JsonFile(box_file("callsigns.json")), None)


def _place(e: dict) -> str:
    return (e["country"] or "") + (" (CB data)" if e["service"] == "cb-data" else "")


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def cmd_list(args, out) -> int:
    try:
        w = window_seconds(args.window)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    res = _cli_calls(args).table(w, args.search, known_only=not args.all)
    if args.csv:
        out.write(to_csv(res["calls"]))
        return 0
    if not res["calls"]:
        out.write("No callsigns heard in that window.\n")
        return 1
    from .cli import _table

    rows = [["CALL", "COUNTRY", "LAST", "COUNT", "SOURCES", "KM", "NOTE"]]
    for e in res["calls"]:
        rows.append(
            [
                ("* " if e["star"] else "") + e["call"],
                _place(e),
                _when(e["last"]),
                str(e["count"]),
                ",".join(e["sources"]),
                str(e.get("km", "")),
                e["note"][:30],
            ]
        )
    _table(rows, out)
    out.write(f"{len(res['calls'])} callsigns, {res['countries']} countries")
    out.write(f", {res['others']} other APRS names (--all)\n" if res["others"] else "\n")
    return 0


def cmd_show(args, out) -> int:
    try:
        w = window_seconds(args.window)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    res = _cli_calls(args).history(args.call, w)
    out.write(f"{res['call']}  {_place(res)}  {res['note']}\n")
    if not res["items"]:
        out.write("Not heard in that window.\n")
        return 1
    for i in res["items"]:
        extra = f" snr {i['snr']}" if i.get("snr") is not None else ""
        out.write(f"{_when(i['time'])}  {i['source']:4}  {i['call']:10} {i['text'][:80]}{extra}\n")
    return 0

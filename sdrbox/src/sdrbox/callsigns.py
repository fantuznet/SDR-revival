"""Callsign log: every station heard by callsign, across decoders.

One row per callsign with when it was first and last heard, how often,
by which sdrbox stations, its country (from the callsign prefix), where it
last said it was and how far that is, and your own note. Sources:

    APRS   every packet Dire Wolf decoded (message store, kind aprs)
    WSPR   wsprd / WSJT-X ALL_WSPR.TXT (the radio log's --wspr-log): calls,
           locators, best SNR, bands

Ham callsigns are told apart from APRS objects and tactical names (WIDE1,
RELAY, BEACON) by their shape; the dashboard shows only real callsigns
unless asked. Notes and stars live in /var/lib/sdrbox/callsigns.json, keyed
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
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

from .sensors import window_seconds

HAM = re.compile(r"^(?:[A-Z0-9]{1,3}/)?[A-Z0-9]{0,2}[A-Z][0-9]{1,2}[A-Z]{1,4}(?:/[A-Z0-9]{1,4})?$")
PORTABLE = {"P", "M", "MM", "AM", "QRP", "A", "R"}

# ITU prefixes of the countries most heard from central Europe, longest match wins.
PREFIXES: dict[str, str] = {
    "HB0": "Liechtenstein",
    "HB": "Switzerland",
    "F": "France",
    "TK": "Corsica",
    "TM": "France",
    "D": "Germany",
    "I": "Italy",
    "IS0": "Sardinia",
    "OE": "Austria",
    "G": "England",
    "M": "England",
    "2E": "England",
    "GM": "Scotland",
    "MM": "Scotland",
    "GW": "Wales",
    "MW": "Wales",
    "GI": "Northern Ireland",
    "MI": "Northern Ireland",
    "EI": "Ireland",
    "ON": "Belgium",
    "OO": "Belgium",
    "OP": "Belgium",
    "OQ": "Belgium",
    "OR": "Belgium",
    "OS": "Belgium",
    "OT": "Belgium",
    "PA": "Netherlands",
    "PB": "Netherlands",
    "PC": "Netherlands",
    "PD": "Netherlands",
    "PE": "Netherlands",
    "PF": "Netherlands",
    "PG": "Netherlands",
    "PH": "Netherlands",
    "PI": "Netherlands",
    "LX": "Luxembourg",
    "EA": "Spain",
    "EB": "Spain",
    "EC": "Spain",
    "ED": "Spain",
    "EE": "Spain",
    "EF": "Spain",
    "EG": "Spain",
    "EH": "Spain",
    "CT": "Portugal",
    "CS": "Portugal",
    "SM": "Sweden",
    "SA": "Sweden",
    "SB": "Sweden",
    "SK": "Sweden",
    "SL": "Sweden",
    "LA": "Norway",
    "LB": "Norway",
    "LC": "Norway",
    "LD": "Norway",
    "LE": "Norway",
    "OH": "Finland",
    "OG": "Finland",
    "OZ": "Denmark",
    "OU": "Denmark",
    "OV": "Denmark",
    "SP": "Poland",
    "SN": "Poland",
    "SO": "Poland",
    "SQ": "Poland",
    "SR": "Poland",
    "3Z": "Poland",
    "OK": "Czechia",
    "OL": "Czechia",
    "OM": "Slovakia",
    "HA": "Hungary",
    "HG": "Hungary",
    "S5": "Slovenia",
    "9A": "Croatia",
    "E7": "Bosnia and Herzegovina",
    "YU": "Serbia",
    "YT": "Serbia",
    "4O": "Montenegro",
    "Z3": "North Macedonia",
    "ZA": "Albania",
    "YO": "Romania",
    "YP": "Romania",
    "YQ": "Romania",
    "YR": "Romania",
    "LZ": "Bulgaria",
    "SV": "Greece",
    "SX": "Greece",
    "SY": "Greece",
    "SZ": "Greece",
    "TA": "Turkey",
    "TC": "Turkey",
    "YM": "Turkey",
    "UR": "Ukraine",
    "US": "Ukraine",
    "UT": "Ukraine",
    "UX": "Ukraine",
    "EM": "Ukraine",
    "EO": "Ukraine",
    "R": "Russia",
    "UA": "Russia",
    "EW": "Belarus",
    "ES": "Estonia",
    "YL": "Latvia",
    "LY": "Lithuania",
    "ER": "Moldova",
    "3A": "Monaco",
    "T7": "San Marino",
    "HV": "Vatican",
    "C3": "Andorra",
    "9H": "Malta",
    "5B": "Cyprus",
    "TF": "Iceland",
    "OY": "Faroe Islands",
    "OX": "Greenland",
    "K": "USA",
    "N": "USA",
    "W": "USA",
    "AA": "USA",
    "AB": "USA",
    "AC": "USA",
    "AD": "USA",
    "AE": "USA",
    "AF": "USA",
    "AG": "USA",
    "AI": "USA",
    "AJ": "USA",
    "AK": "USA",
    "KL": "Alaska",
    "KH6": "Hawaii",
    "VE": "Canada",
    "VA": "Canada",
    "VO": "Canada",
    "VY": "Canada",
    "XE": "Mexico",
    "PY": "Brazil",
    "PP": "Brazil",
    "PQ": "Brazil",
    "PR": "Brazil",
    "PS": "Brazil",
    "PT": "Brazil",
    "PU": "Brazil",
    "LU": "Argentina",
    "CE": "Chile",
    "CX": "Uruguay",
    "ZS": "South Africa",
    "CN": "Morocco",
    "7X": "Algeria",
    "3V": "Tunisia",
    "SU": "Egypt",
    "4X": "Israel",
    "4Z": "Israel",
    "A6": "United Arab Emirates",
    "VU": "India",
    "JA": "Japan",
    "JE": "Japan",
    "JF": "Japan",
    "JG": "Japan",
    "JH": "Japan",
    "JI": "Japan",
    "JJ": "Japan",
    "JK": "Japan",
    "JL": "Japan",
    "JM": "Japan",
    "JN": "Japan",
    "JO": "Japan",
    "JP": "Japan",
    "JQ": "Japan",
    "JR": "Japan",
    "JS": "Japan",
    "7J": "Japan",
    "7K": "Japan",
    "7L": "Japan",
    "7M": "Japan",
    "7N": "Japan",
    "HL": "South Korea",
    "DS": "South Korea",
    "B": "China",
    "BV": "Taiwan",
    "VR": "Hong Kong",
    "HS": "Thailand",
    "9V": "Singapore",
    "9M": "Malaysia",
    "YB": "Indonesia",
    "DU": "Philippines",
    "VK": "Australia",
    "ZL": "New Zealand",
}
# D is Germany only for DA..DR; DS/DT are South Korea.
_NOT_GERMANY = ("DS", "DT", "DU", "DV", "DW", "DX", "DY", "DZ")


def base_call(call: str) -> str:
    """HB9XYZ-9 -> HB9XYZ (the APRS SSID says which radio, not who)."""
    return call.split("-", 1)[0].upper()


def home_part(call: str) -> str:
    """The part of F/HB9XYZ/P that says where: the prefix when one is given."""
    parts = [p for p in base_call(call).split("/") if p and p not in PORTABLE and not p.isdigit()]
    if not parts:
        return base_call(call)
    return min(parts, key=len) if len(parts) > 1 else parts[0]


def is_ham(call: str) -> bool:
    return bool(HAM.match(base_call(call)))


def country(call: str) -> str | None:
    part = home_part(call)
    for n in range(min(len(part), 4), 0, -1):
        hit = PREFIXES.get(part[:n])
        if hit:
            if hit == "Germany" and part[:2] in _NOT_GERMANY:
                continue
            return hit
    return None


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
    if isinstance(data.get("lat"), int | float) and isinstance(data.get("lon"), int | float):
        e["lat"], e["lon"] = data["lat"], data["lon"]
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
        if "wspr" not in e["sources"]:
            e["sources"].append("wspr")
        e["count"] += 1
        e["first"] = min(e["first"], s["time"])
        if s["time"] >= e["last"]:
            e["last"] = s["time"]
            e["locator"] = s.get("tx_loc")
            e["dbm"] = s.get("dbm")
        if s.get("snr") is not None:
            e["best_snr"] = max(e.get("best_snr", -99), s["snr"])
        bands = set(e.get("bands", []))
        bands.add(s["band"])
        e["bands"] = sorted(bands)


class Callsigns:
    def __init__(self, store_of, wspr: WsprLog, notes: Any, home: tuple[float, float] | None):
        self.store_of = store_of
        self.wspr = wspr
        self.notes = notes
        self.home = home

    def table(
        self, window_s: float, q: str = "", hams_only: bool = True, now: float | None = None
    ) -> dict:
        now = time.time() if now is None else now
        since = now - window_s
        q = (q or "").strip().upper()
        entries: dict[str, dict] = {}
        store = self.store_of()
        if store is not None:
            for row in store.idents("aprs", since, q or None):
                entries[row["ident"]] = _aprs_entry(row, self.home)
        merge_wspr(entries, [s for s in self.wspr.spots() if q in str(s["tx_call"]).upper()], since)
        notes = self.notes.load()
        out, others = [], 0
        for call, e in entries.items():
            ham = is_ham(call)
            if hams_only and not ham:
                others += 1
                continue
            n = notes.get(base_call(call)) or {}
            e.update(
                base=base_call(call),
                ham=ham,
                country=country(call) if ham else None,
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
                items.append(
                    {
                        "time": m["time"],
                        "source": "aprs",
                        "call": m["ident"],
                        "station": m["station"],
                        "text": d.get("info") or "",
                        "path": ",".join(d.get("path") or []),
                        "lat": d.get("lat"),
                        "lon": d.get("lon"),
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
        items.sort(key=lambda i: -i["time"])
        n = self.notes.load().get(base_call(call)) or {}
        return {
            "call": call,
            "base": base_call(call),
            "ham": is_ham(call),
            "country": country(call) if is_ham(call) else None,
            "note": n.get("note", ""),
            "star": bool(n.get("star")),
            "items": items[:limit],
        }


def to_csv(rows: list[dict]) -> str:
    from .store import Store

    buf = io.StringIO()
    w = csv.writer(buf)
    cols = ["call", "country", "first", "last", "count", "sources", "stations", "locator", "km"]
    w.writerow([*cols, "best_snr", "note", "last_text"])
    for e in rows:
        vals = []
        for c in cols:
            v = e.get(c, "")
            if c in ("first", "last") and v:
                v = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(v))
            elif isinstance(v, list):
                v = " ".join(v)
            vals.append(v)
        vals += [e.get("best_snr", ""), e.get("note", ""), e.get("last_text", "")]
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

            @app.get("/api/callsigns")
            def list_calls(window: str = "7d", q: str = "", all: bool = False):
                return self.calls.table(win(window), q, hams_only=not all)

            @app.get("/api/callsigns/export.csv")
            def export(window: str = "30d", q: str = "", all: bool = False):
                rows = self.calls.table(win(window), q, hams_only=not all)["calls"]
                return Response(
                    to_csv(rows),
                    media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="callsigns.csv"'},
                )

            @app.post("/api/callsigns/note")
            def note(body: dict = Body(...)):  # noqa: B008
                call = base_call(str(body.get("call") or "").strip())
                if not call or len(call) > 20:
                    raise HTTPException(400, "call is required")
                text = str(body.get("note") or "").strip()[:200]
                entry = {k: v for k, v in (("note", text), ("star", bool(body.get("star")))) if v}
                notes.update(call, entry)
                return {"call": call, **entry}

            @app.get("/api/callsigns/{call}")
            def one(call: str, window: str = "30d", limit: int = 200):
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
    from .userdata import JsonFile, default_file

    store = _open_for_cli(args)
    wspr = WsprLog(Path(args.wspr_log or WSPR_LOG))
    return Callsigns(lambda: store, wspr, JsonFile(default_file("callsigns.json")), None)


def _when(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def cmd_list(args, out) -> int:
    try:
        w = window_seconds(args.window)
    except ValueError as exc:
        out.write(f"error: {exc}\n")
        return 2
    res = _cli_calls(args).table(w, args.search, hams_only=not args.all)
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
                e.get("country") or "",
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
    out.write(f"{res['call']}  {res['country'] or ''}  {res['note']}\n")
    if not res["items"]:
        out.write("Not heard in that window.\n")
        return 1
    for i in res["items"]:
        extra = f" snr {i['snr']}" if i.get("snr") is not None else ""
        out.write(f"{_when(i['time'])}  {i['source']:4}  {i['call']:10} {i['text'][:80]}{extra}\n")
    return 0

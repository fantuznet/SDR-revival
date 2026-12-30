"""Senders that never move, for the 3D reception map (reception.py): FM and DAB+
transmitters, amateur repeaters with DMR, TETRA or FM, amateur beacons, the VOR of the
airports, APRS digipeaters and AIS base stations.

Aircraft tell how an antenna hears the sky. These tell how it hears along the
ground, one test signal per place and band. Two things come together here:

    heard    what the experiments and decoders of the box wrote into the message
             store: who, how strong, and where they looked without hearing one
    known    who stands where, from the registers and repeater lists of the RF map
             and from what the digipeaters and base stations tell themselves,
             with the loss on the way worked out from the terrain (sdrdsp.rfmap.fixed)

So a sender that should be heard and is not can be told from one behind a hill, and
from one nobody looked for. Nothing here tunes a radio, and no service is asked.
A network whose place is not known stays out, and so does everything between 380
and 400 MHz: networks of the authorities.
"""

from __future__ import annotations

import base64
import json
import math
import re
from collections import OrderedDict
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from . import coverage, positions
from .reach3d import _median
from .reachparts import Decode, Part, day_of

if TYPE_CHECKING:
    from .receptiondemo import Demo

SILENT_HZ = (380e6, 400e6)
FM_RASTER = 50_000
DIGITAL_RASTER = 6_250
# The radio's own error included. A beacon is told by its call, so far more may be off.
SAME_HZ = {"fm": 60_000, "dmr": 6_300, "tetra": 13_000, "nav": 12_000, "beacon": 100_000,
           "repeater": 6_300, "dab": 100_000}  # fmt: skip
# What the experiment known-senders calls them (sdrdsp/known), and what is not for this part.
KNOWN = ("nav", "beacon", "repeater", "dab")
BY_LIST = ("dmr", "tetra", "nav", "repeater", "dab")  # they do not say where they are
ON_DEMAND = ("dmr", "tetra", "repeater")  # they send when somebody talks
FAR_KM = 1000.0  # a beacon from further away came by the ionosphere: no way over land
SLICE = 0.45  # of the bandwidth to each side: the edges of a slice are deaf
WITHIN_KM = 200.0
MOVED_KM = 2.0  # further from where it was: it drives about
MAX_ROWS = 40_000  # of each table
MAX_PLACES = 3000  # of APRS stations, to know a digipeater's when it turns out to be one
MAX_ASKED = 400  # ways in one question to sdrdsp
MAX_SHOWN = 260  # senders in one answer; the counts are always of all
ENOUGH_S = 3600.0  # of listening before a repeater counts as not heard: it only sends for others

# What it takes: bandwidth (Hz) and signal over noise (dB), as in static/landways.js.
NEEDS = {"fm": (200e3, 25), "dmr": (12_500, 10), "tetra": (25e3, 12), "aprs": (12_500, 10),
         "ais": (25e3, 12), "nav": (20e3, 10), "beacon": (500, 10), "repeater": (12_500, 12),
         "dab": (1.536e6, 8)}  # fmt: skip
POWER_DBM = 47.0  # 25 W and a small antenna, where no list says it
POWER_OF = {"nav": 50.0, "beacon": 40.0, "dab": 60.0}  # 100 W, 10 W, 1 kW
MAST_M = {"fm": 50.0, "dmr": 15.0, "tetra": 15.0, "aprs": 10.0, "ais": 20.0, "nav": 5.0,
          "beacon": 10.0, "repeater": 15.0, "dab": 50.0}  # fmt: skip
EDGES = {"beacon": (60e6, 100e6, 300e6, 1e9)}  # beacons are on many bands, each for itself
HERE_DBI, NOISE_FIGURE_DB, OPEN_DB = 2.0, 6.0, 10.0
SECTORS = 8
MIN_LEVELS = 5  # to know the usual level of a band
MIN_SECTOR = 3
OTHER_M = 10.0  # the height of the other station in the table of reflections


def noise_dbm(kind: str, hz: float) -> float:
    """What the band and the receiver put into the bandwidth of that signal
    (ITU-R P.372, residential)."""
    outside = 10 ** ((72.5 - 27.7 * math.log10(hz / 1e6)) / 10)
    return (
        -174
        + 10 * math.log10(NEEDS[kind][0])
        + 10 * math.log10(outside + 10 ** (NOISE_FIGURE_DB / 10))
    )


def cheapest(way: dict, echo: float | None) -> tuple[str, float]:
    """(way of the signal, loss in dB over free space)."""
    found = [("direct" if way["direct"] else "bent", way["bent"])]
    if echo is not None:
        found.append(("reflected", echo))
    if way["scattered"] is not None:
        found.append(("scattered", way["scattered"]))
    return min(found, key=lambda f: f[1])


class Echoes:
    """The loss by reflections from anywhere, out of the table of the wide terrain."""

    def __init__(self, land: dict | None):
        self.on = land is not None
        if land is None:
            return
        ways = land["ways"]
        self._rings, self._turns = land["rings"], ways["azimuths"]
        self._r0 = land["ring_m"] / 1000
        self._grow = math.log1p(land["radius_km"] / self._r0) / (self._rings - 1)
        self._db = base64.b64decode(ways["echo"])

    def at(self, deg: float, km: float) -> float | None:
        if not self.on:
            return None
        ring = round(math.log1p(km / self._r0) / self._grow)
        if ring >= self._rings:
            return None
        v = self._db[round(deg * self._turns / 360) % self._turns * self._rings + ring]
        return None if v == 255 else float(v)


class Judged(NamedTuple):
    """Every known sender, and what of them was heard, by the radio of each kind."""

    senders: list[dict]
    looks: list[tuple]  # device, kind, low, high, looks, seconds, last
    rows: list[tuple]  # device, kind, Hz, code, times, sum of levels, levels, last, ..
    radio: dict[str, str]
    unplaced: list[tuple]  # (kind, Hz, times, sum of levels, levels, last) of those without a place


class Fixed(Part):
    name = "fixed"
    tables = ("fixed_heard", "fixed_looks")
    schema = """
        CREATE TABLE IF NOT EXISTS fixed_heard (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, device TEXT NOT NULL,
            kind TEXT NOT NULL, hz INTEGER NOT NULL, who TEXT NOT NULL,
            n INTEGER NOT NULL, level REAL NOT NULL, levels INTEGER NOT NULL, ts REAL NOT NULL,
            lat REAL, lon REAL, said TEXT,
            PRIMARY KEY (setup, day, device, kind, hz, who)) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS fixed_looks (
            setup INTEGER NOT NULL, day INTEGER NOT NULL, device TEXT NOT NULL,
            kind TEXT NOT NULL, low INTEGER NOT NULL, high INTEGER NOT NULL,
            n INTEGER NOT NULL, seconds REAL NOT NULL, ts REAL NOT NULL,
            PRIMARY KEY (setup, day, device, kind, low, high)) WITHOUT ROWID;"""
    kinds = ("other", "aprs", "ais")

    def __init__(self, engine: Any):
        super().__init__(engine)
        self._heard: dict[tuple, list] = {}  # key: [n, level sum, levels, ts, lat, lon, said]
        self._looks: dict[tuple, list] = {}  # key: [n, seconds, ts]
        self._places: OrderedDict[str, tuple[float, float]] = OrderedDict()
        self._digis: dict[str, tuple[float, float] | None] | None = None
        self._ways: OrderedDict[tuple, dict] = OrderedDict()
        self._made: tuple[Demo, list[int]] | None = None  # the demo, before it was asked

    # -- collecting
    def read(self, decodes: list[Decode], setup_at: Callable[[float], int | None]) -> None:
        for d in decodes:
            setup = setup_at(d.ts)
            if setup is None:
                continue
            at = (setup, day_of(d.ts), d.device)
            if d.kind == "aprs":
                self._aprs(at, d)
            elif d.kind == "ais":
                self._ais(at, d)
            elif d.data.get("event") == "invent" and isinstance(d.data.get("result"), dict):
                self._scan(at, d)

    def _note(self, at: tuple, kind: str, hz: float, who: str, ts: float, n: int = 1,
              level: float | None = None, place: tuple[float, float] | None = None,
              said: dict | None = None) -> None:  # fmt: skip
        """Sender `who` was heard `n` times; 0: it is there, and only others heard it."""
        v = self._heard.setdefault((*at, kind, round(hz), who), [0, 0.0, 0, 0.0, None, None, None])
        v[0] += n
        if level is not None:
            v[1] += level
            v[2] += 1
        v[3] = max(v[3], ts)
        if place:
            v[4], v[5] = place
        if said:
            v[6] = json.dumps(said)

    def _look(self, at: tuple, kind: str, low: float, high: float, ts: float,
              seconds: float = 0.0) -> None:  # fmt: skip
        v = self._looks.setdefault((*at, kind, round(low), round(high)), [0, 0.0, 0.0])
        v[0] += 1
        v[1] += seconds
        v[2] = max(v[2], ts)

    def _scan(self, at: tuple, d: Decode) -> None:
        """One block of an experiment that lists what is in a slice of a band."""
        num, v, result = coverage._num, d.data, d.data["result"]
        if v.get("name") == "known-senders":
            if result.get("kind") in KNOWN:
                self._known(at, d, str(result["kind"]))
            return
        kind = {"fm-stations": "fm", "dmr": "dmr", "tetra": "tetra"}.get(v.get("name"))
        if kind is None:
            return
        found = result.get({"fm": "stations", "dmr": "channels", "tetra": "carriers"}[kind])
        for s in found if isinstance(found, list) else []:
            hz = num(s.get("frequency_hz")) if isinstance(s, dict) else None
            if hz is None or SILENT_HZ[0] <= hz < SILENT_HZ[1]:
                continue
            level = num(s.get("level_db"))
            if kind == "fm":
                said = {k: s[k] for k in ("name", "transmitter", "credit", "km", "bearing_deg")
                        if s.get(k) is not None}  # fmt: skip
                if s.get("at_least"):  # only its country is known
                    said = {k: v for k, v in said.items() if k == "name"}
                who = str(s.get("pi") or s.get("name") or "")
                self._note(at, kind, round(hz / FM_RASTER) * FM_RASTER, who, d.ts, 1, level,
                           said=said)  # fmt: skip
            elif (kind == "dmr" and s.get("type") != "simplex") or s.get("tetra"):
                code = s.get("colour_code") if kind == "dmr" else None
                who = "" if code is None else str(code)
                self._note(at, kind, round(hz / DIGITAL_RASTER) * DIGITAL_RASTER, who, d.ts, 1,
                           level)  # fmt: skip
        centre, rate, seconds = (num(v.get(k)) for k in ("freq", "rate", "seconds"))
        # With more signals than it examines, a missing one was perhaps only left out.
        if centre and rate and not result.get("capped"):
            low, high = centre - SLICE * rate, centre + SLICE * rate
            if not (low < SILENT_HZ[1] and high > SILENT_HZ[0]):
                self._look(at, kind, low, high, d.ts, seconds or 0.0)

    def _known(self, at: tuple, d: Decode, kind: str) -> None:
        """One look of the experiment for senders that are always on. Each of them says who
        it is: its name in Morse, its tone, or the code in the null symbol of DAB+."""
        num, v, result = coverage._num, d.data, d.data["result"]
        found = result.get("senders")
        for s in found if isinstance(found, list) else []:
            hz = num(s.get("frequency_hz")) if isinstance(s, dict) else None
            if hz is None or SILENT_HZ[0] <= hz < SILENT_HZ[1]:
                continue
            place = None
            if kind == "nav":
                if s.get("system") != "VOR":
                    continue  # an ILS sends along its runway: it is no test of an antenna
                who = str(s.get("name") or "")
            elif kind == "beacon":
                who = str(s.get("call") or "")
                lat, lon = num(s.get("lat")), num(s.get("lon"))
                # Four characters of a locator are an area of 200 km.
                if len(str(s.get("locator") or "")) >= 6 and lat is not None:
                    place = (lat, lon) if positions.valid(lat, lon) else None
                hz = round(hz / 1000) * 1000
            elif kind == "repeater":
                tone = num(s.get("tone"))
                who = "" if tone is None else f"{tone:.1f}"
                hz = round(hz / DIGITAL_RASTER) * DIGITAL_RASTER
            else:
                who = f"{s.get('main')}-{s.get('sub')}"
            self._note(at, kind, hz, who, d.ts, 1, num(s.get("level_db")), place)
        centre, rate, seconds = (num(v.get(k)) for k in ("freq", "rate", "seconds"))
        if centre and rate and not result.get("capped"):
            half = SLICE * rate if kind != "dab" else 100e3  # one block at a time
            self._look(at, kind, centre - half, centre + half, d.ts, seconds or 0.0)

    def _aprs(self, at: tuple, d: Decode) -> None:
        """A digipeater stands where its own beacon puts it. It is heard when it
        was the last to repeat a packet, or by its beacon itself."""
        v = d.data
        if str(v.get("info") or "").startswith("}"):
            return
        digis = self._known_digis()
        hz = self.engine._tuned(d.station) or 144.8e6
        self._look(at, "aprs", 0, 0, d.ts)
        path = v.get("path") if isinstance(v.get("path"), list) else []
        used = [str(p).strip().upper() for p in path or []]
        last = max((i for i, p in enumerate(used) if p.endswith("*")), default=-1)
        source = str(v.get("src") or v.get("from") or "").strip().upper()
        pos = positions.aprs(v)
        if source and pos and not pos.get("object"):
            here = (round(pos["lat"], 5), round(pos["lon"], 5))
            self._places[source] = here
            self._places.move_to_end(source)
            while len(self._places) > MAX_PLACES:
                self._places.popitem(last=False)
            if source in digis:
                before = digis[source]
                moved = before and coverage.distance_km(*before, *here) > MOVED_KM
                digis[source] = here
                self._note(at, "aprs", hz, source, d.ts, int(last < 0), None, here,
                           {"moves": True} if moved else None)  # fmt: skip
        if last < 0:
            return
        heard = positions.heard_station(v)
        for p in used[: last + 1]:
            call = p.rstrip("*")
            if call and not positions._ALIAS.match(call):
                digis.setdefault(call, self._places.get(call))
                self._note(at, "aprs", hz, call, d.ts, int(call == heard), None, digis[call])

    def _known_digis(self) -> dict[str, tuple[float, float] | None]:
        if self._digis is None:
            rows = self.rows(self.engine.history(), "fixed_heard",
                             "SELECT who, lat, lon, max(ts) FROM fixed_heard WHERE kind = 'aprs'"
                             " GROUP BY who")  # fmt: skip
            self._digis = {w: None if la is None else (la, lo) for w, la, lo, _ in rows}
        return self._digis

    def _ais(self, at: tuple, d: Decode) -> None:
        """A base station says where it is (message 4)."""
        v = d.data
        self._look(at, "ais", 0, 0, d.ts)
        lat, lon = coverage._num(v.get("lat")), coverage._num(v.get("lon"))
        if v.get("type") != 4 or not d.ident or lat is None or not positions.valid(lat, lon):
            return
        direct = positions.heard_direct("ais", v)
        level = coverage._num(v.get("signalpower")) if direct else None
        self._note(at, "ais", 162e6, d.ident, d.ts, int(direct), level,
                   (round(lat, 5), round(lon, 5)))  # fmt: skip

    def write(self, db: Any) -> None:
        db.executemany(
            "INSERT INTO fixed_heard VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, device, kind, hz, who) DO UPDATE SET n = n + excluded.n,"
            " level = level + excluded.level, levels = levels + excluded.levels,"
            " ts = max(ts, excluded.ts), lat = coalesce(excluded.lat, lat),"
            " lon = coalesce(excluded.lon, lon), said = coalesce(excluded.said, said)",
            [(*k, *v) for k, v in self._heard.items()],
        )
        db.executemany(
            "INSERT INTO fixed_looks VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (setup, day, device, kind, low, high) DO UPDATE SET"
            " n = n + excluded.n, seconds = seconds + excluded.seconds,"
            " ts = max(ts, excluded.ts)",
            [(*k, *v) for k, v in self._looks.items()],
        )
        self._heard.clear()
        self._looks.clear()

    def reset(self) -> None:
        self._heard.clear()
        self._looks.clear()
        self._digis = None

    def compact(self, db: Any, today: int) -> None:
        """Old days become weeks and months, as in the map itself."""
        from .reception import block

        held = (self._heard, self._looks)
        self._heard, self._looks = {}, {}
        for table, into, keys in (("fixed_heard", self._heard, 6), ("fixed_looks", self._looks, 6)):
            days = db.execute(f"SELECT DISTINCT day FROM {table}").fetchall()
            for (day,) in days:
                if block(day, today) == day:
                    continue
                for r in db.execute(f"SELECT * FROM {table} WHERE day = ?", (day,)).fetchall():
                    into[(r[0], block(day, today), *r[2:keys])] = list(r[keys:])
                    # One day at a time: two of them may fall on the same block.
                    self.write(db)
                db.execute(f"DELETE FROM {table} WHERE day = ?", (day,))
            while db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] > MAX_ROWS:
                db.execute(f"DELETE FROM {table} WHERE day = (SELECT min(day) FROM {table})")
        self._heard, self._looks = held

    # -- who is there, and what the way costs
    def _lists(self) -> tuple[str | None, Any]:
        """(folder of the RF map's registers and lists, a stamp of what is in it)."""
        from .rfmap_inputs import input_stamp

        folder = getattr(self.engine, "rfmap_dir", None)
        return str(folder) if folder else "default", input_stamp(folder, terrain=False)

    def known(self, home: tuple[float, float]) -> list[dict]:
        """The senders of the registers and repeater lists around the box."""
        return self._around((home[0], home[1]), 10.0, [], True)["senders"]

    def _around(self, home: tuple[float, float], agl: float, points: list[tuple],
                lists: bool) -> dict:  # fmt: skip
        """Known senders and the cost of every way (sdrdsp.rfmap.fixed), kept until the
        lists, the terrain or the antenna change."""
        folder, stamp = self._lists() if lists else (None, None)
        key = (home, self.engine.places, agl, stamp, folder, tuple(points))
        if key in self._ways and (stamp is not None or not lists):
            self._ways.move_to_end(key)
            return self._ways[key]
        text = ";".join(f"{la:.5f},{lo:.5f},{hz:.0f},{m:g}" for la, lo, hz, m in points)
        more = [*(["--folder", folder] if folder else []), *([f"--points={text}"] if text else [])]
        args = self.engine._terrain_args(
            "reception-fixed", home, "--agl", f"{agl:g}", "--within", f"{WITHIN_KM:g}", *more
        )
        got = self.engine.panel(args, 120.0)
        got = {"senders": got.get("senders") or [], "points": got.get("points") or []}
        self._ways[key] = got
        while len(self._ways) > 4:
            self._ways.popitem(last=False)
        return got

    def _echoes(self, home: tuple[float, float], agl: float) -> Echoes:
        from .invent import PanelError
        from .reception import ReceptionError

        if home != self.engine.home():
            return Echoes(None)
        try:
            return Echoes(self.engine.land(agl, OTHER_M, False))
        except (ReceptionError, PanelError):
            return Echoes(None)

    # -- answering
    def senders(self, days: int, setup: int | None, device: str | None) -> dict:
        home, hist = self.engine._ready()
        if self._made:
            self._fill_demo(hist)
        setups = hist.setups()
        index, place, first = self.engine._period(home, setups, setup, days)
        number = setups[index]["id"] if index >= 0 else None
        stamp = None if self.engine.demo else self._lists()[1]

        def work() -> dict:
            return self._put_together(hist, number, place, first or 0, device)

        return self.cached(hist, ("fixed", days, number, device, stamp), work)

    def _put_together(self, hist: Any, number: int | None, place: Any, first: int,
                      device: str | None) -> dict:  # fmt: skip
        got = self.judged(hist, number, place, first, device)
        if got is None:
            return self._empty(number)
        out = got.senders
        bands = [
            self._band(kind, part, got.radio.get(kind), group, got.looks)
            for (kind, part), group in _by_band(out).items()
        ]
        shown = sorted(out, key=_order)[:MAX_SHOWN]
        credits = sorted({s["credit"] for s in shown if s.get("credit")})
        return {
            "setup": number,
            "bands": bands,
            "senders": [{k: s[k] for k in TOLD if s[k] is not None} for s in shown],
            "mast_m": MAST_M,
            "more": len(out) - len(shown),
            "unplaced": len(got.unplaced),
            "credits": credits,
            "looked": True,
            "enough_s": ENOUGH_S,
            "demo": self.engine.demo,
        }

    def judged(self, hist: Any, number: int | None, place: Any, first: int,
               device: str | None = None) -> Judged | None:  # fmt: skip
        """Every known sender and what became of it; None when no radio looked for one."""
        where = " WHERE setup = ? AND day >= ? AND (? IS NULL OR device = ?)"
        args = (number, first, device, device)
        looks = self.rows(
            hist, "fixed_looks",
            "SELECT device, kind, low, high, sum(n), sum(seconds), max(ts) FROM fixed_looks"
            + where + " GROUP BY device, kind, low, high", args,
        )  # fmt: skip
        rows = self.rows(
            hist, "fixed_heard",
            "SELECT device, kind, hz, who, sum(n), sum(level), sum(levels), max(ts), lat, lon,"
            " said FROM fixed_heard" + where + " GROUP BY device, kind, hz, who", args,
        )  # fmt: skip
        # Each kind by the radio that listened to it most: two antennas are not one.
        used: dict[str, dict[str, float]] = {}
        for dev, kind, _, _, n, seconds, _ in looks:
            by = used.setdefault(kind, {})
            by[dev] = by.get(dev, 0.0) + (seconds or n)
        radio = {kind: max(sorted(by), key=lambda d: by[d]) for kind, by in used.items()}
        if not radio:
            return None
        any_radio = next(iter(radio.values()))
        heights: dict[float, list[str]] = {}
        for kind in NEEDS:
            heights.setdefault(place.height_of(radio.get(kind, any_radio)), []).append(kind)
        out: list[dict] = []
        unplaced: list[tuple] = []
        for agl, kinds in heights.items():
            mine = [r for r in rows if r[1] in kinds and r[0] == radio.get(r[1])]
            found, lost = self._judge(place.home, agl, kinds, mine,
                                      [k for k in looks if k[0] == radio.get(k[1])])  # fmt: skip
            out += found
            unplaced += lost
        return Judged(out, looks, rows, radio, unplaced)

    def _empty(self, number: int | None) -> dict:
        return {"setup": number, "bands": [], "senders": [], "more": 0, "unplaced": 0,
                "credits": [], "looked": False, "enough_s": ENOUGH_S,
                "demo": self.engine.demo}  # fmt: skip

    def _judge(self, home: tuple[float, float], agl: float, kinds: list[str], rows: list[tuple],
               looks: list[tuple]) -> tuple[list[dict], list[tuple]]:  # fmt: skip
        """The senders of some kinds, each with its way and what was heard of it, and
        those that were heard and whose place is not known."""
        own: list[dict] = []  # those whose place the box knows from what it heard
        for r in rows:
            said = json.loads(r[10]) if r[10] else {}
            s = {"kind": r[1], "hz": r[2], "name": said.get("name") or r[3], "row": r,
                 "site": said.get("transmitter"), "credit": said.get("credit"), "code": r[3],
                 "power_dbm": None, "rough": False}  # fmt: skip
            if r[8] is not None and not said.get("moves"):
                own.append(s | {"lat": r[8], "lon": r[9]})
            elif said.get("transmitter") and said.get("km") is not None:
                lat, lon = coverage.destination(*home, said["bearing_deg"], said["km"])
                own.append(s | {"lat": round(lat, 5), "lon": round(lon, 5), "rough": True})
        own = [s for s in own if s["kind"] != "beacon"
               or coverage.distance_km(*home, s["lat"], s["lon"]) <= FAR_KM]  # fmt: skip
        own = sorted(own, key=lambda s: -s["row"][7])[:MAX_ASKED]
        points = [(s["lat"], s["lon"], s["hz"], MAST_M[s["kind"]]) for s in own]
        lists = not self.engine.demo and any(k in SAME_HZ for k in kinds)
        # The demo's digipeaters are known from what was heard, like real ones.
        made = [s for s in self._demo_senders(home) if s["kind"] in kinds and s["kind"] != "aprs"]
        points += [(s["lat"], s["lon"], s["hz"], MAST_M[s["kind"]]) for s in made]
        got = self._around(home, agl, points, lists)
        # The VOR are always known: they are told once somebody looked for them.
        asked = {k[1] for k in looks}
        known = [
            s for s in got["senders"]
            if s["kind"] in kinds and (s["kind"] not in KNOWN or s["kind"] in asked)
        ]  # fmt: skip
        known += [s | w for s, w in zip(made, got["points"][len(own) :], strict=False)]
        echoes = self._echoes(home, agl)
        out = [self._costs(dict(s), echoes) for s in known]
        placed = 0
        for s, way in zip(own, got["points"], strict=False):
            row = s.pop("row")
            twin = _same_sender(out, s, row)
            if twin is None:
                if s["kind"] in BY_LIST:
                    continue
                twin = self._costs(s | way, echoes)
                out.append(twin)
            _heard(twin, row)
            placed += 1
        # Repeaters name no place: only a list tells which one it was.
        unplaced: list[tuple] = []
        for r in rows:
            twin = None
            if r[1] == "beacon" and r[8] is not None and coverage.distance_km(
                    *home, r[8], r[9]) <= FAR_KM:  # fmt: skip
                continue  # it said where it is
            if r[1] in (*BY_LIST, "beacon") or (
                r[4] and r[1] == "fm" and not (r[10] and "transmitter" in r[10])
            ):
                twin = _same_sender(out, {"kind": r[1], "hz": r[2], "code": r[3], "site": None}, r)
                if twin is not None:
                    _heard(twin, r)
            elif r[1] != "aprs" or r[8] is not None:
                continue
            # An FM signal that is on no list may be anybody who talks there.
            if twin is None and r[4] and r[1] != "repeater":
                unplaced.append((r[1], r[2], *r[4:8]))
        # Digipeaters and base stations share one frequency: there it means nothing.
        busy = {(r[1], r[2]) for r in rows if r[4] and r[1] in SAME_HZ}
        out = [s for s in out if s["km"] <= WITHIN_KM or s["n"]]
        _states(out, looks, busy)
        _against(out)
        return out, unplaced

    @staticmethod
    def _costs(s: dict, echoes: Echoes) -> dict:
        """The way of its signal, and what should arrive of it."""
        way, extra = cheapest(s, echoes.at(s["az"], s["km"]))
        power = s.get("power_dbm")
        rx = (
            (POWER_OF.get(s["kind"], POWER_DBM) if power is None else power)
            + HERE_DBI
            - s["free"]
            - extra
        )
        snr = rx - noise_dbm(s["kind"], s["hz"])
        return {
            "kind": s["kind"], "hz": s["hz"], "name": s["name"], "site": s.get("site"),
            "code": s.get("code"), "lat": s["lat"], "lon": s["lon"], "km": s["km"], "az": s["az"],
            "power_dbm": power, "credit": s.get("credit"), "rough": s.get("rough") or None,
            "way": way, "extra_db": round(extra), "snr_db": round(snr, 1),
            "margin": round(snr - NEEDS[s["kind"]][1]), "n": 0, "ts": None, "level": None,
            "against": None, "state": "never", "part": part_of(s["kind"], s["hz"]),
        }  # fmt: skip

    def _band(self, kind: str, part: int, device: str | None, group: list[dict],
              looks: list[tuple]) -> dict:  # fmt: skip
        """What one band says: counts, directions, how long it was listened to."""
        mine = [k for k in looks if k[0] == device and k[1] == kind]
        if kind not in ("fm", "aprs", "ais"):
            mine = [k for k in mine if part_of(kind, k[3]) == part]
        count = {st: sum(s["state"] == st for s in group) for st in STATES}
        should = [s for s in group if _should(s)]
        sectors = []
        for i in range(SECTORS):
            inside = [s for s in group if int((s["az"] + 22.5) % 360 / 45) == i]
            due = [s for s in inside if _should(s)]
            off = [s["against"] for s in inside if s["against"] is not None]
            sectors.append({
                "az": 45 * i, "due": len(due), "heard": sum(s["n"] > 0 for s in due),
                "levels": len(off),
                "against": round(_median(off), 1) if len(off) >= MIN_SECTOR else None,
            })  # fmt: skip
        return {
            "kind": kind, "part": part, "device": device if mine else None,
            "low_hz": min(s["hz"] for s in group), "high_hz": max(s["hz"] for s in group),
            "known": len(group), "count": count, "due": len(should),
            "due_heard": sum(s["n"] > 0 for s in should),
            "odd": sum(s["n"] > 0 and s["margin"] < 0 for s in group),
            "looks": sum(k[4] for k in mine), "seconds": round(sum(k[5] for k in mine)),
            "last": max((k[6] for k in mine), default=None),
            "levels": sum(s["against"] is not None for s in group), "sectors": sectors,
            "power": any(s["power_dbm"] is not None for s in group),
        }  # fmt: skip

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import Query

        from .reception import MAX_DAYS

        @app.get("/api/reception/fixed")
        async def fixed(
            days: int = Query(30, ge=0, le=MAX_DAYS),
            setup: int | None = None,
            device: str | None = Query(None, max_length=80),
        ):
            return await ask(self.senders, days, setup, device or None)

    # -- the demo
    def demo(self, demo: Demo, setups: list[int]) -> None:
        """What was heard needs the loss on every way: worked out when somebody asks."""
        self._made = (demo, setups)

    def _demo_senders(self, home: tuple[float, float]) -> list[dict]:
        return demo_senders(home) if self.engine.demo else []

    def _fill_demo(self, hist: Any) -> None:
        """What the made-up antennas would have heard of the made-up senders."""
        import random

        with self._lock:
            if self._made is None:
                return
            demo, setups = self._made
            some = demo_senders(demo.home)
            device = demo.devices[1]
            agl = demo.place.height_of(device)
            points = [(s["lat"], s["lon"], s["hz"], MAST_M[s["kind"]]) for s in some]
            ways = self._around(demo.home, agl, points, False)["points"]
            echoes, rng = self._echoes(demo.home, agl), random.Random(7)
            moved = demo.now - demo.MOVED_DAYS_AGO * 86400
            for i, setup in enumerate(setups):
                start = (demo.now - demo.DAYS * 86400, moved)[i]
                for day in range(0, 6, 2):
                    ts = start + (day + 0.4) * 86400
                    at = (setup, day_of(ts), device)
                    for mhz in range(88, 104, 2):
                        self._look(at, "fm", (mhz - 1) * 1e6, (mhz + 1) * 1e6, ts, 3.0)
                    self._look(at, "dmr", 437.7e6, 439.9e6, ts, 2400.0)
                    self._look(at, "aprs", 0, 0, ts)
                    for s, way in zip(some, ways, strict=False):
                        c = self._costs(s | way, echoes)
                        got = c["snr_db"] + s["better"] + rng.gauss(0, 1.5)
                        got += demo.pattern(i, s["az"], 0.3)
                        # Its antenna is made for 145 MHz, and the cable is long.
                        got -= {"dmr": 17.0, "fm": 3.0}.get(s["kind"], 0.0)
                        heard = got >= NEEDS[s["kind"]][1]
                        if s["kind"] == "aprs":
                            self._note(at, "aprs", s["hz"], s["name"], ts, int(heard), None,
                                       (s["lat"], s["lon"]))  # fmt: skip
                        elif heard and _covered(s, self._looks, at):
                            self._note(at, s["kind"], s["hz"], s["code"], ts, 1, got)
            hist.save(self.write)
            self._made = None


TOLD = ("kind", "part", "hz", "name", "site", "lat", "lon", "km", "az", "power_dbm", "rough", "way",
        "extra_db", "margin", "n", "ts", "level", "against", "state")  # fmt: skip
STATES = ("heard", "missing", "unsure", "hidden", "masked", "few", "never")
RANK = {"missing": 0, "heard": 1, "unsure": 2, "few": 3, "never": 4, "masked": 5, "hidden": 6}


def _should(s: dict) -> bool:
    """It should be heard, and there was a chance to."""
    return s["margin"] >= OPEN_DB and s["state"] in ("heard", "missing")


def _order(s: dict) -> tuple:
    """Worth attention first: due and not heard, then heard although hidden, weak ones."""
    if s["n"]:
        return (1, 0 if s["margin"] < 0 else 1, s["against"] if s["against"] is not None else 99.0)
    return (RANK[s["state"]], 0, -s["margin"])


def part_of(kind: str, hz: float) -> int:
    """The senders of one kind on bands far apart are judged each for themselves."""
    return sum(hz > edge for edge in EDGES.get(kind, (300e6,)))


def _by_band(senders: Iterable[dict]) -> dict[tuple[str, int], list[dict]]:
    out: dict[tuple[str, int], list[dict]] = {}
    for kind in NEEDS:
        for s in senders:
            if s["kind"] == kind:
                out.setdefault((kind, part_of(kind, s["hz"])), []).append(s)
    return out


def _same_sender(out: list[dict], s: dict, row: tuple) -> dict | None:
    """The known sender this one is: on the same frequency, with the same code or at the
    same site; of several, the one that arrives strongest."""
    kind = s["kind"]
    if kind not in SAME_HZ:
        return None
    near = [o for o in out if o["kind"] == kind and abs(o["hz"] - s["hz"]) <= SAME_HZ[kind]]
    if kind == "fm":
        site = [o for o in near if s["site"] and o["site"] == s["site"]]
        near = site or [o for o in near if s["code"] and str(o["code"] or "") == s["code"]]
    elif (kind == "dmr" and s["code"]) or kind == "repeater":
        near = [o for o in near if o["code"] is None or str(o["code"]) == s["code"]]
    elif kind == "nav" and s["code"]:
        near = [o for o in near if str(o["code"]) == s["code"]]
    elif kind == "beacon":
        near = [o for o in near if _call(o["name"]) == _call(s["code"])]
    elif kind == "dab":
        exact = [o for o in near if o["code"] == s["code"]]
        # Without its code on a list it is that one only when no other can be it.
        near = exact or [o for o in near if o["margin"] >= 0]
        if not exact and (len(near) != 1 or near[0]["code"]):
            return None
    return max(near, key=lambda o: o["snr_db"], default=None)


def _call(name: Any) -> str:
    """The callsign of a beacon: HB9F/B and HB9F are one."""
    found = re.search(r"[A-Z0-9]{1,2}[0-9][A-Z]{1,4}", str(name or "").upper())
    return found[0] if found else ""


def _heard(s: dict, row: tuple) -> None:
    """Add a row of what was heard to its sender."""
    n, total, levels, ts = row[4:8]
    if n:
        before = s["n"]
        level = total / levels if levels else None
        if level is not None and s["level"] is not None:
            level = (s["level"] * before + level * n) / (before + n)
        s["n"], s["level"] = before + n, s["level"] if level is None else round(level, 1)
        s["ts"] = max(s["ts"] or 0.0, ts)
    s["known"] = True


def _covered(s: dict, looks: Iterable, at: tuple = ()) -> bool:
    """Did a slice reach over its frequency?"""
    for k in looks:
        kind, low, high = k[len(at) : len(at) + 3] if at else (k[1], k[2], k[3])
        if (not at or k[: len(at)] == at) and kind == s["kind"] and (
            high == 0 or low <= s["hz"] <= high
        ):  # fmt: skip
            return True
    return False


def _states(out: list[dict], looks: list[tuple], busy: set[tuple[str, int]]) -> None:
    """Heard, due and not heard, hidden .. of every sender.

    busy: (kind, Hz) where something was heard."""
    fm: dict[int, list[dict]] = {}
    for s in out:
        if s["kind"] == "fm":
            fm.setdefault(round(s["hz"] / FM_RASTER), []).append(s)

    def under(s: dict) -> bool:
        """A stronger station on its frequency or beside it."""
        k = round(s["hz"] / FM_RASTER)
        for step, more in ((0, 0.0), (1, 5.0), (2, 10.0), (3, 20.0), (4, 30.0)):
            for o in {id(o): o for j in (k - step, k + step) for o in fm.get(j, ())}.values():
                if o is not s and o["snr_db"] > s["snr_db"] + more:
                    return True
        return False

    for s in out:
        known = s.pop("known", False)
        listened = [k for k in looks if _covered(s, [k])]
        if s["n"]:
            s["state"] = "heard"
        elif not listened and not known:
            s["state"] = "never"
        elif s["margin"] < 0:
            s["state"] = "hidden"
        elif s["kind"] == "fm" and under(s):
            s["state"] = "masked"
        elif s["kind"] in ON_DEMAND and sum(k[5] for k in listened) < ENOUGH_S:
            s["state"] = "few"
        elif s["margin"] < OPEN_DB or (s["kind"], s["hz"]) in busy:
            s["state"] = "unsure"  # hardly strong enough, or somebody else was heard there
        else:
            s["state"] = "missing"


def _against(out: list[dict]) -> None:
    """The level of each against what the way lets through, relative to the middle of its
    band: the levels themselves are not calibrated."""
    for group in _by_band(out).values():
        off = [(s, s["level"] - s["snr_db"]) for s in group
               if s["n"] and s["level"] is not None and not s["rough"]]  # fmt: skip
        middle = _median([v for _, v in off]) if len(off) >= MIN_LEVELS else None
        for s, v in off if middle is not None else ():
            s["against"] = round(v - middle, 1)


# Made-up senders on the hills of the made-up landscape: (direction, km away, power in dBm,
# dB better than the terrain says).
DEMO = {
    "fm": (
        (0, 67.6, 57, 0), (12, 14.6, 50, 0), (24, 16.2, 50, 0), (36, 13.0, 50, 0), (48, 53.8, 57, 0),
        (60, 9.2, 50, 0), (84, 8.1, 40, 0), (108, 8.4, 50, 0), (120, 17.2, 50, 12), (132, 54.1, 57, 0),
        (144, 13.3, 50, 0), (156, 15.7, 50, 0), (168, 108.3, 57, 0), (192, 7.9, 50, 0),
        (204, 7.6, 50, 0), (216, 24.8, 59, 0), (211, 10.0, 56, 0), (207, 14.0, 60, 0),
        (240, 15.3, 50, 0), (252, 25.0, 50, 0), (276, 58.5, 57, 0), (288, 68.4, 57, 0),
        (300, 50.0, 57, 0), (312, 58.8, 57, 0), (324, 56.5, 57, 0), (348, 50.0, 57, 0),
    ),
    "dmr": (
        (12, 37.1, None, 0), (24, 16.2, None, 0), (60, 27.9, None, 0), (72, 8.4, None, 0),
        (156, 32.1, None, 0), (168, 37.1, None, 0), (192, 43.8, None, 0), (204, 47.1, None, 0),
        (264, 66.3, None, 0), (288, 54.4, None, 0), (324, 56.5, None, 0), (348, 68.0, None, 0),
        (300, 63.8, None, 0), (336, 57.9, None, 0),
    ),
    "aprs": (
        (0, 60.0, None, 0), (96, 51.2, None, 0), (120, 17.2, None, 0), (168, 37.1, None, 0),
        (204, 47.1, None, 0), (216, 24.8, None, 0), (264, 66.3, None, 0), (300, 63.8, None, 0),
        (324, 24.7, None, 0),
    ),
}  # fmt: skip


def demo_senders(home: tuple[float, float]) -> list[dict]:
    """Made-up senders around the made-up antenna, always the same."""
    out = []
    for kind, some in DEMO.items():
        for i, (az, km, power, better) in enumerate(some):
            lat, lon = coverage.destination(*home, az, km)
            hz, name, code = {
                "fm": (88.3e6 + i * 0.7e6, f"Demo FM {chr(65 + i)}", f"D{i:03X}"),
                # The last two are outside the slice the demo listened to.
                "dmr": ((438.0 if i < 12 else 430.0) * 1e6 + i * 137_500, f"DEMO-R{i + 1}",
                        str(i % 15)),
                "aprs": (144.8e6, f"DEMO-{i + 1}", ""),
            }[kind]  # fmt: skip
            out.append({
                "kind": kind, "hz": round(hz), "name": name, "site": None, "code": code,
                "lat": round(lat, 5), "lon": round(lon, 5), "az": az, "power_dbm": power,
                "better": better,
            })  # fmt: skip
    return out

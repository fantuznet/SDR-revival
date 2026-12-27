"""Weather balloons as a test of the antenna, for the 3D reception map (reception.py).

A radiosonde sends the same signal from the ground to 30 km, slowly and on a
fixed clock. The decoder (sdrdsp.sonde.tally) counts the frames it heard and
those that were sent while it listened. Here they are kept along the way of each
flight, and put together: the share received at every height above the horizon.

A flight is a list of points, one a minute. Each holds the frames since the point
before, so a gap in the reception is a pair of points with few frames, or with
a long time between them. What was sent before the first and after the last
reception is not known, and not counted as missed.
"""

from __future__ import annotations

import itertools
import json
import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from . import coverage
from .reach3d import KR_KM, Place, classify, elevation
from .reachparts import Decode, Part

if TYPE_CHECKING:
    from .receptiondemo import Demo

FREQ = 403e6  # Hz, when a line does not say
NEW_FLIGHT_S = 3 * 3600.0  # of silence: the same number again is another flight
STEP_S = 60.0  # between two points
GAP_S = 30.0  # of silence: a point on both sides of it
MAX_POINTS = 240  # of a flight; a longer one has them further apart
MAX_FLIGHTS = 200
STILL_MS, STILL_KM = 0.5, 1.0  # hardly up or down, and no further: before the start, or landed
BURST_M = 500.0  # below the highest point: it has burst
EL_EDGES = (-90, 0, 1, 2, 3, 5, 10, 20, 30, 45, 60, 75, 90)  # degrees above the horizon
KM_EDGES = (0, 25, 50, 100, 150, 200, 300, 450)
OVERHEAD_DEG = 45
ENOUGH = 100  # frames, to say a share
SURE = 0.9
WORSE = 0.1  # this much less than in the good heights: overhead is a weak side

T, LAT, LON, ALT, GOT, SENT = range(6)  # of a point; T in seconds since the first one


def line_of_sight_m(deg: float, km: float) -> float:
    """How far above the antenna (m) something at `km` stands at that elevation."""
    return 1000 * (km * math.tan(math.radians(deg)) + km * km / (2 * KR_KM))


def _still(seconds: float, rise_m: float, km: float) -> bool:
    return abs(rise_m) < STILL_MS * seconds and km < STILL_KM


class Flight:
    """One sonde on its way, as it is heard."""

    def __init__(self, first: float, kept: dict | None = None):
        self.first = first
        self.last = first
        self.about: dict[str, Any] = {}
        self.counted: list[int] | None = None  # what the decoder had counted at the last line
        self.points: list[list] = []
        self.step = STEP_S
        self.row: int | None = None
        if kept:
            self.about, self.counted, self.points = kept["about"], kept["counted"], kept["points"]
            self.step = kept["step"]
            self.last = first + (self.points[-1][T] if self.points else 0)

    def kept(self) -> str:
        return json.dumps(
            {"about": self.about, "counted": self.counted, "points": self.points,
             "step": self.step}, separators=(",", ":"),
        )  # fmt: skip

    def _frames(self, data: dict) -> tuple[int, int]:
        """(heard, sent) since the line before."""
        now = [coverage._num(data.get(k)) for k in ("frames_heard", "frames_possible")]
        if None in now:
            return 0, 0
        before, self.counted = self.counted, [int(v) for v in now]  # type: ignore[arg-type]
        if before is None or any(a < b for a, b in zip(self.counted, before, strict=True)):
            return 0, 0  # the first line, or a decoder that was started again
        return self.counted[0] - before[0], self.counted[1] - before[1]

    def add(self, ts: float, data: dict) -> None:
        got, sent = self._frames(data)
        at = round(ts - self.first, 1)
        here = [at, round(data["lat"], 4), round(data["lon"], 4), round(data["alt"]), got, sent]
        self.about |= {k: data[k] for k in ("make", "model", "freq") if data.get(k)}
        silent = ts - self.last
        self.last = max(self.last, ts)
        if len(self.points) > 1:
            a, b = self.points[-2:]
            km = coverage.distance_km(a[LAT], a[LON], here[LAT], here[LON])
            still = _still(max(self.step, at - a[T]), here[ALT] - a[ALT], km)
            if still or (at - a[T] <= self.step and silent <= GAP_S):
                here[GOT] += b[GOT]
                here[SENT] += b[SENT]
                self.points[-1] = here
                return
        self.points.append(here)
        if len(self.points) > MAX_POINTS:
            self._thin()

    def _thin(self) -> None:
        """Every second point, with the frames of the one that goes."""
        first, *rest = self.points
        out = [first]
        for a, b in zip(rest[::2], rest[1::2], strict=False):
            out.append([*b[:GOT], a[GOT] + b[GOT], a[SENT] + b[SENT]])
        if len(rest) % 2:
            out.append(rest[-1])
        self.points = out
        self.step *= 2


def _new_bins(edges: tuple) -> list[list[int]]:
    """[heard, sent in direct sight, heard, sent with land in the way] of each."""
    return [[0, 0, 0, 0] for _ in edges[1:]]


def _bin(edges: tuple, value: float) -> int:
    return max(0, min(sum(value >= e for e in edges) - 1, len(edges) - 2))


def _ranges(edges: tuple, bins: list[list[int]]) -> list[dict]:
    """Those with frames in them."""
    return [
        {"from": a, "to": b, "heard": v[0], "sent": v[1], "hidden_heard": v[2],
         "hidden_sent": v[3]}
        for a, b, v in zip(edges, edges[1:], bins, strict=False)
        if v[1] or v[3]
    ]  # fmt: skip


def verdict(bins: list[list[int]]) -> dict:
    """What the shares by elevation say, all of them in direct sight.

    sure: from which elevation up to which the frames come through, for the run of
    heights with the most frames. weak: the height below 45 degrees with the
    smallest share. overhead: the share above that, and whether it is a weak side."""

    def share(rows: list[list[int]]) -> float | None:
        sent = sum(r[1] for r in rows)
        return sum(r[0] for r in rows) / sent if sent >= ENOUGH else None

    known = [(i, s) for i, b in enumerate(bins) if (s := share([b])) is not None]
    runs: list[list[int]] = [[]]
    for i, s in known:
        if s >= SURE:
            runs[-1].append(i)
        else:
            runs.append([])
    run = max(runs, key=lambda r: sum(bins[i][1] for i in r))

    def told(a: int, b: int) -> dict:
        return {"from": EL_EDGES[a], "to": EL_EDGES[b + 1], "share": share(bins[a : b + 1])}

    high = _bin(EL_EDGES, OVERHEAD_DEG)
    low = [(s, i) for i, s in known if i < high]
    out: dict[str, Any] = {
        "sent": sum(b[1] + b[3] for b in bins),
        "sure": told(run[0], run[-1]) if run else None,
        "weak": told(min(low)[1], min(low)[1]) if low and min(low)[0] < SURE else None,
        "best": None,
    }
    if known and not run:
        out["best"] = told(*[max(known, key=lambda v: v[1])[0]] * 2)
    over, below = share(bins[high:]), share(bins[_bin(EL_EDGES, 5) : high])
    out["overhead"] = {
        "from": OVERHEAD_DEG,
        "share": over,
        "below": below,
        "weak": None if over is None or below is None else over < below - WORSE,
    }
    return out


class Balloons(Part):
    name = "balloon"
    tables = ("balloons",)
    schema = """CREATE TABLE IF NOT EXISTS balloons (
        id INTEGER PRIMARY KEY, setup INTEGER NOT NULL, device TEXT NOT NULL,
        serial TEXT NOT NULL, first REAL NOT NULL, last REAL NOT NULL, data TEXT NOT NULL,
        UNIQUE (setup, device, serial, first));"""
    kinds = ("other",)

    def __init__(self, engine: Any):
        super().__init__(engine)
        self._open: dict[tuple, Flight] = {}  # in the air, as far as the box knows
        self._changed: dict[tuple, Flight] = {}
        self._sums: dict[tuple, dict] = {}  # of each flight, worked out once

    # -- collecting
    def read(self, decodes: list[Decode], setup_at: Callable[[float], int | None]) -> None:
        for d in decodes:
            v = d.data
            if v.get("type") != "radiosonde" or not d.ident:
                continue
            place = [coverage._num(v.get(k)) for k in ("lat", "lon", "alt")]
            setup = setup_at(d.ts)
            if None in place or setup is None:
                continue
            key = (setup, d.device, d.ident)
            flight = self._open.get(key) or self._load(key)
            if flight is None or d.ts - flight.last > NEW_FLIGHT_S:
                flight = Flight(d.ts)
            self._open[key] = flight
            if d.ts >= flight.last:
                flight.add(d.ts, {**v, "lat": place[0], "lon": place[1], "alt": place[2]})
                self._changed[(*key, flight.first)] = flight

    def _load(self, key: tuple) -> Flight | None:
        """The newest flight with this number: the box was started again meanwhile."""
        rows = self.rows(
            self.engine.history(), "balloons",
            "SELECT first, data FROM balloons WHERE setup = ? AND device = ? AND serial = ?"
            " ORDER BY first DESC LIMIT 1", key,
        )  # fmt: skip
        return Flight(rows[0][0], json.loads(rows[0][1])) if rows else None

    def write(self, db: Any) -> None:
        for key, f in self._changed.items():
            db.execute(
                "INSERT INTO balloons (setup, device, serial, first, last, data)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT (setup, device, serial, first)"
                " DO UPDATE SET last = excluded.last, data = excluded.data",
                (*key, f.last, f.kept()),
            )
        self._changed.clear()
        newest = max((f.last for f in self._open.values()), default=0.0)
        for key in [k for k, f in self._open.items() if newest - f.last > NEW_FLIGHT_S]:
            del self._open[key]

    def compact(self, db: Any, today: int) -> None:
        db.execute(
            "DELETE FROM balloons WHERE id NOT IN"
            " (SELECT id FROM balloons ORDER BY last DESC LIMIT ?)",
            (MAX_FLIGHTS,),
        )

    def reset(self) -> None:
        self._open.clear()
        self._changed.clear()

    # -- answering
    def _points(self, points: list[list], place: Place, device: str, freq: float) -> list[dict]:
        """Where each point is, seen from the antenna."""
        sight, agl = place.sight(device)
        base = place.ground_m + agl
        out = []
        for p in points:
            km = max(0.05, coverage.distance_km(*place.home, p[LAT], p[LON]))
            az = coverage.bearing_deg(*place.home, p[LAT], p[LON])
            deg = elevation(km, p[ALT] - base)
            path, _ = classify(sight, az, km, deg, freq)
            limit = max(-90.0, sight.limit(az, km)[0])
            out.append({
                "t": p[T], "lat": p[LAT], "lon": p[LON], "alt": p[ALT],
                "km": round(km, 1), "az": round(az, 1), "deg": round(deg, 2), "path": path,
                # The lowest height there that the antenna sees over the land.
                "clear_m": None if limit <= -90 else round(base + line_of_sight_m(limit, km)),
                "skyline": round(sight.limit(az)[0], 2),
                "heard": p[GOT], "sent": p[SENT],
            })  # fmt: skip
        return out

    def _sum(self, row: tuple, place: Place) -> dict:
        """One flight in short, and its frames by elevation and distance."""
        ident, device, serial, first, last, text = row
        key = (ident, last, place.home, self.engine.places, round(place.height_of(device), 1))
        if key in self._sums:
            return self._sums[key]
        kept = json.loads(text)
        about = kept["about"]
        points = self._points(kept["points"], place, device, about.get("freq") or FREQ)
        el, far = _new_bins(EL_EDGES), _new_bins(KM_EDGES)
        for a, b in itertools.pairwise(points):
            km = coverage.distance_km(a["lat"], a["lon"], b["lat"], b["lon"])
            if _still(b["t"] - a["t"], b["alt"] - a["alt"], km):
                continue  # it stands on the ground, and would outweigh the flight
            side = 0 if (a if a["deg"] < b["deg"] else b)["path"] == "direct" else 2
            for bins, i in (
                (el, _bin(EL_EDGES, (a["deg"] + b["deg"]) / 2)),
                (far, _bin(KM_EDGES, (a["km"] + b["km"]) / 2)),
            ):
                bins[i][side] += b["heard"]
                bins[i][side + 1] += b["sent"]
        k = max(range(len(points)), key=lambda i: points[i]["alt"])
        top, furthest = points[k], max(points, key=lambda p: p["km"])
        burst = any(p["alt"] < top["alt"] - BURST_M for p in points[k:])
        up, down = points[: k + 1], points[k:] if burst else []
        rose = top["alt"] - up[0]["alt"] > BURST_M

        def end(p: dict) -> dict:
            return {x: p[x] for x in ("deg", "km", "az", "alt", "skyline")}

        out = {
            "id": ident, "serial": serial, "device": device, "model": about.get("model"),
            "make": about.get("make"), "freq": about.get("freq"), "first": first, "last": last,
            "top_m": top["alt"], "burst": burst, "far": end(furthest),
            "steepest": round(max(p["deg"] for p in points), 1),
            "up": end(min(up, key=lambda p: p["deg"])) if rose else None,
            "down": end(min(down, key=lambda p: p["deg"])) if down else None,
            "heard": sum(p["heard"] for p in points), "sent": sum(p["sent"] for p in points),
            "bins": (el, far),
        }  # fmt: skip
        while len(self._sums) >= 2 * MAX_FLIGHTS:
            del self._sums[next(iter(self._sums))]
        self._sums[key] = out
        return out

    def _place(self, setup: int | None, days: int) -> tuple[Any, int | None, Place, int | None]:
        """(history, which antenna setup, its place, first day)."""
        home, hist = self.engine._ready()
        setups = hist.setups()
        index, place, first = self.engine._period(home, setups, setup, days)
        return hist, setups[index]["id"] if index >= 0 else None, place, first

    def flights(self, days: int, setup: int | None, device: str | None) -> dict:
        hist, number, place, first = self._place(setup, days)

        def work() -> dict:
            rows = self.rows(
                hist, "balloons",
                "SELECT id, device, serial, first, last, data FROM balloons WHERE setup = ?"
                " AND last >= ? AND (? IS NULL OR device = ?) ORDER BY last DESC LIMIT ?",
                (number, (first or 0) * 86400.0, device, device, MAX_FLIGHTS),
            )  # fmt: skip
            sums = [self._sum(r, place) for r in rows]
            el, far = _new_bins(EL_EDGES), _new_bins(KM_EDGES)
            for s in sums:
                for into, bins in zip((el, far), s["bins"], strict=True):
                    for a, b in zip(into, bins, strict=True):
                        a[:] = [x + y for x, y in zip(a, b, strict=True)]
            return {
                "setup": number,
                "flights": [{k: v for k, v in s.items() if k != "bins"} for s in sums],
                "uncounted": sum(not s["sent"] for s in sums),
                "elevation": _ranges(EL_EDGES, el),
                "distance": _ranges(KM_EDGES, far),
                "enough": ENOUGH,
                "verdict": verdict(el) | {
                    way: _lowest([s[way] for s in sums if s[way]]) for way in ("up", "down")
                },
                "terrain": bool(sums) and place.sight(sums[0]["device"])[0].terrain,
                "demo": self.engine.demo,
            }  # fmt: skip

        return self.cached(hist, ("balloons", days, number, device), work)

    def flight(self, ident: int) -> dict | None:
        """The way of one flight."""
        from .reception import ReceptionError

        _, hist = self.engine._ready()
        rows = self.rows(
            hist, "balloons",
            "SELECT setup, id, device, serial, first, last, data FROM balloons WHERE id = ?",
            (ident,),
        )  # fmt: skip
        if not rows:
            raise ReceptionError("This flight is no longer kept.")
        _, _, place, _ = self._place(rows[0][0], 0)
        row = rows[0][1:]
        short = self._sum(row, place)
        kept = json.loads(row[-1])
        points = self._points(kept["points"], place, row[1], short["freq"] or FREQ)
        return {**{k: v for k, v in short.items() if k != "bins"}, "points": points,
                "gap_s": max(GAP_S, 1.5 * kept["step"])}  # fmt: skip

    def routes(self, app: Any, ask: Callable) -> None:
        from fastapi import Query

        from .reception import MAX_DAYS

        @app.get("/api/reception/balloons")
        async def balloons(
            days: int = Query(30, ge=0, le=MAX_DAYS),
            setup: int | None = None,
            device: str | None = Query(None, max_length=80),
        ):
            return await ask(self.flights, days, setup, device or None)

        @app.get("/api/reception/balloon")
        async def balloon(id: int = Query(ge=1, lt=2**63)):
            return await ask(self.flight, id)

    # -- the demo
    def demo(self, demo: Demo, setups: list[int]) -> None:
        """The balloons of the made-up receptions, with the frames that antenna gets."""
        lines, moved = [], demo.now - demo.MOVED_DAYS_AGO * 86400
        for k, (serial, start, az, drift) in enumerate(demo.balloons):
            lines += demo_flight(demo, k, serial, start, az, drift)
        self.read(lines, lambda ts: setups[int(ts >= moved)])


def _lowest(ends: list[dict]) -> dict | None:
    """The middle one of the lowest places, by elevation."""
    if not ends:
        return None
    return {**sorted(ends, key=lambda e: e["deg"])[len(ends) // 2], "flights": len(ends)}


def demo_flight(demo: Demo, k: int, serial: str, start: float, az: float, drift: float,
                every: float = 15.0) -> list[Decode]:  # fmt: skip
    """The lines a decoder would have written: up to about 30 km, then down on a
    parachute that is slow in the thick air."""
    import random

    rng = random.Random(f"{demo.now}{k}")
    device, up = demo.devices[1], 92 + 4 * rng.random()
    sight, agl = demo.place.sight(device)
    base = demo.place.ground_m + agl
    out, heard, sent, t, alt = [], 0, 0, 0.0, 0.0
    ground = demo.place.ground_m - 200
    while t < 4 * 3600:
        minute = t / 60
        if minute <= up:
            alt = 600 + 310 * minute
        else:
            alt -= every * 5.5 * math.exp(alt / 15_000)
            if alt <= ground:
                break
        way = (az - drift * minute * 0.8) % 360
        km = abs(38.0 - drift * minute * 0.5) + 3
        deg = elevation(km, alt - base)
        _, lost = classify(sight, way, km, deg, FREQ)
        slant = math.hypot(km, (alt - base) / 1000)
        margin = 6.0 - 20 * math.log10(slant / 40) - lost + rng.gauss(0, 1.5)
        margin += demo.pattern(int(start + t >= demo.now - demo.MOVED_DAYS_AGO * 86400), way, deg)
        chance = 1 / (1 + math.exp(-min(50.0, max(-50.0, 1.4 * margin))))
        got = sum(rng.random() < chance for _ in range(12))
        if heard or got:
            heard, sent = heard + got, sent + 12
        if got:
            lat, lon = coverage.destination(*demo.home, way, km)
            data = {
                "type": "radiosonde", "make": "Vaisala", "model": "RS41-SG", "freq": 402_700_000,
                "lat": lat, "lon": lon, "alt": alt, "frames_heard": heard, "frames_possible": sent,
            }  # fmt: skip
            out.append(Decode(start + t, "demo", device, "other", serial, data))
        t += every
    return out

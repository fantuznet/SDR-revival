"""Aircraft that are never heard: how much too high the map's own count is.

The map knows an aircraft only when it was heard at least now and then
(reachmiss.py). Those that are never heard are missing from its count, so the
share heard comes out too high. When a person starts the comparison with an online
service (adsbonline.py, a button on the Map page), this part counts along:

    theirs   every aircraft the service had in sight, once a minute, and
             whether this antenna had a position of it in that minute
    own      what the map itself counted in the same minutes and the same space:
             by the same radio, above the horizon of flat ground, up to 400 km

Both are sums per comparison, radio, distance, direction and height, so their
shares are about the same thing. Only the sums are kept, no aircraft of the
service. They are shown and nothing else: no cell of the map, no minute it watched
and no decoder ever sees them. This part asks nobody; it listens to a comparison
that somebody else started.

    GET  /api/reception/never?days=30&kind=&device=&setup=
"""

from __future__ import annotations

import json
import math
import random
import threading
from collections.abc import Iterable
from typing import Any

from . import coverage
from .adsbonline import (
    ANTENNA_M,
    DISTANCES,
    FEW_AIRCRAFT,
    FEW_MINUTES,
    HEARD_S,
    HEIGHTS,
    MINUTE_S,
    SECTOR,
    SERVICE,
    SERVICE_URL,
    THERE_S,
    Comparison,
    _band,
    elevation,
)
from .reach3d import ALT, AZ_STEP, KINDS, KM, LEVELS, N, who_bit, who_count
from .reachmiss import AFTER, LOST_S
from .reachparts import Part

SAVE_S = 300.0  # a comparison that runs is written this often
# The map notices up to 15 minutes later that an aircraft was missed, and reads the
# store every two minutes: only then is its own count of those minutes complete.
SETTLE_S = LOST_S + 300.0
GAP_S = 90.0  # without an answer for longer: those minutes count on neither side
ON_S = 60.0  # a radio that heard nothing for so long may be off
OPEN_S = 60.0  # minutes read before the next answer came
KEEP_RUNS = 20  # per setup; older ones become one sum
RECENT = 5  # comparisons whose own minutes may still arrive
SHOWN = 10
MOST_OF = 0.9  # of the minutes must have a correction before their sum gets one

Spot = tuple[int, int, int]  # distance, direction, height


def spot(km: float, bearing: float, alt_m: float) -> Spot | None:
    """Which part of the sky that is; None outside of what adsbonline.py compares."""
    ring = _band(km, DISTANCES)
    if ring is None or elevation(km, alt_m, ANTENNA_M) < 0:
        return None
    height = _band(max(alt_m, 0.0), HEIGHTS)
    way = int(bearing // SECTOR) % (360 // SECTOR)
    return ring, way, len(HEIGHTS) - 2 if height is None else height


class Tally:
    """One comparison while it runs. Aircraft are known here only until it ends."""

    def __init__(self) -> None:
        self.start: float | None = None
        self.spans: list[list[float]] = []  # when the service answered
        # (setup, radio, *spot): [minutes there, with a position, who]
        self.cells: dict[tuple, list[int]] = {}
        self.minutes: dict[int, int] = {}  # per setup
        self.met: dict[int, dict[str, bool]] = {}  # per setup: aircraft, and was it heard
        self.silent: dict[tuple[str, str], dict[tuple, int]] = {}  # not heard so far
        self.known: set[tuple[str, str]] = set()  # radio and aircraft
        self._minute: tuple[int, int] | None = None  # setup and minute that is counted now
        self._now: dict[str, tuple[Spot, dict[str, bool]]] = {}

    def add(self, comparison: Comparison, now: float, setup: int, radios: dict[str, str]) -> None:
        """After every answer. `radios`: the radio of each station that is compared."""
        if self.start is None:
            self.start = now
        if now - self.start < THERE_S:  # nothing counts before that
            return
        if self.spans and now - self.spans[-1][1] <= GAP_S:
            self.spans[-1][1] = now
        else:
            self.spans.append([now, now])
        minute = (setup, int(now // MINUTE_S))
        if minute != self._minute:
            self.flush()
            self._minute = minute
            self.minutes[setup] = self.minutes.get(setup, 0) + 1
        # A current but quiet feed gets the usual grace period. Another
        # receiver's valid file cannot keep a missing feed in the tally.
        on = {
            s: d
            for s, d in radios.items()
            if now - comparison.feeds.get(s, -math.inf) <= HEARD_S
            and now - comparison.on.get(s, -math.inf) <= ON_S
        }
        if not on:
            return
        for plane, case in comparison.now:
            if not plane.sends:
                continue  # it sends no position, so the map cannot count it either
            where = spot(case.km, case.bearing, case.alt_m)
            if where is None:
                continue
            by = self._now.setdefault(plane.address, (where, {}))[1]
            for station, device in on.items():
                # In this very minute, as the map counts: adsbonline.py takes the last 30 s.
                last = comparison.by[station].get(plane.address, -math.inf)
                by[device] = by.get(device, False) or last >= minute[1] * MINUTE_S

    def flush(self) -> None:
        """The minute is over."""
        if self._minute is None:
            return
        setup = self._minute[0]
        met = self.met.setdefault(setup, {})
        for address, (where, by) in self._now.items():
            for device, heard in by.items():
                key = (setup, device, *where)
                cell = self.cells.setdefault(key, [0, 0, 0])
                cell[0] += 1
                cell[1] += heard
                cell[2] |= who_bit(address)
                who = (device, address)
                if heard:
                    self.known.add(who)
                    self.silent.pop(who, None)
                elif who not in self.known:
                    missed = self.silent.setdefault(who, {})
                    missed[key] = missed.get(key, 0) + 1
            met[address] = met.get(address, False) or any(by.values())
        self._now, self._minute = {}, None

    def rows(self) -> tuple[list[tuple], list[tuple]]:
        """What is kept of it, for the tables: comparisons, and their sums."""
        if self.start is None or not self.cells:
            return [], []
        run, until = round(self.start), self.spans[-1][1]
        never: dict[tuple, int] = {}
        for missed in self.silent.values():
            for key, n in missed.items():
                never[key] = never.get(key, 0) + n
        spans = json.dumps([[round(a, 1), round(b, 1)] for a, b in self.spans])
        runs = [
            (s, run, until, self.minutes[s], len(met), sum(met.values()), 1, spans)
            for s, met in self.met.items()
            if met
        ]
        return runs, [
            (setup, run, *key, there, heard, never.get((setup, *key), 0), who)
            for (setup, *key), (there, heard, who) in self.cells.items()
        ]


class Never(Part):
    name = "never"
    tables = ("never_runs", "never_cells")
    # theirs, placed, silent, who: of the service's aircraft; own, own_heard: of the map.
    schema = """
        CREATE TABLE IF NOT EXISTS never_runs (
            setup INTEGER NOT NULL, run INTEGER NOT NULL, until REAL NOT NULL,
            minutes INTEGER NOT NULL, aircraft INTEGER NOT NULL, heard INTEGER NOT NULL,
            n INTEGER NOT NULL, spans TEXT NOT NULL, PRIMARY KEY (setup, run)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS never_cells (
            setup INTEGER NOT NULL, run INTEGER NOT NULL, device TEXT NOT NULL,
            ring INTEGER NOT NULL, way INTEGER NOT NULL, height INTEGER NOT NULL,
            theirs INTEGER NOT NULL DEFAULT 0, placed INTEGER NOT NULL DEFAULT 0,
            silent INTEGER NOT NULL DEFAULT 0, who INTEGER NOT NULL DEFAULT 0,
            own INTEGER NOT NULL DEFAULT 0, own_heard INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (setup, run, device, ring, way, height)
        ) WITHOUT ROWID;
    """

    def __init__(self, engine: Any):
        super().__init__(engine)
        self._guard = threading.Lock()
        self._tally: Tally | None = None
        self._saved = 0.0
        self._recent: list[tuple[int, list]] | None = None  # comparisons, read once
        self._own: dict[tuple, list[int]] = {}
        self._made: tuple[list, list] | None = None  # by the demo

    # -- a comparison that somebody started (adsbonline.py)
    def begin(self, comparison: Comparison) -> None:
        """Count along with this one until `end`."""
        with self._guard:
            self._tally, self._saved = Tally(), self.engine.clock()
        comparison.heed = self._heed

    def _heed(self, comparison: Comparison, now: float) -> None:
        try:
            self._answered(comparison, now)
        except Exception as exc:  # the comparison goes on without the map
            self.fault = f"{type(exc).__name__}: {exc}"[:200]

    def _answered(self, comparison: Comparison, now: float) -> None:
        engine = self.engine
        home = engine.home()
        setups = engine.history().setups() if home else []
        here = engine._setup_at(setups, home, now) if setups else None
        if here is None:
            return
        radios = {s: d for s in comparison.feeds if (d := engine.device_of(s)) is not None}
        with self._guard:
            if self._tally is None:
                return
            self._tally.add(comparison, now, here["id"], radios)
            due = now - self._saved >= SAVE_S
            if due:
                self._saved = now
        if due:
            self._save()

    def end(self) -> None:
        """The comparison is over, or was stopped: what was counted until then stays."""
        with self._guard:
            if self._tally is None:
                return
            self._tally.flush()
        try:
            self._save()
        except Exception as exc:  # a full disk
            self.fault = f"{type(exc).__name__}: {exc}"[:200]
        with self._guard:
            tally, self._tally = self._tally, None
            if tally is not None and tally.start is not None and tally.cells:
                recent = [r for r in self._recent or [] if r[0] != round(tally.start)]
                self._recent = [(round(tally.start), tally.spans), *recent][:RECENT]

    def _save(self) -> None:
        with self._guard:
            runs, cells = self._tally.rows() if self._tally else ([], [])
        if runs:
            self.engine.history().save(lambda db: self._store(db, runs, cells))

    @staticmethod
    def _store(db: Any, runs: list[tuple], cells: list[tuple]) -> None:
        """Whole numbers of a comparison, written again and again while it runs. What
        the map counted itself stands beside them and stays."""
        db.executemany(
            "INSERT INTO never_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
            " until = excluded.until, minutes = excluded.minutes, aircraft = excluded.aircraft,"
            " heard = excluded.heard, n = excluded.n, spans = excluded.spans",
            runs,
        )
        db.executemany(
            "INSERT INTO never_cells (setup, run, device, ring, way, height, theirs, placed,"
            " silent, who) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
            " theirs = excluded.theirs, placed = excluded.placed, silent = excluded.silent,"
            " who = excluded.who",
            cells,
        )

    # -- the map's own count of the same minutes
    def _runs(self) -> Iterable[tuple[int, list, float]]:
        """The latest comparisons: start, when the service answered, and how much
        later a minute may be while it still runs."""
        if self._tally is not None and self._tally.start is not None:
            yield round(self._tally.start), self._tally.spans, OPEN_S
        if self._recent is None:
            rows = self.rows(self.engine.history(), "never_runs", "SELECT DISTINCT run, spans"
                             " FROM never_runs WHERE run > 0 ORDER BY run DESC LIMIT ?",
                             (RECENT,))  # fmt: skip
            self._recent = [(run, json.loads(spans)) for run, spans in rows]
        for run, spans in self._recent:
            yield run, spans, 0.0

    def minute(self, setup: int, device: str, ident: str, fix: Any, heard: bool,
               cell: tuple) -> None:  # fmt: skip
        with self._guard:
            for run, spans, more in self._runs():
                if any(a <= fix.ts <= b + (more if i == len(spans) - 1 else 0.0)
                       for i, (a, b) in enumerate(spans)):  # fmt: skip
                    self._count(setup, run, device, heard, cell)
                    return

    def _count(self, setup: int, run: int, device: str, heard: bool, cell: tuple) -> None:
        key, v = cell
        where = spot(v[KM], key[2] * AZ_STEP, v[ALT])
        if where is not None:
            own = self._own.setdefault((setup, run, device, *where), [0, 0])
            own[0] += 1
            own[1] += heard

    def write(self, db: Any) -> None:
        with self._guard:
            own, self._own = self._own, {}
            made, self._made = self._made, None
        if made:
            self._store(db, *made)
        db.executemany(
            "INSERT INTO never_cells (setup, run, device, ring, way, height, own, own_heard)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET"
            " own = own + excluded.own, own_heard = own_heard + excluded.own_heard",
            [(*key, *v) for key, v in own.items()],
        )

    def reset(self) -> None:
        """The setups may have new numbers now: a comparison that runs starts again."""
        with self._guard:
            self._own, self._recent = {}, None
            if self._tally is not None:
                self._tally = Tally()

    def compact(self, db: Any, today: int) -> None:
        """The oldest comparisons of a setup become one sum (run 0)."""
        for (setup,) in db.execute("SELECT DISTINCT setup FROM never_runs").fetchall():
            old = [run for (run,) in db.execute(
                "SELECT run FROM never_runs WHERE setup = ? AND run > 0 ORDER BY run DESC"
                " LIMIT -1 OFFSET ?", (setup, KEEP_RUNS))
                if run // 86400 < today]  # fmt: skip
            if not old:
                continue
            marks, among = ",".join("?" * (len(old) + 1)), (setup, 0, *old)
            runs = db.execute(
                "SELECT max(until), sum(minutes), sum(aircraft), sum(heard), sum(n) FROM never_runs"
                f" WHERE setup = ? AND run IN ({marks})", among).fetchone()  # fmt: skip
            sums: dict[tuple, list[int]] = {}
            for row in db.execute(
                "SELECT device, ring, way, height, theirs, placed, silent, own, own_heard, who"
                f" FROM never_cells WHERE setup = ? AND run IN ({marks})", among):  # fmt: skip
                add(sums.setdefault(row[:4], [0] * 6), row[4:])
            for table in self.tables:
                db.execute(f"DELETE FROM {table} WHERE setup = ? AND run IN ({marks})", among)
            db.execute("INSERT INTO never_runs VALUES (?, 0, ?, ?, ?, ?, ?, '[]')", (setup, *runs))
            db.executemany(
                "INSERT INTO never_cells (setup, run, device, ring, way, height, theirs, placed,"
                " silent, own, own_heard, who) VALUES (?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(setup, *key, *v) for key, v in sums.items()],
            )

    # -- the demo
    def demo(self, demo: Any, setups: list[int]) -> None:
        """Two made-up comparisons of the made-up antenna as it stands now. The demo
        knows every aircraft, also those that the map does not. Light aircraft between
        the hills fly in these hours only: nearly all of them are never heard."""
        setup, device = setups[1], demo.devices[0]
        spans = {round(demo.now - days * 86400): hours for days, hours in ((3.4, 20), (1.2, 10))}
        runs: dict[int, dict[str, bool]] = {run: {} for run in spans}
        cells: dict[tuple, list[int]] = {}
        own: dict[tuple, list[int]] = {}

        def count(ident: str, minutes: list[tuple], more: int) -> None:
            heard = [i for i, m in enumerate(minutes) if m[2]]
            missed: dict[tuple, int] = {}
            run = None
            for i, (ts, r, was) in enumerate(minutes):
                run = next((a for a, h in spans.items() if a <= ts <= a + h * 3600), None)
                cell = run and demo.place.cell(r, "adsb", device, ident, ts, None)
                where = cell and spot(cell[1][KM], cell[0][2] * AZ_STEP, cell[1][ALT])
                if not where:
                    continue
                key = (run, *where)
                add(cells.setdefault(key, [0] * 6), (1, int(was), 0, 0, 0, who_bit(ident)))
                runs[run][ident] = runs[run].get(ident, False) or was
                if heard and heard[0] - more <= i <= heard[-1] + more:  # the map knows of it
                    mine = own.setdefault((setup, run, device, *where), [0, 0])
                    mine[0], mine[1] = mine[0] + 1, mine[1] + int(was)
                missed[key] = missed.get(key, 0) + 1
            for key, n in missed.items():
                if not runs[key[0]][ident]:
                    cells[key][2] += n

        for (which, ident), minutes in demo.minutes.items():
            if which == 1:
                count(ident, minutes, AFTER)
        rng = random.Random(9)
        for run, hours in spans.items():
            for k in range(3 * hours):
                ts, az, km = (
                    run + rng.uniform(0, hours) * 3600,
                    rng.uniform(0, 360),
                    rng.uniform(5, 75),
                )
                alt, course = rng.uniform(900, 2600), rng.uniform(0, 360)
                here, minutes = coverage.destination(*demo.home, az, km), []
                for _ in range(rng.randint(12, 30)):
                    here, ts = coverage.destination(*here, course, 3.3), ts + 60
                    at = (
                        coverage.bearing_deg(*demo.home, *here),
                        coverage.distance_km(*demo.home, *here),
                    )
                    was = at[1] > 1 and demo.aircraft(1, device, *at, alt, rng) is not None
                    there = {
                        "lat": here[0],
                        "lon": here[1],
                        "alt_m": alt,
                        "level": None,
                        "freq": None,
                    }
                    minutes.append((ts, there, was))
                count(f"light{run}{k}", minutes, 0)
        rows = [(setup, run, run + h * 3600.0, h * 60, len(met), sum(met.values()), 1, "[]")
                for (run, met), h in zip(runs.items(), spans.values(), strict=True)]  # fmt: skip
        self._made = (
            rows,
            [(setup, run, device, *at, *v[:3], v[5]) for (run, *at), v in cells.items()],
        )
        self._own = own

    # -- answering
    def answer(self, days: int = 30, kind: str | None = None, device: str | None = None,
               setup: int | None = None) -> dict:  # fmt: skip
        """Both counts of the comparisons of this antenna setup, or of the last one
        before it that was compared."""
        engine = self.engine
        home, hist = engine._ready()
        judged = engine.answer(days, kind, device, setup)["judged"]
        with self._guard:
            running = self._tally is not None
        out = {"service": {"name": SERVICE, "url": SERVICE_URL}, "running": running,
               "demo": engine.demo, "needs": [FEW_MINUTES, FEW_AIRCRAFT]}  # fmt: skip
        if not judged or judged["kind"] != "adsb":
            return out | {"runs": [], "device": None}
        now, radio = engine.clock(), judged["device"]
        key = (days, radio, setup, int(now // SAVE_S))
        return out | self.cached(hist, key, lambda: self._sums(home, hist, days, radio, setup, now))

    def _sums(self, home: tuple[float, float], hist: Any, days: int, device: str,
              setup: int | None, now: float) -> dict:  # fmt: skip
        setups = hist.setups()
        index, _, since = self.engine._period(home, setups, setup, days)
        out: dict[str, Any] = {"device": device, "runs": []}
        for here in reversed(setups[: index + 1]):
            runs = self.rows(hist, "never_runs", "SELECT run, until, minutes, aircraft, heard, n"
                             " FROM never_runs WHERE setup = ? AND run IN (SELECT run FROM"
                             " never_cells WHERE setup = ? AND device = ? AND theirs > 0)"
                             " ORDER BY run DESC", (here["id"], here["id"], device))  # fmt: skip
            if runs:
                break
        else:
            return out
        ready = [r[0] for r in runs if now - r[1] >= SETTLE_S]
        out |= {
            "setup": here["id"],
            "label": here["label"],
            "before": here["id"] != setups[index]["id"],
            "compared": sum(r[5] for r in runs if r[0] in ready),
            "minutes": sum(r[2] for r in runs if r[0] in ready),
            "waits_until": max((r[1] for r in runs if r[0] not in ready), default=None),
            "settle_s": SETTLE_S,
            "runs": [
                {"from": run or None, "to": round(until), "minutes": minutes, "aircraft": aircraft,
                 "heard": heard, "n": n, "ready": run in ready}
                for run, until, minutes, aircraft, heard, n in runs[:SHOWN]
            ],
        }  # fmt: skip
        if out["waits_until"] is not None:
            out["waits_until"] = round(out["waits_until"] + SETTLE_S)
        marks = ",".join("?" * len(ready))
        cells = self.rows(hist, "never_cells", "SELECT ring, way, height, theirs, placed, silent,"
                          f" own, own_heard, who FROM never_cells WHERE setup = ? AND run IN ({marks})"
                          " AND device = ?", (here["id"], *ready, device)) if ready else []  # fmt: skip
        out["total"] = both(cells)
        out["rings"] = grouped(cells, 0, DISTANCES)
        out["ways"] = grouped(cells, 1, range(0, 361, SECTOR))
        out["heights"] = grouped(cells, 2, HEIGHTS)
        # The same antenna: its count of the whole period can be corrected.
        out["period"] = None
        if not out["before"]:
            watched = hist.cells(here["id"], since, "adsb", device, table="watched")
            out["period"] = correct(watched, out["rings"])
        return out

    def routes(self, app: Any, ask: Any) -> None:
        from fastapi import HTTPException, Query

        @app.get("/api/reception/never")
        async def never(
            days: int = Query(30, ge=0, le=3650),
            kind: str | None = None,
            device: str | None = Query(None, max_length=80),
            setup: int | None = None,
        ):
            if kind and kind not in KINDS:
                raise HTTPException(400, f"kind must be one of {', '.join(KINDS)}")
            return await ask(self.answer, days, kind or None, device or None, setup)


# ---------------------------------------------------------------- the arithmetic


def add(into: list[int], v: Iterable[int]) -> None:
    """Sums of theirs, placed, silent, own, own_heard; and who flew, as bits."""
    *numbers, who = v
    for i, n in enumerate(numbers):
        into[i] += n
    into[5] |= who


def both(rows: Iterable[tuple]) -> dict:
    """The two counts of some cells (.., theirs, placed, silent, own, own_heard, who),
    side by side. Shares only where enough flew."""
    sums = [0] * 6
    for row in rows:
        add(sums, row[-6:])
    theirs, placed, silent, own, own_heard, who = sums
    aircraft = who_count(who)
    known = theirs >= FEW_MINUTES and aircraft >= FEW_AIRCRAFT and own >= FEW_MINUTES
    share, own_share = placed / max(1, theirs), own_heard / max(1, own)
    return {
        "service": {"there": theirs, "heard": placed, "never": silent, "aircraft": aircraft,
                    "share": round(share, 3) if known else None},
        "own": {"there": own, "heard": own_heard, "share": round(own_share, 3) if known else None},
        "over": round(own_share - share, 3) if known else None,
        # The own count of any other time, times this, is what the service would say.
        "factor": round(share / own_share, 3) if known and own_heard else None,
    }  # fmt: skip


def grouped(rows: list[tuple], which: int, edges: Any) -> list[dict]:
    return [
        {"from": edges[k], "to": edges[k + 1], **both([r for r in rows if r[which] == k])}
        for k in range(len(edges) - 1)
    ]


def correct(watched: dict[tuple, list], rings: list[dict]) -> dict:
    """The own count of the whole period in the same space, and what it would be if
    the aircraft that are never heard were in it, as in the comparisons."""
    sums = [[0, 0] for _ in rings]
    for key, v in watched.items():
        where = spot(v[KM], key[2] * AZ_STEP, v[ALT])
        if where is not None:
            sums[where[0]][0] += v[N]
            sums[where[0]][1] += v[LEVELS]
    out, there, true, sure = [], 0, 0.0, 0
    for (n, heard), ring in zip(sums, rings, strict=True):
        share = heard / n if n >= FEW_MINUTES else None
        known = share and ring["factor"]
        fixed = min(1.0, share * ring["factor"]) if known else None
        out.append({"there": n, "heard": heard, "share": share and round(share, 3),
                    "corrected": fixed and round(fixed, 3)})  # fmt: skip
        there += n
        if fixed:
            sure += n
            true += heard / fixed
    heard = sum(h for (_, h), r in zip(sums, out, strict=True) if r["corrected"])
    enough = there and sure >= MOST_OF * there
    return {
        "rings": out,
        "there": there,
        "share": round(sum(h for _, h in sums) / there, 3) if there else None,
        "corrected": round(heard / true, 3) if enough and true else None,
    }

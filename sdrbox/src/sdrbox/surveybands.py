"""What an antenna survey heard, band by band and source by source.

survey.py judges an antenna by the aircraft, ships or APRS stations of one radio. This adds
everything else the box received during the survey: the list that the 3D reception map keeps
over days (reachbands.py), made for the time of the survey alone. It is the same code, on a
history of its own in memory: which direction was weak, who was in sight and not heard, how
strong the repeaters and cells were, and how long each band had a turn.

A survey that is compared with an earlier one also reads what that one stored of the senders
that never move. They tell a change of the antenna to a decibel or two, also where nobody
knows their place.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from typing import Any, NamedTuple

from . import coverage, reachbands
from .reachparts import day_of
from .reception import Reception, _levels

LATE_S = 5.0  # a decode is written down a moment after it was heard


class Span(NamedTuple):
    """A part of the message store: the rows of one survey."""

    low: int
    high: int
    since: float
    until: float
    without: tuple[str, ...]  # kinds that are of no use there


class Slice:
    """The message store with the time of the surveys only."""

    def __init__(self, store: Any, times: Iterable[tuple[float, float, tuple[str, ...]]]):
        self.store = store
        self.path = ":memory:"
        self.spans: list[Span] = []
        for since, until, without in times:
            if (ids := store.ids_between(since, until)) is None:
                continue
            low = max(ids[0], self.spans[-1].high + 1 if self.spans else 0)
            if ids[1] >= low:
                self.spans.append(Span(low, ids[1], since, until, without))

    def scan(self, after: int, span: int, kinds: Iterable[str]) -> tuple[list[tuple], int, int]:
        """As Store.scan: (rows, cursor, newest id)."""
        newest = self.spans[-1].high if self.spans else 0
        for s in self.spans:
            if after >= s.high:
                continue
            start = max(int(after), s.low - 1)
            wanted = [k for k in kinds if k not in s.without]
            rows, upto, _ = self.store.scan(start, min(span, s.high - start), wanted)
            inside = [r for r in rows if r[0] <= s.high and s.since <= r[1] <= s.until]
            return inside, min(max(upto, start + 1), s.high), newest
        return [], newest, newest

    def rows(self, kind: str, since: float, until: float, newest: bool = False) -> list[tuple]:
        """As Store.rows, with nothing from outside the surveys."""
        out: list[tuple] = []
        for s in self.spans:
            if kind not in s.without:
                low, high = max(since, s.since), min(until, s.until)
                if low < high:
                    out += self.store.rows(kind, low, until=high, newest=True)
        return sorted(out, key=lambda r: r[0], reverse=newest)


class Window(Reception):
    """The reception map of one survey: its radios and antennas, its time, its place."""

    def __init__(self, manager: Any, run: dict, until: float, before: dict | None = None,
                 panel: Any = None):  # fmt: skip
        main = getattr(manager, "reception", None)
        super().__init__(manager, ":memory:", panel or getattr(main, "panel", None),
                         clock=lambda: until)  # fmt: skip
        self.main, self.run, self.until = main, run, until
        self.rfmap_dir = getattr(main, "rfmap_dir", None)
        self.mine = {r["device"] for r in run["setup"]["receivers"] if r["job"] != "noise"}
        self.answers = self._survey_antenna(run)
        self.earlier = before
        times = [(run["started"], until, ())]
        if before:  # of it only what stands still is compared
            times.insert(0, (before["started"], before["listened_until"], ("adsb",)))
        self.kept = Slice(manager.message_store, times)

    # -- what is different from the map of the box
    @property
    def demo(self) -> bool:
        return False

    def home(self) -> tuple[float, float] | None:
        return float(self.run["home"][0]), float(self.run["home"][1])

    def store(self) -> Any:
        return self.kept

    def antenna(self, device: str) -> dict:
        return self.answers(device)

    def radios(self) -> list[str]:
        return sorted(self.mine)

    def device_of(self, station: str) -> str | None:
        device = self.run["stations"].get(station) or super().device_of(station)
        return device if device in self.mine else None

    def refresh_site(self, home: tuple[float, float], force: bool = False) -> None:
        """The terrain around the box was read long ago for the map: once is enough."""
        if self._place is not None:
            return
        heights = self.heights()
        place, site = getattr(self.main, "_place", None), getattr(self.main, "_site", None)
        if not self.run["setup"].get("terrain", True):
            self._put_place(home, heights, None)
        elif (
            site
            and place.home == home
            and all(f"{h:g}" in (site.get("sight") or {}) for h in _levels(heights))
        ):
            self._put_place(home, heights, site)
        else:
            super().refresh_site(home, True)

    def _sky_entries(self, since: float) -> list[dict]:
        return [e for e in super()._sky_entries(since) if e.get("device") in self.mine]

    def _sats(self, days: int, setup: dict | None) -> list[dict]:
        return [p for p in super()._sats(days, setup) if p.get("device") in self.mine]

    # -- the answer
    def bands(self) -> dict:
        """The list of reachbands.py for this survey."""
        home, hist = self.home(), self.history()
        assert home is not None
        self.refresh_site(home)
        if self.earlier:
            hist.add_setup(self.earlier["started"], self.earlier["name"], home)
        number = hist.add_setup(self.run["started"], self.run["name"], home)
        # What came later belongs to none of them.
        hist.add_setup(self.until + LATE_S, "after", home)
        self.catch_up(home)
        part = next(p for p in self.parts if p.name == "bands")
        self._times(part, number, self.run, self.until)
        if self.earlier:
            self._times(part, number - 1, self.earlier, self.earlier["listened_until"])
        part.look_up(self.until)
        hist.save(part.write)
        part.logs = self._logs()
        read = [k for s in reachbands.LOGS for k in (s, f"{s}_messages")]
        hist.set_facts(bands_logs=dict.fromkeys(read, self.run["started"]))
        part.read_logs(self.until)
        out = part.answer(0, number)
        if self.earlier:
            # A different filter, feed or amplifier can move every level.
            # Keep observations for all receivers, but compare only like paths.
            previous = self._survey_antenna(self.earlier)
            for row in out["rows"]:
                device = row["device"]
                if row["change"] and self.answers(device).get("receive_path") != previous(
                    device
                ).get("receive_path"):
                    row["change"] = None
            out["findings"] = reachbands.findings(out["rows"])
        return {k: v for k, v in out.items() if k not in ("setup", "days")}

    def _logs(self) -> Any:
        parts = getattr(self.main, "parts", ())
        return next((p.logs for p in parts if p.name == "bands"), None)

    @staticmethod
    def _times(part: Any, setup: int, run: dict, until: float) -> None:
        """The turns of the run are the time that was listened."""
        for t in run.get("turns") or []:
            end = min(t["until"] or until, until)
            for job, hz in t["what"]:
                band = reachbands.band_of(hz)
                if band is None or end <= t["from"]:
                    continue
                key = (setup, day_of(end), t["device"], band.id, job, t["gain"] or "automatic")
                v = part._on.setdefault(key, [0.0, t["from"], end])
                v[0] += (end - t["from"]) / len(t["what"])
                v[1], v[2] = min(v[1], t["from"]), max(v[2], end)


def _demo(manager: Any, run: dict, until: float) -> dict | None:
    """The made-up reception of the demo map, for the sources of this survey."""
    main = getattr(manager, "reception", None)
    part = next((p for p in getattr(main, "parts", ()) if p.name == "bands"), None)
    if part is None:
        return None
    made = part.answer(30)
    rows = []
    for rx in run["setup"]["receivers"]:
        spent: dict[str, float] = {}
        for t in run.get("turns") or []:
            if t["device"] != rx["device"]:
                continue
            for job, _ in t["what"]:
                for source in job.split("+"):
                    spent[source] = spent.get(source, 0.0) + (t["until"] or until) - t["from"]
        spent |= {also: spent[on] for also, on in (("digi", "aprs"), ("base", "ships"))
                  if on in spent}  # fmt: skip
        ant = {k: rx["antenna"].get(k)
               for k in ("label", "type", "height_m", "place", "heading")}  # fmt: skip
        for r in made["rows"]:
            got = [s | {"last": None} for s in r["sources"] if s["id"] in spent]
            if got and not r["log"]:
                rows.append(r | {
                    "device": rx["device"], "antenna": ant | {"answered": True}, "sources": got,
                    "seconds": round(max(spent[s["id"]] for s in got)), "change": None,
                    "first": run["started"], "last": until, "gains": r["gains"][:1],
                })  # fmt: skip
    return {
        "demo": True, "rise": made["rise"], "way_deg": made["way_deg"], "rows": rows,
        "idle": [], "findings": reachbands.findings(rows), "without": made["without"],
    }  # fmt: skip


def comparable(run: dict, before: dict | None) -> dict | None:
    """The earlier survey, when its steady senders can be compared with those of this one."""
    if not before or not before.get("turns") or not before.get("listened_until"):
        return None
    if before["listened_until"] > run["started"] or not before.get("home"):
        return None
    away = coverage.distance_km(*before["home"], *run["home"])
    return before if away < 0.05 else None


def result(manager: Any, run: dict, until: float, before: dict | None = None,
           panel: Any = None) -> dict | None:  # fmt: skip
    """Band by band what the survey heard; None when no source had a turn."""
    if not run.get("turns"):
        return None
    if run.get("demo"):
        return _demo(manager, run, until)
    if getattr(manager, "message_store", None) is None:
        return None
    box = Window(manager, run, until, comparable(run, before), panel)
    try:
        out = box.bands()
    finally:
        with contextlib.suppress(Exception):
            box.close()
    # What was not asked for is not missing either.
    return out | {"idle": [s for s in out["idle"] if s["seconds"]]}

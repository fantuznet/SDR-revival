"""What the TETRA, DMR and FM stations panels share: an experiment that monitors a band slice live.

A radio runs `sdrdsp invent live NAME` as a quick station (or as a station
from the config file), every block's result lands in the message store, and
the panel shows what was heard: `Heard` reads it back, one row per channel.
"""

from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import replace
from typing import Any

from . import netplan

log = logging.getLogger(__name__)

MAX_EVENTS = 10_000  # stored results read per period, newest first
MAX_HOURS = 24 * 7
HOUR_S = 3600
PART_S = 300  # an hour that is not over (or partly too old) is read in parts
PARTS_KEPT = 96
BLOCK_S = 2.5  # one look of a live monitor, where a stored result does not say
SETTLE_S = 60  # results may reach the store a moment after the period ends
MAX_SLICES = 500  # slices remembered per period, over all stations
MAX_STATIONS = 50  # stations named per channel


def merge_radios(old: dict[str, dict], new: dict[str, dict]) -> dict[str, dict]:
    """Which stations heard a channel: the newest level of each, all times added up."""
    out = dict(old)
    for station, r in new.items():
        if had := out.get(station):
            newest = r if r["last"] >= had["last"] else had
            out[station] = {**newest, "heard": had["heard"] + r["heard"]}
        elif len(out) < MAX_STATIONS:
            out[station] = r
    return out


def missing(event: dict, result: dict) -> dict:
    """What a result does not show: samples the radio lost, blocks left out by a slow
    analysis. The counts of a live radio, else those of the recording. Only above zero."""
    out = {}
    for key in ("overflows", "lost_s", "blocks_left_out"):
        n = event.get(key, result.get(key))
        if isinstance(n, int | float) and not isinstance(n, bool) and 0 < n < 1e9:
            out[key] = n
    return out


def _blocks(event: dict) -> int:
    """How many blocks a stored line stands for: `sdrdsp netwatch` skips those without news."""
    n = (event.get("watch") or {}).get("blocks", 1)
    return n if isinstance(n, int) and 0 < n < 10_000 else 1


def merge_counts(old: dict, new: dict, limit: int = 200) -> dict:
    out = dict(old)
    for key, times in new.items():
        if key in out or len(out) < limit:
            out[key] = out.get(key, 0) + times
    return out


class Heard:
    """Channels a monitor heard in the last hours, from the message store.

    A radio stores a result every few seconds, so a day with several radios
    holds a hundred thousand. They are read one clock hour at a time, the
    running hour five minutes at a time, and what is finished only once.

    `sightings(result, time, station)` gives the rows of one result, and
    `add(table, row)` merges a row into a table (False when it is full).
    `timing()` makes an object that compares results of one period with each other:
    note(event, result, station, time) for each, then finish(rows).

    With `box` it reads what a paired box heard, from the messages kept of it
    (fleetlog.py). Its stations are then called "box/station".
    """

    box: str | None = None
    _family: Mapping[tuple, Heard] = {}  # the readers of the other systems (`shared`)
    _source = ""  # the database of that box: a new one there begins again

    def __init__(
        self,
        name: str,
        sightings: Callable[[dict, float, str], Iterable[dict]],
        add: Callable[[dict[int, dict], dict], bool],
        timing: Callable[[], Any] | None = None,
    ):
        self.name, self._sightings, self._add, self._timing = name, sightings, add, timing
        self._lock = threading.Lock()
        self._done: dict[int, dict] = {}  # finished clock hours
        self._parts: OrderedDict[int, dict] = OrderedDict()  # finished parts of others

    def _fold(self, found: dict) -> dict:
        """Stored results of one period: channels, slices, the newest word of each station."""
        rows: dict[int, dict] = {}
        out = {"scans": 0, "capped": found["total"] > len(found["items"]), "latest": {}, "seen": {}}
        out["without_details"] = 0
        latest, timing = out["latest"], self._timing() if self._timing else None
        for m in found["items"]:
            d = m["data"]
            if "left_out" in d and m["station"].partition("@")[0] in ("netwatch", self.name):
                out["without_details"] += 1  # too long for that box to hand over
            if d.get("event") != "invent" or d.get("name") != self.name:
                continue
            when, station = m["time"], m["station"]
            if self.box:
                station = f"{self.box}/{station}"
            if trouble := d.get("error") or d.get("why"):  # a failed block, or paused while sending
                latest.setdefault(station, {"time": when, "note": str(trouble)[:200]})
            result = d.get("result")
            if not isinstance(result, dict):
                continue
            out["scans"] += 1
            try:
                half = d["rate"] / 2
                heard = {"time": when, "low_hz": d["freq"] - half, "high_hz": d["freq"] + half}
                latest.setdefault(station, {**heard, **missing(d, result)})
                here = {**heard, "scans": 1, "seconds": d.get("seconds", BLOCK_S) * _blocks(d)}
                self._see(out["seen"], {(station, round(d["freq"])): here})
                for row in self._sightings(result, when, station):
                    out["capped"] |= not self._add(rows, row)
                if timing is not None:
                    timing.note(d, result, station, when)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # not written by this version of the experiment
        out["rows"] = list(rows.values())
        if timing is not None:
            timing.finish(out["rows"])
        return out

    @staticmethod
    def _see(seen: dict, more: dict) -> None:
        """Slices that stations listened to: when last, how often and how long."""
        for key, s in more.items():
            if had := seen.get(key):
                newest = s if s["time"] >= had["time"] else had
                total = {k: had[k] + s[k] for k in ("scans", "seconds")}
                seen[key] = {**newest, **total}
            elif len(seen) < MAX_SLICES:
                seen[key] = s

    def _join(self, parts: Iterable[dict]) -> dict:
        """Several periods as one, the newest given first."""
        rows: dict[int, dict] = {}
        out = {"scans": 0, "capped": False, "latest": {}, "seen": {}, "without_details": 0}
        for part in parts:
            out["scans"] += part["scans"]
            out["without_details"] += part["without_details"]
            out["capped"] |= part["capped"]
            for station, word in part["latest"].items():
                out["latest"].setdefault(station, word)
            self._see(out["seen"], part["seen"])
            for row in part["rows"]:
                out["capped"] |= not self._add(rows, row)
        return {**out, "rows": list(rows.values())}

    def _read(self, store: Any, start: float, end: float) -> dict:
        whose = {"box": self.box} if self.box else {}
        return store.search(kind="other", since=start, until=end, limit=MAX_EVENTS, **whose)

    def _period(self, store: Any, start: float, end: float) -> dict:
        return self._fold(self._read(store, start, end))

    def _hour(self, store: Any, start: int) -> dict:
        """A finished clock hour. One too busy for a single read is read in parts."""
        found = self._read(store, start, start + HOUR_S)
        whole = self._fold(found)
        if not whole["capped"]:
            self._share(start // HOUR_S, found)
            return whole
        ends = range(start + HOUR_S, start, -PART_S)
        return self._join(self._period(store, end - PART_S, end) for end in ends)

    def _share(self, hour: int, found: dict) -> None:
        """The same results hold what the other systems were heard to do, and reading them
        is most of the work: a week of a busy box took half a minute, three times over."""
        for (_, box), other in list(self._family.items()):
            if other is self or box != self.box or not other._lock.acquire(blocking=False):
                continue  # busy: it reads for itself
            try:
                if other._source != self._source:
                    other._begin_again(self._source)
                if hour not in other._done and not (part := other._fold(found))["capped"]:
                    other._done[hour] = part
            finally:
                other._lock.release()

    def _begin_again(self, source: str) -> None:
        self._source, self._done = source, {}
        self._parts.clear()

    def _part(self, store: Any, start: int, since: float, now: float) -> dict:
        """A part of an hour that is not over, or that began before `since`."""
        if start in self._parts:
            self._parts.move_to_end(start)
            return self._parts[start]
        part = self._period(store, max(since, start), start + PART_S)
        if since <= start and now >= start + PART_S + SETTLE_S:
            self._parts[start] = part
            if len(self._parts) > PARTS_KEPT:
                self._parts.popitem(last=False)
        return part

    def _periods(self, store: Any, since: float, now: float) -> Iterator[dict]:
        newest = int(now // HOUR_S)
        self._done = {h: p for h, p in self._done.items() if h >= newest - MAX_HOURS - 1}
        for hour in range(newest, int(since // HOUR_S) - 1, -1):
            start = hour * HOUR_S
            if since <= start and now >= start + HOUR_S + SETTLE_S:
                if hour not in self._done:
                    self._done[hour] = self._hour(store, start)
                yield self._done[hour]
                continue
            for at in range(start + HOUR_S - PART_S, start - PART_S, -PART_S):
                if at <= now and at + PART_S > since:
                    yield self._part(store, at, since, now)

    def hour(self, store: Any, hour: int) -> dict:
        """One finished clock hour (Unix time // 3600), in the shape `raw` has."""
        with self._lock:
            found = self._done.get(hour)
        if found is None:  # outside the lock: the panels need not wait for it
            found = self._hour(store, hour * HOUR_S)
            with self._lock:
                self._done[hour] = found
                self._done = {h: p for h, p in self._done.items() if h >= hour - MAX_HOURS - 1}
        return self._listed(found)

    @staticmethod
    def _listed(found: dict) -> dict:
        seen = [{"station": st, "freq": hz, **s} for (st, hz), s in found["seen"].items()]
        return {**found, "seen": seen}

    def raw(self, store: Any, hours: float, now: float) -> dict:
        """Channels as merged rows, and the slices every station listened to."""
        since = now - min(hours, MAX_HOURS) * HOUR_S
        with self._lock:
            out = self._join(self._periods(store, since, self._until(store, now)))
        return self._listed(out)

    def _until(self, store: Any, now: float) -> float:
        """Up to when the results are here. Those of another box come in pieces, the oldest
        first, so an hour is over only when its log has gone past it."""
        if not self.box:
            return now
        source, _, upto = store.box_cursor(self.box)
        if source != self._source:
            self._begin_again(source)
        return min(now, upto or 0.0)

    def together(self, found: list[dict]) -> dict:
        """What several boxes heard, each as `raw` gives it: a channel of all of them is one."""
        if len(found) == 1:
            return found[0]
        seen = [{(s["station"], s["freq"]): s for s in f["seen"]} for f in found]
        return self._listed(self._join({**f, "seen": s} for f, s in zip(found, seen, strict=True)))

    def read(self, store: Any, hours: float, now: float) -> dict:
        found = self.raw(store, hours, now)
        del found["seen"]
        return found


def shared(manager: Any, name: str, make: Callable[[], Heard], box: str | None = None) -> Heard:
    """One reader per system and box: the panels and the network watch read the same results."""
    readers = manager.__dict__.setdefault("heard_by_system", {})
    if (name, box) not in readers:
        reader = make()
        reader.box, reader._family = box, readers
        readers.setdefault((name, box), reader)
    return readers[name, box]


def receivers(manager: Any, name: str) -> list[dict]:
    """Every radio, whether it can run the experiment, and why not."""
    from .capabilities import menu

    try:
        entries = menu(manager)
    except Exception:  # keep the panel; the details belong in the log
        log.exception("the list of radios for the %s monitor failed", name)
        why = "The radio list cannot be read. See the sdrbox log."
        return [{"device": "", "ok": False, "why": why}]
    out = []
    for dev, entry in entries.items():
        item = next((f for f in entry["features"] if f["id"] == f"invent-{name}"), None)
        if item is None:
            continue
        row = {"device": dev, "driver": entry["driver"], "ok": item["ok"]}
        if not item["ok"]:
            row["why"] = item.get("why", "")
        out.append(row)
    return out


def running(manager: Any, name: str, default_hz: float) -> list[dict]:
    """Stations that run the experiment, with their state."""
    stations = {**manager.config.stations, **getattr(manager, "quick", {})}
    jobs = manager.supervisor.jobs()
    out = []
    for station, st in stations.items():
        x = st.extra or {}
        watch = st.run == "sdrdsp" and x.get("command") == "netwatch"  # both systems, many slices
        if watch:
            here = [s.hz for s in netplan.station_slices(x) if name in s.systems]
            if not here:
                continue
            freq = here[0]
        elif st.run != "sdrdsp" or x.get("command") != "invent" or x.get("name") != name:
            continue
        else:
            freq = st.freq or default_hz
        job = jobs.get(station)
        out.append(
            {
                "station": station,
                "device": st.device,
                "freq": freq,
                "state": job.state if job else "stopped",
                "since": job.started_at if job else None,
                "quick": station not in manager.config.stations,
                **({"watch": True} if watch else {}),
            }
        )
    return out


def listen(manager: Any, name: str, device: str, hz: int, options: dict | None = None) -> dict:
    """Start the experiment on a radio, tuned to `hz`, with options of its own (`set:`)."""
    from .capabilities import station_for

    st = station_for(device, f"invent-{name}", manager, freq=hz)
    if options:
        st = replace(st, extra={**st.extra, "set": {**(st.extra.get("set") or {}), **options}})
    return manager.start_quick(replace(st, freq=hz)).summary()


def listen_or_refuse(
    manager: Any, name: str, device: Any, hz: int, options: dict | None = None
) -> dict:
    """`listen` for a dashboard request: what stands in the way becomes its answer."""
    from fastapi import HTTPException

    from .leases import DeviceBusy
    from .manager import StationError

    try:
        return listen(manager, name, str(device or ""), hz, options)
    except ValueError as exc:
        message = str(exc)
        unknown = message.startswith("unknown device")
        raise HTTPException(404 if unknown else 409, message) from None
    except (StationError, DeviceBusy) as exc:
        raise HTTPException(409, str(exc)) from None


def status(manager: Any, name: str) -> dict | None:
    run = [r for r in running(manager, name, 0) if r["state"] in ("running", "starting")]
    return {"monitoring": [r["station"] for r in run]} if run else None

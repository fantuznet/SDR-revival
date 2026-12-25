"""What the TETRA, DMR and FM stations panels share: an experiment that monitors a band slice live.

A radio runs `sdrdsp invent live NAME` as a quick station (or as a station
from the config file), every block's result lands in the message store, and
the panel shows what was heard: `Heard` reads it back, one row per channel.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any

log = logging.getLogger(__name__)

MAX_EVENTS = 10_000  # stored results read per hour, newest first
MAX_HOURS = 24 * 7
SETTLE_S = 60  # results may reach the store a moment after the hour ends


class Heard:
    """Channels a monitor heard in the last hours, from the message store.

    A radio stores a result every few seconds, so a day holds tens of
    thousands. They are read one clock hour at a time, and a finished hour
    is read only once.

    `sightings(result, time, station)` gives the rows of one result, and
    `add(table, row)` merges a row into a table (False when it is full).
    """

    def __init__(
        self,
        name: str,
        sightings: Callable[[dict, float, str], Iterable[dict]],
        add: Callable[[dict[int, dict], dict], bool],
    ):
        self.name, self._sightings, self._add = name, sightings, add
        self._lock = threading.Lock()
        self._done: dict[int, dict] = {}  # finished clock hours

    def _fold(self, found: dict) -> dict:
        """Stored results of one period: channels, scans, the newest word of each station."""
        rows: dict[int, dict] = {}
        out = {"scans": 0, "capped": found["total"] > len(found["items"]), "latest": {}}
        latest = out["latest"]
        for m in found["items"]:
            d = m["data"]
            if d.get("event") != "invent" or d.get("name") != self.name:
                continue
            when, station = m["time"], m["station"]
            if trouble := d.get("error") or d.get("why"):  # a failed block, or paused while sending
                latest.setdefault(station, {"time": when, "note": str(trouble)[:200]})
            result = d.get("result")
            if not isinstance(result, dict):
                continue
            out["scans"] += 1
            try:
                half = d["rate"] / 2
                heard = {"time": when, "low_hz": d["freq"] - half, "high_hz": d["freq"] + half}
                latest.setdefault(station, heard)
                for row in self._sightings(result, when, station):
                    out["capped"] |= not self._add(rows, row)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue  # not written by this version of the experiment
        out["rows"] = list(rows.values())
        return out

    def _hour(self, store: Any, hour: int, since: float, now: float) -> dict:
        whole = since <= hour * 3600 and now >= (hour + 1) * 3600 + SETTLE_S
        if whole and hour in self._done:
            return self._done[hour]
        start = max(since, hour * 3600)
        part = self._fold(
            store.search(kind="other", since=start, until=(hour + 1) * 3600, limit=MAX_EVENTS)
        )
        if whole:
            self._done[hour] = part
        return part

    def read(self, store: Any, hours: float, now: float) -> dict:
        since = now - min(hours, MAX_HOURS) * 3600
        rows: dict[int, dict] = {}
        scans, capped, latest = 0, False, {}
        with self._lock:
            newest = int(now // 3600)
            self._done = {h: p for h, p in self._done.items() if h >= newest - MAX_HOURS - 1}
            for hour in range(newest, int(since // 3600) - 1, -1):
                part = self._hour(store, hour, since, now)
                scans += part["scans"]
                capped |= part["capped"]
                for station, word in part["latest"].items():
                    latest.setdefault(station, word)
                for row in part["rows"]:
                    capped |= not self._add(rows, row)
        return {"scans": scans, "capped": capped, "latest": latest, "rows": list(rows.values())}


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
        if st.run != "sdrdsp" or x.get("command") != "invent" or x.get("name") != name:
            continue
        job = jobs.get(station)
        out.append(
            {
                "station": station,
                "device": st.device,
                "freq": st.freq or default_hz,
                "state": job.state if job else "stopped",
                "since": job.started_at if job else None,
                "quick": station not in manager.config.stations,
            }
        )
    return out


def listen(manager: Any, name: str, device: str, hz: int) -> dict:
    """Start the experiment on a radio, tuned to `hz`."""
    from .capabilities import station_for

    st = station_for(device, f"invent-{name}", manager, freq=hz)
    return manager.start_quick(replace(st, freq=hz)).summary()


def listen_or_refuse(manager: Any, name: str, device: Any, hz: int) -> dict:
    """`listen` for a dashboard request: what stands in the way becomes its answer."""
    from fastapi import HTTPException

    from .leases import DeviceBusy
    from .manager import StationError

    try:
        return listen(manager, name, str(device or ""), hz)
    except ValueError as exc:
        message = str(exc)
        unknown = message.startswith("unknown device")
        raise HTTPException(404 if unknown else 409, message) from None
    except (StationError, DeviceBusy) as exc:
        raise HTTPException(409, str(exc)) from None


def status(manager: Any, name: str) -> dict | None:
    run = [r for r in running(manager, name, 0) if r["state"] in ("running", "starting")]
    return {"monitoring": [r["station"] for r in run]} if run else None

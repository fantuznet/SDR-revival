"""What the TETRA and DMR panels share: an experiment that monitors a band slice live.

A radio runs `sdrdsp invent live NAME` as a quick station (or as a station
from the config file), every block's result lands in the message store, and
the panel shows what was heard.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import Any

log = logging.getLogger(__name__)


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


def status(manager: Any, name: str) -> dict | None:
    run = [r for r in running(manager, name, 0) if r["state"] in ("running", "starting")]
    return {"monitoring": [r["station"] for r in run]} if run else None

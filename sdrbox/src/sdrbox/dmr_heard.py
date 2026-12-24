"""DMR channels heard live: the monitor's results in the message store, one row per channel.

Many repeaters transmit only while somebody talks, so the channels of a day
are spread over tens of thousands of results. They are read one clock hour at
a time, and a finished hour is read only once.
"""

from __future__ import annotations

import threading
from typing import Any

MAX_EVENTS = 10_000  # stored results read per hour, newest first
MAX_CHANNELS = 300
MAX_HOURS = 24 * 7
SAME_HZ = 4_500  # channels are at least 9 kHz apart; a warming radio drifts less than this
BURST_S = 0.06  # each time slot comes round every 60 ms
SETTLE_S = 60  # results may reach the store a moment after the hour ends
TYPES = ("simplex", "conventional", "manufacturer", "tier3")  # weakest evidence first


def _sighting(ch: dict, when: float, station: str) -> dict:
    """One channel in one result, in the shape of a row."""
    calls: dict[str, dict[str, float]] = {}
    for s in ch["slots"]:
        # A and B are the slots of a repeater whose numbering was not readable.
        slot = calls.setdefault(s["slot"] if s["slot"] in ("1", "2") else "?", {})
        for kind in ("voice", "data"):
            if bursts := s[f"{kind}_bursts"]:
                slot[kind] = slot.get(kind, 0) + bursts * BURST_S
    return {
        "frequency_hz": round(ch["frequency_hz"]),
        "level_db": ch["level_db"],
        "type": ch["type"] if ch["type"] in TYPES else TYPES[0],
        "colour_code": ch["colour_code"],
        "system": ch["system"],
        "control_channel": bool(ch["control_channel"]),
        "makers": list(ch["makers"]),
        "encryption": ch["encryption"],
        "calls": {slot: use for slot, use in calls.items() if use},
        "station": station,
        "heard": 1,
        "first": when,
        "last": when,
    }


def _encryption(a: str | None, b: str | None) -> str | None:
    seen = {a, b} - {None, "unknown"}
    if len(seen) > 1:
        return "mixed"
    return seen.pop() if seen else a or b


def _merge(a: dict, b: dict) -> dict:
    """Two rows of one channel: newest facts, every maker, all calls added up."""
    old, new = (a, b) if a["last"] <= b["last"] else (b, a)
    out = {k: old[k] if v is None else v for k, v in new.items()}
    calls = {slot: dict(use) for slot, use in old["calls"].items()}
    for slot, use in new["calls"].items():
        total = calls.setdefault(slot, {})
        for kind, seconds in use.items():
            total[kind] = total.get(kind, 0) + seconds
    return {
        **out,
        "type": max(old["type"], new["type"], key=TYPES.index),
        "control_channel": old["control_channel"] or new["control_channel"],
        "makers": sorted({*old["makers"], *new["makers"]}),
        "encryption": _encryption(old["encryption"], new["encryption"]),
        "calls": calls,
        "heard": old["heard"] + new["heard"],
        "first": min(old["first"], new["first"]),
    }


def _add(rows: dict[int, dict], row: dict) -> bool:
    """Merge a row into the channel it belongs to. False when the table is full."""
    freq = row["frequency_hz"]
    cell = freq // SAME_HZ
    near = [
        (abs(rows[c]["anchor"] - freq), c)
        for c in (cell - 1, cell, cell + 1)
        if c in rows and abs(rows[c]["anchor"] - freq) < SAME_HZ
    ]
    if near:
        at = min(near)[1]
        rows[at] = {**_merge(rows[at], row), "anchor": rows[at]["anchor"]}
    elif len(rows) >= MAX_CHANNELS:
        return False
    else:
        rows[cell] = {**row, "anchor": freq}
    return True


def _fold(found: dict) -> dict:
    """Stored results of one period: channels, scans and the newest word of each station."""
    rows: dict[int, dict] = {}
    out = {"scans": 0, "capped": found["total"] > len(found["items"]), "latest": {}}
    for m in found["items"]:
        d = m["data"]
        if d.get("event") != "invent" or d.get("name") != "dmr":
            continue
        if trouble := d.get("error") or d.get("why"):  # a failed block, or paused while sending
            out["latest"].setdefault(m["station"], {"time": m["time"], "note": str(trouble)[:200]})
        result = d.get("result")
        if not isinstance(result, dict):
            continue
        out["scans"] += 1
        try:
            half = d["rate"] / 2
            out["latest"].setdefault(
                m["station"],
                {"time": m["time"], "low_hz": d["freq"] - half, "high_hz": d["freq"] + half},
            )
            for ch in result["channels"]:
                out["capped"] |= not _add(rows, _sighting(ch, m["time"], m["station"]))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue  # not written by this version of the experiment
    out["rows"] = list(rows.values())
    return out


def networks(rows: list[dict]) -> list[dict]:
    """Tier III channels of the same network, as in a recording's result."""
    nets: dict[tuple, dict] = {}
    for r in rows:
        code = r["system"]
        if not code:
            continue
        net = nets.setdefault(
            (code["model"], code["net"]),
            {"model": code["model"], "net": code["net"], "sites": set(), "channels": [], "control_channels": []},
        )  # fmt: skip
        net["sites"].add(code["site"])
        net["channels"].append(r["frequency_hz"])
        if r["control_channel"]:
            net["control_channels"].append(r["frequency_hz"])
    return [{**net, "sites": sorted(net["sites"])} for _, net in sorted(nets.items())]


class Heard:
    """Channels heard in the last hours, from the message store."""

    def __init__(self):
        self._lock = threading.Lock()
        self._done: dict[int, dict] = {}  # finished clock hours

    def _hour(self, store: Any, hour: int, since: float, now: float) -> dict:
        whole = since <= hour * 3600 and now >= (hour + 1) * 3600 + SETTLE_S
        if whole and hour in self._done:
            return self._done[hour]
        part = _fold(
            store.search(
                kind="other",
                since=max(since, hour * 3600),
                until=(hour + 1) * 3600,
                limit=MAX_EVENTS,
            )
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
                    capped |= not _add(rows, row)
        channels = [{k: v for k, v in r.items() if k != "anchor"} for r in rows.values()]
        channels.sort(key=lambda r: r["frequency_hz"])
        for ch in channels:
            ch["calls"] = {
                slot: {kind: round(s, 1) for kind, s in use.items()}
                for slot, use in sorted(ch["calls"].items())
            }
        return {
            "scans": scans,
            "capped": capped,
            "latest": latest,
            "channels": channels,
            "networks": networks(channels),
        }

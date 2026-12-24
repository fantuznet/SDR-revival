"""DMR channels heard live: the monitor's results in the message store, one row per channel.

Many repeaters transmit only while somebody talks, so the channels of a day
are spread over tens of thousands of results (`monitors.Heard` reads them).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from . import monitors

MAX_CHANNELS = 300
SAME_HZ = 4_500  # channels are at least 9 kHz apart; a warming radio drifts less than this
BURST_S = 0.06  # each time slot comes round every 60 ms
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


def _sightings(result: dict, when: float, station: str) -> Iterator[dict]:
    return (_sighting(ch, when, station) for ch in result["channels"])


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


class Heard(monitors.Heard):
    """Channels heard in the last hours, from the message store."""

    def __init__(self):
        super().__init__("dmr", _sightings, _add)

    def read(self, store: Any, hours: float, now: float) -> dict:
        found = super().read(store, hours, now)
        channels = [{k: v for k, v in r.items() if k != "anchor"} for r in found.pop("rows")]
        channels.sort(key=lambda r: r["frequency_hz"])
        for ch in channels:
            ch["calls"] = {
                slot: {kind: round(s, 1) for kind, s in use.items()}
                for slot, use in sorted(ch["calls"].items())
            }
        return {**found, "channels": channels, "networks": networks(channels)}

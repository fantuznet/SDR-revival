"""What `sdrdsp netwatch` says about TETRAPOL in one block of samples: a short row per carrier.

On a control channel `traffic_share` is the share of its signalling blocks that carry a message,
on a traffic channel the share of the time somebody had it: at rest it only repeats a frame.
Neighbours, channels handed out and channels that a cell keeps are numbers: the frequency
behind a number is not in the published interface, and the dashboard works it out from where the
channels are heard (sdrbox/tetrapol.py).

A slice may hold 24 carriers, and a line of more than 32 kB is not handed to another box. So a
row leaves out what does not apply, and names channels in short lists: `granted` has [number,
scrambling code, times, times marked as encrypted, times marked as clear], `own` has [number,
scrambling code, use]. A carrier without `direction` is that of a base station. One with
`blocks` was looked at in turns with others: this look stands for so many blocks.

`read_share` is the share of its frames that could be read, 1.0 without an error.

One real channel repeats a frame at rest that fits no code, as other systems may. Such a carrier
gets a row with `repeats` and nothing read. It counts only when a cell hands out its channel.
"""

from __future__ import annotations

from . import phy, receiver, scan

MAX_GRANTED = 5  # channels handed out by one cell in a block of 2.5 s: the most frequent ones
GRANTED = ("channel", "scrambling_code", "times", "encrypted", "clear")
OWN = ("channel", "scrambling_code", "use")


def _site(cell: dict | None) -> str | None:
    """The cell in the order the network counts: base network, switch, base station."""
    if not cell or cell["station"] is None:
        return None
    return f"{cell['base_network']}-{cell['switch']}-{cell['station']}"


def row(c: dict) -> dict:
    if c.get("repeats"):
        turns = {k: c[k] for k in ("blocks",) if k in c}
        at = {"frequency_hz": round(c["frequency_hz"]), "level_db": c.get("level_db")}
        return {**at, "repeats": True, "traffic_share": 0.0, **turns}
    net, cell = c.get("network"), c.get("cell")
    control = c["kind"] == receiver.CONTROL
    granted = sorted(c.get("granted", []), key=lambda g: -g["times"])[:MAX_GRANTED]
    out = {
        "frequency_hz": round(c["frequency_hz"]),
        "level_db": c.get("level_db"),
        "kind": c["kind"],
        "direction": c["direction"] if c["direction"] != phy.DOWN else None,
        "scrambling_code": c["scrambling_code"],
        "network": f"{net['country_code']}-{net['network']}" if net else None,
        "site": _site(cell),
        "location_area": cell["location_area"] if cell else None,
        "connected": cell["connected"] if cell else None,
        "simulcast": cell["simulcast"] if cell else None,
        "neighbours": [n["channel"] for n in c.get("neighbours", [])],
        "own": [[o[k] for k in OWN] for o in c.get("own_channels", [])],
        "granted": [[g[k] for k in GRANTED] for g in granted],
        "traffic_share": c.get("signalling_share") if control else c.get("used_share"),
        "read_share": round(c["frames_read"] / c["frames"], 3) if c.get("frames") else None,
        "blocks": c.get("blocks"),
    }
    return {k: v for k, v in out.items() if v is not None and v != []}


def run(path: str, opts: dict) -> dict:
    found = scan.scan_recording(path, int(opts.get("max", scan.MAX_CARRIERS)), opts.get("turn"))
    return {
        "frequency_hz": found["centre_hz"],
        "carriers": [row(c) for c in found["carriers"] if c["tetrapol"] or c.get("repeats")],
        "networks": [
            {
                "network": f"{n['country_code']}-{n['network']}",
                "cells": n["cells"],
                "carriers": len(n["carriers"]),
            }
            for n in found["networks"]
        ],
        "candidates": found["candidates"],
        "capped": found["capped"],
    }

"""What `sdrdsp netwatch` says about TETRAPOL in one block of samples: a short row per carrier.

On a control channel `traffic_share` is the share of its signalling blocks that carry a message,
on a traffic channel the share of the time somebody had it: at rest it only repeats a frame.
Neighbours, channels handed out and channels that a cell keeps are numbers: the frequency behind a number is not in the
published interface, and the dashboard works it out from where the channels are heard
(sdrbox/tetrapol.py).
"""

from __future__ import annotations

from . import receiver, scan


def _site(cell: dict | None) -> str | None:
    """The cell in the order the network counts: base network, switch, base station."""
    if not cell or cell["station"] is None:
        return None
    return f"{cell['base_network']}-{cell['switch']}-{cell['station']}"


def row(c: dict) -> dict:
    net, cell = c.get("network"), c.get("cell")
    control = c["kind"] == receiver.CONTROL
    return {
        "frequency_hz": round(c["frequency_hz"]),
        "level_db": c.get("level_db"),
        "kind": c["kind"],
        "direction": c["direction"],
        "scrambling_code": c["scrambling_code"],
        "network": f"{net['country_code']}-{net['network']}" if net else None,
        "site": _site(cell),
        "location_area": cell["location_area"] if cell else None,
        "connected": cell["connected"] if cell else None,
        "simulcast": cell["simulcast"] if cell else None,
        "neighbours": [n["channel"] for n in c.get("neighbours", [])],
        "own": c.get("own_channels", []),
        "granted": c.get("granted", []),
        "encryption": c.get("encryption"),
        "traffic_share": c.get("signalling_share") if control else c.get("used_share"),
    }


def run(path: str, opts: dict) -> dict:
    found = scan.scan_recording(path, int(opts.get("max", scan.MAX_CARRIERS)))
    return {
        "frequency_hz": found["centre_hz"],
        "carriers": [row(c) for c in found["carriers"] if c["tetrapol"]],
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

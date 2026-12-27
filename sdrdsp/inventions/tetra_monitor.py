"""TETRA network monitor: which networks and cells are on the air, how busy, how encrypted.

trunk-id names the system on one channel from its physics. This goes one
layer further for TETRA only: it reads the broadcast signalling every
TETRA base station sends in the clear so that terminals can find it. From
a wideband block it finds every TETRA downlink and reports, per carrier,
the network (country and network code, colour code), the cell (its main
carrier and uplink, location area, services offered, security class),
the neighbour cells it announces, the carriers it sends radios to, the
share of slots carrying traffic and the share of signalling PDUs flagged encrypted.

It never decodes voice or data messages, never reads who is talking
(MAC addresses are skipped), and contains no decryption. The decoder is
sdrdsp.tetra (`sdrdsp tetra scan` gives the same answer with more detail).
"""

from __future__ import annotations

import math

META = {
    "name": "tetra",
    "title": "TETRA network monitor",
    "hardware": "Any receiver; a 400 MHz antenna; 2-20 MS/s over a TETRA band",
    "input": "SigMF recording over part of a TETRA band (a few seconds)",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Every TETRA carrier in the band: network, cell, neighbour cells, load, security "
    "class and encryption flags, from the broadcast signalling only",
    "references": [
        ("ETSI EN 300 392-2 (TETRA air interface)", "https://www.etsi.org/technologies/tetra"),
        ("osmo-tetra (reference decoder used in CI)", "https://osmocom.org/projects/tetra/wiki"),
    ],
}


def _near(rows: list[dict], own: str | None) -> list[dict]:
    """The neighbour cells, with their network only where it is not the cell's own."""
    keys = ("main_carrier_hz", "location_area", "load")
    return [
        {k: row[k] for k in keys} | ({} if row["network"] == own else {"network": row["network"]})
        for row in rows
        if row["main_carrier_hz"]
    ]


def _read_share(c: dict) -> float | None:
    """Of the blocks that carry signalling, the share whose check sum was right. Slots with a
    call in them say nothing: they are counted, never read."""
    signalling = c.get("signalling") or {}
    good = c.get("bsch_ok", 0) + sum(signalling.get("pdus", {}).values())
    bad = c.get("sync_bursts", 0) - c.get("bsch_ok", 0) + signalling.get("crc_failures", 0)
    return round(good / (good + bad), 3) if good + bad else None


def _compact(scan: dict) -> dict:
    """What a live block keeps: one row per carrier, the networks, no raw details. All of it is
    one line for the dashboard, and for other boxes at most 32 kB."""
    rows = []
    off = 1 + (scan["radio_error_ppm"] or 0) * 1e-6  # the radio's error is not the carrier's
    for c in scan["carriers"]:
        net = c.get("network") or {}
        cell = c.get("cell") or {}
        own = f"{net['mcc']}-{net['mnc']}" if net else None
        rows.append(
            {
                "frequency_hz": round(c["frequency_hz"] / off),
                "level_db": c.get("level_db"),
                "tetra": c.get("tetra", False),
                "network": own,
                "country": net.get("country"),
                "colour_code": net.get("colour_code"),
                "location_area": cell.get("location_area"),
                "main_carrier": bool(cell.get("is_main_carrier")),
                "air_encryption": cell.get("air_encryption"),
                "security": (cell.get("security") or {}).get("text"),
                "cell_hz": cell.get("main_carrier_hz"),
                "neighbours": _near(c.get("neighbours", []), own),
                "granted": c.get("granted", []),
                "encryption": c.get("encryption"),
                "traffic_share": c.get("traffic_share"),
                "read_share": _read_share(c),
                "radio_error_ppm": c.get("radio_error_ppm"),
            }
        )
    return {
        "radio_error_ppm": scan["radio_error_ppm"],
        "carriers": rows,
        "networks": [
            {
                "network": f"{n['mcc']}-{n['mnc']}",
                "country": n.get("country"),
                "carriers": len(n["carriers"]),
                "location_areas": n["location_areas"],
                "air_encryption": n.get("air_encryption", False),
                "security": n["security"],
            }
            for n in scan["networks"]
        ],
        "tetra_carriers": scan["tetra_carriers"],
        "candidates": scan["candidates"],
        "capped": scan["capped"],
    }


def demo(seed: int = 1) -> dict:
    from ..tetra.cli import demo as tetra_demo

    res = tetra_demo(seed)
    return {"ok": res["ok"], "checks": res["checks"], **_compact(res["scan"])}


def run(path: str, opts: dict) -> dict:
    from ..tetra import scan
    from ._common import read_iq

    seconds = float(opts.get("seconds", scan.DECODE_SECONDS))
    if not math.isfinite(seconds) or not 0.5 <= seconds <= 30:
        raise ValueError("seconds must be 0.5 to 30")
    from .. import sigmf_io

    rate = float(sigmf_io.read_meta(path)["sample_rate"])
    try:
        most = int(opts.get("max", 16))
    except (TypeError, ValueError):
        raise ValueError("max must be a whole number of carriers (1-64)") from None
    if not 1 <= most <= 64:
        raise ValueError("max must be 1 to 64 carriers")
    iq, rate, freq = read_iq(path, int(seconds * rate) if rate > 0 else None)
    if rate < 36_000:
        raise ValueError(f"{rate:g} S/s is too slow for TETRA (36 kS/s or more)")
    if len(iq) < 1.1 * rate:
        raise ValueError("record at least 1.1 s: sync bursts come once per 1.02 s multiframe")
    res = scan.scan_iq(iq, rate, freq, most)
    return {"frequency_hz": freq, **_compact(res)}

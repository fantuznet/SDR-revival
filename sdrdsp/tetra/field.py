"""Offline comparison of an existing scan with an independent frequency reading."""

from __future__ import annotations

import json
import os
import stat
from decimal import Decimal

MAX_SCAN_BYTES = 256 * 1024
MAX_ROWS = 64  # maximum --max accepted by tetra scan
TOLERANCE_PPM = 0.5


def _load(path: str) -> dict:
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with open(path, "rb", opener=lambda p, mode: os.open(p, mode | flags)) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("expected a regular scan file")
            raw = f.read(MAX_SCAN_BYTES + 1)
    except OSError:
        raise ValueError("cannot open the scan file") from None
    if len(raw) > MAX_SCAN_BYTES:
        raise ValueError("scan exceeds 256 KiB")
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError):
        raise ValueError("expected a JSON document from tetra scan") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("carriers"), list):
        raise ValueError("expected carriers from tetra scan")
    if len(doc["carriers"]) > MAX_ROWS or any(not isinstance(c, dict) for c in doc["carriers"]):
        raise ValueError("expected at most 64 carrier objects")
    return doc


def _measurement(c: dict, reference_ppm: float | None) -> dict | None:
    # All evidence must come from the same carrier. In particular the scan's
    # top-level ppm may have come from a different network.
    net, cell = c.get("network"), c.get("cell")
    if not isinstance(net, dict) or not isinstance(cell, dict):
        return None
    syncs, mcc, mnc = c.get("bsch_ok"), net.get("mcc"), net.get("mnc")
    main, measured = cell.get("main_carrier_hz"), c.get("frequency_hz")
    if not (
        c.get("tetra") is True
        and type(syncs) is int
        and 2 <= syncs <= 1024
        and type(mcc) is int
        and 0 <= mcc < 1024
        and type(mnc) is int
        and 0 <= mnc < 16384
        and cell.get("is_main_carrier") is True
        and type(main) is int
        and 0 < main < 2_000_000_000
        and type(measured) in (int, float)
        and abs(measured - main) < 5000
    ):
        return None
    # Compare using the scan frequencies before rounding to the displayed
    # precision. A reported 0.50 ppm can be over the acceptance threshold.
    ppm = (Decimal(str(measured)) - main) * 1_000_000 / main
    row = {"mcc": mcc, "mnc": mnc, "bsch_ok": syncs, "main_carrier_hz": main, "ppm": float(ppm)}
    if reference_ppm is not None:
        error = abs(ppm - Decimal(str(reference_ppm)))
        row.update(delta_ppm=float(error), within_tolerance=error <= TOLERANCE_PPM)
    return row


def verify(path: str, source: str, radio: str, gain_db: float, gpsdo_ppm: float | None) -> dict:
    if not -200 <= gain_db <= 200:
        raise ValueError("gain must be between -200 and 200 dB")
    if gpsdo_ppm is not None and not -1000 <= gpsdo_ppm <= 1000:
        raise ValueError("reference error must be between -1000 and 1000 ppm")
    doc = _load(path)
    rate = doc.get("rate")
    if type(rate) not in (int, float) or not 36_000 <= rate <= 1e9:
        raise ValueError("missing or invalid scan sample rate")
    rows = [row for c in doc["carriers"] if (row := _measurement(c, gpsdo_ppm))]
    result = "inconclusive"
    if not rows:
        reason = "No main carrier with repeated valid sync bursts, MCC/MNC and SYSINFO."
    elif gpsdo_ppm is None:
        reason = "Supply an independent GPSDO measurement to compare frequency error."
    elif all(r["within_tolerance"] for r in rows):
        result, reason = "pass", "All measured main carriers agree with the reference."
    elif any(r["within_tolerance"] for r in rows):
        reason = "Main carriers disagree. Check each measurement separately."
    else:
        result, reason = (
            "fail",
            "All measured main carriers differ from the reference by over 0.5 ppm.",
        )
    return {
        "ok": result == "pass",
        "result": result,
        "reason": reason,
        "declared_source": source,
        "radio": radio,
        "gain_db": gain_db,
        "rate": rate,
        "gpsdo_ppm": gpsdo_ppm,
        "tolerance_ppm": TOLERANCE_PPM,
        "measurements": rows,
    }

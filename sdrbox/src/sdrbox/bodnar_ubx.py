"""Passive u-blox navigation telemetry from a single Leo Bodnar HID session.

The Mini report framing is documented in bvernoux/lbe-142x's model_mini.c.
Only reports with status bit 7 set carry UBX bytes. No vendor command is
sent to start a stream. A receiver fix and oscillator lock are independent.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

READ_TIMEOUT = 2.0
MAX_REPORTS = 32
REPORT_SIZE = 64  # two status bytes, then up to 62 bytes of UBX stream
MAX_SATELLITES = 64
MAX_PAYLOAD = 8 + 12 * MAX_SATELLITES
SYNC = b"\xb5\x62"
NAV_PVT = b"\x01\x07"
NAV_SAT = b"\x01\x35"
FIXES = ("no fix", "dead reckoning", "2D", "3D", "GNSS + dead reckoning", "time only")
SYSTEMS = ("GPS", "SBAS", "Galileo", "BeiDou", "IMES", "QZSS", "GLONASS", "NavIC")


class Input(Protocol):
    def read_input(self, size: int, timeout: float) -> bytes: ...


def _checksum(data: bytes) -> bytes:
    a = b = 0
    for value in data:
        a = (a + value) & 255
        b = (b + a) & 255
    return bytes((a, b))


def _navigation(kind: bytes, payload: bytes, result: dict) -> bool:
    """Publish only a complete supported layout. Never return a raw message."""
    if kind == NAV_PVT:
        if len(payload) != 92 or payload[20] >= len(FIXES):
            return False
        result["fix"] = FIXES[payload[20]]
        result["fix_ok"] = bool(payload[21] & 1)  # gnssFixOK
        if result["seen"] is None:
            result["used"] = payload[23]
        return True

    # NAV-SAT v1. Its counts and flags always describe the same list, even
    # when NAV-PVT was emitted at a different rate or in a different epoch.
    if len(payload) < 8 or payload[4] != 1 or len(payload) != 8 + 12 * payload[5]:
        return False
    satellites = []
    for start in range(8, len(payload), 12):
        system, sv, cno = payload[start : start + 3]
        satellites.append(
            {
                "gnss": SYSTEMS[system] if system < len(SYSTEMS) else f"GNSS {system}",
                "sv": sv,
                "cno": cno,
                "used": bool(payload[start + 8] & 8),  # svUsed
            }
        )
    result["satellites"] = satellites
    result["seen"] = len(satellites)
    result["used"] = sum(s["used"] for s in satellites)
    return True


def _consume(buffer: bytearray, result: dict, *, final: bool = False) -> None:
    """Consume complete packets, saving a split sync word or packet for the next report."""
    stats = result["stats"]
    pos = 0
    while (start := buffer.find(SYNC, pos)) != -1:
        pos = start + 1  # resynchronize on the next marker after a bad candidate
        if len(buffer) - start < 6:
            if not final:
                del buffer[:start]
                return
            stats["truncated"] += 1
            break
        size = int.from_bytes(buffer[start + 4 : start + 6], "little")
        if size > MAX_PAYLOAD:
            stats["malformed"] += 1
            continue
        end = start + 8 + size
        if end > len(buffer):
            if not final:
                del buffer[:start]
                return
            stats["truncated"] += 1
            continue
        if _checksum(buffer[start + 2 : end - 2]) != buffer[end - 2 : end]:
            stats["checksum_errors"] += 1
            continue
        pos = end
        kind = buffer[start + 2 : start + 4]
        if kind not in (NAV_PVT, NAV_SAT):
            stats["unknown"] += 1
        elif _navigation(kind, buffer[start + 6 : end - 2], result):
            stats["decoded"] += 1
        else:
            stats["malformed"] += 1

    # A sync word can straddle a report boundary. Bytes in a verified
    # packet, including either checksum byte, cannot start a second one.
    if not final and pos < len(buffer) and buffer[-1] == SYNC[0]:
        del buffer[:-1]
    else:
        buffer.clear()


def read_telemetry(
    t: Input, timeout: float = READ_TIMEOUT, *, clock: Callable[[], float] = time.monotonic
) -> dict:
    """Read one bounded sample. The caller owns the session and handles I/O errors."""
    stats = {
        "reports": 0,
        "data_reports": 0,
        "decoded": 0,
        "checksum_errors": 0,
        "malformed": 0,
        "unknown": 0,
        "truncated": 0,
    }
    result = {
        "fix": None,
        "fix_ok": None,
        "used": None,
        "seen": None,
        "satellites": [],
        "stats": stats,
    }
    buffer = bytearray()
    deadline = clock() + min(READ_TIMEOUT, max(0.0, timeout))
    for _ in range(MAX_REPORTS):
        left = deadline - clock()
        if left <= 0:
            break
        frame = t.read_input(REPORT_SIZE, left)
        if not frame:
            break
        stats["reports"] += 1
        if not 2 <= len(frame) <= REPORT_SIZE or (len(frame) == 2 and frame[1] & 0x80):
            stats["malformed"] += 1
            _consume(buffer, result, final=True)  # discontinuity in the byte stream
            continue
        if not frame[1] & 0x80:
            continue  # keepalives can fall between two parts of a valid packet
        stats["data_reports"] += 1
        buffer.extend(frame[2:])
        _consume(buffer, result)
        if result["fix"] is not None and result["seen"] is not None:
            break
    _consume(buffer, result, final=True)
    result["available"] = bool(stats["decoded"])
    if not stats["reports"]:
        note = "No clock reports received in the sample window."
    elif not stats["data_reports"] and stats["malformed"]:
        note = "Malformed clock reports. No usable UBX data received."
    elif not stats["data_reports"]:
        note = "No UBX stream observed. This firmware may require activation or lack support."
    elif not result["available"]:
        note = "UBX data present. No complete, valid NAV-PVT or NAV-SAT message received."
    elif result["fix"] is None:
        note = "No NAV-PVT fix report received."
    elif result["seen"] is None:
        note = "No NAV-SAT satellite list received."
    else:
        note = ""
    result["note"] = note
    return result

"""Bounded u-blox navigation telemetry from a single Leo Bodnar HID session.

The Mini report framing is documented in bvernoux/lbe-142x's model_mini.c.
Only reports with status bit 7 set carry UBX bytes. A passive sample sends
nothing. On request the receiver is asked once per message: a UBX poll reads a
value and changes no setting. A receiver fix and oscillator lock are independent.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

READ_TIMEOUT = 2.0
MAX_REPORTS = 2048  # the time budget ends a sample: one report per USB frame for 2 s
REPORT_SIZE = 64  # two status bytes, then up to 62 bytes of UBX stream
MAX_SATELLITES = 64
MAX_PAYLOAD = 8 + 12 * MAX_SATELLITES
SYNC = b"\xb5\x62"
NAV_PVT = b"\x01\x07"
NAV_SAT = b"\x01\x35"
NAV_SVINFO = b"\x01\x30"  # satellites on a u-blox 7, which has no NAV-SAT
ASK = (NAV_PVT, NAV_SVINFO, NAV_SAT)
ASK_WAIT = 0.6  # seconds for an answer before the next question
FIXES = ("no fix", "dead reckoning", "2D", "3D", "GNSS + dead reckoning", "time only")
SYSTEMS = ("GPS", "SBAS", "Galileo", "BeiDou", "IMES", "QZSS", "GLONASS", "NavIC")


class Input(Protocol):
    def read_input(self, size: int, timeout: float) -> bytes: ...


def valid_report(frame: bytes) -> bool:
    """A classic status can be two bytes, unless bit 7 announces more data."""
    return 2 <= len(frame) <= REPORT_SIZE and not (len(frame) == 2 and frame[1] & 0x80)


def _checksum(data: bytes) -> bytes:
    a = b = 0
    for value in data:
        a = (a + value) & 255
        b = (b + a) & 255
    return bytes((a, b))


def _navigation(kind: bytes, payload: bytes, result: dict) -> bool:
    """Publish only a complete supported layout. Never return a raw message."""
    if kind == NAV_PVT:
        # 84 bytes on a u-blox 7, 92 since the M8. The fields used are the same.
        if len(payload) not in (84, 92) or payload[20] >= len(FIXES):
            return False
        result["fix"] = FIXES[payload[20]]
        result["fix_ok"] = payload[20] != 0 and bool(payload[21] & 1)  # gnssFixOK
        if result["seen"] is None:
            result["used"] = payload[23]
        return True

    if kind == NAV_SVINFO:
        if len(payload) < 8 or len(payload) != 8 + 12 * payload[4]:
            return False
        rows = [payload[i : i + 12] for i in range(8, len(payload), 12)]
        _satellites(result, [(*_svinfo_name(r[1]), r[4], bool(r[2] & 1)) for r in rows])
        return True

    # NAV-SAT v1. Its counts and flags always describe the same list, even
    # when NAV-PVT was emitted at a different rate or in a different epoch.
    if len(payload) < 8 or payload[4] != 1 or len(payload) != 8 + 12 * payload[5]:
        return False
    satellites = []
    for start in range(8, len(payload), 12):
        system, sv, cno = payload[start : start + 3]
        name = SYSTEMS[system] if system < len(SYSTEMS) else f"GNSS {system}"
        satellites.append((name, sv, cno, bool(payload[start + 8] & 8)))  # svUsed
    _satellites(result, satellites)
    return True


def _satellites(result: dict, rows: list[tuple[str, int, int, bool]]) -> None:
    result["satellites"] = [
        {"gnss": gnss, "sv": sv, "cno": cno, "used": used} for gnss, sv, cno, used in rows
    ]
    result["seen"] = len(rows)
    result["used"] = sum(used for *_, used in rows)


def _svinfo_name(sv: int) -> tuple[str, int]:
    """System and number in it, from the single number a u-blox 7 uses."""
    if 65 <= sv <= 96:
        return "GLONASS", sv - 64
    for first, last, gnss in ((1, 32, "GPS"), (120, 158, "SBAS"), (193, 197, "QZSS")):
        if first <= sv <= last:
            return gnss, sv
    return ("GLONASS" if sv == 255 else "GNSS"), sv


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
        if kind not in ASK:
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
    t: Input,
    timeout: float = READ_TIMEOUT,
    *,
    clock: Callable[[], float] = time.monotonic,
    ask: Callable[[bytes], None] | None = None,
) -> dict:
    """Read one bounded sample. The caller owns the session and handles I/O errors.

    `ask` sends a poll for one message type. Without it nothing is sent."""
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
        "clock": {"sat_lock": None, "pll_lock": None, "loss_count": None},
        "receiver_data": None,
        "fix": None,
        "fix_ok": None,
        "used": None,
        "seen": None,
        "satellites": [],
        "stats": stats,
    }
    buffer = bytearray()
    deadline = clock() + min(READ_TIMEOUT, max(0.0, timeout))
    questions, next_ask, decoded = list(ASK) if ask else [], 0.0, 0
    for _ in range(MAX_REPORTS):
        left = deadline - clock()
        if left <= 0:
            break
        # Wait for the clock's own status report before sending anything.
        # An older LBE-1418 can send only the two status bytes. Its receiver
        # has no return path and must never be queried.
        if ask and questions and result["receiver_data"]:
            now = deadline - left
            if len(questions) == len(ASK) or now >= next_ask or stats["decoded"] > decoded:
                ask(questions.pop(0))
                next_ask, decoded = now + ASK_WAIT, stats["decoded"]
                left = deadline - clock()
                if left <= 0:
                    break
        frame = t.read_input(REPORT_SIZE, left)
        if not frame:
            break
        stats["reports"] += 1
        if not valid_report(frame):
            stats["malformed"] += 1
            _consume(buffer, result, final=True)  # discontinuity in the byte stream
            continue
        result["clock"].update(
            sat_lock=not frame[1] & 0x01, pll_lock=not frame[1] & 0x02, loss_count=frame[0]
        )
        if len(frame) > 2:
            result["receiver_data"] = True
        elif result["receiver_data"] is None:
            result["receiver_data"] = False
            if ask:
                break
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
    elif result["receiver_data"] is False:
        note = "Receiver unavailable. Two-byte clock reports have no room for receiver data."
    elif not stats["data_reports"] and stats["malformed"]:
        note = "Malformed clock reports. No usable UBX data received."
    elif not stats["data_reports"] and ask:
        note = "The receiver did not answer."
    elif not stats["data_reports"]:
        note = (
            "No UBX stream observed. This clock may not send one by itself. "
            "To ask its receiver once, run: sdrbox gpsdo telemetry --ask"
        )
    elif not result["available"]:
        note = "UBX data present. No complete, valid navigation message received."
    elif result["fix"] is None:
        note = "No NAV-PVT fix report received."
    elif result["seen"] is None:
        note = "No satellite list (NAV-SAT or NAV-SVINFO) received."
    else:
        note = ""
    result["note"] = note
    return result

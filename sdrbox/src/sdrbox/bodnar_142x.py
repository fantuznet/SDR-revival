"""Read one LBE-142x status report. No configuration commands or serial traffic.

The 0x4B layouts are documented in bvernoux/lbe-142x (model_1420.c,
model_1421.c). The LBE-1423 has different connectors. Only interpret the
common lock and antenna flags on that model. See docs/bodnar-142x.md.
"""

from __future__ import annotations

from typing import Protocol

SINGLE = "2443"
DUAL = "2444"
DIFFERENTIAL = "226f"
REPORT_ID = 0x4B
REPORT_SIZE = 60


class FeatureReader(Protocol):
    def get_feature(self, report_id: int, size: int) -> bytes: ...


def supports(pid: str) -> bool:
    """Only for HID devices already matched to vendor 1dd2 by the caller."""
    return pid in (SINGLE, DUAL, DIFFERENTIAL)


def read_status(pid: str, transport: FeatureReader) -> tuple[dict, dict | None]:
    """Return status and optional settings. The caller owns and closes the transport."""
    from .bodnar import _hz

    if not supports(pid):
        raise ValueError("unknown LBE-142x product id")
    data = transport.get_feature(REPORT_ID, REPORT_SIZE)
    if len(data) != REPORT_SIZE or data[0] != REPORT_ID:
        raise ValueError("expected a 60-byte LBE-142x status report with ID 0x4B")

    # These are positive lock indicators, unlike the two classic input bytes.
    flags = data[1]
    gps = bool(flags & 1)
    pll = bool(flags & 2)
    status = {
        "sat_lock": gps,
        "pll_lock": pll,
        "locked": gps and pll,
        "loss_count": None,
        "antenna_ok": bool(flags & 4),
        "mode": None,
        "pps_enabled": None,
        "error": "",
    }
    if pid == DIFFERENTIAL:
        return status, None

    dual = pid == DUAL
    status["mode"] = "FLL" if data[18] else "PLL"
    status["pps_enabled"] = bool(flags & 0x80) if dual else None

    outputs = []
    # The single-output firmware does not mirror an enable bit. Its power
    # setting also has a different offset from the dual-output reports.
    for n, offset, power in ((1, 6, 19), (2, 14, 20)) if dual else ((1, 6, 10),):
        enabled = bool(flags & (0x10 << n)) if dual else None
        pulse = n == 1 and status["pps_enabled"]
        # In PPS mode the stored square-wave frequency does not describe OUT1.
        hz = 1 if pulse else int.from_bytes(data[offset : offset + 4], "little")
        if hz > (1_400_000_000 if dual else 1_600_000_000) or (not hz and enabled is not False):
            status["error"] = f"LBE-142x output {n} frequency outside the supported range"
            return status, None
        outputs.append(
            {
                "n": n,
                "enabled": enabled,
                "power_low": bool(data[power]),
                "hz": hz or None,
                "text": "1 PPS" if pulse else _hz(hz) if hz else "frequency unavailable",
                "exact": bool(hz),
            }
        )

    return status, {"outputs": outputs, "drive_ma": None, "drive_dbm": None, "problems": []}

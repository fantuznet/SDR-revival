"""Remove the bladeRF 1's DC offset before a station starts.

A bladeRF 1 (x40, x115) adds a constant at the frequency it is tuned to, about
ten times its noise. `cal dc rx` of bladeRF-cli measures it and sets the
radio's own correction. That correction depends on the gain and the frequency,
and stays in the radio until it loses power or is calibrated again. So the gain
launcher runs it at every start of a station, with the gain of the station's
band, and keeps the result with that band in the gain store.

Receive only: `cal dc rx` never enables the transmitter. `cal lms`,
`cal dc tx` and `cal dc rxtx` do, so they must not be used here.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable
from typing import Any

from . import gainmodel
from .config import DeviceSpec, Station, xb200_filter
from .inventory import Device
from .processio import run_control

TIMEOUT_S = 20.0
DEFAULT_GAIN = 30  # dB, what sdrdsp starts a bladeRF with
_RESULT = re.compile(r"RX DC ([IQ]): Value =\s*(-?\d+), Error =\s*(-?[\d.]+)")
_NOT_OPEN = re.compile(r"(?i)failed to open|no devices? |could not open|busy")
_OTHER_BOARD = re.compile(r"(?i)not supported|unsupported")


class CalError(ValueError):
    pass


class NotNeeded(CalError):
    """This bladeRF has no such calibration (bladeRF 2.0)."""


def wanted(policy: dict, dev: Device | None, st: Station | None = None) -> bool:
    """Whether a station on this radio starts with the calibration."""
    return (
        bool(policy.get("dc_calibration"))
        and dev is not None
        and dev.driver == "bladerf"
        and not dev.remote
        and (st is None or st.extra.get("lna") != "unified")  # a bladeRF 2.0
    )


def argv(dev: Device, spec: DeviceSpec, freq: float, setting: Any) -> list[str]:
    stages = gainmodel.resolved_stages("bladerf", DEFAULT_GAIN if setting is None else setting)
    steps = [
        # Before tuning: the board's switches may still point at the transverter.
        *(["xb 200 enable"] if xb200_filter(spec.options) != "disabled" else []),
        f"set frequency rx {int(freq)}",
        # A bladeRF 2.0 refuses `lnagain`, and bladeRF-cli stops at the first error.
        f"set lnagain {stages['lna']:g}",
        f"set rxvga1 {stages['rxvga1']:g}",
        f"set rxvga2 {stages['rxvga2']:g}",
        "cal dc rx",
    ]
    radio = ["-d", f"*:serial={dev.serial}"] if dev.serial else []
    return ["bladeRF-cli", *radio, "-e", "; ".join(steps)]


def run(
    dev: Device,
    spec: DeviceSpec,
    freq: float,
    setting: Any,
    runner: Callable[..., subprocess.CompletedProcess] | None = None,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Calibrate now; what the gain store keeps, or CalError."""
    cmd = argv(dev, spec, freq, setting)
    for attempt in range(3):  # the radio may still be closing after a handover
        try:
            proc = (runner or run_control)(cmd, timeout=TIMEOUT_S)
        except FileNotFoundError:
            raise CalError("bladeRF-cli is not installed") from None
        except subprocess.TimeoutExpired:
            raise CalError(f"calibration took longer than {TIMEOUT_S:g} s") from None
        text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        # bladeRF-cli may exit 0 after an error: only the two values count.
        found = {axis.lower(): (int(v), float(e)) for axis, v, e in _RESULT.findall(text)}
        if len(found) == 2:
            return {
                "i": found["i"][0],
                "q": found["q"][0],
                "left": round(max(abs(found["i"][1]), abs(found["q"][1])), 3),
                "freq": int(freq),
                "label": gainmodel.label("bladerf", DEFAULT_GAIN if setting is None else setting),
                "at": time.time(),
            }
        if not _NOT_OPEN.search(text) or attempt == 2:
            break
        sleep(2.0)
    if _OTHER_BOARD.search(text):
        raise NotNeeded("only a bladeRF 1 (x40, x115) has this calibration")
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()] or ["no output"]
    raise CalError(tail[-1][:200])

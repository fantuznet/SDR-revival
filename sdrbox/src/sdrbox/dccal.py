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
_RESULT = re.compile(
    r"^[ \t]*RX DC ([IQ]): Value =[ \t]*(-?\d{1,6}), Error =[ \t]*(-?\d{1,6}(?:\.\d{1,9})?)[ \t\r]*$",
    re.M,
)
_AXIS = re.compile(r"^[ \t]*RX DC [IQ]:", re.M)
_ERROR = re.compile(r"^[ \t]*(?:\[ERROR\]|Error:).*", re.I | re.M)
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
        and not dev.get("node")
        and dev.selectable_by_serial
        and re.fullmatch(r"[0-9a-fA-F]{8,32}", dev.serial) is not None
        and bool(dev.serial.strip("0"))
        and not re.search(r"\bmicro\b|\bxa[459]\b|bladerf\s*2\.0", dev.label, re.I)
        and (st is None or st.extra.get("lna") != "unified")  # a bladeRF 2.0
    )


def argv(dev: Device, spec: DeviceSpec, freq: float, setting: Any) -> list[str]:
    if not wanted({"dc_calibration": True}, dev):
        raise CalError("need a local bladeRF Classic with a hardware serial")
    xb = xb200_filter(spec.options) != "disabled"
    if not (60_000 if xb else 300_000_000) <= freq <= 3_800_000_000:
        raise CalError("frequency outside the configured bladeRF tuning range")
    stages = gainmodel.resolved_stages("bladerf", DEFAULT_GAIN if setting is None else setting)
    steps = [
        # Before tuning: the board's switches may still point at the transverter.
        *(["xb 200 enable"] if xb else []),
        f"set frequency rx {int(freq)}",
        f"set lnagain {stages['lna']:g}",
        f"set rxvga1 {stages['rxvga1']:g}",
        f"set rxvga2 {stages['rxvga2']:g}",
        "cal dc rx",
    ]
    from . import firmware_bladerf  # large, and most stations start without it

    return [firmware_bladerf.CLI, "-d", f"*:serial={dev.serial}", "-e", "; ".join(steps)]


def _verify(dev: Device, text: str, xb: bool) -> None:
    """Check the reported identity before any tuning, gain or expansion commands."""
    from . import firmware_bladerf

    if [s.lower() for s in firmware_bladerf.parse_probe(text)] != [dev.serial.lower()]:
        raise CalError("cannot verify the selected bladeRF serial")
    board = firmware_bladerf.parse_info(dev.serial, text)
    if board.revision not in ("x40", "x115"):
        raise NotNeeded("cannot confirm a bladeRF Classic (x40, x115)")
    if xb:
        modes = re.findall(r"(?im)^[ \t]*SMB mode:[ \t]*(.*)$", text)
        if len(modes) != 1 or modes[0].strip().lower() not in ("disabled", "unavailable"):
            raise CalError("cannot confirm J62 is unused for the XB-200")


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
    xb = xb200_filter(spec.options) != "disabled"
    probe = [*cmd[:3], "-e", "info", *(["-e", "print smb_mode"] if xb else [])]
    for attempt in range(3):  # the radio may still be closing after a handover
        try:
            proc = (runner or run_control)(probe, timeout=TIMEOUT_S)
            text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
            if _NOT_OPEN.search(text):
                if attempt == 2:
                    break
                sleep(2.0)
                continue
            if error := _ERROR.search(text):
                raise CalError(error[0].strip()[:200])
            if proc.returncode:
                break
            _verify(dev, text, xb)
            proc = (runner or run_control)(cmd, timeout=TIMEOUT_S)
        except FileNotFoundError:
            raise CalError("bladeRF-cli is not installed") from None
        except OSError as exc:
            raise CalError(f"cannot run bladeRF-cli: {exc}") from None
        except subprocess.TimeoutExpired:
            raise CalError(f"calibration took longer than {TIMEOUT_S:g} s") from None
        text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        # bladeRF-cli can exit 0 after an error. A repeated or malformed
        # axis must not silently overwrite an earlier calibration result.
        if error := _ERROR.search(text):
            raise CalError(error[0].strip()[:200])
        found = {axis.lower(): (int(v), float(e)) for axis, v, e in _RESULT.findall(text)}
        if len(_AXIS.findall(text)) > 2:
            raise CalError("ambiguous RX DC calibration results")
        if not proc.returncode and len(found) == 2:
            return {
                "i": found["i"][0],
                "q": found["q"][0],
                "left": round(max(abs(found["i"][1]), abs(found["q"][1])), 3),
                "freq": int(freq),
                "label": gainmodel.label("bladerf", DEFAULT_GAIN if setting is None else setting),
                "at": time.time(),
            }
        break  # Never replay a command that might already have reached the radio.
    if _OTHER_BOARD.search(text):
        raise NotNeeded("only a bladeRF 1 (x40, x115) has this calibration")
    tail = [ln.strip() for ln in text.splitlines() if ln.strip()] or ["no output"]
    raise CalError(tail[-1][:200])

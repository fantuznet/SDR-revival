"""What a measured clock error says about the reference a radio runs from.

`sdrbox clock` reads which clock input a radio selected. That does not show
whether the 10 MHz on it is right. An independent transmitter with known
frequency accuracy can reveal a discrepancy. Agreement alone cannot
identify a GPSDO or verify its lock state.

The limits of that reasoning decide the verdicts here:

- a good crystal can be close to zero by chance, so only a result within
  MATCH_PPM, its uncertainty included, counts as a match, and only with a
  reference signal at the radio's input;
- a result says nothing about now once the radio was plugged in again;
- a result far from zero is a clear no, however often it was right before.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Any

from . import bench
from .units import format_hz

MISS = "ppm_miss"  # history entry: an external reference that did not hold
MATCH_PPM = 0.05  # error plus uncertainty; the Airspy R2's own crystal: 0.5 ppm
MAX_AGE = 86400.0  # seconds; an older result is shown but proves nothing now
ERRORS = {"dab": "ppm_timing_err", "gps": "sigma_ppm"}  # where each method keeps it
METHODS = ("dab", "carrier", "gps")
VERDICTS = {
    "match": "follows the reference",
    "weak": "fits, but no proof",
    "mismatch": "does not follow the reference",
    "crystal": "own crystal",
    "unsure": "too uncertain",
    "old": "out of date",
}


def _number(value: Any) -> float | None:
    if type(value) not in (int, float) or abs(value) > 1e11 or not math.isfinite(value):
        return None
    return float(value)


def _reference(entry: dict) -> str:
    ref = entry.get("reference")
    if entry["method"] == "carrier" and _number(ref):
        return format_hz(ref)
    text = ref[:60] if isinstance(ref, str) and ref.isprintable() else "?"
    return f"DAB+ {text}" if entry["method"] == "dab" else text


def _points(
    entries: Sequence[dict], device: str, now: float, receiver_id: str | None
) -> list[tuple[float, float, dict]]:
    out = []
    for e in entries:
        if (
            not isinstance(e, dict)
            or e.get("kind") not in ("ppm", MISS)
            or e.get("device") != device
            or ("airspy_id" in e and (not receiver_id or e["airspy_id"] != receiver_id))
            or e.get("method") not in METHODS
            or e.get("simulated")
        ):
            continue
        when, ppm = _number(e.get("time")), _number(e.get("ppm"))
        if when is None or ppm is None or not 0 < when <= now:
            continue
        out.append((when, ppm, e))
    return sorted(out, key=lambda p: p[0])


def _clock(when: float, now: float) -> str:
    today = time.strftime("%Y-%m-%d", time.localtime(now))
    t = time.localtime(when)
    same = time.strftime("%Y-%m-%d", t) == today
    return time.strftime("%H:%M" if same else "%Y-%m-%d %H:%M", t)


def _judge(
    ppm: float,
    err: float | None,
    method: str,
    clock: str,
    state: str,
) -> tuple[str, str]:
    limit = bench.LOCKED_PPM_FAIL
    if method != "carrier" and (err is None or err > limit):
        return "unsure", "Too uncertain to judge. Try another channel, more gain or a longer time."
    if clock != "external" and state != "external":
        return "crystal", "On its own crystal, for comparison."
    if abs(ppm) > limit:
        return "mismatch", (
            f"Outside ±{limit:g} ppm: this radio did not follow the reference. "
            "Check the 10 MHz cable, its level and the radio's clock input."
        )
    if state == "crystal":
        return "weak", "Close to zero, but the radio uses its own crystal. This can be chance."
    if state == "lost":
        return "weak", "Close to zero, but the radio reports no reference. This can be chance."
    if state not in ("external", "present"):
        return "weak", "Close to zero. Probe the radio to see if it uses its clock input."
    if err is None:
        return "weak", "Close to zero. The carrier's own accuracy is unknown."
    if abs(ppm) + err > MATCH_PPM:
        return "weak", f"Within ±{limit:g} ppm, which a good crystal can reach as well."
    return "match", (
        f"Within ±{MATCH_PPM:g} ppm with a signal on the clock input: "
        "as expected from a radio that follows the GPS reference."
    )


def evidence(
    entries: Sequence[dict],
    device: str,
    clock: str,
    state: str,
    plugged: float | None,
    now: float,
    *,
    receiver_id: str | None = None,
) -> dict | None:
    """The newest measurement of `device` and what it shows, or None without one.

    `clock` is the stations file's setting, `state` the clock input's reading
    (clockref.STATES) and `plugged` when the radio was last plugged in."""
    points = _points(entries, device, now, receiver_id)
    if not points:
        return None
    when, ppm, last = points[-1]
    detail = last["detail"] if isinstance(last.get("detail"), dict) else {}
    err = _number(detail.get(ERRORS.get(last["method"], "")))
    if err is not None and err < 0:
        err = None
    since = max(plugged or 0.0, now - MAX_AGE)
    runs = [p for t, p, _ in points if t >= since]
    channel = last.get("reference") if last["method"] == "dab" else None
    if not (isinstance(channel, str) and channel.isprintable() and channel.strip()):
        channel = None
    if plugged is not None and when < plugged:
        verdict = "old"
        text = f"The radio was plugged in again at {_clock(plugged, now)}. Measure again."
    elif when < since:
        verdict, text = "old", "More than a day old. Measure again."
    elif (
        receiver_id
        and state == "external"
        and last.get("clock_state")
        in (
            "crystal",
            "present",
            "lost",
        )
    ):
        verdict, text = "old", "The Airspy had a different clock state. Measure again."
    elif last["method"] == "dab" and not channel:
        verdict, text = "unsure", "The DAB+ channel was not recorded. Measure again."
    else:
        verdict, text = _judge(ppm, err, last["method"], clock, state)
    return {
        "ppm": round(ppm, 3),
        "err": None if err is None else round(err, 3),
        "carrier_ppm": _number(detail.get("ppm_carrier")),
        "method": last["method"],
        "channel": channel,
        "reference": _reference(last),
        "time": when,
        "time_text": _clock(when, now),
        "age_s": round(now - when, 1),
        "verdict": verdict,
        "verdict_text": VERDICTS[verdict],
        "text": text,
        "runs": len(runs),
        "low": round(min(runs), 3) if runs else None,
        "high": round(max(runs), 3) if runs else None,
    }


def value(ev: dict) -> str:
    err = "" if ev["err"] is None else f" ± {ev['err']:.3f}"
    return f"{ev['ppm']:+.3f}{err} ppm"


def line(name: str, ev: dict | None) -> str:
    """One line for `sdrbox clock`."""
    if ev is None:
        return f"{name}: not measured yet"
    text = f"{name}: {value(ev)} against {ev['reference']} at {ev['time_text']}"
    text += f" -> {VERDICTS[ev['verdict']]}. {ev['text']}"
    if ev["runs"] > 1:
        text += f" Last {ev['runs']} results: {ev['low']:+.3f} to {ev['high']:+.3f} ppm."
    return text

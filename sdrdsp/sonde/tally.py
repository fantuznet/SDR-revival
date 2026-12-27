"""How many of a sonde's frames came through, for a watch that hears a few seconds at a time.

A sonde sends on a fixed clock: an RS41, an M10 and an M20 one frame each second,
a DFM one after the other. So the frames that were sent while the radio listened
are known, also in a block where none was understood. Only frames that fit whole
into a block count: one that is cut at its edge is no fault of the reception.

Both numbers only grow, from the first good frame of a sonde on. A reader that
sees every tenth line still learns from the difference what was missed between.
"""

from __future__ import annotations

import math

from . import dfm

PERIOD_S = {"rs41": 1.0, "meteomodem": 1.0, "dfm": dfm.PERIOD_S}
EDGE_S = 0.02  # so close to the end of a block, a frame may or may not be whole
FORGET_S = 3 * 3600.0  # of listening without it: another flight, or none
MAX_SONDES = 32


def _good(frame) -> bool:
    """Whole, or repaired: an RS41 frame damaged beyond repair may still tell its number."""
    return getattr(frame, "repaired", 0) is not None


def _fit(seconds: float, period: float, airtime: float, at: float) -> int:
    """Frames that fit whole into a block, when one of them began at `at`."""
    room = seconds - EDGE_S - airtime - at % period
    return 0 if room < 0 else math.floor(room / period) + 1


def count(memory: dict, heard: dict, seconds: float, examined_all: bool = True) -> dict:
    """Count one block of `seconds`. `heard` has (make, [(seconds from its start,
    frame), ..]) per serial number. Returns {serial: (received, sent)} of those.

    examined_all=False: more signals than the watch looks at, so a sonde that is
    missing may only have been left out, and the block says nothing about it."""
    known: dict = memory.setdefault("tally", {})
    out = {}
    for serial, (make, frames) in heard.items():
        good = [(at, f) for at, f in frames if _good(f)]
        entry = known.pop(serial, None)
        if entry is None:
            if not good:
                continue
            entry = {"make": make, "airtime": 0.0, "got": 0, "sent": 0.0, "silent": 0.0}
        known[serial] = entry  # the newest goes to the end
        entry["airtime"] = max([entry["airtime"], *(f.airtime for _, f in good)])
        fit = _fit(seconds, PERIOD_S[make], entry["airtime"], frames[0][0])
        entry["got"] += len(good)
        entry["sent"] += max(fit, len(good))
        entry["silent"] = 0.0
        out[serial] = (entry["got"], max(entry["got"], round(entry["sent"])))
    for serial in [s for s in known if s not in heard]:
        entry = known[serial]
        entry["silent"] += seconds
        if entry["silent"] > FORGET_S:
            del known[serial]
        elif examined_all:
            # When its frames begin is not known: what fits on average.
            fit = (seconds - EDGE_S - entry["airtime"]) / PERIOD_S[entry["make"]]
            entry["sent"] += max(0.0, fit)
    while len(known) > MAX_SONDES:
        del known[next(iter(known))]
    return out

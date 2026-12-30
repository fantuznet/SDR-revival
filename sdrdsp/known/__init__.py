"""Senders that never move, or whose place in the sky is known, told apart by what they send.

An antenna is best judged by senders that are always on and whose place is known. This
package reads who they are, one kind for each part of the spectrum:

    time       DCF77, MSF, ALS162, WWVB, JJY    by the shape of their seconds
    ncdxf      the 18 short-wave beacons        by the clock and their Morse call
    beacon     amateur beacons, 10 m to 23 cm   by their Morse call and locator
    nav        VOR and ILS of airports          by their tones, and their Morse name
    repeater   amateur FM repeaters             by their CTCSS tone
    dab        DAB+ transmitters                by the code of each in the null symbol (TII)
    orbcomm, iridium, inmarsat                  their carriers and bursts, with the time

`look_at(hz)` says which kind a frequency belongs to and how long and how wide to listen;
`survey(path)` reads one recording. Every answer has the same form:

    {"kind", "frequency_hz", "senders": [{"frequency_hz", "level_db", ...}]}

Receive only. Nothing here is asked on the Internet, and nothing encrypted is opened.
"""

from __future__ import annotations

from importlib import import_module
from typing import NamedTuple


class Look(NamedTuple):
    kind: str
    low: float  # Hz: the centre of a look lies between these
    high: float
    rate: float  # samples a second
    seconds: float
    align: float = 0.0  # start on multiples of so many seconds
    centred: bool = False  # tune right on the frequency
    module: str = ""


# The narrower ones first: a beacon segment lies inside a band with repeaters.
LOOKS = (
    Look("time", 39e3, 163e3, 8000, 60, module="longwave"),
    Look("ncdxf", 14.0985e6, 14.1015e6, 8000, 180, 180, module="ncdxf"),
    Look("ncdxf", 18.1085e6, 18.1115e6, 8000, 180, 180, module="ncdxf"),
    Look("ncdxf", 21.1485e6, 21.1515e6, 8000, 180, 180, module="ncdxf"),
    Look("ncdxf", 24.9285e6, 24.9315e6, 8000, 180, 180, module="ncdxf"),
    Look("ncdxf", 28.1985e6, 28.2015e6, 8000, 180, 180, module="ncdxf"),
    Look("beacon", 28.2015e6, 28.33e6, 250e3, 60, module="beacons"),
    Look("beacon", 50.0e6, 50.52e6, 250e3, 60, module="beacons"),
    Look("beacon", 70.0e6, 70.1e6, 250e3, 60, module="beacons"),
    Look("nav", 108e6, 118e6, 2.4e6, 10, centred=True, module="navaids"),
    Look("orbcomm", 137e6, 138e6, 800e3, 20, module="sky"),
    Look("beacon", 144.25e6, 144.5e6, 250e3, 60, module="beacons"),
    Look("repeater", 144.5e6, 148e6, 2.4e6, 2.5, centred=True, module="fmrepeaters"),
    Look("dab", 174e6, 240e6, 2.048e6, 2, centred=True, module="tii"),
    Look("beacon", 432.25e6, 432.55e6, 250e3, 60, module="beacons"),
    Look("repeater", 430e6, 450e6, 2.4e6, 2.5, centred=True, module="fmrepeaters"),
    Look("beacon", 1296e6, 1297.1e6, 250e3, 60, module="beacons"),
    Look("inmarsat", 1525e6, 1559e6, 48e3, 6, module="sky"),
    Look("iridium", 1616e6, 1626.5e6, 250e3, 20, module="sky"),
)
KINDS = tuple(dict.fromkeys(k.kind for k in LOOKS))
WHERE = (
    "DCF77 and its like 40-162 kHz, NCDXF beacons 14.1, 18.11, 21.15, 24.93 and 28.2 MHz, "
    "amateur beacons 28.2-28.3, 50, 70, 144.4, 432.4 and 1296.8 MHz, VOR and ILS 108-118 MHz, "
    "Orbcomm 137.5 MHz, FM repeaters 144.5-148 and 430-450 MHz, DAB+ 174-240 MHz, "
    "Inmarsat 1537.1, 1537.7 and 1541.45 MHz, Iridium 1626.27 MHz"
)


def look_at(hz: float) -> Look:
    """How to listen on a frequency; ValueError where no such sender is known."""
    for look in LOOKS:
        if look.low <= hz <= look.high:
            return look
    raise ValueError(f"no known senders to look for at {hz / 1e6:g} MHz. There are: {WHERE}")


def survey(path, t0: float | None = None, memory: dict | None = None) -> dict:
    """Read one recording. t0: when it began (Unix time), for what goes by the clock.
    memory: kept from one block to the next by who listens on."""
    from .. import sigmf_io

    centre = float(sigmf_io.read_meta(path)["frequency"])
    look = look_at(centre)
    found = import_module(f".{look.module}", __package__).read(path, centre, t0, memory)
    return {"kind": look.kind, "frequency_hz": round(centre), **found}

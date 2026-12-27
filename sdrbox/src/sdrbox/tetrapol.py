"""What the box heard of TETRAPOL networks (Polycom, INPT), for the networks panel.

`sdrdsp netwatch` reads TETRAPOL slices (sdrdsp/tetrapol) and its lines land in the message
store. `new_reader` folds them into one row per carrier, as tetra.py does for TETRA. The panel
of networks across radios shows them (networks.py); there is no panel of one radio alone.

A TETRAPOL cell names channels by number: the cells next door, the channels it sends radios
to, and those it keeps for data and signalling. Which frequency a number is does not stand in
the published interface, but in one network the numbers go up with the frequency in even steps.
`numbering` finds the first channel and the step from numbers that were announced and carriers
that were heard: a channel that is handed out comes with a scrambling code for the call, and the
carrier there then has the same.

Receive only: no speech, no messages, no numbers of radios or groups, no decryption.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from . import monitors
from .tetra import _shares

NAME = "tetrapol"
RASTER_HZ = 2_500  # carriers lie on multiples of it, whether 10 or 12.5 kHz apart
STEPS_HZ = (10_000, 12_500)
NUMBERS = 4096  # twelve bits
MIN_FITS = 3  # numbers that have to agree before a rule counts
MAX_CARRIERS = 400
FACTS = (
    "kind",
    "network",
    "site",
    "scrambling_code",
    "location_area",
    "connected",
    "simulcast",
    "level_db",
    "traffic_share",
    "read_share",
)


def _sightings(result: dict, when: float, station: str) -> Iterator[dict]:
    """The base station carriers of one block, in the shape of a row. How a line lists them:
    sdrdsp/tetrapol/monitor.py. What does not apply to a carrier is left out there. One that
    only repeats a frame nobody can read has no kind and no code."""
    for c in result["carriers"]:
        if c.get("direction") == "up":
            continue  # a radio that answers: weak, short, and not what a map of a network needs
        granted, marked = {}, {}
        for number, code, times, closed, clear in c.get("granted", ()):
            granted[number, code] = times
            sorts = {"encrypted": closed, "clear": clear}
            marked |= {(number, code, sort): n for sort, n in sorts.items() if n}
        yield {
            "frequency_hz": round(c["frequency_hz"] / RASTER_HZ) * RASTER_HZ,
            "first": when,
            "last": when,
            "heard": 1,
            "station": station,
            **{k: c.get(k) for k in FACTS},
            "neighbours": dict.fromkeys(c.get("neighbours", ()), 1),
            "granted": granted,
            "marked": marked,
            "own": {tuple(o): 1 for o in c.get("own", ())},
            "codes": {} if c.get("repeats") else {c["scrambling_code"]: 1},
            "shares": _shares(c),
            "radios": {station: {"last": when, "level_db": c["level_db"], "heard": 1}},
        }


def _add(rows: dict[int, dict], row: dict) -> bool:
    """Merge a row into its carrier, the newest facts kept. False when the table is full."""
    hz = row["frequency_hz"]
    # Two radios may measure a carrier one step apart.
    key = next((k for k in (hz, hz - RASTER_HZ, hz + RASTER_HZ) if k in rows), hz)
    if (had := rows.get(key)) is None:
        if len(rows) >= MAX_CARRIERS:
            return False
        rows[key] = row
        return True
    old, new = (had, row) if had["last"] <= row["last"] else (row, had)
    total, looks = (a + b for a, b in zip(old["shares"], new["shares"], strict=True))
    rows[key] = {
        **{k: old[k] if v is None else v for k, v in new.items()},
        "frequency_hz": key,
        "heard": old["heard"] + new["heard"],
        "first": min(old["first"], new["first"]),
        **{
            k: monitors.merge_counts(old[k], new[k], 1000)
            for k in ("neighbours", "granted", "marked", "own", "codes")
        },
        "traffic_share": round(total / looks, 3) if looks else None,
        "shares": (total, looks),
        "radios": monitors.merge_radios(old["radios"], new["radios"]),
    }
    return True


def new_reader() -> monitors.Heard:
    return monitors.Heard(NAME, _sightings, _add)


def reader(manager: Any, box: str | None = None) -> monitors.Heard:
    return monitors.shared(manager, NAME, new_reader, box)


def encryption(marked: Mapping[tuple, int]) -> str | None:
    """What a cell said about the calls it set up. `marked`: (..., encrypted or clear) -> times"""
    sorts = {key[-1] for key, times in marked.items() if times}
    if not sorts:
        return None
    if len(sorts) > 1:
        return "mixed: some calls are marked as encrypted"
    if sorts == {"encrypted"}:
        return "encrypted: every call set up while listening is marked so"
    return "clear: no call set up while listening is marked as encrypted"


# -- channel numbers -------------------------------------------------------------------------


@dataclass(frozen=True)
class Numbering:
    """Channel n is on first_hz + n * step_hz."""

    first_hz: int
    step_hz: int
    fits: int  # announced numbers with a carrier on their frequency

    def hz(self, number: int) -> int:
        return self.first_hz + number * self.step_hz

    def number(self, hz: float) -> int:
        return round((hz - self.first_hz) / self.step_hz)


def numbering(
    handed_out: Iterable[tuple[int, int]],
    neighbours: Iterable[int],
    controls: Iterable[float],
    traffic: Iterable[tuple[float, int]],
) -> Numbering | None:
    """The rule that most of the numbers of a network fit, if it fits clearly better than others.

    `handed_out`: (number, scrambling code), to be found among `traffic`: (Hz, scrambling code),
    where a carrier may stand with several codes. `neighbours` are control channels, to be found
    among `controls`.
    """
    by_code: dict[int, set[float]] = defaultdict(set)
    for hz, code in traffic:
        by_code[code].add(hz)
    pairs = {(n, hz) for n, code in handed_out for hz in by_code[code]}
    pairs |= {(n, hz) for n in neighbours for hz in controls}
    fits: dict[tuple[int, int], set[int]] = defaultdict(set)
    for step in STEPS_HZ:
        for number, hz in pairs:
            # Half a step is more than radios are wrong, and carriers lie on half steps too.
            half = step // 2
            fits[round((hz - number * step) / half) * half, step].add(number)
    ranked = sorted(fits.items(), key=lambda kv: -len(kv[1]))
    if not ranked:
        return None
    (first, step), best = ranked[0]
    second = len(ranked[1][1]) if len(ranked) > 1 else 0
    if len(best) < MIN_FITS or len(best) < 2 * second:
        return None
    return Numbering(first, step, len(best))

"""Find every RS41 balloon in a wideband recording and describe its flight.

sdrdsp.iqscan finds the narrow signals of the band slice and cuts them out, and
each one goes to the frame decoder. A long recording is read in pieces, so
memory follows the number of signals and not the length.
"""

from __future__ import annotations

import math
from pathlib import Path

from .. import iqscan
from . import receiver, rs41

DEFAULT_SIGNALS, MAX_SIGNALS = 16, 32
MIN_SECONDS, MAX_SECONDS = 2.0, 1200.0
MAX_SAMPLES = 80_000_000
PIECE_S = 10.0
OVERLAP_S = 1.0  # an extended frame with its preamble takes 0.93 s
NOTHING = (
    "No weather balloon found. Most stations launch twice a day, about an hour before 00 and "
    "12 UTC, and a balloon is in the air for two to three hours. Try then, between 400 and 406 MHz."
)


def _pieces(count: int, rate: float) -> list[tuple[int, int]]:
    """(start, samples) of each piece. A frame on an edge is whole in the next one."""
    size, more = round(PIECE_S * rate), round(OVERLAP_S * rate)
    return [(at, min(size + more, count - at)) for at in range(0, max(1, count - more), size)]


def _survey(f, count, bps, datatype, rate, centre, limit, memory) -> dict:
    if count < MIN_SECONDS * rate:
        raise ValueError(f"Need at least {MIN_SECONDS:g} s: a balloon sends one frame each second")
    start = f.tell()
    power, bin_hz, constant = iqscan.spectrum(f, start, count, bps, datatype, rate)
    found = iqscan.signals(power, bin_hz)
    offsets = [offset for offset, _ in found[:limit]]
    heard: list[dict[tuple, tuple]] = [{} for _ in offsets]
    for at, size in _pieces(count, rate) if offsets else ():
        iq, out_rate, exact = iqscan.extract(
            f, start + at * bps, size, datatype, rate, offsets, constant
        )
        for frames, x, offset in zip(heard, iq, exact, strict=True):
            for burst in receiver.frames(x, out_rate):
                if frame := rs41.read(burst.raw):
                    frames.setdefault((frame.serial, frame.number), (frame, offset + burst.centre))
    sondes: dict[str, dict] = {}
    for frames, (_, level) in zip(heard, found, strict=False):
        for serial in dict.fromkeys(serial for serial, _ in frames):
            mine = [v for (s, _), v in frames.items() if s == serial]
            if serial in sondes:
                continue  # its weaker image beside a strong signal
            hz = sorted(offset for _, offset in mine)[len(mine) // 2]
            sondes[serial] = {
                "frequency_hz": round(centre + hz),
                "level_db": round(level, 1),
                **rs41.flight([frame for frame, _ in mine], memory),
            }
    return {
        "centre_hz": centre,
        "rate": rate,
        "seconds": round(count / rate, 3),
        "signals": min(len(found), iqscan.MAX_SIGNALS),
        "examined": len(offsets),
        "capped": len(found) > limit,
        "sondes": sorted(sondes.values(), key=lambda s: s["frequency_hz"]),
        "note": "" if sondes else NOTHING,
    }


def survey(
    path: str | Path, max_signals: int = DEFAULT_SIGNALS, memory: dict | None = None
) -> dict:
    """Scan a bounded prefix of one regular SigMF I/Q recording."""
    if not 1 <= max_signals <= MAX_SIGNALS:
        raise ValueError(f"Choose 1 to {MAX_SIGNALS} signals")
    try:
        with iqscan.open_pair(path) as (mf, data, size):
            datatype, rate, centre = iqscan.read_metadata(mf)
            total = iqscan.sample_count(size, datatype)
            count = min(total, math.floor(MAX_SECONDS * rate), MAX_SAMPLES)
            bps = size // max(1, total)
            return _survey(data, count, bps, datatype, rate, centre, max_signals, memory)
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None

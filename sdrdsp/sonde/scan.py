"""Find every weather balloon in a wideband recording and describe its flight.

sdrdsp.iqscan finds the narrow signals of the band slice and cuts them out, and
each one goes to the decoder of every make until one understands it. A long
recording is read in pieces, so memory follows the number of signals and not
the length.
"""

from __future__ import annotations

import math
from pathlib import Path

from .. import iqscan
from . import dfm, meteomodem, receiver, rs41, tally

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


def _listen_rs41(signal: receiver.Signal) -> list[tuple[float, float, rs41.Frame]]:
    bursts = receiver.frames_in(signal.frequency(receiver.RS41.half_hz), signal.rate)
    return [(b.at, b.centre, frame) for b in bursts if (frame := rs41.read(b.raw))]


LISTEN = {"rs41": _listen_rs41, "dfm": dfm.listen, "meteomodem": meteomodem.listen}
WIDE_HALF_HZ = 12_500  # an M10 or M20 takes 20 kHz
SAME_HZ = 3_000
MAX_DFM = 32  # whose settings a long watch keeps


class _Heard:
    """The frames of one signal, in the order they came."""

    def __init__(self) -> None:
        self.make: str | None = None
        self.frames: list[tuple[float, float, object]] = []

    def add(self, signal: receiver.Signal, began: float) -> None:
        for make in [self.make] if self.make else LISTEN:
            if got := LISTEN[make](signal):
                self.make = make
                # What the last piece ended with is heard again in this one.
                last = self.frames[-1][0] + 0.01 if self.frames else -1.0
                self.frames += [(began + at, hz, f) for at, hz, f in got if began + at > last]
                return


def _dfm_state(memory: dict | None, hz: float) -> dict:
    """What a watch knows of the DFM on this frequency. Its frames name no serial number."""
    if memory is None:
        return {}
    known: list = memory.setdefault("dfm", [])
    near = [k for k in known if abs(k[0] - hz) < SAME_HZ]
    entry = [hz, near[0][1] if near else {}]
    known[:] = [*[k for k in known if k not in near][1 - MAX_DFM :], entry]
    return entry[1]


def _flights(heard: _Heard, centre: float, memory: dict | None) -> list[tuple[float, dict, list]]:
    """(centre Hz, flight, its frames) of each sonde in one signal."""

    def middle(frames) -> float:
        return sorted(hz for _, hz, _ in frames)[len(frames) // 2]

    if not heard.frames:
        return []
    if heard.make == "dfm":
        hz = middle(heard.frames)
        state = _dfm_state(memory, centre + hz)
        frames = [(at, f) for at, _, f in heard.frames]
        return [(hz, dfm.flight(frames, state), frames)]
    out = []
    for serial in dict.fromkeys(f.serial for *_, f in heard.frames):
        mine = [v for v in heard.frames if v[2].serial == serial]
        frames = [f for *_, f in mine]
        if heard.make == "rs41":
            known = None if memory is None else memory.setdefault("rs41", {})
            flight = rs41.flight(frames, known)
        else:
            flight = meteomodem.flight(frames)
        out.append((middle(mine), flight, [(at, f) for at, _, f in mine]))
    return out


def _signals(power, bin_hz: float) -> list[tuple[float, float]]:
    """Signals as wide as an RS41 and as wide as an M10, strongest first."""
    found = iqscan.signals(power, bin_hz)
    wide = iqscan.signals(power, bin_hz, WIDE_HALF_HZ)
    found += [w for w in wide if all(abs(w[0] - f[0]) > SAME_HZ for f in found)]
    return sorted(found, key=lambda f: -f[1])


def _survey(f, count, bps, datatype, rate, centre, limit, memory) -> dict:
    if count < MIN_SECONDS * rate:
        raise ValueError(f"Need at least {MIN_SECONDS:g} s: a balloon sends one frame each second")
    start = f.tell()
    power, bin_hz, constant = iqscan.spectrum(f, start, count, bps, datatype, rate)
    found = _signals(power, bin_hz)
    offsets = [offset for offset, _ in found[:limit]]
    heard = [_Heard() for _ in offsets]
    for at, size in _pieces(count, rate) if offsets else ():
        iq, out_rate, exact = iqscan.extract(
            f, start + at * bps, size, datatype, rate, offsets, constant
        )
        for one, x in zip(heard, iq, strict=True):
            one.add(receiver.Signal(x, out_rate), at / rate)
    sondes: dict[object, dict] = {}
    came: dict[str, tuple[str, list]] = {}  # the frames of every sonde with a number
    for one, offset, (_, level) in zip(heard, exact if offsets else (), found, strict=False):
        for hz, flight, frames in _flights(one, centre + offset, memory):
            # A weaker image beside a strong signal has the same number.
            key = flight["serial"] or round((offset + hz) / (4 * SAME_HZ))
            if flight["serial"]:
                came.setdefault(flight["serial"], (one.make, frames))
            sondes.setdefault(
                key,
                {
                    "frequency_hz": round(centre + offset + hz),
                    "level_db": round(level, 1),
                    **flight,
                },
            )
    if memory is not None:
        counted = tally.count(memory, came, count / rate, len(found) <= limit)
        for serial, (received, sent) in counted.items():
            sondes[serial] |= {"frames_heard": received, "frames_possible": sent}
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

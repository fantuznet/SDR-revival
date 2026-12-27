"""Find TETRAPOL carriers in a wideband recording and describe each one.

The carriers of one network lie on a raster of 12.5 kHz, those of another on one of 10 kHz, and
a radio's clock moves both. So the search looks for humps as wide as a TETRAPOL carrier
instead of going through a raster, and the receiver finds the exact frequency.

Budgets: MAX_CARRIERS places are looked at per scan (strongest first), each over at most
DECODE_SECONDS of the recording. A watch scans one block after the other, and in a busy slice the
same weak carriers would be left out every time. There the last TURNS places go round: each
block looks at others of the weaker carriers, for the same work.
"""

from __future__ import annotations

import math

import numpy as np

from .. import fastfft
from . import phy, receiver

MAX_CARRIERS = 24
TURNS = 8  # places of these that go round among the weaker carriers
DECODE_SECONDS = 4.0  # a cell names itself every 2 s
MIN_SECONDS = 0.5
THRESHOLD_DB = 5.0
BIN_HZ = 500.0
WIDTH_HZ = 6_000.0  # most of the power of a carrier
APART_HZ = 8_500.0  # the raster is 10 or 12.5 kHz
EDGE_HZ = 8_000.0

# Where to look. TETRAPOL is made for 70 to 520 MHz; the version read here is the one for UHF.
BANDS = [
    ("380-400 MHz", 380e6, 400e6, "public safety: Polycom in Switzerland, INPT in France; "
     "base stations on 390-400 MHz, radios 10 MHz below"),
]  # fmt: skip


def candidates(x: np.ndarray, rate: float) -> list[tuple[float, float]]:
    """[(offset Hz, dB over the noise)] of humps as wide as a carrier, strongest first."""
    nfft = fastfft.good_size(max(32, round(rate / BIN_HZ)))
    frames = len(x) // nfft
    if frames < 4:
        return []
    every = max(1, frames // 1000)
    seg = x[: frames * nfft].reshape(frames, nfft)[::every] * np.hanning(nfft).astype(np.float32)
    p = np.fft.fftshift(fastfft.power(seg).mean(axis=0))
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    width = max(1, round(WIDTH_HZ * nfft / rate)) | 1
    box = np.convolve(p, np.ones(width) / width, mode="same")
    db = 10 * np.log10(np.maximum(box, 1e-30) / max(float(np.median(box)), 1e-30))
    db[np.abs(f) > rate / 2 - EDGE_HZ] = -np.inf
    near = max(1, round(APART_HZ * nfft / rate))
    found = []
    while (i := int(np.argmax(db))) is not None and db[i] >= THRESHOLD_DB:
        top = box[max(0, i - near) : i + near + 1].max() <= box[i]
        if top:  # not the flank of a stronger one
            found.append((float(f[i]), float(db[i])))
        db[max(0, i - near) : i + near + 1] = -np.inf
    return found


def chosen(
    found: list[tuple[float, float]], many: int, turn: int | None = None
) -> list[tuple[float, float, float]]:
    """[(offset, dB, how many blocks one look stands for)] of the places to look at.

    `found` begins with the strongest. `turn` counts the blocks of a watch."""
    if turn is None or len(found) <= many or many <= TURNS:
        return [(*f, 1.0) for f in found[:many]]
    sure, rest = found[: many - TURNS], sorted(found[many - TURNS :])
    at = turn * TURNS  # by frequency: levels change from block to block, and so would the turns
    going = [rest[(at + i) % len(rest)] for i in range(TURNS)]
    return [*((*f, 1.0) for f in sure), *((*f, len(rest) / TURNS) for f in going)]


def _networks(carriers: list[dict]) -> list[dict]:
    found: dict[tuple, dict] = {}
    for c in carriers:
        if not (net := c.get("network")):
            continue
        # The version may differ from one cell of a network to the next.
        key = net["country_code"], net["network"]
        n = found.setdefault(
            key, {"country_code": key[0], "network": key[1], "cells": set(), "carriers": []}
        )
        cell = c["cell"]
        n["cells"].add((cell["base_network"], cell["switch"], cell["station"]))
        n["carriers"].append(round(c["frequency_hz"]))
    return [{**n, "cells": len(n["cells"])} for n in found.values()]


def scan_iq(
    x: np.ndarray,
    rate: float,
    centre_hz: float,
    max_carriers: int = MAX_CARRIERS,
    turn: int | None = None,
) -> dict:
    x = np.asarray(x)
    if len(x) < MIN_SECONDS * rate:
        raise ValueError(f"record at least {MIN_SECONDS:g} s")
    if rate < 2 * phy.KEEP_HZ:
        raise ValueError(f"TETRAPOL needs at least {2 * phy.KEEP_HZ / 1000:g} kS/s")
    x = x[: int(DECODE_SECONDS * rate)]
    x = x - np.complex64(x.mean(dtype=complex))  # the spike some radios have in the middle
    found = candidates(x, rate)
    # A length that transforms fast; at most a few samples are lost.
    size = _fast_length(len(x))
    spec = fastfft.fft(x[:size])
    carriers: list[dict] = []
    for offset, db, blocks in chosen(found, max_carriers, turn):
        c = receiver.decode_channel(spec, rate, centre_hz, offset)
        if any(abs(c["frequency_hz"] - had["frequency_hz"]) < 4_000 for had in carriers):
            continue
        c["level_db"] = round(db, 1)
        carriers.append(c if blocks == 1 else {**c, "blocks": blocks})
    return {
        "centre_hz": centre_hz,
        "rate": rate,
        "seconds": round(size / rate, 3),
        "candidates": len(found),
        "capped": len(found) > max_carriers,
        "carriers": carriers,
        "networks": _networks(carriers),
        "tetrapol_carriers": sum(c["tetrapol"] for c in carriers),
    }


def _fast_length(n: int) -> int:
    """The longest length up to n that has only small factors, or n if none is close."""
    for size in range(n, max(1, n - 5000), -1):
        rest = size
        for f in (2, 3, 5, 7):
            while rest % f == 0:
                rest //= f
        if rest == 1:
            return size
    return n


def scan_recording(meta_path, max_carriers: int = MAX_CARRIERS, turn: int | None = None) -> dict:
    from .. import sigmf_io

    meta = sigmf_io.read_meta(meta_path)
    rate = float(meta["sample_rate"])
    x = sigmf_io.read_samples(meta_path, 0, math.ceil(DECODE_SECONDS * rate))
    out = scan_iq(x, rate, float(meta["frequency"] or 0), max_carriers, turn)
    out["recording"] = str(meta_path)
    return out

"""DAB+ transmitters, told apart by the code each sends in the null symbol (TII).

All transmitters of a DAB+ network send the same thing on the same frequency. Only in
the null symbol of every second frame does each add 32 carriers of its own, chosen by its
main identifier (which 4 of 8 blocks) and its sub identifier (the comb, where in a block).
The registers of some countries have both numbers for every transmitter.

Transmission mode I, ETSI EN 300 401 clause 14.8, as ODR-DabMod sends it and welle.io
reads it. A pair of neighbouring carriers has the same phase, so one times the conjugate
of the other adds up over blocks and frames, and noise does not. The phase left in
that product is the delay: how much later this transmitter arrives than the frame.
"""

from __future__ import annotations

import itertools
import math

import numpy as np

from .. import dabcal
from ._tools import bring_to, db, whole

COMBS, BLOCKS = 24, 8
FIRST = (-768, -384, 1, 385)  # the four quarters of the ensemble, each with the same code
# Main identifier 0 to 69: every way to choose 4 of 8 blocks, as a binary number rising.
PATTERNS = [p for p in itertools.product((0, 1), repeat=BLOCKS) if sum(p) == 4]
MAIN = {p: i for i, p in enumerate(PATTERNS)}
SURE = 6.0  # a block's sum over the scatter of the empty ones
KEEP = 0.25  # of the comb's strongest block: weaker ones are another transmitter's
MARGIN = 304  # samples of the null symbol before the part that is looked at


def _carriers(comb: int) -> np.ndarray:
    """(quarter, block): the first carrier of each pair."""
    return np.array(FIRST)[:, None] + 2 * comb + 48 * np.arange(BLOCKS)[None, :]


def _nulls(x: np.ndarray, offset: float) -> np.ndarray:
    """The spectrum of every null symbol, with the radio's error taken out."""
    out = []
    turn = np.exp(-2j * np.pi * offset * np.arange(dabcal.TU) / dabcal.RATE)
    for n0 in dabcal.null_starts(x):
        part = x[n0 + MARGIN : n0 + MARGIN + dabcal.TU]
        if part.size == dabcal.TU:
            out.append(np.fft.fft(part * turn))
    return np.array(out)


def codes(x: np.ndarray, offset: float) -> list[dict]:
    """[{main, sub, level_db, delay_us}] of the transmitters in samples at 2.048 MS/s."""
    spec = _nulls(x, offset)
    if len(spec) < 4:
        return []
    k = np.stack([_carriers(c) for c in range(COMBS)])  # (comb, quarter, block)
    pairs = spec[:, k % dabcal.TU] * np.conj(spec[:, (k + 1) % dabcal.TU])
    # The code is in every second null symbol only.
    halves = [pairs[i::2].mean(axis=(0, 2)) for i in (0, 1)]
    counts = [len(pairs[i::2]) for i in (0, 1)]
    power = (np.abs(spec[:, k % dabcal.TU]) ** 2 + np.abs(spec[:, (k + 1) % dabcal.TU]) ** 2) / 2
    best = max((0, 1), key=lambda i: float(np.sort(np.abs(halves[i]).ravel())[-4:].sum()))
    sums = halves[best]  # (comb, block)
    noise = float(np.median(power[best::2]))  # most of the 192 pairs hold nothing
    noise /= math.log(2)  # the median of a power against its mean
    scatter = noise / math.sqrt(4 * counts[best])
    out = []
    for comb in range(1, COMBS):  # 0 is not given to a transmitter
        size = np.abs(sums[comb])
        order = np.argsort(-size)
        four = order[:4]
        if size[four[3]] < max(SURE * scatter, KEEP * size[four[0]]):
            continue  # fewer than four blocks: not a code
        if size[order[4]] > max(SURE * scatter, KEEP * size[four[3]]):
            continue  # two transmitters with one comb: which blocks are whose, nobody can say
        total = sums[comb][four].sum()
        late = math.atan2(total.imag, total.real) / (2 * math.pi) * dabcal.TU
        out.append(
            {
                "main": MAIN[tuple(int(b in four) for b in range(BLOCKS))],
                "sub": comb,
                "level_db": round(db(float(size[four].mean()) / noise), 1),
                "delay_us": round((late + MARGIN - (dabcal.TNULL - dabcal.TU)) / 2.048, 1),
            }
        )
    first = min((s["delay_us"] for s in out), default=0.0)
    for s in out:  # against the one that arrives first
        s["delay_us"] = round(s["delay_us"] - first, 1)
    return sorted(out, key=lambda s: -s["level_db"])


def read(path, centre: float, t0=None, memory=None) -> dict:
    x, rate = whole(path, spike=True)
    x = bring_to(x, rate, dabcal.RATE)
    block, hz = min(dabcal.CHANNELS.items(), key=lambda c: abs(c[1] * 1e6 - centre))
    if abs(hz * 1e6 - centre) > 100e3:
        raise ValueError(f"tune to the middle of a DAB+ block, such as {block} {hz:g} MHz")
    got = dabcal.measure(x, hz * 1e6)
    out: dict = {"block": block, "ensemble": got.quality >= dabcal.SCAN_LEVEL, "senders": []}
    if got.offset_hz is None:
        return out
    out["senders"] = [{"frequency_hz": round(hz * 1e6), **s} for s in codes(x, got.offset_hz)]
    return out


def add(x: np.ndarray, sent: list[tuple[int, int, float, float]], offset: float = 0.0,
        seed: int = 1) -> np.ndarray:  # fmt: skip
    """Made-up: put the codes of transmitters into the null symbols of dabcal.synthesize.
    sent: (main, sub, level against one carrier of the ensemble in dB, delay in us)."""
    x = np.array(x)
    rng = np.random.default_rng(seed)
    carrier = 0.2 / math.sqrt(2 * dabcal.CARRIERS)  # of that signal, one carrier's amplitude
    n = np.arange(dabcal.TNULL)
    for i, n0 in enumerate(dabcal.null_starts(x)):
        if i % 2:
            continue
        for main, sub, level, late in sent:
            lines = _carriers(sub)[:, np.flatnonzero(PATTERNS[main])].ravel()
            for k in lines:
                turn = rng.uniform(0, 2 * np.pi)
                for c in (k, k + 1):
                    phase = 2 * np.pi * c * (n - 608 - late * 2.048) / dabcal.TU + turn
                    phase += 2 * np.pi * offset * n / dabcal.RATE
                    tone = 10 ** (level / 20) * math.sqrt(2) * carrier * np.exp(1j * phase)
                    x[n0 : n0 + n.size] += tone.astype(np.complex64)
    return x

"""Made-up example signals: the demo scene of `gadget hunt --simulate` and the tests.

The codes, IDs and readings are invented. They follow the timing of common
chip families so the analyzer has something realistic to chew on.
"""

from __future__ import annotations

import numpy as np

from .captures import pulses_to_iq


def ev1527(code: int, te: int = 350, repeats: int = 6) -> list[int]:
    """24-bit learning-code remote: sync (1 TE mark, 31 TE gap) then 24 PWM bits,
    0 = 1 TE mark + 3 TE space, 1 = 3 TE mark + 1 TE space."""
    out: list[int] = []
    for _ in range(repeats):
        out += [te, -31 * te]
        for i in range(23, -1, -1):
            out += [3 * te, -te] if (code >> i) & 1 else [te, -3 * te]
    out += [te, -31 * te]
    return out


def pulse_distance(
    bits: str,
    mark: int = 500,
    zero: int = 1000,
    one: int = 2000,
    sync: int = 4000,
    repeats: int = 4,
) -> list[int]:
    """Weather-sensor style: fixed mark, space length carries the bit."""
    out: list[int] = []
    for _ in range(repeats):
        for b in bits:
            out += [mark, -(one if b == "1" else zero)]
        out += [mark, -sync * 2]
    return out


def manchester(bits: str, te: int = 52, preamble: int = 8) -> list[int]:
    """1 = mark then space, 0 = space then mark, each half one TE (merged later)."""
    half = []
    for b in "1" * preamble + bits:
        half += [1, 0] if b == "1" else [0, 1]
    out: list[int] = []
    for h in half:
        d = te if h else -te
        if out and (out[-1] > 0) == (d > 0):
            out[-1] += d
        else:
            out.append(d)
    if out and out[0] < 0:
        out.pop(0)
    return out


def scene(rate: float = 2e6, seconds: float = 1.5, seed: int = 7):
    """A busy 433 MHz band: (iq, truth). Truth lists each burst with its
    offset (Hz), start (s) and the expected analyzer summary pieces."""
    rng = np.random.default_rng(seed)
    n = int(rate * seconds)
    iq = (0.003 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))).astype(np.complex64)
    t = np.arange(n) / rate
    iq += (0.05 * np.exp(2j * np.pi * -600e3 * t)).astype(np.complex64)  # steady carrier
    bursts = [
        ("remote", 200e3, 0.10, ev1527(0x5A3C1, repeats=4), None),
        ("sensor", -300e3, 0.55, pulse_distance("101100101110001011001010000111001010"), None),
        (
            "tpms",
            450e3,
            1.05,
            manchester("1100101011110000101011001100101000111100101001011001"),
            20e3,
        ),
    ]
    truth = []
    for name, off, start, durs, dev in bursts:
        burst = pulses_to_iq(durs, rate, fsk_dev=dev, offset=off, lead_us=500)
        s = int(start * rate)
        e = min(n, s + burst.size)
        ph = np.exp(2j * np.pi * off * s / rate)  # keep the carrier phase continuous
        iq[s:e] += (0.3 * burst[: e - s] * ph).astype(np.complex64)
        truth.append({"name": name, "offset": off, "start": start, "fsk": dev is not None})
    return iq, truth

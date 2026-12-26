"""Self-test of the call recorder on a made-up channel. No radio, and no folder is touched.

Slot 1 carries clear calls whose speech bits are known, slot 2 encrypted ones. All
of the first must come out bit for bit, and nothing of the second.
"""

from __future__ import annotations

import numpy as np

from ..dmr import synth
from . import dmr, sound

SECONDS = 9.0
CALLS = 5  # made-up calls last 1.44 s and come every 1.86 s


def made_up_speech(seed: int = 7) -> tuple[bytes, ...]:
    """Bursts without a wrong bit. What is in them is noise."""
    r = np.random.default_rng(seed)
    out = []
    for _ in range(24):
        bits = r.integers(0, 2, 216).astype(np.uint8)
        for frame in bits.reshape(3, 72):  # a view: the first codeword is made a valid one
            frame[dmr._FIRST] = dmr.GOLAY_24.encode(int(r.integers(4096)))
        out.append(np.packbits(bits).tobytes())
    return tuple(out)


def demo(seed: int = 1) -> dict:
    speech = made_up_speech()
    channel = synth.Channel(438.5e6, 7, ("voice", "encrypted"), fid=0x10, speech=speech)
    x = synth.scene([channel], 438.5e6, dmr.RATE, SECONDS, 20.0, seed)
    reader = dmr.Channel()
    calls = [c for i in range(0, len(x), 9_000) for c in reader.push(x[i : i + 9_000])]
    calls += reader.end()
    whole = [c for c in calls if c.bursts == list(speech)]
    checks = {
        "clear calls found": len(calls) >= CALLS - 1,
        "every bit of them right": len(whole) >= CALLS - 1
        and all(c.error_rate == 0 and not c.missed for c in calls),
        "nothing of the encrypted slot": {c.slot for c in calls} == {"1"}
        and reader.stats()["encrypted"] >= CALLS - 1,
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "calls": len(calls),
        "encrypted_thrown_away": reader.stats()["encrypted"],
        "voice_decoder": sound.library() is not None,
        "note": "a made-up channel: nothing was received",
    }

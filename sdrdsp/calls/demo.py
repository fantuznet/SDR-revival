"""Self-test of the call recorder on made-up channels. No radio, and no folder is touched.

A DMR channel carries clear calls whose speech bits are known on slot 1 and encrypted
ones on slot 2. A TETRA carrier has a clear call, one that is encrypted on the air, one
that the radios encrypt from end to end, and one of which nobody says what it is. Both
systems also carry text messages, in clear and encrypted. All of the clear ones must come
out bit for bit, and nothing of the others.
"""

from __future__ import annotations

import numpy as np

from ..dmr import synth
from . import dmr, dmrdata, dmrdata_synth, sound, tchs, tetra, tetra_synth
from .texts import Text

SECONDS = 9.0
CALLS = 5  # made-up calls last 1.44 s and come every 1.86 s
TEXT = "Exercise at 14:30. Bring the spare battery."


def made_up_speech(seed: int = 7) -> tuple[bytes, ...]:
    """DMR bursts without a wrong bit. What is in them is noise."""
    r = np.random.default_rng(seed)
    out = []
    for _ in range(24):
        bits = r.integers(0, 2, 216).astype(np.uint8)
        for frame in bits.reshape(3, 72):  # a view: the first codeword is made a valid one
            frame[dmr._FIRST] = dmr.GOLAY_24.encode(int(r.integers(4096)))
        out.append(np.packbits(bits).tobytes())
    return tuple(out)


def tetra_talks(seed: int = 7) -> list[tetra_synth.Talk]:
    """Four calls on one carrier: clear, encrypted, from end to end, and unknown."""
    r = np.random.default_rng(seed)
    speech = r.integers(0, 2, (4, 40, tchs.SPEECH_BITS)).astype(np.uint8)
    return [
        tetra_synth.Talk(speech[0], slot=2, marker=20, frame=30),
        tetra_synth.Talk(speech[1], slot=3, marker=21, frame=30, encrypted=True),
        tetra_synth.Talk(speech[2], slot=4, marker=22, frame=30, radios=True),
        tetra_synth.Talk(speech[3], slot=3, marker=23, frame=90, set_up=False),
    ]


def dmr_texts() -> synth.Channel:
    """A channel with one text in each of two ways to send it, and one that is encrypted."""
    packet = dmrdata_synth.packet(4007, dmrdata_synth.motorola(TEXT))
    given = (
        (1, 0.6, dmrdata_synth.message(packet, dmrdata.THREE_QUARTERS, confirmed=True)),
        (2, 0.9, dmrdata_synth.short_data((TEXT + "!").encode(), 18)),
        (1, 1.8, dmrdata_synth.message(packet[:28] + bytes(60), encrypted=True)),
    )
    return synth.Channel(438.5e6, 7, ("idle", "idle"), given_at=given)


def _calls(reader, x: np.ndarray) -> list:
    calls = [c for i in range(0, len(x), 9_000) for c in reader.push(x[i : i + 9_000])]
    return [*calls, *reader.end()]


def demo(seed: int = 1) -> dict:
    speech = made_up_speech()
    channel = synth.Channel(438.5e6, 7, ("voice", "encrypted"), fid=0x10, speech=speech)
    d = dmr.Channel()
    calls = _calls(d, synth.scene([channel], 438.5e6, dmr.RATE, SECONDS, 20.0, seed))
    whole = [c for c in calls if c.bursts == list(speech)]

    p = dmr.Channel()
    written = _calls(p, synth.scene([dmr_texts()], 438.5e6, dmr.RATE, 3.0, 20.0, seed))

    talks = tetra_talks()
    notes = [tetra_synth.Note(TEXT, 40), tetra_synth.Note("closed", 50, encrypted=True)]
    carrier = tetra_synth.Carrier(talks=talks, notes=notes)
    t = tetra.Channel(carrier.cell.dl_hz)
    heard = _calls(t, tetra_synth.iq(carrier, SECONDS, snr_db=25.0, seed=seed))
    said = [c for c in heard if not isinstance(c, Text)]
    checks = {
        "clear DMR calls found": len(calls) >= CALLS - 1,
        "every bit of them right": len(whole) >= CALLS - 1
        and all(c.error_rate == 0 and not c.missed for c in calls),
        "nothing of the encrypted DMR slot": {c.slot for c in calls} == {"1"}
        and d.stats()["encrypted"] >= CALLS - 1,
        "clear TETRA call found, every bit right": [c.bursts for c in said]
        == [[tetra.record(s, True) for s in talks[0].speech]],
        "nothing of the other TETRA calls": t.stats()
        == {"encrypted": 2, "unconfirmed": 1, "closed_data": 0},
        "clear DMR texts read": [c.text for c in written] == [TEXT, TEXT + "!"],
        "nothing of the encrypted DMR text": p.stats()["closed_data"] == 1,
        "clear TETRA text read": [c.text for c in heard if isinstance(c, Text)] == [TEXT],
    }
    return {
        "ok": all(checks.values()),
        "checks": checks,
        "calls": len(calls) + len(said),
        "texts": len(written) + len(heard) - len(said),
        "encrypted_thrown_away": d.stats()["encrypted"] + t.stats()["encrypted"],
        "voice_decoders": sound.decoders(),
        "note": "made-up channels: nothing was received",
    }

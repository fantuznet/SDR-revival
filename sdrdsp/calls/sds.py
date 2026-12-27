"""Text messages on TETRA: the short data service (SDS) of a cell.

A text travels like the messages about calls, mostly on the control channel, whole or in
pieces (EN 300 392-2, 14.7.1.10 and 29). It is opened when three things hold:

- The message came in clear on the air, from its first piece on.
- Its protocol number is one of the four for plain text. Radios that encrypt texts from
  end to end use a number of their own, which stays closed, like positions and the rest.
- What it says can be read in the alphabet it names.

Who writes to whom is stepped over.
"""

from __future__ import annotations

import numpy as np

from ..tetra import mle
from ..tetra.mac import Reader
from . import texts

_CMCE, _SDS_DATA = 2, 15  # protocol discriminator, PDU type
_LONG = 3  # short data that brings its length. The shorter kinds have no room for a text
_CALLER_BITS = {1: 24, 2: 48}
_PLAIN = (2, 9)  # text, and text to be shown at once
_TRANSPORTED = (130, 137)  # the same with a transport header
_TRANSFER = 0  # its other messages are reports
_FORWARD_BITS = {0: 8, 1: 24, 2: 48, 7: 0}  # by kind of the address to forward to
UTF16 = 26
ALPHABETS = {
    **{i: f"iso8859-{n}" for i, n in enumerate((*range(1, 11), 13, 14, 15), 1)},
    **{
        i: f"cp{n}"
        for i, n in enumerate((437, 737, 850, 852, 855, 857, 860, 861, 863, 865, 866, 869), 14)
    },
    UTF16: "utf-16-be",
}


def _transport_header(r: Reader) -> bool:
    """Step over it. False for a report."""
    kind = r.take(4)
    r.take(3)
    stored = r.take(1)
    r.take(8)  # number of the message
    if stored:
        r.take(5)
        to = r.take(3)
        if to == 3:  # a telephone number, filled up to whole octets
            digits = r.take(8)
            r.take(4 * (digits + digits % 2))
        elif to in _FORWARD_BITS:
            r.take(_FORWARD_BITS[to])
        else:
            return False
    return kind == _TRANSFER


def read(sdu: list[int]) -> str | bool | None:
    """The text of a message. False: short data that is no text. None: something else."""
    try:
        body = mle.without_llc(sdu)
        if body is None:
            return None
        r = Reader(body)
        if r.take(3) != _CMCE or r.take(5) != _SDS_DATA:
            return None
        caller = r.take(2)
        if caller not in _CALLER_BITS:
            return False
        r.take(_CALLER_BITS[caller])
        if r.take(2) != _LONG:
            return False
        length = r.take(11)
        r = Reader(body[r.pos : r.pos + length])
        if len(r.bits) < length:
            return False
        protocol = r.take(8)
        if protocol in _TRANSPORTED:
            if not _transport_header(r):
                return False
            dated = r.take(1)
        elif protocol in _PLAIN:
            r.take(1)
            dated = 0
        else:
            return False
        alphabet = ALPHABETS.get(r.take(7))
        r.take(24 * dated)
        rest = r.bits[r.pos :]
    except ValueError:  # shorter than its fields
        return False
    octets = np.packbits(rest[: len(rest) // 8 * 8]).tobytes()
    return (texts.decode(octets, alphabet) if alphabet else None) or False


class Messages(mle.Assembler):
    """The texts in the signalling blocks of one timeslot."""

    longest = 2_300  # bits: 2047 of data, and the headers
    patience = 3 * mle.FRAME_SLOTS  # a missing piece shows, for the data say how long they are

    def __init__(self):
        super().__init__()
        self.left_closed = 0
        self.once = texts.Once()

    def _wanted(self, to: int, r: Reader) -> bool:
        return True

    def texts(self, slot: int, block, when: float) -> list[str]:
        out = []
        for sdu in self.sdus(0, slot, block):
            text = read(sdu)
            if text:
                out += [text] if self.once.new(text, when) else []
            elif text is False:
                self.left_closed += 1
        return out

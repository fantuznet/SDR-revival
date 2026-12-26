"""What a TETRA cell says about its calls: which slot carries one, and whether it is clear.

A speech slot itself does not say whether it is encrypted. Three messages do:

- The channel allocation that sends the radios of a call to a slot. The slot is
  encrypted or clear like the message that assigned it, for as long as it is assigned
  (ETSI EN 300 392-7, 6.7.1.3).
- The call's own messages (set up, connected, may talk): one bit says whether the
  radios encrypt the speech themselves, from end to end.
- Radios that do so take half a slot of their speech, up to four times in a second, to
  keep the receivers in step (EN 302 109). Clear speech has no use for such blocks.

This reads those, and the marker that ties a slot to a call (EN 300 392-2, 14.7.1 and
21.4). Who calls whom is stepped over, and of an encrypted message nothing is read but
that it is one, with its marker, which the standard leaves in clear.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ..tetra import mac, mle
from ..tetra.mac import Reader

_MARKED = 6  # the address type that brings a usage marker
_CMCE = 2  # protocol discriminator of call control
CONNECT, DISCONNECT, RELEASE, SETUP, CEASED, GRANTED, INTERRUPT = 2, 4, 6, 7, 9, 11, 13
_SPEECH = (0, 0)  # circuit mode TCH/S, TETRA's own speech code


@dataclass
class Word:
    """One message, as far as it is about a call."""

    encrypted: bool = False  # the message itself
    marker: int | None = None  # the usage marker it hands out
    carrier: tuple[int, int | None, int] | None = None  # number, band, offset
    slots: tuple[int, ...] = ()  # the timeslots it assigns, 1 to 4
    ends_with_radios: bool | None = None  # end-to-end encryption
    speech: bool | None = None  # speech, or data
    over: bool = False  # somebody stopped talking, or the call has ended
    says_who: bool = False  # it lets somebody talk, in the call whose slot brings it


def _allocation(r: Reader) -> tuple[tuple[int, int | None, int], tuple[int, ...]]:
    at = r.pos
    r.take(2)
    slots, updown = r.take(4), r.take(2)
    r.pos = at
    carrier = mle.read_allocation(r)
    down = updown in (1, 3)  # not only up, and nothing beyond plain speech slots
    return carrier, tuple(t for t in (1, 2, 3, 4) if down and slots >> (4 - t) & 1)


def _basic_service(r: Reader, word: Word) -> None:
    circuit, end_to_end = r.take(3), bool(r.take(1))
    r.take(2)
    word.speech = (circuit, r.take(2)) == _SPEECH
    word.ends_with_radios = end_to_end


def _call_control(bits, word: Word) -> None:
    """The start of a call control message. What is not one leaves the word as it is."""
    r = Reader(bits)
    try:
        kind = r.take(4)
        if kind not in mle.LLC_HEADER:
            return
        r.take(mle.LLC_HEADER[kind])
        if r.take(3) != _CMCE:
            return
        kind = r.take(5)
        r.take(14)  # which call
        if kind == SETUP:
            r.take(6)
            _basic_service(r, word)
        elif kind == CONNECT:
            word.says_who = True
            r.take(10)
            if r.take(1):
                if r.take(1):
                    r.take(4)
                if r.take(1):
                    _basic_service(r, word)
        elif kind in (GRANTED, INTERRUPT):
            r.take(3)
            word.says_who, word.ends_with_radios = True, bool(r.take(1))
        elif kind in (CEASED, RELEASE, DISCONNECT):
            word.over = True
    except ValueError:  # shorter than its fields
        return


class Listener:
    """The words in the signalling blocks of one timeslot, in time order."""

    def __init__(self):
        self.begun: Word | None = None  # a message whose end is still to come

    def block(self, bits: Iterable[int], stolen: bool = False) -> Iterator[Word]:
        """The words of a block. `stolen`: it lies where speech would be."""
        bits = [int(b) for b in bits]
        if stolen and bits[:2] == [1, 1]:  # MAC-U-SIGNAL: the radios speak to each other
            yield Word(ends_with_radios=True)
            return
        pos = 0
        while len(bits) - pos >= 16:
            r = Reader(bits[pos:])
            kind = r.take(2)
            if kind == 0:
                word, length = self._resource(r)
                if word:
                    yield word
            elif kind == 1:
                word, length = self._end(r)
                if word:
                    yield word
            else:
                break  # broadcast, which fills the block
            if not 0 < length < mle.HALF:
                break
            pos += 8 * length

    def _resource(self, r: Reader) -> tuple[Word | None, int]:
        self.begun = None
        r.take(2)
        word = Word(encrypted=r.take(2) != 0)
        r.take(1)
        length, to = r.take(6), r.take(3)
        if to == 0:
            return None, 0
        after = r.pos + mle.ADDRESS_BITS[to]
        try:
            if to == _MARKED:
                r.pos = after - 6
                word.marker = r.take(6)
            r.pos = after
            for width in (4, 8):  # power control, slot grant
                if r.take(1):
                    r.take(width)
            given = r.take(1)
            if word.encrypted:  # where it sends the radios is encrypted too
                return word, length
            if given:
                word.carrier, word.slots = _allocation(r)
        except ValueError:
            return word, length
        _call_control(r.bits[r.pos :], word)
        self.begun = word if length == mle.START else None
        return word, length

    def _end(self, r: Reader) -> tuple[Word | None, int]:
        """The end of a message in pieces can bring the allocation of its beginning."""
        if not r.take(1):
            return None, 0  # a piece in the middle fills the block
        r.take(2)
        length, begun = r.take(6), self.begun
        self.begun = None
        try:
            if r.take(1):
                r.take(8)
            if not r.take(1) or begun is None:
                return None, length
            begun.carrier, begun.slots = _allocation(r)
        except ValueError:
            return None, length
        return begun, length


def offers_no_encryption(info: mac.SysInfo) -> bool:
    return mac.AIR_ENCRYPTION not in info.service_names()

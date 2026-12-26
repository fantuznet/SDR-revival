"""Text messages on DMR: a data header, blocks of data, a checksum over all of them.

Reads what the common radios send: Motorola's and Vertex Standard's text service and the
standard one, all three as UDP packets; the standard's short data with its alphabet in
the header; and the short messages of a trunked network's control channel (ETSI
TS 102 361-1, 8 and 9.3; 361-3; 361-4, 7.2). Everything else stays closed: positions,
registrations, telemetry, and whatever is in no known form.

A message is encrypted when a second header follows its first one, for that is where
the radios put the key's number. Such a message is dropped at that header. Where the
radios announce nothing, the packet itself must show that it is clear: the checksum of
its address part fits only then. No address is read: they are stepped over in the
header, and in a packet they are only added up for that checksum.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field

import numpy as np

from ..dmr import coding, link
from . import texts

HALF_RATE, THREE_QUARTERS, FULL_RATE = 7, 8, 10  # data types of the blocks
KINDS = (link.DATA_HEADER, HALF_RATE, THREE_QUARTERS, FULL_RATE)
BURST_S = 0.06

_UDT, _UNCONFIRMED, _CONFIRMED, _DEFINED, _EXTENDED = 0, 2, 3, 13, 15  # packet formats
_COMPRESSED, _IP, _SHORT_DATA = 3, 4, 10  # what a packet holds
_STANDARD_PORT, _MOTOROLA_PORT, _VERTEX_PORT = 5016, 4007, 5007
CHARSETS = {  # of short data
    **{3 + i: f"iso8859-{n}" for i, n in enumerate((*range(1, 12), 13, 14, 15, 16))},
    18: "utf-8",
    19: "utf-16",
    20: "utf-16-be",
    21: "utf-16-le",
}

# --- Trellis code of the blocks with 3/4 of data (TS 102 361-1, B.2.4) -------

_POINT = np.array(  # what each state sends for each three bits. They are the next state
    [
        [0, 8, 4, 12, 2, 10, 6, 14],
        [4, 12, 2, 10, 6, 14, 0, 8],
        [1, 9, 5, 13, 3, 11, 7, 15],
        [5, 13, 3, 11, 7, 15, 1, 9],
        [3, 11, 7, 15, 1, 9, 5, 13],
        [7, 15, 1, 9, 5, 13, 3, 11],
        [2, 10, 6, 14, 0, 8, 4, 12],
        [6, 14, 0, 8, 4, 12, 2, 10],
    ]
)
_POINT_BITS = np.array(  # two symbols each
    [[int(b) for b in f"{p:04b}"] for p in (2, 10, 7, 15, 14, 6, 11, 3, 13, 5, 8, 0, 1, 9, 4, 12)],
    np.uint8,
)
_ORDER = np.r_[0:49:4, 1:49:4, 2:49:4, 3:49:4]


def trellis_encode(bits: np.ndarray) -> np.ndarray:
    """144 bits -> 196."""
    out = np.empty((49, 4), np.uint8)
    state = 0
    for i, value in enumerate([*np.asarray(bits).reshape(48, 3) @ (4, 2, 1), 0]):
        out[i] = _POINT_BITS[_POINT[state, value]]
        state = value
    return out[_ORDER].ravel()


def trellis_decode(soft: np.ndarray) -> np.ndarray:
    """196 soft bits (over 0 for a one) -> the 144 most likely bits."""
    points = np.empty((49, 4))
    points[_ORDER] = soft.reshape(49, 4)
    fits = points @ (2.0 * _POINT_BITS.T - 1)  # (49, 16)
    best = np.full(8, -np.inf)
    best[0] = 0
    came = np.empty((49, 8), np.int64)
    for i, fit in enumerate(fits):
        paths = best[:, None] + fit[_POINT]  # (from, to)
        came[i] = paths.argmax(axis=0)
        best = paths.max(axis=0)
    state, values = 0, np.empty(49, np.int64)  # three zeros end it
    for i in range(48, -1, -1):
        values[i], state = state, came[i, state]
    return (values[:48, None] >> np.array([2, 1, 0]) & 1).astype(np.uint8).ravel()


def crc32(data: bytes) -> bytes:
    """The checksum of a message, as it is sent: over pairs of octets, the second one first."""
    crc = 0
    for i in range(0, len(data), 2):
        for octet in reversed(data[i : i + 2]):
            crc ^= octet << 24
            for _ in range(8):
                crc = (crc << 1 ^ (0x04C11DB7 if crc >> 31 else 0)) & 0xFFFFFFFF
    return crc.to_bytes(4, "little")


# --- What is in a message ----------------------------------------------------


def _packet(data: bytes) -> tuple[int, bytes] | None:
    """Port and content of a UDP packet. None where its header does not add up."""
    if len(data) < 28 or data[0] != 0x45 or data[9] != 17:
        return None
    total = int.from_bytes(data[2:4], "big")
    added = sum(int.from_bytes(data[i : i + 2], "big") for i in range(0, 20, 2))
    while added >> 16:
        added = (added & 0xFFFF) + (added >> 16)
    in_pieces = int.from_bytes(data[6:8], "big") & 0x3FFF
    length = int.from_bytes(data[24:26], "big")
    if added != 0xFFFF or in_pieces or not 28 <= total <= len(data) or length != total - 20:
        return None
    return int.from_bytes(data[22:24], "big"), data[28:total]


def _compressed(data: bytes) -> tuple[int, bytes] | None:
    """The same for the short header of TS 102 361-3, 7.3: a number for a known port."""
    if len(data) < 5 or data[3] >> 7 or data[4] >> 7:
        return None
    ports, at = [], 5
    for number in data[3:5]:
        if number == 0:
            ports.append(int.from_bytes(data[at : at + 2], "big"))
            at += 2
        else:
            ports.append({1: _STANDARD_PORT}.get(number, 0))
    return (ports[1], data[at:]) if ports[0] == ports[1] else None


def _motorola(data: bytes) -> str | None:
    """Length, kind, an address to step over, more headers, and UTF-16 low byte first."""
    body = data[2 : 2 + int.from_bytes(data[:2], "big")]
    if len(body) < 3 or len(data) < 2 + int.from_bytes(data[:2], "big") or body[0] & 0x1F:
        return None  # not whole, or a confirmation
    at, more = 2 + body[1], body[0] >> 7
    while more and at < len(body):
        more = body[at] >> 7
        at += 1
    return texts.decode(body[at:], "utf-16-le")


def _of_port(port: int, data: bytes) -> tuple[str, str] | None:
    if port == _MOTOROLA_PORT:
        form, text = "Motorola", _motorola(data)
    elif port == _VERTEX_PORT and data:
        form, text = "Vertex Standard", texts.decode(data[9 : 9 + 2 * data[0]], "utf-16-be")
    elif port == _STANDARD_PORT:
        form, text = "ETSI", texts.decode(data, "utf-16-be")
    else:
        return None
    return (form, text) if text else None


@dataclass
class _Message:
    """A message that is being received. Nothing of its header but this is kept."""

    begun: float
    form: int  # packet format
    holds: int
    blocks: int  # still to come at its beginning
    confirmed: bool = False  # its blocks begin with a number and a checksum
    fill_bits: int = 0
    alphabet: int = 0
    last: float = 0.0
    data: list[np.ndarray] = field(default_factory=list)

    def text(self) -> tuple[str, str] | None:
        """How it was packed, and the text."""
        bits = np.concatenate(self.data)
        if self.form == _UDT:
            return self._short_message(bits)
        whole = np.packbits(bits).tobytes()
        data, check = whole[:-4], whole[-4:]
        if crc32(data) != check:
            return None
        if self.holds in (_IP, _COMPRESSED):
            data = data[: len(data) - self.fill_bits // 8]
            found = _packet(data) if self.holds == _IP else _compressed(data)
            return _of_port(*found) if found else None
        count = 8 * len(data) - self.fill_bits
        if count <= 0:
            return None
        if self.alphabet == 2:
            text = texts.seven_bits(bits, count // 7)
        else:
            text = texts.decode(data[: count // 8], CHARSETS[self.alphabet])
        return ("short data", text) if text else None

    def _short_message(self, bits: np.ndarray) -> tuple[str, str] | None:
        if not coding.crc16_ok(bits, "mbc-last"):
            return None
        count = len(bits) - 16 - self.fill_bits
        if self.alphabet == 3:
            text = texts.seven_bits(bits, count // 7)
        else:
            data = np.packbits(bits[: count // 8 * 8]).tobytes()
            text = texts.decode(data, "iso8859-1" if self.alphabet == 4 else "utf-16-be")
        return ("short message", text) if text else None


def _number(bits) -> int:
    return coding.bits_int(bits)


def _begin(block: np.ndarray, when: float) -> _Message | None:
    """What a header announces, where it can be a text. Its bits 16 to 63 are addresses."""
    form, holds = _number(block[4:8]), _number(block[8:12])
    low, about = _number(block[12:16]), block[64:80]
    appended = _number(block[2:4]) << 4 | low
    m = _Message(when, form, holds, _number(about[1:8]), last=when)
    if form in (_UNCONFIRMED, _CONFIRMED) and holds in (_IP, _COMPRESSED):
        m.confirmed = form == _CONFIRMED
        m.fill_bits = 8 * (int(block[3]) << 4 | low)
        whole = about[0] and _number(about[13:16]) == 0  # all blocks, and of one piece
        return m if whole and m.blocks else None
    if form == _DEFINED and holds == _SHORT_DATA:
        m.blocks, m.confirmed = appended, bool(block[1])
        m.alphabet, m.fill_bits = _number(about[:6]), _number(about[8:])
        known = m.alphabet in CHARSETS or m.alphabet == 2
        return m if about[7] and known and m.blocks else None
    if form == _UDT and holds == 0:
        m.alphabet, m.blocks, m.fill_bits = low, _number(about[6:8]) + 1, 4 * _number(about[:5])
        protected = about[9]
        return m if low in (3, 4, 7) and not protected else None
    return None


class Reader:
    """The data messages of one time slot."""

    def __init__(self):
        self.now: _Message | None = None
        self.left_closed = 0  # encrypted, broken, or no text
        self.once = texts.Once()

    def drop(self) -> None:
        """What is under way will not be read."""
        if self.now:
            self.left_closed += 1
        self.now = None

    def push(
        self, kind: int, hard: np.ndarray, soft: np.ndarray, when: float
    ) -> Iterator[tuple[float, str, str]]:
        """One burst of data, as 196 bits. Gives the time, the form and the text of a message."""
        if kind == link.DATA_HEADER:
            self._header(hard, when)
            return
        m = self.now
        if m is None:
            return
        if when - m.last > 1.5 * BURST_S:  # a block was missed
            self.drop()
            return
        if kind == HALF_RATE:
            blocks, _ = coding.bptc_decode(hard[None])
            block = blocks[0]
        elif kind == THREE_QUARTERS:
            block = trellis_decode(soft)
        else:
            block = np.r_[hard[:96], hard[100:]]
        m.data.append(block[16 if m.confirmed else 0 :])
        m.last = when
        if len(m.data) < m.blocks:
            return
        found = m.text()
        if not found:
            self.drop()
            return
        self.now = None
        if self.once.new(found[1], when):
            yield m.begun, *found

    def _header(self, hard: np.ndarray, when: float) -> None:
        blocks, clean = coding.bptc_decode(hard[None])
        good = clean[0] and coding.crc16_ok(blocks[0], "data")
        if good and self.now and not self.now.data and _number(blocks[0][4:8]) != _EXTENDED:
            self.now = None  # some radios send the header twice
        self.drop()  # also at a second header, which announces encryption
        if good:
            self.now = _begin(blocks[0][:80], when)
            opened = _number(blocks[0][4:8])
            self.left_closed += self.now is None and opened not in (1, _EXTENDED)

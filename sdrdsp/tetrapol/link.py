"""TETRAPOL control channel: which frame is whose, and what the cell says to everybody.

A control channel repeats every 200 frames (4 s). Frames 0 to 3 and 100 to 103 say which cell
this is. A few frames call radios by their numbers and tell them when to answer: those are
never opened. The rest carries the traffic of signalling, block by block (PAS 0001-3-1).

A message fills one, two or up to eight blocks of 64 bits. From four blocks on the last one
is the sum of the others and repairs one that got lost. Two check octets tell whether the
whole is right (PAS 0001-3-3).

What is opened of the traffic of signalling:

* messages to all radios: the cell itself, the cells next door, and the channels that the cell
  keeps for data or for more signalling;
* of a message that sends radios to another channel: the number of that channel, its
  scrambling code, and whether the call is marked as encrypted. Whom it was for, the group and
  everything after it are not looked at.

Any other message is dropped once its first octet has said what it is. The order of the
fields follows PAS 0001-3-2; the octets were compared with TETRAPOL-kit's reader, which
reads made-up messages of this module in the tests. It does not know the messages about the
cell's own channels: their octets were compared with sdrtrunk's.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from .coding import PAYLOAD

SUPERFRAME = 200
BLOCK_OCTETS = 8
MAX_BLOCKS = 9  # eight and their sum

# Two octets of address: one bit, three bits, twelve bits. Only these two are ever compared.
EVERYBODY = b"\x7f\xff"
NOBODY = b"\x70\x00"

DATAGRAM = 0x03  # the command octet of a message outside any connection
SYSTEM_INFO, NEIGHBOURS = 0x90, 0x94
MORE_CONTROL, DATA_CHANNELS = 0x95, 0x97  # a second control channel, and channels for data
GROUP_CALL, CALL, DATA_CHANNEL = 0x55, 0x34, 0x60
# Other calls, for a group or for one radio, whose messages have the channel in the same place.
GROUP_CALLS, CALLS = (GROUP_CALL, 0x56, 0x85, 0x86), (CALL, 0x35)

# How a message of n blocks marks them, by its two flag bits (first + 2 * second).
_MARKS = {1: (0,), 2: (1, 3)}
_MARKS.update({n: (1, 2, *(3,) * (n - 4), 2, 1) for n in range(4, MAX_BLOCKS + 1)})


def channel_of(frame: int, second_paging: bool = False) -> str:
    """What a frame of the control channel is for."""
    n = frame % 100
    if n <= 3:
        return "cell"
    if n >= 98 or (second_paging and n in (48, 49)):
        return "paging"
    return "access" if n % 25 == 14 else "signalling"


# --- octets and their check ---------------------------------------------------


def octets(bits: np.ndarray) -> bytes:
    return np.packbits(np.asarray(bits, np.uint8), bitorder="little").tobytes()


def check(data: bytes) -> bytes:
    """The two check octets of a message (the CRC of HDLC and X.25)."""
    r = 0xFFFF
    for octet in data:
        r ^= octet
        for _ in range(8):
            r = r >> 1 ^ (0x8408 if r & 1 else 0)
    return (r ^ 0xFFFF).to_bytes(2, "little")


# --- blocks to messages -------------------------------------------------------


@dataclass(frozen=True)
class Message:
    """A whole message as it came: address, command and content, the check taken off."""

    first: int  # place of its first block among those given
    blocks: int
    data: bytes
    whole: bool  # the check fits

    @property
    def idle(self) -> bool:
        """Sent to nobody, only to fill the channel. Its check does not fit, on purpose."""
        return self.data[:2] == NOBODY and self.data[2] & 0xEF == DATAGRAM


def _match(marks: list[int | None], at: int) -> int:
    """How many blocks the message has that begins here, 0 = none. One block may be lost."""
    for n, wanted in _MARKS.items():
        here = marks[at : at + n]
        if len(here) < n or here.count(None) > (n >= 4):
            continue
        if all(m is None or m == w for m, w in zip(here, wanted, strict=True)):
            return n
    return 0


def messages(blocks: list[np.ndarray | None]) -> Iterator[Message]:
    """The messages in blocks that follow each other in one channel. None = a lost block.

    A block is the decoded frame: a 1, two flag bits, 64 bits of content.
    """
    marks = [None if b is None else int(b[1]) + 2 * int(b[2]) for b in blocks]
    at = 0
    while at < len(blocks):
        n = _match(marks, at)
        if not n:
            at += 1
            continue
        content = [None if b is None else b[PAYLOAD] for b in blocks[at : at + n]]
        if n >= 4:
            there = [c for c in content if c is not None]
            total = np.bitwise_xor.reduce(there)
            if len(there) < n:
                content = [total if c is None else c for c in content]
            elif total.any():  # they do not belong together
                at += 1
                continue
            content.pop()
        data = octets(np.concatenate(content))
        yield Message(at, n, data[:-2], check(data[:-2]) == data[-2:])
        at += n


def split(data: bytes) -> list[bytes]:
    """The contents of the blocks that carry a message (check octets added), for the generator."""
    room = next(
        (n - (n >= 4)) * BLOCK_OCTETS
        for n in _MARKS
        if (n - (n >= 4)) * BLOCK_OCTETS >= len(data) + 2
    )
    data = data.ljust(room - 2, b"\0")
    data += check(data)
    return [data[i : i + BLOCK_OCTETS] for i in range(0, room, BLOCK_OCTETS)]


def frame_up(parts: list[bytes]) -> list[np.ndarray]:
    """Flag bits, content and the sum for blocks whose check octets are in place."""
    content = [np.unpackbits(np.frombuffer(p, np.uint8), bitorder="little") for p in parts]
    if len(content) > 2:
        content.append(np.bitwise_xor.reduce(content))
    marks = _MARKS[len(content)]
    return [
        np.concatenate([[m & 1, m >> 1], c, [0, 0]]).astype(np.uint8)
        for m, c in zip(marks, content, strict=True)
    ]


# --- what is inside -------------------------------------------------------------


class Broadcasts:
    """The contents of messages to all radios. A long one comes in pieces with a number each."""

    def __init__(self):
        self.pieces: dict[int, dict[int, bytes]] = {}

    def push(self, m: Message) -> bytes | None:
        """The content that is complete with this message."""
        if not m.whole or m.data[:2] != EVERYBODY or m.data[2] & 0xEF != DATAGRAM:
            return None
        info = m.data[3:]
        if len(info) < 5 or not info[0] & 0x80:
            return _datagram(info)
        if not info[1] & 0x80 or info[2] & 0x80:
            return None
        name, number, last = info[1] & 0x7F, info[2] & 0x3F, not info[0] & 0x40
        if number == 0:
            self.pieces[name] = {}
        had = self.pieces.setdefault(name, {})
        had[number] = info[4 : 4 + info[3]] if last else info[3:]
        if not last:
            return None
        del self.pieces[name]
        return b"".join(had[i] for i in range(number + 1)) if len(had) == number + 1 else None


def _datagram(info: bytes) -> bytes | None:
    if not info or info[0] & 0xC0:  # part of a longer one
        return None
    if len(info) <= 3:
        return info[1:]
    return info[2 : 2 + info[1]]


def _in_connection(info: bytes) -> bytes | None:
    """The content of a message to one radio, if it fits into one piece."""
    if len(info) < 4 or info[0] & 0xE0 != 0x20:
        return None
    content = info[3 : 3 + info[2]]
    kind = info[0] >> 3 & 3
    if kind == 1:  # says yes to a connection, nothing else
        return None
    return content[2:] if kind == 0 else content  # a new connection names itself first


@dataclass(frozen=True)
class Grant:
    """Radios were sent to another channel. For whom is not kept."""

    channel: int
    scrambling: int
    encrypted: bool | None  # None: the message does not say


def grant(m: Message) -> Grant | None:
    """The channel a message hands out, if it is one of those that do."""
    if not m.whole or m.idle:
        return None
    if m.data[2] & 1 == 0:
        content = _in_connection(m.data[3:])
    elif m.data[2] & 0xEF == DATAGRAM:
        content = _datagram(m.data[3:])
    else:
        return None
    if not content:
        return None
    # Where the channel number starts, how long the message is at least, where the key is named.
    places = dict.fromkeys(GROUP_CALLS, (4, 9, 8)) | dict.fromkeys(CALLS, (2, 15, 6))
    places[DATA_CHANNEL] = (2, 6, None)
    if content[0] not in places:
        return None
    at, length, key = places[content[0]]
    if len(content) < length or content[at + 3] > 127:
        return None
    number = (content[at] & 0x0F) << 8 | content[at + 1]
    # Of the key only its number is looked at: 0 says that there is none.
    return Grant(number, content[at + 3], None if key is None else content[key] & 0x0F != 0)


@dataclass(frozen=True)
class SystemInfo:
    """What a cell says about itself, twice in four seconds."""

    second_half: bool  # sent in frames 100 to 103
    connected: bool = True  # False: cut off from the network, the cell works on its own
    country: int | None = None
    network: int | None = None
    version: int | None = None
    location_area: int | None = None
    base_network: int = 0
    switch: int | None = None  # which of the network's radio switches
    station: int | None = None  # which base station of it
    simulcast: bool = False
    second_paging: bool = False
    up_scrambling: int = 0
    min_level_dbm: int | None = None  # radios below this level should not use the cell

    @classmethod
    def parse(cls, content: bytes) -> SystemInfo | None:
        if len(content) < 9 or content[0] != SYSTEM_INFO:
            return None
        second = bool(content[1] & 0x10)
        connected = not content[1] >> 5
        if connected and len(content) < 17:
            return None
        # Two numbers of four and six bits, which is which depends on the form.
        six, four = (content[7], content[8] >> 4) if connected else (content[2], content[1] & 0x0F)
        form, six = six >> 6, six & 0x3F
        switch, station = {0: (four, six), 1: (six, four)}.get(form, (None, None))
        if not connected:
            return cls(
                second,
                connected=False,
                base_network=content[3],
                switch=switch,
                station=station,
                up_scrambling=content[4],
                min_level_dbm=4 * (content[6] & 0x0F) - 92,
            )
        config = content[2]
        return cls(
            second,
            country=content[3],
            network=content[4] >> 4,
            version=content[4] & 0x0F,
            location_area=content[5] & 0x3F,
            base_network=content[6],
            switch=switch,
            station=station,
            simulcast=bool(config & 0x02),
            second_paging=config >> 2 & 7 == 1,
            up_scrambling=content[10],
            min_level_dbm=4 * (content[12] & 0x0F) - 92,
        )

    def content(self) -> bytes:
        """The message of a connected cell, for the generator."""
        out = bytearray(17)
        out[0] = SYSTEM_INFO
        out[1] = 0x10 * self.second_half
        out[2] = 0x02 * self.simulcast | 0x04 * self.second_paging
        out[3] = self.country or 0
        out[4] = (self.network or 0) << 4 | (self.version or 0)
        out[5] = self.location_area or 0
        out[6] = self.base_network
        out[7] = self.station or 0
        out[8] = (self.switch or 0) << 4
        out[10] = self.up_scrambling
        if self.min_level_dbm is not None:
            out[12] = (self.min_level_dbm + 92) // 4
        return bytes(out)


@dataclass(frozen=True)
class Neighbour:
    """A cell next door, known by the number of its control channel."""

    channel: int
    same_base_network: bool = True
    same_location_area: bool = True
    min_level_dbm: int = -92


def neighbours(content: bytes) -> list[Neighbour] | None:
    """The cells a neighbour message lists. None = it is another message."""
    if len(content) < 2 or content[0] != NEIGHBOURS:
        return None
    count = content[1] & 0x0F
    rows = [content[i : i + 3] for i in range(3, 3 + 3 * count, 3)]
    return [
        Neighbour(
            (r[0] & 0x0F) << 8 | r[1], bool(r[2] & 0x80), bool(r[2] & 0x40), 4 * (r[2] & 15) - 92
        )
        for r in rows
        if len(r) == 3
    ]


@dataclass(frozen=True)
class OwnChannel:
    """A channel that a cell keeps for data, or for more signalling."""

    channel: int
    scrambling: int
    use: str  # "data" or "control"


def own_channels(content: bytes) -> list[OwnChannel]:
    """The channels of its own that a cell tells everybody, if this message is about them."""
    if len(content) >= 6 and content[0] == MORE_CONTROL:
        rows = [((content[2] & 0x0F) << 8 | content[3], content[5], "control")]
    elif len(content) >= 5 and content[0] == DATA_CHANNELS:
        # A number of four bits, that many channel numbers of twelve, then two octets for each.
        count = content[1] >> 4
        codes = 1 + (4 + 12 * count + 7) // 8
        if len(content) < codes + 2 * count:
            return []
        packed = int.from_bytes(content[1:codes], "big")
        spare = 8 * (codes - 1) - 4
        rows = [
            (packed >> spare - 12 * (i + 1) & 0xFFF, content[codes + 2 * i + 1], "data")
            for i in range(count)
        ]
    else:
        return []
    return [OwnChannel(n, code, use) for n, code, use in rows if code <= 127]


def own_channels_content(channels: list[OwnChannel]) -> bytes:
    """The message for the generator: one for a control channel, one for all data channels."""
    first = channels[0]
    if first.use == "control":
        number = [first.channel >> 8, first.channel & 0xFF]
        return bytes([MORE_CONTROL, 0, *number, first.scrambling, first.scrambling])
    packed = len(channels)
    for c in channels:
        packed = packed << 12 | c.channel
    bits = 4 + 12 * len(channels)
    size = (bits + 7) // 8
    out = (packed << 8 * size - bits).to_bytes(size, "big")
    return bytes([DATA_CHANNELS]) + out + bytes(b for c in channels for b in [c.scrambling] * 2)


def neighbours_content(cells: list[Neighbour]) -> bytes:
    """The message for the generator."""
    out = [NEIGHBOURS, len(cells), 0]
    for i, c in enumerate(cells):
        out += [(i + 1) << 4 | c.channel >> 8, c.channel & 0xFF]
        level = (c.min_level_dbm + 92) // 4
        out.append(0x80 * c.same_base_network | 0x40 * c.same_location_area | level)
    return bytes(out)

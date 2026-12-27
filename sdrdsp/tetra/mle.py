"""The network broadcast of a TETRA cell: which neighbour cells it announces.

A cell that says so in its synchronisation burst sends D-NWRK-BROADCAST
every few seconds: an MLE PDU behind an LLC header in a MAC-RESOURCE PDU
that is addressed to everybody. Each neighbour comes with its cell number,
main carrier, location area and load, so one receiver sees the layout of
the network. This module builds that message (for test signals) and reads it.

Nothing else is opened. Of a clear PDU to any other address only one field is
read: the carrier it sends the radios to, if it has a channel allocation. The
address in front of it is stepped over, so the count says which carriers the
cell hands out and never to whom. With an encryption mode other than clear
the allocation is encrypted too, and the whole PDU is skipped. ETSI EN 300 392-2
clauses 18.4.1.4.1, 18.5.17, 21.2.2 and 21.4.3; the layout was compared
with osmo-tetra, osmo-tetra-sq5bpf and tetra-bluestation.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from . import mac
from .mac import Reader, put

EVERYBODY = 0xFFFFFF  # the broadcast address
MAX_NEIGHBOURS = 7  # the count has 3 bits
MAX_SDU_BITS = 2048
FRAME_SLOTS = 4
LLC = {  # kind: (PDU type, header bits after it); the FCS kinds end in a 32-bit checksum
    "BL-ADATA": (0, 2),
    "BL-DATA": (1, 1),
    "BL-UDATA": (2, 0),
    "BL-ADATA-FCS": (4, 2),
    "BL-DATA-FCS": (5, 1),
    "BL-UDATA-FCS": (6, 0),
}
LLC_HEADER = dict(LLC.values())
_MLE, _NWRK_BROADCAST = 5, 2  # protocol discriminator, PDU type
ADDRESS_BITS = (0, 24, 10, 24, 24, 34, 30, 34)  # by address type
_SSI_TYPES = (1, 5, 6)  # those that start with a group or subscriber address
START, HALF = 0x3F, 0x3E  # length: first fragment, or going on in the second half slot


# --- D-NWRK-BROADCAST ------------------------------------------------------


@dataclass
class Neighbour:
    cell_id: int
    main_carrier: int
    load: int = 0
    synchronised: bool = False
    reselect: int = 0
    band: int | None = None  # None: as in the cell that announces it
    offset: int | None = None
    duplex: int | None = None
    reverse: int | None = None
    mcc: int | None = None
    mnc: int | None = None
    la: int | None = None

    def bits(self) -> list[int]:
        head = put(self.cell_id, 5) + put(self.reselect, 2) + put(self.synchronised, 1)
        head += put(self.load, 2) + put(self.main_carrier, 12)
        carrier: list[int] = []
        if self.band is not None:
            carrier = put(self.band, 4) + put(self.offset or 0, 2)
            carrier += put(self.duplex or 0, 3) + put(self.reverse or 0, 1)
        more = [carrier]
        for value, width in ((self.mcc, 10), (self.mnc, 14), (self.la, 14)):
            more.append([] if value is None else put(value, width))
        if not any(more):
            return [*head, 0]
        more += [[]] * 6  # power, access level, class, services, sharing, frame offset
        return [*head, 1, *(b for part in more for b in (bool(part), *part))]

    @classmethod
    def parse(cls, r: Reader) -> Neighbour:
        cell_id, reselect, synchronised = r.take(5), r.take(2), bool(r.take(1))
        out = cls(cell_id, 0, reselect=reselect, synchronised=synchronised)
        out.load, out.main_carrier = r.take(2), r.take(12)
        if r.take(1):
            if r.take(1):
                out.band, out.offset = r.take(4), r.take(2)
                out.duplex, out.reverse = r.take(3), r.take(1)
            for name, width in (("mcc", 10), ("mnc", 14), ("la", 14)):
                if r.take(1):
                    setattr(out, name, r.take(width))
            for width in (3, 4, 16, 12, 5, 6):
                if r.take(1):
                    r.take(width)
        return out

    def describe(self, cell: mac.SysInfo | None, network: tuple[int, int]) -> dict:
        """What is left out is as in the cell that announces it."""
        own = self if self.band is not None else cell
        mcc = network[0] if self.mcc is None else self.mcc
        mnc = network[1] if self.mnc is None else self.mnc
        carrier = None if own is None else (own.band, self.main_carrier, own.offset)
        return {
            "cell_id": self.cell_id,
            "main_carrier_hz": carrier and mac.downlink_hz(*carrier),
            "uplink_hz": carrier and mac.uplink_hz(*carrier, own.duplex, own.reverse),
            "location_area": self.la,
            "network": f"{mcc}-{mnc}",
            "load": mac.SERVICE_LEVEL[self.load],
            "synchronised": self.synchronised,
        }


@dataclass
class Broadcast:
    load: int = 0
    neighbours: list[Neighbour] = field(default_factory=list)

    def bits(self) -> list[int]:
        b = put(_NWRK_BROADCAST, 3) + put(0, 16) + put(self.load, 2)
        if not self.neighbours:
            return [*b, 0]
        if len(self.neighbours) > MAX_NEIGHBOURS:
            raise ValueError(f"at most {MAX_NEIGHBOURS} neighbour cells fit in one broadcast")
        b += [1, 0, 1, *put(len(self.neighbours), 3)]  # no network time
        return [*b, *(bit for n in self.neighbours for bit in n.bits())]

    @classmethod
    def parse(cls, bits) -> Broadcast:
        r = Reader(bits)
        if r.take(3) != _NWRK_BROADCAST:
            raise ValueError("not a D-NWRK-BROADCAST PDU")
        r.take(16)  # when to change cells
        out = cls(load=r.take(2))
        if r.take(1):
            if r.take(1):
                r.take(48)  # network time
            if r.take(1):
                out.neighbours = [Neighbour.parse(r) for _ in range(r.take(3))]
        return out


# --- LLC and MLE around it -------------------------------------------------


def _fcs(bits) -> int:
    crc = 0xFFFFFFFF if len(bits) >= 32 else 0xFFFFFFFF << (32 - len(bits)) & 0xFFFFFFFF
    for b in bits:
        top = crc >> 31 ^ int(b)
        crc = (crc << 1 & 0xFFFFFFFF) ^ (0x04C11DB7 if top else 0)
    return crc ^ 0xFFFFFFFF


def sdu(pdu: Broadcast, kind: str = "BL-UDATA") -> list[int]:
    """The message as the MAC layer carries it."""
    number, extra = LLC[kind]
    body = put(_MLE, 3) + pdu.bits()
    check = put(_fcs(body), 32) if kind.endswith("FCS") else []
    return put(number, 4) + [0] * extra + body + check


def without_llc(bits) -> list[int] | None:
    """What an LLC header leads. None where its checksum is wrong, or it is about a link."""
    r = Reader(bits)
    kind = r.take(4)
    if kind not in LLC_HEADER:
        return None
    r.take(LLC_HEADER[kind])
    body = list(bits)[r.pos :]
    if kind >= 4:
        body, check = body[:-32], body[-32:]
        if len(check) < 32 or put(_fcs(body), 32) != check:
            return None
    return body


def read_sdu(bits) -> Broadcast | None:
    """The network broadcast in a MAC SDU, or None for anything else."""
    try:
        body = without_llc(bits)
        if body is None or Reader(body).take(3) != _MLE:
            return None
        return Broadcast.parse(body[3:])
    except ValueError:  # shorter than its fields, or another MLE PDU
        return None


# --- MAC: one PDU, or a first fragment and the ones that follow ------------


def _padded(bits: list[int], n: int) -> list[int]:
    """A block of n bits: what is left after the PDU holds a null PDU."""
    rest = n - len(bits)
    if rest <= 0:
        return bits
    return bits + (mac.null_pdu_bits(rest) if rest > 16 else [1] + [0] * (rest - 1))


def _whole_octets(bits: list[int]) -> list[int]:
    fill = -len(bits) % 8
    return bits + [1] + [0] * (fill - 1) if fill else bits


def resource(
    body: list[int], n: int, address: int = EVERYBODY, encryption: int = 0, start: bool = False
) -> list[int]:
    """A MAC-RESOURCE PDU with `body` in a block of n bits (0: the PDU alone)."""
    after = [*put(address, 24), 0, 0, 0]  # no power control, slot grant or channel allocation
    size = len(mac.resource_header(0)) + len(after) + len(body)
    octets = -(-size // 8)
    fill = int(size % 8 > 0 and not start)
    head = mac.resource_header(encryption, START if start else octets, fill=fill)
    pdu = head + after + body
    return pdu if start else _padded(_whole_octets(pdu), n)


def fragments(body: list[int], n: int, address: int = EVERYBODY) -> list[list[int]]:
    """The blocks of n bits that carry `body`, each in the same timeslot of the next frame."""
    head = len(resource([], 0, start=True))
    if head + len(body) <= n - 8:
        return [resource(body, n, address)]
    out, rest = [resource(body[: n - head], 0, address, start=True)], body[n - head :]
    while len(rest) > n - 13 - 8:
        out.append([*put(1, 2), 0, 0, *rest[: n - 4]])
        rest = rest[n - 4 :]
    size = 13 + len(rest)
    end = [*put(1, 2), 1, int(size % 8 > 0), 0, *put(-(-size // 8), 6), 0, 0, *rest]
    return [*out, _padded(_whole_octets(end), n)]


def allocation(carrier: int, band: int | None = None, offset: int = 0) -> list[int]:
    """A channel allocation (21.5.2) that sends radios to all four slots of a carrier."""
    b = put(0, 2) + put(0xF, 4) + put(3, 2) + [0, 0] + put(carrier, 12)
    b += [0] if band is None else [1, *put(band, 4), *put(offset, 2), *put(0, 4)]
    return [*b, *put(1, 2)]  # no monitoring pattern


def read_allocation(r: Reader) -> tuple[int, int | None, int]:
    """(carrier, band, offset) of a channel allocation; band None: as in the cell itself."""
    r.take(6)
    updown = r.take(2)
    r.take(2)
    carrier, band, offset = r.take(12), None, 0
    if r.take(1):
        band, offset = r.take(4), r.take(2)
        r.take(4)
    if r.take(2) == 0:
        r.take(2)
    if updown == 0:  # augmented
        r.take(26)
        if r.take(2) == 1:
            r.take(11)
        r.take(4)
        for _ in range(2):
            if r.take(1):
                r.take(16)
        r.take(1)
    return carrier, band, offset


def _without_fill(bits: list[int], filled: int) -> list[int]:
    if not filled:
        return bits
    end = len(bits)
    while end and not bits[end - 1]:
        end -= 1
    return bits[: max(0, end - 1)]


@dataclass
class _Pending:
    bits: list[int]
    slot: int  # when its timeslot was last read


class Assembler:
    """Finds the network broadcast in the signalling blocks of a carrier, in time order."""

    longest = MAX_SDU_BITS
    patience = FRAME_SLOTS  # slots from one piece of a message to the next

    def __init__(self):
        self.pending: dict[int, _Pending] = {}  # by timeslot
        self.granted: Counter = Counter()  # carriers the cell sent radios to

    def push(self, tn: int, slot: int, block: Iterable[int] | None) -> list[Broadcast]:
        """One decoded block (None: unreadable) of timeslot tn, `slot` slots after the start."""
        return [b for b in map(read_sdu, self.sdus(tn, slot, block)) if b]

    def sdus(self, tn: int, slot: int, block: Iterable[int] | None) -> list[list[int]]:
        """The messages that end in this block, as the MAC layer carried them."""
        if had := self.pending.get(tn):
            if block is None or slot - had.slot > self.patience:
                del self.pending[tn]  # a piece is missing
            had.slot = slot
        if block is None:
            return []
        try:
            return self._block(tn, slot, [int(b) for b in block])
        except ValueError:  # shorter than its fields
            return []

    def _wanted(self, to: int, r: Reader) -> bool:
        """Whether a clear message is to be opened. The reader stands at its address."""
        return to in _SSI_TYPES and r.take(24) == EVERYBODY

    def _block(self, tn: int, slot: int, bits: list[int]) -> list[list[int]]:
        out: list[list[int]] = []
        pos = 0
        while len(bits) - pos >= 16:
            r = Reader(bits[pos:])
            kind = r.take(2)
            if kind == 0:
                length, body, filled = self._resource(r)
                if length == START:
                    self.pending.pop(tn, None)
                    if body is not None:
                        self.pending[tn] = _Pending(_without_fill(body, filled), slot)
                if not 0 < length < HALF:
                    break
                if body is not None:
                    keep = len(body) - (len(bits) - pos - length * 8)
                    out.append(_without_fill(body[:keep], filled))
            elif kind == 1:
                length = self._fragment(r, tn, bits[pos:], out)
                if not length:
                    break
            else:
                break  # SYSINFO and the like fill the block
            pos += length * 8
        return out

    def _resource(self, r: Reader) -> tuple[int, list[int] | None, int]:
        """(length, the rest of the block if the PDU is clear and wanted, fill bits)."""
        filled = r.take(1)
        r.take(1)
        encryption = r.take(2)
        r.take(1)
        length, to = r.take(6), r.take(3)
        if to == 0:
            return 0, None, 0  # null PDU: nothing follows
        if encryption:
            return length, None, 0
        after = r.pos + ADDRESS_BITS[to]
        wanted = self._wanted(to, r)
        r.pos = after
        try:
            for width in (4, 8):  # power control, slot grant
                if r.take(1):
                    r.take(width)
            if r.take(1):
                self.granted[read_allocation(r)] += 1
        except ValueError:  # shorter than its fields: the next PDU may be whole
            return length, None, 0
        return length, [int(b) for b in r.bits[r.pos :]] if wanted else None, filled

    def _fragment(self, r: Reader, tn: int, bits: list[int], out: list[list[int]]) -> int:
        """Take a fragment in; its length in octets, or 0 when it fills the block."""
        last, filled = r.take(1), r.take(1)
        had = self.pending.get(tn)
        length = 0
        if last:
            r.take(1)
            length = r.take(6)
            if had:
                if r.take(1):
                    r.take(8)
                if r.take(1):
                    self.granted[read_allocation(r)] += 1
        if had:
            had.bits += _without_fill(bits[r.pos : length * 8 or None], filled)
            if last or len(had.bits) > self.longest:
                del self.pending[tn]
                if last:
                    out.append(had.bits)
        return length

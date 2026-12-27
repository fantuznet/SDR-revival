"""Made-up text messages on DMR, as bursts for sdrdsp.dmr.synth. The addresses are random."""

from __future__ import annotations

import numpy as np

from ..dmr import coding, link
from . import dmrdata as d

_BLOCK_BYTES = {d.HALF_RATE: 12, d.THREE_QUARTERS: 18, d.FULL_RATE: 24}
_BLOCK_MASK = {d.HALF_RATE: 0x0F0, d.THREE_QUARTERS: 0x1FF, d.FULL_RATE: 0x10F}
Bursts = list[tuple[int, np.ndarray]]  # data type and 196 bits


def _bits(data: bytes) -> np.ndarray:
    return np.unpackbits(np.frombuffer(data, np.uint8))


def crc9(bits) -> int:
    crc = 0
    for b in bits:
        crc = (crc << 1 ^ (0x59 if crc >> 8 ^ int(b) else 0)) & 0x1FF
    return crc ^ 0x1FF


def motorola(text: str, address: bytes = b"", more: bytes = b"\x82\x04") -> bytes:
    """Motorola's text service: length, kind, address, more headers, line end, text."""
    body = bytes([0xE0 if more else 0x60, len(address)]) + address + more
    body += ("\r\n" + text).encode("utf-16-le")
    return len(body).to_bytes(2, "big") + body


def vertex(text: str) -> bytes:
    return bytes([len(text), 0, 2, 0, 0, 0, 0, 0, 0]) + text.encode("utf-16-be")


def packet(port: int, data: bytes, seed: int = 1) -> bytes:
    """A UDP packet between two random addresses."""
    r = np.random.default_rng(seed)
    head = bytearray(b"\x45\0" + (28 + len(data)).to_bytes(2, "big") + r.bytes(2) + b"\0\0\x40\x11")
    head += b"\0\0" + b"\x0c" + r.bytes(3) + b"\x0c" + r.bytes(3)
    added = sum(int.from_bytes(head[i : i + 2], "big") for i in range(0, 20, 2))
    while added >> 16:
        added = (added & 0xFFFF) + (added >> 16)
    head[10:12] = (added ^ 0xFFFF).to_bytes(2, "big")
    ports = port.to_bytes(2, "big") * 2
    return bytes(head) + ports + (8 + len(data)).to_bytes(2, "big") + b"\0\0" + data


def _header(seed: int, *fields: tuple[int, int]) -> tuple[int, np.ndarray]:
    """Fields before the addresses (16 bits) and after them (16 bits)."""
    bits = np.concatenate([coding.int_bits(value, n) for value, n in fields])
    addresses = np.random.default_rng(seed).integers(0, 2, 48).astype(np.uint8)
    info = np.concatenate([bits[:16], addresses, bits[16:]])
    whole = np.concatenate([info, coding.crc16(info, "data")])
    return link.DATA_HEADER, coding.bptc_encode(whole)


def second_header(seed: int = 1) -> tuple[int, np.ndarray]:
    """What announces an encrypted message. The key's number and the rest are random."""
    info = np.random.default_rng(seed).integers(0, 2, 80).astype(np.uint8)
    info[:16] = coding.int_bits(0x4F10, 16)
    whole = np.concatenate([info, coding.crc16(info, "data")])
    return link.DATA_HEADER, coding.bptc_encode(whole)


def _blocks(data: bytes, kind: int, confirmed: bool) -> Bursts:
    out = []
    size = _BLOCK_BYTES[kind] - 2 * confirmed
    for number, at in enumerate(range(0, len(data), size)):
        bits = _bits(data[at : at + size])
        if confirmed:
            serial = coding.int_bits(number % 128, 7)
            check = crc9([*bits, *serial]) ^ _BLOCK_MASK[kind]
            bits = np.concatenate([serial, coding.int_bits(check, 9), bits])
        if kind == d.HALF_RATE:
            sent = coding.bptc_encode(bits)
        elif kind == d.THREE_QUARTERS:
            sent = d.trellis_encode(bits)
        else:
            sent = np.concatenate([bits[:96], np.zeros(4, np.uint8), bits[96:]])
        out.append((kind, sent))
    return out


def _filled(data: bytes, kind: int, confirmed: bool) -> tuple[bytes, int]:
    """The message with its filling and its checksum, and how many octets fill it."""
    size = _BLOCK_BYTES[kind] - 2 * confirmed
    fill = -(len(data) + 4) % size
    data += bytes(fill)
    return data + d.crc32(data), fill


def message(
    data: bytes,
    kind: int = d.HALF_RATE,
    confirmed: bool = False,
    holds: int = d._IP,
    encrypted: bool = False,
    seed: int = 1,
) -> Bursts:
    """A packet as the radios send it. `encrypted` announces it, and `data` stays as given."""
    whole, fill = _filled(data, kind, confirmed)
    blocks = _blocks(whole, kind, confirmed)
    form = d._CONFIRMED if confirmed else d._UNCONFIRMED
    head = _header(
        seed, (0, 1), (confirmed, 1), (0, 1), (fill >> 4, 1), (form, 4), (holds, 4), (fill & 15, 4),
        (1, 1), (len(blocks) + encrypted, 7), (0, 4), (8 * confirmed, 4),
    )  # fmt: skip
    return [head, *([second_header(seed)] if encrypted else []), *blocks]


def short_data(data: bytes, alphabet: int, kind: int = d.HALF_RATE, seed: int = 1) -> Bursts:
    """The standard's short data, which names its alphabet in the header."""
    whole, fill = _filled(data, kind, False)
    blocks = _blocks(whole, kind, False)
    n = len(blocks)
    head = _header(
        seed, (0, 2), (n >> 4, 2), (d._DEFINED, 4), (d._SHORT_DATA, 4), (n & 15, 4),
        (alphabet, 6), (0, 1), (1, 1), (8 * fill, 8),
    )  # fmt: skip
    return [head, *blocks]


def short_message(
    bits: np.ndarray, alphabet: int, protected: bool = False, seed: int = 1
) -> Bursts:
    """The message service of a trunked network's control channel: at most 368 bits."""
    count = -(-(len(bits) + 16) // 96)
    fill = 96 * count - 16 - len(bits)
    if count > 4:
        raise ValueError("a short message has at most four blocks")
    info = np.concatenate([bits, np.zeros(fill, np.uint8)]).astype(np.uint8)
    whole = np.concatenate([info, coding.crc16(info, "mbc-last")])
    head = _header(
        seed, (0, 4), (d._UDT, 4), (0, 4), (alphabet, 4),
        (fill // 4, 5), (0, 1), (count - 1, 2), (0, 1), (protected, 1), (26, 6),
    )  # fmt: skip
    return [head, *((d.HALF_RATE, coding.bptc_encode(b)) for b in whole.reshape(-1, 96))]

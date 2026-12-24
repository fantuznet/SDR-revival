"""What a DMR burst says about the network, never about the people using it.

ETSI TS 102 361-1 (bursts, sync, slot types), -2 (link control) and -4
(Tier III trunking). The parsers take decoded, checked blocks and return the
fields that describe a network: system identity, the kind of signalling, the
manufacturer, whether a call is flagged as encrypted. The blocks also hold
radio and talkgroup addresses, talker aliases and positions. Those bits are
dropped here and appear in no result.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .coding import bits_int, int_bits

# Data sync per transmitter. Each voice sync is the same pattern, inverted.
SYNC_WORDS = {
    "repeater": 0xDFF57D75DF5D,
    "mobile": 0xD5D7F77FD757,
    "direct-1": 0xF7FDD5DDFD55,
    "direct-2": 0xD7557F5FF7F5,
}
MODES = {
    "repeater": "repeater or base station",
    "mobile": "mobile radio or simplex",
    "direct-1": "direct mode, slot 1",
    "direct-2": "direct mode, slot 2",
}
# Dibit 01 is +3 and 11 is -3, so the first bit of each pair is the sign.
SYNC = {
    name: np.array([1.0 - 2 * (word >> i & 1) for i in range(47, 0, -2)])
    for name, word in SYNC_WORDS.items()
}

PI, VOICE_HEADER, TERMINATOR, CSBK, MBC, MBC_NEXT, DATA_HEADER = range(7)
IDLE = 9
# Slot type -> what the slot is used for.
USE = dict.fromkeys((PI, VOICE_HEADER, TERMINATOR), "voice")
USE |= dict.fromkeys((CSBK, MBC, MBC_NEXT), "control")
USE |= dict.fromkeys((DATA_HEADER, 7, 8, 10, 11), "data")
USE |= {IDLE: "idle"}

# Manufacturer feature set IDs assigned by ETSI.
MANUFACTURERS = {
    0x04: "Flyde Micro",
    0x05: "PROD-EL",
    0x06: "Trident Micro Systems",
    0x07: "RADIODATA",
    0x08: "Hytera",
    0x09: "ASELSAN",
    0x0A: "Kirisun",
    0x0B: "DMR Association",
    0x10: "Motorola",
    0x13: "EMC",
    0x1C: "EMC",
    0x20: "JVCKENWOOD",
    0x33: "Radio Activity",
    0x3C: "Radio Activity",
    0x58: "Tait",
    0x68: "Hytera",
    0x77: "Vertex Standard",
}

ALOHA, BROADCAST = 25, 40
_CONTROL = {ALOHA: "aloha", BROADCAST: "announcement", 61: "preamble"}
_CONTROL |= dict.fromkeys(range(48, 56), "channel grant")

SYS_PARMS, PAYLOAD_PARMS = 2, 3  # Short LC opcodes that carry the system identity


def manufacturer(fid: int) -> str | None:
    """Name behind a feature set ID; None for the standard's own (0)."""
    return MANUFACTURERS.get(fid, f"feature set 0x{fid:02X}") if fid else None


@dataclass(frozen=True)
class SystemCode:
    """Tier III system identity (TS 102 361-4, 7.2.6): network size, network, site."""

    model: int
    net: int
    site: int

    NAMES = ("tiny", "small", "large", "huge")
    NET_BITS = (9, 7, 4, 2)

    def __post_init__(self):
        n = self.NET_BITS[self.model]
        if not (0 <= self.net < 1 << n and 0 <= self.site < 1 << (12 - n)):
            raise ValueError(
                f"a {self.NAMES[self.model]} network has NET 0-{(1 << n) - 1} "
                f"and SITE 0-{(1 << (12 - n)) - 1}"
            )

    @classmethod
    def parse(cls, bits) -> SystemCode:
        model = bits_int(bits[:2])
        n = 2 + cls.NET_BITS[model]
        return cls(model, bits_int(bits[2:n]), bits_int(bits[n:14]))

    def bits(self) -> np.ndarray:
        n = self.NET_BITS[self.model]
        return int_bits(self.model << 12 | self.net << (12 - n) | self.site, 14)

    def describe(self) -> dict:
        return {"model": self.NAMES[self.model], "net": self.net, "site": self.site}


def parse_csbk(block: np.ndarray) -> dict:
    """Kind, manufacturer and system identity of one control block. No addresses."""
    opcode, fid = bits_int(block[2:8]), bits_int(block[8:16])
    out = {"kind": _CONTROL.get(opcode, "other") if fid == 0 else "manufacturer", "fid": fid}
    if fid == 0 and opcode in (ALOHA, BROADCAST):
        out["system"] = SystemCode.parse(block[40:54])
    return out


def parse_short_lc(info: np.ndarray) -> dict:
    """Opcode and, on Tier III, the system identity. Activity hashes are dropped."""
    opcode = bits_int(info[:4])
    out = {"opcode": opcode}
    if opcode in (SYS_PARMS, PAYLOAD_PARMS):
        out["system"] = SystemCode.parse(info[4:18])
    return out


def parse_lc(lc: np.ndarray) -> dict | None:
    """Privacy flag and manufacturer of a voice call's link control.

    Only group (0) and individual (3) calls have service options; talker
    alias and position blocks return None.
    """
    if bits_int(lc[2:8]) not in (0, 3):
        return None
    return {"privacy": bool(lc[17]), "fid": bits_int(lc[8:16])}


def parse_pi(block: np.ndarray) -> dict:
    """Algorithm identifier of a privacy header. Key number and vector are dropped."""
    return {"algorithm": f"0x{bits_int(block[:8]):02X}", "fid": bits_int(block[8:16])}

"""What a DMR burst says about the network, never about the people using it.

ETSI TS 102 361-1 (bursts, sync, slot types), -2 (link control) and -4
(Tier III trunking). The parsers take decoded, checked blocks and return the
fields that describe a network: system identity, neighbour sites and channel
numbers, the channel and time slot a grant sends radios to, the kind of
signalling, the manufacturer, whether a call is flagged as encrypted. The
blocks also hold radio and talkgroup addresses, talker aliases and positions.
The network parsers drop those and return none of them. One source radio address
is read back only by ``source_address`` below, for the gated coverage view alone
(behind the test-mode permit, clear DMR only); a plain network watch never calls
it, so its results stay free of addresses.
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
GRANTS = range(48, 56)
_CONTROL |= dict.fromkeys(GRANTS, "channel grant")

SYS_PARMS, PAYLOAD_PARMS = 2, 3  # Short LC opcodes that carry the system identity

# Announcement types (TS 102 361-4, 7.2.19) that describe other sites and channels.
CONTROL_CHANNELS, VOTE_NOW, CHANNEL_FREQUENCY, ADJACENT_SITE = 0, 2, 5, 6
FOLLOWS = 0xFFF  # channel number: the frequency comes in a second block

# Vendor trunking systems by feature set and opcode. dsd-fme and SDRTrunk, two
# independent decoders, read these the same way. The blocks' content is not parsed.
TRUNKING = {
    (0x10, 0x3B): "Capacity Plus",  # neighbour sites
    (0x10, 0x3E): "Capacity Plus",  # site status
    (0x06, 0x01): "Connect Plus",  # neighbour sites
    (0x06, 0x03): "Connect Plus",  # channel grants and releases
    (0x06, 0x06): "Connect Plus",
    (0x06, 0x0C): "Connect Plus",
    (0x68, 0x0A): "XPT",  # site status
}
SHORT_LC_TRUNKING = {8: "XPT", 9: "Connect Plus", 10: "Connect Plus"}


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


@dataclass(frozen=True)
class Neighbour:
    """A site that this one tells its radios about."""

    system: SystemCode
    channel: int | None  # number of its control channel in the network's plan
    online: bool | None  # connected to the rest of the network; None: not said


@dataclass(frozen=True)
class ControlChannel:
    """One of a site's own control channels, as the site announces it."""

    channel: int
    colour_code: int
    active: bool  # False: the site takes it out of use


def parse_csbk(block: np.ndarray) -> dict:
    """What one control block says about the network. No addresses.

    Works for the header of a two-block message too: the layout is the same.
    """
    opcode, fid = bits_int(block[2:8]), bits_int(block[8:16])
    out = {
        "kind": _CONTROL.get(opcode, "other") if fid == 0 else "manufacturer",
        "fid": fid,
        "trunking": TRUNKING.get((fid, opcode)),
    }
    if fid == 0 and opcode in GRANTS:
        channel = bits_int(block[16:28])  # who is sent there follows, and stays unread
        out["granted"] = channel if 0 < channel < FOLLOWS else None
        out["slot"] = 1 + int(block[28])
        if channel == FOLLOWS:
            out["channel_follows"] = True
    if fid == 0 and opcode in (ALOHA, BROADCAST):
        out["system"] = SystemCode.parse(block[40:54])
    if fid == 0 and opcode == BROADCAST:
        kind = bits_int(block[16:21])
        if kind in (VOTE_NOW, ADJACENT_SITE):
            channel = bits_int(block[68:80])
            out["neighbour"] = Neighbour(
                SystemCode.parse(block[21:35]),
                channel if 0 < channel < FOLLOWS else None,
                bool(block[57]) if block[56] else None,
            )
            if channel == FOLLOWS:
                out["channel_follows"] = True
        elif kind == CHANNEL_FREQUENCY:
            out["channel_follows"] = True
        elif kind == CONTROL_CHANNELS:
            both = (block[56:68], block[25:29], block[33]), (block[68:80], block[29:33], block[34])
            out["control_channels"] = [
                ControlChannel(bits_int(number), bits_int(colour), not withdrawn)
                for number, colour, withdrawn in both
                if 0 < bits_int(number) < FOLLOWS
            ]
    return out


def parse_channel(block: np.ndarray) -> tuple[int, int, int] | None:
    """(channel number, downlink Hz, uplink Hz) from the second block of an announcement
    or a grant: the same layout in both, without an address.

    None for a longer message or a layout the standard does not define.
    """
    channel = bits_int(block[22:34])
    up, down = (
        (bits_int(block[at : at + 10]), bits_int(block[at + 10 : at + 23])) for at in (34, 57)
    )
    fits = all(mhz and step < 8_000 for mhz, step in (up, down))
    if not block[0] or bits_int(block[16:20]) or not 0 < channel < FOLLOWS or not fits:
        return None
    return channel, *(mhz * 1_000_000 + step * 125 for mhz, step in (down, up))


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


# --- For the gated coverage view only ----------------------------------------
# What the network parsers above deliberately drop. This is read ONLY by the
# gated coverage reader (sdrbox/digicoverage.py), behind the time-limited
# test-mode permit, for a clear DMR call -- never by a plain network watch,
# which still sees no address, and never for an encrypted call (the caller
# checks that with parse_lc) or the Polycom band (the permit never covers it).

FULL_LC_BITS = 72


def source_address(lc: np.ndarray) -> int | None:
    """The transmitting radio's ID from a voice full link control, or None.

    TS 102 361-2: a group (FLCO 0) or individual (FLCO 3) voice full LC ends with
    the target address (24 bits) then the source address (24 bits). A talker-alias
    or position LC carries no call source and returns None. This reads the layout
    only; the caller must already hold a test-mode permit for the channel and must
    have checked the call is not encrypted.
    """
    if len(lc) < FULL_LC_BITS or bits_int(lc[2:8]) not in (0, 3):
        return None
    return bits_int(lc[48:72])

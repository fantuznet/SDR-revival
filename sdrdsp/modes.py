"""Mode S / ADS-B pieces for clock calibration: CRC, positions, Beast frames.

Just enough to use aircraft as free, moving reference transmitters: check a
1090 MHz extended squitter (DF17), read the aircraft's address, altitude and
CPR-encoded position, and turn even/odd position pairs into latitude and
longitude. readsb (scripts/06-adsb.sh) does the demodulation and serves
every frame with a 12 MHz arrival timestamp in the Beast format on port
30005; this module reads that stream.

The CPR maths follows the public ICAO Annex 10 / DO-260 description (see
"The 1090 MHz Riddle" by Junzi Sun). Encoding is here too, for tests and
the simulator.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

NZ = 15
CPR_SCALE = 1 << 17
AIR, GROUND = 360, 90  # degrees that the zones of a position in flight and on the ground divide
BEAST_ESC = 0x1A
BEAST_TICKS = 12e6  # Beast/MLAT timestamp clock (Hz)
FT = 0.3048
_POLY = 0x1FFF409


# ---------------------------------------------------------------------- CRC


def crc24(data: bytes) -> int:
    """Mode S parity of `data` (all bits before the 24 parity bits)."""
    reg = 0
    for byte in data:
        reg ^= byte << 16
        for _ in range(8):
            reg <<= 1
            if reg & 0x1000000:
                reg ^= _POLY
    return reg & 0xFFFFFF


def crc_ok(msg: bytes) -> bool:
    """True for a DF17/18 frame whose parity matches (no address overlay)."""
    return len(msg) == 14 and crc24(msg[:11]) == int.from_bytes(msg[11:], "big")


# --------------------------------------------------------------------- fields


def df(msg: bytes) -> int:
    return msg[0] >> 3


def icao(msg: bytes) -> str:
    return msg[1:4].hex().upper()


def typecode(msg: bytes) -> int:
    return msg[4] >> 3


def is_airborne_position(msg: bytes) -> bool:
    return len(msg) == 14 and df(msg) in (17, 18) and 9 <= typecode(msg) <= 18


def altitude_ft(msg: bytes) -> int | None:
    """Barometric altitude of an airborne position frame (25 ft steps only)."""
    me = int.from_bytes(msg[4:11], "big")
    alt = (me >> 36) & 0xFFF
    if not alt & 0x10:  # Q bit clear: Gillham (100 ft) code, rare; not decoded
        return None
    n = ((alt & 0xFE0) >> 1) | (alt & 0xF)
    return n * 25 - 1000


@dataclass(frozen=True)
class Cpr:
    odd: int  # 0 even, 1 odd
    lat: int  # 17-bit encoded latitude
    lon: int


def cpr(msg: bytes) -> Cpr:
    me = int.from_bytes(msg[4:11], "big")
    return Cpr((me >> 34) & 1, (me >> 17) & 0x1FFFF, me & 0x1FFFF)


# ----------------------------------------------------------------------- CPR


def nl(lat: float) -> int:
    """Number of longitude zones at this latitude."""
    lat = abs(lat)
    if lat < 1e-9:
        return 59
    if abs(lat - 87) < 1e-9:
        return 2
    if lat > 87:
        return 1
    a = 1 - math.cos(math.pi / (2 * NZ))
    b = math.cos(math.pi / 180 * lat) ** 2
    return math.floor(2 * math.pi / math.acos(1 - a / b))


def _mod(a: float, b: float) -> float:
    return a - b * math.floor(a / b)


def cpr_global(even: Cpr, odd: Cpr, newest_odd: bool) -> tuple[float, float] | None:
    """Position from an even and an odd frame (sent < 10 s apart), or None."""
    lat0, lat1 = even.lat / CPR_SCALE, odd.lat / CPR_SCALE
    lon0, lon1 = even.lon / CPR_SCALE, odd.lon / CPR_SCALE
    dlat0, dlat1 = 360 / 60, 360 / 59
    j = math.floor(59 * lat0 - 60 * lat1 + 0.5)
    rlat0 = dlat0 * (_mod(j, 60) + lat0)
    rlat1 = dlat1 * (_mod(j, 59) + lat1)
    if rlat0 >= 270:
        rlat0 -= 360
    if rlat1 >= 270:
        rlat1 -= 360
    if nl(rlat0) != nl(rlat1):
        return None  # the two frames straddle a zone boundary
    if newest_odd:
        lat, ni = rlat1, max(nl(rlat1) - 1, 1)
        m = math.floor(lon0 * (nl(rlat1) - 1) - lon1 * nl(rlat1) + 0.5)
        lon = (360 / ni) * (_mod(m, ni) + lon1)
    else:
        lat, ni = rlat0, max(nl(rlat0), 1)
        m = math.floor(lon0 * (nl(rlat0) - 1) - lon1 * nl(rlat0) + 0.5)
        lon = (360 / ni) * (_mod(m, ni) + lon0)
    if lon >= 180:
        lon -= 360
    return lat, lon


def cpr_local(c: Cpr, ref_lat: float, ref_lon: float, span: int = AIR) -> tuple[float, float]:
    """Position from one frame and a reference near it: within 180 NM (333 km) in flight,
    45 NM (83 km) with the finer zones of the ground (`span` GROUND). A place further
    away comes out one zone off, and nothing in the frame says so."""
    i = c.odd
    yz, xz = c.lat / CPR_SCALE, c.lon / CPR_SCALE
    dlat = span / (60 - i)
    j = math.floor(ref_lat / dlat) + math.floor(0.5 + _mod(ref_lat, dlat) / dlat - yz)
    lat = dlat * (j + yz)
    dlon = span / max(nl(lat) - i, 1)
    m = math.floor(ref_lon / dlon) + math.floor(0.5 + _mod(ref_lon, dlon) / dlon - xz)
    return lat, dlon * (m + xz)


def cpr_encode(lat: float, lon: float, odd: int, span: int = AIR) -> Cpr:
    dlat = span / (60 - odd)
    yz = math.floor(CPR_SCALE * _mod(lat, dlat) / dlat + 0.5)
    rlat = dlat * (yz / CPR_SCALE + math.floor(lat / dlat))
    dlon = span / max(nl(rlat) - odd, 1)
    xz = math.floor(CPR_SCALE * _mod(lon, dlon) / dlon + 0.5)
    return Cpr(odd, yz % CPR_SCALE, xz % CPR_SCALE)


def encode_position(address: int, lat: float, lon: float, alt_ft: float, odd: int) -> bytes:
    """A DF17 airborne position frame (type code 11) with valid parity."""
    n = max(0, round((alt_ft + 1000) / 25))
    alt = ((n & 0x7F0) << 1) | 0x10 | (n & 0xF)
    c = cpr_encode(lat, lon, odd)
    return squitter(address, (11 << 51) | (alt << 36) | (c.odd << 34) | (c.lat << 17) | c.lon)


def squitter(address: int, me: int) -> bytes:
    """A DF17 frame with these 56 bits and valid parity."""
    head = bytes([(17 << 3) | 5]) + address.to_bytes(3, "big") + me.to_bytes(7, "big")
    return head + crc24(head).to_bytes(3, "big")


class Tracker:
    """Positions per aircraft from successive frames (global, then local decode)."""

    def __init__(self, max_pair_s: float = 10.0):
        self.max_pair_s = max_pair_s
        self._last: dict[str, dict] = {}

    def update(self, msg: bytes, t: float) -> tuple[float, float] | None:
        """Position of the aircraft when it sent `msg` at time t (s), or None."""
        a = icao(msg)
        c = cpr(msg)
        st = self._last.setdefault(a, {"frames": [None, None], "pos": None, "t": None})
        st["frames"][c.odd] = (c, t)
        pos = None
        if st["pos"] is not None and t - st["t"] < 30:
            pos = cpr_local(c, *st["pos"])
            # A local decode far from the last position means a bad reference.
            if abs(pos[0] - st["pos"][0]) > 1 or abs(pos[1] - st["pos"][1]) > 1.5:
                pos = None
        if pos is None:
            ev, od = st["frames"]
            if ev and od and abs(ev[1] - od[1]) < self.max_pair_s:
                pos = cpr_global(ev[0], od[0], newest_odd=c.odd == 1)
        if pos is not None:
            st["pos"], st["t"] = pos, t
        return pos


# --------------------------------------------------------------------- Beast


@dataclass
class BeastFrame:
    ticks: int  # 12 MHz arrival counter of the receiver
    signal: int
    msg: bytes

    @property
    def seconds(self) -> float:
        return self.ticks / BEAST_TICKS


_LENGTHS = {0x31: 2, 0x32: 7, 0x33: 14}


def beast_encode(frame: BeastFrame) -> bytes:
    kind = {2: 0x31, 7: 0x32, 14: 0x33}[len(frame.msg)]
    body = frame.ticks.to_bytes(6, "big") + bytes([frame.signal]) + frame.msg
    return bytes([BEAST_ESC, kind]) + body.replace(b"\x1a", b"\x1a\x1a")


class BeastDecoder:
    """Feed bytes as they come off the socket; get whole frames back."""

    def __init__(self):
        self._buf = bytearray()

    def feed(self, data: bytes) -> list[BeastFrame]:
        self._buf += data
        out = []
        buf = self._buf
        i = 0
        while True:
            start = buf.find(BEAST_ESC, i)
            if start < 0 or start + 2 > len(buf):
                i = len(buf) if start < 0 else start
                break
            kind = buf[start + 1]
            if kind not in _LENGTHS:
                i = start + 1  # an escaped 0x1a or junk: resync
                continue
            need = 7 + _LENGTHS[kind]
            body = bytearray()
            j = start + 2
            while len(body) < need and j < len(buf):
                b = buf[j]
                if b == BEAST_ESC:
                    if j + 1 >= len(buf):
                        break
                    if buf[j + 1] != BEAST_ESC:
                        body = None  # unescaped 0x1a: a new frame starts here
                        break
                    j += 1
                body.append(b)
                j += 1
            if body is None:
                i = j
                continue
            if len(body) < need:
                i = start
                break
            out.append(BeastFrame(int.from_bytes(body[:6], "big"), body[6], bytes(body[7:need])))
            i = j
        del buf[:i]
        return out

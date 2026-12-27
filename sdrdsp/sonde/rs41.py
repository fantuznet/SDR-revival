"""The Vaisala RS41 frame: what one balloon says each second.

A frame has 320 bytes (518 with an extra instrument such as an ozone sensor):
8 bytes of header, 48 check bytes of two interleaved Reed-Solomon words, one
byte for the length, then blocks. A block is its type, its length, the data and
a CRC-16. Calibration values travel 16 bytes per frame, so a full set takes 51
seconds.

The format is not published by the maker. It was worked out by others, and this
module follows what they wrote down: bazjo's description
(https://github.com/bazjo/RS41_Decoding) and rs1729's decoder
(https://github.com/rs1729/RS). The military variant RS41-SGM encrypts its
position and measurements. Such a sonde is reported by its serial number and as
encrypted, and nothing here tries to open it.
"""

from __future__ import annotations

import binascii
import math
import re
import struct
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from .. import geo
from . import reedsolomon
from .flight import MAX_TRACK as MAX_TRACK
from .flight import describe, weather

FRAME, EXTENDED = 320, 518
HEADER = bytes.fromhex("8635F44093DF1A60")  # after descrambling
MASK = bytes.fromhex(
    "96833E51B1490898" "3205590EF944C626" "2160C2EA795D6DA1" "5469470CDCE85CF1"
    "F776827F0799A22C" "937C3063F5102E61" "D0BCB4B606AAF423" "786E3BAEBF7B4CC1"
)  # fmt: skip
CHECKS_AT, LENGTH_AT, BLOCKS_AT = 8, 56, 57
SHORT, LONG = 0x0F, 0xF0  # the length byte

STATUS, MEASURED, MEASURED_SHORT = 0x79, 0x7A, 0x7F
GPS_INFO, GPS_POSITION, ENCRYPTED, EMPTY = 0x7C, 0x7B, 0x80, 0x76
POSITION_TIME, SATELLITES = 0x82, 0x83  # firmware since about 2023
SIZES = {STATUS: 40, MEASURED: 42, MEASURED_SHORT: 27, GPS_INFO: 30, GPS_POSITION: 21,
         ENCRYPTED: 167, POSITION_TIME: 38, SATELLITES: 41}  # fmt: skip

PAGES = 51  # of 16 calibration bytes
MAX_REMEMBERED = 32  # sondes whose calibration a long watch keeps

GPS_EPOCH = 315_964_800  # 1980-01-06 in Unix time
LEAP_S = 18  # GPS is ahead of UTC by this much since 2017
SERIAL = re.compile(rb"[A-Z0-9]{8}")


def crc16(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


def scramble(data: bytes) -> bytes:
    """Whitening: the same XOR takes it on and off."""
    return bytes(b ^ MASK[i % len(MASK)] for i, b in enumerate(data))


def _words(frame: bytes) -> tuple[np.ndarray, int]:
    """The two interleaved Reed-Solomon words, and how much of a message is used."""
    raw = np.frombuffer(frame, np.uint8)
    body = np.zeros(2 * reedsolomon.K, np.uint8)
    body[: len(raw) - LENGTH_AT] = raw[LENGTH_AT:]
    checks = raw[CHECKS_AT:LENGTH_AT].reshape(2, reedsolomon.CHECKS)
    return np.hstack([checks, body.reshape(-1, 2).T]), (len(raw) - LENGTH_AT) // 2


def protect(frame: bytes) -> bytes:
    """Fill in the check bytes of a frame."""
    words, _ = _words(frame)
    checks = b"".join(
        reedsolomon.encode(w[reedsolomon.CHECKS :])[: reedsolomon.CHECKS].tobytes() for w in words
    )
    return frame[:CHECKS_AT] + checks + frame[LENGTH_AT:]


def correct(frame: bytes) -> tuple[bytes, int | None]:
    """The repaired frame and the number of repaired bytes, or the frame as it was and None."""
    words, used = _words(frame)
    fixed, repaired = [], 0
    for word in words:
        good, count = reedsolomon.correct(word)
        # Bytes past the end of a short frame are known to be zero. A repair there is a wrong one.
        if count is None or good[reedsolomon.CHECKS + used :].any():
            return frame, None
        fixed.append(good)
        repaired += count
    both = np.stack(fixed)
    checks = both[:, : reedsolomon.CHECKS].tobytes()
    body = both[:, reedsolomon.CHECKS :].T.tobytes()[: len(frame) - LENGTH_AT]
    return frame[:CHECKS_AT] + checks + body, repaired


def blocks(frame: bytes) -> dict[int, bytes]:
    """{type: data} of the known blocks with a good checksum.

    Every place is tried, so a block is found behind a damaged one too. Type,
    length and CRC-16 together make a match by chance one in four billion.
    """
    found: dict[int, bytes] = {}
    at = BLOCKS_AT
    while at + 4 <= len(frame):
        kind, size = frame[at], frame[at + 1]
        end = at + 4 + size
        if SIZES.get(kind) == size and end <= len(frame):
            data = frame[at + 2 : end - 2]
            if crc16(data) == int.from_bytes(frame[end - 2 : end], "little"):
                found.setdefault(kind, data)
                at = end
                continue
        at += 1
    return found


@dataclass(frozen=True)
class Frame:
    """What one frame said. None: not sent, damaged or encrypted."""

    serial: str
    number: int
    battery: float
    flying: bool
    descending: bool
    page: int
    page_data: bytes
    encrypted: bool
    repaired: int | None  # bytes; None when the frame was damaged beyond repair
    time: float | None = None
    lat: float | None = None
    lon: float | None = None
    alt: float | None = None  # metres above the ellipsoid
    speed: float | None = None  # m/s over the ground, which is the wind
    heading: float | None = None  # the direction it drifts to
    climb: float | None = None
    satellites: int | None = None
    # Measured value and two references each: air temperature, humidity, temperature of the
    # humidity sensor and, with a pressure sensor, pressure and that sensor's own temperature.
    counts: tuple[int, ...] | None = None
    size: int = FRAME  # bytes

    @property
    def airtime(self) -> float:
        """Seconds from its header to its end, at 4800 bit/s."""
        return 8 * self.size / 4800


def _position(data: bytes) -> dict:
    """Position and speed out of 18 bytes of earth-centred centimetres."""
    x, y, z, vx, vy, vz = struct.unpack("<iiihhh", data[:18])
    xyz = np.array([x, y, z]) / 100
    if not 6.3e6 < np.linalg.norm(xyz) < 6.5e6:
        return {}  # zeros before the first fix
    lat, lon, alt = geo.from_ecef(xyz)
    if not -500 <= alt <= 60_000:
        return {}
    turn = geo.Frame(lat, lon, alt)._r
    east, north, up = (turn @ (np.array([vx, vy, vz]) / 100)).tolist()
    return {
        "lat": lat,
        "lon": lon,
        "alt": alt,
        "speed": math.hypot(east, north),
        "heading": math.degrees(math.atan2(east, north)) % 360,
        "climb": up,
    }


def _gps(found: dict[int, bytes]) -> dict:
    out: dict = {}
    if data := found.get(GPS_POSITION):
        out = _position(data)
        if out:
            out["satellites"] = data[18]
    if data := found.get(GPS_INFO):
        week, ms = struct.unpack("<HI", data[:6])
        if week and ms < 604_800_000:
            out["time"] = GPS_EPOCH + week * 604_800 + ms / 1000 - LEAP_S
    if data := found.get(POSITION_TIME):
        out |= _position(data)
        year, month, day, hour, minute, second, hundredth = struct.unpack("<HBBBBBB", data[18:26])
        try:
            when = datetime(year, month, day, hour, minute, second, tzinfo=UTC)
            out["time"] = when.timestamp() + hundredth / 100
        except ValueError:
            pass  # no date before the first fix
    if (data := found.get(SATELLITES)) and "lat" in out:
        out["satellites"] = sum((b & 15 > 0) + (b >> 4 > 0) for b in data[25:41])
    return out


def read(raw: bytes) -> Frame | None:
    """One received frame, repaired if need be, or None without a readable serial number."""
    for size in (EXTENDED, FRAME):
        if len(raw) < size:
            continue
        frame, repaired = correct(raw[:size])
        if repaired is not None or size == FRAME:
            break
    else:
        return None
    found = blocks(frame)
    status = found.get(STATUS)
    if status is None or not SERIAL.fullmatch(status[2:10]):
        return None
    flags = int.from_bytes(status[13:15], "little")
    measured = found.get(MEASURED) or found.get(MEASURED_SHORT)
    counts = None
    if measured:
        counts = tuple(int.from_bytes(measured[i : i + 3], "little") for i in range(0, 27, 3))
        if len(measured) > 27:
            counts += tuple(int.from_bytes(measured[i : i + 3], "little") for i in range(27, 36, 3))
            counts += struct.unpack_from("<h", measured, 38)
    return Frame(
        serial=status[2:10].decode(),
        number=int.from_bytes(status[:2], "little"),
        battery=status[10] / 10,
        flying=bool(flags & 1),
        descending=bool(flags & 2),
        page=status[23],
        page_data=status[24:40],
        encrypted=ENCRYPTED in found,
        repaired=repaired,
        counts=counts,
        size=size,
        **_gps(found),
    )


# -- a flight: many frames of one sonde ------------------------------------


def _floats(pages: dict[int, bytes], at: int, count: int) -> tuple[float, ...] | None:
    """`count` calibration values at byte `at`, or None while their pages are missing."""
    need = range(at // 16, (at + 4 * count - 1) // 16 + 1)
    if not all(i in pages for i in need):
        return None
    data = b"".join(pages[i] for i in need)
    return struct.unpack_from(f"<{count}f", data, at % 16)


def _platinum(
    counts: tuple[int, ...], pages: dict[int, bytes], curve_at: int, correction_at: int
) -> float | None:
    """Temperature (C) from the resistance of a platinum sensor, or None without calibration."""
    references = _floats(pages, 61, 2)
    curve, correction = _floats(pages, curve_at, 3), _floats(pages, correction_at, 3)
    if references is None or curve is None or correction is None:
        return None
    low, high = references
    measured, at_low, at_high = counts
    if at_high == at_low:
        return None
    gain, offset, slope = correction
    ohms = (low + (measured - at_low) * (high - low) / (at_high - at_low)) * gain
    t = (curve[0] + curve[1] * ohms + curve[2] * ohms**2 + offset) * (1 + slope)
    return t if math.isfinite(t) and -120 < t < 80 else None


def temperature(counts: tuple[int, ...] | None, pages: dict[int, bytes]) -> float | None:
    """Air temperature (C), or None without calibration."""
    return None if counts is None else _platinum(counts[:3], pages, 77, 89)


def pressure(counts: tuple[int, ...] | None, pages: dict[int, bytes]) -> float | None:
    """Air pressure (hPa) from the capacitive sensor of an RS41-SGP, or None without one."""
    table = _floats(pages, 606, 18)
    if counts is None or len(counts) < 13 or table is None:
        return None
    measured, at_low, at_high = counts[9:12]
    if at_high == at_low or measured == at_low:
        return None
    # The polynomial of the pressure (rows) and the sensor's temperature, in the order sent.
    rows = [table[:6], (*table[7:11], 0, 0), (*table[11:15], 0, 0), (*table[15:18], 0, 0, 0)]
    x = table[6] * (at_high - at_low) / (measured - at_low)
    warmth = counts[12] / 100
    p = sum(c * x**j * warmth**k for k, row in enumerate(rows) for j, c in enumerate(row))
    return p if math.isfinite(p) and 0.5 < p < 1200 else None


# The ICAO standard atmosphere: from this height on (m), pressure there (hPa),
# temperature there (K) and its change per metre.
ATMOSPHERE = (
    (32_000, 8.6802, 228.65, 0.0028),
    (20_000, 54.7489, 216.65, 0.001),
    (11_000, 226.321, 216.65, 0.0),
    (-1_000, 1139.29, 294.65, -0.0065),
)


def standard_pressure(alt: float) -> float:
    """Pressure (hPa) at a height in the ICAO standard atmosphere."""
    alt = max(alt, -1_000.0)
    base, p, t, lapse = next(layer for layer in ATMOSPHERE if alt >= layer[0])
    up = alt - base
    if not lapse:
        return p * math.exp(-0.0341632 * up / t)
    return p * (1 + lapse * up / t) ** (-0.0341632 / lapse)


def _saturation(t: float) -> float:
    """Vapour pressure (Pa) over water at saturation (Hyland and Wexler 1983)."""
    k = t + 273.15
    return math.exp(
        -5800.2206 / k + 1.3914993 - 4.8640239e-2 * k + 4.1764768e-5 * k**2
        - 1.4452093e-8 * k**3 + 6.5459673 * math.log(k)
    )  # fmt: skip


def humidity(
    counts: tuple[int, ...] | None,
    pages: dict[int, bytes],
    hpa: float | None = None,
    alt: float | None = None,
) -> float | None:
    """Relative humidity (%) over water at the air temperature.

    The sensor is a capacitor on a warmed plate. Its calibration is a
    polynomial of capacity and plate temperature, with a correction for thin
    air: at the measured pressure, or the usual one at that height.
    """
    if counts is None or (hpa is None and alt is None):
        return None
    air, plate = temperature(counts, pages), _platinum(counts[6:9], pages, 293, 305)
    capacity, scale = _floats(pages, 69, 2), _floats(pages, 117, 2)
    table = _floats(pages, 125, 42)
    thin, thin_t = _floats(pages, 678, 3), _floats(pages, 698, 12)
    measured, at_low, at_high = counts[3:6]
    missing = (air, plate, capacity, scale, table, thin, thin_t)
    if any(v is None for v in missing) or at_high == at_low or not scale[0]:
        return None
    share = (measured - at_low) / (at_high - at_low)
    c = ((capacity[0] + (capacity[1] - capacity[0]) * share) / scale[0] - 1) * scale[1]
    powers = ((plate - 20) / 180) ** np.arange(6)
    bar = (standard_pressure(alt) if hpa is None else hpa) / 1000
    bend = np.array(thin)
    change = bend * (bar / (1 + bend * bar) - c ** np.arange(3) / (1 + bend))
    c -= float(change @ np.array(thin_t).reshape(3, 4) @ powers[:4])
    rh = float(c ** np.arange(7) @ np.array(table).reshape(7, 6) @ powers)
    rh *= _saturation(plate) / _saturation(air)
    return min(max(rh, 0.0), 100.0) if math.isfinite(rh) else None


def _model(frames: list[Frame], pages: dict[int, bytes]) -> str:
    name = pages.get(0x21, b"")[8:] + pages.get(0x22, b"")[:2]
    text = name.split(b"\0")[0].decode("ascii", "replace").strip()
    if re.fullmatch(r"RS41-[A-Z]{2,4}", text):
        return text
    return "RS41-SGM" if frames[-1].encrypted else "RS41"


def _sent_frequency(pages: dict[int, bytes]) -> int | None:
    """What the sonde is set to: 400 MHz and steps of 10 kHz."""
    if 0 not in pages:
        return None
    return 400_000_000 + pages[0][3] * 40_000 + (pages[0][2] >> 6) * 10_000


def flight(frames: Iterable[Frame], memory: dict | None = None) -> dict:
    """What the frames of one sonde say together.

    `memory` keeps the calibration of the last sondes between calls, for a
    watch that sees a few seconds at a time.
    """
    frames = list(frames)
    last = frames[-1]
    memory = {} if memory is None else memory
    pages = memory.pop(last.serial, {})
    memory[last.serial] = pages  # the newest goes to the end
    while len(memory) > MAX_REMEMBERED:
        del memory[next(iter(memory))]
    for f in frames:
        if f.page < PAGES:
            pages[f.page] = f.page_data

    def measured(f: Frame) -> dict:
        hpa = pressure(f.counts, pages)
        rh = humidity(f.counts, pages, hpa, f.alt)
        return weather(temperature(f.counts, pages), rh, hpa)

    told = describe(frames, measured)
    track = told.pop("track")
    return {
        "serial": last.serial,
        "make": "Vaisala",
        "model": _model(frames, pages),
        "encrypted": last.encrypted,
        **told,
        "battery_v": last.battery,
        "sent_frequency_hz": _sent_frequency(pages),
        "frames": len(frames),
        "repaired_bytes": sum(f.repaired or 0 for f in frames),
        "damaged_frames": sum(f.repaired is None for f in frames),
        "track": track,
    }

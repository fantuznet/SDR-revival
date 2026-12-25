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
MAX_TRACK = 200  # points of a flight in the answer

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
    counts: tuple[int, int, int] | None = None  # temperature: measured, two references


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
        counts = tuple(int.from_bytes(measured[i : i + 3], "little") for i in (0, 3, 6))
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


def temperature(counts: tuple[int, int, int] | None, pages: dict[int, bytes]) -> float | None:
    """Air temperature (C) from the resistance of the sensor, or None without calibration."""
    references, curve = _floats(pages, 61, 2), _floats(pages, 77, 6)
    if counts is None or references is None or curve is None:
        return None
    low, high = references
    measured, at_low, at_high = counts
    if at_high == at_low:
        return None
    ohms = (low + (measured - at_low) * (high - low) / (at_high - at_low)) * curve[3]
    t = (curve[0] + curve[1] * ohms + curve[2] * ohms**2 + curve[4]) * (1 + curve[5])
    return t if math.isfinite(t) and -120 < t < 80 else None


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


def _rounded(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def _point(f: Frame, pages: dict[int, bytes]) -> dict:
    return {
        "time": _rounded(f.time, 1),
        "lat": round(f.lat, 5),
        "lon": round(f.lon, 5),
        "alt_m": round(f.alt),
        "climb_ms": round(f.climb, 1),
        "wind_ms": round(f.speed, 1),
        "wind_from_deg": round((f.heading + 180) % 360, 1),
        "temperature_c": _rounded(temperature(f.counts, pages), 1),
    }


def _phase(f: Frame) -> str:
    if abs(f.climb) < 1:
        return "level"
    return "climbing" if f.climb > 0 else "falling"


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
    placed = [f for f in frames if f.lat is not None]
    step = max(1, math.ceil(len(placed) / (MAX_TRACK - 1)))
    kept = placed[::step]
    if placed and kept[-1] is not placed[-1]:
        kept.append(placed[-1])
    track = [_point(f, pages) for f in kept]
    empty = dict.fromkeys(("time", "lat", "lon", "alt_m", "climb_ms", "wind_ms", "wind_from_deg"))
    here = track[-1] if track else {**empty, "temperature_c": None}
    return {
        "serial": last.serial,
        "model": _model(frames, pages),
        "encrypted": last.encrypted,
        **here,
        "phase": _phase(placed[-1]) if placed else None,
        "satellites": placed[-1].satellites if placed else None,
        "battery_v": last.battery,
        "sent_frequency_hz": _sent_frequency(pages),
        "frames": len(frames),
        "repaired_bytes": sum(f.repaired or 0 for f in frames),
        "damaged_frames": sum(f.repaired is None for f in frames),
        "track": track,
    }

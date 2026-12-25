"""Made-up RS41 balloons: frames and signals for the tests and the self-test. Never transmitted."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import numpy as np

from .. import geo
from . import rs41
from .receiver import BIT_RATE

BASE_RATE = 48_000
DEVIATION_HZ = 1_900
PREAMBLE = b"\x55" * 40  # alternating bits
MAX_SAMPLES = 40_000_000

# Calibration as sondes send it: two reference resistors, the platinum curve, a correction.
REFERENCES = (750.0, 1100.0)
CURVE = (-243.9108, 0.187654, 8.2e-06, 1.279928, -0.063965678, 0.0038336662)
AT_LOW, AT_HIGH = 131_114, 190_364  # counts of the two references


@dataclass(frozen=True)
class Balloon:
    serial: str = "S1234567"
    lat: float = 46.7
    lon: float = 7.2
    alt: float = 12_000.0
    east_ms: float = 8.0
    north_ms: float = 6.0
    climb_ms: float = 5.0
    temperature: float = -50.0
    time: float = 1_798_000_000.0
    frequency: float = 403_000_000.0
    firmware: str = "old"  # or "new": the position block since about 2023
    encrypted: bool = False
    fix: bool = True
    xdata: bytes = b""
    level_db: float = 0.0


def block(kind: int, data: bytes) -> bytes:
    """Type, length, data and checksum."""
    return bytes([kind, len(data)]) + data + struct.pack("<H", rs41.crc16(data))


def _counts(celsius: float) -> int:
    """The measured value for a temperature: the calibration curve backwards."""
    a, b, c, gain, offset, slope = CURVE
    want = celsius / (1 + slope) - offset - a
    ohms = (-b + math.sqrt(b * b + 4 * c * want)) / (2 * c) / gain
    low, high = REFERENCES
    return round(AT_LOW + (ohms - low) * (AT_HIGH - AT_LOW) / (high - low))


def _calibration(b: Balloon) -> bytes:
    table = bytearray(16 * rs41.PAGES)
    steps = round((b.frequency - 400e6) / 10_000)
    table[2:4] = bytes([steps % 4 << 6, steps // 4])
    struct.pack_into("<2f", table, 61, *REFERENCES)
    struct.pack_into("<6f", table, 77, *CURVE)
    table[0x218:0x222] = (b"RS41-SGM" if b.encrypted else b"RS41-SGP").ljust(10, b"\0")
    return bytes(table)


def _where(b: Balloon) -> bytes:
    if not b.fix:
        return bytes(18)
    velocity = geo.Frame(b.lat, b.lon, b.alt)._r.T @ [b.east_ms, b.north_ms, b.climb_ms]
    cm = [round(v * 100) for v in (*geo.to_ecef(b.lat, b.lon, b.alt), *velocity)]
    return struct.pack("<iiihhh", *cm)


def frame(b: Balloon, number: int) -> bytes:
    """One frame, complete with check bytes, before scrambling."""
    page = number % rs41.PAGES
    flags = 1 | (2 if b.climb_ms < 0 else 0)
    status = struct.pack("<H8sBHHBBHHBBB", number, b.serial.encode(), 27, 0, flags,
                         3 if b.encrypted else 0, 21, 0, 93, 7, rs41.PAGES - 1, page)  # fmt: skip
    status += _calibration(b)[16 * page : 16 * page + 16]
    out = block(rs41.STATUS, status)
    counts = b"".join(v.to_bytes(3, "little") for v in (_counts(b.temperature), AT_LOW, AT_HIGH))
    satellites = 9 if b.fix else 0
    if b.encrypted:
        r = np.random.default_rng(number)
        out += block(rs41.ENCRYPTED, r.integers(0, 256, 167, np.uint8).tobytes())
    elif b.firmware == "new":
        when = datetime.fromtimestamp(b.time, tz=UTC)
        date = struct.pack("<HBBBBBB", when.year, when.month, when.day, when.hour, when.minute,
                           when.second, when.microsecond // 10_000)  # fmt: skip
        seen = bytes(25) + bytes([0x77] * (satellites // 2) + [7] * (satellites % 2)).ljust(
            16, b"\0"
        )
        out += block(rs41.MEASURED, counts.ljust(42, b"\0")) + block(0x96, bytes(10))
        out += block(rs41.POSITION_TIME, (_where(b) + date).ljust(38, b"\0"))
        out += block(rs41.SATELLITES, seen)
    else:
        gps = round((b.time - rs41.GPS_EPOCH + rs41.LEAP_S) * 1000)
        week, ms = divmod(gps, 604_800_000)
        out += block(rs41.MEASURED, counts.ljust(42, b"\0"))
        out += block(rs41.GPS_INFO, struct.pack("<HI", week, ms).ljust(30, b"\0"))
        out += block(0x7D, bytes(89))  # raw satellite ranges
        out += block(rs41.GPS_POSITION, _where(b) + bytes([satellites, 1, 12]))
    if b.xdata:
        out += block(0x7E, b"\0" + b.xdata)
    size = rs41.EXTENDED if b.xdata else rs41.FRAME
    left = size - rs41.BLOCKS_AT - len(out) - 4
    out += block(rs41.EMPTY, bytes(left))
    kind = rs41.LONG if b.xdata else rs41.SHORT
    return rs41.protect(rs41.HEADER + bytes(rs41.BLOCKS_AT - 9) + bytes([kind]) + out)


def _tones(raw: bytes, rate: float, drift_ppm: float) -> np.ndarray:
    """Frequency over time (Hz) of the preamble and one frame."""
    sent = PREAMBLE + rs41.scramble(raw)
    bits = np.unpackbits(np.frombuffer(sent, np.uint8), bitorder="little")
    bit = rate / BIT_RATE * (1 + drift_ppm * 1e-6)
    index = np.minimum(np.arange(round(len(bits) * bit)) / bit, len(bits) - 1).astype(int)
    level = 2.0 * bits[index] - 1
    t = np.arange(-round(bit * 1.5), round(bit * 1.5) + 1) / bit
    shape = np.exp(-2 * (math.pi * 0.5 * t) ** 2 / math.log(2))  # Gaussian, BT 0.5
    return np.convolve(level, shape / shape.sum(), mode="same") * DEVIATION_HZ


def baseband(frames: list[bytes], seconds: float, drift_ppm: float = 0.0) -> np.ndarray:
    """One frame each second at 48 kS/s, unit amplitude, silence between them."""
    out = np.zeros(round(seconds * BASE_RATE), complex)
    for i, raw in enumerate(frames):
        hz = _tones(raw, BASE_RATE, drift_ppm)
        at = round((i + 0.05) * BASE_RATE)
        burst = np.exp((2j * np.pi / BASE_RATE) * np.cumsum(hz))[: max(0, len(out) - at)]
        out[at : at + len(burst)] = burst
    return out


def _noise(r: np.random.Generator, n: int, rate: float, snr_db: float) -> np.ndarray:
    """The SNR is that of a 0 dB signal in 12.5 kHz."""
    sigma = math.sqrt(10 ** (-snr_db / 10) * rate / 12_500 / 2)
    return sigma * (r.normal(size=n) + 1j * r.normal(size=n))


def modulate(
    frames: list[bytes],
    rate: float = BASE_RATE,
    snr_db: float = 25.0,
    offset_hz: float = 0.0,
    drift_ppm: float = 0.0,
    seed: int = 1,
) -> np.ndarray:
    """Frames of one sonde around 0 Hz."""
    if rate != BASE_RATE:
        raise ValueError(f"the rate must be {BASE_RATE}")
    x = baseband(frames, len(frames) + 0.2, drift_ppm)
    x *= np.exp(2j * np.pi * offset_hz / rate * np.arange(len(x)))
    x += _noise(np.random.default_rng(seed), len(x), rate, snr_db)
    return x.astype(np.complex64)


def moved(b: Balloon, seconds: float) -> Balloon:
    """The same balloon later on."""
    lat, lon, alt = geo.Frame(b.lat, b.lon, b.alt).geodetic(
        [b.east_ms * seconds, b.north_ms * seconds, b.climb_ms * seconds]
    )
    return replace(b, lat=lat, lon=lon, alt=alt, time=b.time + seconds)


def scene(
    balloons: list[Balloon],
    centre_hz: float,
    rate: float,
    seconds: float,
    snr_db: float = 25.0,
    seed: int = 1,
) -> np.ndarray:
    """A band slice with every balloon in flight."""
    n = round(seconds * rate)
    if rate < BASE_RATE or n > MAX_SAMPLES:
        raise ValueError("choose 48 kS/s or more and at most 40 million samples")
    spectrum = np.zeros(n, complex)
    for i, b in enumerate(balloons):
        offset = b.frequency - centre_hz
        if abs(offset) > rate / 2 - 6_250:
            raise ValueError("every signal must fit in the recording")
        sent = [frame(moved(b, s), 1000 * (i + 1) + s) for s in range(math.ceil(seconds))]
        base = np.fft.fft(baseband(sent, seconds))
        half, at = min(len(base), n) // 2, round(offset * n / rate)
        gain = 10 ** (b.level_db / 20) * n / len(base)
        spectrum[np.arange(at, at + half) % n] += base[:half] * gain
        spectrum[np.arange(at - half, at) % n] += base[-half:] * gain
    x = np.fft.ifft(spectrum) + _noise(np.random.default_rng(seed), n, rate, snr_db)
    return (x / np.abs(x).max()).astype(np.complex64)

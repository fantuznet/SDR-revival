"""Made-up balloons of every make: frames and signals for the tests and the self-test. Never transmitted."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, replace
from datetime import UTC, datetime

import numpy as np

from .. import geo
from . import dfm, meteomodem, rs41
from .receiver import BIT_RATE

BASE_RATE = 48_000
DEVIATION_HZ = 1_900
PREAMBLE = b"\x55" * 40  # alternating bits
MAX_SAMPLES = 40_000_000

# Calibration as sondes send it: two reference resistors, the platinum curve, a correction.
REFERENCES = (750.0, 1100.0)
CURVE = (-243.9108, 0.187654, 8.2e-06, 1.279928, -0.063965678, 0.0038336662)
AT_LOW, AT_HIGH = 131_114, 190_364  # counts of the two references
CAPACITY = (0.0, 47.0)  # the two reference capacitors (pF)
HUMIDITY = (45.9, 5.2)  # of the humidity sensor: dry capacity, scale
PRESSURE = 1000.0  # of the pressure sensor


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
    humidity: float = 40.0
    pressure: float | None = None  # with a pressure sensor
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
    struct.pack_into("<2f", table, 69, *CAPACITY)
    struct.pack_into("<6f", table, 77, *CURVE)
    struct.pack_into("<2f", table, 117, *HUMIDITY)
    struct.pack_into("<f", table, 125 + 4 * 6, 100.0)  # humidity: 100 times the scaled capacity
    struct.pack_into("<6f", table, 293, *CURVE)  # the humidity sensor's own thermometer
    struct.pack_into("<2f", table, 606, 0.0, 1.0)  # pressure: the inverse of the reading
    struct.pack_into("<f", table, 606 + 4 * 6, PRESSURE)
    table[0x218:0x222] = (b"RS41-SGM" if b.encrypted else b"RS41-SGP").ljust(10, b"\0")
    return bytes(table)


def _measured(b: Balloon) -> bytes:
    """Three counts for each sensor: the measurement and its two references."""
    celsius = (_counts(b.temperature), AT_LOW, AT_HIGH)
    farads = HUMIDITY[0] * (1 + b.humidity / 100 / HUMIDITY[1])
    share = (farads - CAPACITY[0]) / (CAPACITY[1] - CAPACITY[0])
    water = (round(480_000 + share * 70_000), 480_000, 550_000)
    air = (0, 0, 0)
    if b.pressure:
        air = (round(300_000 + PRESSURE / b.pressure * 100_000), 300_000, 400_000)
    counts = (*celsius, *water, *celsius, *air)
    return b"".join(v.to_bytes(3, "little") for v in counts).ljust(42, b"\0")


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
        out += block(rs41.MEASURED, _measured(b)) + block(0x96, bytes(10))
        out += block(rs41.POSITION_TIME, (_where(b) + date).ljust(38, b"\0"))
        out += block(rs41.SATELLITES, seen)
    else:
        gps = round((b.time - rs41.GPS_EPOCH + rs41.LEAP_S) * 1000)
        week, ms = divmod(gps, 604_800_000)
        out += block(rs41.MEASURED, _measured(b))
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


# -- Graw DFM -------------------------------------------------------------


def _thermistor(celsius: float, curve: tuple[float, ...]) -> float:
    """Its resistance (ohm) at a temperature."""
    logs = np.linspace(5, 17, 2401)
    kelvin = 1 / sum(c * logs**n for n, c in enumerate(curve))
    return math.exp(np.interp(-celsius - 273.15, -kelvin, logs))


def _amount(value: float) -> int:
    """20 bits and an exponent."""
    power = min(15, max(0, 19 - math.floor(math.log2(value))))
    return power << 20 | round(value * 2**power)


def _dfm_settings(b: Balloon, kind: str) -> list[list[int]]:
    """Settings words: those sent every time, and those that take turns."""
    known, zero = (220e3, 10e3) if kind == "DFM-06" else (220e3, 20e3)
    amounts = [(_thermistor(b.temperature, dfm.THERMISTOR) + zero), 3e3, 4e3, zero, known]
    words = [n << 24 | _amount(v / 200) for n, v in enumerate(amounts)]
    if kind == "DFM-06":
        return [words[:2], [*words[2:], 0x5A00000, 6 << 24 | int(b.serial, 16)]]
    number = int(b.serial)
    voltage, inside = 5 << 24 | 4200 << 4, 6 << 24 | 26_000 << 4
    turns = [*words[3:], voltage, inside, 7 << 24 | 0x12340, 8 << 24 | 0x100, 9 << 24]
    ends = [10 << 24 | 0xC00000 | (number >> s & 0xFFFF) << 4 | n for n, s in enumerate((16, 0))]
    return [words[:3], [*turns, ends[0], *turns, ends[1]]]


def _dfm_packets(b: Balloon, mode: int) -> list[int]:
    """The nine packets of one round: 48 bits of data and a number."""
    when = datetime.fromtimestamp(b.time, tz=UTC)
    ms = round((when.second + when.microsecond / 1e6) * 1000)
    speed = round(math.hypot(b.east_ms, b.north_ms) * 100)
    heading = round(math.degrees(math.atan2(b.east_ms, b.north_ms)) % 360 * 100)
    climb = round(b.climb_ms * 100) & 0xFFFF
    lat, lon, high = (
        round(v) & 0xFFFFFFFF if b.fix else 0 for v in (b.lat * 1e7, b.lon * 1e7, b.alt * 100)
    )
    date = (when.year << 36 | when.month << 32 | when.day << 27 | when.hour << 22
            | when.minute << 16 | (9 if b.fix else 0) << 8)  # fmt: skip
    if mode > 2:  # the height over the sea
        data = [ms << 32 | mode << 24 | speed, lat << 16 | heading, lon << 16 | climb, high << 16]
        data += [0, 0, 0, 0, date]
    else:
        data = [mode << 24, 0b111111111 << 16 | ms, lat << 16 | speed, lon << 16 | heading]
        data += [high << 16 | climb, 0, 0, 0, date]
    return [d << 4 | n for n, d in enumerate(data)]


def _hamming(value: int, nibbles: int) -> np.ndarray:
    """Code words of a block, interleaved."""
    data = np.array([value >> 4 * i & 15 for i in range(nibbles - 1, -1, -1)])
    bits = data[:, None] >> np.array([3, 2, 1, 0]) & 1
    return np.hstack([bits, bits @ dfm.PARITY.T % 2]).T.ravel()


def dfm_frames(b: Balloon, seconds: float, kind: str = "DFM-09", mode: int = 2) -> list[bytes]:
    """The frames of some seconds, with the header."""
    always, turns = _dfm_settings(b, kind)
    count = math.ceil(seconds / dfm.PERIOD_S)
    packets: list[int] = []
    while len(packets) < 2 * count:
        packets += _dfm_packets(moved(b, len(packets) / 2 * dfm.PERIOD_S), mode)
    header = np.array([dfm.HEADER >> i & 1 for i in range(15, -1, -1)])
    out = []
    for i in range(count):
        turn, place = divmod(i, len(always) + 1)
        word = always[place] if place < len(always) else turns[turn % len(turns)]
        parts = [_hamming(word, 7), *(_hamming(p, 13) for p in packets[2 * i : 2 * i + 2])]
        out.append(np.packbits(np.concatenate([header, *parts])).tobytes())
    return out


def _dfm_baseband(frames: list[bytes], seconds: float, drift_ppm: float = 0.0) -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(b"".join(frames), np.uint8))
    symbols = np.stack([1 - bits, bits], axis=1).ravel()
    hz = _keyed(symbols, 2500, 2_600, BASE_RATE, drift_ppm)[: round(seconds * BASE_RATE)]
    out = np.zeros(round(seconds * BASE_RATE), complex)
    out[: len(hz)] = np.exp((2j * np.pi / BASE_RATE) * np.cumsum(hz))
    return out


def dfm_signal(frames: list[bytes], seconds: float, **how) -> np.ndarray:
    """A DFM around 0 Hz at 48 kS/s."""
    return _received(_dfm_baseband(frames, seconds, how.pop("drift_ppm", 0.0)), **how)


# -- Meteomodem -----------------------------------------------------------


def _adc(celsius: float) -> tuple[int, int]:
    """Range and reading (12 bits) of the thermistor's voltage divider."""
    ohms = _thermistor(celsius, meteomodem.THERMISTOR)
    scale = 0 if ohms < 40e3 else 1 if ohms < 200e3 else 2
    series, beside = meteomodem.RANGES[scale]
    return scale, round(4095 / (1 + series / ohms + series * beside))


def meteomodem_frame(b: Balloon, number: int, kind: str = "M10") -> bytes:
    """One frame of an M10, of a later M10 with another GPS receiver (M10+) or of an M20."""
    raw = bytearray(0x46 if kind == "M20" else 0x65)
    speeds = (b.east_ms, b.north_ms, b.climb_ms) if b.fix else (0, 0, 0)
    lat, lon, alt = (b.lat, b.lon, b.alt) if b.fix else (0, 0, 0)
    week, second = divmod(b.time - meteomodem.GPS_EPOCH + meteomodem.LEAP_S, meteomodem.WEEK_S)

    def put(at: int, size: int, value: float, order: str = "big") -> None:
        raw[at : at + size] = (round(value) % (1 << 8 * size)).to_bytes(size, order)

    scale, adc = _adc(b.temperature)
    left, plant, digits = b.serial.split("-")
    if kind == "M20":
        raw[:2] = 0x45, meteomodem.M20
        put(4, 2, scale << 12 | adc, "little")
        for at, value in zip((0x0B, 0x0D, 0x18), speeds, strict=True):
            put(at, 2, value * 100)
        put(8, 3, alt * 100)
        put(0x0F, 3, second)
        month = 12 * int(left[:-2]) + int(left[-2:]) - 1
        code = int(digits[0]) << 23 | int(digits[1:]) << 10 | int(plant) - 1 << 7 | month
        put(0x12, 3, code, "little")
        put(0x1A, 2, week)
        put(0x1C, 4, lat * 1e6)
        put(0x20, 4, lon * 1e6)
        hpa = round((b.pressure or 0) * 4096)
        raw[0x15], raw[0x16], raw[0x26], raw[0x43] = number & 255, hpa & 255, 210, 7
        put(0x24, 2, hpa >> 8, "little")
    else:
        raw[0], raw[1] = 0x64, meteomodem.M10_TRIMBLE if kind == "M10" else meteomodem.M10_GTOP
        if kind == "M10":
            raw[2], raw[0x1D], raw[0x1E], raw[0x1F] = 0x20, 0 if b.fix else 5, 9 if b.fix else 0, 18
            for at, value in zip((4, 6, 8), speeds, strict=True):
                put(at, 2, value * 200)
            put(0x0A, 4, second * 1000)
            put(0x0E, 4, lat * 2**32 / 360)
            put(0x12, 4, lon * 2**32 / 360)
            put(0x16, 4, alt * 1000)
            put(0x20, 2, week)
        else:
            when = datetime.fromtimestamp(b.time, tz=UTC)
            for at, value in zip((0x0F, 0x11, 0x13), speeds, strict=True):
                put(at, 2, value * 100)
            put(4, 4, lat * 1e6)
            put(8, 4, lon * 1e6)
            put(0x0C, 3, alt * 100)
            put(0x15, 3, int(when.strftime("%H%M%S")))
            put(0x18, 3, int(when.strftime("%d%m%y")))
        raw[0x3E] = scale
        put(0x3F, 2, 0xA000 + adc, "little")
        put(0x45, 2, 870, "little")
        batch = int(left[0], 16) << 4 | int(left[1:])
        code = int(digits[0]) << 13 | int(digits[1:])
        raw[0x5D:0x62] = bytes([int(plant, 16), 0, batch, code & 255, code >> 8])
        raw[0x62] = number & 255
    end = len(raw) - 2
    put(end, 2, meteomodem.checksum(raw[:end]))
    return bytes(raw)


def _meteomodem_baseband(
    frames: list[bytes], seconds: float, kind: str, drift_ppm: float = 0.0
) -> np.ndarray:
    """One frame each second at 48 kS/s, silence between them."""
    out = np.zeros(round(seconds * BASE_RATE), complex)
    for i, raw in enumerate(frames):
        bits = np.unpackbits(np.frombuffer(raw, np.uint8))
        # A bit is one when its pair equals the one before. The header ends with a zero pair.
        pairs = np.cumsum(1 - bits) % 2
        sent = np.concatenate(
            [np.tile([1, 0, 0, 1], 24), meteomodem.SYMBOLS,
             np.stack([pairs, 1 - pairs], axis=1).ravel()]
        )  # fmt: skip
        hz = _keyed(sent, 9600 if kind == "M20" else 9616, 4_800, BASE_RATE, drift_ppm)
        at = round((i + 0.05) * BASE_RATE)
        burst = np.exp((2j * np.pi / BASE_RATE) * np.cumsum(hz))[: max(0, len(out) - at)]
        out[at : at + len(burst)] = burst
    return out


def meteomodem_signal(frames: list[bytes], kind: str = "M10", **how) -> np.ndarray:
    """An M10 or M20 around 0 Hz at 48 kS/s."""
    drift = how.pop("drift_ppm", 0.0)
    return _received(_meteomodem_baseband(frames, len(frames) + 0.2, kind, drift), **how)


# -- signals --------------------------------------------------------------


def _keyed(
    symbols: np.ndarray, baud: float, deviation: float, rate: float, drift_ppm: float
) -> np.ndarray:
    """Frequency over time (Hz) of some symbols, 0 or 1."""
    bit = rate / baud * (1 + drift_ppm * 1e-6)
    index = np.arange(round(len(symbols) * bit)) / bit
    level = 2.0 * symbols[np.minimum(index, len(symbols) - 1).astype(int)] - 1
    t = np.arange(-round(bit * 1.5), round(bit * 1.5) + 1) / bit
    shape = np.exp(-2 * (math.pi * 0.5 * t) ** 2 / math.log(2))  # Gaussian, BT 0.5
    return np.convolve(level, shape / shape.sum(), mode="same") * deviation


def _tones(raw: bytes, rate: float, drift_ppm: float) -> np.ndarray:
    """Frequency over time (Hz) of the preamble and one RS41 frame."""
    sent = PREAMBLE + rs41.scramble(raw)
    bits = np.unpackbits(np.frombuffer(sent, np.uint8), bitorder="little")
    return _keyed(bits, BIT_RATE, DEVIATION_HZ, rate, drift_ppm)


def baseband(frames: list[bytes], seconds: float, drift_ppm: float = 0.0) -> np.ndarray:
    """One RS41 frame each second at 48 kS/s, unit amplitude, silence between them."""
    out = np.zeros(round(seconds * BASE_RATE), complex)
    for i, raw in enumerate(frames):
        hz = _tones(raw, BASE_RATE, drift_ppm)
        at = round((i + 0.05) * BASE_RATE)
        burst = np.exp((2j * np.pi / BASE_RATE) * np.cumsum(hz))[: max(0, len(out) - at)]
        out[at : at + len(burst)] = burst
    return out


def _received(x: np.ndarray, snr_db: float = 25.0, offset_hz: float = 0.0, seed: int = 1):
    x = x * np.exp(2j * np.pi * offset_hz / BASE_RATE * np.arange(len(x)))
    x += _noise(np.random.default_rng(seed), len(x), BASE_RATE, snr_db)
    return x.astype(np.complex64)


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
    """Frames of one RS41 around 0 Hz."""
    if rate != BASE_RATE:
        raise ValueError(f"the rate must be {BASE_RATE}")
    x = baseband(frames, len(frames) + 0.2, drift_ppm)
    return _received(x, snr_db, offset_hz, seed)


def moved(b: Balloon, seconds: float) -> Balloon:
    """The same balloon later on."""
    lat, lon, alt = geo.Frame(b.lat, b.lon, b.alt).geodetic(
        [b.east_ms * seconds, b.north_ms * seconds, b.climb_ms * seconds]
    )
    return replace(b, lat=lat, lon=lon, alt=alt, time=b.time + seconds)


def _flying(b: Balloon, kind: str, number: int, seconds: float) -> np.ndarray:
    """One balloon around 0 Hz at 48 kS/s, without noise."""
    if kind.startswith("DFM"):
        return _dfm_baseband(dfm_frames(b, seconds, kind), seconds)
    later = [moved(b, s) for s in range(math.ceil(seconds))]
    if kind:
        sent = [meteomodem_frame(at, number + s, kind) for s, at in enumerate(later)]
        return _meteomodem_baseband(sent, seconds, kind)
    return baseband([frame(at, number + s) for s, at in enumerate(later)], seconds)


def scene(
    balloons: list[Balloon],
    centre_hz: float,
    rate: float,
    seconds: float,
    snr_db: float = 25.0,
    seed: int = 1,
    kinds: tuple[str, ...] = (),
) -> np.ndarray:
    """A band slice with every balloon in flight.

    `kinds` has the make of each: "DFM-06", "DFM-09", "M10", "M20", or "" for an RS41.
    """
    n = round(seconds * rate)
    if rate < BASE_RATE or n > MAX_SAMPLES:
        raise ValueError("choose 48 kS/s or more and at most 40 million samples")
    spectrum = np.zeros(n, complex)
    for i, b in enumerate(balloons):
        offset = b.frequency - centre_hz
        if abs(offset) > rate / 2 - 6_250:
            raise ValueError("every signal must fit in the recording")
        base = np.fft.fft(_flying(b, kinds[i] if kinds else "", 1000 * (i + 1), seconds))
        half, at = min(len(base), n) // 2, round(offset * n / rate)
        gain = 10 ** (b.level_db / 20) * n / len(base)
        spectrum[np.arange(at, at + half) % n] += base[:half] * gain
        spectrum[np.arange(at - half, at) % n] += base[-half:] * gain
    x = np.fft.ifft(spectrum) + _noise(np.random.default_rng(seed), n, rate, snr_db)
    return (x / np.abs(x).max()).astype(np.complex64)

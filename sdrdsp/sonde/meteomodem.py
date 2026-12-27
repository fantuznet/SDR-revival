"""The Meteomodem M10 and M20.

About 9600 symbols a second are Manchester pairs. A bit is one when a pair
equals the pair before it. Once a second comes one frame: its length, its type,
the data and a checksum of 16 bits. An M10 has 101 bytes and tells time,
position and speed as its Trimble receiver does. Later ones have another
receiver and another layout. An M20 has 70 bytes.

The format is not published by the maker. This follows what rs1729 wrote down
(https://github.com/rs1729/RS, demod/mod/m10m20mod.c).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np

from .flight import describe, weather
from .receiver import DRIFT, Air, Signal, starts

GPS_EPOCH = 315_964_800  # 1980-01-06 in Unix time
LEAP_S = 18  # GPS is ahead of UTC by this much since 2017
WEEK_S = 604_800

M10_TRIMBLE, M10_GTOP, M20 = 0x9F, 0xAF, 0x20  # the type byte
SIZES = {M10_TRIMBLE: 0x64, M10_GTOP: 0x64, M20: 0x43}  # least value of the length byte
LONGEST = 0xA0  # with data of extra instruments

SYMBOLS = np.array([int(c) for c in "10011001100110010100110010011001"], float)
# The M20 sends 9600 symbols a second, the M10 9616.
AIR = Air(
    9600, SYMBOLS, 11_000, 32 + 16 * 0x44, np.concatenate([DRIFT[::2], DRIFT[::2] + 9600 / 9616 - 1])
)  # fmt: skip

# The thermistor of the air temperature: 1/T = sum of these times ln(R)^n.
THERMISTOR = (1.07303516e-03, 2.41296733e-04, 2.26744154e-06, 6.52855181e-08)
# Three ranges: resistor in series, conductance beside the thermistor.
RANGES = ((12.1e3, 0.0), (36.5e3, 1 / 330e3), (475e3, 1 / 2000e3))


@dataclass(frozen=True)
class Frame:
    """What one frame said. The place is None before the first fix."""

    serial: str
    model: str
    number: int
    battery: float
    temperature: float | None
    pressure: float | None = None
    time: float | None = None
    lat: float | None = None
    lon: float | None = None
    alt: float | None = None
    speed: float | None = None
    heading: float | None = None
    climb: float | None = None
    satellites: int | None = None

    @property
    def airtime(self) -> float:
        """Seconds from its header to its end, without extra instruments."""
        kind = M20 if self.model == "M20" else M10_GTOP
        return (len(SYMBOLS) + 16 * (SIZES[kind] + 1)) / AIR.rate


def checksum(data: bytes) -> int:
    """The maker's own checksum: 16 bits, linear."""
    c = 0
    for b in data:
        b = b >> 1 | (b & 1) << 7
        b ^= b >> 2
        low = c & 0x3F | ((c ^ c >> 2 ^ c >> 4) & 1) << 6 | ((c >> 1 ^ c >> 3 ^ c >> 5) & 1) << 7
        high = c >> 7 & 0xFF
        c = (c & 0xFF) << 8 | (b ^ low ^ high ^ high >> 2) & 0xFF
    return c


def _signed(data: bytes) -> int:
    return int.from_bytes(data, "big", signed=True)


def _place(time, lat, lon, alt, east, north, up, satellites=None) -> dict:
    """The place, unless it cannot be one. Speeds in m/s."""
    if not (lat or lon) or abs(lat) > 90 or abs(lon) > 180 or not -500 <= alt <= 60_000:
        return {}
    if math.hypot(east, north) > 200 or abs(up) > 200:
        return {}
    return {
        "time": time,
        "lat": lat,
        "lon": lon,
        "alt": alt,
        "speed": math.hypot(east, north),
        "heading": math.degrees(math.atan2(east, north)) % 360,
        "climb": up,
        "satellites": satellites,
    }


def _gps_time(week: int, seconds: float) -> float | None:
    if week < 1304:  # the week number of the receiver starts again every 1024 weeks
        week += 1024
    if week > 4000 or not 0 <= seconds < WEEK_S:
        return None
    return GPS_EPOCH + week * WEEK_S + seconds - LEAP_S


def _trimble(raw: bytes) -> dict:
    if raw[0x1D] & 1:
        return {}  # the receiver says that it has no fix
    time = _gps_time(int.from_bytes(raw[0x20:0x22]), int.from_bytes(raw[0x0A:0x0E]) / 1000)
    lat, lon = (_signed(raw[at : at + 4]) * 360 / 2**32 for at in (0x0E, 0x12))
    speeds = (_signed(raw[at : at + 2]) / 200 for at in (4, 6, 8))
    return _place(time, lat, lon, _signed(raw[0x16:0x1A]) / 1000, *speeds, raw[0x1E])


def _gtop(raw: bytes) -> dict:
    time, date = int.from_bytes(raw[0x15:0x18]), int.from_bytes(raw[0x18:0x1B])
    try:
        when = datetime(2000 + date % 100, date // 100 % 100, date // 10_000, time // 10_000,
                        time // 100 % 100, time % 100, tzinfo=UTC).timestamp()  # fmt: skip
    except ValueError:
        when = None
    lat, lon = (_signed(raw[at : at + 4]) / 1e6 for at in (4, 8))
    speeds = (_signed(raw[at : at + 2]) / 100 for at in (0x0F, 0x11, 0x13))
    return _place(when, lat, lon, _signed(raw[0x0C:0x0F]) / 100, *speeds)


def _m20(raw: bytes) -> dict:
    time = _gps_time(int.from_bytes(raw[0x1A:0x1C]), int.from_bytes(raw[0x0F:0x12]))
    lat, lon = (_signed(raw[at : at + 4]) / 1e6 for at in (0x1C, 0x20))
    speeds = (_signed(raw[at : at + 2]) / 100 for at in (0x0B, 0x0D, 0x18))
    return _place(time, lat, lon, _signed(raw[8:11]) / 100, *speeds)


def _m10_serial(raw: bytes) -> str:
    kind, _, batch, *number = raw[0x5D:0x62]
    value = number[0] | number[1] << 8
    return f"{batch >> 4:X}{batch & 15:02d}-{kind & 15:X}-{value >> 13}{value & 0x1FFF:04d}"


def _m20_serial(raw: bytes) -> str:
    value = int.from_bytes(raw[0x12:0x15], "little")
    year, month = divmod(value & 0x7F, 12)
    return f"{year}{month + 1:02d}-{(value >> 7 & 7) + 1}-{value >> 23}{value >> 10 & 0x1FFF:04d}"


def _temperature(scale: int, adc: int) -> float | None:
    if not 0 <= scale < 3 or not 0 < adc < 4095:
        return None
    series, beside = RANGES[scale]
    share = (4095 - adc) / adc - series * beside
    if share <= 0:
        return None
    ohms = series / share
    k = 1 / sum(c * math.log(ohms) ** n for n, c in enumerate(THERMISTOR))
    return k - 273.15 if 153 < k < 333 else None


def read(raw: bytes) -> Frame | None:
    """One frame with a good checksum, or None. Bytes after its end are left alone."""
    if len(raw) < 2 or raw[1] not in SIZES or not SIZES[raw[1]] <= raw[0] <= LONGEST:
        return None
    end = raw[0] - 1  # the length counts the checksum's first byte
    if len(raw) < end + 2 or checksum(raw[:end]) != int.from_bytes(raw[end : end + 2]):
        return None

    def little(at: int, size: int = 2) -> int:
        return int.from_bytes(raw[at : at + size], "little")

    if raw[1] == M20:
        adc = little(4)
        # Firmware from 7 on sends a third byte of the pressure.
        fine = raw[0x16] if end > 0x43 and raw[0x43] >= 7 else 0
        hpa = (little(0x24) << 8 | fine) / 4096
        return Frame(
            serial=_m20_serial(raw),
            model="M20",
            number=raw[0x15],
            battery=raw[0x26] * 3.3 / 255,
            temperature=_temperature(adc >> 12, adc & 0xFFF),
            pressure=hpa if 0.5 < hpa < 1200 else None,
            **_m20(raw),
        )
    return Frame(
        serial=_m10_serial(raw),
        model="M10",
        number=raw[0x62],
        battery=2.709 * little(0x45) * 2.5 / 1023,
        temperature=_temperature(raw[0x3E], little(0x3F) - 0xA000),
        **(_trimble(raw) if raw[1] == M10_TRIMBLE else _gtop(raw)),
    )


def listen(signal: Signal) -> list[tuple[float, float, Frame]]:
    """(seconds, centre Hz, frame) of every frame in one signal."""

    def data(count: int) -> tuple[bytes, float]:
        values, centre = start.symbols(len(SYMBOLS) + 16 * count)
        values = values[len(SYMBOLS) - 2 :]  # the last pair of the header starts the count
        pairs = values[::2] > values[1::2]
        return np.packbits(pairs[1:] == pairs[:-1]).tobytes(), centre

    out = []
    for start in starts(signal.frequency(AIR.half_hz), signal.rate, AIR):
        raw, centre = data(0x44)
        size = raw[0] + 1
        if raw[1] not in SIZES or size > LONGEST + 1 or start.room < len(SYMBOLS) + 16 * size:
            continue
        if size > len(raw):
            raw, centre = data(size)
        if frame := read(raw):
            out.append((start.at, centre, frame))
    return out


def flight(frames: list[Frame]) -> dict:
    """What the frames of one sonde say together."""
    last = frames[-1]
    told = describe(frames, lambda f: weather(f.temperature, None, f.pressure), last)
    track = told.pop("track")
    return {
        "serial": last.serial,
        "make": "Meteomodem",
        "model": last.model,
        "encrypted": False,
        **told,
        "battery_v": round(last.battery, 1),
        "sent_frequency_hz": None,
        "frames": len(frames),
        "repaired_bytes": 0,
        "damaged_frames": 0,
        "track": track,
    }

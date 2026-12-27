"""The Graw DFM: DFM-06, DFM-09, DFM-17 and their relatives.

2500 symbols a second carry 1250 bits as Manchester pairs. A frame has 280
bits: a header, one word of settings (28 bits) and two packets of 52 bits. All
of it but the header goes through a Hamming code that repairs one wrong bit in
eight, and is interleaved. There is no checksum. Nine packets, numbered 0 to 8,
make one position, about one a second. The settings hold the raw measurements
and, in the highest channel, the serial number in one or two parts. A DFM-09
needs up to 15 seconds to tell its whole number.

The format is not published by the maker. This follows what rs1729 wrote down
(https://github.com/rs1729/RS, folders dfm and demod/mod) and, for heights over
the sea, DF9DQ's notes in the same place.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NamedTuple

import numpy as np

from .flight import describe, weather
from .receiver import Air, Signal, starts

HEADER = 0x45CF
FRAME_BITS = 280
PERIOD_S = 2 * FRAME_BITS / 2500
# (first bit, codewords) of the settings and the two packets
BLOCKS = ((16, 7), (72, 13), (176, 13))
MAX_REPAIRS = (2, 4, 4)  # codewords repaired in a block that still counts
FORGET_S = 300.0  # a sonde not heard for so long is another one
FAR_KM = 50.0  # from the middle of all places heard: a wrong one

REPEATED = np.repeat([HEADER >> i & 1 for i in range(15, -1, -1)], 2)
AIR = Air(2500, np.where(np.arange(32) % 2, REPEATED, 1 - REPEATED).astype(float), 6_000,
          2 * FRAME_BITS)  # fmt: skip

# Bit i of a codeword is data for i < 4, then four parities of three data bits each.
PARITY = np.array([[0, 1, 1, 1], [1, 0, 1, 1], [1, 1, 0, 1], [1, 1, 1, 0]])
_WORDS = np.array([[n >> i & 1 for i in (3, 2, 1, 0)] for n in range(16)])
_WORDS = np.hstack([_WORDS, _WORDS @ PARITY.T % 2])  # the 16 codewords
_WRONG = (np.unpackbits(np.arange(256, dtype=np.uint8)[:, None], axis=1)[:, None] != _WORDS).sum(2)
NIBBLE, ERRORS = _WRONG.argmin(1), _WRONG.min(1)  # of a received byte; 2 errors: beyond repair

# The thermistor of the air temperature: 1/T = sum of these times ln(R)^n.
THERMISTOR = (1.09698417e-03, 2.39564629e-04, 2.48821437e-06, 5.84354921e-08)


@dataclass(frozen=True)
class Frame:
    """What one frame said. Parts beyond repair are missing."""

    setting: int | None  # channel (4 bits) and value (24 bits)
    packets: tuple[int, ...]  # 48 bits of data and the packet's number (4 bits)
    repaired: int  # codewords, which are a byte each
    exact: bool = field(default=True, compare=False)  # the setting needed no repair
    upright: bool = field(default=True, compare=False)

    @property
    def airtime(self) -> float:
        """Seconds from its header to its end: the next one follows at once."""
        return PERIOD_S


class Fix(NamedTuple):
    time: float | None
    lat: float | None
    lon: float | None
    alt: float | None
    speed: float | None
    heading: float | None
    climb: float | None
    satellites: int | None


def read(raw: bytes, upright: bool = True) -> Frame | None:
    """One frame of 35 bytes, or None when neither packet can be read."""
    if len(raw) * 8 < FRAME_BITS:
        return None
    bits = np.unpackbits(np.frombuffer(raw, np.uint8))
    parts: list[int | None] = []
    repaired, exact = 0, True
    for (at, words), most in zip(BLOCKS, MAX_REPAIRS, strict=True):
        codes = np.packbits(bits[at : at + 8 * words].reshape(8, words).T, axis=1)[:, 0]
        errors = ERRORS[codes]
        if errors.max() > 1 or errors.sum() > most:
            parts.append(None)
            continue
        repaired += int(errors.sum())
        exact = exact and (words == 13 or not repaired)
        parts.append(int("".join(f"{n:x}" for n in NIBBLE[codes]), 16))
    packets = tuple(p for p in parts[1:] if p is not None)
    return Frame(parts[0], packets, repaired, exact, upright) if packets else None


def listen(signal: Signal) -> list[tuple[float, float, Frame]]:
    """(seconds, centre Hz, frame) of every frame in one signal."""
    out = []
    for start in starts(signal.frequency(AIR.half_hz), signal.rate, AIR):
        values, centre = start.symbols(2 * FRAME_BITS)
        bits = values[1::2] > values[::2]  # a one is low then high
        if frame := read(np.packbits(bits).tobytes(), start.upright):
            out.append((start.at, centre, frame))
    return out


# -- places ---------------------------------------------------------------


def _signed(value: int, bits: int) -> int:
    return value - (1 << bits) if value >> (bits - 1) else value


def _rounds(heard: list[tuple[float, Frame]]) -> list[tuple[float, dict[int, int]]]:
    """(seconds, {number: data}) of the packets that belong together."""
    out: list[tuple[float, dict[int, int]]] = []
    last = 15
    for at, frame in heard:
        for packet in frame.packets:
            number = packet & 15
            if number > 8:
                continue
            if number <= last or at - out[-1][0] > 1.5:
                out.append((at, {}))
            out[-1][1][number] = packet >> 4
            last = number
    return out


def _date(parts: dict[int, int]) -> float | None:
    """The minute, which only packet 8 has. It is not in every round."""
    when = parts.get(8)
    try:
        return when and datetime(
            when >> 36, when >> 32 & 15, when >> 27 & 31, when >> 22 & 31, when >> 16 & 63,
            tzinfo=UTC,
        ).timestamp()  # fmt: skip
    except ValueError:
        return None  # no date before the first fix


def _place(parts: dict[int, int], mode: int) -> dict | None:
    """The place one round tells, with `ms`, the milliseconds of the minute."""
    later = mode > 2  # everything one packet earlier, and the height over the sea
    need = (0, 1, 2, 3) if later else (1, 2, 3, 4)
    if any(n not in parts for n in need):
        return None
    first, lat, lon, high = (parts[n] for n in need)
    speed, heading, climb = (p & 0xFFFF for p in ((first, lat, lon) if later else (lat, lon, high)))
    climb = _signed(climb, 16) / 100
    n, e, alt = (_signed(p >> 16, 32) / unit for p, unit in ((lat, 1e7), (lon, 1e7), (high, 100)))
    if not n or abs(n) > 90 or abs(e) > 180 or not -500 <= alt <= 60_000:
        return None
    if speed > 20_000 or heading > 36_000 or abs(climb) > 200:
        return None
    return {
        "lat": n,
        "lon": e,
        "alt": alt,
        "speed": speed / 100,
        "heading": heading / 100 % 360,
        "climb": climb,
        "ms": first >> 32 if later else first & 0xFFFF,
        # A DFM-06 names its satellites instead of counting them.
        "satellites": parts.get(8, 0) >> 8 & 0xFF or (None if later else (first >> 16).bit_count()),
    }


def places(heard: list[tuple[float, Frame]], state: dict) -> list[Fix]:
    """A place for each round of packets that came through whole."""
    told: list[tuple[float, float, float | None, dict]] = []
    for at, parts in _rounds(heard):
        if 0 in parts:
            state["mode"] = parts[0] >> 24 & 0xFF
        if place := _place(parts, state.get("mode", 2)):
            told.append((at, place.pop("ms") / 1000, _date(parts), place))
    clock = [(at, minute + second) for at, second, minute, _ in told if minute is not None]
    out: list[Fix] = []
    for at, second, minute, place in told:
        when = None if minute is None else minute + second
        if minute is None and clock:  # the date came in the round before or after
            near, then = min(clock, key=lambda c: abs(c[0] - at))
            when = second + 60 * round((then + at - near - second) / 60)
        out.append(Fix(when, **place))
    if len(out) > 2:  # nothing but the Hamming code protects a place
        lat, lon = float(np.median([f.lat for f in out])), float(np.median([f.lon for f in out]))
        wide = math.cos(math.radians(lat))
        out = [f for f in out if math.hypot(f.lat - lat, (f.lon - lon) * wide) * 111.2 < FAR_KM]
    return out


# -- serial number and temperature -----------------------------------------


def _remember(frames: list[Frame], state: dict) -> None:
    """Settings by channel, and the serial number once it is complete."""
    settings = state.setdefault("settings", {})
    for frame in frames:
        if frame.setting is None:
            continue
        channel, value = frame.setting >> 24, frame.setting & 0xFFFFFF
        if channel > 13 or (channel > max(settings, default=0) and not frame.exact):
            continue
        settings[channel] = value
        if not frame.exact or channel < 5 or channel != max(settings):
            continue
        digits = f"{value:06x}"
        if channel in (5, 7) and value >> 20 and not value & 0xFFFFF:
            state["next"] = channel + 1  # DFM-06: the number follows, in decimal digits
        elif channel == state.get("next") and digits.isdecimal():
            if int(digits) and state.get("said") == digits:
                state |= {"serial": digits.lstrip("0"), "kind": channel}
            state["said"] = digits
        elif channel > 6 and digits[0] == ("0" if channel < 10 else "c") and value & 15 < 2:
            halves = state.setdefault("halves", {}).setdefault(channel, {})
            half, part = value & 15, value >> 4 & 0xFFFF
            if halves.get(half, part) != part:  # another sonde on this frequency
                halves.clear()
                state.pop("serial", None)
            halves[half] = part
            if len(halves) == 2 and (number := halves[0] << 16 | halves[1]):
                state |= {"serial": str(number), "kind": channel}


def _pressure_kind(state: dict) -> bool:
    """The variants with a pressure sensor have the temperature in other channels."""
    kind, settings = state.get("kind"), state["settings"]
    if kind == 12:
        return 6 in settings and _amount(settings[6]) < 220e3
    return kind in (8, 13)


def _model(state: dict, upright: bool) -> str:
    kind = state.get("kind")
    if kind == 10:
        # rs1729: numbers from 23 million on with swapped tones are the newer model.
        return "DFM-17" if int(state["serial"]) >= 23_000_000 and not upright else "DFM-09"
    if kind == 12:
        return "DFM-09P" if _pressure_kind(state) else "DFM-17"
    return {6: "DFM-06", 7: "PS-15", 8: "DFM-06P", 11: "DFM-17", 13: "DFM-17P"}.get(kind, "DFM")


def _amount(value: int) -> float:
    """20 bits and an exponent."""
    return (value & 0xFFFFF) / (1 << (value >> 20))


def temperature(state: dict, model: str) -> float | None:
    """Air temperature (C) from the thermistor beside two known resistors."""
    settings = state["settings"]
    channels = (1, 5, 6) if _pressure_kind(state) else (0, 3, 4)
    if "kind" not in state or any(n not in settings for n in channels):
        return None
    sensor, zero, known = (_amount(settings[n]) for n in channels)
    if not known or sensor <= zero:
        return None
    ohms = (sensor - zero) / known * (332e3 if model.startswith("DFM-17") else 220e3)
    k = 1 / sum(c * math.log(ohms) ** n for n, c in enumerate(THERMISTOR))
    return k - 273.15 if 150 < k < 350 else None


def _battery(state: dict) -> float | None:
    """The models since the DFM-09 tell their voltage."""
    channel = 7 if _pressure_kind(state) else 5
    if state.get("kind", 0) < 10 or channel not in state["settings"]:
        return None
    volts = (state["settings"][channel] >> 4 & 0xFFFF) / 1000
    return round(volts, 1) if 1 < volts < 20 else None


def flight(heard: list[tuple[float, Frame]], state: dict | None = None) -> dict:
    """What the frames of one sonde say together. `heard` has the seconds of each.

    `state` keeps the settings between calls, for a watch that hears a few
    seconds at a time.
    """
    state = {} if state is None else state
    fixes = places(heard, state)
    now = next((f.time for f in reversed(fixes) if f.time), None)
    if now is not None:
        if not -5 <= now - state.get("time", now) < FORGET_S:
            state.clear()
        state["time"] = now
    frames = [f for _, f in heard]
    _remember(frames, state)
    model = _model(state, frames[-1].upright)
    celsius = temperature(state, model)
    told = describe(fixes, lambda _: weather(celsius), frames[-1])
    track = told.pop("track")
    return {
        "serial": state.get("serial"),
        "make": "Graw",
        "model": model,
        "encrypted": False,
        **told,
        "battery_v": _battery(state),
        "sent_frequency_hz": None,
        "frames": len(frames),
        "repaired_bytes": sum(f.repaired for f in frames),
        "damaged_frames": sum(f.setting is None or len(f.packets) < 2 for f in frames),
        "track": track,
    }

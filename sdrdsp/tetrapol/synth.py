"""Made-up TETRAPOL carriers, for tests and demos without a radio.

The generator builds real downlink timing: rounds of 200 frames with the cell's own message in
its places, frames that call (made-up) radios, and the signalling between them, where the cells
next door are named, radios are sent to other channels, and fillers take the rest. A traffic
channel carries random bits in place of speech, or repeats one frame while it is at rest.

The bit stream can also be written one octet per bit in the form that TETRAPOL-kit's
`tetrapol_dump` reads, which CI uses to check this encoder against an independent decoder.

Nothing is transmitted: the output is a file. A call that is marked as encrypted carries the
number of a key that does not exist; there is no cipher anywhere in this package.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from .. import fastfft
from . import coding, link, phy

MAX_SECONDS = 60.0
MAX_RATE = 20e6
MAX_SAMPLES = 40_000_000  # one recording, about 320 MB
NEAR_EVERY = 60  # signalling frames between two messages about the cells next door
FIRST_HZ, STEP_HZ = 360_005_000.0, 10_000.0  # channel 0 and the raster of the made-up networks


def channel_number(hz: float) -> int:
    """The number of a channel in the made-up networks."""
    return round((hz - FIRST_HZ) / STEP_HZ)


@dataclass(frozen=True)
class Carrier:
    """One base station carrier as the generator should invent it."""

    hz: float
    scrambling: int = 1
    info: link.SystemInfo | None = None  # a control channel says this. None: a traffic channel
    neighbours: tuple[link.Neighbour, ...] = ()
    grants: tuple[link.Grant, ...] = ()  # the channels it sends radios to, in turn
    own: tuple[link.OwnChannel, ...] = ()  # the channels it keeps for data and signalling
    busy: float = 0.3  # share of messages among the signalling, the rest are fillers
    used: float = 1.0  # share of the time that a traffic channel is in use, at the beginning
    data: bool = False  # signalling all the time, and no cell that names itself
    direction: str = phy.DOWN
    level_db: float = 0.0


def _filler(r: np.random.Generator) -> list[bytes]:
    """A message to nobody: 40 bits of a sequence, taken from any place of it."""
    s = [0, 0, 0, 0, 1]
    while len(s) < 40:
        s.append(s[-3] ^ s[-5])
    at = int(r.integers(40))
    rest = np.packbits(np.roll(s[::-1], -at).astype(np.uint8)).tobytes()
    return [link.NOBODY + bytes([link.DATAGRAM]) + rest]


def _datagram(content: bytes, address: bytes = link.EVERYBODY) -> list[bytes]:
    head = b"\x00" if len(content) <= 2 else bytes([0, len(content)])
    return link.split(address + bytes([link.DATAGRAM]) + head + content)


def _to_a_radio(r: np.random.Generator, content: bytes) -> list[bytes]:
    """A message in a connection with a radio that does not exist."""
    address = bytes([0x10 | int(r.integers(16)), int(r.integers(256))])
    return link.split(address + bytes([0x00, 0x20 | 0x1B, 0x11, len(content)]) + content)


def _sent_to(r: np.random.Generator, g: link.Grant) -> list[bytes]:
    """Radios are sent to a channel: a group when the call is clear or not, one radio for data."""
    number = [g.channel >> 8, g.channel & 0xFF, 0, g.scrambling]
    if g.encrypted is None:
        return _to_a_radio(r, bytes([link.DATA_CHANNEL, 0, *number]))
    key = 0x13 if g.encrypted else 0x10
    if r.random() < 0.5:
        group = [int(r.integers(16)), int(r.integers(256)), 1]
        return _datagram(bytes([link.GROUP_CALL, *group, *number, key]))
    return _to_a_radio(r, bytes([link.CALL, 0, *number, key, *(0,) * 8]))


def _signalling(c: Carrier, r: np.random.Generator):
    """The blocks of the signalling channel, one after the other, without an end."""
    sent = 0
    news = [link.neighbours_content(list(c.neighbours))] if c.neighbours else []
    for use in ("control", "data"):
        if mine := [o for o in c.own if o.use == use]:
            news.append(link.own_channels_content(mine))
    every = NEAR_EVERY // max(1, len(news))
    told, since = 0, every
    while True:
        if news and since >= every:
            since = 0
            parts = _datagram(news[told % len(news)])
            told += 1
        elif r.random() >= c.busy:
            parts = _filler(r)
        elif c.grants and r.random() < 0.5:
            parts = _sent_to(r, c.grants[sent % len(c.grants)])
            sent += 1
        else:  # signalling of another sort, with random content
            size = int(r.choice([1, 6, 14, 30]))
            parts = _to_a_radio(r, bytes([0x3F]) + r.bytes(size))
        ready = link.frame_up(parts)
        since += len(ready)
        yield from ready


def frame_bits(c: Carrier, seconds: float, seed: int = 1, start: int | None = None) -> np.ndarray:
    """The bits of `seconds` of a carrier. `start`: its first frame in the round of 200."""
    r = np.random.default_rng(seed)
    count = max(1, math.ceil(seconds / phy.FRAME_S))
    first = int(r.integers(link.SUPERFRAME)) if start is None else start
    if c.data:
        sent = _signalling(c, r)
        return np.concatenate([coding.encode_data(next(sent), c.scrambling) for _ in range(count)])
    if c.info is None:
        talk = round(c.used * count)
        said = [coding.encode_voice(r.integers(0, 2, 122), c.scrambling) for _ in range(talk)]
        rest = np.concatenate([[0, 0], r.integers(0, 2, 64), [0, 0]]).astype(np.uint8)
        return np.concatenate(said + [coding.encode_data(rest, c.scrambling)] * (count - talk))
    said = {}
    for second in (False, True):
        facts = {**vars(c.info), "second_half": second}
        said[second] = link.frame_up(_datagram(link.SystemInfo(**facts).content()))
    signalling = _signalling(c, r)
    out = []
    for i in range(count):
        n = (first + i) % link.SUPERFRAME
        kind = link.channel_of(n, c.info.second_paging)
        if kind == "cell":
            bits = said[n >= 100][n % 100]
        elif kind == "signalling":
            bits = next(signalling)
        else:  # calls radios that do not exist
            pair = [0, 0] if kind == "access" else [1, n % 2]
            bits = np.concatenate([pair, r.integers(0, 2, 64), [0, 0]]).astype(np.uint8)
        out.append(coding.encode_data(bits, c.scrambling))
    return np.concatenate(out)


def steps(bits: np.ndarray) -> np.ndarray:
    """The stream as sent, each bit against the one before it: what `tetrapol_dump` reads."""
    bits = np.asarray(bits, np.uint8)
    return bits ^ np.concatenate([[0], bits[:-1]]).astype(np.uint8)


def scene(
    carriers: list[Carrier],
    centre_hz: float,
    rate: float = 2.048e6,
    seconds: float = 3.0,
    snr_db: float | None = 25.0,
    seed: int = 1,
) -> np.ndarray:
    """Several carriers in one recording, with noise once.

    snr_db is that of a carrier of 0 dB in 8 kHz, its bit rate: energy per bit over noise.
    """
    if not 2 * phy.KEEP_HZ <= rate <= MAX_RATE:
        raise ValueError(f"rate must be {2 * phy.KEEP_HZ / 1000:g} kS/s to {MAX_RATE / 1e6:g} MS/s")
    if not 0 < seconds <= MAX_SECONDS or round(seconds * rate) > MAX_SAMPLES:
        raise ValueError("too long: shorten the recording or lower the rate")
    n = round(seconds * rate)
    m = round(seconds * phy.WORK_RATE)
    spec = np.zeros(n, complex)
    power = 0.02
    half = min(m, n) // 2
    bins = np.arange(-half, half)
    r = np.random.default_rng(seed)
    for i, c in enumerate(carriers):
        away = c.hz - centre_hz
        if abs(away) > rate / 2 - phy.KEEP_HZ and rate > 2 * phy.KEEP_HZ:
            raise ValueError(f"{c.hz / 1e6:g} MHz lies outside the recording")
        bits = frame_bits(c, seconds + phy.FRAME_S, seed + i)
        late = int(r.integers(phy.SPS * coding.FRAME_BITS))  # nobody waits for the recording
        x = phy.modulate(bits, c.direction, phase=float(r.uniform(0, 6)))[late : late + m]
        x = x * math.sqrt(power * 10 ** (c.level_db / 10))
        spec[(bins + round(away * n / rate)) % n] += np.fft.fft(x)[bins] * (n / m)
    x = fastfft.ifft(spec)
    if snr_db is not None:
        sigma = math.sqrt(power / 10 ** (snr_db / 10) / phy.BIT_RATE * rate / 2)
        x = x + r.normal(0, sigma, n) + 1j * r.normal(0, sigma, n)
    return x.astype(np.complex64)

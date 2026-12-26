"""Packets at 9600 baud (G3RUH), the usual telemetry of amateur satellites.

The bits shift the carrier directly, scrambled so that no long run of equal bits
occurs (x^17 + x^12 + 1), coded as changes (NRZI) and framed as AX.25, as APRS is.
How they are read from FM audio:

1. A low pass a little over half the baud rate, and the slow part (the
   transmitter's or the radio's frequency error) taken off.
2. The bit clock comes from the squared signal: it has a line at the baud rate,
   whose phase says where the middle of each bit is. Averaged over CLOCK_BITS
   bits it follows a transmitter whose clock is off, and survives noise.
3. Slicers at several levels, since noise clicks and an off-centre filter move
   the zero. Then the scrambler and the frames of afsk_rx.py, with its repair of
   a weak bit: a wrong bit of the line is six wrong bits after the scrambler.

    sdrdsp downlink pass.sigmf-meta out --freq 436.925M --mode fsk

numpy only.
"""

from __future__ import annotations

import bisect
import itertools

import numpy as np

from . import afsk_rx, fastfft

CLOCK_BITS = (256, 96)  # the bit clock is an average over this many bits: long for
# weak signals, short for a transmitter whose clock is far off
SLOW_BITS = 80  # the zero level likewise
LEVELS = (0.0, -0.25, 0.25)  # slicers, of the mean level
SAME_S = 0.005  # two copies of one packet begin at the same moment
MIN_BITS = 200
NAMES = afsk_rx.NAME
OPEN = 0.45  # spread of the bits' levels: 0.25 to 0.35 for data, 0.5 and more for noise
NOISE = 0.55  # the same over LOOK bits, with room for a packet that begins there
LOOK = 200
WEAK = 10  # line bits tried one by one in a frame whose check fails ...
PAIRS = 6  # ... and two at once among the weakest of them


def lowpass(x: np.ndarray, rate: float, edge: float) -> np.ndarray:
    n = fastfft.good_size(x.size)
    f = np.arange(n // 2 + 1) * (rate / n)
    fall = np.clip((1.3 * edge - f) / (0.6 * edge), 0, 1)
    mask = (np.sin(np.pi / 2 * fall) ** 2).astype(np.float32)
    padded = np.concatenate((x, np.zeros(n - x.size, np.float32))).astype(np.float32, copy=False)
    return fastfft.irfft(fastfft.rfft(padded) * mask, n)[: x.size]


def _box(x: np.ndarray, n: int) -> np.ndarray:
    n = min(max(1, n), x.size)
    total = np.cumsum(np.concatenate(([0.0], x.astype(np.float64))))
    k = np.arange(x.size)
    lo, hi = np.maximum(0, k - n // 2), np.minimum(x.size, k + n - n // 2)
    return (total[hi] - total[lo]) / (hi - lo)


def shape(audio: np.ndarray, rate: float, baud: float) -> np.ndarray:
    """The audio without clicks, noise above the bits and slow drift."""
    x = np.asarray(audio, np.float32)
    sps = rate / baud
    # A click of the demodulator is far larger than any bit. The size is that of
    # the moment: a packet may stand between long stretches of silence.
    x = x - np.median(x)
    size = 4 * _box(np.abs(x), round(CLOCK_BITS[0] * sps)).astype(np.float32)
    x = np.clip(x, -size, size)
    x = lowpass(x, rate, 0.55 * baud)
    return x - _box(x, round(SLOW_BITS * sps)).astype(np.float32)


def symbols(
    x: np.ndarray, rate: float, baud: float, clock_bits: int = CLOCK_BITS[0]
) -> tuple[np.ndarray, np.ndarray]:
    """(level in the middle of each bit, its time in seconds) of shaped audio."""
    sps = rate / baud
    n = np.arange(x.size)
    line = x * x * np.exp(-2j * np.pi * np.mod(n / sps, 1.0))
    line = _box(line.real, round(clock_bits * sps)) + 1j * _box(line.imag, round(clock_bits * sps))
    # The line is strongest in the middle of a bit: bit k is where n / sps + early = k.
    early = np.unwrap(np.angle(line)) / (2 * np.pi)
    count = n / sps + early
    count = np.maximum.accumulate(count)
    whole = np.arange(np.ceil(count[0]), np.floor(count[-1]) + 1)
    at = np.interp(whole, count, n)
    return _between(x, at), at / rate


def _between(x: np.ndarray, at: np.ndarray) -> np.ndarray:
    """x between samples, by a curve through the four around it."""
    i = np.clip(at.astype(np.int64), 1, x.size - 3)
    t = (at - i).astype(np.float32)
    a, b, c, d = x[i - 1], x[i], x[i + 1], x[i + 2]
    return b + 0.5 * t * (c - a + t * (2 * a - 5 * b + 4 * c - d + t * (3 * (b - c) + d - a)))


def spread(level: np.ndarray) -> float:
    """How unequal the bits are: small for data, 0.5 and more for noise."""
    size = np.abs(level)
    return float(size.std() / (size.mean() or 1.0))


def data_near(level: np.ndarray) -> np.ndarray:
    """Per bit: is there data within LOOK bits of it?"""
    n = max(1, level.size // LOOK)
    size = np.abs(level[: n * LOOK] if level.size >= LOOK else level).reshape(n, -1)
    data = size.std(axis=1) < NOISE * size.mean(axis=1)
    near = data.copy()
    near[1:] |= data[:-1]
    near[:-1] |= data[1:]
    return near[np.minimum(np.arange(level.size) // LOOK, n - 1)]


def plain(line: np.ndarray, scrambled: bool = True) -> np.ndarray:
    """Line bits (0, 1) to data bits: the changes, then the scrambler."""
    same = np.empty(line.size, np.uint8)
    same[:1] = 1
    same[1:] = line[1:] == line[:-1]
    if not scrambled:
        return same
    out = same.copy()
    out[12:] ^= same[:-12]
    out[17:] ^= same[:-17]
    return out


def _frames(level: np.ndarray, at: np.ndarray, scrambled: bool) -> list[dict]:
    line = (level > 0).astype(np.uint8)
    bits = plain(line, scrambled)
    bits[~data_near(level)] = 0  # no flags in noise: ten times less work
    text = (bits + 48).tobytes().decode()
    found = afsk_rx.hdlc_frames(text, times=at, repair=False, names=NAMES)
    known = {round(f["time"], 3) for f in found}
    flags = afsk_rx.flags(text)
    for k, a in enumerate(flags):
        lo = a + 8
        end = flags[k + 1] if k + 1 < len(flags) else len(text)
        if end - lo < afsk_rx.MIN_FRAME * 8 or round(float(at[lo]), 3) in known:
            continue
        got = _open_end(text[lo : lo + _LONGEST], level[lo : lo + _LONGEST + LOOK])
        if got is not None:
            found.append({"frame": got, "repaired": 0, "time": float(at[lo])})
            continue
        if k + 1 == len(flags) or end - lo > _LONGEST or spread(level[lo:end]) > OPEN:
            continue
        # The check fails: change the weakest bits of the line, one or two at once.
        first = max(0, lo - 18)
        weak = first + np.argsort(np.abs(level[first:end]), kind="stable")[:WEAK]
        picks = [(p,) for p in weak.tolist()] + list(
            itertools.combinations(weak[:PAIRS].tolist(), 2)
        )
        for pick in picks:
            line[list(pick)] ^= 1
            part = plain(line[first : end + 8], scrambled)[lo - first :]
            line[list(pick)] ^= 1
            when = np.full(part.size + 8, at[lo])
            fixed = afsk_rx.hdlc_frames(
                np.concatenate((_FLAG, part)), times=when, repair=False, names=NAMES
            )
            if fixed:
                found += [{**f, "repaired": len(pick)} for f in fixed]
                break
    return found


def _open_end(text: str, level: np.ndarray) -> bytes | None:
    """The frame at the start of `text` when the flag behind it is damaged or was
    never sent (some transmitters stop too early): its check bytes say where it
    ends. Behind that end there must be almost a flag, or no more data."""
    stop = text.find("1111111")  # not possible inside a frame
    bits = text[: stop if stop >= 0 else len(text)].replace("111110", "11111")
    whole = len(bits) // 8 * 8
    if whole < afsk_rx.MIN_FRAME * 8:
        return None
    a = np.frombuffer(bits[:whole].encode(), np.uint8) - 48
    data = np.packbits(a, bitorder="little").tobytes()[: afsk_rx.MAX_FRAME]
    if afsk_rx.ax25_decode(data, NAMES) is None:
        return None
    crc = 0xFFFF
    for n, byte in enumerate(data, 1):
        crc = afsk_rx.crc_register(bytes((byte,)), crc)
        if crc != afsk_rx.GOOD_RESIDUE or n < afsk_rx.MIN_FRAME:
            continue
        end = _stuffed(text, 8 * n)
        wrong = sum(x != y for x, y in zip(text[end : end + 8], "01111110", strict=False))
        after = level[end + 8 : end + 8 + LOOK]
        if wrong <= 2 or after.size < LOOK // 2 or spread(after) > OPEN:
            return data[: n - 2]
    return None


def _stuffed(text: str, bits: int) -> int:
    """Where the first `bits` data bits end in `text`, which has stuffed zeros."""
    ones = k = 0
    while bits and k < len(text):
        bits -= 1
        ones = ones + 1 if text[k] == "1" else 0
        k += 1
        if ones == 5:
            k += 1  # the stuffed zero
            ones = 0
    return k


_LONGEST = afsk_rx.MAX_FRAME * 8 * 6 // 5 + 8
_FLAG = np.array([0, 1, 1, 1, 1, 1, 1, 0], np.uint8)


def decode_audio(
    audio: np.ndarray, rate: float, baud: float = 9600.0, t0: float = 0.0, scrambled: bool = True
) -> list[dict]:
    """Every AX.25 frame in FM audio, as afsk_rx.decode_audio gives them, with
    the bytes of the frame under `frame`."""
    if np.asarray(audio).size < MIN_BITS * rate / baud:
        return []
    found = []
    x = shape(audio, rate, baud)
    for clock_bits in CLOCK_BITS:
        level, at = symbols(x, rate, baud, clock_bits)
        size = _box(np.abs(level), CLOCK_BITS[0]).astype(np.float32)
        for part in LEVELS:
            found += _frames(level - part * size, t0 + at, scrambled)
    # The unrepaired copy of a packet counts, whatever another slicer made of it.
    found.sort(key=lambda f: f["repaired"])
    out: list[dict] = []
    taken: list[float] = []
    for f in found:
        near = bisect.bisect_left(taken, f["time"] - SAME_S)
        if near < len(taken) and taken[near] < f["time"] + SAME_S:
            continue
        row = afsk_rx.ax25_decode(f["frame"], NAMES)
        if row is None:
            continue
        bisect.insort(taken, f["time"])
        out.append(
            {"time": round(f["time"], 3), **row, "repaired": f["repaired"], "frame": f["frame"]}
        )
    return sorted(out, key=lambda f: f["time"])


# -- the other way round, for tests ------------------------------------------------


def modulate(frames: list[bytes], rate: float, baud: float = 9600.0, gap_s: float = 0.05):
    """FM audio (-1 to 1) of frames that carry their check bytes (afsk.ax25_frame)."""
    from .afsk import _hdlc_bits

    out = [np.zeros(round(gap_s * rate), np.float32)]
    for frame in frames:
        shift, level, line = 0, 0, []
        for bit in _hdlc_bits(frame, flags=40):
            bit ^= (shift >> 11 & 1) ^ (shift >> 16 & 1)
            shift = (shift << 1 | bit) & 0x1FFFF
            level ^= bit ^ 1
            line.append(2.0 * level - 1.0)
        line = np.asarray(line, np.float32)
        n = round(line.size * rate / baud)
        out.append(line[np.minimum((np.arange(n) * baud / rate).astype(int), line.size - 1)])
        out.append(np.zeros(round(gap_s * rate), np.float32))
    x = np.concatenate(out)
    f = np.abs(np.fft.rfftfreq(x.size, 1 / rate))
    soft = np.exp(-np.log(2) / 2 * (f / (0.5 * baud)) ** 2)  # Gaussian, BT 0.5
    return np.fft.irfft(np.fft.rfft(x) * soft, x.size).astype(np.float32)

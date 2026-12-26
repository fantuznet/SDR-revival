"""SSTV pictures (slow-scan television) out of FM audio, as satellites and the ISS send them.

A picture is a tone that slides between 1500 Hz (black) and 2300 Hz (white), one
line after the other, with a 1200 Hz pulse in each line. Most satellites send
Robot 36 (36 seconds), the ISS PD 120 or Robot 36, SONATE-2 Martin 1.

    sdrdsp sstv pass.sigmf-meta --freq 437.625M --out pictures
    sdrdsp sstv audio.wav

How a picture is read:

1. The tone's frequency over any stretch of time is the angle of the sum of
   z[n] * conj(z[n - 1]), with z the tone moved to 0 Hz. Loud samples count more
   than weak ones in this sum, which holds in noise where the average of the
   momentary frequencies does not.
2. The header (two long 1900 Hz tones and eight bits) names the mode and the
   first line. A pass often begins inside a picture, or a fade takes the header:
   so the pulses alone find a picture as well, at the rate of the lines.
3. The pulses of all lines together give the start and the exact length of a
   line. A straight line through them needs no pulse to be clean by itself, and
   it takes out the slant of a transmitter whose clock is off.

Modes and timing: J. L. Barber, "Proposal for SSTV Mode Specifications" (2000).
numpy only. Memory follows the length of the audio: 0.4 MB a second.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

import numpy as np

from . import fastfft

SYNC, BLACK, CENTRE, WHITE = 1200.0, 1500.0, 1900.0, 2300.0
RATE = 12_000.0  # the tone is read at about this rate
HALF_BAND = 1000.0  # Hz around CENTRE that count
BLOCK = 1 << 19
MARGIN = 4096
LEADER_S, BREAK_S, BIT_S = 0.3, 0.010, 0.030
HEADER_S = 2 * LEADER_S + BREAK_S + 10 * BIT_S  # with the start and the stop bit
STEP_S = 0.001  # grid on which pulses are looked for
MAX_SLANT = 1e-3  # how far the transmitter's clock may be off
MIN_LINES = 24  # clear lines in a row: fewer are no picture
CLEAR = 0.45  # share of the ideal pulse, average over LOOK lines
LOOK = 9
SMOOTH_S = 0.0005  # a pixel is read over at least this long
MAX_PICTURES = 60


@dataclass(frozen=True)
class Mode:
    """Times in seconds, from the start of the line's 1200 Hz pulse."""

    name: str
    vis: int
    width: int
    height: int
    period: float  # one pulse to the next
    pulse: float
    scans: tuple[tuple[str, float, float], ...]  # channel, start, length
    rows: int = 1  # lines of the picture between two pulses
    first: float = 0.0  # end of the header to the first pulse

    @property
    def seconds(self) -> float:
        return self.period * self.height / self.rows


def _martin(name: str, vis: int, scan: float) -> Mode:
    pulse, gap = 4.862e-3, 0.572e-3
    at = [pulse + gap + k * (scan + gap) for k in range(3)]
    scans = tuple((c, t, scan) for c, t in zip("GBR", at, strict=True))
    return Mode(name, vis, 320, 256, pulse + gap + 3 * (scan + gap), pulse, scans)


def _scottie(name: str, vis: int, scan: float) -> Mode:
    # The pulse stands before red, in the middle of the line. One more comes first.
    pulse, gap = 9e-3, 1.5e-3
    scans = (("G", -2 * scan - gap, scan), ("B", -scan, scan), ("R", pulse + gap, scan))
    period = pulse + 3 * (scan + gap)
    return Mode(name, vis, 320, 256, period, pulse, scans, first=pulse + 2 * (gap + scan))


def _pd(name: str, vis: int, width: int, height: int, scan: float) -> Mode:
    # Two lines of brightness share one of colour.
    pulse, gap = 20e-3, 2.08e-3
    scans = tuple((c, pulse + gap + k * scan, scan) for k, c in enumerate(("Y", "V", "U", "Y2")))
    return Mode(name, vis, width, height, pulse + gap + 4 * scan, pulse, scans, rows=2)


MODES = {
    m.name: m
    for m in (
        # Robot 36 sends red minus luminance with one line, blue with the next.
        Mode("Robot 36", 8, 320, 240, 0.150, 9e-3, (("Y", 12e-3, 88e-3), ("UV", 106e-3, 44e-3))),
        Mode(
            "Robot 72", 12, 320, 240, 0.300, 9e-3,
            (("Y", 12e-3, 138e-3), ("V", 156e-3, 69e-3), ("U", 231e-3, 69e-3)),
        ),
        _martin("Martin 1", 44, 146.432e-3),
        _martin("Martin 2", 40, 73.216e-3),
        _scottie("Scottie 1", 60, 138.240e-3),
        _scottie("Scottie 2", 56, 88.064e-3),
        _scottie("Scottie DX", 76, 345.600e-3),
        _pd("PD 50", 93, 320, 256, 91.520e-3),
        _pd("PD 90", 99, 320, 256, 170.240e-3),
        _pd("PD 120", 95, 640, 496, 121.600e-3),
        _pd("PD 160", 98, 512, 400, 195.584e-3),
        _pd("PD 180", 96, 640, 496, 183.040e-3),
        _pd("PD 240", 97, 640, 496, 244.480e-3),
        _pd("PD 290", 94, 800, 616, 228.800e-3),
    )
}  # fmt: skip
BY_VIS = {m.vis: m for m in MODES.values()}
# What is looked for without a header, unless the caller knows the mode.
HEADERLESS = ("Robot 36", "PD 120", "Martin 1", "Scottie 1")


def mode_named(text: str) -> Mode:
    """'robot36', 'PD120' or 'Martin M1' as a mode."""
    key = "".join(c for c in text.lower() if c.isalnum())
    for mode in MODES.values():
        name = mode.name.lower().replace(" ", "")
        if key in (name, name.replace("martin", "martinm").replace("scottie", "scotties")):
            return mode
    raise ValueError(f"unknown SSTV mode {text!r} (known: {', '.join(MODES)})")


# -- the tone ---------------------------------------------------------------------


class Tone:
    """The picture's tone: its frequency over any stretch of time."""

    def __init__(self, audio: np.ndarray, rate: float):
        step = max(1, int(rate // RATE))
        self.rate = rate / step
        audio = np.asarray(audio, np.float32)
        out = np.empty(-(-audio.size // step), np.complex64)
        # Even multiples of `step`, so that every block gives whole samples.
        hop, margin = BLOCK // step * step, MARGIN // step * step
        for start in range(0, audio.size, hop):
            lo = max(0, start - margin)
            part = audio[lo : start + hop + margin]
            n = np.arange(lo, lo + part.size, dtype=np.float64)
            z = part * np.exp(-2j * np.pi * np.mod(CENTRE / rate * n, 1.0)).astype(np.complex64)
            f = np.abs(np.fft.fftfreq(z.size, 1 / rate))
            fall = np.clip((HALF_BAND + 200 - f) / 200, 0, 1).astype(np.float32)
            y = fastfft.ifft(fastfft.fft(z) * fall)
            first = start // step
            keep = y[start - lo : start - lo + hop : step]
            out[first : first + keep.size] = keep
        turns = np.empty(out.size + 1, np.complex128)
        turns[0] = 0
        if out.size:
            turns[1] = 0
            np.cumsum(out[1:] * np.conj(out[:-1]), out=turns[2:])
        self.turns = turns
        self.seconds = out.size / self.rate

    def _at(self, seconds: np.ndarray) -> np.ndarray:
        """The running sum at any moment, between samples by a straight line."""
        x = np.clip(np.asarray(seconds) * self.rate, 0, self.turns.size - 1.001)
        i = x.astype(np.int64)
        part = x - i
        return self.turns[i] * (1 - part) + self.turns[i + 1] * part

    def sums(self, start, length: float) -> np.ndarray:
        start = np.asarray(start, np.float64)
        return self._at(start + length) - self._at(start)

    def hz(self, start, length: float) -> np.ndarray:
        """The tone in Hz over [start, start + length] (seconds)."""
        return CENTRE + np.angle(self.sums(start, length)) * self.rate / (2 * np.pi)

    def loud(self) -> np.ndarray:
        """Running sum of the loudness, on the same grid as `turns`."""
        steps = np.abs(np.diff(self.turns))
        return np.concatenate(([0.0], np.cumsum(steps)))


# -- pulses -----------------------------------------------------------------------


def _pulses(tone: Tone, length: float) -> np.ndarray:
    """How much [t, t + length] looks like the 1200 Hz pulse of a line, from 0
    to 1, for t on a grid of STEP_S. The tone before and after must be higher."""
    t = np.arange(0, max(0.0, tone.seconds - length), STEP_S)
    if not t.size:
        return np.zeros(0, np.float32)
    inside = tone.hz(t, length)
    beside = np.minimum(
        tone.hz(t - 0.6 * length, 0.4 * length), tone.hz(t + 1.2 * length, 0.4 * length)
    )
    near = np.clip(1 - np.abs(inside - SYNC) / 200, 0, 1)
    return (near * np.clip((beside - inside) / 200, 0, 1)).astype(np.float32)


def _line_up(score: np.ndarray, start: float, period: float, lines: int, reach: float):
    """(start, period, sum) of the straight line through the most pulses.

    start may move by `reach`, the period by MAX_SLANT."""
    k = np.arange(lines)
    moves = np.arange(-reach, reach + STEP_S / 2, STEP_S)
    drift = STEP_S / max(1, lines - 1)  # the last line moves by one step
    steps = min(round(MAX_SLANT * period / drift), 400)
    best = (-1.0, start, period)
    for s in np.arange(-steps, steps + 1, 2 if steps > 40 else 1):
        p = period + s * drift
        at = np.rint((start + moves[:, None] + k * p) / STEP_S).astype(np.int64)
        good = (at >= 0) & (at < score.size)
        total = np.where(good, score[np.clip(at, 0, score.size - 1)], 0).sum(axis=1)
        i = int(total.argmax())
        if total[i] > best[0]:
            best = (float(total[i]), start + float(moves[i]), p)
    return best[1], best[2], best[0]


def _clear(score: np.ndarray, start: float, period: float, lines: int) -> np.ndarray:
    """For each line, whether the pulses around it are there."""
    at = np.rint((start + np.arange(lines) * period) / STEP_S).astype(np.int64)
    # A pulse one step beside its place counts as well.
    around = np.stack([at - 1, at, at + 1])
    good = (around >= 0) & (around < score.size)
    each = np.where(good, score[np.clip(around, 0, max(0, score.size - 1))], 0).max(axis=0)
    return np.convolve(each, np.ones(LOOK) / LOOK, "same") >= CLEAR


# -- headers ----------------------------------------------------------------------


def _headers(tone: Tone) -> list[tuple[float, Mode]]:
    """(end of the header, mode) of every header."""
    t = np.arange(0, max(0.0, tone.seconds - HEADER_S), 2 * STEP_S)
    if not t.size:
        return []
    edge = 0.02  # stay off the changes of tone
    one = tone.hz(t + edge, LEADER_S - 2 * edge)
    two = tone.hz(t + LEADER_S + BREAK_S + edge, LEADER_S - 2 * edge)
    bits_at = t + 2 * LEADER_S + BREAK_S
    begin = tone.hz(bits_at + 0.005, BIT_S - 0.010)
    after = tone.hz(bits_at + 9 * BIT_S + 0.005, BIT_S - 0.010)
    off = np.abs(one - CENTRE) + np.abs(two - CENTRE) + np.abs(begin - SYNC) + np.abs(after - SYNC)
    fits = (np.abs(one - CENTRE) < 70) & (np.abs(two - CENTRE) < 70)
    fits &= (np.abs(begin - SYNC) < 130) & (np.abs(after - SYNC) < 130)
    out: list[tuple[float, Mode]] = []
    left = np.flatnonzero(fits)
    while left.size:
        near = left[left <= left[0] + round(0.1 / (2 * STEP_S))]
        left = left[near.size :]
        # The change from the leader to the start bit is the sharpest mark.
        at = float(t[near[int(off[near].argmin())]]) + 2 * LEADER_S + BREAK_S
        fine = at + np.arange(-0.012, 0.0121, STEP_S / 2)
        drop = tone.hz(fine - 0.008, 0.008) - tone.hz(fine, 0.008)
        at = float(fine[int(drop.argmax())])
        middle = at + BIT_S * np.arange(1, 9) + 0.005
        bits = tone.hz(middle, BIT_S - 0.010) < SYNC  # 1100 Hz is a one
        value = int(sum(int(b) << i for i, b in enumerate(bits[:7])))
        mode = BY_VIS.get(value)
        if mode is not None and int(bits.sum()) % 2 == 0:
            out.append((at + 10 * BIT_S, mode))
    return out


# -- a picture ----------------------------------------------------------------------


def _levels(tone: Tone, starts: np.ndarray, scan: tuple[str, float, float], width: int):
    """Lines x pixels of one channel, 0 (black) to 255 (white)."""
    _, begin, length = scan
    pixel = length / width
    window = max(1.5 * pixel, SMOOTH_S)
    middle = begin + (np.arange(width) + 0.5) * pixel
    hz = tone.hz(starts[:, None] + middle - window / 2, window)
    return np.clip((hz - BLACK) * 255 / (WHITE - BLACK), 0, 255).astype(np.float32)


def _rgb(y: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    """Barber's colours: brightness from 16 to 235, differences around 128."""
    y, u, v = 1.164 * (y - 16), u - 128, v - 128
    rgb = np.stack([y + 1.596 * v, y - 0.392 * u - 0.813 * v, y + 2.017 * u], axis=-1)
    return np.clip(np.rint(rgb), 0, 255).astype(np.uint8)


def _draw(tone: Tone, mode: Mode, start: float, period: float, lines: int) -> np.ndarray:
    starts = start + np.arange(lines) * period
    got = {scan[0]: _levels(tone, starts, scan, mode.width) for scan in mode.scans}
    if "R" in got:
        return np.rint(np.stack([got[c] for c in "RGB"], axis=-1)).astype(np.uint8)
    if "UV" in got:  # Robot 36: the tone before the colour says which one comes
        gap = tone.hz(starts + 0.101, 0.0035)
        odd = gap > CENTRE
        if np.count_nonzero(odd[1::2]) + np.count_nonzero(~odd[::2]) < lines / 2:
            odd = np.arange(lines) % 2 == 0
        else:
            odd = np.arange(lines) % 2 == 1
        u, v = (_every_other(got["UV"], which) for which in (odd, ~odd))
        return _rgb(got["Y"], u, v)
    if mode.rows == 2:
        rows = np.empty((2 * lines, mode.width, 3), np.uint8)
        rows[0::2] = _rgb(got["Y"], got["U"], got["V"])
        rows[1::2] = _rgb(got["Y2"], got["U"], got["V"])
        return rows
    return _rgb(got["Y"], got["U"], got["V"])


def _every_other(rows: np.ndarray, which: np.ndarray) -> np.ndarray:
    """A colour that only every other line has: the nearest line before that has it."""
    have = np.flatnonzero(which)
    if not have.size:
        return np.full_like(rows, 128)
    at = np.searchsorted(have, np.arange(len(rows)), side="right") - 1
    return rows[have[np.clip(at, 0, None)]]


@dataclass
class Picture:
    mode: Mode
    time: float  # seconds from the start of the audio to the first line
    pixels: np.ndarray  # rows x columns x 3
    clear: np.ndarray  # for each row, whether the signal was there
    header: bool

    @property
    def rows(self) -> int:
        return int(np.count_nonzero(self.clear))

    @property
    def share(self) -> float:
        """How much of a whole picture came through."""
        return self.rows / self.mode.height


def _trim(clear: np.ndarray) -> slice:
    seen = np.flatnonzero(clear)
    return slice(int(seen[0]), int(seen[-1]) + 1)


def _picture(tone, score, mode: Mode, start: float, lines: int, reach: float, header: bool):
    start, period, _ = _line_up(score, start, mode.period, lines, reach)
    clear = _clear(score, start, period, lines)
    if np.count_nonzero(clear) * mode.rows < MIN_LINES:
        return None
    if not header:  # only the part that was heard; its place in the picture is unknown
        part = _trim(clear)
        start, lines, clear = start + part.start * period, part.stop - part.start, clear[part]
    # The score marks the pulse itself, `scans` count from its start: the same.
    pixels = _draw(tone, mode, start, period, lines)
    return Picture(mode, start, pixels, np.repeat(clear, mode.rows), header)


def _without_header(tone: Tone, scores: dict, modes, taken: list[tuple[float, float]]):
    """Pictures whose header was not heard: rows of pulses at a mode's distance."""
    free = []
    at = 0.0
    for a, b in [*sorted(taken), (tone.seconds, tone.seconds)]:
        if a - at > 2.0:
            free.append((at, a))
        at = max(at, b)
    out = []
    for lo, hi in free:
        ranked = []
        for mode in modes:
            score = scores[mode.pulse]
            part = score[round(lo / STEP_S) : round(hi / STEP_S)]
            if part.size * STEP_S < MIN_LINES * mode.period / mode.rows:
                continue
            ranked += [(count, mode, t) for t, count in _runs(part, mode.period)]
        # The mode that explains the most pulses first.
        used: list[tuple[float, float]] = []
        for lines, mode, t in sorted(ranked, key=lambda r: -r[0]):
            t0, t1 = lo + t, lo + t + lines * mode.period
            if any(t0 < b and a < t1 for a, b in used):
                continue
            whole = min(lines, mode.height // mode.rows)
            got = _picture(tone, scores[mode.pulse], mode, t0, whole, 3 * STEP_S, False)
            if got is not None:
                used.append((t0, t1))
                out.append(got)
    return out


def _runs(score: np.ndarray, period: float) -> list[tuple[float, int]]:
    """(time of the first pulse, lines) where pulses follow each other at `period`."""
    grid = period / STEP_S
    rows = int((score.size - 2) // grid)
    if rows < LOOK:
        return []
    width = round(grid)
    at = np.rint(np.arange(rows)[:, None] * grid).astype(np.int64) + np.arange(width)
    fold = score[np.clip(at, 0, score.size - 1)]
    # Average over LOOK lines: noise does not repeat, a picture's pulses do. The
    # pulse may wander by a step within them, so take the larger of neighbours.
    wide = np.maximum(np.maximum(fold, np.roll(fold, 1, axis=1)), np.roll(fold, -1, axis=1))
    total = np.cumsum(np.vstack([np.zeros((1, width), np.float32), wide]), axis=0, dtype=np.float64)
    mean = (total[LOOK:] - total[:-LOOK]) / LOOK
    column = mean.argmax(axis=1)
    strong = mean[np.arange(mean.shape[0]), column] >= CLEAR
    out = []
    i = 0
    while i < strong.size:
        if not strong[i]:
            i += 1
            continue
        j, gap, last = i, 0, i
        while j + 1 < strong.size and gap < 4 * LOOK:
            j += 1
            move = abs(int(column[j]) - int(column[last]))
            if strong[j] and min(move, width - move) <= 3:
                last, gap = j, 0
            elif strong[j] and gap == 0:
                break  # another picture begins
            else:
                gap += 1
        out.append((i * period + int(column[i]) * STEP_S, last - i + LOOK))
        i = last + 1
    return out


def decode(audio: np.ndarray, rate: float, modes=HEADERLESS) -> list[Picture]:
    """Every picture in FM audio, oldest first. `modes`: what to look for where
    no header was heard (names)."""
    tone = Tone(audio, rate)
    known = [MODES[m] if m in MODES else mode_named(m) for m in modes]
    headers = _headers(tone)
    lengths = {m.pulse for m in known} | {m.pulse for _, m in headers}
    scores = {length: _pulses(tone, length) for length in lengths}
    found, taken = [], []
    for i, (end, mode) in enumerate(headers):
        until = headers[i + 1][0] - HEADER_S if i + 1 < len(headers) else tone.seconds
        lines = mode.height // mode.rows
        got = _picture(tone, scores[mode.pulse], mode, end + mode.first, lines, 0.012, True)
        if got is None:
            continue
        found.append(got)
        taken.append((end - HEADER_S, min(until, end + mode.first + lines * mode.period)))
        if len(found) >= MAX_PICTURES:
            break
    if known:
        found += _without_header(tone, scores, known, taken)
    return sorted(found, key=lambda p: p.time)[:MAX_PICTURES]


# -- the other way round, for tests and examples ----------------------------------------


def encode(pixels: np.ndarray, mode: Mode | str, rate: float = 48_000, header: bool = True):
    """The tone's frequency in Hz over time for a picture (rows x columns x 3, uint8)."""
    mode = mode if isinstance(mode, Mode) else mode_named(mode)
    if pixels.shape != (mode.height, mode.width, 3):
        raise ValueError(f"{mode.name} needs {mode.width} x {mode.height} pixels")
    head = HEADER_S if header else 0.0
    lines = mode.height // mode.rows
    begin = head + mode.first
    hz = np.full(round((begin + lines * mode.period + 0.05) * rate), BLACK, np.float32)

    def tone(start: float, length: float, value) -> None:
        a, b = round(start * rate), round((start + length) * rate)
        if np.ndim(value):
            hz[a:b] = value[np.minimum((np.arange(b - a) * len(value)) // (b - a), len(value) - 1)]
        else:
            hz[a:b] = value

    if header:
        tone(0, LEADER_S, CENTRE)
        tone(LEADER_S, BREAK_S, SYNC)
        tone(LEADER_S + BREAK_S, LEADER_S, CENTRE)
        at = 2 * LEADER_S + BREAK_S
        bits = [mode.vis >> i & 1 for i in range(7)]
        bits.append(sum(bits) % 2)
        for i, value in enumerate([SYNC, *(1100.0 if b else 1300.0 for b in bits), SYNC]):
            tone(at + i * BIT_S, BIT_S, value)
        if mode.first:
            tone(head, mode.pulse, SYNC)
    r, g, b = (pixels[..., i].astype(np.float32) for i in range(3))
    planes = {
        "R": r, "G": g, "B": b,
        "Y": 16 + (65.738 * r + 129.057 * g + 25.064 * b) / 256,
        "V": 128 + (112.439 * r - 94.154 * g - 18.285 * b) / 256,
        "U": 128 + (-37.945 * r - 74.494 * g + 112.439 * b) / 256,
    }  # fmt: skip
    planes = {k: BLACK + v * (WHITE - BLACK) / 255 for k, v in planes.items()}
    for i in range(lines):
        t = begin + i * mode.period
        tone(t, mode.pulse, SYNC)
        for channel, start, length in mode.scans:
            row = i * mode.rows
            if channel == "UV":
                pair = slice(row // 2 * 2, row // 2 * 2 + 2)
                tone(t + start - 6e-3, 4.5e-3, WHITE if i % 2 else BLACK)
                tone(t + start - 1.5e-3, 1.5e-3, CENTRE)
                value = planes["U" if i % 2 else "V"][pair].mean(axis=0)
            elif mode.rows == 2 and channel in "UV":
                value = planes[channel][row : row + 2].mean(axis=0)
            elif channel == "Y2":
                value = planes["Y"][row + 1]
            else:
                value = planes[channel][row]
            tone(t + start, length, value)
    return hz


def sound(hz: np.ndarray, rate: float = 48_000) -> np.ndarray:
    """A tone of that frequency, from -1 to 1."""
    return np.sin(2 * np.pi * np.mod(np.cumsum(hz, dtype=np.float64) / rate, 1.0)).astype(
        np.float32
    )


def png(pixels: np.ndarray) -> bytes:
    """Rows x columns x 3 as a PNG file."""
    rows, columns, _ = pixels.shape

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    raw = np.zeros((rows, 1 + 3 * columns), np.uint8)
    raw[:, 1:] = np.ascontiguousarray(pixels, np.uint8).reshape(rows, -1)
    head = struct.pack(">IIBBBBB", columns, rows, 8, 2, 0, 0, 0)
    body = zlib.compress(raw.tobytes(), 6)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", body) + chunk(b"IEND", b"")

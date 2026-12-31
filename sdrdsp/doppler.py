"""Where every signal of a recorded satellite pass was, moment by moment.

    sdrdsp doppler pass.sigmf-meta --json
    sdrdsp doppler pass.sigmf-meta --picture pass.png

A satellite is heard higher while it comes nearer and lower while it goes away:
at 437 MHz up to 10 kHz each way. That curve belongs to its orbit alone, so it says
when the satellite was nearest, how near, and which satellite it was. This part only
measures. sdrbox compares the measurements with the orbits (satdoppler.py).

1. The spectrum of the whole recording, a row every quarter of a second, each
   divided by the noise: `spectrum`.
2. In each row, what stands out of the noise at the width that suits it best, from
   a Morse line to 14 kHz: a burst of 0.3 s is enough. Lines that stay at one
   frequency for most of the recording are left out: `find`.
3. The middle of each one from its centre of gravity, with an honest error:
   30 Hz for a strong line, some 100 Hz for a weak burst at 9600 baud. Two lines at
   the same time may be the two tones of slow data: their middle counts as well.

One look is [seconds, Hz from the recording's middle, its error in Hz, dB over the
noise in its own width, width in Hz]. numpy only; memory follows the length of the
recording: 60 kB a second at 125 kHz, 200 kB at 400 kHz and more.
"""

from __future__ import annotations

import json
import math
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import fastfft, iqscan, sigmf_io

ROW_S = 0.26
MAX_ROWS = 4000  # a longer recording gets longer rows
BIN_HZ = 31.0
SPAN_HZ = 400e3  # looked at, around the middle: the ISS sends pictures and packets 275 kHz apart
WIDTHS = (100.0, 500.0, 1500.0, 4000.0, 8000.0, 14000.0)
SURE = 5.2  # standard deviations over the noise
BLOCK_ROWS = 256  # searched at once: the search takes ten times the memory of its rows
PER_ROW = 4  # signals looked for in one row and width
LOOK_S = 1.0  # a longer signal gives one look for each of these
MAX_LOOKS = 3000
STEADY = 0.5  # a line in this part of all rows comes from the ground or the radio
SMOOTH_HZ = 2500.0  # the noise is as smooth as this
PICTURE = 1000, 640  # most columns (time) and rows (frequency)
DARK, STEP_DB = 0.6, 0.1  # of the picture: black up to here, then one grey step each
LINE_HZ = 550.0  # no wider: a carrier, Morse or one tone of slow data
TONES_HZ = 800.0, 6000.0  # so far apart are two tones of one signal
ALIKE_DB = 6.0
HANN = 1.5  # bins that one bin's noise fills


@dataclass
class Spectrum:
    """Power over the noise, less 1: rows x bins, the lowest frequency first."""

    over: np.ndarray
    row_s: float
    bin_hz: float
    looks: float  # independent spectra averaged in a row
    middle: float  # the recording's, Hz
    seconds: float
    steady: np.ndarray  # bins of lines that stay where they are

    @property
    def hz(self) -> np.ndarray:
        n = self.over.shape[1]
        return (np.arange(n) - n // 2) * self.bin_hz


def _quantile(p: float, freedom: float) -> float:
    """Of a mean of squares with that many degrees of freedom (Wilson, Hilferty)."""
    z = {0.25: -0.6745, 0.5: 0.0}[p]
    a = 2 / (9 * freedom)
    return (1 - a + z * math.sqrt(a)) ** 3


def _running_median(x: np.ndarray, width: int) -> np.ndarray:
    half = max(1, width // 2)
    padded = np.pad(x, half, mode="reflect")
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, 2 * half + 1), axis=1)


def spectrum(source, span: float = SPAN_HZ) -> Spectrum:
    """The recording as rows of its spectrum, the noise taken as 1."""
    with iqscan.open_pair(source) as (mf, iq, size):
        datatype, rate, middle = iqscan.read_metadata(mf)
        count = iqscan.sample_count(size, datatype)
        n = 1 << max(8, round(math.log2(rate / BIN_HZ)))
        hop = n // 2
        frames = (count - n) // hop + 1
        if frames < 8:
            raise ValueError("The recording is too short")
        seconds = count / rate
        each = max(2, round(max(ROW_S, seconds / MAX_ROWS) * rate / hop))
        rows = frames // each
        half = min(n // 2 - 1, math.ceil(span / 2 / (rate / n)))
        keep = np.arange(-half, half + 1) % n
        power = np.zeros((rows, keep.size), np.float32)
        window = np.hanning(n).astype(np.float32)
        iq.seek(0)
        tail = iqscan.read_samples(iq, n - hop, datatype)
        few = max(1, (1 << 20) // hop)  # frames transformed at once
        for a in range(0, rows * each, few):
            k = min(few, rows * each - a)
            x = np.concatenate((tail, iqscan.read_samples(iq, k * hop, datatype)))
            tail = x[k * hop :].copy()
            view = np.lib.stride_tricks.sliding_window_view(x, n)[::hop][:k]
            p = fastfft.power(view * window, axis=1)[:, keep]
            np.add.at(power, (a + np.arange(k)) // each, p.astype(np.float32))
    looks = each * 0.9 if each > 1 else 1.0  # neighbours share half of their samples
    bin_hz = rate / n
    # The radio's and the filter's shape: the quiet quarter of each bin, smooth over
    # frequency. Then the level of each row: gain that changes, a noisy minute.
    # A radio's constant sits in the middle bins and would spoil neither.
    free = 2 * looks
    shape = np.percentile(power, 25, axis=0) / _quantile(0.25, free)
    shape = np.maximum(_running_median(shape, round(SMOOTH_HZ / bin_hz)), 1e-30)
    power /= shape.astype(np.float32)
    level = np.median(power, axis=1) / _quantile(0.5, free)
    power /= np.maximum(level, 1e-30)[:, None].astype(np.float32)
    power -= 1
    s = Spectrum(power, each * hop / rate, bin_hz, looks, middle, seconds, np.zeros(0, bool))
    s.steady = _steady(s)
    return s


def _steady(s: Spectrum) -> np.ndarray:
    """Lines at one frequency in most rows. Their bins say nothing afterwards."""
    there = (s.over > 5 / math.sqrt(s.looks)).mean(axis=0) > STEADY
    # A signal that is wider than a line is not one of these.
    wide = np.convolve(there, np.ones(25), "same") > 15
    there &= ~wide
    spread = np.convolve(there, np.ones(5), "same") > 0
    middle = s.over.shape[1] // 2
    spread[middle - 1 : middle + 2] = True  # what the radio itself puts there
    s.over[:, spread] = 0
    return spread


def _sure(mean: np.ndarray, freedom: float) -> np.ndarray:
    """How many standard deviations a mean of the noise lies over 1 by chance."""
    a = 2 / (9 * freedom)
    return (np.cbrt(np.maximum(1 + mean, 0)) - (1 - a)) / math.sqrt(a)


def _candidates(s: Spectrum, sure: float) -> np.ndarray:
    """[row, bin, width in bins, sureness] of what stands out, by row, the surest first."""
    parts = [_search(s, a, sure) for a in range(0, s.over.shape[0], BLOCK_ROWS)]
    return np.concatenate(parts) if parts else np.zeros((0, 4))


def _search(s: Spectrum, first: int, sure: float) -> np.ndarray:
    over = s.over[first : first + BLOCK_ROWS]
    rows, bins = over.shape
    total = np.concatenate(
        (np.zeros((rows, 1), np.float32), np.cumsum(over, axis=1, dtype=np.float64)), axis=1
    )
    out = []
    for width in WIDTHS:
        w = max(1, round(width / s.bin_hz)) | 1
        if w >= bins // 2:
            continue
        mean = (total[:, w:] - total[:, :-w]) / w  # its middle is bin k + w // 2
        z = _sure(mean, 2 * s.looks * max(1.0, w / HANN)).astype(np.float32)
        row = np.arange(rows)
        for _ in range(PER_ROW):
            k = np.argmax(z, axis=1)
            best = z[np.arange(k.size), k]
            on = best > sure
            if not on.any():
                break
            row, k, best = row[on], k[on], best[on]
            out.append(np.column_stack((first + row, k + w // 2, np.full(k.size, w), best)))
            z = z[on]
            near = np.abs(np.arange(z.shape[1])[None, :] - k[:, None]) < w
            z[near] = 0
    if not out:
        return np.zeros((0, 4))
    found = np.concatenate(out)
    found = found[np.lexsort((-found[:, 3], found[:, 0]))]
    # The same signal is seen at several widths: the one it fits best is the surest.
    kept = []
    for row in np.split(found, np.flatnonzero(np.diff(found[:, 0])) + 1):
        have: list[np.ndarray] = []
        for c in row:
            if all(abs(c[1] - h[1]) > (c[2] + h[2]) / 2 for h in have):
                have.append(c)
        kept += have
    return np.asarray(kept)


def _middle(s: Spectrum, rows: slice, k: float, w: float) -> tuple[float, float, float] | None:
    """(bin, its error, power over the noise in the width) of a signal near bin k."""
    x = s.over[rows].mean(axis=0, dtype=np.float64)
    looks = s.looks * max(1, rows.stop - rows.start)
    half = max(2.0, 0.65 * w)
    for _ in range(8):
        lo, hi = max(0, math.floor(k - half)), min(x.size, math.ceil(k + half) + 1)
        part, at = x[lo:hi], np.arange(lo, hi)
        total = float(part.sum())
        if hi - lo < 3 or total <= 0:
            return None
        new = float((part * at).sum()) / total
        if not lo <= new <= hi - 1:
            return None
        done = abs(new - k) < 0.02
        k = new
        if done:
            break
    noise = ((at - k) ** 2 * (1 + np.maximum(part, 0)) ** 2).sum() * HANN / looks
    return k, math.sqrt(noise) / total, total / (hi - lo)


def find(s: Spectrum, sure: float = SURE) -> list[list[float]]:
    """All looks at signals, in the order of time."""
    found = _candidates(s, sure)
    chains: list[dict] = []
    open_: list[dict] = []
    most = max(1, round(LOOK_S / s.row_s))
    for row, k, w, z in found:
        r = int(row)
        open_ = [c for c in open_ if c["last"] >= r - 1 and r - c["first"] < most]
        # The next row of the same signal? It moves by 200 Hz a second at most.
        reach = max(1.0, 0.35 * max(w, 3) + 200 * s.row_s / s.bin_hz)
        for c in open_:
            if c["last"] == r - 1 and abs(c["k"] - k) < reach and 0.3 < w / c["w"] < 3.5:
                c["last"] = r
                if z > c["z"]:
                    c.update(k=k, w=w, z=z)
                break
        else:
            chains.append({"first": r, "last": r, "k": k, "w": w, "z": z})
            open_.append(chains[-1])
    chains.sort(key=lambda c: -c["z"])
    middle = s.over.shape[1] // 2
    looks = []
    for c in chains[:MAX_LOOKS]:
        got = _middle(s, slice(c["first"], c["last"] + 1), c["k"], c["w"])
        if got is None:
            continue
        k, error, mean = got
        looks.append(
            [
                round((c["first"] + c["last"] + 1) / 2 * s.row_s, 2),
                round((k - middle) * s.bin_hz, 1),
                round(max(5.0, error * s.bin_hz), 1),
                round(10 * math.log10(max(mean, 1e-3)), 1),
                round(c["w"] * s.bin_hz),
            ]
        )
    looks += _pairs(looks)
    looks.sort()
    return looks[:MAX_LOOKS]


def _pairs(looks: list[list[float]]) -> list[list[float]]:
    """The middle between two lines that are there at the same time.

    Slow data (1200 baud and less) often comes as two tones that stand apart, some
    kHz, and stronger than what is between them. The frequency of the transmitter is
    the middle; the tones alone would be two signals, each with a gap here and there."""
    lines = sorted((p for p in looks if p[4] <= LINE_HZ), key=lambda p: p[0])
    out = []
    for i, a in enumerate(lines):
        for b in lines[i + 1 :]:
            if b[0] - a[0] > LOOK_S / 2:
                break
            apart = abs(b[1] - a[1])
            if TONES_HZ[0] <= apart <= TONES_HZ[1] and abs(a[3] - b[3]) <= ALIKE_DB:
                out.append(
                    [
                        round((a[0] + b[0]) / 2, 2),
                        round((a[1] + b[1]) / 2, 1),
                        round(math.hypot(a[2], b[2]) / 2 + 0.03 * apart, 1),
                        max(a[3], b[3]),
                        round(apart + LINE_HZ),
                    ]
                )
    return out


# -- the picture --------------------------------------------------------------------


def picture(s: Spectrum, size: tuple[int, int] = PICTURE) -> np.ndarray:
    """dB over the noise as grey steps of STEP_DB: frequency down from the top, time
    to the right. The loudest moment of a column shows, so that no burst is lost."""
    rows, bins = s.over.shape
    across = -(-rows // size[0])
    down = -(-bins // size[1])
    x = s.over[:, : bins // down * down].reshape(rows, -1, down).mean(axis=2)
    x = np.pad(x, ((0, -rows % across), (0, 0)), constant_values=-1)
    x = x.reshape(-1, across, x.shape[1]).max(axis=1)
    db = 10 * np.log10(np.maximum(1 + x, 1))
    # The noise's own flicker stays dark, more of it where fewer bins are averaged.
    dark = max(DARK, 10 * math.log10(1 + 2.2 / math.sqrt(s.looks * down / HANN)))
    return np.clip((db - dark) / STEP_DB, 0, 255).astype(np.uint8).T[::-1]


def png(grey: np.ndarray) -> bytes:
    """Rows x columns as a grey PNG file."""
    rows, columns = grey.shape

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (
            struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
        )

    raw = np.zeros((rows, 1 + columns), np.uint8)
    raw[:, 1:] = grey
    head = struct.pack(">IIBBBBB", columns, rows, 8, 0, 0, 0, 0)
    body = zlib.compress(raw.tobytes(), 9)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def measure(source, out: str | Path | None = None, span: float = SPAN_HZ) -> dict:
    """Everything as one document; the picture goes to `out`."""
    return tell(spectrum(source, span), Path(source).name, out)


def tell(s: Spectrum, name: str, out: str | Path | None = None) -> dict:
    looks = find(s)
    doc = {
        "event": "doppler",
        "recording": name,
        "middle": s.middle,
        "seconds": round(s.seconds, 2),
        "row_s": round(s.row_s, 4),
        "looks": looks,
    }
    if out is not None:
        grey = picture(s)
        Path(out).write_bytes(png(grey))
        down = -(-s.over.shape[1] // PICTURE[1])
        across = -(-s.over.shape[0] // PICTURE[0])
        top = (s.over.shape[1] // down * down - s.over.shape[1] // 2 - 0.5) * s.bin_hz
        doc["picture"] = {
            "file": Path(out).name,
            "width": grey.shape[1],
            "height": grey.shape[0],
            # The edges of the picture: Hz from the middle, and seconds.
            "top_hz": round(top, 1),
            "bottom_hz": round(top - grey.shape[0] * down * s.bin_hz, 1),
            "end_s": round(grey.shape[1] * across * s.row_s, 2),
            "step_db": STEP_DB,
        }
    return doc


def add_parser(sub) -> None:
    p = sub.add_parser(
        "doppler", help="where each signal of a recorded satellite pass was, moment by moment"
    )
    p.add_argument("recording", help="a .sigmf-meta file")
    p.add_argument("--picture", metavar="FILE", help="write the whole pass as a grey PNG")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_doppler)


def cmd_doppler(args) -> None:
    try:
        sigmf_io.paths(args.recording)
        got = measure(args.recording, args.picture)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"sdrdsp doppler: {exc}") from None
    if args.json:
        print(json.dumps(got))
        return
    print(f"{len(got['looks'])} looks at signals in {got['seconds']:.0f} s")
    for t, hz, error, db, width in got["looks"]:
        at = (got["middle"] + hz) / 1e6
        print(f"{t:7.1f} s  {at:.6f} MHz  ±{error:.0f} Hz  {db:+.0f} dB in {width} Hz")

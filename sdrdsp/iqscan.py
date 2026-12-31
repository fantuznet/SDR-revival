"""Find the narrow signals in a wideband recording and cut each one out.

One radio sees 2 to 20 MHz at once, so one short recording can hold every
repeater of a band slice, or every weather balloon in range. A scan reads the
file twice in blocks. The first pass averages a sparse spectrum and keeps
narrow signals that stand out of the noise. The second cuts all of them out
with one FFT per block. Memory follows the block size and the number of
signals, not the file size.

Shared by the DMR scan (sdrdsp.dmr) and the weather balloon scan
(sdrdsp.sonde). The recording is a SigMF pair, opened without following links
and checked for changes during the scan.
"""

from __future__ import annotations

import json
import math
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

import numpy as np

from . import boxdirs, fastfft, sigmf_io
from .units import parse_hz

MAX_METADATA = 256 * 1024
MIN_RATE, MAX_RATE = 24_000, 20_000_000

CHANNEL_HALF_HZ = 6250  # half a 12.5 kHz channel
CHANNEL_RATE = 48_000  # what each signal is brought to
MAX_SIGNALS = 64
THRESHOLD_DB = 8.0
GAP_RATIO = 10 ** (-4 / 10)  # the gaps beside a 12.5 kHz channel are 4 dB down
SEGMENTS = 64  # looks at the spectrum, spread over the recording
FRAMES = 8  # FFT frames in each
MAX_STACK = 1 << 22  # samples transformed at once while cutting signals out (32 MB)


def _windows_check(path: Path) -> None:
    """Windows lacks dir_fd. Reject junctions and other reparse points too."""
    for part in [*path.parents, path]:
        if getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Use a recording without links or junctions")


def _fingerprint(st):
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError("Needs regular SigMF files with no other links")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


@contextmanager
def open_pair(path):
    """Hold both handles throughout the scan, rejecting replacement or growth."""
    with ExitStack() as stack:
        data, meta = sigmf_io.paths(os.path.abspath(path))
        directory = None
        if os.name != "nt":
            directory = boxdirs._open_dir(data.parent)
            stack.callback(os.close, directory)

        def inspect(p):
            if directory is None:
                _windows_check(p)
                return _fingerprint(p.lstat())
            return _fingerprint(os.stat(p.name, dir_fd=directory, follow_symlinks=False))

        def acquire(p):
            original = inspect(p)
            flags = boxdirs._FILE_FLAGS | getattr(os, "O_BINARY", 0)
            fd = os.open(p if directory is None else p.name, flags, dir_fd=directory)
            f = stack.enter_context(os.fdopen(fd, "rb"))
            if original != _fingerprint(os.fstat(fd)):
                raise ValueError("Recording changed while opening")
            return f, original

        mf, before_meta = acquire(meta)
        iq, before_data = acquire(data)
        yield mf, iq, before_data[2]
        if directory is not None:
            current = boxdirs._open_dir(data.parent)
            stack.callback(os.close, current)
            if not os.path.samestat(os.fstat(current), os.fstat(directory)):
                raise ValueError("Recording folder changed during the scan")
        for f, p, before in [(mf, meta, before_meta), (iq, data, before_data)]:
            if inspect(p) != before or _fingerprint(os.fstat(f.fileno())) != before:
                raise ValueError("Recording changed during the scan")


def read_metadata(f):
    """Datatype, sample rate and centre frequency of a plain SigMF capture."""
    return read_capture(f)[:3]


def read_capture(f):
    """As read_metadata, also returning the validated single capture for its timestamp."""
    raw = f.read(MAX_METADATA + 1)
    if len(raw) > MAX_METADATA:
        raise ValueError("SigMF metadata exceeds 256 KiB")
    try:
        doc = json.loads(raw)
        g = doc["global"]
        captures = doc["captures"]
        if not isinstance(captures, list) or len(captures) != 1:
            raise ValueError
        capture = captures[0]
        if (
            capture.get("core:sample_start") != 0
            or capture.get("core:header_bytes", 0)
            or g.get("core:num_channels", 1) != 1
            or g.get("core:trailing_bytes", 0)
            or g.get("core:offset", 0)
        ):
            raise ValueError
        datatype = g["core:datatype"]
        if datatype not in sigmf_io.DATATYPES:
            raise ValueError
        rate = parse_hz(g["core:sample_rate"])
        centre = parse_hz(capture["core:frequency"])
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError, RecursionError):
        raise ValueError("Expected one SigMF IQ capture starting at sample zero") from None
    if not MIN_RATE <= rate <= MAX_RATE or centre <= 0:
        raise ValueError("Need a positive centre frequency and 24 kS/s to 20 MS/s")
    return datatype, rate, centre, capture


def read_lost(f) -> dict:
    """What the same metadata says is missing in the whole recording (sigmf_io.lost)."""
    f.seek(0)
    return sigmf_io.lost(json.loads(f.read(MAX_METADATA))["global"])


def sample_count(size, datatype):
    bps, _ = sigmf_io.DATATYPES[datatype]
    if size % bps:
        raise ValueError("Incomplete IQ sample at the end of the recording")
    return size // bps


def read_samples(f, count, datatype):
    """Read exactly count IQ samples as complex64, centred on zero."""
    bps, dtype = sigmf_io.DATATYPES[datatype]
    data = f.read(count * bps)
    if len(data) != count * bps:
        raise ValueError("Recording truncated during the scan")
    values = np.frombuffer(data, dtype=dtype).astype(np.float32)
    if datatype == "cu8":
        values -= 127.5
    if datatype == "cf32_le" and not np.all(np.abs(values) <= 1e12):
        raise ValueError("Invalid floating point IQ sample")
    return values.view(np.complex64)


def looks(f, start: int, count: int, bps: int, datatype: str, rate: float):
    """(power spectrum with the centre in the middle, DC level) of short pieces spread
    over the recording. The spectra leave the DC level out."""
    nfft = 1 << max(6, math.ceil(math.log2(rate / 800)))
    size = min(nfft * FRAMES, count // nfft * nfft)
    if not size:
        raise ValueError("The recording is too short to scan")
    many = min(SEGMENTS, count // size)
    window = np.hanning(nfft).astype(np.float32)
    for i in range(many):
        f.seek(start + (count - size) * i // max(1, many - 1) * bps)
        frames = read_samples(f, size, datatype).reshape(-1, nfft)
        mean = frames.mean(dtype=complex)
        frames = (frames - np.complex64(mean)) * window
        yield np.fft.fftshift(fastfft.power(frames).sum(axis=0)), mean


def spectrum(f, start: int, count: int, bps: int, datatype: str, rate: float):
    """Averaged power spectrum (centre in the middle), its bin width and the DC level.

    Zero-IF radios add a constant, a spike at the tuned frequency that would
    hide a channel there. It is left out of the spectrum.
    """
    power, means = zip(*looks(f, start, count, bps, datatype, rate), strict=True)
    total = np.sum(power, axis=0, dtype=np.float64)
    return total, rate / total.size, np.complex64(np.mean(means))


def _smooth(power: np.ndarray, width: int) -> np.ndarray:
    return np.convolve(power, np.ones(width) / width, mode="same")


def signals(
    power: np.ndarray, bin_hz: float, half_hz: float = CHANNEL_HALF_HZ
) -> list[tuple[float, float]]:
    """[(offset Hz, dB over the noise)] of narrow signals, strongest first.

    A 12.5 kHz channel leaves gaps 6.25 kHz (`half_hz`) to either side of its
    centre, even between two occupied neighbours. Wider signals fill them.
    """
    n = len(power)
    wide = _smooth(power, max(1, round(1.28 * half_hz / bin_hz)))
    narrow = _smooth(power, max(1, round(0.64 * half_hz / bin_hz)))
    floor = float(np.median(wide)) or 1e-30
    gap = round(half_hz / bin_hz)
    edge = math.ceil(half_hz / bin_hz)
    at = np.arange(edge, n - edge)
    level = wide[at]
    loud = level >= floor * 10 ** (THRESHOLD_DB / 10)
    below = narrow[np.clip(at - gap, 0, n - 1)] <= GAP_RATIO * level
    above = narrow[np.clip(at + gap, 0, n - 1)] <= GAP_RATIO * level
    found = at[loud & below & above]
    kept: list[int] = []
    for i in found[np.argsort(-wide[found], kind="stable")]:
        if all(abs(int(i) - k) * bin_hz >= 1.44 * half_hz for k in kept):
            kept.append(int(i))
            if len(kept) > MAX_SIGNALS:
                break
    return [((i - n // 2) * bin_hz, 10 * math.log10(wide[i] / floor)) for i in kept]


def extract(
    f,
    start: int,
    count: int,
    datatype: str,
    rate: float,
    offsets,
    constant=0,
    out_hz: float = CHANNEL_RATE,
    keep_hz: float = 9_000,
    stop_hz: float = 20_000,
):
    """Cut channels out of the recording by overlap-save. Returns IQ, rate, exact offsets.

    Each comes at about `out_hz` samples a second, whole up to `keep_hz` beside
    its centre and gone from `stop_hz` on.
    """
    n = 1 << max(9, math.ceil(math.log2(rate / 16)))
    m = min(n, 8 * round(out_hz / 8 * n / rate))
    out_rate = rate * m / n
    shifts = [round(offset * n / rate) for offset in offsets]
    stop = min(stop_hz, out_rate / 2)
    keep = min(keep_hz, 0.7 * stop)
    out = np.zeros((len(shifts), blocks(count, n) * (3 * m // 4)), np.complex64)
    done = 0
    for y in cuts(f, start, count, datatype, rate, shifts, (n, m), (keep, stop), constant):
        out[:, done : done + y.shape[1]] = y
        done += y.shape[1]
    length = min(out.shape[1], int(count * m / n))
    return out[:, :length], out_rate, [k * rate / n for k in shifts]


def blocks(count: int, n: int) -> int:
    return math.ceil(count / (n - n // 4))


def cuts(f, start, count, datatype, rate, shifts, sizes, edges, constant=0):
    """The channels in pieces, one after the other: arrays of channel x samples.

    `shifts` are the centres in FFT bins, `sizes` the FFT lengths before and
    after (their ratio is the decimation, both multiples of 8), `edges` where
    the filter begins to fall and where it reaches zero, in Hz beside the
    centre. The last piece runs over the end with silence.
    """
    n, m = sizes
    keep_hz, stop = edges
    f_bins = np.abs(np.fft.fftfreq(m, n / rate / m))
    fall = np.clip((stop - f_bins) / (stop - keep_hz), 0, 1)
    mask = (np.sin(np.pi / 2 * fall) ** 2 * (m / n)).astype(np.float32)
    bins = np.fft.ifftshift(np.arange(m) - m // 2)
    picks = [(bins + k) % n for k in shifts]
    edge, hop = n // 8, n - n // 4
    total = blocks(count, n)
    keep = 3 * m // 4
    # Several blocks at once give the FFT's threads something to share.
    stack = min(total, max(1, MAX_STACK // n))
    x = np.zeros((stack, n), np.complex64)
    f.seek(start)
    left = count
    for first in range(0, total, stack):
        used = min(stack, total - first)
        out = np.empty((len(shifts), used * keep), np.complex64)
        for i in range(used):
            # Row i covers samples b * hop - edge onwards; the first edge is silence.
            b = first + i
            have = 2 * edge if b else edge
            if b:
                x[i, :have] = x[i - 1, n - have :]  # row -1: the end of the last stack
            fresh = min(left, n - have)
            x[i, have : have + fresh] = read_samples(f, fresh, datatype) - constant
            x[i, have + fresh :] = 0
            left -= fresh
        whole = fastfft.fft(x[:used])
        at = np.arange(first, first + used) * hop - edge
        for c, (k, pick) in enumerate(zip(shifts, picks, strict=True)):
            turn = np.exp(-2j * np.pi * (k * at % n) / n).astype(np.complex64)
            y = fastfft.ifft(whole[:, pick] * mask)[:, m // 8 : m // 8 + keep]
            out[c] = (y * turn[:, None]).ravel()
        yield out

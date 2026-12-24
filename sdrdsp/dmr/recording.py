"""Bounded single-channel SigMF reader for the DMR monitor."""

import json
import math
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

import numpy as np

from .. import boxdirs, sigmf_io
from ..units import parse_hz
from .receiver import CHANNEL_HALF_HZ, MAX_SAMPLES, MAX_SECONDS, analyse

MAX_METADATA = 256 * 1024
BLOCK = 262_144
MAX_RATE = 20_000_000
MIN_RATE = 24_000


def _windows_check(path: Path) -> None:
    """Windows lacks dir_fd. Reject junctions and other reparse points too."""
    for part in [*path.parents, path]:
        if getattr(part.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("Use a recording without links or junctions")


def _fingerprint(st):
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError("DMR requires regular SigMF files with no other links")
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns


@contextmanager
def _pair(path):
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


def _metadata(f):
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
    return datatype, rate, centre


def _sample_count(size, datatype):
    bps, _ = sigmf_io.DATATYPES[datatype]
    if size % bps:
        raise ValueError("Incomplete IQ sample at the end of the recording")
    return size // bps


def _samples(f, count, datatype):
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


def _channel(f, size, datatype, rate, offset):
    """Mix to zero and decimate in blocks with a two-stage moving average."""
    count = min(_sample_count(size, datatype), MAX_SAMPLES, int(MAX_SECONDS * rate))
    factor = max(1, int(rate / 48_000))
    output = np.empty(count // factor, dtype=np.complex64)
    # Each output is a triangular sum across two blocks of factor samples.
    ramp = np.arange(1, factor + 1, dtype=np.float32) / factor
    tail = 0j
    for i in range(0, len(output), BLOCK // factor):
        n = min(len(output) - i, BLOCK // factor)
        samples = _samples(f, n * factor, datatype)
        if offset:
            index = np.arange(i * factor, (i + n) * factor, dtype=float)
            samples *= np.exp((-2j * np.pi * offset / rate) * index)
        if factor == 1:
            output[i : i + n] = samples
            continue
        groups = samples.reshape(n, factor)
        rising = np.sum(groups * ramp, axis=1)
        falling = groups.sum(axis=1) - rising
        falling[0] += tail
        falling[1:] += rising[:-1]
        tail = rising[-1]
        output[i : i + n] = falling / factor
    return output, rate / factor


def scan(path: str | Path, frequency=None) -> dict:
    """Read a bounded prefix of one regular SigMF IQ pair."""
    try:
        with _pair(path) as (mf, data, size):
            datatype, rate, centre = _metadata(mf)
            freq = centre if frequency is None else parse_hz(frequency)
            offset = freq - centre
            if freq <= 0 or not math.isfinite(offset) or abs(offset) + CHANNEL_HALF_HZ > rate / 2:
                raise ValueError("The full 12.5 kHz channel must fit in the recording")
            iq, rate = _channel(data, size, datatype, rate, offset)
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None
    return analyse(iq, rate, freq, "recording")

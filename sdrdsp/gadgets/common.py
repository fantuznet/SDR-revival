"""Small DSP pieces and sample sources shared by the gadgets (numpy only)."""

from __future__ import annotations

import time
from collections.abc import Iterator

import numpy as np

from .. import sigmf_io


class GadgetError(ValueError):
    pass


def mix(iq: np.ndarray, rate: float, offset: float, start: int = 0) -> np.ndarray:
    """Shift a signal `offset` Hz above the centre down to 0 Hz."""
    if not offset:
        return iq.astype(np.complex64, copy=False)
    n = np.arange(start, start + iq.size)
    return (iq * np.exp(-2j * np.pi * offset * n / rate)).astype(np.complex64)


def lowpass(iq: np.ndarray, rate: float, bw: float) -> np.ndarray:
    """Keep +-bw/2 around 0 Hz (one FFT over the whole block, soft edges)."""
    if bw <= 0 or bw >= rate or iq.size < 16:
        return iq
    n = iq.size
    f = np.fft.fftfreq(n, 1 / rate)
    edge = max(bw * 0.1, rate / n * 4)
    mask = np.clip((bw / 2 + edge - np.abs(f)) / edge, 0.0, 1.0)
    return np.fft.ifft(np.fft.fft(iq) * mask).astype(np.complex64)


def channel(iq, rate, offset, bw, out_rate=None) -> tuple[np.ndarray, float]:
    """Mix, filter and (if out_rate) decimate by an integer factor."""
    y = lowpass(mix(iq, rate, offset), rate, bw)
    if out_rate and out_rate < rate:
        step = max(1, round(rate / out_rate))
        return y[::step], rate / step
    return y, rate


def fm_demod(iq: np.ndarray) -> np.ndarray:
    """Instantaneous frequency in cycles per sample (-0.5..0.5)."""
    if iq.size < 2:
        return np.zeros(0, np.float32)
    d = np.angle(iq[1:] * np.conj(iq[:-1])) / (2 * np.pi)
    return np.concatenate(([d[0]], d)).astype(np.float32)


def smooth(x: np.ndarray, n: int) -> np.ndarray:
    n = max(1, int(n))
    if n == 1 or x.size < n:
        return x
    c = np.cumsum(np.concatenate(([0.0], x.astype(np.float64))))
    out = (c[n:] - c[:-n]) / n
    pad = n // 2
    return np.concatenate((np.full(pad, out[0]), out, np.full(n - 1 - pad, out[-1]))).astype(
        np.float32
    )


def strongest_offset(iq: np.ndarray, rate: float, nfft: int = 4096, skip_dc: float = 0.0):
    """Frequency offset (Hz) of the strongest peak in the averaged spectrum."""
    nfft = min(nfft, 1 << max(4, int(np.log2(max(16, iq.size)))))
    rows = iq.size // nfft
    if rows == 0:
        return 0.0
    seg = iq[: rows * nfft].reshape(rows, nfft) * np.hanning(nfft)
    p = (np.abs(np.fft.fft(seg, axis=1)) ** 2).mean(axis=0)
    f = np.fft.fftfreq(nfft, 1 / rate)
    if skip_dc:
        p = np.where(np.abs(f) < skip_dc, 0.0, p)
    return float(f[int(np.argmax(p))])


def db(x: float) -> float:
    return float(10 * np.log10(max(float(x), 1e-20)))


# -- contiguous sample sources: yield (sample_index, block) -----------------------


def file_blocks(base: str, block: int) -> Iterator[tuple[int, np.ndarray]]:
    meta = sigmf_io.read_meta(base)
    bps, _ = sigmf_io.DATATYPES[meta["datatype"]]
    total = meta["data"].stat().st_size // bps
    for start in range(0, total, block):
        yield start, sigmf_io.read_samples(base, start, block)


def radio_blocks(spec_text, freq, rate, gain, block, settings=(), seconds=None):
    """Contiguous blocks from a radio through SoapySDR (python3-soapysdr)."""
    try:
        import SoapySDR  # type: ignore[import-not-found]
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GadgetError("a radio needs SoapySDR's Python module (python3-soapysdr)") from exc
    from ..devices import parse_spec

    spec = parse_spec(spec_text)
    dev = SoapySDR.Device(spec.soapy_args())
    for key, value in settings:
        dev.writeSetting(key, value)
    dev.setSampleRate(SOAPY_SDR_RX, 0, rate)
    dev.setFrequency(SOAPY_SDR_RX, 0, freq)
    if gain is None:
        dev.setGainMode(SOAPY_SDR_RX, 0, True)
    else:
        dev.setGain(SOAPY_SDR_RX, 0, float(gain))
    st = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
    dev.activateStream(st)
    buf = np.empty(block, np.complex64)
    done, t0 = 0, time.monotonic()
    try:
        while seconds is None or time.monotonic() - t0 < seconds:
            got = 0
            while got < block:
                sr = dev.readStream(st, [buf[got:]], block - got, timeoutUs=1_000_000)
                if sr.ret == -1:
                    raise GadgetError("the radio sends no samples (timeout)")
                if sr.ret > 0:
                    got += sr.ret
            yield done, buf.copy()
            done += block
    finally:
        dev.deactivateStream(st)
        dev.closeStream(st)


def settings_pairs(pairs) -> list[tuple[str, str]]:
    out = []
    for p in pairs or []:
        key, sep, value = p.partition("=")
        if not sep:
            raise GadgetError(f"--setting {p!r}: use key=value")
        out.append((key.strip(), value.strip()))
    return out

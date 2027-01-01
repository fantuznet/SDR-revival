"""Small DSP pieces and sample sources shared by the gadgets (numpy only)."""

from __future__ import annotations

import time
from collections.abc import Iterator

import numpy as np

from .. import sigmf_io, streamloss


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


# -- recordings as audio --------------------------------------------------------

CHUNK_SAMPLES = 1 << 21  # IQ read at a time (16 MB as complex64)
MARGIN = 8192  # IQ samples either side of a chunk for the filter's edges


def wav_audio(path: str, limit_s: float):
    """(rate, generator of float32 audio pieces) of a PCM WAV, first channel."""
    import wave

    try:
        with wave.open(path, "rb") as w:
            rate = float(w.getframerate())
            width, chans = w.getsampwidth(), w.getnchannels()
    except (wave.Error, EOFError) as exc:
        raise GadgetError(f"{path}: not a PCM WAV file ({exc})") from exc
    if width not in (1, 2, 4):
        raise GadgetError(f"{path}: {8 * width}-bit WAV is not supported (8, 16 or 32-bit PCM)")
    dt = {1: np.uint8, 2: "<i2", 4: "<i4"}[width]
    limit = int(limit_s * rate)

    def pieces():
        done = 0
        with wave.open(path, "rb") as w:
            while done < limit:
                raw = w.readframes(min(1 << 18, limit - done))
                if not raw:
                    return
                a = np.frombuffer(raw, dt).astype(np.float32)[::chans]
                if width == 1:
                    a -= 128.0
                done += a.size
                yield a

    return rate, pieces()


def fm_audio(path: str, offset: float, limit_s: float, bw: float, audio_rate: float):
    """(audio rate, generator of FM-demodulated audio pieces) of a SigMF
    recording: the channel `offset` Hz from the centre, `bw` wide, read
    CHUNK_SAMPLES at a time with MARGIN either side for the filter."""
    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    step = max(1, round(rate / audio_rate))
    chunk = max(step, CHUNK_SAMPLES - CHUNK_SAMPLES % step)
    margin = MARGIN - MARGIN % step + step
    limit = int(limit_s * rate)

    def pieces():
        start, prev = 0, None
        while start < limit:
            lo = max(0, start - margin)
            want = min(chunk, limit - start)
            iq = sigmf_io.read_samples(path, lo, want + (start - lo) + margin)
            if iq.size <= start - lo:
                return
            y = lowpass(mix(iq, rate, offset, lo), rate, bw)
            keep = y[start - lo : start - lo + want][::step]
            if keep.size == 0:
                return
            # The phase step across the chunk edge comes from the last sample.
            z = keep if prev is None else np.concatenate(([prev], keep))
            a = fm_demod(z)
            yield a if prev is None else a[1:]
            prev = keep[-1]
            if iq.size < (start - lo) + want:
                return
            start += chunk

    return rate / step, pieces()


def check_channel(path: str, freq: float | None, bw: float) -> tuple[float, float]:
    """(offset of the channel from the recording's centre, its frequency); refuses
    a channel outside the recording."""
    meta = sigmf_io.read_meta(path)
    rate = float(meta["sample_rate"])
    offset = (freq - meta["frequency"]) if freq else 0.0
    if abs(offset) > rate / 2 - bw / 2:
        raise GadgetError(
            f"{freq / 1e6:.4f} MHz is outside this recording "
            f"({meta['frequency'] / 1e6:.4f} MHz +- {rate / 2e6:.3f} MHz)"
        )
    return offset, float(freq or meta["frequency"])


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
    """Contiguous blocks from a radio through SoapySDR (python3-soapysdr). What
    the radio loses is said on stderr; the blocks close up over the gap."""
    try:
        import SoapySDR  # type: ignore[import-not-found]
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX  # type: ignore[import-not-found]
    except ImportError as exc:
        raise GadgetError("a radio needs SoapySDR's Python module (python3-soapysdr)") from exc
    from .. import gainenv, hackrf
    from ..devices import bypass_unused_xb200, driver_settings, parse_spec, start_gain

    spec = parse_spec(spec_text)
    settings = driver_settings(dict(settings))
    dev = SoapySDR.Device(spec.soapy_args())
    for key, value in settings.items():
        dev.writeSetting(key, value)
    bypass_unused_xb200(dev, spec.kind, freq, dict(settings))
    times, width = hackrf.plan(rate) if spec.kind == "hackrf" else (1, 0.0)
    dev.setSampleRate(SOAPY_SDR_RX, 0, rate * times)
    if width:
        dev.setBandwidth(SOAPY_SDR_RX, 0, width)
    dev.setFrequency(SOAPY_SDR_RX, 0, freq)

    def set_stage(name, db):
        dev.setGain(SOAPY_SDR_RX, 0, name, db)

    if gain is None and spec.kind == "hackrf":  # it has no automatic gain
        gain = start_gain(spec.kind, freq - rate / 2, freq + rate / 2)
    if gain is None:
        dev.setGainMode(SOAPY_SDR_RX, 0, True)
        gainenv.after_agc(spec.kind, set_stage)
    else:
        gainenv.set_overall(
            spec.kind,
            gain,
            lambda db: dev.setGain(SOAPY_SDR_RX, 0, db),
            set_stage,
            known=lambda: dev.listGains(SOAPY_SDR_RX, 0),
        )
    st = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
    dev.activateStream(st)
    reader = hackrf.reader(dev, times)
    buf = np.empty(block, np.complex64)
    loss = streamloss.Loss(rate)
    teller = streamloss.Teller(loss)
    done, errors, t0 = 0, 0, time.monotonic()
    try:
        while seconds is None or time.monotonic() - t0 < seconds:
            got = 0
            while got < block:
                sr = reader.readStream(st, [buf[got:]], block - got, timeoutUs=1_000_000)
                if sr.ret == streamloss.TIMEOUT:
                    raise GadgetError("the radio sends no samples (timeout)")
                if sr.ret > 0:
                    got += sr.ret
                    errors = 0
                elif sr.ret != streamloss.OVERFLOW:
                    errors += 1
                    if errors >= streamloss.MAX_ERRORS:
                        raise GadgetError(f"the radio's stream failed (SoapySDR error {sr.ret})")
                if streamloss.told(sr):
                    loss.overflow(time.monotonic() - t0)
            loss.progress(time.monotonic() - t0, done + block)
            teller.tell()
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

"""Live spectrum: power spectra of a radio, a recording or a simulated band,
streamed as JSON lines for the dashboard's live spectrum and waterfall.

    python3 -m sdrdsp spectrum --simulate --freq 433.92M --rate 2.4M
    python3 -m sdrdsp spectrum --source file:rec.sigmf-meta --loop
    python3 -m sdrdsp spectrum --source growing:rec.sigmf-meta --near 1701.3M:3.5M
    python3 -m sdrdsp spectrum --source rtlsdr:serial=00000001 --freq 144.8M --rate 2.4M
    python3 -m sdrdsp spectrum --source rtlsdr --freq 145.75M --near 145.5M:100k

The first line describes the stream, each further line is one row:

    {"type": "start", "frequency": .., "sample_rate": .., "bins": .., "fps": .., "source": ..}
    {"type": "row", "t": 1.2, "min_db": -92.1, "max_db": -31.0, "data": "<base64 uint8 x bins>"}
    {"type": "end", "reason": "end of recording"}

A row is the average of up to --average Hann-windowed FFTs (Welch), fft-
shifted (lowest frequency first) and quantised to 0..255 between min_db and
max_db. That range follows the signal slowly (a few seconds), so the
waterfall's colours stay steady while the dB values stay true: a row's dB in
bin i is min_db + data[i] / 255 * (max_db - min_db).

Levels are dBFS per bin: a full-scale tone on a bin reads 0 dB. Each row
reports the strongest bin (peak_dbfs) and the estimated white noise density
(floor_dbfs_hz) before quantisation. The header
gives "units" and "enbw_bins", the window's equivalent noise bandwidth in
bins (1.5 for Hann), so a reader can turn bins into channel power: the sum of
the bins' linear power across a channel divided by enbw_bins, or a noise
floor per bin into dBFS/Hz (minus 10*log10(enbw_bins * sample_rate / bins)).

A radio's rows also say what was lost on the way here, counted since the
start (streamloss.py): "overflows", how often the radio's driver reported lost
samples, and after a first loss "lost_s", the seconds of signal that never
came, and "lost_first_t" and "lost_last_t", when, on the clock of "t". No
transform goes across a gap: its frame starts again behind it.

--near FREQ:SPAN is for a signal meter. A picture of the band needs a glance
ten times a second: a few FFTs, a few per cent of the signal. A meter wants
all of it, or it misses short pulses and jumps about on weak signals. So with
--near a row averages every sample, up to 3 million a second, and instead of
the picture ("min_db", "max_db", "data") it has

    "near"        "hz" and "step" (Hz of the first bin and between two), then for
                  each bin of the span its level in 1/100 dB: "mean" over the row,
                  "peak" in the strongest 8 ms of it, which finds short pulses
    "noise"       the median bin outside the span (dBFS), "noise_peak" for "peak"
    "full_scale"  the share of samples at the edge of the converter's range:
                  more than a few in a thousand and the levels are too low
    "at"          when the middle of the samples came, on the clock of "t"

A recording plays at its own speed (one row every 1/fps seconds of samples),
so it looks like the live band it was taken from. growing: is a recording that
another program is still writing: each row is its newest samples, so one sees the
level of a satellite while its pass is recorded. Only numpy is needed for
--simulate and recordings; a radio needs SoapySDR's Python module
(python3-soapysdr). Receive only: nothing here can transmit.
"""

from __future__ import annotations

import base64
import json
import math
import os
import sys
import time
from collections.abc import Callable, Iterator

import numpy as np

from . import hackrf, sigmf_io, streamloss
from .units import parse_hz as parse_freq

MAX_BINS = 16384
MIN_BINS = 64
MAX_FPS = 30.0
# How fast the colour range follows the band: about 3 s at 10 rows/s.
RANGE_ALPHA = 0.03
# --near: samples a second that are transformed (an RTL-SDR's 2.4 million are all
# of them), and how long a pulse has to be to show its full level.
NEAR_RATE = 3e6
NEAR_SLICE_S = 0.008
NEAR_MIN_BINS = 4
GROWING_S = 5.0  # a recording that got no samples for so long is over
FULL_SCALE = 0.97  # an 8-bit stick ends at 127/128


class SpectrumError(ValueError):
    pass


def confirm_rate(dev, rx: int, rate: float) -> None:
    """An ignored sample rate would put both frequency and noise density off."""
    try:
        actual = float(dev.getSampleRate(rx, 0))
    except (AttributeError, TypeError, ValueError, RuntimeError) as exc:
        raise SpectrumError("cannot confirm the radio's sample rate") from exc
    if not (actual > 0 and abs(actual - rate) <= 1):
        raise SpectrumError(f"requested {rate:g} S/s, driver reported {actual:g} S/s")


# -- sources: each yields (t, iq) with iq at least n complex samples long -------------


# Made-up radios that differ, as two on one band do: the strength of the signals (their
# noise stays), all levels together, and how many Hz the crystal is off.
VARY = ((1.0, 1.0, 0.0), (0.6, 0.5, 1200.0), (1.5, 1.6, -900.0), (0.8, 0.7, 2100.0))


def simulated(
    freq: float, rate: float, n: int, fps: float, seed: int = 1, vary: int = 0
) -> Iterator:
    """A made-up but busy band around freq: steady carriers, an FM voice
    channel that drifts with its audio, short packet bursts (ISM sensors,
    APRS), a weak carrier sweeping across the span and a little DC spike,
    as a cheap stick shows. The same signals sit at the same offsets for any
    centre frequency, so the demo works on every band.

    vary: which made-up radio listens (VARY). Every second one misses the weak carrier."""
    hears, gain, off = VARY[vary % len(VARY)]
    weak = 0.004 if vary % 2 else 6.0
    # Radios with about the same rate (2.4 and 2.5 MS/s) have the signals at the same place.
    span = 2.4e6 if 2.3e6 <= rate <= 3e6 else rate
    rng = np.random.default_rng(seed + vary)
    k = np.arange(n, dtype=np.float64)
    row = 0
    while True:
        t = row / fps
        noise = (rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.7
        sig = np.zeros(n, dtype=np.complex128)

        def tone(f_off, amp, _sig=sig):
            turn = 2j * np.pi * ((f_off + off) / rate) * k + 1j * rng.uniform(0, 2 * np.pi)
            _sig += hears * amp * np.exp(turn)

        tone(-0.31 * span, 40.0)  # a strong carrier (a beacon or a birdie)
        tone(0.38 * span, weak)  # a weak steady one
        # FM voice: on 6 s, off 4 s; its carrier swings with the "audio".
        if (t % 10.0) < 6.0:
            dev = 0.006 * span * math.sin(2 * math.pi * 0.9 * t) * (0.5 + 0.5 * math.sin(t * 7.3))
            tone(-0.08 * span + dev, 25.0)
        # Bursts: 0.3 s every 2.5 s, a wide-ish FSK smear.
        if (t % 2.5) < 0.3:
            for d in (-0.002, 0.002):
                tone(0.21 * span + d * span * (1 if row % 2 else -1), 14.0)
        # A weak carrier sweeping the span every 20 s.
        tone(((t % 20.0) / 20.0 - 0.5) * 0.9 * span, 3.0)
        sig += 1.5  # DC
        # Scaled like a radio with sensible gain: noise floor near -60 dBFS.
        yield t, ((sig + noise) * 0.002 * gain).astype(np.complex64)
        row += 1


def _complex(raw: np.ndarray, datatype: str) -> np.ndarray:
    if datatype == "cf32_le":
        return raw.astype(np.complex64, copy=False)
    f = raw.astype(np.float32)
    if datatype == "cu8":
        f = (f - 127.5) / 127.5
    elif datatype == "ci8":
        f /= 128.0
    else:
        f /= 32768.0
    return (f[0::2] + 1j * f[1::2]).astype(np.complex64)


def recording(base: str, n: int, fps: float, loop: bool = False) -> Iterator:
    """Rows of a SigMF recording at its own pace: row r starts at r/fps seconds."""
    meta = sigmf_io.read_meta(base)
    bps, comp = sigmf_io.DATATYPES[meta["datatype"]]
    rate = float(meta["sample_rate"])
    path = meta["data"]
    total = path.stat().st_size // bps
    if total < n:
        raise SpectrumError(f"{base}: too short for {n}-sample rows")
    if meta["datatype"] == "cf32_le":
        mm = np.memmap(path, dtype=np.complex64, mode="r")
    else:
        mm = np.memmap(path, dtype=comp, mode="r")
    row = 0
    while True:
        s0 = int(row / fps * rate)
        if s0 + n > total:
            if not loop:
                return
            row, s0 = 0, 0
        if meta["datatype"] == "cf32_le":
            iq = np.asarray(mm[s0 : s0 + n])
        else:
            iq = _complex(np.asarray(mm[2 * s0 : 2 * (s0 + n)]), meta["datatype"])
        yield s0 / rate, iq
        row += 1


def growing(
    base: str,
    n: int,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterator:
    """Rows of a recording that is still being written: always its newest samples.
    What lies between two rows is not read, and the end is when nothing comes any more."""
    meta = sigmf_io.read_meta(base)
    bps, comp = sigmf_io.DATATYPES[meta["datatype"]]
    single = meta["datatype"] == "cf32_le"
    rate, path = float(meta["sample_rate"]), meta["data"]
    seen, grew = -1, clock()
    with open(path, "rb", buffering=0) as f:
        while True:
            count = os.fstat(f.fileno()).st_size // bps
            if count == seen or count < n:
                if clock() - grew > GROWING_S:
                    return
                sleep(0.02)
                continue
            seen, grew = count, clock()
            f.seek((count - n) * bps)
            raw = f.read(n * bps)
            if len(raw) < n * bps:  # it was cut short
                return
            iq = np.frombuffer(raw, np.complex64) if single else np.frombuffer(raw, comp)
            yield (count - n) / rate, iq if single else _complex(iq, meta["datatype"])


def recording_info(base: str) -> tuple[float, float]:
    meta = sigmf_io.read_meta(base)
    return float(meta["frequency"]), float(meta["sample_rate"])


def radio(
    spec_text: str,
    freq: float,
    rate: float,
    gain,
    n: int,
    fps: float,
    settings=(),
    ppm: float = 0.0,
    loss: streamloss.Loss | None = None,
    frame: int = 1,
):
    """Rows from a radio through SoapySDR. Every sample is read (or the
    driver would overflow) but only the first n of each 1/fps slice is
    transformed, which keeps a 20 MS/s HackRF cheap. freq is what the radio
    itself tunes (after any upconverter); ppm corrects its crystal. loss
    learns what the radio lost. A row holds whole frames of so many samples
    in a row, so a loss costs the frame it falls into and no more."""
    try:
        import SoapySDR  # type: ignore[import-not-found]
        from SoapySDR import SOAPY_SDR_CF32, SOAPY_SDR_RX  # type: ignore[import-not-found]
    except ImportError as exc:
        raise SpectrumError("a radio needs SoapySDR's Python module (python3-soapysdr)") from exc
    from .devices import (
        OWN_RATES,
        bypass_unused_xb200,
        driver_settings,
        native_rate,
        parse_spec,
        start_gain,
    )

    spec = parse_spec(spec_text)
    settings = driver_settings(dict(settings))
    if spec.kind == "file":
        raise SpectrumError("use --source file:... for recordings")
    try:
        dev = SoapySDR.Device(spec.soapy_args())
    except RuntimeError as exc:
        # Soapy finds no such radio: unplugged, or (HackRF) held by another
        # program, which hides it from the list.
        raise SpectrumError(
            f"cannot open {spec_text}: {exc or 'not found'}. Is it plugged in, or held by "
            "another program (OpenWebRX+, SDR++, a decoder)?"
        ) from None
    if spec.kind in OWN_RATES:  # an R2 ignores a Mini rate without a word
        try:
            native_rate(spec.kind, dev, SOAPY_SDR_RX, rate)
        except ValueError as exc:
            raise SpectrumError(str(exc)) from None
    for key, value in settings.items():
        dev.writeSetting(key, value)
    bypass_unused_xb200(dev, spec.kind, freq, dict(settings))
    times, width = hackrf.plan(rate) if spec.kind == "hackrf" else (1, 0.0)
    dev.setSampleRate(SOAPY_SDR_RX, 0, rate * times)
    confirm_rate(dev, SOAPY_SDR_RX, rate * times)
    if width:
        dev.setBandwidth(SOAPY_SDR_RX, 0, width)
    dev.setFrequency(SOAPY_SDR_RX, 0, freq)
    if ppm and dev.hasFrequencyCorrection(SOAPY_SDR_RX, 0):
        dev.setFrequencyCorrection(SOAPY_SDR_RX, 0, ppm)
    from . import gainenv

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
    stream = dev.setupStream(SOAPY_SDR_RX, SOAPY_SDR_CF32)
    dev.activateStream(stream)
    reader = hackrf.reader(dev, times)
    per_row = max(n, int(rate / fps))
    chunk = 1 << 16
    buf = np.empty(chunk, dtype=np.complex64)
    keep = np.empty(n, dtype=np.complex64)
    if loss is None:
        loss = streamloss.Loss(rate)
    total = errors = 0
    t0 = time.monotonic()
    try:
        while True:
            got = 0
            while got < per_row:
                sr = reader.readStream(
                    stream, [buf], min(chunk, per_row - got), timeoutUs=1_000_000
                )
                ret = sr.ret
                if ret > 0:
                    if got < n:
                        take = min(ret, n - got)
                        keep[got : got + take] = buf[:take]
                    got += ret
                    total += ret
                    errors = 0
                elif ret == streamloss.TIMEOUT:
                    raise SpectrumError("the radio sends no samples (timeout)")
                elif ret != streamloss.OVERFLOW:
                    errors += 1
                    if errors >= streamloss.MAX_ERRORS:
                        raise SpectrumError(f"the radio's stream failed (SoapySDR error {ret})")
                if streamloss.told(sr):
                    loss.overflow(time.monotonic() - t0)
                    if got < n:
                        got -= got % frame
            t = time.monotonic() - t0
            loss.progress(t, total)
            yield t, keep.copy()
    finally:
        dev.deactivateStream(stream)
        dev.closeStream(stream)


# -- rows -----------------------------------------------------------------------------


class Ranger:
    """The colour range: noise floor (20th percentile) minus a margin up to
    the strongest bins, following slowly so the picture does not flicker."""

    def __init__(self, alpha: float = RANGE_ALPHA):
        self.alpha = alpha
        self.lo: float | None = None
        self.hi: float | None = None

    def update(self, db: np.ndarray) -> tuple[float, float]:
        floor = float(np.percentile(db, 20))
        top = float(np.max(db))
        lo, hi = floor - 6.0, max(top + 3.0, floor + 30.0)
        if self.lo is None or self.hi is None:
            self.lo, self.hi = lo, hi
        else:
            a = self.alpha
            self.lo += a * (lo - self.lo)
            # Rise fast (a strong signal must not clip for seconds), fall slowly.
            self.hi += (0.5 if hi > self.hi else a) * (hi - self.hi)
        return self.lo, self.hi


def enbw_bins(win: np.ndarray) -> float:
    """The window's equivalent noise bandwidth in bins: N * sum(w^2) / sum(w)^2.

    power_db scales a bin so a tone reads its true power; white noise then
    reads its density times this many bins (Hann: 1.5), which a channel-power
    sum has to divide out."""
    w = np.asarray(win, dtype=np.float64)
    return float(len(w) * np.sum(w * w) / np.sum(w) ** 2)


def levels(db: np.ndarray, rate: float, bins: int, enbw: float, frames: int) -> dict:
    """Tone-scaled Welch bins in the selected span, before display clipping.

    For white complex Gaussian noise, each bin's mean power over k independent
    FFTs follows a gamma distribution. Its median is below the mean. Correct
    for that bias using the exact ratio for one FFT and the Wilson-Hilferty
    approximation for k >= 2. Only noise is divided by the noise bandwidth.
    """
    if not math.isfinite(rate) or rate <= 0:
        raise SpectrumError("sample rate must be positive and finite")
    peak = float(np.max(db))
    median = float(np.median(db))
    if not math.isfinite(peak) or not math.isfinite(median):
        raise SpectrumError("non-finite FFT power")
    ratio = math.log(2) if frames == 1 else (1 - 1 / (9 * frames)) ** 3
    return {
        "floor_dbfs_hz": median - 10 * math.log10(enbw * rate / bins * ratio),
        "peak_dbfs": peak,
    }


def power_db(iq: np.ndarray, bins: int, average: int, win: np.ndarray) -> np.ndarray:
    """Welch power spectrum in dB (full scale), fftshifted."""
    frames = min(average, max(1, len(iq) // bins))
    x = iq[: frames * bins].reshape(frames, bins) * win
    p = np.mean(np.abs(np.fft.fft(x, axis=1)) ** 2, axis=0)
    p /= float(np.sum(win) ** 2)
    return 10 * np.log10(np.fft.fftshift(p) + 1e-20)


def quantise(db: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return np.clip((db - lo) / max(hi - lo, 1e-6) * 255.0, 0, 255).astype(np.uint8)


def rows(
    source: Iterator,
    bins: int,
    average: int,
    ranger: Ranger | None = None,
    *,
    rate: float | None = None,
    loss: streamloss.Loss | None = None,
) -> Iterator[dict]:
    win = np.hanning(bins).astype(np.float32)
    enbw = enbw_bins(win)
    ranger = ranger or Ranger()
    for t, iq in source:
        db = power_db(iq, bins, average, win)
        reading = {}
        if rate is not None:
            values = levels(db, rate, bins, enbw, min(average, len(iq) // bins))
            # The display clamps zero power at -200 dBFS. A silent recording
            # has no measurable peak or density at that numerical limit.
            reading = {
                k: round(v, 2) if values["peak_dbfs"] > -199 else None for k, v in values.items()
            }
        if loss is not None:
            reading.update(_lost(loss))
        lo, hi = ranger.update(db)
        yield {
            "type": "row",
            **reading,
            "t": round(float(t), 3),
            "min_db": round(lo, 1),
            "max_db": round(hi, 1),
            "data": base64.b64encode(quantise(db, lo, hi).tobytes()).decode(),
        }


def stream(
    source: Iterator,
    header: dict,
    bins: int,
    fps: float,
    average: int,
    write: Callable[[str], None],
    frames: int | None = None,
    pace: bool = True,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    loss: streamloss.Loss | None = None,
    near: Near | None = None,
    delay: float = 0.0,
) -> int:
    """Write the header and rows; at most one row per 1/fps seconds when pace.
    loss: what the radio behind the source loses, None without a radio.
    near, delay: the rows of a signal meter instead (near_rows).
    Returns the number of rows written."""
    write(json.dumps({"type": "start", **header}))
    n = 0
    start = clock()
    reason = "end of recording"
    teller = streamloss.Teller(loss) if loss is not None else None
    if near is not None:
        made = near_rows(source, near, delay, loss)
    else:
        made = rows(source, bins, average, rate=header.get("sample_rate"), loss=loss)
    for row in made:
        if pace:
            due = start + n / fps
            wait = due - clock()
            if wait > 0:
                sleep(wait)
        write(json.dumps(row))
        n += 1
        if teller:
            teller.tell()
        if frames is not None and n >= frames:
            reason = "frames"
            break
    write(json.dumps({"type": "end", "reason": reason}))
    return n


class Near:
    """Rows for a signal meter: the levels around one frequency, from every
    sample of the row instead of a glance at it."""

    def __init__(self, center: float, rate: float, bins: int, freq: float, span: float):
        self.rate, self.bins = rate, bins
        step = rate / bins
        first = center - bins // 2 * step  # frequency of bin 0, shifted
        lo = round((freq - span / 2 - first) / step)
        hi = round((freq + span / 2 - first) / step)
        if lo < 0 or hi >= bins:
            raise SpectrumError("--near: the span reaches beyond what the radio receives")
        if hi - lo + 1 < NEAR_MIN_BINS:
            raise SpectrumError(f"--near: span below {NEAR_MIN_BINS * step:.0f} Hz")
        self.inside = slice(lo, hi + 1)
        self.rest = np.r_[0:lo, hi + 1 : bins]
        if len(self.rest) < bins // 4:
            raise SpectrumError("--near: the span leaves too little beside it for the noise")
        self.first, self.step = first + lo * step, step
        self.win = np.hanning(bins).astype(np.float32)
        self.scale = float(np.sum(self.win) ** 2)
        self.group = max(1, round(NEAR_SLICE_S * rate / bins))  # FFTs in a slice

    @staticmethod
    def frames(rate: float, fps: float, bins: int) -> int:
        """FFTs a row that use every sample, up to NEAR_RATE."""
        return max(1, int(min(rate, NEAR_RATE) / fps) // bins)

    def row(self, iq: np.ndarray) -> dict:
        frames = len(iq) // self.bins
        iq = iq[: frames * self.bins]
        power = np.abs(np.fft.fft(iq.reshape(frames, self.bins) * self.win, axis=1)) ** 2
        power = np.fft.fftshift(power, axes=1) / self.scale
        starts = np.arange(0, frames - self.group + 1, self.group) if frames > self.group else [0]
        slices = np.add.reduceat(power[: len(starts) * self.group], starts, axis=0)
        peak = slices.max(axis=0) / min(self.group, frames)
        mean = power.mean(axis=0)

        def db(x):
            return 10 * np.log10(x + 1e-20)

        def cents(x):
            return np.rint(100 * db(x[self.inside])).astype(int).tolist()

        flat = iq.view(iq.real.dtype)
        return {
            "peak_dbfs": round(float(db(mean.max())), 2),
            "near": {"hz": round(self.first, 1), "step": round(self.step, 4),
                     "mean": cents(mean), "peak": cents(peak)},
            "noise": round(float(np.median(db(mean[self.rest]))), 2),
            "noise_peak": round(float(np.median(db(peak[self.rest]))), 2),
            "full_scale": round(float(np.mean(np.abs(flat) >= FULL_SCALE)), 5),
        }  # fmt: skip


def near_rows(
    source: Iterator, near: Near, delay: float, loss: streamloss.Loss | None = None
) -> Iterator[dict]:
    """delay: from a row's "t" to the middle of its samples (s)."""
    for t, iq in source:
        yield {
            "type": "row",
            **near.row(iq),
            **(_lost(loss) if loss is not None else {}),
            "t": round(float(t), 3),
            "at": round(float(t) + delay, 3),
        }


def _lost(loss: streamloss.Loss) -> dict:
    out = dict(loss.counts())
    if loss.any:
        out.update(lost_first_t=round(loss.first, 1), lost_last_t=round(loss.last, 1))
    return out


def _settings(pairs) -> list[tuple[str, str]]:
    out = []
    for p in pairs or []:
        key, sep, value = p.partition("=")
        if not sep:
            raise SpectrumError(f"--setting {p!r}: use key=value")
        out.append((key.strip(), value.strip()))
    return out


def parse_near(text: str) -> tuple[float, float]:
    freq, sep, span = text.partition(":")
    try:
        out = parse_freq(freq), parse_freq(span)
    except ValueError as exc:
        raise SpectrumError(f"--near: {exc}") from None
    if not sep or not (math.isfinite(out[0]) and math.isfinite(out[1]) and out[1] > 0):
        raise SpectrumError("--near: FREQ:SPAN, for example 145.5M:100k")
    return out


def open_stream(args) -> tuple[Iterator, dict, streamloss.Loss | None]:
    """(source, header line, what a radio loses): None without a radio."""
    bins = args.bins
    near = parse_near(args.near) if args.near else None

    def samples(rate: float) -> int:
        """Samples of one row. The made-up band is slow to make: a few FFTs do."""
        if near is None:
            return bins * args.average
        if not math.isfinite(rate) or rate <= 0:
            raise SpectrumError("sample rate must be positive and finite")
        frames = Near.frames(rate, args.fps, bins)
        return bins * (min(frames, 16) if args.simulate else frames)

    loss = None
    if args.simulate:
        freq = parse_freq(args.freq) if args.freq else 100e6
        rate = parse_freq(args.rate) if args.rate else 2.4e6
        n = samples(rate)
        src = simulated(freq, rate, n, args.fps, vary=args.vary)
        kind = "simulated"
    elif args.source and args.source.startswith("file:"):
        base = args.source[len("file:") :]
        freq, rate = recording_info(base)
        n = samples(rate)
        src = recording(base, n, args.fps, args.loop)
        kind = "recording"
    elif args.source and args.source.startswith("growing:"):
        base = args.source[len("growing:") :]
        freq, rate = recording_info(base)
        src = growing(base, samples(rate))
        n = samples(rate)
        kind = "growing"
    elif args.source:
        if not args.freq:
            raise SpectrumError("a radio needs --freq")
        from .devices import airspy_rate, check_tuning, parse_spec

        spec = parse_spec(args.source)
        if spec.kind == "file":
            raise SpectrumError("use --source file:... for recordings")
        freq = parse_freq(args.freq)
        rate = parse_freq(args.rate) if args.rate else spec.device.default_rate
        up = parse_freq(args.upconverter) if args.upconverter else 0.0
        settings = _settings(args.setting)
        try:  # the frequency the radio tunes, with the converter boards set
            check_tuning(spec, freq + up, rate, dict(settings))
            if spec.kind == "airspy" and args.rate is None:
                rate = airspy_rate(spec.soapy_args())
        except ValueError as exc:
            raise SpectrumError(str(exc)) from None
        loss = streamloss.Loss(rate)
        n = samples(rate)
        src = radio(
            args.source, freq + up, rate, args.gain, n, args.fps, settings, args.ppm, loss, bins
        )
        kind = "radio"
    else:
        raise SpectrumError("give --simulate or --source")
    if not math.isfinite(rate) or rate <= 0:
        raise SpectrumError("sample rate must be positive and finite")
    header = {
        "frequency": freq,
        "sample_rate": rate,
        "bins": bins,
        "fps": args.fps,
        "average": n // bins,
        "source": kind,
        "units": "dBFS",
        "window": "hann",
        "enbw_bins": round(enbw_bins(np.hanning(bins)), 4),
    }
    if n * args.fps > rate:
        header["warning"] = (
            f"{n // bins} × {bins} samples take {n / rate:.3f} s per row. "
            f"A live radio can supply at most {rate / n:.2f} rows/s. "
            "Reduce FFT size or averaging."
        )
    return src, header, loss


def _out(line: str) -> None:
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def cmd_spectrum(args) -> None:
    if not MIN_BINS <= args.bins <= MAX_BINS or args.bins & (args.bins - 1):
        raise SystemExit(f"sdrdsp: --bins must be a power of two, {MIN_BINS}..{MAX_BINS}")
    if not 0 < args.fps <= MAX_FPS:
        raise SystemExit(f"sdrdsp: --fps must be above 0 and at most {MAX_FPS:g}")
    args.average = max(1, min(int(args.average), 64))
    try:
        src, header, loss = open_stream(args)
        near, delay = None, 0.0
        if args.near:
            rate = header["sample_rate"]
            near = Near(header["frequency"], rate, args.bins, *parse_near(args.near))
            # A radio's row is read before its time is taken, others start at it.
            half = header["average"] * args.bins / rate / 2
            delay = half - max(1 / args.fps, 2 * half) if header["source"] == "radio" else half
        stream(
            src, header, args.bins, args.fps, args.average, _out, args.frames,
            loss=loss, near=near, delay=delay,
        )  # fmt: skip
    except SpectrumError as exc:
        _out(json.dumps({"type": "error", "error": str(exc)}))
        raise SystemExit(f"sdrdsp: {exc}") from None
    except BrokenPipeError:  # the dashboard went away
        pass


def add_parser(sub) -> None:
    p = sub.add_parser(
        "spectrum", help="live spectrum rows as JSON lines (dashboard spectrum and waterfall)"
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--simulate", action="store_true", help="a made-up busy band, no hardware")
    g.add_argument(
        "--source",
        help="a radio (rtlsdr:serial=..), file:rec.sigmf-meta, or growing:rec.sigmf-meta "
        "for one that is still being written",
    )
    p.add_argument(
        "--vary", type=int, default=0, help="--simulate: another made-up radio on the same band"
    )
    p.add_argument("--freq", help="centre frequency, e.g. 144.8M (radio, --simulate)")
    p.add_argument("--rate", help="sample rate, e.g. 2.4M (default: the radio's)")
    p.add_argument("--gain", type=float, help="dB (default: the radio's automatic gain)")
    p.add_argument("--setting", action="append", help="Soapy setting key=value (repeatable)")
    p.add_argument(
        "--upconverter", help="LO of an upconverter in front (SpyVerter: 120M); --freq stays RF"
    )
    p.add_argument("--ppm", type=float, default=0.0, help="clock correction of the radio")
    p.add_argument("--bins", type=int, default=1024, help="FFT size, a power of two")
    p.add_argument("--fps", type=float, default=10.0, help="rows per second")
    p.add_argument("--average", type=int, default=4, help="FFTs averaged per row")
    p.add_argument(
        "--near",
        metavar="FREQ:SPAN",
        help="for a signal meter: the levels around FREQ from all samples, e.g. 145.5M:100k",
    )
    p.add_argument("--loop", action="store_true", help="start a recording again at its end")
    p.add_argument("--frames", type=int, help="stop after this many rows")
    p.set_defaults(fn=cmd_spectrum)

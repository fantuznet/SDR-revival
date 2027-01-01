"""Turn a device spec into a GNU Radio complex (fc32) source block.

Hardware goes through SoapySDR (gr-soapy, part of GNU Radio 3.10), so the
same code drives the RTL sticks, Airspy, HackRF and bladeRF. A SigMF file
is opened the same way, which is how everything here is tested without
hardware.
"""

import time
from dataclasses import dataclass

from gnuradio import blocks, filter, gr

from . import hackrf, sigmf_io, streamloss
from .chains import widen
from .devices import DeviceSpec


@dataclass
class SourceInfo:
    block: gr.basic_block  # complex float output
    sample_rate: float
    center: float  # frequency at the middle of the stream (Hz)
    description: str
    soapy: object = None  # the soapy block, for retuning; None for files


class _Rates:
    """The rates a GNU Radio soapy block offers, for devices.native_rate."""

    def __init__(self, src):
        self.src = src

    def getSampleRateRange(self, _rx, channel):
        return self.src.get_sample_rate_range(channel)


MAX_TAGS = 1000  # of a source kept before they are counted and forgotten


class LossWatch:
    """What a radio loses on its way into a flowgraph (streamloss.py).

    gr-soapy's source says nothing about a loss in its samples, but it tags the
    first one behind an overflow with the rate again. This counts those tags and
    how many samples came. Call tick() a few times a second.

    It listens at the radio, or `after` a block behind it that gives `rate`
    samples a second. A flowgraph that ends by itself (blocks.head) needs that:
    a branch in front of the end would keep it running."""

    def __init__(self, tb, src: SourceInfo, after=None, rate=None, clock=time.monotonic):
        rate = rate or src.sample_rate
        block = int(streamloss.BLOCK * min(1.0, rate / src.sample_rate))
        self.loss = streamloss.Loss(rate, block)
        self.teller = streamloss.Teller(self.loss)
        self.clock = clock
        self.tags = blocks.tag_debug(gr.sizeof_gr_complex, "samples lost", "rx_rate")
        self.tags.set_display(False)
        self.tags.set_save_all(True)
        self.seen = 0
        self.started: float | None = None
        tb.connect(after or src.block, self.tags)

    def tick(self, tell: bool = True, last: bool = False) -> None:
        """tell: also say on stderr what is new. last: the flowgraph is ending,
        so no more samples is no loss."""
        now = self.clock()
        if self.started is None:
            self.started = now
        t = now - self.started
        tags = self.tags.current_tags()
        # The tag on the very first sample is the start, not a loss.
        if new := sum(tag.offset > 0 for tag in tags[self.seen :]):
            self.loss.overflow(t, new)
        self.seen = len(tags)
        if self.seen > MAX_TAGS:
            self.tags.set_save_all(False)
            self.tags.set_save_all(True)
            self.seen = 0
        if not last:
            self.loss.progress(t, self.tags.nitems_read(0))
        if tell or last:
            self.teller.tell(now, last)


def watch_losses(tb, src: SourceInfo, after=None, rate=None) -> LossWatch | None:
    """A watch on a radio's samples; None for a recording, which has them all."""
    return LossWatch(tb, src, after, rate) if src.soapy is not None else None


class _SigmfFileSource(gr.hier_block2):
    """SigMF recording -> complex float, whatever the stored datatype."""

    def __init__(self, path, repeat=False, throttle=False, expected=None):
        meta = sigmf_io.read_meta(path, max_bytes=1024 * 1024 if expected else None)
        if expected and (meta["frequency"], meta["sample_rate"]) != expected:
            raise ValueError("SigMF center and sample rate must match the shared station")
        gr.hier_block2.__init__(
            self,
            "sigmf_file_source",
            gr.io_signature(0, 0, 0),
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
        )
        self.meta = meta
        dt, data = meta["datatype"], str(meta["data"])
        if dt == "cf32_le":
            src = blocks.file_source(gr.sizeof_gr_complex, data, repeat)
            chain = [src]
        elif dt == "ci16_le":
            src = blocks.file_source(gr.sizeof_short, data, repeat)
            chain = [src, blocks.interleaved_short_to_complex(False, False, 32768.0)]
        elif dt == "ci8":
            src = blocks.file_source(gr.sizeof_char, data, repeat)
            chain = [src, blocks.interleaved_char_to_complex(False, 128.0)]
        else:  # cu8 (rtl_sdr output): offset binary
            src = blocks.file_source(gr.sizeof_char, data, repeat)
            to_f = blocks.uchar_to_float()
            shift = blocks.add_const_ff(-127.5)
            scale = blocks.multiply_const_ff(1 / 127.5)
            deint = blocks.deinterleave(gr.sizeof_float)
            f2c = blocks.float_to_complex()
            self.connect(src, to_f, shift, scale, deint)
            self.connect((deint, 0), (f2c, 0))
            self.connect((deint, 1), (f2c, 1))
            chain = [f2c]
        if len(chain) > 1:
            self.connect(*chain)
        last = chain[-1]
        if throttle:
            thr = blocks.throttle(gr.sizeof_gr_complex, meta["sample_rate"])
            self.connect(last, thr)
            last = thr
        widen(last, meta["sample_rate"])
        self.connect(last, self)


class _Halved(gr.hier_block2):
    """A radio that runs at `times` the wanted `rate`, with a filter in front of every halving
    that keeps out what would fold in (hackrf.py)."""

    def __init__(self, src, rate: float, times: int):
        gr.hier_block2.__init__(
            self,
            "halved_source",
            gr.io_signature(0, 0, 0),
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
        )
        last = src
        while times > 1:
            times //= 2
            half = filter.fir_filter_ccf(2, hackrf.half_taps())
            widen(half, rate * times)
            self.connect(last, half)
            last = half
        self.connect(last, self)


def open_source(
    spec: DeviceSpec,
    freq=None,
    rate=None,
    gain=None,
    agc=False,
    settings=None,
    upconverter=0.0,
    ppm=0.0,
    antenna=None,
    bandwidth=0.0,
    used=None,
    repeat=False,
    throttle=False,
    check_recording=False,
) -> SourceInfo:
    """Open hardware (tuned to freq) or a SigMF file.

    upconverter: LO of an upconverter in front of the radio (SpyVerter: 120M).
                 The radio is tuned to freq + upconverter.
    bandwidth: the radio's own filter, Hz; without it the driver's choice, or on a HackRF
                 the one that fits `used`, the Hz around freq that the caller looks at
                 (the whole band when it does not say).
    """
    if spec.kind == "file":
        expected = (freq, rate) if check_recording else None
        blk = _SigmfFileSource(spec.args, repeat=repeat, throttle=throttle, expected=expected)
        m = blk.meta
        return SourceInfo(
            blk, m["sample_rate"], m["frequency"], f"SigMF {m['data'].name} ({m['datatype']})"
        )

    from gnuradio import soapy  # imported late so file-only use needs no Soapy modules

    dev = spec.device
    rate = rate or dev.default_rate
    agc = (agc or (dev.own_agc and gain is None)) and spec.kind != "hackrf"  # which has none
    if freq is None:
        raise ValueError("a frequency is needed for hardware sources")
    tuned = freq + upconverter
    from .devices import (
        bypass_unused_xb200,
        check_tuning,
        driver_settings,
        native_rate,
        start_gain,
    )

    if gain is None:
        gain = start_gain(spec.kind, tuned - rate / 2, tuned + rate / 2)

    merged = driver_settings({**dev.settings, **(settings or {})})

    check_tuning(spec, tuned, rate, merged)

    times = 1  # how much faster than `rate` the radio itself runs
    if spec.kind == "hackrf" and not bandwidth:
        times, bandwidth = hackrf.plan(rate, used)

    src = soapy.source(spec.soapy_args(), "fc32", 1, "", "", [""], [""])
    widen(src, rate * times)
    if spec.kind in ("airspyhf", "sdrplay"):  # an R2 and a Mini are told apart before this
        native_rate(spec.kind, _Rates(src), 0, rate)
    for key, value in merged.items():
        src.write_setting(key, str(value))
    bypass_unused_xb200(src, spec.kind, tuned, merged)
    src.set_sample_rate(0, rate * times)
    if bandwidth:
        src.set_bandwidth(0, bandwidth)
    if antenna:
        src.set_antenna(0, antenna)
    src.set_frequency(0, tuned)
    if ppm and src.has_frequency_correction(0):
        src.set_frequency_correction(0, ppm)
    if src.has_gain_mode(0):
        src.set_gain_mode(0, bool(agc))
    from . import gainenv

    stages = {}

    def set_stage(name, db):
        src.set_gain(0, name, db)

    if agc:
        gainenv.after_agc(spec.kind, set_stage)
    else:  # per-stage gains from sdrbox's tuner win over the overall gain
        stages = gainenv.set_overall(spec.kind, gain, lambda db: src.set_gain(0, db), set_stage)
    step = spec.kind == "airspy" and gain <= gainenv.AIRSPY_TOP
    level = "AGC" if agc else f"step {gain:g}" if step else f"{gain:g} dB"
    if stages:
        named = ", ".join(f"{k} {v:g}" for k, v in stages.items())
        # sdrbox's stages replace the step or the dB, which would name a gain not in use
        level = named if gainenv.from_env() else f"{level} ({named})"
    desc = f"{dev.label} at {tuned / 1e6:.4f} MHz, {rate / 1e6:g} MS/s, gain {level}"
    if upconverter:
        desc += f" (upconverter {upconverter / 1e6:g} MHz)"
    if spec.kind == "hackrf" and bandwidth:  # what folds in depends on these two
        faster = f"the radio at {rate * times / 1e6:g} MS/s, " if times > 1 else ""
        desc += f" ({faster}filter {bandwidth / 1e6:g} MHz)"
    return SourceInfo(_Halved(src, rate, times) if times > 1 else src, rate, freq, desc, soapy=src)

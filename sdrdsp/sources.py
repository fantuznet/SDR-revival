"""Turn a device spec into a GNU Radio complex (fc32) source block.

Hardware goes through SoapySDR (gr-soapy, part of GNU Radio 3.10), so the
same code drives the RTL sticks, Airspy, HackRF and bladeRF. A SigMF file
is opened the same way, which is how everything here is tested without
hardware.
"""

from dataclasses import dataclass

from gnuradio import blocks, gr

from . import sigmf_io
from .chains import widen
from .devices import DeviceSpec


@dataclass
class SourceInfo:
    block: gr.basic_block  # complex float output
    sample_rate: float
    center: float  # frequency at the middle of the stream (Hz)
    description: str
    soapy: object = None  # the soapy block, for retuning; None for files


class _SigmfFileSource(gr.hier_block2):
    """SigMF recording -> complex float, whatever the stored datatype."""

    def __init__(self, path, repeat=False, throttle=False):
        meta = sigmf_io.read_meta(path)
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
    repeat=False,
    throttle=False,
) -> SourceInfo:
    """Open hardware (tuned to freq) or a SigMF file.

    upconverter: LO of an upconverter in front of the radio (SpyVerter: 120M).
                 The radio is tuned to freq + upconverter.
    """
    if spec.kind == "file":
        blk = _SigmfFileSource(spec.args, repeat=repeat, throttle=throttle)
        m = blk.meta
        return SourceInfo(
            blk, m["sample_rate"], m["frequency"], f"SigMF {m['data'].name} ({m['datatype']})"
        )

    from gnuradio import soapy  # imported late so file-only use needs no Soapy modules

    dev = spec.device
    rate = rate or dev.default_rate
    gain = dev.default_gain if gain is None else gain
    if freq is None:
        raise ValueError("a frequency is needed for hardware sources")
    tuned = freq + upconverter
    lo, hi = dev.rx_range
    merged = {**dev.settings, **(settings or {})}
    if spec.kind == "bladerf" and merged.get("xb200", "disabled") not in ("disabled", "bypass"):
        lo = 60e3  # XB-200 transverter extends the bladeRF down to 60 kHz
    if spec.kind == "rtlsdr" and str(merged.get("direct_samp", "0")) in ("1", "2"):
        lo = 0.5e6  # direct sampling (Blog V3 HF input)
    if not (lo <= tuned <= hi):
        raise ValueError(
            f"{dev.label} tunes {lo / 1e6:.0f}-{hi / 1e6:.0f} MHz; "
            f"{tuned / 1e6:.3f} MHz is outside (converter or direct sampling needed?)"
        )

    src = soapy.source(spec.soapy_args(), "fc32", 1, "", "", [""], [""])
    widen(src, rate)
    for key, value in merged.items():
        src.write_setting(key, str(value))
    src.set_sample_rate(0, rate)
    if bandwidth:
        src.set_bandwidth(0, bandwidth)
    if antenna:
        src.set_antenna(0, antenna)
    src.set_frequency(0, tuned)
    if ppm and src.has_frequency_correction(0):
        src.set_frequency_correction(0, ppm)
    if src.has_gain_mode(0):
        src.set_gain_mode(0, bool(agc))
    if not agc:
        src.set_gain(0, float(gain))
    from . import gainenv

    stages = {}
    if not agc:  # per-stage gains from sdrbox's tuner win over the overall gain
        stages = gainenv.apply(lambda name, db: src.set_gain(0, name, db))
    desc = f"{dev.label} at {tuned / 1e6:.4f} MHz, {rate / 1e6:g} MS/s, gain {gain} dB"
    if stages:
        desc += " (" + ", ".join(f"{k} {v:g}" for k, v in stages.items()) + ")"
    if upconverter:
        desc += f" (upconverter {upconverter / 1e6:g} MHz)"
    return SourceInfo(src, rate, freq, desc, soapy=src)

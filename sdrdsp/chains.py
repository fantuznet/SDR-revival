"""Receive chains: pick one channel out of a wide stream and demodulate it.

    complex IQ (any rate) ──► Channelizer ──► Demodulator ──► audio, 48 kHz float
                              shift + decimate   WBFM / NBFM / AM
                              + exact resample   (+ squelch)

A Channelizer works at any input rate (2.4 MS/s RTL, 10 MS/s Airspy, 20 MS/s
HackRF...) because it decimates by whole numbers first, cheaply, then makes
the last small exact step with a rational resampler. Several channels can
share one source: that is how one Airspy covers the whole 2 m band.
"""

import contextlib
import math
from fractions import Fraction

from gnuradio.fft import window

from gnuradio import analog, blocks, filter, gr

AUDIO_RATE = 48000

# GNU Radio's default buffer between two blocks holds 32 KiB: 4096 complex
# samples, 0.4 ms at 10 MS/s. At radio rates the scheduler then spends its
# time waking threads for tiny chunks, and every extra reader of a wide
# stream (one per channel) makes it worse. Buffers of about 20 ms of samples
# made 8 NBFM channels from a 10 MS/s stream run 3x faster, and a single
# channel at 10 MS/s 3x faster too (docs/benchmarks.md).
BUFFER_SECONDS = 0.02
BUFFER_MIN = 1 << 14
BUFFER_MAX = 1 << 18


def buffer_items(rate: float) -> int:
    """Items for an output buffer holding about BUFFER_SECONDS of samples (power of 2)."""
    want = max(1, int(rate * BUFFER_SECONDS))
    return max(BUFFER_MIN, min(BUFFER_MAX, 1 << (want - 1).bit_length()))


def widen(block, rate: float):
    """Give a high-rate block an output buffer sized for its sample rate."""
    block.set_min_output_buffer(buffer_items(rate))
    return block


def quiet_buffer_logs() -> None:
    """set_min_output_buffer logs one INFO line per block: keep job logs readable."""
    with contextlib.suppress(AttributeError):  # other GNU Radio versions
        gr.logging().set_default_level(gr.log_levels.warn)


quiet_buffer_logs()

# mode -> (channel rate, channel filter cutoff Hz, description)
MODES = {
    "wbfm": (240000, 100e3, "broadcast FM, 200 kHz channel, mono"),
    "nbfm": (48000, 6.5e3, "narrow FM, 12.5 kHz channel (ham, PMR)"),
    "am": (48000, 4.5e3, "AM, 8.33/25 kHz channel (airband)"),
    "iq": (48000, 20e3, "no demodulation: complex IQ at the channel rate"),
}


def plan_decimation(in_rate: float, out_rate: float):
    """Return (stage decimations, Fraction resample) taking in_rate to out_rate.

    Integer stages bring the rate down to just above out_rate; the rational
    resampler makes the final, exact step (e.g. 10 MS/s -> 48 kS/s).
    """
    if in_rate < out_rate:
        raise ValueError(f"input rate {in_rate} below channel rate {out_rate}")
    total = max(1, int(in_rate // out_rate))
    stages = []
    # Split big decimations so no single filter needs thousands of taps.
    while total > 16:
        for d in (8, 5, 4, 3, 2):
            if total % d == 0 or total > 64:
                stages.append(d)
                total //= d
                break
        else:
            break
    if total > 1:
        stages.append(total)
    rate = in_rate / math.prod(stages or [1])
    resample = Fraction(out_rate / rate).limit_denominator(1000)
    if abs(float(resample) * rate - out_rate) > 0.5:
        raise ValueError(f"cannot resample {rate} to {out_rate} exactly")
    return stages, resample


class Channelizer(gr.hier_block2):
    """Shift a channel at `offset` Hz to 0 Hz and bring it to `out_rate`."""

    def __init__(self, in_rate, offset, out_rate, cutoff):
        gr.hier_block2.__init__(
            self,
            "channelizer",
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
        )
        if abs(offset) > in_rate / 2 - cutoff:
            raise ValueError(
                f"channel at offset {offset / 1e3:.1f} kHz is outside "
                f"the {in_rate / 1e6:g} MS/s stream"
            )
        stages, resample = plan_decimation(in_rate, out_rate)
        self.stages, self.resample = stages, resample
        final_rate = in_rate / math.prod(stages or [1])
        keep = min(cutoff * 1.6, 0.45 * final_rate)  # band each stage protects
        rate = in_rate
        blocks_ = []
        for i, d in enumerate(stages or [1]):
            out = rate / d
            # Pass 0..keep. After decimating to `out`, only energy above
            # out-keep folds back onto 0..keep, so the transition can be wide.
            trans = out - 2 * keep
            taps = filter.firdes.low_pass(1.0, rate, out / 2, trans, window.WIN_BLACKMAN_HARRIS)
            if i == 0:
                self.xlate = filter.freq_xlating_fir_filter_ccf(d, taps, offset, rate)
                widen(self.xlate, out)
                blocks_.append(self.xlate)
            else:
                blocks_.append(filter.fir_filter_ccf(d, taps))
            rate = out
        if resample != 1:
            blocks_.append(
                filter.rational_resampler_ccc(resample.numerator, resample.denominator, [], 0.4)
            )
        chan_taps = filter.firdes.low_pass(1.0, out_rate, cutoff, cutoff * 0.25, window.WIN_HAMMING)
        blocks_.append(filter.fir_filter_ccf(1, chan_taps))
        self.connect(self, *blocks_, self)
        self.in_rate = in_rate

    def set_offset(self, offset):
        self.xlate.set_center_freq(offset)


FM_DEVIATION = 75e3  # broadcast FM
DEEMPHASIS = 50e-6  # Europe and most of the world; 75e-6 in the Americas (localbands.py)


def wfm_chain(rate, tau=DEEMPHASIS):
    """Broadcast FM, mono: the three blocks of GNU Radio's analog.wfm_rcv.

    wfm_rcv has no setting for the de-emphasis and always uses 75 us, which
    takes 3 dB too much off the treble of a station that sends with 50 us.
    """
    low_pass = filter.firdes.low_pass(
        1.0, rate, AUDIO_RATE / 2 - AUDIO_RATE / 32, AUDIO_RATE / 32, window.WIN_HAMMING
    )
    return [
        analog.quadrature_demod_cf(rate / (2 * math.pi * FM_DEVIATION)),
        filter.fir_filter_fff(rate // AUDIO_RATE, low_pass),
        analog.fm_deemph(AUDIO_RATE, tau=tau),
    ]


class Demodulator(gr.hier_block2):
    """Channel (at MODES[mode] rate) -> 48 kHz float audio.

    deemphasis: time constant in seconds for wbfm. Narrow FM keeps its usual 75 us."""

    def __init__(self, mode, squelch_db=None, volume=1.0, deemph=True, deemphasis=DEEMPHASIS):
        gr.hier_block2.__init__(
            self,
            f"demod_{mode}",
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
            gr.io_signature(1, 1, gr.sizeof_float),
        )
        rate = MODES[mode][0]
        chain = []
        if squelch_db is not None:
            # gate=False: keep producing silence so audio and files stay in time.
            self.squelch = analog.pwr_squelch_cc(squelch_db, 1e-3, 0, False)
            chain.append(self.squelch)
        if mode == "wbfm":
            chain += wfm_chain(rate, deemphasis)
        elif mode == "nbfm":
            # Hams in Region 1 use 12.5 kHz channels, about 2.5 kHz deviation.
            chain.append(
                analog.nbfm_rx(
                    audio_rate=AUDIO_RATE,
                    quad_rate=rate,
                    tau=75e-6 if deemph else 1e-9,
                    max_dev=2.5e3,
                )
            )
        elif mode == "am":
            # AGC holds the carrier at 1.0; am_demod_cf subtracts 1.0, and the
            # DC blocker removes what is left while the AGC settles.
            chain.append(analog.agc2_cc(1e-1, 1e-3, 1.0, 1.0, 65536))
            chain.append(
                analog.am_demod_cf(
                    channel_rate=rate, audio_decim=1, audio_pass=4000, audio_stop=4800
                )
            )
            chain.append(filter.dc_blocker_ff(256, True))
        else:
            raise ValueError(f"mode {mode!r} has no audio (use one of wbfm, nbfm, am)")
        self.volume = blocks.multiply_const_ff(volume)
        chain.append(self.volume)
        self.connect(self, *chain, self)


class Receiver(gr.hier_block2):
    """Channelizer + Demodulator: wide IQ in, 48 kHz audio out."""

    def __init__(self, in_rate, offset, mode, squelch_db=None, volume=1.0, probe=None,
                 deemphasis=DEEMPHASIS):  # fmt: skip
        """probe: optional complex sink fed with the channel (e.g. an EventProbe).
        deemphasis: of broadcast FM, in seconds."""
        gr.hier_block2.__init__(
            self,
            f"rx_{mode}",
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
            gr.io_signature(1, 1, gr.sizeof_float),
        )
        chan_rate, cutoff, _ = MODES[mode]
        self.chan = Channelizer(in_rate, offset, chan_rate, cutoff)
        self.demod = Demodulator(mode, squelch_db, volume, deemphasis=deemphasis)
        # Signal level of the channel, for meters and logs (dBFS ≈ 10·log10(level)).
        self.level = analog.probe_avg_mag_sqrd_c(0, 2e-4)
        self.connect(self, self.chan, self.demod, self)
        self.connect(self.chan, self.level)
        # GNU Radio connects the native block. Keep its Python callbacks
        # alive after multi.build returns, through the final stop() flush.
        self.probe = probe
        if self.probe is not None:
            self.connect(self.chan, self.probe)

    def level_db(self):
        return 10 * math.log10(max(self.level.level(), 1e-20))

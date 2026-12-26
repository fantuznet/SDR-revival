"""Low-power transmit test for the HackRF and the bladeRF (licensed amateurs only).

What goes on air: see sdrdsp/txplan.py (cw beacon, nbfm test tone, aprs
packets, playback of your own IQ recordings), which also holds the checks
that need no GNU Radio.

The guard (sdrdsp.bands.check_tx, via txplan.plan) runs before the radio is opened: the signal
and the LO must both fall inside one allowed band. The LO is offset from the
signal so that LO leakage does not sit on top of it, and the guard checks
that leakage is still in band. Power starts at the lowest gain.

Always connect a dummy load (and an attenuator if you listen with another
SDR) for first tests, and use a band-pass filter before any antenna: the
HackRF and bladeRF put out strong harmonics.
"""

import numpy as np

from gnuradio import analog, blocks, filter, gr

from .bands import load_tx_bands  # noqa: F401  (re-exported like the names below)
from .txplan import (  # noqa: F401  (re-exported: flowgraphs import sdrdsp.tx)
    APRS_DEVIATION,
    AUDIO_RATE,
    FM_DEVIATION,
    ID_OFFSET,
    MCW_TONE,
    TEST_TONE,
    aprs_message,
    baseband_message,
    id_envelope,
    occupied_bw,
    on_air,
    plan,
)


class TxBaseband(gr.hier_block2):
    """Message -> complex baseband at tx_rate, shifted by `offset` Hz from the LO."""

    def __init__(self, mode, message, tx_rate, offset, deviation=FM_DEVIATION):
        gr.hier_block2.__init__(
            self,
            "tx_baseband",
            gr.io_signature(0, 0, 0),
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
        )
        src = blocks.vector_source_f(message.tolist(), False)
        if mode == "cw":
            mod = blocks.float_to_complex()
            self.connect(src, mod)
        else:
            mod = analog.frequency_modulator_fc(2 * np.pi * deviation / AUDIO_RATE)
            self.connect(src, mod)
        # Two stages: 48 kHz -> 240 kHz (x5), then on to tx_rate.
        up1 = filter.rational_resampler_ccc(5, 1, [], 0.4)
        i2, d2 = _ratio(tx_rate, AUDIO_RATE * 5)
        up2 = filter.rational_resampler_ccc(i2, d2, [], 0.4)
        shift = analog.sig_source_c(tx_rate, analog.GR_COS_WAVE, offset, 1.0, 0)
        mix = blocks.multiply_cc()
        # Keep the peak below full scale so the DAC never clips.
        level = blocks.multiply_const_cc(0.7)
        self.connect(mod, up1, up2, (mix, 0))
        self.connect(shift, (mix, 1))
        self.connect(mix, level, self)


def _ratio(out_rate, in_rate):
    from fractions import Fraction

    r = Fraction(int(out_rate), int(in_rate))
    return r.numerator, r.denominator


# ------------------------------------------------------------------ playback


def _recording_peak(base, chunk=1 << 22):
    from . import sigmf_io

    info = sigmf_io.read_meta(base)
    bps = sigmf_io.DATATYPES[info["datatype"]][0]
    total = info["data"].stat().st_size // bps
    peak = 0.0
    for start in range(0, total, chunk):
        x = sigmf_io.read_samples(base, start, chunk)
        if x.size:
            peak = max(peak, float(np.abs(x).max()))
    return peak, total


class PlaybackSource(gr.sync_block):
    """CW ID, then an IQ recording (normalised to 0.7 peak), then the ID again.

    Everything at the recording's own sample rate, which is also the TX rate;
    the ID is a keyed carrier ID_OFFSET above the centre.
    """

    def __init__(self, base, call, wpm=18):
        gr.sync_block.__init__(self, "sdrdsp_playback", None, [np.complex64])
        from . import sigmf_io

        self.base = base
        self.rate = sigmf_io.read_meta(base)["sample_rate"]
        peak, total = _recording_peak(base)
        self.scale = 0.7 / peak if peak > 0 else 0.0
        self.env = id_envelope(call, wpm)
        n_id = int(self.env.size / AUDIO_RATE * self.rate)
        self.segments = [("id", n_id), ("rec", total), ("id", n_id)]
        self.total = 2 * n_id + total
        self.seg = 0
        self.pos = 0  # inside the current segment

    def _id(self, start, count):
        n = np.arange(start, start + count, dtype=np.float64)
        env = np.interp(n * (AUDIO_RATE / self.rate), np.arange(self.env.size), self.env, right=0)
        tone = np.exp(2j * np.pi * ID_OFFSET * n / self.rate)
        return (0.7 * env * tone).astype(np.complex64)

    def _rec(self, start, count):
        from . import sigmf_io

        return sigmf_io.read_samples(self.base, start, count) * np.float32(self.scale)

    def work(self, input_items, output_items):
        out = output_items[0]
        done = 0
        while done < len(out) and self.seg < len(self.segments):
            kind, size = self.segments[self.seg]
            take = min(len(out) - done, size - self.pos)
            if take > 0:
                chunk = self._id(self.pos, take) if kind == "id" else self._rec(self.pos, take)
                out[done : done + chunk.size] = chunk
                done += chunk.size
                self.pos += chunk.size
                if chunk.size < take:  # the recording was shorter than its header said
                    self.pos = size
            if self.pos >= size:
                self.seg += 1
                self.pos = 0
        if done == 0:
            return -1  # WORK_DONE
        return done

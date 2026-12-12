"""Low-power transmit test for the HackRF and the bladeRF (licensed amateurs only).

What goes on air, in order:

    CW mode:    "VVV DE <CALL>"  then a steady carrier  then "DE <CALL> K"
    NBFM mode:  the same message as MCW (800 Hz keyed tone, FM), then a
                1 kHz test tone, then the ID again

The guard (sdrdsp.bands.check_tx) runs before the radio is opened: the signal
and the LO must both fall inside one allowed band. The LO is offset from the
signal so that LO leakage does not sit on top of it, and the guard checks
that leakage is still in band. Power starts at the lowest gain.

Always connect a dummy load (and an attenuator if you listen with another
SDR) for first tests, and use a band-pass filter before any antenna: the
HackRF and bladeRF put out strong harmonics.
"""

import numpy as np

from gnuradio import analog, blocks, filter, gr

from . import morse
from .bands import check_tx

AUDIO_RATE = 48000
MCW_TONE = 800.0
TEST_TONE = 1000.0
FM_DEVIATION = 2.5e3  # 12.5 kHz channel spacing


def baseband_message(mode, callsign, carrier_s=5.0, wpm=18):
    """Return float samples at 48 kHz: CW envelope, or FM audio (MCW + tone)."""
    call = callsign.upper()
    head = morse.envelope(f"VVV DE {call}", wpm, AUDIO_RATE)
    tail = morse.envelope(f"DE {call} K", wpm, AUDIO_RATE)
    gap = np.zeros(int(0.5 * AUDIO_RATE))
    n = int(carrier_s * AUDIO_RATE)
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, int(0.005 * AUDIO_RATE)))
    steady = np.ones(n)
    steady[: ramp.size] = ramp
    steady[-ramp.size :] = ramp[::-1]
    if mode == "cw":
        return np.concatenate([gap, head, gap, steady, gap, tail, gap]).astype(np.float32)
    if mode == "nbfm":

        def tone(env, f):
            t = np.arange(env.size) / AUDIO_RATE
            return env * np.sin(2 * np.pi * f * t)

        parts = [
            gap,
            tone(head, MCW_TONE),
            gap,
            tone(steady, TEST_TONE),
            gap,
            tone(tail, MCW_TONE),
            gap,
        ]
        return (0.9 * np.concatenate(parts)).astype(np.float32)
    raise ValueError("mode must be cw or nbfm")


class TxBaseband(gr.hier_block2):
    """Message -> complex baseband at tx_rate, shifted by `offset` Hz from the LO."""

    def __init__(self, mode, message, tx_rate, offset):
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
            mod = analog.frequency_modulator_fc(2 * np.pi * FM_DEVIATION / AUDIO_RATE)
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


def occupied_bw(mode):
    return 500.0 if mode == "cw" else 2 * (FM_DEVIATION + TEST_TONE) + 2e3


def plan(freq, mode, lo_offset):
    """Validate and return (lo frequency, band)."""
    lo = freq - lo_offset
    band = check_tx(freq, lo, occupied_bw(mode))
    return lo, band

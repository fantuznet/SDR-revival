#!/usr/bin/env python3
"""Put acarsdec's own test recording back on the air, as IQ.

acarsdec's source ships test.wav: four airband channels as a receiver heard
them (12 kS/s audio, seven messages). sdrbox gives acarsdec IQ instead, a
slice around all channels (sdrbox/commands.py, _acarsdec), so a check on the
sound alone would skip its tuning and filtering. This AM-modulates each
channel onto its own frequency in such a slice.

Usage: acars_iq.py test.wav OUT RATE CENTRE_HZ CHANNEL_HZ...
"""

import sys
import wave

import numpy as np


def main(argv: list[str]) -> None:
    source, out = argv[0], argv[1]
    rate, centre, *channels = (int(a) for a in argv[2:])
    with wave.open(source) as w:
        audio_rate, heard = w.getframerate(), w.getnchannels()
        audio = np.frombuffer(w.readframes(w.getnframes()), "<i2").reshape(-1, heard)
    if rate % audio_rate or len(channels) != heard:
        raise SystemExit(f"{source} has {heard} channels at {audio_rate} S/s")
    up = rate // audio_rate
    at = np.arange(len(audio) * up)
    iq = np.zeros(at.size, np.complex128)
    for sound, freq in zip(audio.T, channels, strict=True):
        level = np.interp(at / up, np.arange(len(sound)), sound / np.abs(sound).max())
        iq += (1 + 0.8 * level) * np.exp(2j * np.pi * (freq - centre) / rate * at)
    iq *= 0.8 * 32767 / np.abs(iq).max()
    np.stack([iq.real, iq.imag], 1).astype("<i2").tofile(out)


if __name__ == "__main__":
    main(sys.argv[1:])

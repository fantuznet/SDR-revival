"""Synthetic recordings: a known tone, modulated, at a known offset, plus noise.

Lets every receive chain be tested (and demonstrated) with no radio attached:
demodulate the file and the tone must come back out.
"""

import numpy as np

from . import morse as morse_code
from . import sigmf_io

MORSE_LEAD = 0.3  # seconds of noise before the first Morse element
MORSE_TAIL = 0.5  # and after the last one


def morse_keying(text, wpm, rate, seconds):
    """Keying envelope at `rate`: the carrier is on only while the key is down.

    The envelope is shaped at 48 kHz and stretched, so long recordings at
    MS/s rates stay quick to make. Returns (envelope, total seconds).
    """
    env_rate = 48000.0
    env = morse_code.envelope(text, wpm, env_rate)
    total = max(seconds, MORSE_LEAD + env.size / env_rate + MORSE_TAIL)
    n = int(total * rate)
    t = np.arange(n) / rate - MORSE_LEAD
    keyed = np.interp(t, np.arange(env.size) / env_rate, env, left=0.0, right=0.0)
    return keyed, total


def aprs_audio(packets, rate, seconds):
    """AFSK1200 APRS packets as audio at `rate`, padded to at least `seconds`."""
    from .afsk import afsk1200, aprs_frames

    audio_rate = 48000
    audio = afsk1200(aprs_frames(packets), audio_rate).astype(np.float32) / 32767 / 0.5
    # Radios send FM voice and packet with 75 us pre-emphasis (receivers undo it).
    spec = np.fft.rfft(audio)
    f = np.fft.rfftfreq(audio.size, 1 / audio_rate)
    audio = np.fft.irfft(spec * (1 + 1j * f / 2122.0), audio.size)
    audio /= np.max(np.abs(audio)) or 1.0
    total = max(seconds, audio.size / audio_rate + 0.5)
    t = np.arange(int(total * rate)) / rate
    return np.interp(t, np.arange(audio.size) / audio_rate, audio, left=0.0, right=0.0), total


def make_iq(
    mode,
    seconds,
    rate,
    offset,
    tone=1000.0,
    snr_db=30.0,
    seed=1,
    morse=None,
    wpm=20.0,
    aprs=0,
):
    """Modulated tone plus noise; with morse="TEXT" the carrier is keyed (OOK);
    with aprs=N the audio is N APRS packets (AFSK1200) instead of a tone."""
    keying = None
    if morse:
        keying, seconds = morse_keying(morse, wpm, rate, seconds)
    if aprs:
        audio, seconds = aprs_audio(aprs, rate, seconds)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    if not aprs:
        audio = np.sin(2 * np.pi * tone * t)
    if mode == "wbfm":
        phase = 2 * np.pi * 75e3 * np.cumsum(audio) / rate
        sig = np.exp(1j * phase)
    elif mode == "nbfm":
        phase = 2 * np.pi * 2.5e3 * np.cumsum(audio) / rate
        sig = np.exp(1j * phase)
    elif mode == "am":
        sig = (1.0 + 0.6 * audio).astype(complex) / 1.6
    else:
        raise ValueError(mode)
    sig = sig * np.exp(2j * np.pi * offset * t) * 0.3
    rng = np.random.default_rng(seed)
    p_sig = np.mean(np.abs(sig) ** 2)  # noise is set against the key-down level
    if keying is not None:
        sig = sig * keying
    p_noise = p_sig / 10 ** (snr_db / 10)
    noise = np.sqrt(p_noise / 2) * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    return (sig + noise).astype(np.complex64)


def write_test_recording(
    base,
    mode="nbfm",
    seconds=2.0,
    rate=2.4e6,
    center=145.0e6,
    offset=250e3,
    tone=1000.0,
    snr_db=30.0,
    datatype="cf32_le",
    morse=None,
    wpm=20.0,
    aprs=0,
):
    iq = make_iq(mode, seconds, rate, offset, tone, snr_db, morse=morse, wpm=wpm, aprs=aprs)
    data, _ = sigmf_io.paths(base)
    data.parent.mkdir(parents=True, exist_ok=True)
    if datatype == "cf32_le":
        iq.tofile(data)
    elif datatype == "ci16_le":
        inter = np.empty(iq.size * 2, dtype="<i2")
        inter[0::2] = np.clip(iq.real * 32767, -32768, 32767)
        inter[1::2] = np.clip(iq.imag * 32767, -32768, 32767)
        inter.tofile(data)
    elif datatype == "ci8":
        inter = np.empty(iq.size * 2, dtype="i1")
        inter[0::2] = np.clip(iq.real * 127, -128, 127)
        inter[1::2] = np.clip(iq.imag * 127, -128, 127)
        inter.tofile(data)
    elif datatype == "cu8":
        inter = np.empty(iq.size * 2, dtype="u1")
        inter[0::2] = np.clip(iq.real * 127.5 + 127.5, 0, 255)
        inter[1::2] = np.clip(iq.imag * 127.5 + 127.5, 0, 255)
        inter.tofile(data)
    else:
        raise ValueError(datatype)
    return sigmf_io.write_meta(
        base,
        datatype,
        rate,
        center,
        hw="synthetic (sdrdsp testsignal)",
        description=f"{mode} {tone:g} Hz tone at {(center + offset) / 1e6:.4f} MHz, SNR {snr_db:g} dB"
        + (f", keyed in Morse at {wpm:g} wpm: {morse.upper()}" if morse else "")
        + (f", {aprs} APRS packets (AFSK1200) instead of the tone" if aprs else ""),
        recorder="sdrdsp testsignal",
    )

"""Ham chat: short text messages between your own radios (like Flipper's Sub-GHz chat).

A message is an AX.25 UI frame from your callsign (so it identifies itself)
to the address SDRCHT, sent as Bell 202 AFSK 1200 on narrow FM, the same
signal as APRS and packet radio: Dire Wolf, multimon-ng and any TNC read it
too. Sending needs a licence and goes through the TX guard on an amateur
band; listening works on any recording or radio.
"""

from __future__ import annotations

import itertools

import numpy as np

from ..afsk import _crc_x25, afsk1200, ax25_frame
from .common import channel, fm_demod, smooth

DEST = "SDRCHT"
AUDIO_RATE = 48000
DEVIATION = 3000.0
MAX_TEXT = 200


def frame(callsign: str, text: str) -> bytes:
    if not text or len(text) > MAX_TEXT:
        raise ValueError(f"a message is 1..{MAX_TEXT} characters")
    return ax25_frame(callsign.upper(), DEST, text)


def message_iq(callsign: str, texts: list[str], rate: int = AUDIO_RATE) -> np.ndarray:
    """NBFM baseband (complex, at rate) carrying the messages."""
    audio = afsk1200([frame(callsign, t) for t in texts], rate).astype(np.float32) / 32767
    phase = 2 * np.pi * DEVIATION / 0.5 * np.cumsum(audio) / rate  # audio peaks at 0.5
    lead = np.zeros(int(0.1 * rate))
    return (0.7 * np.exp(1j * np.concatenate((lead, phase, lead + phase[-1])))).astype(np.complex64)


# -- receive --------------------------------------------------------------------------


def afsk_symbols(audio: np.ndarray, rate: float) -> list[int]:
    """Audio -> line symbols (1 = mark tone) by tone energy and run lengths."""
    sps = rate / 1200.0
    n = round(sps)
    t = np.arange(n) / rate
    m = np.abs(np.convolve(audio, np.exp(-2j * np.pi * 1200 * t), "same"))
    s = np.abs(np.convolve(audio, np.exp(-2j * np.pi * 2200 * t), "same"))
    d = smooth(m - s, max(1, n // 4))
    level = (d > 0).astype(np.int8)
    edges = np.flatnonzero(np.diff(level)) + 1
    starts = np.concatenate(([0], edges))
    ends = np.concatenate((edges, [level.size]))
    out: list[int] = []
    for a, b in zip(starts, ends, strict=True):
        k = round((b - a) / sps)
        out += [int(level[a])] * k
    return out


def nrzi(symbols: list[int]) -> list[int]:
    return [1 if a == b else 0 for a, b in itertools.pairwise(symbols)]


def hdlc_frames(bits: list[int]) -> list[bytes]:
    """Frames between flags, bit-unstuffed, with a good FCS (FCS removed)."""
    out = []
    s = "".join(map(str, bits))
    for chunk in s.split("01111110"):
        if len(chunk) < 8 * 18:
            continue
        unstuffed, ones = [], 0
        bad = False
        for ch in chunk:
            if ones == 5:
                if ch == "1":
                    bad = True
                    break
                ones = 0
                continue
            unstuffed.append(ch)
            ones = ones + 1 if ch == "1" else 0
        if bad or len(unstuffed) % 8:
            continue
        data = bytes(
            sum(int(unstuffed[i + k]) << k for k in range(8)) for i in range(0, len(unstuffed), 8)
        )
        body, fcs = data[:-2], data[-2:]
        if _crc_x25(body) == fcs[0] | (fcs[1] << 8):
            out.append(body)
    return out


def parse(body: bytes) -> dict | None:
    """AX.25 UI frame -> {'from', 'to', 'text'} (None if not one)."""
    if len(body) < 16:
        return None

    def call(b: bytes) -> str:
        name = "".join(chr(c >> 1) for c in b[:6]).strip()
        ssid = (b[6] >> 1) & 0x0F
        return f"{name}-{ssid}" if ssid else name

    to, frm = call(body[0:7]), call(body[7:14])
    k = 14
    last = body[13] & 1
    while not last and k + 7 <= len(body):  # digipeater path
        last = body[k + 6] & 1
        k += 7
    if body[k : k + 2] != b"\x03\xf0":
        return None
    return {"from": frm, "to": to, "text": body[k + 2 :].decode("latin-1")}


def listen(
    iq: np.ndarray, rate: float, offset: float = 0.0, everything: bool = False
) -> list[dict]:
    """Messages in a recording (complex baseband, the channel `offset` Hz from centre)."""
    y, r = channel(iq, rate, offset, 2 * (DEVIATION + 2400), out_rate=AUDIO_RATE)
    audio = fm_demod(y)
    msgs = []
    for body in hdlc_frames(nrzi(afsk_symbols(audio, r))):
        m = parse(body)
        if m and (everything or m["to"] == DEST):
            msgs.append(m)
    return msgs

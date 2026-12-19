"""Ham chat: short text messages between your own radios (like Flipper's Sub-GHz chat).

A message is an AX.25 UI frame from your callsign (so it identifies itself)
to the address SDRCHT, sent as Bell 202 AFSK 1200 on narrow FM, the same
signal as APRS and packet radio: Dire Wolf, multimon-ng and any TNC read it
too. Sending needs a licence and goes through the TX guard on an amateur
band; listening works on any recording or radio.
"""

from __future__ import annotations

import numpy as np

from .. import afsk_rx
from ..afsk import afsk1200, ax25_frame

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


def parse(body: bytes) -> dict | None:
    """AX.25 UI frame -> {'from', 'to', 'text'} (None if not one)."""
    d = afsk_rx.ax25_decode(body)
    if d is None or not d["ui"]:
        return None
    return {"from": d["src"], "to": d["dst"], "text": d["info"]}


def listen(
    iq: np.ndarray, rate: float, offset: float = 0.0, everything: bool = False
) -> list[dict]:
    """Messages in a recording (complex baseband, the channel `offset` Hz from centre),
    read by the built-in AFSK receiver (sdrdsp/afsk_rx.py)."""
    msgs = []
    for f in afsk_rx.decode_iq(iq, rate, offset):
        if f["ui"] and (everything or f["dst"] == DEST):
            msgs.append({"from": f["src"], "to": f["dst"], "text": f["info"]})
    return msgs

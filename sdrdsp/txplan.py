"""What a transmission will send, and whether it may: no GNU Radio needed.

`sdrdsp tx-test --check` prints plan() as JSON, so sdrbox's TX page can
refuse a request (and show what would go on air) without opening a radio.
The same plan() runs again right before the radio opens.

Modes (all identify with the licence callsign):

    cw        CW beacon: "<text or VVV> DE <CALL>", a steady carrier, "DE <CALL> K"
    nbfm      test tone: the same message as MCW (800 Hz keyed tone, FM),
              a 1 kHz tone, then the ID again
    aprs      APRS packets (AX.25 UI frames, AFSK1200 over NBFM); the
              callsign is the packet's source address
    playback  one of your own IQ recordings (SigMF), with a CW ID before and
              after it; the whole recording bandwidth must fit in one band
"""

import math
import re

import numpy as np

from . import morse
from .bands import TxNotAllowed, check_tx, load_tx_bands, occupied_span

AUDIO_RATE = 48000
MCW_TONE = 800.0
TEST_TONE = 1000.0
FM_DEVIATION = 2.5e3  # 12.5 kHz channel spacing
APRS_DEVIATION = 3.0e3
APRS_TOCALL = "APZSDR"  # APZxxx: experimental software
ID_OFFSET = 25e3  # playback: the CW ID sits this far above the recording centre
MODES = ("cw", "nbfm", "aprs", "playback")
DEFAULT_MAX_SECONDS = 300.0
# Sample rates each radio can send (playback goes out at the recording's rate).
TX_RATES = {"hackrf": (2e6, 20e6), "bladerf": (0.16e6, 40e6)}
# The signal (offset from the LO plus half its width) must stay inside this
# fraction of the TX rate: well short of Nyquist (0.5), where it would wrap,
# and clear of the interpolation filters' transition band.
OFFSET_FRACTION = 0.4
DEFAULT_LO_OFFSET = 100e3
DEFAULT_TX_RATE = 2e6

CALL_RE = re.compile(r"^[A-Z0-9]{1,2}[0-9][A-Z0-9]{0,4}(-([0-9]|1[0-5]))?$")


class PlanError(ValueError):
    """The request is malformed (TxNotAllowed covers frequencies)."""


def callsign(text):
    """Upper-case callsign, optional SSID -0..-15 (APRS); refuse anything else."""
    call = str(text or "").strip().upper()
    if not CALL_RE.match(call):
        raise PlanError(f"{text!r} is not a callsign (e.g. HB9GUS or HB9GUS-7)")
    return call


def morse_text(text):
    """Keep what Morse can send; refuse text that would vanish."""
    clean = " ".join(str(text or "").upper().split())
    kept = "".join(c for c in clean if c == " " or c in morse.CODE)
    if clean and kept != clean:
        bad = sorted({c for c in clean if c != " " and c not in morse.CODE})
        raise PlanError(f"cannot send {''.join(bad)!r} in Morse")
    return kept


def _ramped_carrier(seconds):
    n = int(seconds * AUDIO_RATE)
    steady = np.ones(n)
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, int(0.005 * AUDIO_RATE)))
    if n > 2 * ramp.size:
        steady[: ramp.size] = ramp
        steady[-ramp.size :] = ramp[::-1]
    return steady


def baseband_message(mode, call, carrier_s=5.0, wpm=18, text=""):
    """Float samples at 48 kHz: CW envelope (cw), or FM audio (nbfm)."""
    call = call.upper()
    head = morse.envelope(f"{morse_text(text) or 'VVV'} DE {call}", wpm, AUDIO_RATE)
    tail = morse.envelope(f"DE {call} K", wpm, AUDIO_RATE)
    gap = np.zeros(int(0.5 * AUDIO_RATE))
    steady = _ramped_carrier(carrier_s)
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


def aprs_message(call, info, packets=1, spacing_s=2.0):
    """FM audio at 48 kHz: `packets` APRS UI frames from `call` to APZSDR."""
    from .afsk import afsk1200, ax25_frame

    info = str(info or "").strip() or ">sdrbox TX test"
    if not info.isascii() or len(info) > 200:
        raise PlanError("APRS text must be plain ASCII, at most 200 characters")
    if not 1 <= int(packets) <= 5:
        raise PlanError("APRS packets: 1 to 5")
    gap = np.zeros(int(spacing_s * AUDIO_RATE), np.float32)
    one = afsk1200([ax25_frame(call, APRS_TOCALL, info)], AUDIO_RATE, gap_s=0.0)
    one = (one.astype(np.float32) / 32767 * 1.6).clip(-0.9, 0.9)
    parts = [gap[: AUDIO_RATE // 2]]
    for _ in range(int(packets)):
        parts += [one, gap]
    return np.concatenate(parts).astype(np.float32)


def id_envelope(call, wpm=18, rate=AUDIO_RATE):
    """'DE <CALL>' keying envelope with half a second of quiet after it."""
    env = morse.envelope(f"DE {call.upper()}", wpm, rate)
    return np.concatenate([env, np.zeros(int(0.5 * rate))]).astype(np.float32)


def occupied_bw(mode, rate=None):
    if mode == "cw":
        return 500.0
    if mode == "nbfm":
        return 2 * (FM_DEVIATION + TEST_TONE) + 2e3
    if mode == "aprs":
        return 2 * (APRS_DEVIATION + 2200.0) + 2e3
    if mode == "playback":
        if not rate:
            raise PlanError("playback needs the recording's sample rate")
        return float(rate)  # the whole recording span, whatever is in it
    raise PlanError(f"mode must be one of {', '.join(MODES)}")


def _check_offset(freq, lo, bw, tx_rate):
    """The signal must sit well inside the TX sample rate around the LO.

    The baseband is shifted by freq - lo at tx_rate; past Nyquist that shift
    wraps round and the signal goes out somewhere the band check never saw
    (--lo-offset 1.5M at 2 MS/s puts it 2 MHz below the checked frequency).
    """
    if tx_rate is None:
        return
    if not math.isfinite(tx_rate) or tx_rate <= 0:
        raise PlanError("the TX sample rate must be positive and finite")
    reach = abs(freq - lo) + bw / 2
    if reach > OFFSET_FRACTION * tx_rate:
        raise PlanError(
            f"the signal would sit {reach / 1e3:g} kHz from the LO, more than "
            f"{OFFSET_FRACTION:g} x the {tx_rate / 1e6:g} MS/s TX rate: lower --lo-offset "
            "or raise --rate"
        )


def plan(freq, mode, lo_offset, rate=None, tx_rate=None):
    """Validate and return (lo frequency, band). Playback: LO at the centre.

    The LO goes lo_offset below the signal; when that would leave the band
    (the CW segment at the bottom of 2 m), it goes lo_offset above instead.
    `tx_rate` (not playback) is the rate the baseband is sent at.
    """
    bw = occupied_bw(mode, rate)
    if mode == "playback":
        return freq, check_tx(freq, freq, bw)
    return plan_offset(freq, bw, lo_offset, tx_rate)


def plan_offset(freq, bw, lo_offset, tx_rate):
    """Use one allowlist snapshot for both candidate LOs, including gadgets."""
    bands = load_tx_bands()
    sides = [freq - lo_offset] if lo_offset == 0 else [freq - lo_offset, freq + lo_offset]
    refused = None
    for lo in sides:
        _check_offset(freq, lo, bw, tx_rate)
        try:
            return lo, check_tx(freq, lo, bw, bands)
        except TxNotAllowed as exc:
            refused = refused or exc
    raise refused


def recording_info(base):
    """Sample rate, datatype and length of a SigMF recording (playback)."""
    from . import sigmf_io

    try:
        meta = sigmf_io.read_meta(base)
    except (OSError, KeyError, ValueError) as exc:
        raise PlanError(f"cannot read recording {base}: {exc}") from None
    bps = sigmf_io.DATATYPES[meta["datatype"]][0]
    samples = meta["data"].stat().st_size // bps if meta["data"].exists() else 0
    if samples == 0:
        raise PlanError(f"recording {base} is empty")
    return {
        "data": str(meta["data"]),
        "datatype": meta["datatype"],
        "sample_rate": meta["sample_rate"],
        "samples": samples,
        "seconds": samples / meta["sample_rate"],
    }


def summary(
    device,
    freq,
    mode,
    call,
    *,
    lo_offset=DEFAULT_LO_OFFSET,
    tx_rate=DEFAULT_TX_RATE,
    carrier_s=5.0,
    wpm=18,
    text="",
    aprs_text="",
    packets=1,
    recording=None,
    max_seconds=DEFAULT_MAX_SECONDS,
):
    """Everything --check reports: band, LO, how long, what is sent.

    Raises PlanError or bands.TxNotAllowed when the transmission is refused.
    """
    call = callsign(call)
    if not (isinstance(wpm, (int, float)) and math.isfinite(wpm) and 5 <= wpm <= 60):
        raise PlanError("--wpm must be between 5 and 60")
    if not (isinstance(carrier_s, (int, float)) and math.isfinite(carrier_s) and carrier_s >= 0):
        raise PlanError("--carrier-seconds must be 0 or more")
    rate = None
    rec = None
    kind = str(device).partition(":")[0].lower()
    lo_rate, hi_rate = TX_RATES.get(kind, (0, float("inf")))
    if mode != "playback" and not lo_rate <= tx_rate <= hi_rate:
        raise PlanError(
            f"--rate {tx_rate / 1e6:g} MS/s: {kind} sends {lo_rate / 1e6:g}-{hi_rate / 1e6:g} MS/s"
        )
    if mode == "playback":
        if not recording:
            raise PlanError("playback needs --file <recording.sigmf-meta>")
        rec = recording_info(recording)
        rate = rec["sample_rate"]
        if not lo_rate <= rate <= hi_rate:
            raise PlanError(
                f"the recording is {rate / 1e6:g} MS/s; {kind} sends "
                f"{lo_rate / 1e6:g}-{hi_rate / 1e6:g} MS/s"
            )
    lo, band = plan(freq, mode, lo_offset, rate, None if mode == "playback" else tx_rate)
    if mode in ("cw", "nbfm"):
        seconds = baseband_message(mode, call, carrier_s, wpm, text).size / AUDIO_RATE
        what = f"{'CW beacon' if mode == 'cw' else 'NBFM test tone'} with ID {call}"
    elif mode == "aprs":
        seconds = aprs_message(call, aprs_text, packets).size / AUDIO_RATE
        what = f"{packets} APRS packet(s) {call}>{APRS_TOCALL}"
    else:
        ident = 2 * id_envelope(call, wpm).size / AUDIO_RATE
        seconds = rec["seconds"] + ident
        what = f"IQ playback {rec['seconds']:.1f} s at {rate / 1e6:g} MS/s, CW ID {call}"
    if seconds > max_seconds:
        raise PlanError(f"{seconds:.0f} s is longer than the {max_seconds:.0f} s limit")
    bw = occupied_bw(mode, rate)
    low, high = occupied_span(freq, lo, bw)
    out = {
        "device": device,
        "mode": mode,
        "freq": freq,
        "lo": lo,
        "band": band.name,
        "band_low": band.low,
        "band_high": band.high,
        "occupied_bw": bw,
        # Everything that goes on air, the LO leak included (the TX guard
        # pauses receivers near any of it, not only near the centre).
        "span_low": low,
        "span_high": high,
        "tx_rate": rate if mode == "playback" else tx_rate,
        "seconds": round(seconds, 2),
        "callsign": call,
        "what": what,
    }
    if rec:
        out["recording"] = {k: rec[k] for k in ("datatype", "sample_rate", "seconds")}
    return out

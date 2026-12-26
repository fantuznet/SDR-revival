"""What a transmission will send, and whether it may: no GNU Radio needed.

`sdrdsp tx-test --check` prints plan() as JSON, so sdrbox's TX page can
refuse a request (and show what would go on air) without opening a radio.
The same plan() runs again right before the radio opens.

Modes (all identify with the licence callsign, abroad with the prefix of the
country in front, F/HB9XYZ, see on_air()):

    cw        CW beacon: "<text or VVV> DE <CALL>", a steady carrier, "DE <CALL> K"
    nbfm      test tone: the same message as MCW (800 Hz keyed tone, FM),
              a 1 kHz tone, then the ID again
    aprs      APRS packets (AX.25 UI frames, AFSK1200 over NBFM); the
              callsign is the packet's source address, which has no room for
              a prefix: abroad the text ends with the full call
    playback  one of your own IQ recordings (SigMF), with a CW ID before and
              after it; the whole recording bandwidth must fit in one band
"""

import math
import re

import numpy as np

from . import morse
from .bands import (
    SYSTEM_BANDS_FILE,
    Limits,
    SignalNotAllowed,
    TxNotAllowed,
    bands_file,
    check_tx,
    load_tx_bands,
    occupied_span,
)
from .countries import MODES as KINDS
from .countries import licences_of
from .devices import DEVICES
from .units import fmt_hz

AUDIO_RATE = 48000
MCW_TONE = 800.0
TEST_TONE = 1000.0
FM_DEVIATION = 2.5e3  # 12.5 kHz channel spacing
APRS_DEVIATION = 3.0e3
APRS_TOCALL = "APZSDR"  # APZxxx: experimental software
ID_OFFSET = 25e3  # playback: the CW ID sits this far above the recording centre
APRS_TEXT_MAX = 200
MODES = ("cw", "nbfm", "aprs", "playback")
# What each mode counts as where a country opens a segment to some signals only.
# A recording can hold anything, so it needs a segment that is open to everything.
NEEDS = {"cw": ("cw",), "nbfm": ("voice",), "aprs": ("data",), "playback": KINDS}
DEFAULT_MAX_SECONDS = 300.0
# Sample rates each radio can send (playback goes out at the recording's rate).
TX_RATES = {"hackrf": (2e6, 20e6), "bladerf": (0.16e6, 40e6)}
# The HackRF One's amplifier (MGA-81563) is made for 100 MHz to 6 GHz. Below, full
# power easily destroys it: github.com/portapack-mayhem/mayhem-firmware/wiki, page
# Preamplifier-IC-replacement. Switched off it has no supply and the signal goes around it.
AMP_FROM = {"hackrf": 100e6}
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


def on_air(call, limits: Limits, abroad_as=None):
    """The call to identify with: HB9XYZ at home, F/HB9XYZ as a visitor in France.

    The prefix comes from the country's own rules (CEPT T/R 61-01) and the
    position, in the USA with the digit of the call district (W6 in California).
    A prefix typed in front of the call, or `abroad_as` from the settings, picks
    one where more than one fits. One that does not fit is refused, so that the
    box never names a place it is not in: a setting of another country is only
    ignored, but one with a digit of this country contradicts the position.
    """
    given, slash, own = str(call or "").strip().upper().rpartition("/")
    own = callsign(own)
    if (classes := licences_of(own)) and limits.licence not in classes:
        whose = classes[0] if len(classes) == 1 else classes[0][:2]
        file = path if (path := bands_file()).is_file() else SYSTEM_BANDS_FILE
        raise PlanError(
            f"{own} is a {whose} call, but the TX band list is for the licence "
            f'{limits.licence}: write your own as `licence = ".."` in {file}'
        )
    visitor, where = limits.visitor, limits.where
    if visitor is None:
        if slash:
            raise PlanError(
                f"{given}/{own}: a prefix is for visits, and "
                + (
                    f"the station is at home in {where.name}"
                    if where
                    else "no position is saved that says the station is abroad"
                )
            )
        return own
    prefix = limits.prefixes[0]
    wanted = given if slash else str(abroad_as or "").strip().upper()
    if wanted in limits.prefixes and not (visitor.needs_digit and wanted == visitor.prefix):
        return f"{wanted}/{own}"
    if (
        visitor.may_digit
        and not (visitor.needs_digit and visitor.areas)  # there the place says which
        and visitor.prefix in limits.prefixes
        and wanted[:-1] == visitor.prefix
        and wanted[-1] in "0123456789"
        and wanted not in visitor.areas.values()  # EA8 is the Canary Islands
    ):
        return f"{wanted}/{own}"
    if visitor.needs_digit and prefix == visitor.prefix:
        if visitor.areas:
            raise PlanError(
                f"in {where.name} the district belongs in the call, and this place is in no "
                "district known here: check the saved position"
            )
        raise PlanError(
            f"in {where.name} the district belongs in the call, e.g. {prefix}6/{own}: give it "
            f"with the callsign, or as `abroad_as: {prefix}6` under `licence:` in the stations file"
        )
    calls = " or ".join(f"{p}/{own}" for p in limits.prefixes)
    if slash:
        raise PlanError(f"in {limits.place} the call is {calls}, not {given}/{own}")
    if visitor.needs_digit and wanted in (visitor.prefix, *visitor.areas.values()):
        raise PlanError(
            f"in {limits.place} the call is {calls}, but `abroad_as` says {wanted}: "
            f"write {limits.prefixes[0]} there or leave it out, or correct the saved position"
        )
    return f"{prefix}/{own}"


def also_fits(air, limits: Limits) -> list[str]:
    """The other forms of the call that are right here too: near the border of a
    district the outlines cannot tell the sides apart."""
    prefix, _slash, own = air.rpartition("/")
    return (
        [f"{p}/{own}" for p in limits.prefixes if p != prefix] if prefix in limits.prefixes else []
    )


def aprs_info(text, call, air):
    """The packet's text; abroad with the full call at the end."""
    info = str(text or "").strip() or ">sdrbox TX test"
    if air != call:
        air = air.partition("-")[0]
        info = f"{info} {air}"
    if not info.isascii() or len(info) > APRS_TEXT_MAX:
        raise PlanError(
            f"APRS text must be plain ASCII, at most {APRS_TEXT_MAX} characters"
            + (f" with {air} after it" if air != call else "")
        )
    return info


def morse_text(text):
    """Keep what Morse can send; refuse text that would vanish."""
    clean = " ".join(str(text or "").upper().split())
    kept = "".join(c for c in clean if c == " " or c in morse.CODE)
    if clean and kept != clean:
        bad = sorted({c for c in clean if c != " " and c not in morse.CODE})
        raise PlanError(f"cannot send {''.join(bad)!r} in Morse")
    return kept


def tx_ppm(device=None) -> float:
    """How far a radio's clock may be off; the worst of those that transmit when not known."""
    kind = str(device or "").partition(":")[0].lower()
    known = {k: d.tx_ppm for k, d in DEVICES.items() if d.tx}
    return known.get(kind, max(known.values()))


def _ramped_carrier(seconds):
    n = int(seconds * AUDIO_RATE)
    steady = np.ones(n)
    ramp = 0.5 - 0.5 * np.cos(np.linspace(0, np.pi, int(0.005 * AUDIO_RATE)))
    if n > 2 * ramp.size:
        steady[: ramp.size] = ramp
        steady[-ramp.size :] = ramp[::-1]
    return steady


def baseband_message(
    mode, call, carrier_s=5.0, wpm=18, text="", *, max_seconds=DEFAULT_MAX_SECONDS
):
    """Float samples at 48 kHz: CW envelope (cw), or FM audio (nbfm)."""
    if not (isinstance(carrier_s, (int, float)) and math.isfinite(carrier_s) and carrier_s >= 0):
        raise PlanError("--carrier-seconds must be 0 or more")
    if carrier_s > max_seconds:
        raise PlanError(f"{carrier_s:g} s of carrier is longer than the {max_seconds:g} s limit")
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
    if not info.isascii() or len(info) > APRS_TEXT_MAX:
        raise PlanError(f"APRS text must be plain ASCII, at most {APRS_TEXT_MAX} characters")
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


def plan(freq, mode, lo_offset, rate=None, tx_rate=None, bands=None, ppm=None):
    """Validate and return (lo frequency, band). Playback: LO at the centre.

    The LO goes lo_offset below the signal; when that would leave the band
    (the CW segment at the bottom of 2 m), it goes lo_offset above instead.
    `tx_rate` (not playback) is the rate the baseband is sent at, `ppm` how far the
    radio's clock may be off (None: the worst of them). Playback counts with the whole
    sample rate instead: at its edges the filters of both radios leave nothing.
    """
    ppm = tx_ppm() if ppm is None else ppm
    bw = occupied_bw(mode, rate)
    if mode == "playback":
        return freq, check_tx(freq, freq, bw, bands)
    return plan_offset(freq, bw, lo_offset, tx_rate, bands, NEEDS[mode], ppm)


def plan_offset(freq, bw, lo_offset, tx_rate, bands=None, needs=KINDS, ppm=0.0):
    """Use one allowlist snapshot for both candidate LOs, including gadgets."""
    bands = load_tx_bands() if bands is None else bands
    sides = [freq - lo_offset] if lo_offset == 0 else [freq - lo_offset, freq + lo_offset]
    refused = None
    for lo in sides:
        _check_offset(freq, lo, bw, tx_rate)
        try:
            return lo, check_tx(freq, lo, bw, bands, needs, ppm)
        except TxNotAllowed as exc:
            # The more telling reason: the LO above the signal may fit the band
            # where the signal itself is of a kind not allowed there.
            if refused is None or isinstance(exc, SignalNotAllowed):
                refused = exc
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


def emergency(freq, lo, bw, limits) -> str | None:
    """A warning when the signal or the leak of the LO falls on an emergency frequency."""
    from .countries.report import channels_near

    for r in channels_near(limits):
        on_it = freq - bw / 2 < r["high"] and r["low"] < freq + bw / 2
        if r["kind"] == "emergency" and (on_it or r["low"] <= lo <= r["high"]):
            what = "" if on_it else f"the radio's own carrier (LO) goes out at {fmt_hz(lo)}, and "
            return (
                f"{what}{fmt_hz(r['freq'])} is an emergency frequency in {r['country']} "
                f"({r['name']}). Listen first, and send nothing while emergency traffic is on it"
            )
    return None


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
    abroad_as=None,
    clock_ppm=None,
    amp=False,
):
    """Everything --check reports: band, LO, how long, what is sent.

    Raises PlanError or bands.TxNotAllowed when the transmission is refused.
    """
    bands = load_tx_bands()
    air = on_air(call, bands.limits, abroad_as)
    call = callsign(str(call).rpartition("/")[2])
    if not (isinstance(wpm, (int, float)) and math.isfinite(wpm) and 5 <= wpm <= 60):
        raise PlanError("--wpm must be between 5 and 60")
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
    ppm = tx_ppm(device) if clock_ppm is None else clock_ppm
    ppm = 0.0 if mode == "playback" else ppm
    lo, band = plan(
        freq, mode, lo_offset, rate, None if mode == "playback" else tx_rate, bands, ppm
    )
    info = None
    if mode in ("cw", "nbfm"):
        message = baseband_message(mode, air, carrier_s, wpm, text, max_seconds=max_seconds)
        seconds = message.size / AUDIO_RATE
        what = f"{'CW beacon' if mode == 'cw' else 'NBFM test tone'} with ID {air}"
    elif mode == "aprs":
        info = aprs_info(aprs_text, call, air)
        seconds = aprs_message(call, info, packets).size / AUDIO_RATE
        what = f"{packets} APRS packet(s) {call}>{APRS_TOCALL}"
    else:
        ident = 2 * id_envelope(air, wpm).size / AUDIO_RATE
        seconds = rec["seconds"] + ident
        what = f"IQ playback {rec['seconds']:.1f} s at {rate / 1e6:g} MS/s, CW ID {air}"
    if seconds > max_seconds:
        raise PlanError(f"{seconds:.0f} s is longer than the {max_seconds:.0f} s limit")
    bw = occupied_bw(mode, rate)
    low, high = occupied_span(freq, lo, bw)
    if amp and low < (amp_from := AMP_FROM.get(kind, 0)):
        raise PlanError(
            f"the {DEVICES[kind].label.partition(' + ')[0]}'s amplifier stays off below "
            f"{fmt_hz(amp_from)}: it breaks easily there. Transmit without it"
        )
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
        "ppm": ppm,  # how far the radio may be off; the band's edges are farther away
        "tx_rate": rate if mode == "playback" else tx_rate,
        "seconds": round(seconds, 2),
        "callsign": call,
        "on_air": air,
        "on_air_also": also_fits(air, bands.limits),
        "visiting": bands.limits.visitor is not None,
        "limits": bands.limits.text,
        # What the tables say about power here: shown, not measured.
        "power": bands.limits.power(low, high, bw),
        "what": what,
        "emergency": emergency(freq, lo, bw, bands.limits),
    }
    if info is not None:
        out["aprs_info"] = info
    if rec:
        out["recording"] = {k: rec[k] for k in ("datatype", "sample_rate", "seconds")}
    return out


def allowed_now(freq, lo, bw, needs=KINDS, ppm=0.0):
    """The check of a plan, to be asked again while it is on the air (gpsfix.watched):
    raises TxNotAllowed once the limits, by position or date, do not allow it any more."""
    return lambda: check_tx(freq, lo, bw, load_tx_bands(), needs, ppm)

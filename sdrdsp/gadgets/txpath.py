"""The one way a gadget goes on air (paint, pocsag, chat).

1. The band check (sdrdsp.bands.check_tx): the signal and the radio's LO
   (which leaks) must both sit inside one allowed amateur band. It refuses as
   well while the GPS puts the box elsewhere than its saved position, and a fix
   that comes in meanwhile stops the radio (sdrdsp.gpsfix).
2. A callsign is required, and a Morse ID (FM tone for FM signals, keyed
   carrier otherwise) follows every transmission, abroad with the country's
   prefix in front.
3. Without --tx the baseband goes to a SigMF file and nothing is keyed.
4. With --tx: --dummy-load must confirm a dummy load or a filtered antenna,
   sdrbox's TX guard pauses nearby receive stations (unless --no-guard),
   and the gain starts at the radio's lowest useful value.

Baseband arrives at 48 kS/s centred on the signal; GNU Radio resamples it
to the radio rate and applies the signed shift from the LO.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .. import gpsfix, morse, sigmf_io, txplan
from ..bands import TxNotAllowed, load_tx_bands, occupied_span
from ..countries import MODES
from ..devices import CLOCK_PPM_HELP
from ..units import fmt_hz
from .common import GadgetError

RATE = 48000
TX_RATE = txplan.DEFAULT_TX_RATE
ID_TONE = 800.0
ID_DEV = 2500.0


@dataclass
class Plan:
    freq: float
    lo: float
    band: str
    seconds: float
    span: tuple[float, float]
    still_allowed: Callable[[], object]  # asked again while it is on the air


def with_id(iq: np.ndarray, callsign: str, fm: bool, wpm: float = 20.0) -> np.ndarray:
    """The signal, a short pause, then "DE <CALL>" in Morse."""
    if not callsign or not callsign.strip():
        raise GadgetError("--callsign is required: every transmission ends with a Morse ID")
    env = morse.envelope(f"DE {callsign.upper()}", wpm, RATE)
    if fm:
        t = np.arange(env.size) / RATE
        audio = env * np.sin(2 * np.pi * ID_TONE * t)
        ident = np.exp(1j * 2 * np.pi * ID_DEV * np.cumsum(audio) / RATE)
    else:
        ident = env.astype(np.complex64)
    gap = np.zeros(int(0.3 * RATE), np.complex64)
    return np.concatenate((iq, gap, 0.7 * ident, gap)).astype(np.complex64)


def plan(
    freq: float,
    bw: float,
    seconds: float,
    lo_offset: float = txplan.DEFAULT_LO_OFFSET,
    needs: tuple[str, ...] = MODES,
    bands=None,
    ppm: float | None = None,
) -> Plan:
    ppm = txplan.tx_ppm() if ppm is None else ppm
    try:
        lo, band = txplan.plan_offset(freq, bw, lo_offset, TX_RATE, bands, needs, ppm)
    except (TxNotAllowed, txplan.PlanError) as exc:
        raise GadgetError(f"refused: {exc}") from None
    ok = txplan.allowed_now(freq, lo, bw, needs, ppm)
    return Plan(freq, lo, band.name, seconds, occupied_span(freq, lo, bw), ok)


def dry_run(base: str, iq: np.ndarray, p: Plan, what: str) -> str:
    sigmf_io.write_samples(
        base,
        iq,
        RATE,
        p.freq,
        datatype="cf32_le",
        description=f"{what}: what --tx would send ({p.band}), nothing transmitted",
        recorder="sdrdsp gadget (dry run)",
    )
    return (
        f"{base}.sigmf-meta: {p.seconds:.1f} s at {fmt_hz(p.freq)} ({p.band}); nothing transmitted"
    )


def tx_baseband(iq: np.ndarray, tx_rate: float, offset: float):
    """48 kS/s baseband -> tx_rate, shifted `offset` Hz above the LO (a GNU
    Radio hier block with one complex output). `sdrdsp perf --areas tx`
    measures this exact chain, so keep the radio out of it."""
    from fractions import Fraction

    from gnuradio import analog, blocks, filter, gr

    hb = gr.hier_block2(
        "gadget_tx_baseband", gr.io_signature(0, 0, 0), gr.io_signature(1, 1, gr.sizeof_gr_complex)
    )
    src = blocks.vector_source_c(iq.tolist(), False)
    up1 = filter.rational_resampler_ccc(5, 1, [], 0.4)  # 48k -> 240k
    r = Fraction(int(tx_rate), RATE * 5)
    up2 = filter.rational_resampler_ccc(r.numerator, r.denominator, [], 0.4)  # 240k -> tx_rate
    shift = analog.sig_source_c(tx_rate, analog.GR_COS_WAVE, offset, 1.0, 0)
    mixer = blocks.multiply_cc()
    hb.connect(src, up1, up2, (mixer, 0))
    hb.connect(shift, (mixer, 1))
    hb.connect(mixer, hb)
    # Python owns the blocks for as long as the hier block lives.
    hb._keep = (src, up1, up2, shift, mixer)
    return hb


def transmit(args, iq: np.ndarray, p: Plan, began) -> None:  # pragma: no cover - needs a radio
    """Send iq (48 kS/s, centred on p.freq) with the radio in args.tx. began: the saved
    position that the plan is for (gpsfix.place)."""
    from gnuradio import gr, soapy

    from .. import txguard
    from ..devices import parse_spec

    spec = parse_spec(args.tx)
    dev = spec.device
    if not dev.tx:
        raise GadgetError(f"{dev.label} cannot transmit")
    if not args.dummy_load:
        raise GadgetError(
            "add --dummy-load to confirm a dummy load (or filtered antenna) is connected"
        )
    gmin, gmax = dev.tx_gain_range
    gain = dev.tx_default_gain if args.gain is None else args.gain
    if not gmin <= gain <= gmax:
        raise GadgetError(f"TX gain for {spec.kind} must be {gmin}..{gmax} dB")
    guarded = False
    if not args.no_guard:
        try:
            got = txguard.begin(args.sdrbox, p.freq, spec.kind, p.seconds + 30, span=p.span)
        except txguard.GuardUnavailable as exc:
            raise GadgetError(
                f"{exc}. Start sdrbox (its TX guard pauses receivers near {fmt_hz(p.freq)}), "
                "or add --no-guard if no receiver can be hit"
            ) from None
        guarded = True
    try:
        if guarded:
            print(
                "TX guard: paused " + (", ".join(sorted(got.get("paused") or {})) or "none"),
                file=sys.stderr,
            )
        tb = gr.top_block("sdrdsp gadget tx")
        sink = soapy.sink(spec.soapy_args(), "fc32", 1, "", "", [""], [""])
        sink.set_sample_rate(0, TX_RATE)
        sink.set_frequency(0, p.lo)
        if spec.kind == "hackrf":
            sink.set_gain(0, "AMP", 0.0)
            sink.set_gain(0, "VGA", float(gain))
        else:
            sink.set_gain(0, float(gain))
        tb.connect(tx_baseband(iq, TX_RATE, p.freq - p.lo), sink)
        with gpsfix.watched(tb.stop, p.still_allowed, began=began) as moved:
            if not moved:
                print(
                    f"transmitting {p.seconds:.1f} s on {fmt_hz(p.freq)} ({p.band})",
                    file=sys.stderr,
                )
                tb.run()
        if moved:
            raise GadgetError(f"stopped: {moved[0]}")
    finally:
        if guarded:
            try:
                txguard.end(args.sdrbox)
            except txguard.GuardUnavailable as exc:
                print(f"TX guard: {exc}; stations resume after max_seconds", file=sys.stderr)


def send(args, iq: np.ndarray, bw: float, fm: bool, what: str, needs=MODES) -> str:
    """Add the ID, check the band, then dry-run (default) or transmit (--tx).

    `needs` is what the signal counts as (sdrdsp.bands.check_tx): cw, data, voice.
    """
    began = gpsfix.place()
    try:
        bands = load_tx_bands()
        call = txplan.on_air(args.callsign, bands.limits, getattr(args, "abroad_as", None))
    except (TxNotAllowed, txplan.PlanError) as exc:
        raise GadgetError(f"refused: {exc}") from None
    full = with_id(iq, call, fm)
    radio = getattr(args, "tx", None)
    ppm = getattr(args, "clock_ppm", None)
    if ppm is None:  # a file is for any radio, so the best of them judges it
        ppm = txplan.tx_ppm(radio or "bladerf")
    p = plan(args.freq_hz, bw, full.size / RATE, needs=needs, bands=bands, ppm=ppm)
    if not radio:
        return dry_run(args.out, full, p, what)
    transmit(args, full, p, began)
    return f"sent {p.seconds:.1f} s on {fmt_hz(p.freq)} ({p.band})"


def add_tx_args(p, default_out: str) -> None:
    p.add_argument(
        "--freq", required=True, help="where the signal goes, e.g. 433.4M (amateur band)"
    )
    p.add_argument("--callsign", required=True, help="your callsign, sent as a Morse ID at the end")
    p.add_argument(
        "--abroad-as", metavar="PREFIX", help="picks the prefix where two fit, e.g. W7 near Reno"
    )
    p.add_argument("--out", default=default_out, help="SigMF file written without --tx")
    p.add_argument(
        "--tx", metavar="RADIO", help="transmit with hackrf or bladerf instead of writing a file"
    )
    p.add_argument(
        "--dummy-load", action="store_true", help="confirm a dummy load or filtered antenna"
    )
    p.add_argument("--gain", type=float, help="TX gain (default: the radio's lowest useful)")
    p.add_argument("--clock-ppm", type=float, metavar="PPM", help=CLOCK_PPM_HELP)
    import os

    p.add_argument(
        "--sdrbox",
        default=os.environ.get("SDRBOX_URL", "https://127.0.0.1:8080"),
        help="sdrbox whose TX guard pauses nearby receivers",
    )
    p.add_argument("--no-guard", action="store_true", help="transmit without asking sdrbox")

"""Check a direct or converted receive frequency without opening a radio."""

import json
import math

from .units import parse_hz

# Oscillator frequencies only. Check the actual converter's passband and LO.
PRESETS = {
    "ku-9750": (9_750_000_000, "difference"),
    "ku-10600": (10_600_000_000, "difference"),
    "spyverter": (120_000_000, "sum"),
    "ham-it-up": (125_000_000, "sum"),
}

# Published RF input limits only (docs/rf-frontend.md). A and B share the
# same limits but refer to separate connectors on a single tuner.
INPUTS = {
    "rtl-blog-v4": ((500_000, 1_766_000_000),),
    "airspy-hf-dual-port": ((9_000, 31_000_000), (64_000_000, 260_000_000)),
    "airspy-hf-discovery": ((500, 31_000_000), (64_000_000, 260_000_000)),
    "airspy-r2": ((24_000_000, 1_700_000_000),),
    "airspy-mini": ((24_000_000, 1_700_000_000),),
    # Ranger's proposed HF and VHF/UHF inputs meet at 31 MHz. Require a
    # single connector to cover the entire channel, including clock drift.
    "airspy-ranger": ((500, 31_000_000), (31_000_000, 2_600_000_000)),
    "rspdx-r2-a": ((1_000, 2_000_000_000),),
    "rspdx-r2-b": ((1_000, 2_000_000_000),),
    "rspdx-r2-c": ((1_000, 200_000_000),),
}


def plan(
    rf, lo, mix="difference", *, lo_ppm=0, radio_ppm=0, receiver=None, input_id=None, bandwidth=0
):
    """Bound the receiver dial interval for the whole channel and both clock errors."""
    if not (1 <= rf <= 1e12 and (lo is None or 1 <= lo <= 1e12)):
        raise ValueError("RF and LO must each be between 1 Hz and 1 THz")
    if input_id is not None and input_id not in INPUTS:
        raise ValueError("unknown receiver input")
    if lo is None:
        if not input_id or lo_ppm or mix != "difference":
            raise ValueError("choose a preset, a custom LO or a direct input without LO options")
        mix, lo = "direct", 0
    elif mix not in ("sum", "difference"):
        raise ValueError("select sum or difference mixing")
    if not (0 <= lo_ppm < 1e6 and 0 <= radio_ppm < 1e6):
        raise ValueError("clock tolerances must be non-negative and below 1000000 ppm")
    half = bandwidth / 2
    if not (0 <= half < rf and rf + half <= 1e12):
        raise ValueError("use a non-negative bandwidth within the RF limits")
    intermediate = rf + lo if mix == "sum" else abs(rf - lo)
    error = lo * lo_ppm / 1e6
    if intermediate <= error + half:
        raise ValueError("IF can reach zero within the LO tolerance, choose a different LO")

    # Actual tuning = indicated tuning * (1 + radio error). Opposite error
    # signs give the two worst cases, even for a high-side oscillator.
    low = (intermediate - half - error) / (1 + radio_ppm / 1e6)
    high = (intermediate + half + error) / (1 - radio_ppm / 1e6)
    if input_id and not any(a <= low and high <= b for a, b in INPUTS[input_id]):
        raise ValueError(f"{input_id} cannot cover the full {low:.3f} to {high:.3f} Hz interval")
    if receiver is not None:
        start, stop = receiver
        if not 1 <= start < stop <= 1e12:
            raise ValueError("receiver limits must increase from 1 Hz to at most 1 THz")
        if low < start or high > stop:
            raise ValueError(f"required tuning {low:.3f} to {high:.3f} Hz exceeds receiver limits")
    return {
        "rf_hz": rf,
        "lo_hz": lo,
        "mix": mix,
        "input": input_id,
        "bandwidth_hz": bandwidth,
        "if_hz": intermediate,
        "inverted": mix == "difference" and lo > rf,
        "tune_low_hz": low,
        "tune_high_hz": high,
        "budget_hz": math.ceil(
            (error * 1e6 + (intermediate + half) * radio_ppm) / (1e6 - radio_ppm)
        ),
    }


def add_parser(sub):
    p = sub.add_parser("converter", help=__doc__, description=__doc__)
    p.add_argument("--rf", required=True, type=parse_hz, help="received frequency, e.g. 10489.75M")
    p.add_argument(
        "--input",
        choices=INPUTS,
        help="check published RF limits (direct if no mixer). Ranger uses design targets only.",
    )
    p.add_argument("--bandwidth", type=parse_hz, default=0, help="full channel width, e.g. 3k")
    source = p.add_mutually_exclusive_group()
    source.add_argument("--preset", choices=PRESETS, help="fixed LO and mixer product")
    source.add_argument("--lo", type=parse_hz, help="custom local oscillator, e.g. 9750M")
    p.add_argument("--mix", choices=("difference", "sum"), help="with --lo (default difference)")
    p.add_argument("--lo-ppm", type=float, default=0, help="absolute LO tolerance in ppm")
    p.add_argument("--radio-ppm", type=float, default=0, help="absolute receiver tolerance in ppm")
    p.add_argument(
        "--receiver",
        nargs=2,
        type=parse_hz,
        metavar=("LOW", "HIGH"),
        help="check a continuous receiver tuning range, e.g. 24M 1766M",
    )
    p.add_argument("--json", action="store_true", help="print the plan as JSON")
    p.set_defaults(fn=run_cli)


def run_cli(args):
    if args.lo is None and args.mix:
        raise ValueError("--mix applies only to a custom --lo")
    lo, mix = PRESETS[args.preset] if args.preset else (args.lo, args.mix or "difference")
    result = plan(
        args.rf,
        lo,
        mix,
        lo_ppm=args.lo_ppm,
        radio_ppm=args.radio_ppm,
        receiver=args.receiver,
        input_id=args.input,
        bandwidth=args.bandwidth,
    )
    if args.json:
        print(json.dumps(result))
    else:
        source = "direct" if lo is None else f"LO {lo:.3f} Hz ({mix})"
        print(f"RF {args.rf:.3f} Hz, {source}")
        orientation = "inverted" if result["inverted"] else "normal"
        print(f"IF {result['if_hz']:.3f} Hz, {orientation} spectrum")
        if args.input or args.bandwidth:
            print(
                f"{args.input or 'Receiver'} interval {result['tune_low_hz']:.3f} to "
                f"{result['tune_high_hz']:.3f} Hz"
            )
        print(f"Allow +/-{result['budget_hz']} Hz for the specified clock tolerances.")

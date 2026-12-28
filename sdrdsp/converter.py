"""Plan the receive frequency of a single mixer without opening a radio."""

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


def plan(rf, lo, mix="difference", *, lo_ppm=0, radio_ppm=0, receiver=None):
    """Bound the receiver dial setting for a fixed RF carrier and two clock errors."""
    if not (1 <= rf <= 1e12 and 1 <= lo <= 1e12):
        raise ValueError("RF and LO must each be between 1 Hz and 1 THz")
    if mix not in ("sum", "difference"):
        raise ValueError("select sum or difference mixing")
    if not (0 <= lo_ppm < 1e6 and 0 <= radio_ppm < 1e6):
        raise ValueError("clock tolerances must be non-negative and below 1000000 ppm")
    intermediate = rf + lo if mix == "sum" else abs(rf - lo)
    error = lo * lo_ppm / 1e6
    if intermediate <= error:
        raise ValueError("IF can reach zero within the LO tolerance, choose a different LO")

    # Actual tuning = indicated tuning * (1 + radio error). Opposite error
    # signs give the two worst cases, even for a high-side oscillator.
    low = (intermediate - error) / (1 + radio_ppm / 1e6)
    high = (intermediate + error) / (1 - radio_ppm / 1e6)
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
        "if_hz": intermediate,
        "inverted": mix == "difference" and lo > rf,
        "tune_low_hz": low,
        "tune_high_hz": high,
        "budget_hz": math.ceil((error * 1e6 + intermediate * radio_ppm) / (1e6 - radio_ppm)),
    }


def add_parser(sub):
    p = sub.add_parser("converter", help=__doc__, description=__doc__)
    p.add_argument("--rf", required=True, type=parse_hz, help="received frequency, e.g. 10489.75M")
    source = p.add_mutually_exclusive_group(required=True)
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
    if args.preset and args.mix:
        raise ValueError("--mix applies only to a custom --lo")
    lo, mix = PRESETS[args.preset] if args.preset else (args.lo, args.mix or "difference")
    result = plan(
        args.rf, lo, mix, lo_ppm=args.lo_ppm, radio_ppm=args.radio_ppm, receiver=args.receiver
    )
    if args.json:
        print(json.dumps(result))
    else:
        print(f"RF {args.rf:.3f} Hz, LO {lo:.3f} Hz ({mix})")
        orientation = "inverted" if result["inverted"] else "normal"
        print(f"IF {result['if_hz']:.3f} Hz, {orientation} spectrum")
        print(f"Allow +/-{result['budget_hz']} Hz for the specified clock tolerances.")

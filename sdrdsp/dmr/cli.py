"""Single-channel DMR sync and activity counts from a recording or a simulation."""

import json


def add_parser(sub) -> None:
    p = sub.add_parser("dmr", help=__doc__)
    actions = p.add_subparsers(dest="dmr_cmd", required=True)
    sc = actions.add_parser("scan", help="check one 12.5 kHz base station channel")
    sc.add_argument("recording", help="SigMF .sigmf-meta")
    sc.add_argument("--freq", help="channel centre, e.g. 438.5M (default: recording centre)")
    actions.add_parser("demo", help="synthetic sync self-test, no radio")
    p.set_defaults(fn=run_cli)


def run_cli(args) -> None:
    from .demo import demo
    from .recording import scan

    try:
        result = demo() if args.dmr_cmd == "demo" else scan(args.recording, args.freq)
    except ValueError as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(2) from None
    print(json.dumps(result, allow_nan=False))
    if args.dmr_cmd == "demo" and not result["dmr"]:
        raise SystemExit(1)

"""`sdrdsp dmr`: find DMR channels and describe them (recordings, receive only).

python3 -m sdrdsp dmr bands                              # where DMR lives, what each radio sees
python3 -m sdrdsp dmr networks rec.sigmf-meta            # every DMR channel in a wideband recording
python3 -m sdrdsp dmr scan rec.sigmf-meta --freq 438.5M  # one 12.5 kHz channel in depth
python3 -m sdrdsp dmr synth /tmp/dmr --colour 7 --slot1 voice   # made-up channel
python3 -m sdrdsp dmr demo                               # sync self-test, no radio needed
python3 -m sdrdsp dmr demo --networks                    # self-test on a made-up band

Record with any radio, then look, for example:
python3 -m sdrdsp record rtlsdr 439M --rate 2.4M --seconds 4 --out /srv/sdr/dmr

What it reads: colour code, how busy each of the two time slots is, the
network and site number of Tier III trunked systems, the equipment maker
some control blocks name, and whether calls are flagged as encrypted. What
it never reads: voice, messages, radio or talkgroup numbers, talker names
or positions. There is no decryption in this package.

Every command prints one JSON document on stdout.
"""

from __future__ import annotations

import argparse
import json
import math

from ..units import parse_hz

# Where to look in Europe. National plans differ.
BANDS = (
    ("amateur 2 m", 144e6, 146e6, "repeater outputs around 145.6-145.8 MHz"),
    ("business VHF", 146e6, 174e6, "company and utility networks"),
    ("business UHF, low", 406.1e6, 430e6, "company networks, shared with TETRA above 410 MHz"),
    ("amateur 70 cm", 430e6, 440e6, "repeater outputs 438.2-439.425 MHz (IARU Region 1 plan)"),
    ("business UHF, high", 440e6, 470e6, "company networks"),
    ("DMR446", 446.0e6, 446.2e6, "licence-free handhelds without repeaters"),
)


def bands() -> dict:
    from ..tetra.cli import RADIOS

    return {
        "bands": [
            {
                "band": name,
                "low_hz": lo,
                "high_hz": hi,
                "note": note,
                "captures_needed": {r: math.ceil((hi - lo) / bw) for r, bw in RADIOS.items()},
            }
            for name, lo, hi, note in BANDS
        ],
        "radios_usable_bandwidth_hz": RADIOS,
        "hint": "one RTL-SDR recording at 438.8 MHz covers the amateur 70 cm repeater outputs",
    }


def add_parser(sub) -> None:
    from . import link, synth

    p = sub.add_parser(
        "dmr",
        help="DMR channels: colour code, slot use, Tier III network, encryption flags",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = p.add_subparsers(dest="dmr_cmd", required=True)
    actions.add_parser("bands", help="DMR bands and how many captures each radio needs")
    nw = actions.add_parser("networks", help="find and describe every DMR channel in a recording")
    nw.add_argument("recording", help="SigMF .sigmf-meta")
    nw.add_argument("--max", type=int, default=32, help="signals to examine, 1-64 (default 32)")
    sc = actions.add_parser("scan", help="one 12.5 kHz channel in depth")
    sc.add_argument("recording", help="SigMF .sigmf-meta")
    sc.add_argument("--freq", help="channel centre, e.g. 438.5M (default: recording centre)")
    sy = actions.add_parser("synth", help="write a made-up DMR channel (SigMF), for tests")
    sy.add_argument("out", help="output base path")
    sy.add_argument("--freq", default="438.5M", help="channel frequency (default 438.5M)")
    sy.add_argument("--centre", help="recording centre (default: the channel)")
    sy.add_argument("--rate", default="48k", help="sample rate (default 48k)")
    sy.add_argument("--seconds", type=float, default=3.0)
    sy.add_argument("--snr", type=float, default=25.0, help="dB in 12.5 kHz (default 25)")
    sy.add_argument("--colour", type=int, default=1, help="colour code, 0-15")
    sy.add_argument("--slot1", choices=synth.USES, default="voice")
    sy.add_argument("--slot2", choices=synth.USES, default="idle")
    sy.add_argument("--mode", choices=tuple(link.MODES), default="repeater")
    sy.add_argument("--network", metavar="SIZE:NET:SITE", help="Tier III identity, e.g. small:31:5")
    sy.add_argument("--maker", default="0", help="manufacturer feature set, e.g. 0x68")
    sy.add_argument("--seed", type=int, default=1)
    dm = actions.add_parser("demo", help="self-test on made-up signals, no radio needed")
    dm.add_argument("--networks", action="store_true", help="a whole band instead of one channel")
    p.set_defaults(fn=run_cli)


def _synth(args) -> dict:
    from .. import sigmf_io
    from . import link, synth

    system = None
    if args.network:
        try:
            size, net, site = args.network.split(":")
            system = link.SystemCode(link.SystemCode.NAMES.index(size), int(net), int(site))
        except ValueError as exc:
            raise ValueError(f"--network wants SIZE:NET:SITE such as small:31:5 ({exc})") from None
    fid = int(args.maker, 0)
    if not 0 <= fid <= 255:
        raise ValueError("--maker must be 0-255")
    freq = parse_hz(args.freq)
    centre = parse_hz(args.centre) if args.centre else freq
    rate = parse_hz(args.rate)
    ch = synth.Channel(freq, args.colour, (args.slot1, args.slot2), system, fid, args.mode)
    x = synth.scene([ch], centre, rate, args.seconds, args.snr, args.seed)
    note = f"synthetic DMR channel {freq / 1e6:.5f} MHz (sdrdsp dmr synth)"
    meta = sigmf_io.write_samples(args.out, x, rate, centre, description=note)
    return {"recording": str(meta), "samples": len(x)}


def _run(args) -> dict:
    from . import demo, networks, recording

    if args.dmr_cmd == "bands":
        return bands()
    if args.dmr_cmd == "networks":
        return networks.survey(args.recording, args.max)
    if args.dmr_cmd == "scan":
        return recording.scan(args.recording, args.freq)
    if args.dmr_cmd == "synth":
        return _synth(args)
    return demo.networks_demo() if args.networks else demo.demo()


def run_cli(args) -> None:
    try:
        result = _run(args)
    except (ValueError, OSError) as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(2) from None
    print(json.dumps(result, allow_nan=False))
    if args.dmr_cmd == "demo" and not result.get("ok", result.get("dmr")):
        raise SystemExit(1)

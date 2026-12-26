"""`sdrdsp tetrapol`: find TETRAPOL networks and describe them (receive only).

python3 -m sdrdsp tetrapol bands                           # where TETRAPOL lives
python3 -m sdrdsp tetrapol scan rec.sigmf-meta             # every carrier in a wideband recording
python3 -m sdrdsp tetrapol decode rec.sigmf-meta --freq 392.055M   # one carrier in depth
python3 -m sdrdsp tetrapol synth /tmp/tetrapol --freq 392.055M     # made-up carrier
python3 -m sdrdsp tetrapol demo                            # self-test, no radio needed

TETRAPOL is the system of the Swiss Polycom and the French INPT, on 380 to 400 MHz. Record
4 seconds or more of the upper half, where the base stations are, then scan:
python3 -m sdrdsp record airspy 392.5M --rate 2.5M --seconds 5 --out /srv/sdr/tetrapol

What it reads: the network and the cell as numbers, the cells next door it announces, how full
its control channel is, which channels it sends radios to, and whether those calls are marked
as encrypted. What it never reads: speech, messages, the numbers of radios and groups, or
anything behind encryption. There is no decryption in this package.

Every command prints one JSON document on stdout.
"""

from __future__ import annotations

import argparse

from ..tetra.cli import _out
from ..units import parse_hz


def bands() -> dict:
    from . import scan

    return {
        "bands": [
            {"band": name, "low_hz": low, "high_hz": high, "note": note}
            for name, low, high, note in scan.BANDS
        ],
        "hint": "the carriers of a cell are on the air all the time, its traffic channels often "
        "too: at rest they repeat one frame",
    }


def demo(seed: int = 1) -> dict:
    """Two networks, one of them encrypted, found and described from scratch."""
    import numpy as np

    from . import link, scan, synth

    one = {"country": 99, "network": 1, "version": 1, "location_area": 7, "base_network": 3}
    here, next_door, traffic, other = 392.055e6, 392.455e6, 391.805e6, 391.505e6
    number = synth.channel_number
    carriers = [
        synth.Carrier(
            here,
            21,
            link.SystemInfo(False, **one, switch=2, station=5, min_level_dbm=-92),
            neighbours=(link.Neighbour(number(next_door)),),
            grants=(link.Grant(number(traffic), 33, True),),
            busy=0.5,
        ),
        synth.Carrier(next_door, 22, link.SystemInfo(False, **one, switch=2, station=6)),
        synth.Carrier(traffic, 33, level_db=-3),
        synth.Carrier(
            other,
            80,
            link.SystemInfo(False, country=99, network=2, version=1, switch=1, station=1),
            grants=(link.Grant(number(other) + 8, 81, False),),
            level_db=-12,
        ),
    ]
    rate, centre = 1.6e6, 392e6
    x = synth.scene(carriers, centre, rate, seconds=3.0, snr_db=25, seed=seed)
    x = x * np.exp(2j * np.pi * 1200 * np.arange(len(x)) / rate)  # a radio 3 ppm slow
    res = scan.scan_iq(x, rate, centre)
    found = {}
    for c in res["carriers"]:
        for wanted in carriers:
            if c["tetrapol"] and abs(c["frequency_hz"] - 1200 - wanted.hz) < 50:
                found[wanted.hz] = c
    first, second = found.get(here, {}), found.get(other, {})
    checks = {
        "four_carriers": len(found) == 4 and res["tetrapol_carriers"] == 4,
        "two_networks": sorted(n["network"] for n in res["networks"]) == [1, 2],
        "cell_read": (first.get("cell") or {}).get("station") == 5,
        "neighbour_read": [n["channel"] for n in first.get("neighbours", [])]
        == [number(next_door)],
        "traffic_seen": found.get(traffic, {}).get("kind") == "traffic",
        "encrypted_seen": first.get("encryption", "").startswith("encrypted"),
        "clear_seen": second.get("encryption", "").startswith("clear"),
    }
    return {"ok": all(checks.values()), "checks": checks, "scan": res}


def add_parser(sub) -> None:
    p = sub.add_parser(
        "tetrapol",
        help="TETRAPOL networks (Polycom, INPT): carriers, cells, load, encryption flags",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    s = p.add_subparsers(dest="tetrapol_cmd", required=True)
    s.add_parser("bands", help="where TETRAPOL lives")
    sc = s.add_parser("scan", help="find and describe every TETRAPOL carrier in a recording")
    sc.add_argument("recording", help="SigMF .sigmf-meta")
    sc.add_argument("--max", type=int, default=24, help="carriers to look at (default 24)")
    de = s.add_parser("decode", help="one carrier in depth")
    de.add_argument("recording", help="SigMF .sigmf-meta")
    de.add_argument("--freq", help="carrier frequency (default: strongest near the centre)")
    sy = s.add_parser("synth", help="write a made-up TETRAPOL carrier (SigMF), for tests")
    sy.add_argument("out", help="output base path")
    sy.add_argument("--freq", default="392.055M", help="carrier (default 392.055M)")
    sy.add_argument("--centre", help="recording centre (default: the carrier)")
    sy.add_argument("--rate", default="250k", help="sample rate (default 250k)")
    sy.add_argument("--seconds", type=float, default=5.0)
    sy.add_argument("--snr", type=float, default=25.0, help="dB in 8 kHz (default 25)")
    sy.add_argument("--traffic", action="store_true", help="a traffic channel, not a control one")
    sy.add_argument("--code", type=int, default=21, help="scrambling code, 0 to 127")
    sy.add_argument("--seed", type=int, default=1)
    sy.add_argument(
        "--bits", help="also write the bit stream, one octet per bit (tetrapol_dump input)"
    )
    dm = s.add_parser("demo", help="self-test on a made-up scene, no radio needed")
    dm.add_argument("--seed", type=int, default=1)
    p.set_defaults(fn=run_cli)


def run_cli(args) -> int:
    try:
        doc = _run(args)
    except (ValueError, OSError) as exc:
        _out({"error": str(exc)})
        raise SystemExit(2) from None
    _out(doc)
    if not doc.get("ok", True):
        raise SystemExit(1)
    return 0


def _run(args) -> dict:
    from . import receiver, scan

    cmd = args.tetrapol_cmd
    if cmd == "bands":
        return bands()
    if cmd == "scan":
        if not 1 <= args.max <= 200:
            raise ValueError("--max must be 1 to 200")
        return scan.scan_recording(args.recording, args.max)
    if cmd == "decode":
        offset = None
        if args.freq:
            from .. import sigmf_io

            centre = float(sigmf_io.read_meta(args.recording)["frequency"] or 0)
            offset = parse_hz(args.freq) - centre
        return receiver.decode_recording(args.recording, offset)
    if cmd == "synth":
        return _synth(args)
    if cmd == "demo":
        return demo(args.seed)
    raise ValueError(f"unknown command {cmd}")


def _synth(args) -> dict:
    from .. import sigmf_io
    from . import link, synth

    if not 0 < args.seconds <= synth.MAX_SECONDS:
        raise ValueError(f"--seconds must be 0-{synth.MAX_SECONDS:g}")
    if not 0 <= args.code <= 127:
        raise ValueError("--code must be 0 to 127")
    hz = parse_hz(args.freq)
    centre = parse_hz(args.centre) if args.centre else hz
    rate = parse_hz(args.rate)
    here = synth.channel_number(hz)
    info = link.SystemInfo(
        False, country=99, network=1, version=1, location_area=7, base_network=3,
        switch=2, station=5, up_scrambling=args.code,
    )  # fmt: skip
    carrier = synth.Carrier(hz, args.code)
    if not args.traffic:
        near = (link.Neighbour(here + 40), link.Neighbour(here + 80, same_base_network=False))
        grants = (link.Grant(here + 20, 33, True), link.Grant(here + 22, 34, False))
        carrier = synth.Carrier(hz, args.code, info, near, grants)
    x = synth.scene([carrier], centre, rate, args.seconds, args.snr, args.seed)
    meta = sigmf_io.write_samples(
        args.out,
        x,
        rate,
        centre,
        description=f"synthetic TETRAPOL downlink {hz / 1e6:.5f} MHz (sdrdsp tetrapol synth)",
    )
    if args.bits:
        bits = synth.frame_bits(carrier, args.seconds, args.seed)
        synth.steps(bits).tofile(args.bits)
    return {"recording": str(meta), "samples": len(x), "bits": args.bits}

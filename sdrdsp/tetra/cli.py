"""`sdrdsp tetra`: find TETRA networks and describe them (receive only).

python3 -m sdrdsp tetra bands                              # where TETRA lives, what each radio sees
python3 -m sdrdsp tetra scan rec.sigmf-meta                # every carrier in a wideband recording
python3 -m sdrdsp tetra decode rec.sigmf-meta --freq 420.1125M   # one carrier in depth
python3 -m sdrdsp tetra synth /tmp/tetra --freq 420.1125M --encrypted 0.3   # made-up carrier
python3 -m sdrdsp tetra demo                               # self-test, no radio needed

Record with any radio, then scan, for example:
python3 -m sdrdsp record airspy 420M --rate 10M --seconds 4 --out /srv/sdr/tetra
python3 -m sdrdsp record rtlsdr 420.5M --rate 2.4M --seconds 4 --out /srv/sdr/tetra

What it reads: the network (country and network code, colour code), the
cell (main carrier, uplink, location area, services offered, security
class), the neighbour cells it announces to everybody, how busy the carrier is (control or
traffic slots) and how much of the signalling is encrypted. What it never
reads: voice, short data messages, who is talking (addresses are skipped),
or anything behind encryption. There is no decryption in this package.

Every command prints one JSON document on stdout.
"""

from __future__ import annotations

import argparse
import json
import math

from ..units import parse_hz


def _clean(v):
    if isinstance(v, float):
        return None if not math.isfinite(v) else round(v, 4)
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, list | tuple | set):
        return [_clean(x) for x in v]
    return v


def _out(doc: dict) -> None:
    print(json.dumps(_clean(doc)))


# Instantaneous bandwidth each radio family offers (usable, Hz).
RADIOS = {
    "airspy": 9e6,
    "airspyhf": 0.6e6,
    "hackrf": 18e6,
    "bladerf": 30e6,
    "rtlsdr": 2.2e6,
    "sdrplay": 8e6,
}


def bands() -> dict:
    from . import scan

    out = []
    for name, lo, hi, note in scan.BANDS:
        span = hi - lo
        out.append(
            {
                "band": name,
                "low_hz": lo,
                "high_hz": hi,
                "note": note,
                "captures_needed": {r: max(1, math.ceil(span / bw)) for r, bw in RADIOS.items()},
            }
        )
    return {
        "bands": out,
        "radios_usable_bandwidth_hz": RADIOS,
        "hint": "give each radio its own slice: e.g. HackRF on 410-428 MHz, an RTL-SDR on one "
        "known carrier; then scan each recording",
    }


def demo(seed: int = 1) -> dict:
    """Two networks, three carriers, one encrypted: found and described from scratch."""
    import numpy as np

    from . import mac, mle, scan, synth

    # Cell 8 is on the air here; cell 9 is only announced.
    near = [mle.Neighbour(8, 820, load=1, la=8), mle.Neighbour(9, 860, load=2, la=9)]
    one = {"mcc": 901, "mnc": 1, "colour": 3}
    secure = mac.Security(authentication=True, class3=True)
    cells = [
        (synth.Cell(**one, dl_hz=420.1125e6, la=7, traffic_share=0.3, neighbours=near), 0.0),
        (synth.Cell(**one, dl_hz=420.5125e6, la=8, encrypted_share=1.0, security=secure), -6.0),
        (synth.Cell(mcc=901, mnc=2, colour=9, dl_hz=419.40625e6, la=300), -12.0),
    ]
    x = synth.scene(cells, 420e6, rate=2.048e6, seconds=2.5, snr_db=30, seed=seed)
    x = x * np.exp(2j * np.pi * 1500 * np.arange(len(x)) / 2.048e6)  # a radio 3.6 ppm fast
    res = scan.scan_iq(x, 2.048e6, 420e6)
    found = {
        round(c["cell"]["main_carrier_hz"]): c
        for c in res["carriers"]
        if c.get("tetra") and c.get("cell")
    }
    checks = {
        "three_carriers": len(found) == 3,
        "two_networks": len(res["networks"]) == 2,
        "encrypted_seen": found.get(420512500, {}).get("encryption") == "signalling encrypted",
        "clear_seen": found.get(419406250, {}).get("encryption", "").startswith("clear"),
        "traffic_seen": (found.get(420112500, {}).get("traffic_share") or 0) > 0.1,
        "neighbours_read": [
            n["main_carrier_hz"] for n in found.get(420112500, {}).get("neighbours", [])
        ]
        == [420_512_500, 421_512_500],
        "security_class_read": (found.get(420512500, {}).get("cell", {}).get("security") or {}).get(
            "classes"
        )
        == [3],
    }
    return {"ok": all(checks.values()), "checks": checks, "scan": res}


def add_parser(sub) -> None:
    p = sub.add_parser(
        "tetra",
        help="TETRA networks: carriers, network and cell identity, load, encryption flags",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    s = p.add_subparsers(dest="tetra_cmd", required=True)
    s.add_parser("bands", help="TETRA bands and how many captures each radio needs")
    sc = s.add_parser("scan", help="find and describe every TETRA carrier in a recording")
    sc.add_argument("recording", help="SigMF .sigmf-meta")
    sc.add_argument("--max", type=int, default=16, help="carriers to decode (default 16)")
    v = s.add_parser("verify", help="compare a saved scan with an independent GPSDO measurement")
    v.add_argument("report", help="JSON output of tetra scan")
    v.add_argument("--source", choices=("recording", "synthetic"), required=True)
    v.add_argument("--radio", choices=(*RADIOS, "other"), required=True)
    v.add_argument("--gain-db", type=float, required=True, help="receiver gain during recording")
    v.add_argument(
        "--gpsdo-ppm", type=float, help="independently measured signed radio error in ppm"
    )
    de = s.add_parser("decode", help="one carrier in depth")
    de.add_argument("recording", help="SigMF .sigmf-meta")
    de.add_argument("--freq", help="carrier frequency (default: strongest near the centre)")
    sy = s.add_parser("synth", help="write a made-up TETRA carrier (SigMF), for tests")
    sy.add_argument("out", help="output base path")
    sy.add_argument("--freq", default="392.5125M", help="downlink carrier (default 392.5125M)")
    sy.add_argument("--centre", help="recording centre (default: the carrier)")
    sy.add_argument("--rate", default="250k", help="sample rate (default 250k)")
    sy.add_argument("--seconds", type=float, default=3.0)
    sy.add_argument("--snr", type=float, default=25.0, help="dB in 18 kHz (default 25)")
    sy.add_argument("--mcc", type=int, default=901)
    sy.add_argument("--mnc", type=int, default=9999)
    sy.add_argument("--colour", type=int, default=1)
    sy.add_argument("--la", type=int, default=1001)
    sy.add_argument("--encrypted", type=float, default=0.0, help="share of encrypted PDUs")
    sy.add_argument("--traffic", type=float, default=0.0, help="share of traffic slots")
    sy.add_argument("--seed", type=int, default=1)
    sy.add_argument(
        "--bits", help="also write the bit stream, one byte per bit (osmo-tetra tetra-rx input)"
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
    from . import receiver, scan, synth

    cmd = args.tetra_cmd
    if cmd == "bands":
        return bands()
    if cmd == "scan":
        if not 1 <= args.max <= 64:
            raise ValueError("--max must be 1 to 64")
        return scan.scan_recording(args.recording, args.max)
    if cmd == "verify":
        from .field import verify

        return verify(args.report, args.source, args.radio, args.gain_db, args.gpsdo_ppm)
    if cmd == "decode":
        if args.freq:
            from .. import sigmf_io

            centre = float(sigmf_io.read_meta(args.recording)["frequency"] or 0)
            return receiver.decode_recording(args.recording, parse_hz(args.freq) - centre)
        return receiver.decode_recording(args.recording)
    if cmd == "synth":
        from .. import sigmf_io

        if not 0 < args.seconds <= synth.MAX_SECONDS:
            raise ValueError(f"--seconds must be 0-{synth.MAX_SECONDS:g}")
        dl = parse_hz(args.freq)
        centre = parse_hz(args.centre) if args.centre else dl
        rate = parse_hz(args.rate)
        cell = synth.Cell(
            mcc=args.mcc,
            mnc=args.mnc,
            colour=args.colour,
            dl_hz=dl,
            la=args.la,
            encrypted_share=min(max(args.encrypted, 0.0), 1.0),
            traffic_share=min(max(args.traffic, 0.0), 1.0),
        )
        bits = synth.slot_bits(cell, args.seconds, seed=args.seed)
        x = synth.iq(bits, rate, dl - centre, args.snr, seed=args.seed)
        meta = sigmf_io.write_samples(
            args.out,
            x,
            rate,
            centre,
            description=f"synthetic TETRA downlink {dl / 1e6:.5f} MHz (sdrdsp tetra synth)",
        )
        if args.bits:
            bits.tofile(args.bits)
        return {"recording": str(meta), "samples": len(x), "bits": args.bits}
    if cmd == "demo":
        return demo(args.seed)
    raise ValueError(f"unknown command {cmd}")

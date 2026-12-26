"""`sdrdsp calls`: record clear DMR and TETRA calls and texts, turn calls into sound.

    python3 -m sdrdsp calls allowed                          # what may be opened here, and why
    python3 -m sdrdsp calls live rtlsdr --freq 438.5125M     # record with a radio
    python3 -m sdrdsp calls live airspy --freq tetra:420.1125M --freq tetra:420.6M
    python3 -m sdrdsp calls read rec.sigmf-meta --freq 438.5125M   # from a recording
    python3 -m sdrdsp calls list                             # the calls that are kept
    python3 -m sdrdsp calls sound 2026-12-26/190233-438.51250-1    # make a WAV file
    python3 -m sdrdsp calls test start --hours 2 --who HB9XYZ --reason "own repeater"
    python3 -m sdrdsp calls switch on --who HB9XYZ --reason "our own network"    # as root
    python3 -m sdrdsp calls demo                             # self-test, no radio needed

A call or text that is encrypted is never kept. On the amateur bands nothing else is needed.
Elsewhere the box must have been opened, by its administrator for good or in test
mode for some hours (docs/clear-traffic.md). Sound needs a voice decoder, which
scripts/13-voice-codecs.sh builds on the box.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from ..units import parse_hz

MAX_RECORDING_S = 600.0


def add_parser(sub) -> None:
    p = sub.add_parser(
        "calls",
        help="record clear DMR and TETRA calls and texts, turn calls into sound",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    actions = p.add_subparsers(dest="calls_cmd", required=True)
    actions.add_parser("allowed", help="what may be opened here, and why, as JSON")
    lv = actions.add_parser("live", help="record with a radio until stopped")
    lv.add_argument("radio", help="rtlsdr, airspy, hackrf, bladerf (:serial=...)")
    lv.add_argument("--rate", help="sample rate (default: the radio's slowest from 1 MS/s)")
    lv.add_argument("--gain", type=float, help="radio gain (dB)")
    lv.add_argument("--setting", action="append", help="Soapy setting key=value (biastee=true)")
    lv.add_argument("--upconverter", help="upconverter LO, e.g. 120M for a SpyVerter")
    lv.add_argument("--ppm", type=float, default=0.0, help="radio clock correction")
    lv.add_argument("--seconds", type=float, help="stop after this long")
    lv.add_argument("--check", action="store_true", help="only say whether it would work")
    lv.add_argument("--sdrbox", help="sdrbox URL for leases and the TX guard")
    lv.add_argument(
        "--leased", action="store_true", help="sdrbox started this and holds the radio's lease"
    )
    rd = actions.add_parser("read", help="find the calls and texts in a recording")
    rd.add_argument("recording", help="SigMF .sigmf-meta")
    for q in (lv, rd):
        q.add_argument(
            "--freq",
            action="append",
            required=True,
            help="a DMR channel, or tetra:420.1125M for a TETRA carrier; up to 16, TETRA counts double",
        )
        q.add_argument("--no-sound", action="store_true", help="keep the speech code, make no WAV")
    ls = actions.add_parser("list", help="the calls and texts that are kept, the newest first")
    ls.add_argument("--limit", type=int, default=200)
    ls.add_argument("--allowed", action="store_true", help="and what `calls allowed` says")
    sd = actions.add_parser("sound", help="make the WAV file of a call")
    sd.add_argument("id", help="a call as `calls list` names it")
    sd.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # the helper process
    rm = actions.add_parser("delete", help="delete calls and texts")
    rm.add_argument("id", nargs="+")
    ts = actions.add_parser("test", help="test mode: open other channels for some hours")
    ts.add_argument("to", choices=["start", "stop"])
    ts.add_argument("--hours", type=float, default=2.0, help="at most 24")
    sw = actions.add_parser("switch", help="the permanent switch, for the administrator (root)")
    sw.add_argument("to", choices=["on", "off"])
    sw.add_argument("--keep-days", type=int, default=30, help="how long calls are kept, 1 to 365")
    sw.add_argument("--yes", action="store_true", help="you have read what the law says")
    for q in (ts, sw):
        q.add_argument("--who", default="", help="name or call sign of who answers for it")
        q.add_argument("--reason", default="", help="why listening is allowed")
        q.add_argument(
            "--freq", action="append", help="only this channel, repeat it (default: all)"
        )
    for q in (lv, rd, ls, sd, rm):
        q.add_argument("--folder", help="where calls are kept (default: calls/ in the data folder)")
    actions.add_parser("demo", help="self-test on a made-up channel, no radio needed")
    p.set_defaults(fn=run_cli)


def _prepare(args) -> tuple:
    """Radio, its settings, the channels and where to tune: whatever stands in the way is
    said before a radio is touched."""
    from ..devices import parse_spec
    from ..inventions import live as radios
    from . import live, permit

    channels = live.channels_of(live.Wanted.parse(f) for f in args.freq)
    for wanted in channels:
        permit.grant(wanted.hz)
    spec = parse_spec(args.radio)
    if spec.kind == "file":
        raise ValueError("use `sdrdsp calls read` for a recording")
    hw = radios._hw(args)
    hw["rate"] = parse_hz(args.rate) if args.rate else radios.pick_rate(spec.kind, 1e6)
    centre = live.middle([c.hz for c in channels], hw["rate"])
    if why := radios.radio_check(
        channels[0].system, spec.kind, hw["upconverter"], hw["settings"], centre
    ):
        raise ValueError(why)
    live.Channelizer(hw["rate"], channels, centre)
    return spec, hw, channels, centre


def _live(args, folder: Path) -> int:
    from ..inventions import live as radios
    from ..netwatch import SoapyRadio
    from . import live

    spec, hw, channels, centre = _prepare(args)
    url = args.sdrbox or os.environ.get("SDRBOX_URL") or radios.DEFAULT_SDRBOX
    if not radios._lease_ok(spec, args, url):
        return 3
    radio = SoapyRadio(spec, centre, hw)
    job = live.Recorder(folder, radio.rate, centre, channels, live.print_line, not args.no_sound)
    print(f"{radio.description}: {len(channels)} channels", file=sys.stderr)
    pieces = live.Pieces(radio, job.cutter.hop, args.seconds)
    with radios.cleans_up():
        job.run(iter(pieces), lambda: pieces.left_out)
    return 0


def _read(args, folder: Path) -> dict:
    from .. import sigmf_io
    from . import live

    meta = sigmf_io.read_meta(args.recording)
    rate, centre = float(meta["sample_rate"]), float(meta["frequency"] or 0)
    x = sigmf_io.read_samples(args.recording, 0, int(MAX_RECORDING_S * rate))
    lines: list[dict] = []
    channels = [live.Wanted.parse(f) for f in args.freq]
    job = live.Recorder(folder, rate, centre, channels, lines.append, not args.no_sound)
    job.run(live.pieces_of(x, job.cutter.hop, time.time() - len(x) / rate))
    return {"calls": [c for c in lines if c["event"] == "call"], **lines[-1]}


LAW = """That a call is not encrypted does not make it lawful to listen to. In many countries,
Switzerland among them, listening to company, police or rescue radio is an offence without
the consent of its operator or an order by an authority. The box writes your name and your
reason into every recording. What your country says: docs/regions.md, sdrbox regions."""


def _open(args) -> dict:
    """Test mode and the permanent switch."""
    from . import permit

    if args.calls_cmd == "test":
        if args.to == "start":
            permit.start_test(args.who, args.reason, args.hours, args.freq or ())
        else:
            permit.stop_test()
    elif args.to == "off":
        permit.switch_off()
    else:
        print(LAW, file=sys.stderr)
        if not args.yes:
            if not sys.stdin.isatty():
                raise ValueError("read the note above, then run this again with --yes")
            print("Type yes to go on: ", end="", file=sys.stderr, flush=True)
            if sys.stdin.readline().strip() != "yes":
                raise ValueError("nothing was changed")
        permit.switch_on(args.who, args.reason, args.freq or (), args.keep_days)
    return permit.state()


def _run(args) -> dict:
    from . import permit, sound, store

    allowed = {**permit.state(), "voice_decoders": sound.decoders()}
    if args.calls_cmd == "allowed":
        return allowed
    if args.calls_cmd == "live":  # with --check
        _, hw, channels, centre = _prepare(args)
        named = [f"{c.system}:{c.hz:.0f}" for c in channels]
        return {"channels": named, "centre_hz": centre, "rate": hw["rate"]}
    if args.calls_cmd == "demo":
        from .demo import demo

        return demo()
    if args.calls_cmd in ("test", "switch"):
        return _open(args)
    folder = Path(args.folder) if args.folder else store.default_folder()
    if args.calls_cmd == "read":
        return _read(args, folder)
    if args.calls_cmd == "list":
        more = {"allowed": allowed} if args.allowed else {}
        kept = store.listing(folder, min(args.limit, 1000))
        return {**store.totals(folder), **more, "calls": kept}
    if args.calls_cmd == "sound":
        if not args.here:
            return sound.make(folder, args.id)
        call = store.find(folder, args.id)
        return sound.write_wav(call.with_suffix(".wav"), call)
    for path in [store.find(folder, name) for name in args.id]:
        store.delete(path)
    return {"deleted": args.id}


def answer(argv: list[str]) -> dict:
    """What a command says, for the dashboard (sdrdsp.panel)."""
    parser = argparse.ArgumentParser()
    add_parser(parser.add_subparsers(dest="cmd"))
    return _run(parser.parse_args(["calls", *argv]))


def run_cli(args) -> None:
    from . import store

    try:
        if args.calls_cmd == "live" and not args.check:
            folder = Path(args.folder) if args.folder else store.default_folder()
            if code := _live(args, folder):
                raise SystemExit(code)
            return
        result = _run(args)
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(json.dumps({"error": str(exc)}))
        raise SystemExit(2) from None
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if args.calls_cmd == "demo" and not result["ok"]:
        raise SystemExit(1)

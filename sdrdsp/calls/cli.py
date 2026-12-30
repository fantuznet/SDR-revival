"""`sdrdsp calls`: record clear DMR and TETRA calls and texts, turn calls into sound.

    python3 -m sdrdsp calls allowed                          # what may be opened here, and why
    python3 -m sdrdsp calls live rtlsdr --freq 438.5125M     # record with a radio
    python3 -m sdrdsp calls live airspy --freq tetra:420.1125M --freq tetra:420.6M
    python3 -m sdrdsp calls read rec.sigmf-meta --freq 438.5125M   # from a recording
    python3 -m sdrdsp calls list                             # the calls that are kept
    python3 -m sdrdsp calls sound 2026-12-26/190233-438.51250-1    # make a WAV file
    python3 -m sdrdsp calls test start --hours 2 --who HB9XYZ --reason "own repeater"
    python3 -m sdrdsp calls switch on      # as root; asks for a name, a reason and channels
    sdrdsp calls codecs dmr                # on Windows: build the voice decoder for DMR
    python3 -m sdrdsp calls demo                             # self-test, no radio needed

A call or text that is encrypted is never kept. On the amateur bands nothing else is needed.
Elsewhere the box must have been opened, by its administrator for good or in test
mode for some hours (docs/clear-traffic.md). Sound needs a voice decoder, which
scripts/13-voice-codecs.sh builds on the box, and `sdrdsp calls codecs` on Windows.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import datetime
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
    lv.add_argument(
        "radio", help="rtlsdr, airspy, airspyhf, hackrf, bladerf, sdrplay (:serial=...)"
    )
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
    rd.add_argument("--start", type=float, default=0, help="skip this many seconds of IQ")
    rd.add_argument("--seconds", type=float, default=MAX_RECORDING_S, help="read up to 600 seconds")
    for q in (lv, rd):
        q.add_argument(
            "--freq",
            action="append",
            required=True,
            help="a DMR channel, or tetra:420.1125M for a TETRA carrier; up to 16, TETRA counts double",
        )
        q.add_argument("--no-sound", action="store_true", help="keep the speech code, make no WAV")
    ls = actions.add_parser(
        "list", help="delete calls past their time, list the others, newest first"
    )
    ls.add_argument("--limit", type=int, default=200)
    ls.add_argument("--allowed", action="store_true", help="and what `calls allowed` says")
    sd = actions.add_parser("sound", help="make the WAV file of a call")
    sd.add_argument("id", help="a call as `calls list` names it")
    sd.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # the helper process
    cd = actions.add_parser(
        "codecs",
        help="on Windows: build the voice decoders; anywhere: check what they sound like",
        description="Build the voice decoder for DMR or TETRA on this computer, if you may use "
        "it. Its source and a compiler are downloaded for that. On Linux "
        "scripts/13-voice-codecs.sh does it.",
    )
    cd.add_argument("what", choices=["dmr", "tetra", "remove", "check"])
    cd.add_argument("--yes", action="store_true", help="you have read the note and may use it")
    cd.add_argument("--dry-run", action="store_true", help="say what would be done")
    cd.add_argument("--zip", type=Path, metavar="FILE", help="tetra: ETSI's file, already there")
    cd.add_argument("--here", action="store_true", help=argparse.SUPPRESS)  # the helper process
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


def _centre(spec, hw, channels, rate: float) -> float:
    """Use the same checks for a dry run and the rate offered by the leased device."""
    from .. import netwatch
    from ..devices import check_tuning
    from ..inventions import live as radios
    from . import live

    if rate > netwatch.MAX_RATE:
        raise ValueError(f"live recording supports at most {netwatch.MAX_RATE / 1e6:g} MS/s")
    live.Channelizer.check(rate, (), 0)
    centre = live.middle([c.hz for c in channels], rate)
    check_tuning(spec, centre + hw["upconverter"], rate, hw["settings"])
    if why := radios.radio_check(
        channels[0].system, spec.kind, hw["upconverter"], hw["settings"], centre
    ):
        raise ValueError(why)
    live.Channelizer.check(rate, channels, centre)
    return centre


def _prepare(args) -> tuple:
    """Radio, its settings, the channels and where to tune: whatever stands in the way is
    said before a radio is touched."""
    from ..devices import DEVICES, parse_spec
    from ..inventions import live as radios
    from . import live, permit

    channels = live.channels_of(live.Wanted.parse(f) for f in args.freq)
    for wanted in channels:
        permit.grant(wanted.hz)
    spec = parse_spec(args.radio)
    if spec.kind == "file":
        raise ValueError("use `sdrdsp calls read` for a recording")
    hw = radios._hw(args)
    if not all(math.isfinite(x) for x in (args.gain, args.ppm) if x is not None):
        raise ValueError("gain and ppm must be finite numbers")
    low, high = DEVICES[spec.kind].gain_range
    if args.gain is not None and not low <= args.gain <= high:
        raise ValueError(f"{spec.kind} gain must be between {low:g} and {high:g}")
    rate = parse_hz(args.rate) if args.rate is not None else radios.pick_rate(spec.kind, 1e6)
    live.sample_limit(args.seconds, rate)
    centre = _centre(spec, hw, channels, rate)
    if spec.kind != "airspy" or args.rate is not None:
        hw["rate"] = rate
    return spec, hw, channels, centre, rate


def _live(args, folder: Path) -> int:
    from ..inventions import live as radios
    from ..netwatch import SoapyRadio
    from . import live, sound

    spec, hw, channels, centre, _ = _prepare(args)
    url = args.sdrbox or os.environ.get("SDRBOX_URL") or radios.DEFAULT_SDRBOX
    if not radios._lease_ok(spec, args, url):
        return 3

    def tune_at(rate):
        return _centre(spec, hw, channels, rate)

    radio = SoapyRadio(spec, centre if "rate" in hw else tune_at, hw)
    try:
        pieces = live.Pieces(radio, round(radio.rate * live.HOP_S), args.seconds)
        with pieces.handle_stop():
            print(f"{radio.description}: {len(channels)} channels", file=sys.stderr)
            if not args.no_sound and (silent := sound.missing({c.system for c in channels})):
                print(silent, file=sys.stderr)
            job = live.Recorder(
                folder, radio.rate, radio.centre_hz, channels, live.print_line, not args.no_sound
            )
            job.run(pieces)
    finally:
        radio.close()
    return 0


def _capture_start(capture: dict) -> float | None:
    """An optional UTC reference. Never use a recording's date to grant or extend retention."""
    if stamp := capture.get("core:datetime"):
        try:
            when = datetime.fromisoformat(stamp)
            if when.tzinfo is not None:
                return when.timestamp()
        except (ValueError, OverflowError, TypeError, OSError):
            pass
    return None


def _read(args, folder: Path) -> dict:
    from .. import iqscan, sigmf_io
    from . import live, permit

    if not 0 <= args.start < math.inf or not 0 < args.seconds <= MAX_RECORDING_S:
        raise ValueError("use a finite nonnegative --start and 0 < --seconds <= 600")
    channels = live.channels_of(live.Wanted.parse(f) for f in args.freq)
    for channel in channels:
        permit.grant(channel.hz)
    with iqscan.open_pair(args.recording) as (mf, iq, size):
        dtype, rate, centre, capture = iqscan.read_capture(mf)
        total = iqscan.sample_count(size, dtype)
        live.Channelizer.check(rate, channels, centre)
        # Rounding the offset to the nearest sample makes next_start_s round-trip.
        first = round(args.start * rate) if args.start < total / rate else total
        if first >= total:
            raise ValueError("the requested start is at or beyond the end of the recording")
        count = min(total - first, live.sample_limit(args.seconds, rate))
        # Time of replay controls storage expiry. Retain the source clock separately.
        began = time.time() - count / rate
        original = _capture_start(capture)
        offset = None if original is None else original + first / rate - began
        lines: list[dict] = []
        job = live.Recorder(
            folder, rate, centre, channels, lines.append, not args.no_sound, capture_offset=offset
        )
        done = 0

        def blocks():
            nonlocal done
            iq.seek(first * sigmf_io.DATATYPES[dtype][0])
            while done < count:
                n = min(count - done, job.cutter.hop)
                x = iqscan.read_samples(iq, n, dtype)
                if dtype != "cf32_le":
                    x /= {"ci16_le": 32768, "ci8": 128, "cu8": 127.5}[dtype]
                done += n
                yield x, began + done / rate, False

        job.run(blocks())
    end = first + done
    return {
        "calls": [c for c in lines if c["event"] == "call"],
        **lines[-1],
        "start_s": first / rate,
        "end_s": end / rate,
        "total_s": total / rate,
        "cutoff": end < total,
        "next_start_s": end / rate if end < total else None,
        "capture_start": original,
        "processed_samples": done,
    }


def _open(args, person: bool) -> dict:
    """Test mode and the permanent switch."""
    from . import permit, terminal

    (terminal.turn_on if args.to in ("on", "start") else terminal.turn_off)(args, person)
    return permit.state()


def _run(args, person: bool = False) -> dict:
    """person: somebody typed it. The dashboard asks through `answer`."""
    from . import permit, sound, store

    allowed = {**permit.state(), "voice_decoders": sound.decoders()}
    if args.calls_cmd == "allowed":
        return allowed
    if args.calls_cmd == "live":  # with --check
        _, hw, channels, centre, rate = _prepare(args)
        named = [f"{c.system}:{c.hz:.0f}" for c in channels]
        return {
            "channels": named,
            "centre_hz": centre,
            "rate": rate,
            "rate_provisional": "rate" not in hw,
            "seconds": args.seconds,
            "gain": args.gain,
            "no_sound": args.no_sound,
        }
    if args.calls_cmd == "demo":
        from .demo import demo

        return demo()
    if args.calls_cmd in ("test", "switch"):
        return _open(args, person)
    if args.calls_cmd == "codecs":
        from . import codecs

        return codecs.run(args)
    folder = Path(args.folder) if args.folder else store.default_folder()
    if args.calls_cmd == "read":
        return _read(args, folder)
    if args.calls_cmd == "list":
        more = {"allowed": allowed} if args.allowed else {}
        store.expire(folder)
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

    # Somebody at a terminal has been told in words what a switch does now.
    in_words = args.calls_cmd in ("test", "switch") and sys.stdout.isatty()
    try:
        if args.calls_cmd == "live" and not args.check:
            folder = Path(args.folder) if args.folder else store.default_folder()
            if code := _live(args, folder):
                raise SystemExit(code)
            return
        result = _run(args, person=True)
    except (ValueError, OSError, RuntimeError, ImportError) as exc:
        print(f"Not done: {exc}" if in_words else json.dumps({"error": str(exc)}))
        raise SystemExit(2) from None
    if not in_words:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    if args.calls_cmd == "demo" and not result["ok"]:
        raise SystemExit(1)

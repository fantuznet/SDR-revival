"""`sdrdsp gadget ...`: the command line of the gadgets (docs/gadgets.md)."""

from __future__ import annotations

import json
import sys
import wave
from pathlib import Path

from ..units import parse_hz
from .common import GadgetError, file_blocks, radio_blocks, settings_pairs

# Same as selcall.STANDARDS (tests/test_selcall.py compares them), without importing numpy.
SELCALL_STANDARDS = ("ZVEI1", "ZVEI2", "ZVEI3", "PZVEI", "DZVEI", "CCIR", "EEA", "EIA")


def _err(msg: str) -> None:
    print(msg, file=sys.stderr)


# -- convert / pulses -------------------------------------------------------------------


def cmd_convert(args) -> None:
    from .captures import convert

    print(
        convert(
            args.src,
            args.dst,
            rate=parse_hz(args.rate),
            mode=args.mode,
            offset=parse_hz(args.offset) if args.offset else None,
            preset=args.preset,
            datatype=args.format,
        )
    )


def cmd_pulses(args) -> None:
    from . import pulses
    from .captures import iq_to_pulses, kind_of, load, parse_sub

    if kind_of(args.file) == "sub":
        sub = parse_sub(Path(args.file).read_text())
        if "durations" not in sub:
            raise GadgetError(f"{args.file}: key file for protocol {sub['protocol']!r}, no timings")
        durs = sub["durations"]
    else:
        got = load(args.file)
        durs = iq_to_pulses(
            got["iq"], got["rate"], args.mode, offset=parse_hz(args.offset) if args.offset else None
        )
    res = pulses.analyse(durs, args.gap)
    if args.json:
        print(json.dumps(res, indent=2))
        return
    print(f"{res['pulses']} pulses, {res['length_ms']} ms, {res['frames']} frames")
    for g in res["distinct"]:
        fam = "; ".join(g["families"]) or "no known family"
        print(
            f"\n  {g['encoding']:10} TE {g['te_us']:g} µs (~{g['symbol_rate']} symbols/s), "
            f"{g['bits']} bits x{g['repeats']}: {g['hex'] or '-'}"
        )
        print(f"  marks {g['mark_classes_us']} µs, spaces {g['space_classes_us']} µs")
        print(f"  looks like: {fam}")
    if args.diagram:
        print()
        for ln in pulses.diagram(durs[: args.diagram]):
            print("  " + ln)


# -- hunt --------------------------------------------------------------------------------


def _source(args, default_freq: float, default_rate: float, block: int):
    if getattr(args, "simulate", False):
        return None
    if args.source.startswith("file:"):
        from .. import sigmf_io

        base = args.source[5:]
        meta = sigmf_io.read_meta(base)
        return meta["frequency"], meta["sample_rate"], file_blocks(base, block)
    freq = parse_hz(args.freq) if args.freq else default_freq
    rate = parse_hz(args.rate) if args.rate else default_rate
    return (
        freq,
        rate,
        radio_blocks(
            args.source, freq, rate, args.gain, block, settings_pairs(args.setting), args.seconds
        ),
    )


def cmd_hunt(args) -> None:
    from . import hunt, samples

    centre, rate = hunt.BANDS[args.band]
    if args.simulate:
        iq, _ = samples.scene(rate)
        freq = centre
        blocks = ((i, iq[i : i + 65536]) for i in range(0, iq.size, 65536))
    else:
        freq, rate, blocks = _source(args, centre, rate, 1 << 16)

    def echo(info):
        print(
            f"{info['freq'] / 1e6:9.4f} MHz  {info['duration_ms']:7.1f} ms  "
            f"+{info['snr_db']:4.1f} dB  {info['summary']}",
            flush=True,
        )

    saver = hunt.Saver(Path(args.out), rate, freq, args.mode, keep=not args.no_save, echo=echo)
    h = hunt.Hunter(rate, freq, args.threshold, hold_ms=args.hold, max_ms=args.max, on_catch=saver)
    _err(
        f"hunting around {freq / 1e6:.3f} MHz, {rate / 1e6:g} MS/s, +{args.threshold:g} dB; "
        f"catches in {args.out}"
    )
    try:
        for _, blk in blocks:
            h.feed(blk)
    except KeyboardInterrupt:
        pass
    h.flush()
    _err(f"{len(h.catches)} catches")


# -- bestiary -----------------------------------------------------------------------------


def cmd_bestiary(args) -> None:
    from . import bestiary

    if args.db:
        msgs = bestiary.from_store(Path(args.db), args.days)
    else:
        fh = sys.stdin if args.log in (None, "-") else open(args.log)  # noqa: SIM115
        with fh:
            msgs = bestiary.read_jsonl(fh)
    res = bestiary.build(msgs, salt=args.salt)
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print("\n".join(bestiary.render(res)))


# -- fox ----------------------------------------------------------------------------------


def cmd_fox(args) -> None:
    from . import fox

    if args.simulate:
        rate, freq = 240e3, parse_hz(args.freq) if args.freq else 145.5e6
        blocks = fox.simulated_walk(rate, block=int(rate / args.rate_hz))
        offset = 10e3
    else:
        if not args.freq:
            raise GadgetError("--freq is required with a radio or recording")
        block = 1 << 14
        freq = parse_hz(args.freq)
        src = args.source
        if src.startswith("file:"):
            from .. import sigmf_io

            meta = sigmf_io.read_meta(src[5:])
            rate, centre = meta["sample_rate"], meta["frequency"]
            blocks = file_blocks(src[5:], int(rate / args.rate_hz))
            offset = freq - centre
        else:
            rate = 1.024e6
            centre = freq - 100e3  # keep the DC spike out of the channel
            block = int(rate / args.rate_hz)
            blocks = radio_blocks(
                src, centre, rate, args.gain, block, settings_pairs(args.setting), args.seconds
            )
            offset = freq - centre
    meter = fox.Meter(args.rate_hz)
    audio_out = None
    if args.audio:
        if args.audio == "-":
            audio_out = sys.stdout.buffer
        else:
            audio_out = wave.open(args.audio, "wb")  # noqa: SIM115 - closed in finally
            audio_out.setnchannels(1)
            audio_out.setsampwidth(2)
            audio_out.setframerate(8000)
    phase = 0.0
    try:
        for _, blk in blocks:
            lvl = fox.level_db(blk, rate, offset, parse_hz(args.bw))
            floor, peak = meter.update(lvl)
            line = fox.bar(lvl, floor, peak)
            if audio_out is not None:
                tone = fox.pitch(lvl, floor)
                pcm, phase = fox.beep(
                    tone,
                    period=0.6 - 0.45 * min(1, (lvl - floor) / fox.SPAN_DB),
                    seconds=1 / args.rate_hz,
                    phase=phase,
                )
                if isinstance(audio_out, wave.Wave_write):
                    audio_out.writeframes(pcm.tobytes())
                else:
                    audio_out.write(pcm.tobytes())
                    audio_out.flush()
            print("\r" + line, end="", file=sys.stderr, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        print(file=sys.stderr)
        if isinstance(audio_out, wave.Wave_write):
            audio_out.close()


# -- paint / pocsag / chat ----------------------------------------------------------------


def cmd_paint(args) -> None:
    from . import paint, txpath

    if args.image:
        img = paint.read_image(args.image, args.max_columns)
    else:
        img = paint.text_bitmap(args.text, args.scale)
    if args.invert:
        img = 1.0 - img
    width = parse_hz(args.width)
    iq = paint.render(img, width, args.row_seconds, top_first=args.top_first)
    args.freq_hz = parse_hz(args.freq)
    print(txpath.send(args, iq, width + 1e3, fm=False, what="waterfall painting"))


def cmd_pocsag(args) -> None:
    from . import pocsag

    if args.action == "decode":
        bauds = pocsag.BAUDS if args.baud == "auto" else (int(args.baud),)
        res = pocsag.decode_file(
            args.file,
            parse_hz(args.freq) if args.freq else None,
            bauds,
            args.max_seconds,
            args.charset,
        )
        for p in res["pages"]:
            print(
                json.dumps(p, ensure_ascii=False)
                if args.json
                else f"{p['time']:8.2f} s  {p['protocol']}  RIC {p['ric']} "
                f"func {p['function']} ({p['kind']}): {p['text']}{_repairs(p)}"
            )
        if res["truncated"]:
            _err(f"read only the first {res['seconds']:g} s (--max-seconds)")
        if not res["pages"]:
            _err("no pages found")
        return
    from . import txpath

    iq = pocsag.page_iq(args.ric, args.text, args.kind, args.baud)
    args.freq_hz = parse_hz(args.freq)
    bw = 2 * (pocsag.DEVIATION + args.baud) + 2e3
    print(
        txpath.send(args, iq, bw, fm=True, what=f"POCSAG page to RIC {args.ric}", needs=("data",))
    )


def _repairs(page: dict) -> str:
    """'  [3 bits fixed, 1 codeword unreadable]' when the page needed help."""
    notes = []
    if page.get("errors"):
        notes.append(f"{page['errors']} bit{'s' * (page['errors'] != 1)} fixed")
    if page.get("bad"):
        notes.append(f"{page['bad']} codeword{'s' * (page['bad'] != 1)} unreadable")
    return f"  [{', '.join(notes)}]" if notes else ""


def cmd_chat(args) -> None:
    from . import chat

    if args.action == "listen":
        if args.source.startswith("file:"):
            from .. import sigmf_io

            base = args.source[5:]
            meta = sigmf_io.read_meta(base)
            iq = sigmf_io.read_samples(base)
            offset = (parse_hz(args.freq) - meta["frequency"]) if args.freq else 0.0
            for m in chat.listen(iq, meta["sample_rate"], offset, args.all):
                print(f"{m['from']}: {m['text']}")
            return
        if not args.freq:
            raise GadgetError("--freq is required with a radio")
        freq = parse_hz(args.freq)
        rate, centre = 1.024e6, freq - 100e3
        seen: dict[bytes, int] = {}
        tail = None
        for i, blk in radio_blocks(
            args.source,
            centre,
            rate,
            args.gain,
            int(rate * 2),
            settings_pairs(args.setting),
            args.seconds,
        ):
            import numpy as np

            x = blk if tail is None else np.concatenate((tail, blk))
            tail = blk[-int(rate * 0.8) :]  # a message cut by the block edge comes again whole
            for m in chat.listen(x, rate, freq - centre, args.all):
                key = (m["from"] + m["text"]).encode()
                if i - seen.get(key, -(10**12)) > rate * 3:
                    print(f"{m['from']}: {m['text']}", flush=True)
                seen[key] = i
        return
    from . import txpath

    # A packet's address has no room for a visitor's prefix; the Morse ID carries it.
    iq = chat.message_iq(args.callsign.rpartition("/")[2], args.text)
    args.freq_hz = parse_hz(args.freq)
    bw = 2 * (chat.DEVIATION + 2200) + 2e3
    print(txpath.send(args, iq, bw, fm=True, what="chat message", needs=("data",)))


def cmd_flex(args) -> None:
    from . import flex

    if args.action == "send":
        from .. import sigmf_io

        page = {"capcode": args.capcode, "kind": args.kind, "text": args.text}
        iq = flex.page_iq([page], cycle=args.cycle, frame=args.frame)
        out = sigmf_io.write_samples(
            args.out, iq, flex.CHANNEL_RATE, parse_hz(args.freq),
            description=f"FLEX 1600 {args.kind} page to capcode {args.capcode}",
        )  # fmt: skip
        print(f"{out}: FLEX 1600 {args.kind} page to capcode {args.capcode} (file only)")
        return
    res = flex.decode_file(args.file, parse_hz(args.freq) if args.freq else None, args.max_seconds)
    for p in res["pages"]:
        if args.json:
            print(json.dumps(p, ensure_ascii=False))
            continue
        where = f"{p['cycle']:02d}.{p['frame']:03d}" if "frame" in p else "--.---"
        cap = f"capcode {p['capcode']}" if "capcode" in p else ""
        print(
            f"{p['time']:8.2f} s  {p['protocol']}  {where}  {cap} ({p['kind']}): "
            f"{p['text']}{_repairs(p)}"
        )
    if res["truncated"]:
        _err(f"read only the first {res['seconds']:g} s (--max-seconds)")
    if not res["pages"]:
        _err("no FLEX pages found")


def cmd_selcall(args) -> None:
    import numpy as np

    from . import selcall

    if args.action == "send":
        audio = selcall.encode(args.digits, args.standard, selcall.AUDIO_RATE)
        lead = np.zeros(int(0.2 * selcall.AUDIO_RATE), np.float32)
        audio = np.concatenate((lead, audio, lead))
        out = Path(args.out)
        if out.suffix.lower() == ".wav":
            with wave.open(str(out), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(selcall.AUDIO_RATE)
                w.writeframes((audio * 32767 * 0.9).astype("<i2").tobytes())
        else:
            from .. import sigmf_io

            if not args.freq:
                raise GadgetError("--freq is needed for a SigMF recording (or use --out x.wav)")
            phase = 2 * np.pi * 3000 * np.cumsum(audio / selcall.AMPLITUDE) / selcall.AUDIO_RATE
            out = sigmf_io.write_samples(
                out, (0.7 * np.exp(1j * phase)).astype(np.complex64), selcall.AUDIO_RATE,
                parse_hz(args.freq), description=f"5-tone {args.standard} {args.digits}",
            )  # fmt: skip
        tones = selcall.tones_for(args.digits)
        print(f"{out}: {args.standard} call {args.digits.upper()} (tones {tones})")
        return
    res = selcall.decode_file(
        args.file,
        parse_hz(args.freq) if args.freq else None,
        args.standard or None,
        args.max_seconds,
    )
    for c in res["calls"]:
        if args.json:
            print(json.dumps(c))
        else:
            print(
                f"{c['time']:8.2f} s  {c['protocol']:<6} {c['address']}"
                f"  (tones {c['tones']}, {c['tone_ms']} ms)"
            )
    if res["truncated"]:
        _err(f"read only the first {res['seconds']:g} s (--max-seconds)")
    if not res["calls"]:
        _err("no 5-tone calls found")


def cmd_aprs(args) -> None:
    from .. import afsk_rx, aprsparse

    res = afsk_rx.decode_file(
        args.file, parse_hz(args.freq) if args.freq else None, args.max_seconds
    )
    shown = 0
    for f in res["frames"]:
        if not (f["ui"] or args.all):
            continue
        shown += 1
        p = aprsparse.parse(f["src"], f["dst"], f["path"], f["info"]) if f["ui"] else None
        if args.json:
            print(json.dumps(f | {"aprs": p}, ensure_ascii=False))
            continue
        fixed = (
            f"  [{f['repaired']} bit{'s' * (f['repaired'] != 1)} fixed]" if f["repaired"] else ""
        )
        print(f"{f['time']:8.2f} s  {afsk_rx.escape(f['tnc2'])}{fixed}")
        if p:
            print(f"{'':12}{_aprs_summary(p)}")
    if res["truncated"]:
        _err(f"read only the first {res['seconds']:g} s (--max-seconds)")
    if not shown:
        _err("no frames found")


def _aprs_summary(p: dict) -> str:
    """'position 46.95000 7.45000 /> 74.1 km/h 123 deg 1234 m' and the like."""
    out = [p["kind"]]
    if p.get("object"):
        out.append(f"{p['object']!r}" + (" (killed)" if p.get("killed") else ""))
    if "lat" in p:
        out.append(f"{p['lat']:.5f} {p['lon']:.5f}")
    if p.get("symbol"):
        out.append(p["symbol"])
    for key, unit in (("speed_kmh", " km/h"), ("course", " deg"), ("alt_m", " m")):
        if key in p:
            out.append(f"{p[key]:g}{unit}")
    if p.get("mic_e"):
        out.append(p["mic_e"])
    for key, value in (p.get("weather") or {}).items():
        out.append(f"{key}={value:g}")
    if p.get("digipeated"):
        out.append("via " + (",".join(p["via"]) or "a digipeater"))
    return "  ".join(out)


# -- parser -------------------------------------------------------------------------------


def _radio_args(p, seconds=True) -> None:
    p.add_argument("--gain", type=float, help="receive gain in dB (default: automatic)")
    p.add_argument("--setting", action="append", help="Soapy setting key=value (repeatable)")
    if seconds:
        p.add_argument("--seconds", type=float, help="stop after this long")


def add_parser(sub) -> None:
    from . import hunt
    from .txpath import add_tx_args

    g = sub.add_parser(
        "gadget", help="Flipper/Mayhem-style toys: captures, pulses, hunter, fox ..."
    )
    gs = g.add_subparsers(dest="gadget", required=True)

    p = gs.add_parser("convert", help="Flipper .sub, Mayhem .C16/.C8 and SigMF, either way")
    p.add_argument("src")
    p.add_argument("dst", help="output: x.sub, x.C16, x.C8 or x.sigmf-meta")
    p.add_argument("--rate", default="1M", help="sample rate when a .sub becomes IQ")
    p.add_argument("--mode", choices=["ook", "fsk"], help="IQ to .sub: how the bits are keyed")
    p.add_argument("--offset", help="IQ to .sub: signal offset from centre (default: strongest)")
    p.add_argument("--preset", help="Flipper preset written into a .sub")
    p.add_argument("--format", choices=["ci16_le", "cf32_le", "ci8"], default="ci16_le")
    p.set_defaults(fn=cmd_convert)

    p = gs.add_parser("pulses", help="what is this burst? encoding, bits and chip family")
    p.add_argument("file", help=".sub, .C16/.C8 or SigMF")
    p.add_argument("--mode", choices=["ook", "fsk"], default="ook")
    p.add_argument("--offset", help="signal offset from centre (default: strongest)")
    p.add_argument("--gap", type=float, help="µs of silence that ends a frame (default: auto)")
    p.add_argument(
        "--diagram",
        type=int,
        nargs="?",
        const=200,
        default=0,
        help="print a pulse picture of the first N durations",
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_pulses)

    p = gs.add_parser("hunt", help="save a short recording whenever something keys up")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--source", help="radio (rtlsdr, airspy, hackrf, ...) or file:x.sigmf-meta")
    src.add_argument("--simulate", action="store_true", help="a made-up busy 433 MHz band")
    p.add_argument("--band", choices=sorted(hunt.BANDS), default="433")
    p.add_argument("--freq", help="centre frequency (default: the band's)")
    p.add_argument("--rate", help="sample rate (default: 2M)")
    p.add_argument("--threshold", type=float, default=12.0, help="dB over the noise floor")
    p.add_argument("--hold", type=float, default=30.0, help="ms of quiet that ends a catch")
    p.add_argument("--max", type=float, default=3000.0, help="longest catch in ms")
    p.add_argument(
        "--mode", choices=["auto", "ook", "fsk"], default="auto", help="for the analyzer"
    )
    p.add_argument("--out", default="hunt", help="folder for catches and hunt.jsonl")
    p.add_argument("--no-save", action="store_true", help="only log, keep no recordings")
    _radio_args(p)
    p.set_defaults(fn=cmd_hunt)

    p = gs.add_parser("bestiary", help="every rtl_433 device type heard, as a collection")
    p.add_argument("log", nargs="?", help="rtl_433 JSON lines (default: stdin)")
    p.add_argument(
        "--db", help="read sdrbox's message store instead, e.g. /var/lib/sdrbox/messages.db"
    )
    p.add_argument("--days", type=float, default=30.0, help="with --db: how far back")
    p.add_argument(
        "--salt", default="sdrbox", help="salt for counting individuals (keep it private)"
    )
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_bestiary)

    p = gs.add_parser("fox", help="fox-hunt meter: level bar and a beep that rises")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--source", help="radio or file:x.sigmf-meta")
    src.add_argument("--simulate", action="store_true", help="a fox that gets closer")
    p.add_argument("--freq", help="the fox's frequency, e.g. 145.5M")
    p.add_argument("--bw", default="12k", help="channel width")
    p.add_argument("--rate-hz", type=float, default=10.0, help="updates per second")
    p.add_argument(
        "--audio", help="beeps to a .wav, or - for raw 8 kHz s16 (| aplay -f S16_LE -r 8000)"
    )
    _radio_args(p)
    p.set_defaults(fn=cmd_fox)

    p = gs.add_parser("paint", help="text or a picture that draws itself on a waterfall")
    what = p.add_mutually_exclusive_group(required=True)
    what.add_argument("--text")
    what.add_argument("--image", help="PGM/PBM (or PNG/JPEG with python3-pil)")
    p.add_argument("--scale", type=int, default=2, help="text: pixels per font dot")
    p.add_argument("--max-columns", type=int, default=120, help="picture: shrink to this width")
    p.add_argument("--width", default="8k", help="how wide the picture is on the waterfall")
    p.add_argument("--row-seconds", type=float, default=0.08)
    p.add_argument("--top-first", action="store_true", help="for waterfalls that scroll up")
    p.add_argument("--invert", action="store_true")
    add_tx_args(p, "paint")
    p.set_defaults(fn=cmd_paint)

    p = gs.add_parser("pocsag", help="make POCSAG pages (file or your pager) and read them")
    ps = p.add_subparsers(dest="action", required=True)
    s = ps.add_parser("send", help="a page as SigMF, or on air with --tx")
    s.add_argument("--ric", type=int, required=True, help="pager address")
    s.add_argument("--text", default="", help="message")
    s.add_argument("--kind", choices=["alpha", "numeric", "tone"], default="alpha")
    s.add_argument("--baud", type=int, choices=[512, 1200, 2400], default=1200)
    add_tx_args(s, "pocsag")
    s.set_defaults(fn=cmd_pocsag)
    d = ps.add_parser("decode", help="pages in a SigMF recording")
    d.add_argument("file")
    d.add_argument("--freq", help="the channel, if not at the recording's centre")
    d.add_argument(
        "--baud",
        choices=["auto", "512", "1200", "2400"],
        default="auto",
        help="speed; auto tries all three (default)",
    )
    d.add_argument(
        "--max-seconds",
        type=float,
        default=3600.0,
        help="read at most this much of the recording",
    )
    d.add_argument(
        "--charset",
        choices=["US", "DE"],
        default="US",
        help="DE: [ \\ ] { | } ~ as Ä Ö Ü ä ö ü ß, as German pagers show them",
    )
    d.add_argument("--json", action="store_true")
    d.set_defaults(fn=cmd_pocsag)

    p = gs.add_parser("flex", help="FLEX 1600 pages: make (file only) and read")
    fs = p.add_subparsers(dest="action", required=True)
    s = fs.add_parser("send", help="a page as a SigMF NBFM recording, never on air")
    s.add_argument("--capcode", type=int, required=True, help="pager address, 1..1933312")
    s.add_argument("--text", default="", help="message")
    s.add_argument("--kind", choices=["alpha", "numeric", "tone"], default="alpha")
    s.add_argument("--cycle", type=int, default=0, help="cycle number 0..15")
    s.add_argument("--frame", type=int, default=0, help="frame number 0..127")
    s.add_argument("--out", required=True, help="SigMF base name")
    s.add_argument("--freq", required=True, help="the channel written into the recording")
    s.set_defaults(fn=cmd_flex)
    d = fs.add_parser("decode", help="FLEX pages in a SigMF recording")
    d.add_argument("file")
    d.add_argument("--freq", help="the channel, if not at the recording's centre")
    d.add_argument(
        "--max-seconds", type=float, default=3600.0, help="read at most this much of the recording"
    )
    d.add_argument("--json", action="store_true", help="one JSON object per page")
    d.set_defaults(fn=cmd_flex)

    p = gs.add_parser("selcall", help="5-tone calls (ZVEI, CCIR, EEA, EIA): make and read")
    scs = p.add_subparsers(dest="action", required=True)
    s = scs.add_parser("send", help="a call as a WAV (or SigMF NBFM) file, never on air")
    s.add_argument("digits", help="the number to call, e.g. 12245 (sent as 12E45)")
    s.add_argument("--standard", default="ZVEI1", choices=list(SELCALL_STANDARDS))
    s.add_argument("--out", required=True, help="x.wav, or a SigMF base name (needs --freq)")
    s.add_argument("--freq", help="the channel written into a SigMF recording")
    s.set_defaults(fn=cmd_selcall)
    d = scs.add_parser("decode", help="5-tone calls in a SigMF NBFM recording or a WAV")
    d.add_argument("file", help="x.sigmf-meta (IQ) or x.wav (FM audio)")
    d.add_argument("--freq", help="the channel, if not at the recording's centre (IQ only)")
    d.add_argument(
        "--standard",
        action="append",
        choices=list(SELCALL_STANDARDS),
        help="only these (repeatable; default: all)",
    )
    d.add_argument(
        "--max-seconds", type=float, default=3600.0, help="read at most this much of the recording"
    )
    d.add_argument("--json", action="store_true", help="one JSON object per call")
    d.set_defaults(fn=cmd_selcall)

    p = gs.add_parser("aprs", help="APRS and packet frames in a recording, no Dire Wolf needed")
    aps = p.add_subparsers(dest="action", required=True)
    d = aps.add_parser("decode", help="AX.25 frames in a SigMF NBFM recording or a WAV of FM audio")
    d.add_argument("file", help="x.sigmf-meta (IQ) or x.wav (FM audio)")
    d.add_argument("--freq", help="the channel, if not at the recording's centre (IQ only)")
    d.add_argument(
        "--max-seconds", type=float, default=3600.0, help="read at most this much of the recording"
    )
    d.add_argument("--all", action="store_true", help="also AX.25 frames that are not UI (APRS)")
    d.add_argument("--json", action="store_true", help="one JSON object per frame")
    d.set_defaults(fn=cmd_aprs)

    p = gs.add_parser("chat", help="text messages between your own radios (AX.25, AFSK 1200)")
    cs = p.add_subparsers(dest="action", required=True)
    s = cs.add_parser("send", help="messages as SigMF, or on air with --tx")
    s.add_argument("text", nargs="+", help="one or more messages")
    add_tx_args(s, "chat")
    s.set_defaults(fn=cmd_chat)
    lsn = cs.add_parser("listen", help="print messages from a radio or a recording")
    lsn.add_argument("--source", required=True, help="radio or file:x.sigmf-meta")
    lsn.add_argument("--freq", help="the channel")
    lsn.add_argument("--all", action="store_true", help="every AX.25 UI frame, not only chat")
    _radio_args(lsn)
    lsn.set_defaults(fn=cmd_chat)

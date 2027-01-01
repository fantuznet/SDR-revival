"""sdrdsp: command-line receivers, recorder and TX test built on GNU Radio.

    python3 -m sdrdsp devices
    python3 -m sdrdsp rx      rtlsdr 98.5M wbfm
    python3 -m sdrdsp rx      airspy 145.5M nbfm --center 145.0M --rate 10M --squelch -50
    python3 -m sdrdsp rx      file:rec.sigmf-meta am --out wav:airband.wav
    python3 -m sdrdsp rx      file:cw.sigmf-meta 145.25M nbfm --out null --events morse
    python3 -m sdrdsp multi   config/receivers.example.toml
    python3 -m sdrdsp record  hackrf 433.92M --rate 8M --channel 200k --seconds 30
    python3 -m sdrdsp testsignal /tmp/test --mode nbfm
    python3 -m sdrdsp bench   rtlsdr:serial=00000001 100M --seconds 60 --carrier 100.1M
    python3 -m sdrdsp perf    --quick                     # benchmarks, no radio needed
    python3 -m sdrdsp cpu                                 # SIMD, VOLK, GPU this machine offers
    python3 -m sdrdsp volk    profile --if-needed         # tune GNU Radio's kernels to this CPU
    python3 -m sdrdsp testsignal /tmp/cw --morse "CQ DE HB9GUS" --wpm 20
    python3 -m sdrdsp tx-test hackrf 433.450M nbfm --callsign HB9GUS --dummy-load
    python3 -m sdrdsp calibrate dab rtlsdr:serial=00000001 --scan   # ppm from DAB+
    python3 -m sdrdsp converter --rf 10489.75M --preset ku-9750    # receive IF, offline
    python3 -m sdrdsp noisemap airspy --bands 144M:146M --gains 0,10,20 --antenna roof
    python3 -m sdrdsp steady  rtlsdr --freq 1090M      # noise, and carriers that never stop
    python3 -m sdrdsp autotune airspy 144.8M            # best gain for the band (quick)
    python3 -m sdrdsp ampcheck hackrf                    # is its receive amplifier broken?
    python3 -m sdrdsp tdoa locate nodes.toml /srv/sdr/tdoa/run1  # position from 3+ nodes
    python3 -m sdrdsp adsb-sync analyse nodes.toml frames.jsonl  # node clocks from aircraft
    python3 -m sdrdsp invent  demo all                   # receive-only experiments, simulated
    python3 -m sdrdsp invent  live meteors airspy        # one of them on a live radio
    python3 -m sdrdsp weak    scan rec.sigmf-meta        # signals below the noise floor
    python3 -m sdrdsp context fetch                      # quakes, storms, Kp, flares, ionosondes
    python3 -m sdrdsp prop    windows --hours 48         # terrain, ducting, ham band openings
    python3 -m sdrdsp rfmap   sites --freq 145M          # quiet receive sites from open data
    python3 -m sdrdsp spacewx                            # SFI, Kp, flares, band outlook, grey line
    python3 -m sdrdsp beacons                            # HF beacons sending now, distance, bearing
    python3 -m sdrdsp gps     snap hackrf --out /srv/sdr/gps   # GPS satellites, radio clock (ppm)
    python3 -m sdrdsp dmr     networks rec.sigmf-meta    # DMR channels, slot use, encryption flags
    python3 -m sdrdsp tetra   scan rec.sigmf-meta        # TETRA networks, cells, load, encryption flags
    python3 -m sdrdsp tetrapol scan rec.sigmf-meta       # TETRAPOL (Polycom, INPT): cells, load
    python3 -m sdrdsp netwatch hackrf --slice tetra+dmr:460M  # both, on several slices in turn
    python3 -m sdrdsp occupancy rtlsdr --span 144M:146M  # how much each channel is in use
    python3 -m sdrdsp calls   live rtlsdr --freq 438.5125M    # record clear DMR, TETRA calls
    python3 -m sdrdsp hub     fetch swpc-xray            # public data in, your data out (opt-in)

Run with no device attached: every command accepts file:<path>.sigmf-meta.
With --events, rx, multi and record print one JSON object per line on stdout
(signal open/close, decoded Morse, recordings); everything else goes to stderr.
"""

import argparse
import importlib
import json
import math
import os
import re
import signal
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from . import site
from .devices import CLOCK_PPM_HELP, DEVICES, parse_spec
from .units import fmt_hz, parse_hz


def _settings(pairs):
    out = {}
    for p in pairs or []:
        k, sep, v = p.partition("=")
        if not sep:
            raise SystemExit(f"--setting needs key=value, got {p!r}")
        out[k] = v
    return out


def _run(tb, seconds=None, meter=None, watches=(), started=None):
    """Run a flowgraph until it ends, Ctrl-C, or `seconds` pass. watches: of the
    radios in it (sources.watch_losses), None for a recording. started: called once
    it runs. True when it ended by itself, as a recording does."""
    watches = [w for w in watches if w is not None]
    tb.start()
    if started:
        started()
    stop = {"now": False}
    signal.signal(signal.SIGINT, lambda *_: stop.update(now=True))
    signal.signal(signal.SIGTERM, lambda *_: stop.update(now=True))
    if hasattr(signal, "SIGBREAK"):  # Windows: sdrbox stops a job with Ctrl-Break
        signal.signal(signal.SIGBREAK, lambda *_: stop.update(now=True))
    t0 = time.monotonic()
    done = {"flag": False}

    import threading

    from . import closing

    def wait():  # here alone: two threads waiting may hang on Windows (#421)
        tb.wait()
        done["flag"] = True

    waiter = threading.Thread(target=wait, daemon=True)
    waiter.start()
    last = 0.0
    while not (stop["now"] or done["flag"]):
        time.sleep(0.1)
        now = time.monotonic() - t0
        if seconds and now >= seconds:
            break
        second = now - last >= 1.0
        for watch in watches:  # before the meter: it ends the driver's line of "O"
            watch.tick(tell=second)
        if second:
            last = now
            if meter:
                meter()
    for watch in watches:
        watch.tick(last=True)
    by_itself = done["flag"]
    with closing.limited():
        tb.stop()
        waiter.join()
    return by_itself


# ------------------------------------------------------------------ commands


# Keep in sync with sdrbox.inventory. The two packages install independently.
LOCAL_DRIVERS = ("airspy", "airspyhf", "bladerf", "hackrf", "rtlsdr", "sdrplay")
MAX_EXTRA_DRIVERS = 32


def _extra_driver(name):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name) or name.lower() in {"audio", "remote"}:
        raise argparse.ArgumentTypeError("expected a local radio driver name, e.g. lime")
    return name


def cmd_devices(args):
    extras = getattr(args, "extra_driver", ())
    if len(extras) > MAX_EXTRA_DRIVERS:
        raise ValueError(f"specify at most {MAX_EXTRA_DRIVERS} extra drivers")
    for key, d in DEVICES.items():
        tx = "RX/TX" if d.tx else "RX"
        print(f"{key:8} {tx:5} {d.label}")
        print(
            f"         {d.rx_range[0] / 1e6:g}-{d.rx_range[1] / 1e6:g} MHz, rates "
            f"{', '.join(f'{r / 1e6:g}' for r in d.rates)} MS/s, default gain {d.default_gain}"
        )
        if d.notes:
            print(f"         {d.notes}")
    try:
        import SoapySDR

        found = []
        for driver in dict.fromkeys((*LOCAL_DRIVERS, *extras)):
            try:
                results = SoapySDR.Device.enumerate({"driver": driver})
            except RuntimeError as exc:
                print(f"Could not query {driver}: {exc}", file=sys.stderr)
                continue
            for result in results:
                # Soapy's mapping proxy need not have a get() method.
                fields = {k: result[k] for k in result}
                if (
                    fields.get("driver") == driver
                    and not fields.get("remote")
                    and not fields.get("node")
                ):
                    found.append(fields)
        print(f"\nAttached now ({len(found)}):")
        for f in found:
            print("  " + ", ".join(f"{k}={f[k]}" for k in f if k in ("driver", "label", "serial")))
    except Exception as exc:  # SoapySDR missing or no USB access
        print(f"\n(could not list attached devices: {exc})")


def _rx_meter(rx):
    """Report channel power only while the IQ probe is consuming samples."""
    previous = 0

    def report():
        nonlocal previous
        reading = "unavailable"
        try:
            count = rx.level.nitems_read(0)
            level = rx.level_db()
        except (AttributeError, RuntimeError):
            # A missing or stopped GNU Radio probe must not stop the audio.
            pass
        else:
            # Receiver.level_db() floors zero power at -200 dBFS.
            if count > previous and math.isfinite(level) and level > -200:
                reading = f"{level:6.1f} dBFS"
            previous = count
        sys.stderr.write(f"  level {reading}\n")

    return report


def _with_heartbeat(receivers, meter):
    """One heartbeat per meter tick if every IQ probe consumed new samples."""
    previous = [0] * len(receivers)

    def report():
        if meter:
            meter()
        try:
            counts = [rx.level.nitems_read(0) for rx in receivers]
        except (AttributeError, RuntimeError):
            return
        if counts and all(n > old for n, old in zip(counts, previous, strict=True)):
            previous[:] = counts
            print("sdrdsp: sample progress", file=sys.stderr, flush=True)

    return report


def _center(args, spec, freq, rate, width):
    """Where to tune for one channel: as told with --center, or beside the radio's own constant."""
    from .devices import beside

    if args.center:
        return parse_hz(args.center)
    if spec.kind == "file":
        return freq
    return beside(spec.kind, freq, rate or spec.device.default_rate, width)


def cmd_rx(args):
    from gnuradio import gr

    from . import localbands
    from .chains import MODES, Receiver
    from .sinks import audio_sink, end_with_silence
    from .sources import open_source, watch_losses

    spec = parse_spec(args.device)
    freq = parse_hz(args.freq)
    rate = parse_hz(args.rate) if args.rate else None
    center = _center(args, spec, freq, rate, 2 * MODES[args.mode][1])
    src = open_source(
        spec,
        freq=center,
        rate=rate,
        gain=args.gain,
        agc=args.agc,
        settings=_settings(args.setting),
        upconverter=parse_hz(args.upconverter),
        ppm=args.ppm,
        used=2 * (abs(freq - center) + MODES[args.mode][1]),
        throttle=args.realtime or args.out.startswith("audio") or args.out.startswith("udp"),
    )
    offset = freq - src.center
    probe = None
    if args.events:
        from .eventprobe import EventProbe

        probe = EventProbe(args.events, MODES[args.mode][0], _threshold(args), freq=freq)
    tau = localbands.deemphasis(args.deemphasis)
    rx = Receiver(
        src.sample_rate, offset, args.mode, args.squelch, args.volume, probe, deemphasis=tau
    )
    tb = gr.top_block(f"sdrdsp rx {args.mode}")
    tb.connect(src.block, rx, audio_sink(args.out))
    print(
        f"{src.description}\n{args.mode.upper()} at {fmt_hz(freq)} "
        f"(offset {offset / 1e3:+.1f} kHz) -> {args.out}"
        + (f", de-emphasis {tau * 1e6:.0f} us" if args.mode == "wbfm" else ""),
        file=sys.stderr,
    )
    meter = _rx_meter(rx) if args.meter else None
    meter = _with_heartbeat([rx], meter) if args.heartbeat else meter
    if _run(tb, args.seconds, meter, [watch_losses(tb, src)]) and args.out.startswith("fd:"):
        end_with_silence(args.out)


def _threshold(args):
    """Event threshold: --threshold, else the squelch level, else -40 dBFS."""
    if args.threshold is not None:
        return args.threshold
    return args.squelch if args.squelch is not None else -40.0


def cmd_multi(args):
    from .multi import apply_bias, build, load_config, load_shared

    cfg = load_shared(args.config) if args.shared else load_config(args.config)
    if args.heartbeat:
        channels = 0
        for r in cfg["receiver"]:
            if r.get("enabled", True) is False:
                continue
            if r["device"].startswith("file:"):
                raise ValueError("--heartbeat needs continuous live receivers")
            channels += len(r.get("channel", []))
        if not 1 <= channels <= 64:
            raise ValueError("--heartbeat needs 1 to 64 active channels")
    apply_bias(cfg, args.receiver_bias)
    tb, receivers = build(cfg, events=args.events, accel_mode=args.accel, managed=args.shared)
    for name, engine, _ in tb.accel:
        why = f" ({engine.failure})" if engine.failure else ""
        print(f"{name}: shared channelizer on {engine.name}{why}", file=sys.stderr)
    for r in receivers:
        print(
            f"{r['name']:16} {r['mode']:5} {fmt_hz(r['freq']):>14}  -> {r['out']}", file=sys.stderr
        )

    def meter():
        print(
            "  " + "  ".join(f"{r['name']}:{r['rx'].level_db():5.1f}" for r in receivers),
            file=sys.stderr,
        )

    report = meter if args.meter else None
    if args.heartbeat:
        report = _with_heartbeat([r["rx"] for r in receivers], report)
    _run(tb, args.seconds, report, tb.watches)


def cmd_iq(args):
    """A slice of the band as raw ci16_le IQ on a file descriptor, for decoders
    that read IQ (AIS-catcher, acarsdec) from radios they cannot open."""
    from gnuradio import blocks, gr

    from .chains import Channelizer
    from .sinks import fd_number, sample_fd
    from .sources import open_source, watch_losses

    spec = parse_spec(args.device)
    freq = parse_hz(args.freq)
    out_rate = parse_hz(args.channel)
    fd = sample_fd(fd_number(args.out))
    if spec.kind == "airspy" and args.rate == "native":
        from .devices import airspy_rate

        rate = airspy_rate(spec.soapy_args())
    else:
        rate = parse_hz(args.rate) if args.rate else None
    center = _center(args, spec, freq, rate, out_rate)
    src = open_source(
        spec,
        freq=center,
        rate=rate,
        gain=args.gain,
        settings=_settings(args.setting),
        upconverter=parse_hz(args.upconverter),
        ppm=args.ppm,
        used=2 * abs(freq - center) + out_rate,
        throttle=args.realtime,
    )
    tb = gr.top_block("sdrdsp iq")
    chain = [src.block]
    if out_rate != src.sample_rate or freq != src.center:
        chain.append(Channelizer(src.sample_rate, freq - src.center, out_rate, out_rate * 0.4))
    if args.seconds:
        chain.append(blocks.head(gr.sizeof_gr_complex, int(out_rate * args.seconds)))
    watch = watch_losses(tb, src, chain[-1], out_rate if len(chain) > 1 else None)
    chain += [
        blocks.complex_to_interleaved_short(False, 32767.0),
        blocks.file_descriptor_sink(gr.sizeof_short, fd),
    ]
    tb.connect(*chain)
    print(
        f"{src.description}\nIQ at {fmt_hz(freq)}, {out_rate / 1e3:g} kS/s ci16_le -> fd {fd}",
        file=sys.stderr,
    )
    _run(tb, None, watches=[watch])


def cmd_record(args):
    from gnuradio import blocks, gr

    from . import sigmf_io
    from .chains import Channelizer
    from .devices import beside
    from .sources import open_source, watch_losses

    spec = parse_spec(args.device)
    freq = parse_hz(args.freq)
    rate = parse_hz(args.rate) if args.rate else None
    tuned = freq
    if args.channel and spec.kind != "file":
        width = parse_hz(args.channel)
        tuned = beside(spec.kind, freq, rate or spec.device.default_rate, width)
    src = open_source(
        spec,
        freq=tuned,
        rate=rate,
        gain=args.gain,
        settings=_settings(args.setting),
        upconverter=parse_hz(args.upconverter),
        ppm=args.ppm,
        used=2 * abs(freq - tuned) + parse_hz(args.channel) if args.channel else None,
    )
    rate = src.sample_rate
    tb = gr.top_block("sdrdsp record")
    last = src.block
    if args.channel:
        # Keep only a slice around freq: a 200 kHz slice of a 20 MS/s stream is 1% of the disk.
        out_rate = parse_hz(args.channel)
        ch = Channelizer(rate, freq - src.center, out_rate, out_rate * 0.4)
        tb.connect(last, ch)
        last, rate = ch, out_rate
    else:
        freq = src.center

    stamp = datetime.now(UTC)
    base = Path(args.out or ".") / f"{stamp:%Y%m%dT%H%M%SZ}_{spec.kind}_{freq / 1e6:.4f}MHz"
    if args.label:
        base = base.with_name(base.name + "_" + re.sub(r"[/\\]", "-", args.label))
    base.parent.mkdir(parents=True, exist_ok=True)
    data, _ = sigmf_io.paths(base)
    chain = [last]
    if args.seconds:
        chain.append(blocks.head(gr.sizeof_gr_complex, int(rate * args.seconds)))
    watch = watch_losses(tb, src, chain[-1], rate)
    if args.format == "ci16_le":
        chain += [
            blocks.complex_to_interleaved_short(False, 32767.0),
            blocks.file_sink(gr.sizeof_short, str(data), False),
        ]
    else:
        chain.append(blocks.file_sink(gr.sizeof_gr_complex, str(data), False))
    tb.connect(*chain)
    sigmf_io.write_meta(
        base,
        args.format,
        rate,
        freq,
        hw=src.description,
        description=args.label or "",
        recorder=f"sdrdsp (GNU Radio {gr.version()})",
        start=stamp,
        extra=recording_fields(args, spec, src, rate),
    )
    print(
        f"{src.description}\nrecording {fmt_hz(freq)} at {rate / 1e3:g} kS/s -> {data}",
        file=sys.stderr,
    )
    info = {"event": "recording", "path": str(data), "freq": round(freq), "rate": round(rate)}
    if args.events:
        from .events import emit

        emit({**info, "state": "start"})
    t0 = time.monotonic()
    _run(tb, None, watches=[watch])
    lost = watch.loss.counts() if watch else {}
    if watch and watch.loss.any:  # the file has no gap to see: its description has to say it
        sigmf_io.add_fields(base, lost)
    if args.events:
        size = data.stat().st_size if data.exists() else 0
        per_sample = 4 if args.format == "ci16_le" else 8
        emit(
            {
                **info,
                "state": "done",
                "bytes": size,
                "seconds": round(size / per_sample / rate, 3),
                "wall_s": round(time.monotonic() - t0, 3),
                **lost,
            }
        )


def recording_fields(args, spec, src, rate) -> dict:
    """Rich SigMF metadata: radio, settings and machine, as sdrbox:<key> fields."""
    from gnuradio import gr

    from . import sigmf_io

    fields = {
        "driver": spec.kind,
        "device_args": spec.args if spec.kind != "file" else "",
        "source_rate": src.sample_rate,
        "gain_db": args.gain,
        "ppm": args.ppm,
        "upconverter_hz": parse_hz(args.upconverter),
        "settings": _settings(args.setting),
        "channel_hz": parse_hz(args.channel) if args.channel else None,
        "sdrdsp_gnuradio": gr.version(),
    }
    if spec.kind == "file":
        fields["replayed_from"] = str(spec.args)
    for pair in args.meta or []:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ValueError(f"--meta needs key=value, got {pair!r}")
        fields[key] = value
    fields = {k: v for k, v in fields.items() if v not in (None, "", {})}
    return {**sigmf_io.host_fields(), **sigmf_io.namespaced(fields)}


def cmd_testsignal(args):
    from .testsignal import write_test_recording

    if args.ais:
        from .aisgen import write_recording

        print(write_recording(args.base, args.ais, rate=parse_hz(args.rate), snr_db=args.snr))
        return

    meta = write_test_recording(
        args.base,
        args.mode,
        seconds=args.seconds,
        rate=parse_hz(args.rate),
        center=parse_hz(args.center),
        offset=parse_hz(args.offset),
        tone=args.tone,
        snr_db=args.snr,
        morse=args.morse,
        wpm=args.wpm,
        aprs=args.aprs,
    )
    print(meta)


def _tx_spec(text):
    """hackrf or bladerf, optionally with Soapy args (hackrf:serial=...)."""
    try:
        spec = parse_spec(text)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    if spec.kind == "file" or not spec.device.tx:
        raise SystemExit(f"{text}: only hackrf and bladerf can transmit")
    return spec


def _tx_summary(args, freq):
    from .bands import TxNotAllowed
    from .txplan import PlanError, summary

    try:
        try:
            lo_offset, tx_rate = parse_hz(args.lo_offset), parse_hz(args.rate)
        except ValueError as exc:
            raise PlanError(f"--lo-offset/--rate: {exc}") from None
        return summary(
            args.device,
            freq,
            args.mode,
            args.callsign,
            lo_offset=lo_offset,
            tx_rate=tx_rate,
            carrier_s=args.carrier_seconds,
            wpm=args.wpm,
            text=args.text,
            aprs_text=args.aprs_text,
            packets=args.packets,
            recording=args.file,
            max_seconds=args.max_seconds,
            abroad_as=args.abroad_as,
            clock_ppm=args.clock_ppm,
            amp=args.allow_amp,
        )
    except (PlanError, TxNotAllowed) as exc:
        if args.check:
            print(json.dumps({"ok": False, "refused": str(exc)}))
            raise SystemExit(3) from exc
        raise SystemExit(f"refused: {exc}") from exc


def cmd_tx_test(args):
    from . import gpsfix

    freq = parse_hz(args.freq)
    spec = _tx_spec(args.device)
    began = gpsfix.place()  # the plan is for this place
    plan = _tx_summary(args, freq)
    if args.check:  # no GNU Radio, no radio: what would happen
        print(json.dumps({"ok": True, **plan}))
        return

    from gnuradio import blocks, gr

    from . import sigmf_io
    from .tx import APRS_DEVIATION, TxBaseband, aprs_message, baseband_message

    lo = plan["lo"]
    call = plan["on_air"]
    if args.mode == "playback":
        from .tx import PlaybackSource

        bb = PlaybackSource(args.file, call, args.wpm)
        tx_rate = bb.rate
        if tx_rate != plan["tx_rate"]:  # its width and length are those of the rate
            raise SystemExit("refused: the recording was replaced after the check, start again")
    else:
        tx_rate = plan["tx_rate"]
        if args.mode == "aprs":
            msg = aprs_message(plan["callsign"], plan["aprs_info"], args.packets)
            bb = TxBaseband("aprs", msg, tx_rate, freq - lo, deviation=APRS_DEVIATION)
        else:
            msg = baseband_message(
                args.mode,
                call,
                args.carrier_seconds,
                args.wpm,
                args.text,
                max_seconds=args.max_seconds,
            )
            bb = TxBaseband(args.mode, msg, tx_rate, freq - lo)
    tb = gr.top_block("sdrdsp tx-test")
    secs = plan["seconds"]
    print(
        f"{plan['what']} on {fmt_hz(freq)} ({plan['band']}), LO {fmt_hz(lo)}, {secs:.1f} s",
        file=sys.stderr,
    )
    if plan["emergency"]:
        print(f"warning: {plan['emergency']}.", file=sys.stderr)

    if args.preview:
        from . import txpreview

        got = txpreview.run(bb, tx_rate, freq - lo, plan["occupied_bw"], secs)
        print(json.dumps({"ok": True, **plan, "preview": got}))
        return

    if args.dry_run:
        data, _ = sigmf_io.paths(args.dry_run)
        tb.connect(bb, blocks.file_sink(gr.sizeof_gr_complex, str(data), False))
        sigmf_io.write_meta(
            args.dry_run,
            "cf32_le",
            tx_rate,
            lo,
            description=f"tx-test dry run, {args.mode}, signal at {freq:.0f} Hz",
            recorder="sdrdsp tx-test --dry-run",
        )
        tb.run()
        print(f"dry run written to {data} (nothing transmitted)", file=sys.stderr)
        return

    dev = spec.device
    if not args.dummy_load:
        raise SystemExit(
            "add --dummy-load to confirm a dummy load (or filtered antenna) is connected"
        )
    gmin, gmax = dev.tx_gain_range
    gain = dev.tx_default_gain if args.gain is None else args.gain
    if not gmin <= gain <= gmax:
        raise SystemExit(f"TX gain for {spec.kind} must be {gmin}..{gmax} dB")

    from gnuradio import soapy

    from . import txguard

    guarded = False
    if not args.no_guard:
        try:
            got = txguard.begin(
                args.sdrbox,
                freq,
                spec.kind,
                secs + 30,
                span=(plan["span_low"], plan["span_high"]),
            )
        except txguard.GuardUnavailable as exc:
            raise SystemExit(
                f"{exc}. The TX guard pauses receive radios near {fmt_hz(freq)} first; "
                "start sdrbox, or add --no-guard if no receiver can be hit"
            ) from exc
        guarded = True
        paused = ", ".join(sorted(got.get("paused") or {})) or "none"
        print(f"TX guard: paused receive stations: {paused}", file=sys.stderr)
    try:
        _transmit(args, spec, tb, bb, plan, gain, soapy, began)
    finally:
        if guarded:
            try:
                back = txguard.end(args.sdrbox)
                for line in txguard.told(back):
                    print(f"TX guard: {line}", file=sys.stderr)
            except txguard.GuardUnavailable as exc:
                print(f"TX guard: {exc}; stations resume after max_seconds", file=sys.stderr)


def _amp_on(sink, wait=2.0):
    """Switch the HackRF's TX amplifier on, once the radio takes samples. SoapyHackRF only
    notes an AMP that is set before the stream runs, and never passes it on."""
    end = time.monotonic() + wait
    while not sink.nitems_read(0):
        if time.monotonic() > end:
            print("the radio takes no samples: the amplifier stays off", file=sys.stderr)
            return
        time.sleep(0.005)
    sink.set_gain(0, "AMP", 14.0)
    print("amplifier on", file=sys.stderr)


def _transmit(args, spec, tb, bb, plan, gain, soapy, began):
    sink = soapy.sink(spec.soapy_args(), "fc32", 1, "", "", [""], [""])
    sink.set_sample_rate(0, plan["tx_rate"])
    sink.set_frequency(0, plan["lo"])
    if spec.kind == "hackrf":
        sink.set_gain(0, "AMP", 0.0)
        sink.set_gain(0, "VGA", float(gain))
    else:
        sink.set_gain(0, float(gain))
    for k, v in _settings(args.setting).items():
        sink.write_setting(k, v)
    tb.connect(bb, sink)
    from .gpsfix import watched
    from .txplan import NEEDS, allowed_now

    ok = allowed_now(plan["freq"], plan["lo"], plan["occupied_bw"], NEEDS[args.mode], plan["ppm"])
    with watched(tb.stop, ok, began=began) as moved:
        if not moved:
            print("transmitting; Ctrl-C stops", file=sys.stderr)
            # Never longer than the plan said (plus the radio's start-up), whatever happens.
            amp = (lambda: _amp_on(sink)) if spec.kind == "hackrf" and args.allow_amp else None
            _run(tb, min(plan["seconds"] + 1.0, args.max_seconds + 1.0), started=amp)
    if moved:
        raise SystemExit(f"stopped: {moved[0]}")


def cmd_tx_bands(args):
    from .bands import GpsElsewhere, bands_file, load_tx_bands
    from .countries.report import channels_near, limits_json
    from .txplan import AMP_FROM, DEFAULT_LO_OFFSET, OFFSET_FRACTION, occupied_bw

    try:
        loaded = load_tx_bands()
    except GpsElsewhere as exc:  # the page offers the ways out, so it gets the details
        print(json.dumps({"refused": str(exc), "gps": exc.gps}))
        print(f"refused: {exc}", file=sys.stderr)
        raise SystemExit(3) from None
    bands = [{"name": b.name, "low": b.low, "high": b.high} for b in loaded]
    path = bands_file()
    # How tx-test places a signal, so a page can say before --check whether
    # a frequency fits (playback: the recording's rate, LO at the centre).
    shape = {
        "lo_offset": DEFAULT_LO_OFFSET,
        "offset_fraction": OFFSET_FRACTION,
        "occupied_bw": {m: occupied_bw(m) for m in ("cw", "nbfm", "aprs")},
        "ppm": {k: d.tx_ppm for k, d in DEVICES.items() if d.tx},  # not for playback
        "amp_from": AMP_FROM,  # Hz: no amplifier below
    }
    out = {
        "bands": bands,
        "file": str(path) if path.is_file() else None,
        "shape": shape,
        # The allocations a band file may narrow but never widen: of the
        # licence, and abroad of what the country allows its visitors too.
        "licence": loaded.licence,
        "ceiling": [[a, b] for a, b in loaded.limits.segments],
        **limits_json(loaded.limits),
        # Calling and emergency frequencies here: a beacon keeps off them.
        "channels": channels_near(loaded.limits),
    }
    print(json.dumps(out))


def cmd_reduce(args):
    from . import narrow

    narrow.main(args)


def cmd_weathersignal(args):
    from . import weathersignal

    weathersignal.main(args)


def cmd_downlink(args):
    from . import downlink

    downlink.main(args)


def cmd_country(args):
    from .bands import TxNotAllowed
    from .countries import CountryError
    from .countries.report import as_text, country_json, here_json

    try:
        code, at = args.code, (args.lat, args.lon, args.licence)
        doc = country_json(code) if code else here_json(*at)
    except (CountryError, TxNotAllowed, ValueError) as exc:
        raise SystemExit(str(exc)) from None
    print(json.dumps(doc) if args.json else as_text(doc, args.units or site.units()))


# ------------------------------------------------------------------ parser


def build_parser(only: str | None = None) -> argparse.ArgumentParser:
    """The whole command line (tests compare it with the docs). With `only` without the
    commands of other modules but that one, so that a station does not wait for them."""
    p = argparse.ArgumentParser(
        prog="sdrdsp", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    def part(command: str, module: str) -> None:
        if only in (None, command):
            importlib.import_module(module, __package__ or "sdrdsp").add_parser(sub)

    devices = sub.add_parser("devices", help="list supported and attached radios")
    devices.add_argument(
        "--extra-driver",
        type=_extra_driver,
        action="append",
        default=[],
        metavar="NAME",
        help="also look for a local SoapySDR driver, e.g. lime or uhd (repeatable)",
    )
    devices.set_defaults(fn=cmd_devices)

    def hw(sp):
        sp.add_argument(
            "device",
            help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, file:<x.sigmf-meta>",
        )
        sp.add_argument("freq", help="frequency, e.g. 145.5M")
        sp.add_argument("--rate", help="sample rate (default per device)")
        sp.add_argument("--gain", type=float, help="gain in dB (default per device)")
        sp.add_argument(
            "--setting",
            action="append",
            metavar="KEY=VALUE",
            help="Soapy setting, e.g. biastee=true, direct_samp=2, xb200=auto",
        )
        sp.add_argument(
            "--upconverter", default="0", help="upconverter LO, e.g. 120M for SpyVerter"
        )
        sp.add_argument("--seconds", type=float, help="stop after this long")
        sp.add_argument(
            "--ppm", type=float, default=0.0, help="frequency correction (see sdrdsp bench)"
        )

    def events(sp):
        sp.add_argument(
            "--events",
            choices=["signal", "morse"],
            help="print JSON lines on stdout: signal open/close, or decoded Morse",
        )
        sp.add_argument(
            "--threshold",
            type=float,
            help="event level in dBFS (default: --squelch, else -40)",
        )

    rx = sub.add_parser("rx", help="receive and demodulate one channel")
    hw(rx)
    rx.add_argument("mode", choices=["wbfm", "nbfm", "am"])
    rx.add_argument(
        "--center",
        help="tune here and pick freq out of the band (several channels per device). Without it a "
        "HackRF, bladeRF or SDRplay is tuned beside freq, away from its own constant",
    )
    rx.add_argument("--agc", action="store_true", help="device AGC instead of fixed gain")
    rx.add_argument("--squelch", type=float, help="squelch level in dB, e.g. -50")
    rx.add_argument("--volume", type=float, default=1.0)
    rx.add_argument(
        "--deemphasis",
        choices=["auto", "50", "75"],
        default="auto",
        help="treble of wbfm in microseconds: 50 in Europe and most of the world, 75 in most of "
        "the Americas and South Korea (default: as the country in the stations file has it)",
    )
    rx.add_argument("--out", default="audio", help="audio | wav:<path> | udp:<host>:<port> | null")
    rx.add_argument("--meter", action="store_true", help="print channel level every second")
    rx.add_argument("--heartbeat", action="store_true", help="report sample progress on stderr")
    rx.add_argument(
        "--realtime",
        action="store_true",
        help="play a recording at its real speed (default: as fast as the CPU allows)",
    )
    events(rx)
    rx.set_defaults(fn=cmd_rx)

    mu = sub.add_parser("multi", help="several receivers and channels from one TOML file")
    mu.add_argument("config")
    mu.add_argument("--shared", action="store_true", help="read one inline sdrbox channel plan")
    mu.add_argument(
        "--receiver-bias",
        action="append",
        nargs=2,
        metavar=("DEVICE", "STATE"),
        default=[],
        help="bias tee on, off or default (off unless the TOML sets it) for one "
        "driver:serial=... receiver (repeatable). An unresolved controller rule "
        "blocks receivers on that driver and node.",
    )
    mu.add_argument("--seconds", type=float)
    mu.add_argument("--meter", action="store_true")
    mu.add_argument("--heartbeat", action="store_true", help="report sample progress on stderr")
    mu.add_argument(
        "--events",
        choices=["signal", "morse"],
        help="JSON events for every channel (a channel can set events = ... itself)",
    )
    mu.add_argument(
        "--accel",
        choices=["auto", "cuda", "vulkan", "cpu", "off"],
        help=(
            "shared FFT channelizer: auto (default: a CUDA or Vulkan GPU, else the CPU"
            " from 12 channels), cuda, vulkan, cpu, off (docs/gpu.md)"
        ),
    )
    mu.set_defaults(fn=cmd_multi)

    rec = sub.add_parser("record", help="record IQ to SigMF, optionally only a narrow slice")
    hw(rec)
    rec.add_argument(
        "--channel",
        help="keep only this bandwidth around freq, e.g. 200k; a HackRF or bladeRF is then tuned"
        " beside it, where its rate leaves room",
    )
    rec.add_argument("--format", choices=["cf32_le", "ci16_le"], default="ci16_le")
    rec.add_argument("--out", help="folder (default: current)")
    rec.add_argument("--label", default="")
    rec.add_argument(
        "--events", action="store_true", help="JSON line on stdout when recording starts and ends"
    )
    rec.add_argument(
        "--meta",
        action="append",
        metavar="KEY=VALUE",
        help="extra metadata (station=, antenna=, serial=...), saved as sdrbox:KEY",
    )
    rec.set_defaults(fn=cmd_record)

    small = sub.add_parser("reduce", help="cut a recording down to one channel (smaller file)")
    small.add_argument("recording", help="a .sigmf-meta file")
    small.add_argument("out", help="output path without extension")
    small.add_argument("--width", type=parse_hz, default=120e3, help="default 120k")
    small.add_argument("--rate", type=parse_hz, default=250e3, help="at least this many S/s")
    small.add_argument(
        "--offset", type=parse_hz, default=0.0, help="Hz from the recording's centre"
    )
    small.add_argument(
        "--follow",
        type=parse_hz,
        metavar="BAUD",
        help="keep a passing satellite's offset QPSK signal of this symbol rate in the middle, "
        "e.g. 72k for Meteor-M2-4",
    )
    small.add_argument("--json", action="store_true")
    small.set_defaults(fn=cmd_reduce)

    from . import weathersignal

    made = sub.add_parser(
        "weathersignal", help="made-up signal of a weather satellite, to try the decoding"
    )
    weathersignal.add_arguments(made)
    made.set_defaults(fn=cmd_weathersignal)

    sat = sub.add_parser(
        "downlink",
        help="pictures, packets and Morse beacons of an amateur satellite in a recorded pass",
    )
    sat.add_argument("recording", help="a .sigmf-meta file")
    sat.add_argument("out", help="folder for the pictures and packets")
    sat.add_argument("--freq", type=parse_hz, help="the transmitter, e.g. 437.625M")
    sat.add_argument(
        "--mode", metavar="LIST", help="sstv, afsk, fsk, cw, separated by commas (default: all)"
    )
    sat.add_argument("--baud", type=parse_hz, default=9600, help="of fsk packets (default 9600)")
    sat.add_argument(
        "--plan", metavar="FILE", help="transmitters and Doppler shift, as sdrbox writes them"
    )
    sat.add_argument(
        "--keep-channel", action="store_true", help="keep the 48 kS/s recording of the channel"
    )
    sat.add_argument("--json", action="store_true")
    sat.set_defaults(fn=cmd_downlink)

    part("doppler", ".doppler")
    part("bearing", ".bearing")

    iq = sub.add_parser("iq", help="stream a slice of the band as ci16_le IQ to a decoder (fd:3)")
    hw(iq)
    iq.add_argument("--channel", required=True, help="output sample rate (slice width), e.g. 288k")
    iq.add_argument("--center", help="tune here and take freq out of the band (DC spike)")
    iq.add_argument("--out", default="fd:3", help="fd:<n> (default fd:3)")
    iq.add_argument("--realtime", action="store_true", help="play a recording at its real speed")
    iq.set_defaults(fn=cmd_iq)

    part("edge-iq", ".edge_iq")

    ts = sub.add_parser("testsignal", help="write a synthetic SigMF recording (no hardware)")
    ts.add_argument("base", help="output path without extension")
    ts.add_argument("--mode", choices=["wbfm", "nbfm", "am"], default="nbfm")
    ts.add_argument("--seconds", type=float, default=2.0)
    ts.add_argument("--rate", default="2.4M")
    ts.add_argument("--center", default="145.0M")
    ts.add_argument("--offset", default="250k", help="signal offset from center")
    ts.add_argument("--tone", type=float, default=1000.0)
    ts.add_argument("--snr", type=float, default=30.0)
    ts.add_argument("--morse", metavar="TEXT", help="key the carrier on and off with this text")
    ts.add_argument("--wpm", type=float, default=20.0, help="Morse speed")
    ts.add_argument(
        "--aprs", type=int, default=0, metavar="N", help="N APRS packets (AFSK1200) as the audio"
    )
    ts.add_argument(
        "--ais",
        type=int,
        default=0,
        metavar="N",
        help="N AIS position reports (GMSK) around 162 MHz instead (--rate, --snr apply)",
    )
    ts.set_defaults(fn=cmd_testsignal)

    part("bench", ".bench")
    part("perf", ".perf")
    part("cpu", ".hostcaps")
    part("volk", ".volk")
    part("accel", ".accel.cli")
    part("waterfall", ".waterfall")
    part("spectrum", ".spectrum")
    part("calibrate", ".dabcal")
    part("converter", ".converter")
    part("listen", ".listen")
    part("noisemap", ".noisemap")
    part("steady", ".steady")
    part("autotune", ".autotune")
    part("ampcheck", ".ampcheck")
    part("tdoa", ".tdoa")
    part("adsb-sync", ".mlat")
    part("invent", ".inventions.cli")
    part("weak", ".weak.cli")
    part("context", ".context.cli")
    part("prop", ".propagation.cli")
    part("rfmap", ".rfmap.cli")
    part("gps", ".gnss.cli")
    part("dmr", ".dmr.cli")
    part("tetra", ".tetra.cli")
    part("tetrapol", ".tetrapol.cli")
    part("calls", ".calls.cli")
    part("netwatch", ".netwatch")
    part("occupancy", ".occupancy")
    part("spacewx", ".spacewx")
    part("adsb", ".adsb")
    part("beacons", ".beacons")
    part("hub", ".hub.cli")
    part("gadget", ".gadgets.cli")

    tx = sub.add_parser(
        "tx-test", help="low-power CW/NBFM/APRS/playback test with ID (licensed hams)"
    )
    tx.add_argument("device", help="hackrf or bladerf, optionally hackrf:serial=...")
    tx.add_argument("freq")
    tx.add_argument("mode", choices=["cw", "nbfm", "aprs", "playback"])
    tx.add_argument(
        "--callsign", required=True, help="yours; in another country its prefix is put in front"
    )
    tx.add_argument(
        "--abroad-as", metavar="PREFIX", help="picks the prefix where two fit, e.g. W7 near Reno"
    )
    tx.add_argument(
        "--dummy-load", action="store_true", help="confirm a dummy load or filtered antenna"
    )
    tx.add_argument(
        "--gain",
        type=float,
        help="TX gain (HackRF VGA 0-47; bladeRF -35..25); default lowest useful",
    )
    tx.add_argument(
        "--allow-amp", action="store_true", help="HackRF: TX amp on (about 11 dB), from 100 MHz up"
    )
    tx.add_argument("--rate", default="2M")
    tx.add_argument(
        "--lo-offset",
        default="100k",
        help="LO sits this far below the signal (above it near a band's lower edge)",
    )
    tx.add_argument("--carrier-seconds", type=float, default=5.0)
    tx.add_argument("--clock-ppm", type=float, metavar="PPM", help=CLOCK_PPM_HELP)
    tx.add_argument("--wpm", type=float, default=18)
    tx.add_argument("--text", default="", help="cw/nbfm: sent before 'DE <call>' (default VVV)")
    tx.add_argument("--aprs-text", default="", help="aprs: the packet's info field")
    tx.add_argument("--packets", type=int, default=1, help="aprs: how many packets (1-5)")
    tx.add_argument("--file", help="playback: your own recording (x.sigmf-meta)")
    tx.add_argument(
        "--max-seconds",
        type=float,
        default=300.0,
        help="refuse anything longer, and stop by then whatever happens",
    )
    tx.add_argument(
        "--check",
        action="store_true",
        help="print the plan as JSON and exit (no radio, no GNU Radio)",
    )
    tx.add_argument(
        "--setting",
        action="append",
        metavar="KEY=VALUE",
        help="e.g. xb200=auto for bladeRF 6 m/2 m",
    )
    tx.add_argument(
        "--dry-run", metavar="BASE", help="write the baseband to SigMF instead of transmitting"
    )
    tx.add_argument(
        "--sdrbox",
        default=os.environ.get("SDRBOX_URL", "https://127.0.0.1:8080"),
        help="sdrbox that pauses nearby receive radios during the test (TX guard)",
    )
    tx.add_argument(
        "--no-guard",
        action="store_true",
        help="transmit without asking sdrbox (no receiver near the antenna)",
    )
    tx.add_argument(
        "--preview",
        action="store_true",
        help="print level, width and spectrum of the first seconds as JSON instead of transmitting",
    )
    tx.set_defaults(fn=cmd_tx_test)

    sub.add_parser("tx-bands", help="the TX band allowlist as JSON").set_defaults(fn=cmd_tx_bands)

    country = sub.add_parser(
        "country", help="amateur bands, power and visitors' rules here, or of a country"
    )
    country.add_argument("code", nargs="?", help="e.g. FR; left out: where the station stands")
    site.add_arguments(country)
    country.add_argument("--licence", help="e.g. CH-HB9 (default: the TX band file's)")
    site.add_units(country)
    country.add_argument("--json", action="store_true")
    country.set_defaults(fn=cmd_country)
    return p


def parse(argv: list[str]) -> argparse.Namespace:
    if not argv or argv[0].startswith("-"):  # --help
        return build_parser().parse_args(argv)
    parser = build_parser(argv[0])
    # What it says about a mistake lists all the commands.
    parser.error = lambda _message: build_parser().parse_args(argv)
    return parser.parse_args(argv)


def main(argv=None):
    # Before anything imports GNU Radio: VOLK's profile for this CPU (sdrdsp.volk).
    from .volk import apply_env

    apply_env()
    args = parse(sys.argv[1:] if argv is None else argv)
    # `sudo sdrdsp ...`: what it caches in /var/lib/sdrbox goes back to sdrbox.
    from .boxdirs import at_exit

    at_exit()
    out = str(getattr(args, "out", "") or "")
    if out == "fd:1" or out.startswith("fd:1:"):
        # Samples on stdout (Windows pipes): move stdout to stderr before
        # anything (radio drivers, GNU Radio) prints into the sample stream.
        from .sinks import sample_fd

        sample_fd(1)
    try:
        args.fn(args)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from exc
    except RuntimeError as exc:
        if "no match" in str(exc):
            raise SystemExit(
                f"error: {getattr(args, 'device', 'radio')} not found (plugged in? used by OpenWebRX+? "
                "try: SoapySDRUtil --find)"
            ) from exc
        if "SoapyRemote" in str(exc) and "connect FAIL" in str(exc):
            raise SystemExit(
                f"error: the computer of {getattr(args, 'device', 'the radio')} does not answer "
                "(is it on, and is soapyremote-server running there?)"
            ) from exc
        raise


if __name__ == "__main__":
    main()

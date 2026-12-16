"""Live input for the inventions: a radio, a decoder pipe or an sdrbox station.

`sdrdsp invent run NAME FILE` analyses a recording once. `sdrdsp invent live`
runs the same analysis again and again on a live stream and prints one JSON
line per update, so an experiment watches the sky (or the band) in real time:

    # IQ straight from a radio, analysed in 60 s blocks
    python3 -m sdrdsp invent live meteors airspy
    python3 -m sdrdsp invent live presence rtlsdr:serial=00000001 --freq 433.92M
    python3 -m sdrdsp invent live hydrogen file:hi.sigmf-meta     # replay, same code
    # text from a decoder: stdin, a growing log file, or an sdrbox station's feed
    rtl_433 -F json -M level | python3 -m sdrdsp invent live ism-census -
    hackrf_sweep -f 2400:2500 | python3 -m sdrdsp invent live spectrum-watch -
    python3 -m sdrdsp invent live ism-census station:ism --every 60

Receive only. Before it opens a radio it asks sdrbox (if one runs here)
whether a station holds that radio, and refuses if so: press Free in the
dashboard, or start the experiment from the receiver's menu there, which
takes the lease for it (`--leased`). While a transmission is announced to
sdrbox's TX guard on this radio or near the frequency, IQ blocks are
skipped, never captured.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ._common import rounded

DEFAULT_SDRBOX = "http://127.0.0.1:8080"
DC_OFFSET_HZ = 250_000


@dataclass(frozen=True)
class Live:
    """How one invention takes a live stream.

    kind "iq": samples from a radio, in blocks of `seconds`, brought to `rate`
    (S/s) around `freq` (Hz; None = the user must give --freq).
    kind "lines": text lines (decoder output, sweep CSV) from stdin, a file
    or an sdrbox station; the last `window` lines are analysed every update.
    kind None: not live-capable; `why` says what it needs instead.
    """

    kind: str | None
    freq: float | None = None
    rate: float | None = None
    seconds: float = 60.0
    suffix: str = ".txt"  # file name ending run() looks at (.csv / .jsonl / .txt)
    window: int = 20000
    hint: str = ""  # the usual source, shown in menus and errors
    why: str = ""


LIVE: dict[str, Live] = {
    # -- IQ from a radio ---------------------------------------------------
    "meteors": Live("iq", 143.049e6, 8000, 60, hint="GRAVES 143.050 MHz, tuned 1 kHz below"),
    "hydrogen": Live("iq", 1420.405751e6, 2.4e6, 60, hint="21 cm line, 1420.4 MHz"),
    "presence": Live("iq", None, 8000, 60, hint="any steady carrier crossing the room"),
    "navaids": Live("iq", None, 48000, 10, hint="a VOR (108-118 MHz) centred"),
    "trunk-id": Live("iq", None, 96000, 5, hint="one PMR/trunked channel centred"),
    "doppler-pass": Live("iq", None, 48000, 600, hint="a satellite beacon, one pass per block"),
    "sid": Live("iq", 23.4e3, 48000, 300, hint="a VLF transmitter (23.4 kHz DHO38)"),
    "sferics": Live("iq", 10e3, 96000, 60, hint="VLF around 10 kHz"),
    "gps-tof": Live("iq", 1575.42e6, 2.048e6, 1, hint="GPS L1, active antenna on the bias tee"),
    "echo-tof": Live("iq", 227.36e6, 2.048e6, 2, hint="a DAB+ block (12C 227.360 MHz) centred"),
    "moon-echo": Live("iq", 143.049e6, 8000, 120, hint="GRAVES 143.050 MHz, tuned 1 kHz below"),
    "faraday": Live(
        "iq", None, 48000, 600, hint="a cubesat beacon with a linear antenna, one pass"
    ),
    "radio-check": Live("iq", None, 2.5e6, 2, hint="a clean carrier off-centre (GPSDO harmonic)"),
    "talk-o-meter": Live("iq", None, 250e3, 30, hint="an FM broadcast station centred"),
    "band-music": Live("iq", None, 2.5e6, 10, hint="a 2.5 MHz slice of a busy band"),
    # -- text lines from a decoder or a sweep --------------------------------
    "ism-census": Live("lines", suffix=".jsonl", hint="rtl_433 -F json -M level"),
    "aprs": Live("lines", suffix=".txt", hint="Dire Wolf / TNC2 lines"),
    "remote-id": Live("lines", suffix=".txt", hint="hex payloads from a BLE/WiFi sniffer"),
    "trunk-stats": Live("lines", suffix=".jsonl", hint="trunk-recorder call JSON"),
    "wspr": Live("lines", suffix=".txt", window=5000, hint="wsprd ALL_WSPR.TXT lines"),
    "inmarsat": Live("lines", suffix=".jsonl", hint="EGC decoder JSON lines"),
    "wifi-census": Live("lines", suffix=".txt", hint="tshark -T fields epoch, MAC, dBm"),
    "aircraft-weather": Live("lines", suffix=".jsonl", window=2000, hint="aircraft.json snapshots"),
    "spectrum-watch": Live("lines", suffix=".csv", hint="hackrf_sweep CSV"),
    "pmr446": Live("lines", suffix=".csv", hint="rtl_power / hackrf_sweep CSV, 446.0-446.2 MHz"),
    "coax-light": Live("lines", suffix=".csv", hint="hackrf_sweep CSV over the stub"),
    "sky-bingo": Live("lines", suffix=".jsonl", window=5000, hint="aircraft.json snapshots"),
    # -- not live ---------------------------------------------------------
    "passive-radar": Live(None, why="needs two coherent channels on one clock"),
    "clocks": Live(None, why="an Allan deviation needs hours of carrier data; record, then run"),
    "crystal-tempco": Live(None, why="needs a thermometer log next to the error log"),
    "sidereal": Live(None, why="needs two or more days of drift scans"),
    "refraction": Live(None, why="needs hours of aircraft.json; use run on a folder"),
    "johnson-noise": Live(
        None, why="needs a resistor at several temperatures; record each, then run"
    ),
    "gain-linearity": Live(
        None, why="needs level steps from an attenuator; write them in a CSV, then run"
    ),
    "fuzz": Live(None, why="it makes its own inputs: sdrdsp invent run fuzz all"),
}


def plan(name: str) -> Live:
    return LIVE.get(name, Live(None, why="no live input defined"))


# -- sdrbox: leases and the TX guard ---------------------------------------


class Busy(RuntimeError):
    """The radio is held by an sdrbox station."""


def _get(url: str, path: str, opener=urllib.request.urlopen) -> dict | list | None:
    """GET from sdrbox; None when no sdrbox answers (it is optional)."""
    from ..txguard import _token

    req = urllib.request.Request(url.rstrip("/") + path)
    if tok := _token():
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with opener(req, timeout=5) as resp:
            return json.loads(resp.read().decode() or "null")
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _serial(spec_args: str) -> str | None:
    for part in spec_args.split(","):
        k, _, v = part.partition("=")
        if k.strip() == "serial":
            return v.strip()
    return None


def check_lease(kind: str, spec_args: str, status: dict | None) -> None:
    """Refuse a radio that an sdrbox station holds (status: /api/status)."""
    if not status:
        return
    serial = _serial(spec_args)
    for d in status.get("devices", []):
        if not d.get("active") or not d.get("key"):
            continue
        driver, _, dserial = str(d["key"]).partition(":")
        if driver != kind or (serial and dserial.split("@")[0] != serial):
            continue
        raise Busy(
            f"{d['name']} ({d['key']}) is held by sdrbox station {d['active']!r}; press Free "
            "for it in the dashboard, or start this experiment from the radio's menu there"
            + ("" if serial else ", or name the radio by serial (e.g. rtlsdr:serial=...)")
        )


def tx_blocks(tx: dict | None, kind: str, freq: float, guard: float | None = None) -> str | None:
    """Why a block must be skipped now (TX guard), or None (tx: /api/tx)."""
    if not tx or not tx.get("active"):
        return None
    active = tx["active"]
    margin = float(guard if guard is not None else (tx.get("guard") or {}).get("guard", 20e6))
    if active.get("device") and str(active["device"]).split(":")[0] in (kind,):
        return f"this radio is transmitting (TX guard, {active['device']})"
    if abs(float(active.get("freq", 0)) - freq) <= margin:
        return f"a transmission on {float(active['freq']) / 1e6:.3f} MHz is near (TX guard)"
    return None


# -- IQ sources --------------------------------------------------------------


def file_blocks(
    path: str, seconds: float, realtime: bool = False
) -> Iterator[tuple[np.ndarray, float, float]]:
    """A SigMF recording cut into blocks, as if it arrived live."""
    from .. import sigmf_io

    meta = sigmf_io.read_meta(path)
    rate, freq = meta["sample_rate"], meta["frequency"]
    n = max(1, int(seconds * rate))
    start = 0
    while True:
        t0 = time.monotonic()
        x = sigmf_io.read_samples(path, start, n)
        if len(x) == 0:
            return
        yield x, rate, freq
        start += len(x)
        if realtime:
            time.sleep(max(0.0, len(x) / rate - (time.monotonic() - t0)))


def radio_blocks(
    spec, freq: float, rate: float, seconds: float, hw: dict
) -> Iterator[tuple[np.ndarray, float, float]]:  # pragma: no cover - needs a radio
    """Continuous IQ from a radio (GNU Radio + SoapySDR), handed over in blocks."""
    import queue

    from gnuradio import gr

    from ..chains import Channelizer
    from ..sources import open_source

    # Zero-IF radios have a spike at the tuned frequency: tune a little off
    # and cut the channel out beside it (the Airspy has no such spike).
    narrow = bool(rate)
    tune = freq + (DC_OFFSET_HZ if narrow and spec.kind != "airspy" else 0)
    src = open_source(spec, freq=tune, **hw)
    tb = gr.top_block("sdrdsp invent live")
    last, out_rate = src.block, src.sample_rate
    if narrow and rate < src.sample_rate:
        ch = Channelizer(src.sample_rate, freq - src.center, rate, rate * 0.4)
        tb.connect(last, ch)
        last, out_rate = ch, rate
    centre = freq if last is not src.block else src.center
    n = max(1, int(seconds * out_rate))
    q: queue.Queue = queue.Queue(maxsize=4)

    class Collect(gr.sync_block):
        def __init__(self):
            gr.sync_block.__init__(self, "collect", in_sig=[np.complex64], out_sig=None)
            self.buf: list[np.ndarray] = []
            self.have = 0

        def work(self, input_items, output_items):
            x = input_items[0]
            self.buf.append(x.copy())
            self.have += len(x)
            if self.have >= n:
                whole = np.concatenate(self.buf)
                try:
                    q.put_nowait(whole[:n])
                except queue.Full:  # the analysis is slower than the radio: drop a block
                    print("invent live: analysis too slow, a block was dropped", file=sys.stderr)
                rest = whole[n:]
                self.buf, self.have = [rest], len(rest)
            return len(x)

    tb.connect(last, Collect())
    print(f"{src.description}\nlive {freq / 1e6:.6f} MHz at {out_rate:g} S/s", file=sys.stderr)
    tb.start()
    try:
        while True:
            yield q.get(), out_rate, centre
    finally:
        tb.stop()
        tb.wait()


# -- text sources --------------------------------------------------------------


def stdin_lines(stream=None) -> Iterator[str | None]:
    """Lines from stdin; None when nothing new came for a moment (lets updates run)."""
    stream = stream or sys.stdin
    q: deque = deque()
    done = threading.Event()

    def reader():
        for line in stream:
            q.append(line.rstrip("\n"))
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    while True:
        while q:
            yield q.popleft()
        if done.is_set() and not q:
            return
        yield None
        time.sleep(0.2)


def follow_lines(path: str, poll: float = 0.5, stop: Callable[[], bool] = lambda: False):
    """Lines appended to a file (like tail -f), from its start; None while idle."""
    with open(path, errors="replace") as f:
        while not stop():
            line = f.readline()
            if line:
                yield line.rstrip("\n")
                continue
            yield None
            time.sleep(poll)


def station_lines(url: str, station: str, poll: float = 5.0, opener=urllib.request.urlopen):
    """Decoded messages of an sdrbox station (/api/feed), as JSON lines."""
    seen = 0.0
    while True:
        items = _get(url, f"/api/feed?station={station}&limit=1000", opener)
        if items is None:
            raise SystemExit(f"sdrbox at {url} did not answer /api/feed")
        for m in sorted(items, key=lambda m: m.get("received", 0)):
            if m.get("received", 0) > seen:
                seen = m["received"]
                data = m.get("data")
                yield data if isinstance(data, str) else json.dumps(data)
        yield None
        time.sleep(poll)


# -- the loops ---------------------------------------------------------------


def _emit(obj: dict) -> None:
    print(json.dumps(rounded(obj), ensure_ascii=False), flush=True)


def run_iq(
    name: str,
    module,
    blocks: Iterator[tuple[np.ndarray, float, float]],
    opts: dict,
    max_blocks: int = 0,
    tx_check: Callable[[float], str | None] = lambda f: None,
    emit: Callable[[dict], None] = _emit,
) -> int:
    from .. import sigmf_io

    count = 0
    with tempfile.TemporaryDirectory(prefix="invent-live-") as tmp:
        for i, (x, rate, centre) in enumerate(blocks):
            t = time.time()
            why = tx_check(centre)
            if why:
                emit({"event": "invent", "name": name, "block": i, "state": "paused", "why": why})
                continue
            base = Path(tmp) / f"block{i % 2}"
            meta = sigmf_io.write_samples(base, x, rate, centre, description=f"{name} live")
            try:
                res = module.run(str(meta), {"t0": t - len(x) / rate, **opts})
            except Exception as exc:  # one bad block must not end a night's watch
                emit({"event": "invent", "name": name, "block": i, "error": str(exc)})
                continue
            emit(
                {
                    "event": "invent",
                    "name": name,
                    "block": i,
                    "t": t,
                    "freq": centre,
                    "rate": rate,
                    "seconds": len(x) / rate,
                    "result": res,
                }
            )
            count += 1
            if max_blocks and count >= max_blocks:
                break
    return count


def run_lines(
    name: str,
    module,
    lines: Iterator[str | None],
    opts: dict,
    every: float,
    live: Live,
    max_updates: int = 0,
    emit: Callable[[dict], None] = _emit,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    window: deque = deque(maxlen=live.window)
    fresh, updates, last = 0, 0, clock()

    def update() -> bool:
        nonlocal fresh, updates, last
        last = clock()
        if not fresh:
            return False
        with tempfile.TemporaryDirectory(prefix="invent-live-") as tmp:
            path = Path(tmp) / f"window{live.suffix}"
            path.write_text("\n".join(window) + "\n")
            try:
                res = module.run(str(path), opts)
            except Exception as exc:
                emit({"event": "invent", "name": name, "update": updates, "error": str(exc)})
                fresh = 0
                return False
        emit(
            {
                "event": "invent",
                "name": name,
                "update": updates,
                "t": time.time(),
                "lines": len(window),
                "new": fresh,
                "result": res,
            }
        )
        fresh, updates = 0, updates + 1
        return bool(max_updates and updates >= max_updates)

    for line in lines:
        if line is not None and line.strip():
            window.append(line)
            fresh += 1
        if clock() - last >= every and update():
            return updates
    update()  # the stream ended: one last answer on everything that came
    return updates


# -- command line --------------------------------------------------------------


def verbose_emit(obj: dict, out=None) -> None:
    """-v: the JSON line on stdout, and one line a person reads on stderr."""
    _emit(obj)
    out = out or sys.stderr
    n = obj.get("block", obj.get("update"))
    what = "block" if "block" in obj else "update"
    if obj.get("state") == "paused":
        print(f"{obj['name']} {what} {n}: paused, {obj.get('why')}", file=out)
        return
    if "error" in obj:
        print(f"{obj['name']} {what} {n}: failed: {obj['error']}", file=out)
        return
    res = obj.get("result") or {}
    bits = []
    for k, v in res.items():
        if isinstance(v, float):
            bits.append(f"{k}={v:.4g}")
        elif isinstance(v, bool | int):
            bits.append(f"{k}={v}")
        elif isinstance(v, list):
            bits.append(f"{k}: {len(v)}")
    took = f" ({obj['seconds']:.0f} s of IQ)" if obj.get("seconds") else ""
    print(f"{obj['name']} {what} {n}{took}: {', '.join(bits[:10]) or 'no numbers'}", file=out)


def cmd_live(args, reg: dict, opts: dict) -> int:
    from . import guide

    name = args.name
    if name not in reg:
        print(guide.unknown(name, reg), file=sys.stderr)
        return 2
    lv = plan(name)
    if lv.kind is None:
        print(f"{name} has no live input: {lv.why}.", file=sys.stderr)
        how = guide.GET.get(name)
        print(
            f"  record first{f' ({how})' if how else ''}, then: sdrdsp invent run {name} <file>",
            file=sys.stderr,
        )
        return 2
    source = args.input
    url = args.sdrbox or os.environ.get("SDRBOX_URL") or DEFAULT_SDRBOX
    module = reg[name]
    verbose = getattr(args, "verbose", False)
    emit = verbose_emit if verbose else _emit
    if lv.kind == "lines":
        if not source or source == "-":
            if sys.stdin.isatty():
                print(
                    f"{name} live reads text lines ({lv.hint}), and nothing is piped in.",
                    file=sys.stderr,
                )
                ex = [e for e in guide.examples(name) if " live " in e]
                if ex:
                    print(f"  e.g. {ex[0]}", file=sys.stderr)
                print(
                    "  or a growing log file, or station:NAME for an sdrbox station's decodes",
                    file=sys.stderr,
                )
                if hint := guide.tool_hint(name):
                    print(f"  {hint}", file=sys.stderr)
                return 2
            lines = stdin_lines()
        elif source.startswith("station:"):
            lines = station_lines(url, source.split(":", 1)[1])
        else:
            if not Path(source).exists():
                print(
                    f"{source}: no such file. {name} live follows a growing log, reads - (stdin) "
                    "or station:NAME",
                    file=sys.stderr,
                )
                return 2
            lines = follow_lines(source)
        if verbose:
            print(
                f"{name}: reading {source or 'stdin'}, an update every {args.every:g} s "
                f"over the last {lv.window} lines",
                file=sys.stderr,
            )
        run_lines(name, module, lines, opts, args.every, lv, args.updates, emit=emit)
        return 0
    # IQ
    from ..devices import parse_spec
    from ..units import parse_hz

    if not source:
        print(
            f"{name} live needs a radio (e.g. airspy, rtlsdr:serial=...) or file:<rec>",
            file=sys.stderr,
        )
        ex = [e for e in guide.examples(name) if " live " in e]
        if ex:
            print(f"  e.g. {ex[0]}", file=sys.stderr)
        print("  radios attached here: sdrdsp devices", file=sys.stderr)
        return 2
    spec = parse_spec(source)
    seconds = args.seconds or lv.seconds
    if spec.kind == "file":
        blocks = file_blocks(spec.args, seconds, realtime=args.realtime)
        tx_check = lambda f: None  # noqa: E731 - a recording cannot be hurt by TX
    else:
        freq = parse_hz(args.freq) if args.freq else lv.freq
        if freq is None:
            print(f"{name} live needs --freq: {lv.hint}", file=sys.stderr)
            for f, what in guide.FREQS.get(name, []):
                print(f"  --freq {guide._mhz(f)}   {what}", file=sys.stderr)
            return 2
        if not args.leased:
            try:
                check_lease(spec.kind, spec.args, _get(url, "/api/status"))
            except Busy as exc:
                print(f"refusing, the radio is busy: {exc}", file=sys.stderr)
                return 3
        rate = parse_hz(args.rate) if args.rate else lv.rate
        hw = {
            "gain": args.gain,
            "settings": dict(s.split("=", 1) for s in args.setting or []),
            "upconverter": parse_hz(args.upconverter) if args.upconverter else 0.0,
            "ppm": args.ppm,
        }
        if rate and rate >= 1e6:
            hw["rate"], rate = rate, None  # wideband (hydrogen): the radio's own rate
        blocks = radio_blocks(spec, freq, rate, seconds, hw)

        def tx_check(f, kind=spec.kind):
            return tx_blocks(_get(url, "/api/tx"), kind, f)

    if spec.kind == "file":
        try:
            info, warns = guide.check_input(name, spec.args)
        except guide.InputError as exc:
            print(f"cannot replay: {exc}", file=sys.stderr)
            return 2
        for w in warns:
            print(f"warning: {w}", file=sys.stderr)
        if verbose:
            print(
                f"{name}: replaying {info['seconds']:.0f} s at {info['rate']:g} S/s in "
                f"{seconds:g} s blocks",
                file=sys.stderr,
            )
    elif verbose:
        print(f"{name}: {seconds:g} s blocks; one line per block below", file=sys.stderr)
    try:
        n = run_iq(name, module, blocks, opts, args.blocks, tx_check, emit=emit)
    except ImportError as exc:  # pragma: no cover - depends on the machine
        print(
            f"cannot open the radio: {exc}. Live radio input needs GNU Radio and SoapySDR "
            "(scripts/01-install.sh); a recording works without them: file:<rec>.sigmf-meta",
            file=sys.stderr,
        )
        return 2
    except (RuntimeError, OSError) as exc:  # pragma: no cover - needs a radio
        print(
            f"cannot open the radio {source}: {exc}\n  is it plugged in and free? "
            "`sdrdsp devices` lists what is attached; the dashboard shows what holds it",
            file=sys.stderr,
        )
        return 3
    if not n:
        print(
            f"{name}: no block was analysed (a recording shorter than one {seconds:g} s block? "
            "try --seconds)",
            file=sys.stderr,
        )
    return 0 if n else 1


def add_arguments(p) -> None:
    g = p.add_argument_group("live (sdrdsp invent live NAME SOURCE)")
    g.add_argument("--freq", help="radio frequency for IQ experiments (default per experiment)")
    g.add_argument("--rate", help="analysis sample rate (default per experiment)")
    g.add_argument("--seconds", type=float, help="IQ block length (default per experiment)")
    g.add_argument("--blocks", type=int, default=0, help="stop after N IQ blocks (0: run on)")
    g.add_argument("--every", type=float, default=30.0, help="seconds between text updates")
    g.add_argument("--updates", type=int, default=0, help="stop after N text updates")
    g.add_argument("--gain", type=float, help="radio gain (dB)")
    g.add_argument("--setting", action="append", help="Soapy setting key=value (biastee=true)")
    g.add_argument("--upconverter", help="upconverter LO, e.g. 120M for a SpyVerter")
    g.add_argument("--ppm", type=float, default=0.0, help="radio clock correction")
    g.add_argument("--realtime", action="store_true", help="replay file: at its real speed")
    g.add_argument("--sdrbox", help=f"sdrbox URL for leases and TX guard ({DEFAULT_SDRBOX})")
    g.add_argument(
        "--leased", action="store_true", help="sdrbox started this and holds the radio's lease"
    )

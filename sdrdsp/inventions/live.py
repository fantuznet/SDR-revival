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

import contextlib
import json
import os
import signal
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from .. import closing
from ..devices import CLEAN_MIDDLE
from ._common import rounded

DEFAULT_SDRBOX = "https://127.0.0.1:8080"
DC_OFFSET_HZ = 250_000


@dataclass(frozen=True)
class Live:
    """How one invention takes a live stream.

    kind "iq": samples from a radio, in blocks of `seconds`, brought to `rate`
    (S/s) around `freq` (Hz; the default the radio tunes, --freq changes it).
    A rate of 1 MS/s or more is "wideband": the radio's own rate, snapped to
    one it supports; `max_samples` then caps what a block keeps (spread over
    the block), so a minute of 10 MS/s does not fill the memory. `align`
    starts blocks on wall-clock multiples of that many seconds (WSPR: 120).
    kind "lines": text lines (decoder output, sweep CSV) from stdin, a file
    or an sdrbox station; the last `window` lines are analysed every update.
    `feed` says how sdrdsp makes those lines from a radio itself:
    "direwolf" (FM audio into Dire Wolf at `freq`), "rtl_433" (a 250 kS/s IQ
    slice at `freq` into rtl_433), "sweep" (power sweep over `span`, (lo, hi,
    bin) in Hz, written as hackrf_sweep CSV), "" (no radio feed).
    kind None: not live-capable; `why` says what it needs instead.
    `radio_why`: why no SDR can feed it at all (shown in menus).
    """

    kind: str | None
    freq: float | None = None
    rate: float | None = None
    seconds: float = 60.0
    suffix: str = ".txt"  # file name ending run() looks at (.csv / .jsonl / .txt)
    window: int = 20000
    hint: str = ""  # the usual source, shown in menus and errors
    why: str = ""
    feed: str = ""
    span: tuple[float, float, float] | None = None
    align: float = 0.0
    max_samples: int = 0
    radio_why: str = ""
    text: str = ""  # an "iq" one that also reads text lines (wspr: ALL_WSPR.TXT)
    centred: bool = False  # tune right on freq: a signal or a scan as wide as the block
    by_freq: bool = False  # rate, seconds and align follow from freq (sdrdsp/known)


LIVE: dict[str, Live] = {
    # -- IQ from a radio ---------------------------------------------------
    "meteors": Live("iq", 143.049e6, 8000, 60, hint="GRAVES 143.050 MHz, tuned 1 kHz below"),
    "hydrogen": Live(
        "iq", 1420.405751e6, 2.4e6, 60, max_samples=24_000_000, hint="21 cm line, 1420.4 MHz"
    ),
    "presence": Live("iq", 433.92e6, 8000, 60, hint="any steady carrier crossing the room"),
    "navaids": Live("iq", 113.0e6, 48000, 10, hint="a VOR (108-118 MHz) centred"),
    "trunk-id": Live("iq", 446.00625e6, 96000, 5, hint="one PMR/trunked channel centred"),
    "sync-id": Live("iq", 446.10625e6, 96000, 5, hint="one digital-voice channel centred"),
    "tetra": Live(  # like dmr
        "iq",
        420e6,
        2.4e6,
        2.5,
        hint="a slice of a TETRA band (410-430 MHz civil networks)",
        centred=True,
    ),
    "dmr": Live(  # the scan takes the DC spike out itself
        "iq",
        438.8e6,
        2.4e6,
        2.5,
        hint="a slice of a DMR band (438.2-439.4 MHz amateur repeaters)",
        centred=True,
    ),
    "radiosonde": Live(
        "iq",
        403e6,
        2.4e6,
        2.5,
        hint="weather balloons, 400-406 MHz (--rate 8M or 10M sees all of it)",
        centred=True,
    ),
    "fm-stations": Live(
        "iq",
        98e6,
        2.4e6,
        3,
        hint="a slice of the FM band, 87.5-108 MHz, in Japan and Brazil from 76 MHz "
        "(--rate 10M or 20M sees more of it)",
        centred=True,
    ),
    "known-senders": Live(
        "iq",
        113e6,
        2.4e6,
        10,
        hint="VOR and ILS 108-118 MHz; also beacons, repeaters, DAB+, time senders, satellites",
        centred=True,
        by_freq=True,
    ),
    "doppler-pass": Live(
        "iq", 145.825e6, 48000, 600, hint="a satellite beacon, one pass per block"
    ),
    "sid": Live("iq", 23.4e3, 48000, 300, hint="a VLF transmitter (23.4 kHz DHO38)"),
    "sferics": Live("iq", 10e3, 96000, 60, hint="VLF around 10 kHz"),
    "clocks": Live(
        "iq", 10e6, 8000, 1800, hint="a steady carrier (GPSDO 10 MHz), half an hour per block"
    ),
    "wspr": Live(
        "iq",
        14.0956e6,
        12000,
        120,
        align=120,
        text=".txt",
        window=5000,
        hint="a WSPR dial frequency, decoded by wsprd every 2 minutes",
    ),
    "gps-tof": Live(
        "iq", 1575.42e6, 2.048e6, 1, hint="GPS L1, active antenna on the bias tee", centred=True
    ),
    "echo-tof": Live(  # the DAB block's centre carrier is empty: the DC spike lands there
        "iq", 227.36e6, 2.048e6, 2, hint="a DAB+ block (12C 227.360 MHz) centred", centred=True
    ),
    "moon-echo": Live("iq", 143.049e6, 8000, 120, hint="GRAVES 143.050 MHz, tuned 1 kHz below"),
    "faraday": Live(
        "iq", 145.9e6, 48000, 600, hint="a cubesat beacon with a linear antenna, one pass"
    ),
    "radio-check": Live(  # the DC spike and the image are what it looks for
        "iq",
        99.8e6,
        2.5e6,
        2,
        hint="a clean carrier off-centre (GPSDO harmonic at 100 MHz: --set ref=100e6)",
        centred=True,
    ),
    "talk-o-meter": Live("iq", 98e6, 250e3, 30, hint="an FM broadcast station centred"),
    "band-music": Live("iq", 98e6, 2.5e6, 10, hint="a 2.5 MHz slice of a busy band"),
    # -- text lines from a decoder or a sweep --------------------------------
    "ism-census": Live(
        "lines", 433.92e6, suffix=".jsonl", feed="rtl_433", hint="rtl_433 -F json -M level"
    ),
    "aprs": Live("lines", 144.8e6, suffix=".txt", feed="direwolf", hint="Dire Wolf / TNC2 lines"),
    "remote-id": Live(
        "lines",
        suffix=".txt",
        hint="hex payloads from a BLE/WiFi sniffer",
        radio_why="Remote ID is Bluetooth LE / WiFi frames: sdrdsp has no BLE or WiFi "
        "demodulator (and the Airspy stops at 1.8 GHz); feed it a Bluetooth adapter or "
        "WiFi card sniffer's payloads",
    ),
    "trunk-stats": Live(
        "lines",
        suffix=".jsonl",
        hint="trunk-recorder call JSON",
        radio_why="trunk-recorder follows the control channel and writes the call log "
        "(it opens an Airspy or HackRF itself through osmosdr); point live at its log",
    ),
    "inmarsat": Live(
        "lines",
        suffix=".jsonl",
        hint="EGC decoder JSON lines",
        radio_why="the Inmarsat STD-C/EGC demodulator is not packaged here; both radios "
        "reach 1.54 GHz, so record L-band IQ and decode it with an external EGC decoder",
    ),
    "wifi-census": Live(
        "lines",
        suffix=".txt",
        hint="tshark -T fields epoch, MAC, dBm",
        radio_why="WiFi frames need a WiFi card in monitor mode (tshark), not an SDR",
    ),
    "aircraft-weather": Live(
        "lines",
        suffix=".jsonl",
        window=2000,
        hint="aircraft.json snapshots",
        radio_why="reads the ADS-B decoder's aircraft.json: start Aircraft (ADS-B) on the "
        "radio, then sdrdsp invent live aircraft-weather json:<dir>/aircraft.json",
    ),
    "spectrum-watch": Live(
        "lines", suffix=".csv", feed="sweep", span=(2400e6, 2500e6, 500e3), hint="hackrf_sweep CSV"
    ),
    "pmr446": Live(
        "lines",
        suffix=".csv",
        feed="sweep",
        span=(446.0e6, 446.2e6, 3125),
        window=4000,
        hint="power sweep 446.0-446.2 MHz (rtl_power / hackrf_sweep CSV)",
    ),
    "coax-light": Live(
        "lines", suffix=".csv", feed="sweep", span=(1e6, 500e6, 100e3), hint="sweep over the stub"
    ),
    "sky-bingo": Live(
        "lines",
        suffix=".jsonl",
        window=5000,
        hint="aircraft.json snapshots",
        radio_why="reads the ADS-B decoder's aircraft.json: start Aircraft (ADS-B) on the "
        "radio, then sdrdsp invent live sky-bingo json:<dir>/aircraft.json",
    ),
    "gps-watch": Live(
        "lines",
        suffix=".jsonl",
        window=720,
        hint="aircraft.json snapshots",
        radio_why="reads the ADS-B decoder's aircraft.json: start Aircraft (ADS-B) on the "
        "radio, then sdrdsp invent live gps-watch json:<dir>/aircraft.json",
    ),
    # -- not live ---------------------------------------------------------
    "passive-radar": Live(
        None,
        why="needs two coherent channels on one clock",
        radio_why="needs two coherent receive channels on one clock; the Airspy R2 and "
        "the HackRF One each have one (a bladeRF 2.0 or two radios on one GPSDO can)",
    ),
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


def plan(name: str, country: str | None = None) -> Live:
    """How it runs live; country: with the frequency used there (local.py)."""
    from .local import adapt

    return adapt(name, LIVE.get(name, Live(None, why="no live input defined")), country)


def at(lv: Live, freq: float) -> Live:
    """The plan for one frequency, where that decides how long and how wide to listen."""
    if not lv.by_freq:
        return lv
    from ..known import look_at

    look = look_at(freq)
    return replace(
        lv, freq=freq, rate=look.rate, seconds=look.seconds, align=look.align, centred=look.centred
    )


# -- which radio can feed which invention -------------------------------------

NEAR = 0.8  # of the rate an experiment asks for is enough: an RTL-SDR has 2.4 of 2.5 MS/s
UPCONVERTER_LO = 120e6  # SpyVerter / Ham It Up, the usual HF upconverter


def _mhz(f: float) -> str:
    if f < 1e6:
        return f"{f / 1e3:g} kHz"
    return f"{f / 1e6:.6g} MHz"


def radio_ranges(
    radio, upconverter: float = 0.0, settings: dict | None = None, freq: float | None = None
) -> list:
    """RF ranges (Hz) a radio reaches, with its converter board or upconverter. `radio` is a
    driver, or a DeviceSpec: then `freq` may ask for a model that tunes lower than the rest."""
    from ..devices import DEVICES, ranges_for, rx_ranges

    driver = radio if isinstance(radio, str) else radio.kind
    lo, hi = DEVICES[driver].rx_range
    out = rx_ranges(driver, settings) if freq is None else ranges_for(radio, freq, settings)
    if upconverter > 0:
        out.append((max(1e3, lo - upconverter), max(1e3, hi - upconverter)))
    return out


def _reaches(rs: list, f: float) -> bool:
    return any(lo <= f <= hi for lo, hi in rs)


def radio_check(
    name: str,
    radio,
    upconverter: float = 0.0,
    settings: dict | None = None,
    freq: float | None = None,
    span: tuple[float, float] | None = None,
    country: str | None = None,
) -> str | None:
    """Why this radio cannot run the invention live, or None when it can.

    A hardware limit (range, channels, a decoder that does not exist here), or
    a country where there is nothing to hear, unless freq or span is given. A
    missing program is reported when the run starts. `radio`: a driver or a DeviceSpec."""
    from ..devices import DEVICES
    from .local import absent

    driver = radio if isinstance(radio, str) else radio.kind
    lv = plan(name, country)
    if driver not in DEVICES:
        return f"sdrdsp has no source for {driver}"
    if lv.radio_why:
        return lv.radio_why
    if lv.kind is None:
        return lv.why
    if lv.kind == "lines" and not lv.feed:
        return f"reads {lv.hint}, not a radio"
    if freq is None and span is None and (why := absent(name, country)):
        return why
    dev = DEVICES[driver]
    asked = freq if freq is not None else (span or lv.span or (lv.freq,))[0]
    rs = radio_ranges(radio, upconverter, settings, asked)
    reach = ", ".join(f"{_mhz(lo)}-{_mhz(hi)}" for lo, hi in rs)
    if lv.feed == "sweep" and lv.span:
        lo, hi = span or lv.span[:2]
        if not any(a <= hi and lo <= b for a, b in rs):
            return f"{_mhz(lo)}-{_mhz(hi)} is outside the {dev.label}'s range {reach}"
        return None
    f = freq if freq is not None else lv.freq
    if f is None or _reaches(rs, f):
        if lv.rate and max(dev.rates) < NEAR * lv.rate:
            return (
                f"it looks at {lv.rate / 1e6:g} MHz at once, the {dev.label} gives "
                f"{max(dev.rates) / 1e3:g} kS/s"
            )
        return None
    why = f"{_mhz(f)} is outside the {dev.label}'s range {reach}"
    if not upconverter and _reaches(radio_ranges(driver, UPCONVERTER_LO, settings), f):
        board = "a SpyVerter" if driver == "airspy" else "an HF upconverter (Ham It Up)"
        why += f"; with {board} fitted it can (declare it: upconverter: on the device)"
    return why


def pick_rate(driver: str, want: float) -> float:
    """The slowest rate the radio does well that is at least `want`."""
    from ..devices import DEVICES

    rates = sorted(DEVICES[driver].rates)
    return next((r for r in rates if r >= want), rates[-1])


# -- sdrbox: leases and the TX guard ---------------------------------------


class Busy(RuntimeError):
    """The radio is held by an sdrbox station."""


def _get(url: str, path: str, opener=None) -> dict | list | None:
    """GET from sdrbox; None when no sdrbox answers (it is optional)."""
    from ..txguard import _token, _urlopen

    req = urllib.request.Request(url.rstrip("/") + path)
    if tok := _token():
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with (opener or _urlopen)(req, timeout=5) as resp:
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
    spec,
    freq: float,
    rate: float | None,
    seconds: float,
    hw: dict,
    lv: Live | None = None,
    lost: dict | None = None,
) -> Iterator[tuple[np.ndarray, float, float]]:  # pragma: no cover - needs a radio
    """Continuous IQ from a radio (GNU Radio + SoapySDR), handed over in blocks."""
    from ..sources import open_source

    lv = lv or Live("iq")
    hw = dict(hw)
    wide = not rate
    if wide:  # the radio's own rate, one it supports (Airspy R2: 2.5 or 10 MS/s)
        hw["rate"] = pick_rate(spec.kind, float(hw.get("rate") or 0))
    elif not hw.get("rate"):  # one narrow channel: the slowest rate the radio does well
        from .feeds import NARROW_RATE

        hw["rate"] = NARROW_RATE.get(spec.kind)
    # Zero-IF radios have a spike at the tuned frequency: tune a little off
    # and cut the channel out beside it (the Airspy has no such spike). A
    # wideband block keeps the whole band, so tune a quarter of it away.
    # A spread signal as wide as the block (GPS C/A, +-1 MHz) stays centred:
    # tuned off, half of it would fall outside, and the narrow spike barely
    # matters after despreading. The DMR scan covers the band around freq and
    # removes the spike itself.
    off = 0.0
    if spec.kind not in CLEAN_MIDDLE and not lv.centred:
        off = hw["rate"] / 4 if wide else DC_OFFSET_HZ
    used = None if wide else 2 * abs(off) + rate
    src = open_source(spec, freq=freq + off, used=used, **hw)
    yield from iq_blocks(src, freq, rate, seconds, lv.max_samples, lv.align, lost=lost)


def iq_blocks(
    src,
    freq: float,
    rate: float | None,
    seconds: float,
    max_samples: int = 0,
    align: float = 0.0,
    drop: bool = True,
    clock: Callable[[], float] = time.time,
    name: str = "invent live",
    lost: dict | None = None,
    waiting: int = 4,
) -> Iterator[tuple[np.ndarray, float, float]]:
    """Blocks of IQ from an open source (sources.SourceInfo): a radio, or in
    tests a SigMF file played through the very same channelizer and collector.

    rate None: the source's own rate (wideband); else `freq` is cut out and
    brought to `rate`. max_samples: keep at most this many per block, spread
    evenly over it. align: start the first block on a multiple of `align`
    seconds of wall-clock time. drop: leave a block out when the analysis is
    slower than the radio (live), else wait (a recording). lost: filled with
    what the radio lost so far (streamloss.Loss.counts), and with the number of
    `blocks_left_out`. waiting: so many blocks are kept for a slow moment."""
    import queue

    from gnuradio import gr

    from ..chains import Channelizer
    from ..sources import watch_losses

    tb = gr.top_block(f"sdrdsp {name}")
    watch = watch_losses(tb, src)
    lost = {} if lost is None else lost
    if drop:
        lost["blocks_left_out"] = 0
    last, out_rate = src.block, src.sample_rate
    if rate and (rate < src.sample_rate or abs(freq - src.center) > 1):
        ch = Channelizer(src.sample_rate, freq - src.center, rate, rate * 0.4)
        tb.connect(last, ch)
        last, out_rate = ch, rate
    centre = freq if last is not src.block else src.center
    n = max(1, int(seconds * out_rate))
    keep = min(n, max_samples) if max_samples else n
    q: queue.Queue = queue.Queue(maxsize=waiting)
    end = object()

    class Collect(gr.sync_block):
        def __init__(self):
            gr.sync_block.__init__(self, "collect", in_sig=[np.complex64], out_sig=None)
            self.buf: list[np.ndarray] = []
            self.seen = 0  # samples of this block that went by
            self.kept = 0
            self.skip = -1  # samples to drop before the first block (align)
            self.look = self.tell = 0.0  # when to look for lost samples, and tell, again

        def work(self, input_items, output_items):
            x = input_items[0]
            took = len(x)
            if watch and (now := time.monotonic()) >= self.look:
                self.look = now + 0.1
                watch.tick(tell=now >= self.tell)
                if now >= self.tell:
                    self.tell = now + 1.0
                lost.update(watch.loss.counts())
            if self.skip < 0:
                self.skip = int(((align - clock() % align) % align) * out_rate) if align else 0
            if self.skip:
                cut = min(self.skip, len(x))
                self.skip -= cut
                x = x[cut:]
            while len(x):
                room = n - self.seen
                part, x = x[:room], x[room:]
                self.seen += len(part)
                want = keep * self.seen // n - self.kept  # spread over the block
                if want > 0:
                    self.buf.append(part[:want].copy())
                    self.kept += min(want, len(part))
                if self.seen >= n:
                    whole = np.concatenate(self.buf) if self.buf else np.zeros(0, np.complex64)
                    self.buf, self.seen, self.kept = [], 0, 0
                    if drop:
                        try:
                            q.put_nowait(whole)
                        except queue.Full:  # the analysis is slower than the radio
                            lost["blocks_left_out"] += 1
                            print(
                                f"{name}: analysis too slow, a block was left out "
                                f"({lost['blocks_left_out']} so far)",
                                file=sys.stderr,
                            )
                    else:
                        q.put(whole)
            return took

    sink = Collect()  # kept referenced: a collected Python block crashes the flowgraph
    tb.connect(last, sink)
    print(f"{src.description}\nlive {freq / 1e6:.6f} MHz at {out_rate:g} S/s", file=sys.stderr)
    tb.start()

    ended = threading.Event()

    def finish():  # a recording ends; a radio runs until stopped
        try:
            tb.wait()  # here alone: two threads waiting for it may hang on Windows (#421)
        finally:
            ended.set()
        if sink.buf and sink.seen >= n // 2:  # the filters' delay ate the last few samples
            q.put(np.concatenate(sink.buf))
        q.put(end)

    threading.Thread(target=finish, daemon=True).start()
    try:
        while True:
            x = q.get()
            if x is end:
                return
            yield x, out_rate, centre  # with max_samples: pieces of the block, true rate
    finally:
        with closing.limited():
            tb.stop()
            running = True
            while running:
                running = not ended.wait(0.05)
                while not q.empty():  # the flowgraph may wait for a place in the queue
                    q.get_nowait()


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


def station_lines(url: str, station: str, poll: float = 5.0, opener=None):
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


@contextlib.contextmanager
def cleans_up() -> Iterator[None]:
    """A job that is stopped removes its files and closes its radio.

    sdrbox stops a job with SIGTERM, on Windows with Ctrl-Break. Python then ends
    without any of that, and the last block of samples, up to 150 MB, stays in the
    temporary folder. On Debian 13 that folder is memory.
    """
    names = [n for n in ("SIGTERM", "SIGBREAK") if hasattr(signal, n)]
    if threading.current_thread() is not threading.main_thread():
        names = []  # only the main thread may choose what a signal does

    def stop(*_) -> None:
        for name in names:  # a second one must not cut the cleaning short
            signal.signal(getattr(signal, name), signal.SIG_IGN)
        raise SystemExit(143)

    before = {name: signal.signal(getattr(signal, name), stop) for name in names}
    try:
        yield
    finally:
        for name, handler in before.items():
            signal.signal(getattr(signal, name), handler)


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
    lost: dict | None = None,
) -> int:
    """lost: what is missing since the start, told with every update (iq_blocks)."""
    from .. import sigmf_io

    def tell(block: int, **more) -> None:
        emit({"event": "invent", "name": name, "block": block, **(lost or {}), **more})

    count = 0
    memory: dict = {}  # what an experiment keeps from block to block
    decodes = getattr(module, "decodes", None)
    with tempfile.TemporaryDirectory(prefix="invent-live-") as tmp:
        for i, (x, rate, centre) in enumerate(blocks):
            t = time.time()
            why = tx_check(centre)
            if why:
                tell(i, state="paused", why=why)
                continue
            base = Path(tmp) / f"block{i % 2}"
            meta = sigmf_io.write_samples(base, x, rate, centre, description=f"{name} live")
            try:
                res = module.run(str(meta), {"t0": t - len(x) / rate, **opts, "memory": memory})
            except Exception as exc:  # one bad block must not end a night's watch
                tell(i, error=str(exc))
                continue
            tell(i, t=t, freq=centre, rate=rate, seconds=len(x) / rate, result=res)
            for line in decodes(res) if decodes else ():
                emit(line)  # a message of its own: the store, the map and the feed read it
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
    if obj.get("event") != "invent":
        return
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
    if obj.get("blocks_left_out"):
        took += f" ({obj['blocks_left_out']} blocks left out so far, the analysis is too slow)"
    print(f"{obj['name']} {what} {n}{took}: {', '.join(bits[:10]) or 'no numbers'}", file=out)


def json_lines(path: str, poll: float = 5.0, stop: Callable[[], bool] = lambda: False):
    """A JSON file a decoder rewrites (readsb's aircraft.json), one line per new version."""
    last = None
    while not stop():
        try:
            st = os.stat(path)
            key = (st.st_mtime_ns, st.st_size)
            if key != last:
                last = key
                with open(path, errors="replace") as f:
                    yield json.dumps(json.load(f), separators=(",", ":"))
        except (OSError, ValueError):
            pass
        yield None
        time.sleep(poll)


def _spec_or_none(source: str | None):
    """The radio or file: spec a source names, or None for text sources."""
    from ..devices import parse_spec

    if not source or source == "-" or source.startswith(("station:", "json:")):
        return None
    try:
        return parse_spec(source)
    except ValueError:
        return None


def _hw(args) -> dict:
    from ..units import parse_hz

    return {
        "gain": args.gain,
        "settings": dict(s.split("=", 1) for s in args.setting or []),
        "upconverter": parse_hz(args.upconverter) if args.upconverter else 0.0,
        "ppm": args.ppm,
    }


def _lease_ok(spec, args, url: str) -> bool:
    if args.leased or spec.kind == "file":
        return True
    try:
        check_lease(spec.kind, spec.args, _get(url, "/api/status"))
    except Busy as exc:
        print(f"refusing, the radio is busy: {exc}", file=sys.stderr)
        return False
    return True


def _country(args) -> str | None:
    """--country, else the one the box's settings name (localbands.here)."""
    from ..localbands import here

    return here(getattr(args, "country", None))


def _cannot(name: str, spec, why: str) -> int:
    from . import guide

    print(f"{name} cannot run live on {spec}: {why}.", file=sys.stderr)
    how = guide.GET.get(name)
    if how:
        print(f"  input it takes instead: {how}", file=sys.stderr)
    return 2


def _say_where(name: str, lv: Live, country: str | None) -> None:
    """One line when the country changed what is listened to, or nobody knows."""
    from . import local

    if (usual := plan(name).freq) != lv.freq and lv.freq:
        print(
            f"{name}: {_mhz(lv.freq)} in {local.place(country)} (Europe: {_mhz(usual or 0)}); "
            "--freq for another",
            file=sys.stderr,
        )
    if note := local.doubt(name, country):
        print(f"{name}: {note}", file=sys.stderr)


def _text_lines(name: str, lv: Live, source: str | None, url: str):
    """Lines from stdin, a growing log, a JSON file or an sdrbox station; or an exit code."""
    from . import guide

    if not source or source == "-":
        if sys.stdin.isatty():
            print(
                f"{name} live reads text lines ({lv.hint}), and nothing is piped in.",
                file=sys.stderr,
            )
            ex = [e for e in guide.examples(name) if " live " in e]
            if ex:
                print(f"  e.g. {ex[0]}", file=sys.stderr)
            if lv.feed:
                print(
                    f"  or a radio: sdrdsp invent live {name} airspy (or hackrf)", file=sys.stderr
                )
            print(
                "  or a growing log file, or station:NAME for an sdrbox station's decodes",
                file=sys.stderr,
            )
            if hint := guide.tool_hint(name):
                print(f"  {hint}", file=sys.stderr)
            return 2
        return stdin_lines()
    if source.startswith("station:"):
        return station_lines(url, source.split(":", 1)[1])
    if source.startswith("json:"):
        path = source.split(":", 1)[1]
        if not Path(path).exists():
            print(f"{path}: no such file (is the decoder running?)", file=sys.stderr)
            return 2
        return json_lines(path)
    if not Path(source).exists():
        print(
            f"{source}: no such file or radio. {name} live follows a growing log, reads - "
            "(stdin), station:NAME, json:FILE"
            + (
                ", or a radio (airspy, airspyhf, hackrf, rtlsdr, bladerf, sdrplay)"
                if lv.feed
                else ""
            ),
            file=sys.stderr,
        )
        return 2
    return follow_lines(source)


def _feed_lines(name: str, lv: Live, spec, args, hw: dict):
    """Lines a radio (or a recording) makes through the invention's feed."""
    from ..units import parse_hz
    from . import feeds

    if lv.feed == "sweep":
        lo, hi, bin_hz = lv.span or (0.0, 0.0, 0.0)
        if args.span:
            a, _, b = args.span.partition(":")
            lo, hi = parse_hz(a), parse_hz(b)
        return feeds.sweep_lines(spec, lo, hi, bin_hz, hw)
    freq = parse_hz(args.freq) if args.freq else lv.freq
    work = Path(tempfile.mkdtemp(prefix="invent-feed-"))
    cmd = feeds.pipe_command(lv.feed, str(spec), spec.kind, float(freq), hw, work)
    pipe = feeds.Pipe(cmd)
    return pipe.lines(), pipe


def cmd_live(args, reg: dict, opts: dict) -> int:
    from . import guide

    name = args.name
    if name not in reg:
        print(guide.unknown(name, reg), file=sys.stderr)
        return 2
    try:
        country = _country(args)
    except ValueError as exc:
        print(f"--country: {exc}", file=sys.stderr)
        return 2
    lv = plan(name, country)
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
    spec = _spec_or_none(source)
    if spec is not None and spec.kind != "file":
        from ..units import parse_hz
        from .local import absent

        hw = _hw(args)
        freq = parse_hz(args.freq) if args.freq else None
        span = None
        if getattr(args, "span", None):
            a, _, b = args.span.partition(":")
            span = (parse_hz(a), parse_hz(b))
        why = radio_check(name, spec, hw["upconverter"], hw["settings"], freq, span, country)
        if why and why == absent(name, country):
            print(f"{name}: {why}.", file=sys.stderr)
            return 2
        if why:
            return _cannot(name, spec, why)
        if freq is None and span is None:
            _say_where(name, lv, country)
    text = lv.kind == "lines" or (lv.text and spec is None)
    if text:
        if lv.kind != "lines":  # an IQ one fed its decoder's text (wspr: ALL_WSPR.TXT)
            lv = replace(lv, kind="lines", suffix=lv.text)
        pipe = None
        if spec is not None:
            if not lv.feed:
                return _cannot(name, spec, lv.radio_why or f"it reads {lv.hint}, not a radio")
            if not _lease_ok(spec, args, url):
                return 3
            from .feeds import FeedError

            try:
                lines, pipe = _feed_lines(name, lv, spec, args, _hw(args))
            except FeedError as exc:
                print(f"{name}: {exc}", file=sys.stderr)
                return 2
        else:
            lines = _text_lines(name, lv, source, url)
            if isinstance(lines, int):
                return lines
        if verbose:
            print(
                f"{name}: reading {source or 'stdin'}"
                + (f" through {lv.feed}" if pipe or (spec and lv.feed) else "")
                + f", an update every {args.every:g} s over the last {lv.window} lines",
                file=sys.stderr,
            )
        try:
            with cleans_up():
                run_lines(name, module, lines, opts, args.every, lv, args.updates, emit=emit)
        finally:
            if pipe is not None:
                pipe.stop()
        code = pipe.proc.returncode if pipe is not None else 0
        if code and code > 0:
            print(f"{name}: the {lv.feed} feed stopped with exit code {code}", file=sys.stderr)
            return 1
        return 0
    # IQ
    from ..units import parse_hz

    if spec is None:
        print(
            f"{name} live needs a radio (e.g. airspy, hackrf, rtlsdr:serial=...) or file:<rec>",
            file=sys.stderr,
        )
        ex = [e for e in guide.examples(name) if " live " in e]
        if ex:
            print(f"  e.g. {ex[0]}", file=sys.stderr)
        print("  radios attached here: sdrdsp devices", file=sys.stderr)
        return 2
    lost: dict = {}
    if lv.by_freq:  # what is there decides how to listen
        from .. import sigmf_io

        try:
            hz = parse_hz(args.freq) if args.freq else lv.freq
            if spec.kind == "file":
                hz = float(sigmf_io.read_meta(spec.args)["frequency"])
            lv = at(lv, hz)
        except (ValueError, OSError) as exc:
            print(f"{name}: {exc}", file=sys.stderr)
            return 2
    seconds = args.seconds or lv.seconds
    if spec.kind == "file":
        blocks = file_blocks(spec.args, seconds, realtime=args.realtime)
        tx_check = lambda f: None  # noqa: E731 - a recording cannot be hurt by TX
    else:
        freq = parse_hz(args.freq) if args.freq else lv.freq
        if freq is None:
            print(f"{name} live needs --freq: {lv.hint}", file=sys.stderr)
            for f, what in guide.freqs(name, country):
                print(f"  --freq {guide._mhz(f)}   {what}", file=sys.stderr)
            return 2
        if not _lease_ok(spec, args, url):
            return 3
        rate = parse_hz(args.rate) if args.rate else lv.rate
        hw = _hw(args)
        if rate and rate >= 1e6:
            hw["rate"], rate = rate, None  # wideband (hydrogen): the radio's own rate
        blocks = radio_blocks(spec, freq, rate, seconds, hw, lv, lost)

        def tx_check(f, kind=spec.kind):
            return tx_blocks(_get(url, "/api/tx"), kind, f)

    if spec.kind == "file":
        try:
            info, warns = guide.check_input(name, spec.args, country)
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
        with cleans_up():
            n = run_iq(name, module, blocks, opts, args.blocks, tx_check, emit=emit, lost=lost)
    except ImportError as exc:  # pragma: no cover - depends on the machine
        print(
            f"cannot open the radio: {exc}. Live radio input needs GNU Radio and SoapySDR "
            "(scripts/01-install.sh); a recording works without them: file:<rec>.sigmf-meta",
            file=sys.stderr,
        )
        return 2
    except (RuntimeError, OSError, ValueError) as exc:  # pragma: no cover - needs a radio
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
    g.add_argument(
        "--country",
        metavar="CODE",
        help="ISO code whose frequencies count, also for list, show and live-list (default: "
        "regions:, the position or licence: in the stations file, else Europe)",
    )
    g.add_argument("--rate", help="analysis sample rate (default per experiment)")
    g.add_argument("--seconds", type=float, help="IQ block length (default per experiment)")
    g.add_argument("--blocks", type=int, default=0, help="stop after N IQ blocks (0: run on)")
    g.add_argument("--every", type=float, default=30.0, help="seconds between text updates")
    g.add_argument("--updates", type=int, default=0, help="stop after N text updates")
    g.add_argument("--gain", type=float, help="radio gain (dB)")
    g.add_argument("--setting", action="append", help="Soapy setting key=value (biastee=true)")
    g.add_argument("--upconverter", help="upconverter LO, e.g. 120M for a SpyVerter")
    g.add_argument("--span", help="sweep feeds: LOW:HIGH instead of the default, e.g. 863M:870M")
    g.add_argument("--ppm", type=float, default=0.0, help="radio clock correction")
    g.add_argument("--realtime", action="store_true", help="replay file: at its real speed")
    g.add_argument("--sdrbox", help=f"sdrbox URL for leases and TX guard ({DEFAULT_SDRBOX})")
    g.add_argument(
        "--leased", action="store_true", help="sdrbox started this and holds the radio's lease"
    )

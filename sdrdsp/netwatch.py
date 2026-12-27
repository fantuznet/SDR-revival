"""Watch DMR, TETRA and TETRAPOL networks on more than one band slice with one radio.

`sdrdsp invent live tetra` keeps a radio on one slice and reads one system. A
network is wider than that: its cells, sites and traffic channels are spread
over several slices, and DMR and TETRA share bands. This job reads the systems
you name from the same samples and moves between slices, so several radios
can divide a network between them (sdrbox plans who takes what):

    python3 -m sdrdsp netwatch hackrf --slice tetra:420M
    python3 -m sdrdsp netwatch rtlsdr --slice tetra:424M --slice dmr:438.8M
    python3 -m sdrdsp netwatch airspy --slice tetra+dmr:460M --search tetra+dmr:452M \\
        --search tetra+dmr:454M --dwell 10
    python3 -m sdrdsp netwatch airspy --slice tetrapol:391M --slice tetrapol:393M   # Polycom, INPT
    python3 -m sdrdsp netwatch sim --slice tetra:420.4M --rounds 1    # made-up networks
    python3 -m sdrdsp netwatch demo                                   # self-test

A round visits every --slice and then one --search slice, the next one each
time, for --dwell seconds each. Each block of 2.5 s goes to the decoders of
that slice (sdrdsp.tetra, sdrdsp.dmr, sdrdsp.tetrapol) and gives one JSON line per
system. For TETRA and DMR it is the line that `invent live` prints, so the
dashboard's TETRA and DMR panels show it too. A block that adds nothing new is not printed more than twice a
minute, or a week on several radios would fill the message store. The next line
says how many blocks it stands for, when the silent ones were, and how full the
TETRA and TETRAPOL carriers were in all of them, so that a load over hours can be
worked out.

A TETRA main carrier says its own frequency, which gives the radio's error. So do two
or more trunked DMR sites in one slice, which stand on multiples of 12.5 kHz, and TETRAPOL
carriers, on multiples of 5 kHz. The DMR and TETRAPOL channels of the same radio are
corrected with it, so that several radios agree on where a channel is.

Receive only, and only what networks broadcast about themselves: no voice, no
messages, no radio or talkgroup numbers, no decryption.

A HackRF is read at 8 MS/s and brought down to 4 here. At 4 MS/s its own filter
lets strong stations beside the slice fold in, 4 MHz away from where they are.

Budgets: MAX_SLICES slices of each sort, MAX_RATE, blocks of BLOCK_S seconds,
at most three of them in memory. A radio that captures faster than the
computer decodes waits, and its samples are thrown away meanwhile.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import statistics
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import streamloss
from .units import parse_hz

SYSTEMS = ("tetra", "dmr", "tetrapol")
CARRIERS = ("tetra", "tetrapol")  # these list carriers, with the share of each that is in use
BLOCK_S = 2.5
SETTLE_S = 0.1  # thrown away after tuning: old samples are still on their way
MAX_RATE = 10e6
WANTED_RATE = 2.4e6
HACKRF_FILTER_HZ = 3.5e6  # at twice the rate: flat over the part of a slice that counts
NARROW_FILTER = 0.625  # of a rate somebody chose: keeps out more, the edges get 5 dB weaker
MAX_SLICES = 64
DWELL_S = (BLOCK_S, 3600.0)
NO_SAMPLES_S = 5.0  # a radio that sends nothing for this long is gone
QUIET_S = 30.0  # a block with nothing new is still printed this often
MAX_SILENT = 64  # blocks before a line whose times it tells
SAME_VISIT_S = 0.5  # blocks this close to each other are one stretch
FRESH_S = 60.0  # a fact is new again after this long
ERROR_VALID_S = 1800.0  # the radio's error counts this long after it was measured
# Trunked DMR sites and TETRAPOL carriers stand on multiples of this. TETRAPOL networks on steps
# of 12.5 kHz do not, and tell nothing.
GRID_HZ = {"dmr": 12_500, "tetrapol": 5_000}
GRID_AGREE_PPM = 0.3  # those of one network are off by the same, to 0.12 on real DMR sites
GRID_MAX_PPM = 3.0  # a radio further off could just as well hear the channel beside
ERROR_STEP_PPM = 1.0  # a warm radio moves less than this while the last error counts
FACTS_MAX = 5000


class WatchError(ValueError):
    pass


@dataclass(frozen=True)
class Slice:
    """One tuning and the systems to look for there, written tetra+dmr:460M."""

    systems: tuple[str, ...]
    hz: float

    @classmethod
    def parse(cls, text: str) -> Slice:
        names, sep, freq = str(text).partition(":")
        systems = tuple(s for s in SYSTEMS if s in names.split("+"))
        if not sep or len(systems) != len(names.split("+")):
            raise WatchError(f"bad slice {text!r}: write tetra:420M, dmr:438.8M or tetra+dmr:460M")
        try:
            hz = parse_hz(freq)
        except ValueError:
            raise WatchError(f"bad frequency in slice {text!r}") from None
        if not 30e6 <= hz <= 1e9:
            raise WatchError(f"slice {text!r}: these networks live between 30 MHz and 1 GHz")
        return cls(systems, hz)

    def __str__(self) -> str:
        return f"{'+'.join(self.systems)}:{self.hz / 1e6:.10g}M"


def visits(
    slices: list[Slice], search: list[Slice], dwell: float, rounds: int = 0
) -> Iterator[tuple[Slice, bool]]:
    """(slice, searching) for every block to take, round after round."""
    blocks = max(1, round(dwell / BLOCK_S))
    done, at = 0, 0
    while not rounds or done < rounds:
        for s in slices:
            yield from [(s, False)] * blocks
        if search:
            yield from [(search[at % len(search)], True)] * blocks
            at += 1
        done += 1


# -- radios: .rate, tune(hz), read(n), skip(n), close() -------------------------------


# A filter that halves the rate: flat to 0.4 of the new rate, 43 dB down from 0.6 on. Every
# second tap is 0 but the middle one, and it is the same from both ends: 8 products a sample.
# scipy.signal.firwin(31, 0.5, window=("kaiser", 5.0))
HALF_SIDE = (-0.00078, 0.00294, -0.0072, 0.01468, -0.02725, 0.04936, -0.09697, 0.3152)
HALF_MORE = 30  # samples it needs beyond two for each that comes out
HALF_STEP = 1 << 15  # samples at a time: they stay in the processor's cache


def halve(raw: np.ndarray) -> np.ndarray:
    """Every second sample of `raw`, without what would fold in. 2 n + HALF_MORE give n."""
    n = (len(raw) - HALF_MORE) // 2
    even, half = raw[::2].copy(), len(HALF_SIDE)
    out = raw[2 * half - 1 : 2 * (half + n) - 1 : 2] * np.float32(1 - 2 * sum(HALF_SIDE))
    pair = np.empty(n, np.complex64)
    for k, tap in enumerate(HALF_SIDE):
        other = 2 * half - 1 - k
        np.add(even[k : k + n], even[other : other + n], out=pair)
        pair *= np.float32(tap)
        out += pair
    return out


class SoapyRadio:
    """A radio through SoapySDR, tuned again and again."""

    def __init__(self, spec, first_hz: float, hw: dict, soapy=None):
        if soapy is None:  # pragma: no cover - needs a radio
            import SoapySDR as soapy

        from . import gainenv
        from .devices import DEVICES, airspy_native_rate, check_tuning, driver_settings
        from .inventions.live import pick_rate
        from .spectrum import confirm_rate

        # Of the blocks that are decoded. Without the clock: this radio is tuned
        # again and again, and what comes meanwhile is thrown away.
        self.loss = streamloss.Loss()
        self.teller = streamloss.Teller(self.loss)
        self.kind, self.up = spec.kind, float(hw.get("upconverter") or 0)
        self.stopping = threading.Event()  # set: reading ends at once, samples missing
        self.settings = driver_settings({**DEVICES[spec.kind].settings, **hw["settings"]})
        self.rx = rx = soapy.SOAPY_SDR_RX
        rate = chosen = float(hw.get("rate") or 0)
        self.dev = dev = soapy.Device(spec.soapy_args())
        if spec.kind == "airspy":  # an R2 and a Mini differ
            rate = airspy_native_rate(dev, rx, rate or None)
        self.rate = rate = rate or pick_rate(spec.kind, WANTED_RATE)
        if rate > MAX_RATE:
            raise WatchError(f"at most {MAX_RATE / 1e6:g} MS/s")
        check_tuning(spec.kind, first_hz + self.up, rate, self.settings)
        for key, value in self.settings.items():
            dev.writeSetting(key, str(value))
        self.times = 2 if spec.kind == "hackrf" and not chosen else 1
        dev.setSampleRate(rx, 0, rate * self.times)
        confirm_rate(dev, rx, rate * self.times)
        if spec.kind == "hackrf":
            narrow = HACKRF_FILTER_HZ if self.times > 1 else NARROW_FILTER * rate
            dev.setBandwidth(rx, 0, narrow)
        self.ppm = float(hw.get("ppm") or 0) if dev.hasFrequencyCorrection(rx, 0) else 0.0
        self.tune(first_hz)
        if dev.hasGainMode(rx, 0):
            dev.setGainMode(rx, 0, False)
        gain = DEVICES[spec.kind].default_gain if hw.get("gain") is None else float(hw["gain"])
        gainenv.set_overall(
            spec.kind,
            gain,
            lambda db: dev.setGain(rx, 0, db),
            lambda name, db: dev.setGain(rx, 0, name, db),
            known=lambda: dev.listGains(rx, 0),
        )
        self.stream = dev.setupStream(rx, soapy.SOAPY_SDR_CF32)
        dev.activateStream(self.stream)
        self.description = f"{DEVICES[spec.kind].label}, {rate / 1e6:g} MS/s, gain {gain:g}"

    def tune(self, hz: float) -> None:
        from .devices import bypass_unused_xb200, check_tuning

        check_tuning(self.kind, hz + self.up, self.rate, self.settings)
        bypass_unused_xb200(self.dev, self.kind, hz + self.up, self.settings)
        self.dev.setFrequency(self.rx, 0, hz + self.up)
        if self.ppm:  # an RTL-SDR's driver sets it back to 0 each time
            self.dev.setFrequencyCorrection(self.rx, 0, self.ppm)

    def _fill(self, out: np.ndarray, wanted: bool = True) -> None:
        got, last = 0, time.monotonic()
        while got < len(out) and not self.stopping.is_set():
            part = out[got : got + (1 << 16)]
            sr = self.dev.readStream(self.stream, [part], len(part), timeoutUs=500_000)
            if sr.ret > 0:
                got, last = got + sr.ret, time.monotonic()
            elif time.monotonic() - last > NO_SAMPLES_S:
                raise WatchError("the radio sends no samples")
            if wanted and streamloss.told(sr):
                self.loss.overflow(time.monotonic())
        if wanted:
            self.teller.tell()

    def read(self, n: int) -> np.ndarray:
        x = np.empty(n, np.complex64)
        if self.times == 1:
            self._fill(x)
            return x
        raw = np.empty(2 * HALF_STEP + HALF_MORE, np.complex64)
        self._fill(raw[:HALF_MORE])
        for at in range(0, n, HALF_STEP):
            two = 2 * min(HALF_STEP, n - at)
            self._fill(raw[HALF_MORE : HALF_MORE + two])
            x[at : at + HALF_STEP] = halve(raw[: HALF_MORE + two])
            raw[:HALF_MORE] = raw[two : two + HALF_MORE].copy()
        return x

    def skip(self, n: int) -> None:
        """Take samples off the radio and forget them."""
        spare = np.empty(1 << 16, np.complex64)
        n *= self.times
        while n > 0:
            self._fill(spare[: min(n, len(spare))], wanted=False)
            n -= len(spare)

    def close(self) -> None:
        self.dev.deactivateStream(self.stream)
        self.dev.closeStream(self.stream)


class Captures:
    """Blocks from a radio, taken in a thread while the last one is decoded."""

    def __init__(self, radio, plan: Iterable[tuple[Slice, bool]]):
        self.radio, self.plan = radio, plan
        self.ready: queue.Queue = queue.Queue(maxsize=1)
        self.stopping = getattr(radio, "stopping", None) or threading.Event()
        self.thread = threading.Thread(target=self._run, name="netwatch capture", daemon=True)

    def _hand_over(self, item) -> None:
        """Wait for the decoders without letting the driver's buffers fill up."""
        while not self.stopping.is_set():
            try:
                self.ready.put_nowait(item)
                return
            except queue.Full:
                self.radio.skip(1 << 16)

    def _capture(self) -> None:
        at = None
        for s, searching in self.plan:
            if self.stopping.is_set():
                return
            if s.hz != at:
                self.radio.tune(s.hz)
                self.radio.skip(int(SETTLE_S * self.radio.rate))
                at = s.hz
            x = self.radio.read(int(BLOCK_S * self.radio.rate))
            self._hand_over((s, searching, x, time.time()))

    def _run(self) -> None:
        end: object = None
        try:
            self._capture()
        except Exception as exc:  # the main thread reports it and ends the job
            end = exc
        while not self.stopping.is_set():
            with contextlib.suppress(queue.Full):
                self.ready.put(end, timeout=0.2)
                break

    def __iter__(self) -> Iterator[tuple[Slice, bool, np.ndarray, float]]:
        self.thread.start()
        try:
            while isinstance(item := self.ready.get(), tuple):
                yield item
            if item is not None:
                raise item
        finally:
            self.stopping.set()
            self.thread.join(timeout=NO_SAMPLES_S + 1)
            self.radio.close()


# -- what is worth a line ------------------------------------------------------------


def facts(system: str, result: dict) -> set[tuple]:
    """What a result says that a later one may repeat."""
    out: set[tuple] = set()
    if system == "tetra":
        for c in result["carriers"]:
            if not c.get("tetra"):
                continue
            at = round(c["frequency_hz"] / 6250)
            out.add((at, c["network"], c["location_area"], c["cell_hz"], c["encryption"]))
            if c["security"]:
                out.add((at, c["security"]))
            out |= {(at, "near", n["main_carrier_hz"], n["load"]) for n in c["neighbours"]}
            out |= {(at, "granted", g["carrier_hz"]) for g in c["granted"]}
        return out
    if system == "tetrapol":
        for c in result["carriers"]:
            at = round(c["frequency_hz"] / 5000)
            code = c.get("scrambling_code")  # none: it repeats a frame that nobody can read
            out.add((at, c.get("kind"), c.get("network"), c.get("site"), code))
            out |= {(at, "near", n) for n in c.get("neighbours", ())}
            out |= {(at, "own", number) for number, *_ in c.get("own", ())}
            out |= {
                (at, "granted", number, closed > 0, clear > 0)
                for number, _, _, closed, clear in c.get("granted", ())
            }
        return out
    for c in result["channels"]:
        at = round(c["frequency_hz"] / 6250)
        site = tuple((c["system"] or {}).values())
        out.add((at, c["type"], c["colour_code"], c["trunking"], site, c["encryption"]))
        out |= {(at, "maker", maker) for maker in c["makers"]}
        out |= {(at, "near", n["net"], n["site"]) for n in c.get("neighbours", [])}
        out |= {(at, "plan", p["channel"]) for p in c.get("channel_plan", [])}
        out |= {(at, "granted", g["channel"]) for g in c.get("granted", [])}
        out |= {(at, "own", o["channel"]) for o in c.get("own_control_channels", [])}
    return out


class News:
    """Lets a result through if it says something new, counts a call, or is due."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.known: dict[tuple, float] = {}
        self.last: dict[tuple, float] = {}
        self.blocks: dict[tuple, int] = {}  # since the last line of a slice and system
        self.ends: dict[tuple, list[float]] = {}  # when each of these was over
        # carrier -> [shares added up, of how many blocks, whether it is looked at in turns]
        self.traffic: dict[tuple, dict[int, list]] = {}

    def heard(self, where: Slice, system: str, result: dict, end: float = 0.0) -> None:
        """Count a block, whether it is printed or not."""
        key = where.hz, system
        self.blocks[key] = self.blocks.get(key, 0) + 1
        ends = self.ends.setdefault(key, [])
        ends.append(end)
        del ends[:-MAX_SILENT]
        if system in CARRIERS:
            sums = self.traffic.setdefault(key, {})
            for c in result["carriers"]:
                if (share := c.get("traffic_share")) is not None:
                    total = sums.setdefault(round(c["frequency_hz"] / 6250), [0.0, 0, False])
                    blocks = c.get("blocks", 1)  # more for one that is looked at in turns
                    total[0] += share * blocks
                    total[1] += blocks
                    total[2] = "blocks" in c

    def told(self, where: Slice, system: str, result: dict) -> dict:
        """How many blocks the line that is printed now stands for, and when the others were:
        [from, to] in seconds before its end. A TETRA or TETRAPOL carrier in it gets its
        traffic share over all of them."""
        key = where.hz, system
        sums = self.traffic.pop(key, {})
        for c in result["carriers"] if system in CARRIERS else ():
            if total := sums.pop(round(c["frequency_hz"] / 6250), None):
                c["looks"] = {
                    "blocks": round(total[1]), "traffic_share": round(total[0] / total[1], 3)
                }  # fmt: skip
        if waiting := {at: total for at, total in sums.items() if total[2]}:
            self.traffic[key] = waiting  # told when it is their turn in a line
        *before, end = self.ends.pop(key, [0.0])
        silent: list[list[float]] = []
        for t in before if system == "dmr" else ():
            start, stop = round(t - BLOCK_S - end, 2), round(t - end, 2)
            if silent and start - silent[-1][1] < SAME_VISIT_S:
                silent[-1][1] = stop
            else:
                silent.append([start, stop])
        return {"blocks": self.blocks.pop(key, 1), "silent": silent}

    def worth(self, where: Slice, system: str, result: dict) -> bool:
        now = self.clock()
        if len(self.known) > FACTS_MAX:
            self.known = {f: t for f, t in self.known.items() if now - t < FRESH_S}
        said = {(system, *f) for f in facts(system, result)}
        new = any(now - self.known.get(f, -FRESH_S) >= FRESH_S for f in said)
        # Seconds of calls are added up from the DMR lines, and what a control channel hands
        # out is compared with the calls that follow: none may be missing.
        busy = system == "dmr" and any(
            c.get("granted") or any(s["voice_bursts"] or s["data_bursts"] for s in c["slots"])
            for c in result["channels"]
        )
        due = now - self.last.get((where.hz, system), -QUIET_S) >= QUIET_S
        if not (new or busy or due):
            return False
        self.known.update(dict.fromkeys(said, now))
        self.last[where.hz, system] = now
        return True


class RadioError:
    """The radio's frequency error, from the main carriers TETRA cells announce, or from
    TETRAPOL carriers and trunked DMR sites, which stand on a grid. Conventional DMR repeaters
    do not count: on real ones the error came out up to 1.6 ppm wrong, however strong they
    were."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock, self.ppm, self.at = clock, None, 0.0

    def learn(self, result: dict) -> None:
        seen = [c["radio_error_ppm"] for c in result["carriers"]]
        if seen := [ppm for ppm in seen if ppm is not None]:
            self.ppm, self.at = round(statistics.median(seen), 2), self.clock()

    def learn_grid(self, system: str, result: dict) -> float | None:
        """The error in this slice, if its base stations tell it. It is the best one for the
        slice itself: the steps of a tuner differ by up to 0.3 ppm from slice to slice."""
        if system == "dmr":
            at = [c["frequency_hz"] for c in result["channels"] if c["system"]]
        else:  # TETRAPOL radios send too, and only the base stations are exact. One that only
            # repeats a frame nobody can read may be another system, on steps of its own.
            read = (c for c in result["carriers"] if not c.get("repeats"))
            at = [c["frequency_hz"] for c in read if not c.get("direction")]
        step = GRID_HZ[system]
        off = [(hz - round(hz / step) * step) / hz * 1e6 for hz in at]
        if not off:
            return None
        middle = statistics.median_low(off)
        agree = [ppm for ppm in off if abs(ppm - middle) <= GRID_AGREE_PPM]
        if len(agree) < 2 or 2 * len(agree) <= len(off):
            return None
        ppm, known = statistics.median(agree), self._known()
        if abs(ppm - self.ppm) > ERROR_STEP_PPM if known else abs(ppm) > GRID_MAX_PPM:
            return None
        carried = (ppm + self.ppm) / 2 if known and len(agree) == 2 else ppm
        self.ppm, self.at = round(carried, 2), self.clock()
        return round(ppm, 2)

    def _known(self) -> bool:
        return self.ppm is not None and self.clock() - self.at <= ERROR_VALID_S

    def correct(self, result: dict, here: float | None = None) -> None:
        """here: what this very slice told, else what was learned before counts."""
        if not self._known():
            return
        if result.get("radio_error_ppm") is not None:
            return  # a TETRA slice that told the error itself
        ppm = self.ppm if here is None else here

        def real(hz: float) -> int:
            return round(hz / (1 + ppm * 1e-6))

        for c in result.get("channels") or result.get("carriers") or []:
            c["frequency_hz"] = real(c["frequency_hz"])
        if "channels" in result:  # DMR: the networks list the same channels once more
            for net in result.get("networks", ()):
                for key in ("channels", "control_channels"):
                    net[key] = [real(hz) for hz in net.get(key, ())]
        result["radio_error_ppm"] = ppm


# -- the job ---------------------------------------------------------------------------


def _decoders() -> dict:
    from .inventions import dmr_monitor, tetra_monitor
    from .tetrapol import monitor

    return {"tetra": tetra_monitor, "dmr": dmr_monitor, "tetrapol": monitor}


def _emit(obj: dict) -> None:
    from .inventions._common import rounded

    print(json.dumps(rounded(obj), ensure_ascii=False, separators=(",", ":")), flush=True)


def watch(
    captures: Iterable[tuple[Slice, bool, np.ndarray, float]],
    rate: float,
    emit: Callable[[dict], None] = _emit,
    tx_check: Callable[[float], str | None] = lambda hz: None,
    every_block: bool = False,
    loss=None,
) -> int:
    """Decode the blocks and print what they say. Returns how many were read.
    loss: what the radio lost since the start (streamloss.Loss), told in each line."""
    from . import sigmf_io

    decoders, news, error, count = _decoders(), News(), RadioError(), 0
    with tempfile.TemporaryDirectory(prefix="netwatch-") as tmp:
        for block, (s, searching, x, t) in enumerate(captures):
            head = {"event": "invent", "block": block}
            tail = {
                "t": t, "freq": s.hz, "rate": rate, "seconds": len(x) / rate,
                "watch": {"slice": str(s), "search": searching},
                **(loss.counts() if loss is not None else {}),
            }  # fmt: skip
            if why := tx_check(s.hz):
                for system in s.systems:
                    emit({**head, "name": system, "state": "paused", "why": why, **tail})
                continue
            meta = sigmf_io.write_samples(Path(tmp) / "block", x, rate, s.hz)
            for system in s.systems:
                try:
                    result = decoders[system].run(str(meta), {"turn": block})
                except Exception as exc:  # one bad block must not end a night's watch
                    emit({**head, "name": system, "error": str(exc), **tail})
                    continue
                here = None
                if system == "tetra":
                    error.learn(result)
                else:
                    here = error.learn_grid(system, result)
                error.correct(result, here)
                news.heard(s, system, result, t)
                if every_block or news.worth(s, system, result):
                    here = {**tail["watch"], **news.told(s, system, result)}
                    emit({**head, "name": system, **tail, "watch": here, "result": result})
            count += 1
    return count


def _parse_plan(args) -> tuple[list[Slice], list[Slice]]:
    slices = [Slice.parse(s) for s in args.slice or []]
    search = [Slice.parse(s) for s in args.search or []]
    if not slices and not search:
        raise WatchError("say what to watch: --slice tetra:420M (more than one is fine)")
    if max(len(slices), len(search)) > MAX_SLICES:
        raise WatchError(f"at most {MAX_SLICES} slices and {MAX_SLICES} to search")
    if not DWELL_S[0] <= args.dwell <= DWELL_S[1]:
        raise WatchError(f"--dwell is {DWELL_S[0]:g} to {DWELL_S[1]:g} seconds")
    return slices, search


def _check_reach(spec, plan: list[Slice], hw: dict) -> None:
    from .inventions.live import radio_check

    for s in plan:
        # Samples are all that these monitors need, so what holds for one holds for each.
        why = radio_check("tetra", spec.kind, hw["upconverter"], hw["settings"], s.hz)
        if why:
            raise WatchError(f"slice {s}: {why}")


def _open(args, slices: list[Slice], search: list[Slice], url: str):
    """(radio, tx_check), or an exit code when sdrbox holds the radio."""
    from .devices import parse_spec
    from .inventions import live

    first = (slices or search)[0]
    if args.radio.partition(":")[0] == "sim":
        from . import netwatch_sim

        return netwatch_sim.Radio.parse(args.radio), lambda hz: None
    spec = parse_spec(args.radio)
    if spec.kind == "file":
        raise WatchError("a recording has one slice: use sdrdsp tetra scan or sdrdsp dmr networks")
    hw = {**live._hw(args), "rate": parse_hz(args.rate) if args.rate else None}
    _check_reach(spec, [*slices, *search], hw)
    if not live._lease_ok(spec, args, url):
        return 3
    radio = SoapyRadio(spec, first.hz, hw)
    return radio, lambda hz: live.tx_blocks(live._get(url, "/api/tx"), spec.kind, hz)


def cmd_netwatch(args) -> int:
    from .inventions.live import DEFAULT_SDRBOX, cleans_up

    if args.radio == "demo":
        from .netwatch_sim import demo

        res = demo()
        _emit(res)
        return 0 if res["ok"] else 1
    url = args.sdrbox or os.environ.get("SDRBOX_URL") or DEFAULT_SDRBOX
    try:
        slices, search = _parse_plan(args)
        opened = _open(args, slices, search, url)
        if isinstance(opened, int):
            return opened
        radio, tx_check = opened
        print(
            f"{radio.description}: {len(slices)} slices, {len(search)} to search", file=sys.stderr
        )
        blocks = Captures(radio, visits(slices, search, args.dwell, args.rounds))
        with cleans_up():
            n = watch(iter(blocks), radio.rate, tx_check=tx_check, every_block=args.all,
                      loss=getattr(radio, "loss", None))  # fmt: skip
    except ImportError as exc:  # pragma: no cover - depends on the machine
        print(
            f"cannot open the radio: {exc}. It needs SoapySDR (scripts/01-install.sh)",
            file=sys.stderr,
        )
        return 2
    except ValueError as exc:
        print(f"netwatch: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, OSError) as exc:
        print(
            f"cannot use the radio {args.radio}: {exc}\n  is it plugged in and free? "
            "`sdrdsp devices` lists what is attached",
            file=sys.stderr,
        )
        return 3
    return 0 if n else 1


def add_parser(sub) -> None:
    p = sub.add_parser(
        "netwatch",
        help="DMR, TETRA and TETRAPOL networks on several band slices with one radio",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("radio", help="rtlsdr, airspy, hackrf, bladerf (:serial=...), sim, or demo")
    p.add_argument("--slice", action="append", help="visit every round, e.g. tetra+dmr:460M")
    p.add_argument("--search", action="append", help="visit in turn, one per round")
    p.add_argument("--dwell", type=float, default=10.0, help="seconds per visit (default 10)")
    p.add_argument("--rounds", type=int, default=0, help="stop after N rounds (0: run on)")
    p.add_argument("--rate", help="sample rate (default: the radio's slowest from 2.4 MS/s)")
    p.add_argument("--gain", type=float, help="radio gain (dB)")
    p.add_argument("--setting", action="append", help="Soapy setting key=value (biastee=true)")
    p.add_argument("--upconverter", help="upconverter LO, e.g. 120M for a SpyVerter")
    p.add_argument("--ppm", type=float, default=0.0, help="radio clock correction")
    p.add_argument("--all", action="store_true", help="print every block, also without news")
    p.add_argument("--sdrbox", help="sdrbox URL for leases and the TX guard")
    p.add_argument(
        "--leased", action="store_true", help="sdrbox started this and holds the radio's lease"
    )
    p.set_defaults(fn=run_cli)


def run_cli(args) -> None:
    if code := cmd_netwatch(args):
        raise SystemExit(code)

"""Which channels of a band are in use, and how much of the time.

    python3 -m sdrdsp occupancy rtlsdr --span 144M:146M
    python3 -m sdrdsp occupancy airspy --span 118M:137M --channel 25k --gain 15
    python3 -m sdrdsp occupancy sim --span 144M:146M --every 5 --rounds 2     # no radio

The band is cut into channels of one width, with a middle on "first", "first" + "step" and
so on. A radio that cannot take the whole
band at once goes round in slices. Each look lasts LOOK_S. In it a channel is in
use when its power stands --threshold dB (6) above the noise of its slice. One
JSON line per --every seconds says for each channel

    looked   how many looks it got; 0: nobody listened there
    on       in how many of them it was in use
    level    the highest level over the noise, in dB, of those looks

and in "noise_dbfs_hz" how strong the noise was. on / looked is the occupancy that
ITU-R SM.1880 describes. sdrbox keeps it by the hour and draws days of it
(docs/band-occupancy.md).

The noise of a slice is the level that a fifth of its spectrum stays under. Where
nearly all of a slice is in use, as in DAB, that is no noise any more: a slice that
seems to have MORE_NOISE_DB more of it than the quiet ones is judged by theirs. A
radio that takes the whole band in one slice has none to compare with, and then a band
that is full from end to end looks emptier than it is.

The gain is fixed (--gain, else the radio's usual one), never automatic: an AGC turns
the radio down when a strong station comes, and weak channels then seem to go off the
air. The two edges of a slice are not used, nor what lies on the spike in the middle:
the middle moves from one line to the next, so that no channel stays without a look.

Budgets: MAX_CHANNELS in a line, a round over all slices within --every seconds,
FRAMES transforms a look, whatever the sample rate. Receive only, and nothing of what
is said on a channel is kept.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

from .units import parse_hz

LOOK_S = 0.1
SETTLE_S = 0.1  # thrown away after tuning: old samples are still on their way
VISIT_LOOKS = 2  # in a slice, when there are several
FRAMES = 64  # transforms a look, spread over all of it
USED = 0.8  # of the sample rate: the edges are the radio's filter, not the band
MIN_BINS = 4  # of a channel
DC_BINS = 2  # on each side of the middle
MIN_FFT, MAX_FFT = 1024, 65536
MAX_CHANNELS = 800
WIDTHS = (12.5e3, 25e3, 50e3, 100e3, 200e3, 500e3, 1e6, 2e6, 5e6, 10e6)
NARROW_SPAN, NARROW = 500e3, 6.25e3  # a band this narrow gets finer channels
CHANNEL = (1e3, 10e6)
NOISE_SHARE = 20  # per cent of the spectrum that lies under the noise level
MORE_NOISE_DB = 5.0
THRESHOLD = (3.0, 40.0)
EVERY_S = (5.0, 600.0)
TOP_DB = 120


class OccupancyError(ValueError):
    pass


def parse_span(text: str) -> tuple[float, float]:
    low, sep, high = str(text).partition(":")
    try:
        lo, hi = parse_hz(low), parse_hz(high)
    except ValueError:
        sep = ""
        lo = hi = 0.0
    if not sep or not 0 < lo < hi <= 6e9:
        raise OccupancyError(f"bad span {text!r}: write LOW:HIGH, for example 144M:146M")
    return float(lo), float(hi)


def channel_width(span: float) -> float:
    """The narrowest usual width with which the band fits in a line."""
    if span <= NARROW_SPAN:
        return NARROW
    for width in WIDTHS:
        if span / width + 1 <= MAX_CHANNELS:
            return width
    return WIDTHS[-1]


@dataclass(frozen=True)
class Plan:
    """The channels of a band, and which of them each tuning takes."""

    low: float  # lower edge of the first channel
    step: float
    count: int
    per_slice: int
    rate: float
    fft: int

    @classmethod
    def make(cls, low: float, high: float, rate: float, step: float | None = None) -> Plan:
        step = float(step or channel_width(high - low))
        if not CHANNEL[0] <= step <= CHANNEL[1]:
            raise OccupancyError("a channel is 1 kHz to 10 MHz wide")
        low -= step / 2  # channels stand on low, low + step, ...: a carrier is never on an edge
        count = math.floor((high - low) / step + 0.5 + 1e-6)
        if count > MAX_CHANNELS:
            raise OccupancyError(
                f"{count} channels of {step / 1e3:g} kHz: at most {MAX_CHANNELS} in one job, "
                "take wider channels or a part of the band"
            )
        # The middle moves by a channel to each side.
        per_slice = int((USED * rate - 2 * step) // step)
        if per_slice < 1:
            raise OccupancyError(
                f"a channel of {step / 1e3:g} kHz is too wide for {rate / 1e6:g} MS/s"
            )
        fft = MIN_FFT
        while rate / fft * MIN_BINS > step:
            fft *= 2
        if fft > MAX_FFT:
            raise OccupancyError(f"channels of {step / 1e3:g} kHz are too narrow for this rate")
        return cls(low, step, count, min(per_slice, count), rate, fft)

    @property
    def slices(self) -> int:
        return math.ceil(self.count / self.per_slice)

    def round_s(self) -> float:
        """How long it takes to look at all of the band once."""
        return self.slices * (SETTLE_S + VISIT_LOOKS * LOOK_S)

    def channels(self, k: int) -> tuple[int, int]:
        """First channel of a slice, and the one after its last."""
        # The last slice is as wide as the others: it takes some channels a second time.
        first = max(0, min(k * self.per_slice, self.count - self.per_slice))
        return first, first + self.per_slice

    def centre(self, k: int, turn: int) -> float:
        first, end = self.channels(k)
        return self.low + (first + end) / 2 * self.step + (self.step if turn % 2 else -self.step)


class Meter:
    """Turns looks into channel powers, and those into what a line says."""

    def __init__(self, plan: Plan, threshold: float = 6.0):
        self.plan = plan
        self.factor = 10 ** (threshold / 10)
        self.window = np.hanning(plan.fft).astype(np.float32)
        # Power per Hz of white noise, whatever the window.
        self.scale = float(np.sum(self.window.astype(float) ** 2)) * plan.rate
        self.floors: dict[int, float] = {}
        self.clear()

    def clear(self) -> None:
        n = self.plan.count
        self.looked = np.zeros(n, np.int64)
        self.on = np.zeros(n, np.int64)
        self.level = np.zeros(n)
        self.noise: list[float] = []

    def density(self, x: np.ndarray) -> np.ndarray:
        """Mean power per Hz in each FFT bin, lowest frequency first."""
        n = self.plan.fft
        frames = min(FRAMES, len(x) // n)
        if not frames:
            raise OccupancyError("a look is too short for its transform")
        starts = np.linspace(0, len(x) - n, frames).astype(int)
        total = np.zeros(n)
        for at in starts:
            y = np.fft.fft(x[at : at + n] * self.window)
            total += y.real**2 + y.imag**2
        return np.fft.fftshift(total) / (frames * self.scale)

    def look(self, k: int, turn: int, x: np.ndarray) -> None:
        plan, (first, end) = self.plan, self.plan.channels(k)
        power = self.density(x)
        hz = (np.arange(plan.fft) - plan.fft // 2) * (plan.rate / plan.fft)
        at = np.floor((hz + plan.centre(k, turn) - plan.low) / plan.step).astype(int) - first
        use = (
            (at >= 0) & (at < end - first) & (np.abs(np.arange(plan.fft) - plan.fft // 2) > DC_BINS)
        )
        every = np.bincount(at[(at >= 0) & (at < end - first)], minlength=end - first)
        got = np.bincount(at[use], minlength=end - first)
        whole = 2 * got >= every  # the spike took too much of the others
        level = np.bincount(at[use], weights=power[use], minlength=end - first) / np.maximum(got, 1)
        own = float(np.percentile(power[use], NOISE_SHARE))
        if own <= 0 or not math.isfinite(own):
            raise OccupancyError("the radio sends only zeros")
        self.floors[k] = own
        floor = own
        if len(self.floors) > 2:
            quiet = float(np.percentile(list(self.floors.values()), 25))
            if own > quiet * 10 ** (MORE_NOISE_DB / 10):
                floor = quiet
        over = level / floor
        idx = np.arange(first, end)[whole]
        self.looked[idx] += 1
        self.on[idx] += over[whole] >= self.factor
        self.level[idx] = np.maximum(self.level[idx], over[whole])
        self.noise.append(floor)

    def line(self) -> dict:
        level = np.rint(10 * np.log10(np.maximum(self.level, 1))).astype(int)
        return {
            "looked": self.looked.tolist(),
            "on": self.on.tolist(),
            "level": np.minimum(level, TOP_DB).tolist(),
            "noise_dbfs_hz": round(10 * math.log10(float(np.median(self.noise))), 1),
        }


def visits(plan: Plan) -> Iterator[tuple[int, int]]:
    """(slice, looks) without end."""
    while True:
        for k in range(plan.slices):
            yield k, VISIT_LOOKS if plan.slices > 1 else 1


def measure(
    radio,
    plan: Plan,
    emit: Callable[[dict], None],
    every: float = 60.0,
    threshold: float = 6.0,
    rounds: int = 0,
    gain: float | None = None,
    clock: Callable[[], float] = time.time,
) -> int:
    """Look and print, line after line. Returns how many lines. `every` counts samples,
    not the clock. What was seen when the job is stopped is printed too."""
    meter = Meter(plan, threshold)
    n = int(LOOK_S * plan.rate)
    loss = getattr(radio, "loss", None)
    head = {
        "event": "occupancy", "first": round(plan.low + plan.step / 2), "step": round(plan.step),
        "threshold": threshold, "look_s": LOOK_S, "gain": gain,
    }  # fmt: skip
    lines, tuned, spent = 0, None, 0.0

    def tell() -> None:
        lost = loss.counts() if loss is not None else {}
        emit({**head, "t": round(clock(), 1), "seconds": round(spent, 1), **meter.line(), **lost})

    try:
        for k, looks in visits(plan):
            here = plan.centre(k, lines)
            if here != tuned:
                radio.tune(here)
                radio.skip(int(SETTLE_S * plan.rate))
                tuned, spent = here, spent + SETTLE_S
            for _ in range(looks):
                meter.look(k, lines, radio.read(n))
                spent += LOOK_S
            if k == plan.slices - 1 and spent >= every - 1e-6:
                tell()
                meter.clear()
                lines, spent = lines + 1, 0.0
                if rounds and lines >= rounds:
                    return lines
    finally:
        if meter.noise and spent:
            tell()
        radio.close()
    return lines


class Simulated:
    """A made-up band, the same whichever way it is tuned: something at every 200 kHz."""

    description = "made-up signals"

    def __init__(self, rate: float = 2.4e6, seed: int = 1):
        self.rate, self.hz, self.at = rate, 0.0, 0
        self.rng = np.random.default_rng(seed)

    def tune(self, hz: float) -> None:
        self.hz = hz

    def skip(self, n: int) -> None:
        self.at += n

    @staticmethod
    def share(raster: int) -> float:
        """How much of the time the sender on this multiple of 200 kHz is on the air."""
        return (1.0, 0.5, 0.1, 0.25)[raster % 4]

    def read(self, n: int) -> np.ndarray:
        noise = self.rng.standard_normal((2, n), np.float32) * np.float32(0.002)
        x = noise[0] + 1j * noise[1]
        edge = self.rate / 2
        second = int(self.at / self.rate)
        self.at += n
        when = np.arange(n) / self.rate
        for r in range(math.ceil((self.hz - edge) / 200e3), int((self.hz + edge) // 200e3) + 1):
            if (second * 7 + r * 3) % 20 < 20 * self.share(r):
                offset = r * 200e3 + 3e3 - self.hz
                x += np.complex64(0.004) * np.exp(2j * np.pi * offset * when).astype(np.complex64)
        return (x + np.complex64(0.01)).astype(np.complex64)  # and a spike in the middle

    def close(self) -> None:
        pass


def _emit(obj: dict) -> None:
    print(json.dumps(obj, separators=(",", ":"), allow_nan=False), flush=True)


def _radio(args, plan_at: Callable[[float], Plan]):
    """(radio, gain), or an exit code when sdrbox holds the radio."""
    from .devices import DEVICES, check_tuning, parse_spec
    from .inventions import live
    from .netwatch import SoapyRadio

    spec = parse_spec(args.radio)
    if spec.kind == "file":
        raise OccupancyError("a recording is too short for this: give a radio, or sim")
    hw = {**live._hw(args), "rate": parse_hz(args.rate) if args.rate else None}
    url = args.sdrbox or os.environ.get("SDRBOX_URL") or live.DEFAULT_SDRBOX
    if not live._lease_ok(spec, args, url):
        return 3
    radio = SoapyRadio(spec, lambda rate: plan_at(rate).centre(0, 0), hw)
    try:
        plan = plan_at(radio.rate)
        for k in (0, plan.slices - 1):  # before an hour has passed, not after
            for turn in (0, 1):
                check_tuning(spec, plan.centre(k, turn) + radio.up, radio.rate, radio.settings)
    except BaseException:
        radio.close()
        raise
    return radio, DEVICES[spec.kind].default_gain if args.gain is None else args.gain


def cmd_occupancy(args) -> int:
    from .inventions.live import cleans_up

    try:
        low, high = parse_span(args.span)
        step = float(parse_hz(args.channel)) if args.channel else None
        if not THRESHOLD[0] <= args.threshold <= THRESHOLD[1]:
            raise OccupancyError("--threshold is 3 to 40 dB")
        if not EVERY_S[0] <= args.every <= EVERY_S[1]:
            raise OccupancyError("--every is 5 to 600 seconds")

        def plan_at(rate: float) -> Plan:
            plan = Plan.make(low, high, rate, step)
            if plan.round_s() > args.every:
                raise OccupancyError(
                    f"one round over {(high - low) / 1e6:g} MHz takes {plan.round_s():.0f} s, "
                    f"longer than --every {args.every:g}: take less of the band, a higher --rate "
                    "or a longer --every"
                )
            return plan

        if args.radio == "sim":
            opened = Simulated(float(parse_hz(args.rate)) if args.rate else 2.4e6), args.gain
        else:
            opened = _radio(args, plan_at)
        if isinstance(opened, int):
            return opened
        radio, gain = opened
        plan = plan_at(radio.rate)
        print(
            f"{radio.description}: {plan.count} channels of {plan.step / 1e3:g} kHz, "
            f"{plan.slices} slices",
            file=sys.stderr,
        )
        with cleans_up():
            measure(radio, plan, _emit, args.every, args.threshold, args.rounds, gain)
    except ImportError as exc:  # pragma: no cover - depends on the machine
        print(
            f"cannot open the radio: {exc}. It needs SoapySDR (scripts/01-install.sh)",
            file=sys.stderr,
        )
        return 2
    except BrokenPipeError:
        # Nobody reads any more. Python would complain once more when it closes stdout.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    except ValueError as exc:
        print(f"occupancy: {exc}", file=sys.stderr)
        return 2
    except (RuntimeError, OSError) as exc:
        print(
            f"cannot use the radio {args.radio}: {exc}\n  is it plugged in and free? "
            "`sdrdsp devices` lists what is attached",
            file=sys.stderr,
        )
        return 3
    return 0


def run_cli(args) -> None:
    if code := cmd_occupancy(args):
        raise SystemExit(code)


def add_parser(sub) -> None:
    p = sub.add_parser(
        "occupancy",
        help="how much of the time each channel of a band is in use",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "radio", help="rtlsdr, airspy, airspyhf, hackrf, bladerf, sdrplay (:serial=...), or sim"
    )
    p.add_argument("--span", required=True, metavar="LOW:HIGH", help="e.g. 144M:146M")
    p.add_argument("--channel", help="width of a channel, e.g. 12.5k (default: fits the span)")
    p.add_argument("--every", type=float, default=60.0, help="seconds per line (default 60)")
    p.add_argument(
        "--threshold", type=float, default=6.0, help="dB over the noise that count as in use (6)"
    )
    p.add_argument("--rounds", type=int, default=0, help="stop after N lines (0: run on)")
    p.add_argument("--rate", help="sample rate (default: the radio's slowest from 2.4 MS/s)")
    p.add_argument("--gain", type=float, help="fixed gain in dB (default: the radio's usual one)")
    p.add_argument("--setting", action="append", help="Soapy setting key=value (biastee=true)")
    p.add_argument("--upconverter", help="upconverter LO, e.g. 120M for a SpyVerter")
    p.add_argument("--ppm", type=float, default=0.0, help="radio clock correction")
    p.add_argument("--sdrbox", help="sdrbox URL for leases")
    p.add_argument(
        "--leased", action="store_true", help="sdrbox started this and holds the radio's lease"
    )
    p.set_defaults(fn=run_cli)

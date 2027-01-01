"""Is a channel in use? Listens for a moment and says yes or no.

The beacon of the Transmit page asks this before it sends (sdrbox/txbeacon.py):

    sdrdsp listen rtlsdr:serial=1 144.8M --width 12.5k --seconds 1

One JSON line: `busy`, and how far the channel stood over the quiet spectrum
around it (`over_db`) in the loudest tenth of a second. The radio is tuned
beside the channel, so that its own DC offset does not count. Hears what this
antenna hears: a station behind a hill can still be on the air. A capture with
samples missing gives no answer but an error: a packet can have been sent in the
gap, and the beacon takes an error as "could not listen". Receives only.
"""

from __future__ import annotations

import json
import math

import numpy as np

BESIDE = 200e3  # Hz between the channel and the tuned frequency
BIN = 100.0  # Hz, about: finer than a Morse station's kHz
PART = 0.1  # seconds: a short packet must fill one part, not the whole time
OVER_DB = 5.0  # over the quiet spectrum: in use
MAX_SECONDS = 5.0


def channel(x: np.ndarray, rate: float, offset: float, width: float) -> dict:
    """Level of the channel at `offset` Hz against the quiet spectrum of the view."""
    n = 1 << max(8, round(math.log2(rate / BIN)))
    part = max(n * 4, int(rate * PART))
    if len(x) < part or not np.isfinite(x).all() or not x.any():
        raise ValueError("the capture was too short, silent or broken")
    freqs = np.fft.fftshift(np.fft.fftfreq(n, 1 / rate))
    inside = np.abs(freqs - offset) <= max(width / 2, rate / n)
    around = (np.abs(freqs) < 0.4 * rate) & (np.abs(freqs) > 5e3) & (np.abs(freqs - offset) > width)
    if not inside.any() or not around.any() or abs(offset) + width > 0.45 * rate:
        raise ValueError("the channel does not fit into what this radio shows")
    win = np.hanning(n).astype(np.float32)
    over = -math.inf
    for start in range(0, len(x) - part + 1, part // 2):
        power = np.zeros(n)
        blocks = range(start, start + part - n + 1, n // 2)
        for i in blocks:
            power += np.abs(np.fft.fft(x[i : i + n] * win)) ** 2
        power = np.fft.fftshift(power)
        # The median: stations elsewhere in the view do not lift it.
        over = max(over, float(power[inside].mean() / np.median(power[around])))
    over_db = 10 * math.log10(over)
    return {"busy": over_db >= OVER_DB, "over_db": round(over_db, 1)}


def _simulated(rate: float, seconds: float, busy: bool) -> np.ndarray:
    rng = np.random.default_rng(3)
    n = int(rate * seconds)
    x = 0.01 * (rng.normal(size=n) + 1j * rng.normal(size=n))
    if busy:
        x += 0.05 * np.exp(-2j * np.pi * BESIDE / rate * np.arange(n))
    return x.astype(np.complex64)


def _capture(args, freq: float) -> tuple[np.ndarray, float]:
    from . import bench
    from .devices import airspy_rate, check_tuning, parse_spec, start_gain
    from .streamloss import ms

    spec = parse_spec(args.device)
    if spec.kind == "file":
        raise ValueError("listen needs a radio or simulate")
    settings = dict(spec.device.settings)
    for pair in args.setting or []:
        key, sep, value = pair.partition("=")
        if not sep or not key:
            raise ValueError("--setting needs key=value")
        settings[key] = value
    rate = airspy_rate(spec.soapy_args()) if spec.kind == "airspy" else spec.device.default_rate
    check_tuning(spec, freq + BESIDE, rate, settings)
    want = int(rate * args.seconds)
    gain = start_gain(spec.kind, freq, freq + BESIDE) if args.gain is None else args.gain
    try:
        stats, x = bench.stream_soapy(
            spec.soapy_args(), freq + BESIDE, rate, gain, settings, args.seconds, keep=want
        )
    except (RuntimeError, OSError, ImportError) as exc:
        raise ValueError(f"cannot listen on {freq / 1e6:g} MHz: {exc}") from None
    if stats.overflows or stats.lost_s:
        # Whatever is missing: a "free" would rest on what nobody heard.
        what = f"{stats.overflows} overflows, {ms(stats.lost_s)} missing"
        raise ValueError(f"the radio lost samples while it listened ({what}): it may be in use")
    # A silent, untimestamped loss can be obscured by scheduling delays.
    # Never infer an idle channel from less than the requested sample window.
    if stats.errors or len(x) < want:
        raise ValueError(
            f"the radio gave {len(x)} of {want} samples ({stats.errors} errors): it may be in use"
        )
    return x, stats.rate_configured or rate


def cmd_listen(args) -> None:
    from .units import parse_hz

    freq, width = parse_hz(args.freq), parse_hz(args.width)
    if not 0.25 <= args.seconds <= MAX_SECONDS:
        raise ValueError(f"--seconds is 0.25 to {MAX_SECONDS:g}")
    if not 100 <= width <= 200e3:
        raise ValueError("--width is 100 Hz to 200 kHz")
    if args.device in ("simulate", "simulate:busy"):
        rate = 2.4e6
        x = _simulated(rate, args.seconds, args.device.endswith("busy"))
    else:
        x, rate = _capture(args, freq)
    got = channel(x, rate, -BESIDE, width)
    print(json.dumps({"event": "listen", "freq": freq, "width": width, **got}))


def add_parser(sub) -> None:
    p = sub.add_parser("listen", help="is a channel in use? yes or no, after a second")
    p.add_argument(
        "device", help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, or simulate"
    )
    p.add_argument("freq", help="the channel, e.g. 144.8M")
    p.add_argument("--width", default="12.5k", help="how wide it is (default 12.5k)")
    p.add_argument("--seconds", type=float, default=1.0)
    p.add_argument("--gain", type=float, help="the radio's usual one without this")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_listen)

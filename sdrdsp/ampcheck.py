"""Does the HackRF's receive amplifier still work?

    sdrdsp ampcheck hackrf                   FM radio, about 5 seconds
    sdrdsp ampcheck hackrf:serial=.. 392M    another band with steady signals

The amplifier breaks easily, by static electricity or a strong transmitter near by. The
radio works on without it, because the signal goes around a switched-off amplifier, so
nobody notices. This listens to the same steady signals with the amplifier off, on, off
and on again. A good one makes them about 11 dB stronger. On the HackRF of issue 428, 20
signals between 50 and 462 MHz got 24 to 32 dB weaker.

Prints one JSON line: verdict "works", "broken" or "unclear", change_db, the signals, and a
sentence that says it. Receive only.
"""

from __future__ import annotations

import json
import math
import statistics

import numpy as np

from .autotune import CLIP, SoapyCapture, full_scale

RATE = 2.4e6
BAND = (88e6, 108e6)  # FM radio: strong, on all day, and everywhere
STEP_HZ = 2e6  # between two tunings: the outer parts of a capture do not count
SLOT_HZ = 100e3  # power is added up over this much: an FM station moves inside its channel
NFFT = 1024
DWELL_S = 0.05
# Little gain first, or strong stations overload the radio with the amplifier on.
GAINS = ({"LNA": 8, "VGA": 16}, {"LNA": 24, "VGA": 20}, {"LNA": 40, "VGA": 24})
AMP_DB = 14  # what SoapyHackRF calls "on"
STANDS_OUT_DB = 15.0  # over the noise: only then can a loss of 10 dB be seen
STEADY_DB = 3.0  # at most between the two times with the amplifier off
ENOUGH = 3  # signals for a verdict
WORKS_DB, BROKEN_DB = 6.0, -6.0  # nominally +11 dB, less on some frequencies


def slots(x: np.ndarray, rate: float) -> tuple[np.ndarray, np.ndarray]:
    """(offsets from the middle in Hz, dBFS) of the slots that count in one capture."""
    n = len(x) // NFFT
    win = np.hanning(NFFT).astype(np.float32)
    p = np.abs(np.fft.fft(x[: n * NFFT].reshape(n, NFFT) * win, axis=1)) ** 2
    psd = np.fft.fftshift(p.mean(axis=0)) / (np.sum(win) ** 2)
    hz = np.fft.fftshift(np.fft.fftfreq(NFFT, 1 / rate))
    at = np.round(hz / SLOT_HZ).astype(int)
    side = round(STEP_HZ / 2 / SLOT_HZ)
    keep = (at != 0) & (at >= -side) & (at < side)  # each slot once, without the DC spike
    which = np.unique(at[keep])
    power = np.array([psd[at == k].sum() for k in which])
    return which * SLOT_HZ, 10 * np.log10(power + 1e-20)


def listen(radio, centres: list[float], gains: dict) -> tuple[list[dict], int]:
    """(steady signals with their change, tunings that overloaded with the amplifier on)."""
    found, loud = [], 0
    for centre in centres:
        radio.tune(centre)
        level: dict[int, list[np.ndarray]] = {0: [], AMP_DB: []}
        top = -200.0
        for amp in (0, AMP_DB, 0, AMP_DB):
            radio.set({"elements": {"AMP": amp, **gains}})
            x = radio.grab(DWELL_S)
            if len(x) != int(radio.rate * DWELL_S) or not np.isfinite(x).all() or not x.any():
                raise ValueError("incomplete, non-finite or silent amplifier capture")
            if getattr(radio, "loss", None) and radio.loss.any:
                raise ValueError("lost samples during amplifier check")
            at_converter = getattr(radio, "full_scale", dict)() or full_scale(x)
            top = max(top, at_converter["top_dbfs"])
            hz, dbfs = slots(x, radio.rate)
            level[amp].append(dbfs)
        off, on = level[0], level[AMP_DB]
        quiet, louder = np.mean(off, axis=0), np.mean(on, axis=0)
        over = quiet - np.percentile(quiet, 20)
        change = louder - quiet
        if top >= 20 * math.log10(CLIP) and np.median(change) > BROKEN_DB:
            loud += 1  # squashed signals look weaker than they are
            continue
        steady = (over >= STANDS_OUT_DB) & (np.abs(off[0] - off[1]) < STEADY_DB)
        for i in np.flatnonzero(steady):
            beside = quiet[max(0, i - 1) : i + 2]
            if quiet[i] == beside.max():  # the strongest slot of a station
                found.append(
                    {
                        "freq": round(centre + hz[i]),
                        "off_dbfs": round(float(quiet[i]), 1),
                        "change_db": round(float(change[i]), 1),
                    }
                )
    return found, loud


def verdict(signals: list[dict], loud: int = 0) -> dict:
    """What the signals say, with a sentence for a person."""
    if len(signals) < ENOUGH:
        why = (
            "strong stations overload the radio with the amplifier on"
            if loud
            else f"only {len(signals)} steady signals stand out of the noise"
        )
        return {
            "verdict": "unclear",
            "change_db": None,
            "text": f"No verdict: {why}. Try another antenna, or a frequency with steady signals.",
        }
    change = round(statistics.median(s["change_db"] for s in signals), 1)
    heard = f"{len(signals)} steady signals are {abs(change):g} dB "
    if change <= BROKEN_DB:
        text = (
            f"The receive amplifier is broken: {heard}weaker with it on, and should be about "
            "11 dB stronger. Leave it off. Reception without it is normal."
        )
        return {"verdict": "broken", "change_db": change, "text": text}
    heard += "stronger" if change >= 0 else "weaker"
    if change >= WORKS_DB:
        return {
            "verdict": "works",
            "change_db": change,
            "text": f"The receive amplifier works: {heard} with it on.",
        }
    text = (
        f"No verdict: {heard} with the amplifier on. A good one adds about 11 dB, a broken one "
        "takes 20 dB or more. Lines from inside the radio do not change: try a better antenna."
    )
    return {"verdict": "unclear", "change_db": change, "text": text}


def check(radio, centres: list[float]) -> dict:
    """Listen with more and more gain until enough signals stand out."""
    best: tuple[list[dict], int] = ([], 0)
    try:
        for gains in GAINS:
            got = listen(radio, centres, gains)
            if len(got[0]) >= len(best[0]):
                best = got
            if len(got[0]) >= ENOUGH:
                break
    finally:
        # Closing a stream alone does not establish the state of the amplifier.
        try:
            radio.set({"elements": {"AMP": 0, **GAINS[0]}})
        except Exception as exc:
            raise RuntimeError(f"cannot switch the receive amplifier off: {exc}") from exc
    return verdict(*best) | {"signals": best[0]}


class SimHackRF:
    """Stations every 800 kHz, for tests and the demo. amp_db: what the amplifier does."""

    def __init__(self, amp_db: float = 11.0, level_db: float = -70.0, seed: int = 1):
        self.rate, self.amp_db, self.level_db = RATE, amp_db, level_db
        self.rng = np.random.default_rng(seed)
        self.stages: dict = {}
        self.centre = 0.0
        self.log: list[dict] = []

    def tune(self, freq: float) -> None:
        self.centre = freq

    def set(self, cand: dict) -> None:
        self.stages = dict(cand["elements"])
        self.log.append(self.stages)

    def grab(self, seconds: float) -> np.ndarray:
        n = int(self.rate * seconds)
        t = np.arange(n) / self.rate
        noise = self.rng.standard_normal((2, n)).astype(np.float32)
        x = 10 ** (-90 / 20) * (noise[0] + 1j * noise[1])
        first = math.ceil((self.centre - self.rate / 2) / 800e3) * 800e3
        for hz in np.arange(first, self.centre + self.rate / 2, 800e3):
            x += 10 ** (self.level_db / 20) * np.exp(2j * np.pi * (hz - self.centre) * t)
        gain = self.stages["LNA"] + self.stages["VGA"]
        if self.stages["AMP"]:
            gain += self.amp_db
        x = x * 10 ** (gain / 20) + 10 ** (-65 / 20) * noise[1] * (1 + 0.5j)
        return (np.clip(x.real, -1, 1) + 1j * np.clip(x.imag, -1, 1)).astype(np.complex64)

    def close(self) -> None:
        pass


def cmd_ampcheck(args) -> None:
    from .devices import parse_spec
    from .units import parse_hz

    if args.freq:
        centres = [parse_hz(args.freq)]
    else:
        lo, hi = BAND
        centres = [float(f) for f in np.arange(lo + STEP_HZ / 2, hi, STEP_HZ)]
    if args.device == "simulate":
        radio = SimHackRF(-27.0 if args.scenario == "broken" else 11.0)
    else:
        if parse_spec(args.device).kind != "hackrf":
            raise SystemExit("error: only a HackRF has this amplifier")
        settings = dict(pair.partition("=")[::2] for pair in args.setting or [])
        try:
            radio = SoapyCapture(args.device, centres[0], RATE, settings)
        except Exception as exc:  # busy, unplugged, no SoapySDR module
            print(json.dumps({"event": "ampcheck", "error": f"cannot open the radio: {exc}"}))
            raise SystemExit(1) from None
    try:
        result = check(radio, centres)
    except Exception as exc:
        print(json.dumps({"event": "ampcheck", "error": str(exc)}))
        raise SystemExit(1) from None
    finally:
        radio.close()
    print(json.dumps({"event": "ampcheck", "device": args.device, **result}), flush=True)


def add_parser(sub) -> None:
    p = sub.add_parser(
        "ampcheck", help="does a HackRF's receive amplifier still work? (receive only)"
    )
    p.add_argument("device", help="hackrf[:serial=..], or simulate")
    p.add_argument("freq", nargs="?", help="a band with steady signals (default: FM radio)")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.add_argument("--scenario", choices=["works", "broken"], default="works", help="simulate only")
    p.set_defaults(fn=cmd_ampcheck)

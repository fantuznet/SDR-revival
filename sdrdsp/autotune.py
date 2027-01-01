"""Find the best receive gain for one radio on one band.

    sdrdsp autotune rtlsdr:serial=00000001 144.8M                quick (a few s)
    sdrdsp autotune airspy 137.9M --mode full --band 137M:138M   every step
    sdrdsp autotune simulate 433.92M --scenario busy             no radio needed

One open radio walks a *ladder* of gain settings, from
least to most gain (sdrbox passes each radio's real stages with
--candidates; without it the overall gain goes up in 3 dB steps, an Airspy's
linearity preset step by step, a HackRF's stages with its amplifier off). At every
step a short capture gives:

    floor_dbfs_hz   estimated noise density for comparison with a live row
    peak_dbfs       strongest Welch bin (tone scale)
    floor_db   median noise level (dBFS per FFT bin, the median over FFT
               blocks, so bursts do not lift it)
    top_dbfs   strongest sample: how close the ADC is to full scale
    clip_pct   samples at full scale
    snr_db     how far the strongest steady signals stand over the floor
    im         spurs that grow two to three times faster than the gain, or a
               floor that grows faster than the strong signals: third-order
               intermodulation, the receiver overloading on strong signals
               without clipping yet
    compressed strong signals growing much less than the gain, and no more in the
               steps above

The steps between which an overload starts are measured CONFIRM more times. A
signal that changes by itself, like FM broadcast, looks the same in one capture,
and with two more captures music still passed for overload in 7 of 56 made-up FM bands.

The choice, explained (docs/gain.md):

1. A step is *usable* when nothing clips, the peaks keep `--headroom` dB
   (default 3) below full scale, and no intermodulation or compression has
   started at it or below it.
2. At low gain the ADC's own noise sets the floor, and every dB of gain
   is a dB of sensitivity. Once the antenna and front-end noise lift the
   floor, more gain only eats headroom. Two things mark that point. The
   floor has risen `--knee` dB (default 4) over the floor at the lowest
   gain. And where the gain of a step is known in dB (`gain_db`: RTL-SDR,
   HackRF, bladeRF), the noise that does not grow with the gain has become
   less than a tenth of the floor (SHARE_DB). The rise alone stops too
   early: 4 dB over the lowest step, 40 % of the floor is still the
   radio's own (a bladeRF 1 on ADS-B decoded a third of what it could,
   issue #266). An Airspy's steps are not in dB. There the tuner measures the
   radio's own noise, with the LNA and the mixer at 0 and the same VGA, and
   goes on until the floor is OWN_DB over it: the first climb of the floor is
   the VGA's, not the antenna's (issue #358).
3. The pick is the first usable step past both, or the step that gives
   the steady signals their best SNR (within 1 dB) if that is higher; when
   the floor never reaches the knee, the highest usable step. When even the
   lowest step overloads, it is picked with a warning: add a filter or an
   attenuator.

Quick mode measures about seven spread-out steps, then the neighbours of
the best one (or, with --around N, the steps near a previous best plus the
lowest one). Full mode measures every step at several points across the
band. One JSON line per measurement and a final {"event": "autotune"}
line. Nothing is transmitted.
"""

from __future__ import annotations

import json
import math
import sys
import time

import numpy as np

from . import gainenv, hackrf, streamloss
from .spectrum import MAX_BINS, MIN_BINS, confirm_rate, enbw_bins, levels

NFFT = 1024
EDGE = 0.1
CLIP = 0.99
SETTLE_S = 0.03  # after a change: the radio's registers and its PLL
STRONG_DB = 15.0  # a bin this far over the floor is a strong, steady signal
SIGNAL_DB = 10.0
SHARE_DB = 0.46  # own noise = a tenth of the floor costs this much sensitivity
OWN_DB = 10.0  # the same tenth, where the own noise is measured by itself
OUTRUN_DB = 3.0  # a floor that grows this much more than the signals is overload
CONFIRM = 5  # more captures of two steps before an overload between them counts
GROWS_DB = 3.0  # a full receiver has less than this left, however far the gain goes up
RTL_CLOCK_HZ = 28.8e6
RTL_CLOCK_PPM = 100.0  # up to 100 kHz at 1 GHz
# The R820T/R828D table from librtlsdr, mirrored by sdrbox.gainmodel.
# Generic 3 dB steps miss the last setting and may round to the same gain twice.
RTL_GAINS = (
    0.0, 0.9, 1.4, 2.7, 3.7, 7.7, 8.7, 12.5, 14.4, 15.7, 16.6, 19.7, 20.7, 22.9, 25.4,
    28.0, 29.7, 32.8, 33.8, 36.4, 37.2, 38.6, 40.2, 42.1, 43.4, 43.9, 44.5, 48.0, 49.6,
)  # fmt: skip
RTL_STEP_DB = 4.0  # the largest adjacent step of the R820T table
SNR_TOL_DB = 1.0  # improvements smaller than this do not justify more gain


# -- measuring ----------------------------------------------------------------


def full_scale(x: np.ndarray) -> dict:
    """How close these samples come to full scale, and the share that reaches it."""
    top = float(np.max(np.abs(x))) if len(x) else 0.0
    clip = (
        float(np.mean((np.abs(x.real) >= CLIP) | (np.abs(x.imag) >= CLIP)) * 100) if len(x) else 0.0
    )
    return {"top_dbfs": 20 * math.log10(top) if top > 0 else -200.0, "clip_pct": clip}


def measure(x: np.ndarray, rate: float | None = None, *, bins: int = NFFT) -> dict:
    """Floor, headroom, clipping and a median PSD of one capture.

    Supply the sample rate for comparable density and tone measurements.
    """
    if not MIN_BINS <= bins <= MAX_BINS or len(x) < 16:
        raise ValueError("invalid FFT size or short gain capture")
    nfft = min(bins, len(x))
    blocks = max(1, len(x) // nfft)
    win = np.hanning(nfft).astype(np.float32)
    seg = x[: blocks * nfft].reshape(blocks, nfft) * win
    p = np.abs(np.fft.fft(seg, axis=1)) ** 2 / (np.sum(win**2) * nfft)
    # Median over blocks: a burst that is on for less than half the capture
    # (an ISM packet) does not count as a steady signal or as floor.
    psd = np.fft.fftshift(np.median(p, axis=0))
    db = 10 * np.log10(psd + 1e-30)
    cut = int(nfft * EDGE)
    keep = np.ones(nfft, bool)
    keep[:cut] = keep[nfft - cut :] = False
    keep[nfft // 2 - 2 : nfft // 2 + 3] = False  # DC spike
    mid = db[keep]
    floor = float(np.median(mid))
    reading = {}
    average = np.fft.fftshift(p.mean(axis=0))
    if rate is not None:
        # Maintain the burst-resistant gain decision and compare the same
        # mean power spectrum as noisemap and live, from the same FFTs.
        enbw = enbw_bins(win)
        coherent = 10 * np.log10(average[keep] * enbw + 1e-20)
        reading = levels(coherent, rate, nfft, enbw, blocks)
    return {
        **reading,
        "floor_db": floor,
        **full_scale(x),
        "psd": np.where(keep, db, np.nan),
        "power": np.where(keep, average, np.nan),
    }


def _omit_rtl_clock(part: dict, centre: float, rate: float) -> None:
    """Ignore the stick's own harmonics in signal comparisons, including total power.

    The measured floor, spectral peak and converter headroom still describe the capture.
    """
    n = len(part["psd"])
    width = rate / n
    hz = centre + (np.arange(n) - n // 2) * width
    harmonic = np.rint(hz / RTL_CLOCK_HZ) * RTL_CLOCK_HZ
    # Include the Hann main lobe and first side lobes of an off-bin clock.
    guard = harmonic * RTL_CLOCK_PPM * 1e-6 + 3 * width
    omit = (harmonic > 0) & (np.abs(hz - harmonic) <= guard)
    part["psd"][omit] = part["power"][omit] = np.nan


def merge(captures: list[dict]) -> dict:
    """Several captures of one step as one. What changes between them, like the
    spectrum of a station that plays music, evens out."""
    out = {
        k: float(np.median([c[k] for c in captures]))
        for k in ("floor_db", "floor_dbfs_hz", "peak_dbfs")
        if k in captures[0]
    }
    out |= {k: max(c[k] for c in captures) for k in ("top_dbfs", "clip_pct")}
    each = [c["psd"] for c in captures]
    out["psd"] = np.median(each, axis=0)
    out["least"], out["most"] = np.min(each, axis=0), np.max(each, axis=0)
    out["power"] = np.mean([c["power"] for c in captures], axis=0)
    return out


def _runs(mask: np.ndarray) -> int:
    m = np.nan_to_num(mask.astype(float)) > 0
    return int(np.sum(m[1:] & ~m[:-1]) + (1 if len(m) and m[0] else 0))


def _snr(psd: np.ndarray, floor: float, k: int = 5) -> float | None:
    over = psd - floor
    peaks = np.where(np.nan_to_num(over, nan=-1e9) > SIGNAL_DB)[0]
    if not len(peaks):
        return None
    levels = np.sort(over[peaks])[::-1]
    return float(np.mean(levels[:k]))


def _signal_rise(prev: dict, cur: dict) -> float:
    """dB by which all power over the floor grew, strong bins or not."""

    def over(m: dict) -> float:
        p = m["power"][~np.isnan(m["power"])]
        return max(float(np.sum(p) - len(p) * np.median(p)), 1e-30)

    return 10 * math.log10(over(cur) / over(prev))


def compare(prev: dict, cur: dict, step_db: float | None, in_db: bool = True) -> dict:
    """What changed from one gain step to the next: real gain, spurs, compression.

    in_db False: step_db counts the radio's own gain steps, each of them more
    than 1 dB (an Airspy). It says how much the gain grows at least, not how much.
    """
    a, b = prev["psd"], cur["psd"]
    both = ~np.isnan(a) & ~np.isnan(b)
    strong = both & (a > prev["floor_db"] + STRONG_DB) & (b > cur["floor_db"] + STRONG_DB)
    rise = None
    if np.any(strong):
        # Together, not bin by bin: music moves the power of an FM station from
        # bin to bin, 10 dB and more, but does not change its sum.
        rise = 10 * math.log10(
            float(np.sum(cur["power"][strong])) / float(np.sum(prev["power"][strong]))
        )
    ref = rise if rise is not None else step_db if in_db else None
    im = 0
    if ref is not None and ref >= 1.0:
        seen = both & (a > prev["floor_db"] + 6)
        # Linear signals grow by the gain step; third-order products by three
        # times it. Anything growing more than twice as fast is nonlinear. With
        # several captures it must be there in all of them, not come and go.
        always = cur.get("least", b) - prev.get("most", a) > ref + 3
        im = _runs(seen & always & ((b - a) > 2 * ref + 3))
    if rise is not None and cur["floor_db"] - prev["floor_db"] > rise + OUTRUN_DB:
        im = max(im, 2)  # noise cannot grow faster than the gain: products all over the band
    compressed = bool(
        step_db is not None
        and step_db >= 2
        and rise is not None
        and rise < 0.5 * step_db
        and _signal_rise(prev, cur) < 0.5 * step_db
    )
    return {"signal_rise_db": rise, "im_spurs": im, "compressed": compressed}


def _steady_rise(prev: dict, cur: dict) -> float | None:
    """Growth of the same strong bins in both median spectra, ignoring bursts."""
    a, b = prev["psd"], cur["psd"]
    strong = (a > prev["floor_db"] + STRONG_DB) & (b > cur["floor_db"] + STRONG_DB)
    if not np.any(strong):
        return None
    return 10 * math.log10(
        float(np.sum(10 ** (b[strong] / 10))) / float(np.sum(10 ** (a[strong] / 10)))
    )


def grows_on(here: dict, later: list[tuple[dict, float]]) -> bool:
    """Whether the steady signals of a step that looked compressed grow on above it.

    A gain table is not exact: an RTL-SDR's step from 8.7 to 12.5 dB gave 1.3 dB in
    one band, and the steps above it 36 of 37 dB. A receiver that is full gives
    hardly anything any more, whatever the gain. later: (capture, dB of gain by the
    table over this step) of the steps above. Two of them must show it.
    """
    shown = 0
    for cur, more_db in later:
        rise = _steady_rise(here, cur)
        if rise is not None:
            shown += rise >= max(GROWS_DB, more_db / 4)
    return shown >= 2


def _better_snr(prev: dict, cur: dict) -> bool:
    """The signals must grow both in absolute power and relative to the floor."""
    rise = _steady_rise(prev, cur)
    return rise is not None and rise > SNR_TOL_DB + max(0, cur["floor_db"] - prev["floor_db"])


# -- deciding -------------------------------------------------------------------


def overloaded_from(steps: list[dict]) -> int | None:
    """The first position where intermodulation or compression starts, in ladder order."""
    for i, s in enumerate(steps):
        im_here = s.get("im_spurs", 0)
        im_next = steps[i + 1].get("im_spurs", 0) if i + 1 < len(steps) else 0
        if im_here >= 2 or (im_here >= 1 and im_next >= 1) or s.get("compressed"):
            return i
    return None


def decide(
    steps: list[dict], headroom_db: float = 3.0, knee_db: float = 4.0, tol_db: float = SNR_TOL_DB
):
    """Pick a step. steps: dicts with index, floor_db, top_dbfs, clip_pct,
    snr_db (or None), gain_db (or None), own_db (or None), im_spurs, compressed; in ladder
    order. Marks each with usable/why and returns (chosen position in steps, reason, warnings)."""
    steps = sorted(steps, key=lambda s: s["index"])
    if not steps:
        raise ValueError("nothing measured")
    capped = overloaded_from(steps)
    for i, s in enumerate(steps):
        why = []
        if s["clip_pct"] >= 0.01:
            why.append(f"clips {s['clip_pct']:.3f} %")
        if s["top_dbfs"] > -headroom_db:
            why.append(f"peaks {s['top_dbfs']:.1f} dBFS (<{headroom_db:g} dB headroom)")
        if capped is not None and i >= capped:
            why.append("intermodulation" if not steps[capped].get("compressed") else "compression")
        s["usable"] = not why
        s["why"] = ", ".join(why)
    ok = [i for i, s in enumerate(steps) if s["usable"]]
    warnings = []
    if not ok:
        warnings.append(
            "overloaded even at the lowest gain measured: strong signals nearby; "
            "add a band filter or an attenuator"
        )
        return 0, "lowest gain (everything overloads)", warnings, steps
    ref = steps[0]["floor_db"]
    knee = next((i for i in ok if steps[i]["floor_db"] - ref >= knee_db), None)
    snrs = [(i, steps[i]["snr_db"]) for i in ok if steps[i].get("snr_db") is not None]
    snr_pick = None
    if snrs:
        best = max(v for _, v in snrs)
        snr_pick = min(i for i, v in snrs if v >= best - tol_db)
    if knee is None:
        pick, reason = ok[-1], "the floor is still set by the ADC: highest usable gain"
    else:
        pick, reason = knee, f"the floor rose {steps[knee]['floor_db'] - ref:.1f} dB: past the knee"
        enough = None
        if all(steps[i].get("own_db") is not None for i in ok):
            clear = [i for i in ok if steps[i]["floor_db"] - steps[i]["own_db"] >= OWN_DB]
            enough = clear[0] if clear else None
            if not clear:
                pick = ok[-1]
                reason = "the floor is mostly the radio's own noise: highest usable gain"
        elif all(steps[i].get("gain_db") is not None for i in ok):
            # The floor as seen at the antenna falls with more gain until the
            # radio's own noise no longer counts.
            seen = {i: steps[i]["floor_db"] - steps[i]["gain_db"] for i in ok}
            enough = min(i for i in ok if seen[i] <= min(seen.values()) + SHARE_DB)
        if enough is not None and enough > knee:
            pick = enough
            reason = (
                f"the floor rose {steps[pick]['floor_db'] - ref:.1f} dB, "
                "less than a tenth of it is the radio's own noise"
            )
        if snr_pick is not None and snr_pick > pick:
            pick = snr_pick
            reason = f"best SNR of the steady signals ({steps[pick]['snr_db']:.1f} dB)"
    if pick == ok[-1] and pick + 1 < len(steps) and not steps[pick + 1]["usable"]:
        reason += f"; the next step is not usable ({steps[pick + 1]['why']})"
    if steps[0]["clip_pct"] >= 0.01 or steps[0]["top_dbfs"] > -headroom_db:
        warnings.append("the lowest gain already overloads: a filter or attenuator would help")
    return pick, reason, warnings, steps


# -- radios ----------------------------------------------------------------------


class Converter:
    """A SoapySDR device that remembers how full its converter was. Once a filter has brought
    the samples down (hackrf.py), a clipped one no longer looks like it."""

    def __init__(self, dev):
        self.dev = dev
        self.seen: list[tuple[int, dict]] | None = None  # None: not asked for

    def readStream(self, stream, buffs, n, timeoutUs=100_000):
        sr = self.dev.readStream(stream, buffs, n, timeoutUs=timeoutUs)
        if self.seen is not None and sr.ret > 0:
            self.seen.append((sr.ret, full_scale(buffs[0][: sr.ret])))
        return sr

    def full_scale(self) -> dict:
        n = sum(k for k, _ in self.seen or ())
        if not n:
            return {}
        return {
            "top_dbfs": max(one["top_dbfs"] for _, one in self.seen),
            "clip_pct": sum(k * one["clip_pct"] for k, one in self.seen) / n,
        }


class SoapyCapture:
    """One radio opened once; gain changes between short captures.

    A HackRF runs with the filter and the rate that keep other stations out (hackrf.py), as
    in the tools that the gain is for."""

    def __init__(self, spec_text: str, freq: float, rate: float, settings: dict, soapy=None):
        if soapy is None:
            import SoapySDR as soapy  # type: ignore[import-not-found]
        from .devices import (
            OWN_RATES,
            bypass_unused_xb200,
            driver_settings,
            native_rate,
            parse_spec,
        )

        self.soapy = soapy
        spec = parse_spec(spec_text)
        self.kind = spec.kind
        settings = driver_settings({**spec.device.settings, **settings})
        self.rx = soapy.SOAPY_SDR_RX
        self.dev = soapy.Device(spec.soapy_args())
        if spec.kind in OWN_RATES:
            native_rate(spec.kind, self.dev, self.rx, rate)
        for k, v in settings.items():
            self.dev.writeSetting(k, str(v))
        bypass_unused_xb200(self.dev, spec.kind, freq, settings)
        times, width = hackrf.plan(rate) if spec.kind == "hackrf" else (1, 0.0)
        self.dev.setSampleRate(self.rx, 0, rate * times)
        confirm_rate(self.dev, self.rx, rate * times)
        if width:
            self.dev.setBandwidth(self.rx, 0, width)
        self.converter = Converter(self.dev) if times > 1 else None
        self.reader = hackrf.reader(self.converter or self.dev, times)
        self.rate = rate
        self.tune(freq)
        if self.dev.hasGainMode(self.rx, 0):
            self.dev.setGainMode(self.rx, 0, False)
        self.names = {n.lower(): n for n in self.dev.listGains(self.rx, 0)}
        self.stream = self.dev.setupStream(self.rx, soapy.SOAPY_SDR_CF32)
        self.mtu = int(self.dev.getStreamMTU(self.stream))
        self.dev.activateStream(self.stream)
        # Wait for samples before anything is changed. With a gain set right after the start, a
        # HackRF goes deaf in 1 of 10 to 50 starts, and the next program on it starts deaf too.
        self.dev.readStream(
            self.stream, [np.empty(self.mtu, np.complex64)], self.mtu, timeoutUs=500_000
        )
        self.loss = streamloss.Loss()  # in the captures that are measured

    def tune(self, freq: float) -> None:
        self.dev.setFrequency(self.rx, 0, freq)

    def set(self, cand: dict) -> None:
        if "gain" in cand:
            self.dev.setGain(self.rx, 0, float(cand["gain"]))
        for name, value in (cand.get("elements") or {}).items():
            real = self.names.get(str(name).lower())
            if real is None and self.kind == "hackrf" and str(name).lower() == "amp":
                raise ValueError("the HackRF driver does not expose the AMP gain control")
            if real is not None:
                self.dev.setGain(self.rx, 0, real, float(value))

    def grab(self, seconds: float) -> np.ndarray:
        """Samples taken after the last change of gain or frequency, and none from before it."""
        buf = np.empty(self.mtu, np.complex64)
        # A driver hands out whole transfers, 55 ms of a HackRF at 2.4 MS/s, and those that came
        # in since the last capture wait in front of them. So the clock counts, not the samples.
        fresh = time.monotonic() + SETTLE_S + self.mtu / self.rate
        while time.monotonic() < fresh:
            self.reader.readStream(self.stream, [buf], self.mtu, timeoutUs=500_000)
        if self.converter:
            self.converter.seen = []
        return self._read(int(self.rate * seconds), buf)

    def full_scale(self) -> dict:
        """The last capture as the converter saw it; empty when that is what grab() gave."""
        return self.converter.full_scale() if self.converter else {}

    def _read(self, n: int, buf) -> np.ndarray:
        out, have, deadline = [], 0, time.monotonic() + 3 + n / self.rate
        while have < n and time.monotonic() < deadline:
            want = min(self.mtu, n - have)
            sr = self.reader.readStream(self.stream, [buf], want, timeoutUs=500_000)
            if sr.ret > 0:
                out.append(buf[: sr.ret].copy())
                have += sr.ret
            if streamloss.told(sr):
                self.loss.overflow(time.monotonic())
        if not out:
            raise RuntimeError("the radio sends no samples")
        return np.concatenate(out)

    def close(self) -> None:
        try:
            self.dev.deactivateStream(self.stream)
            self.dev.closeStream(self.stream)
        except Exception:
            pass


class SimRadio:
    """A receiver model for tests and the dashboard demo.

    Antenna noise and signals go through a front end with a third-order
    nonlinearity (IIP3), then an ADC with its own noise floor that clips at
    full scale. 'quiet': a few weak carriers. 'busy': plus two strong
    carriers close together (a broadcast or paging transmitter nearby), whose
    intermodulation shows up before anything clips.
    """

    def __init__(self, rate: float, scenario: str = "quiet", seed: int = 1):
        self.rate = rate
        self.scenario = scenario
        self.rng = np.random.default_rng(seed)
        self.gain_db = 0.0
        self.freq = 0.0

    def tune(self, freq: float) -> None:
        self.freq = freq

    def set(self, cand: dict) -> None:
        self.gain_db = float(cand.get("total", cand.get("gain", 0.0)))

    def grab(self, seconds: float) -> np.ndarray:
        n = int(self.rate * seconds)
        t = np.arange(n) / self.rate
        rng = self.rng
        # Antenna-referred: noise -112 dBFS, weak carriers 12-24 dB over it.
        s = (rng.normal(0, 1, n) + 1j * rng.normal(0, 1, n)) * (10 ** (-112 / 20) / math.sqrt(2))
        for k, (off, lvl) in enumerate(((0.11, -100), (-0.23, -94), (0.31, -88))):
            s += 10 ** (lvl / 20) * np.exp(2j * np.pi * (off * self.rate * t + 0.3 * k))
        if self.scenario == "busy":
            for off in (0.05, 0.08):
                s += 10 ** (-58 / 20) * np.exp(2j * np.pi * off * self.rate * t)
        g = 10 ** (self.gain_db / 20)
        a = s * g
        iip3 = 10 ** (-20 / 20)  # output-referred third-order intercept (amplitude)
        y = a * (1 - (np.abs(a) ** 2) / (iip3**2) / 3)
        adc = (rng.normal(0, 1, n) + 1j * rng.normal(0, 1, n)) * (10 ** (-78 / 20) / math.sqrt(2))
        y = y + adc
        y = np.clip(y.real, -1, 1) + 1j * np.clip(y.imag, -1, 1)
        return y.astype(np.complex64)

    def close(self) -> None:
        pass


# -- the search --------------------------------------------------------------------


def default_ladder(kind: str) -> list[dict]:
    if kind == "simulate":
        lo, hi = 0.0, 60.0
    elif kind == "rtlsdr":
        return [{"gain": g, "gain_db": g, "total": g, "label": f"{g:g} dB"} for g in RTL_GAINS]
    elif kind == "airspy":  # steps of its linearity preset: register steps, not dB
        stages = [(n, gainenv.airspy_stages(n)) for n in range(gainenv.AIRSPY_TOP + 1)]
        return [
            {"elements": s, "total": sum(s.values()), "label": f"linearity {n}"} for n, s in stages
        ]
    elif kind == "hackrf":  # its stages one by one: an overall gain from 52 dB on takes the
        # amplifier too, which overloads first and breaks easily. The same as sdrbox/gainmodel.py.
        # The LNA first: at the same total it is never the worse share (issue 645).
        steps = [(lna, 16) for lna in range(0, 41, 8)] + [(40, v) for v in range(20, 61, 4)]
        steps += [(40, 62)]
        return [
            {
                "elements": {"AMP": 0, "LNA": lna, "VGA": vga},
                "gain_db": lna + vga,
                "total": lna + vga,
                "label": f"AMP 0 LNA {lna} VGA {vga}",
            }
            for lna, vga in steps
        ]
    else:
        from .devices import DEVICES

        lo, hi = DEVICES[kind].gain_range
        hi = min(hi, 62.0)
    step = 6.0 if kind == "airspyhf" else 3.0  # its attenuator has steps of 6 dB
    out, g = [], float(lo)
    while g <= hi + 1e-9:
        out.append({"gain": g, "gain_db": g, "total": g, "label": f"{g:g} dB"})
        g += step
    return out


def own_noise_step(kind: str):
    """A function from a step to the settings that leave only the radio's own
    noise in it, for radios whose steps are not in dB; None for the others."""
    if kind != "airspy":
        return None

    def own(cand: dict) -> dict | None:
        stages = {str(k).upper(): v for k, v in (cand.get("elements") or {}).items()}
        return {"elements": {"LNA": 0, "MIX": 0, "VGA": stages["VGA"]}} if "VGA" in stages else None

    return own


def coarse_plan(n: int, around: int | None = None, width: int = 3, count: int = 7) -> list[int]:
    if n <= count:
        return list(range(n))
    if around is not None and 0 <= around < n:
        lo, hi = max(0, around - width), min(n - 1, around + width)
        return sorted({0, *range(lo, hi + 1)})
    return sorted({round(i * (n - 1) / (count - 1)) for i in range(count)})


def run(radio, ladder: list[dict], centres: list[float], *, mode: str = "quick", dwell: float = 0.15,
        around: int | None = None, headroom_db: float = 3.0, knee_db: float = 4.0, emit=None,
        own=None) -> dict:  # fmt: skip
    """Walk the ladder on an open radio; returns the result dict.
    own: see own_noise_step."""
    t0 = time.monotonic()
    own_floor: dict[str, float] = {}
    done: dict[int, dict] = {}
    raw: dict[int, list[dict]] = {}
    sure: set[int] = set()  # steps measured more than once
    rtl = getattr(radio, "kind", None) == "rtlsdr"

    def total(i: int) -> float | None:
        v = ladder[i].get("total")
        return float(v) if v is not None else None

    def own_noise(i: int) -> float | None:
        quiet = own(ladder[i]) if own else None
        if quiet is None:
            return None
        key = json.dumps(quiet, sort_keys=True)
        if key not in own_floor:
            radio.set(quiet)
            samples = radio.grab(dwell)
            if len(samples) < NFFT or not np.isfinite(samples).all():
                raise ValueError("gain capture was short or non-finite")
            own_floor[key] = round(measure(samples)["floor_db"], 2)
        return own_floor[key]

    def capture(i: int) -> list[dict]:
        radio.set(ladder[i])
        parts = []
        for f in centres:
            if len(centres) > 1:
                radio.tune(f)
            samples = radio.grab(dwell)
            if len(samples) < NFFT or not np.isfinite(samples).all() or not samples.any():
                raise ValueError("gain capture was short, non-finite or silent")
            at_converter = getattr(radio, "full_scale", dict)()
            part = measure(samples, radio.rate) | at_converter
            if rtl:
                _omit_rtl_clock(part, f, radio.rate)
            parts.append(part)
        return parts

    def step(i: int) -> None:
        if i in done:
            return
        own_db = own_noise(i)
        take(i, capture(i), own_db)

    def take(i: int, parts: list[dict], own_db: float | None) -> None:
        raw[i] = parts
        row = {
            "index": i,
            "label": ladder[i].get("label") or str(i),
            "total": total(i),
            "gain_db": ladder[i].get("gain_db"),
            "floor_db": round(float(np.median([p["floor_db"] for p in parts])), 2),
            "floor_dbfs_hz": round(float(np.median([p["floor_dbfs_hz"] for p in parts])), 2),
            "peak_dbfs": round(max(p["peak_dbfs"] for p in parts), 2),
            "top_dbfs": round(max(p["top_dbfs"] for p in parts), 2),
            "clip_pct": round(max(p["clip_pct"] for p in parts), 4),
        }
        if own_db is not None:
            row["own_db"] = own_db
        snrs = [s for s in (_snr(p["psd"], p["floor_db"]) for p in parts) if s is not None]
        row["snr_db"] = round(float(np.mean(snrs)), 2) if snrs else None
        done[i] = row

    def link() -> list[dict]:
        order = sorted(done)
        for k, i in enumerate(order):
            row = done[i]
            row["im_spurs"], row["compressed"], row["signal_rise_db"] = 0, False, None
            if k == 0:
                continue
            j = order[k - 1]
            ti, tj = total(i), total(j)
            step_db = (ti - tj) if ti is not None and tj is not None else None
            in_db = ladder[i].get("gain_db") is not None
            cmp = [compare(a, b, step_db, in_db) for a, b in zip(raw[j], raw[i], strict=True)]
            row["im_spurs"] = max(c["im_spurs"] for c in cmp)
            above = [m for m in order[k + 1 :] if ti is not None and total(m) is not None]
            # At the last two RTL steps grows_on cannot find two more measurements.
            # Check the same signals after both steps have been remeasured. A
            # coarse jump or the end of a partial re-check is insufficient.
            check_snr = (
                rtl
                and in_db
                and i >= len(ladder) - 2
                and i == j + 1
                and i in sure
                and j in sure
                and step_db is not None
                and step_db <= RTL_STEP_DB
            )
            row["compressed"] = any(
                c["compressed"]
                and not grows_on(raw[i][n], [(raw[m][n], total(m) - ti) for m in above])
                and not (check_snr and _better_snr(raw[j][n], raw[i][n]))
                for n, c in enumerate(cmp)
            )
            rises = [c["signal_rise_db"] for c in cmp if c["signal_rise_db"] is not None]
            row["signal_rise_db"] = round(float(np.mean(rises)), 2) if rises else None
        return [dict(done[i]) for i in order]

    def judge():
        """Decide, but measure the steps again between which an overload starts:
        a signal that changed by itself looks the same in one capture of each."""
        while True:
            rows = link()
            at = overloaded_from(rows)
            again = set()
            if at:
                alone = rows[at]["im_spurs"] >= 2 or rows[at]["compressed"]
                again = {r["index"] for r in rows[at - 1 : at + (1 if alone else 2)]} - sure
            if not again:
                return decide(rows, headroom_db, knee_db)
            more = {i: [raw[i]] for i in sorted(again)}
            for _ in range(CONFIRM):
                for i, captures in more.items():
                    captures.append(capture(i))
            for i, captures in more.items():
                take(
                    i, [merge(list(c)) for c in zip(*captures, strict=True)], done[i].get("own_db")
                )
                sure.add(i)

    n = len(ladder)
    plan = list(range(n)) if mode == "full" else coarse_plan(n, around)
    for i in plan:
        step(i)
        if emit:
            emit({"event": "autotune-step", **done[i]})
    pos, reason, warnings, rows = judge()
    if own and max(done) < n - 1 and pos == len(rows) - 1:
        # A re-check around an old best that was far too low: look higher too.
        for i in coarse_plan(n):
            if i > max(plan):
                step(i)
                if emit:
                    emit({"event": "autotune-step", **done[i]})
        pos, reason, warnings, rows = judge()
    if mode != "full":
        # refine: the unmeasured rungs next to the pick
        chosen = rows[pos]["index"]
        measured = sorted(done)
        k = measured.index(chosen)
        lo = measured[k - 1] if k > 0 else chosen
        hi = measured[k + 1] if k + 1 < len(measured) else chosen
        extra = [i for i in range(lo + 1, hi) if i not in done]
        extra.sort(key=lambda i: abs(i - chosen))
        for i in extra[:6]:
            step(i)
            if emit:
                emit({"event": "autotune-step", **done[i]})
        if extra:
            pos, reason, warnings, rows = judge()
    best = rows[pos]
    return {
        "event": "autotune",
        "mode": mode,
        "best_index": best["index"],
        "best": {k: v for k, v in ladder[best["index"]].items()},
        "reason": reason,
        "warnings": warnings,
        "rate": radio.rate,
        "bins": NFFT,
        "enbw_bins": round(enbw_bins(np.hanning(NFFT)), 4),
        "floor_ref_dbfs_hz": rows[0]["floor_dbfs_hz"],
        "floor_dbfs_hz": best["floor_dbfs_hz"],
        "peak_dbfs": best["peak_dbfs"],
        "floor_ref_db": rows[0]["floor_db"],
        "floor_db": best["floor_db"],
        "rise_db": round(best["floor_db"] - rows[0]["floor_db"], 2),
        "snr_db": best["snr_db"],
        "headroom_db": round(-best["top_dbfs"], 2),
        **({"own_db": best["own_db"]} if "own_db" in best else {}),
        "steps": rows,
        "seconds": round(time.monotonic() - t0, 2),
    }


def cmd_autotune(args) -> int:
    from .devices import airspy_rate, parse_spec
    from .noisemap import centres as band_centres
    from .noisemap import parse_bands
    from .units import parse_hz

    freq = parse_hz(args.freq)
    own = {"airspyhf": 768e3, "sdrplay": 2e6}.get(args.device.partition(":")[0].lower(), 2.4e6)
    rate = parse_hz(args.rate) if args.rate is not None else own
    if args.band:
        (lo, hi) = parse_bands(args.band)[0]
    else:
        lo = hi = freq
    ladder = json.loads(args.candidates) if args.candidates else None
    kind = "simulate" if args.device == "simulate" else args.device.partition(":")[0].lower()
    if ladder is None:
        ladder = default_ladder(kind)
    if not isinstance(ladder, list) or not ladder:
        print("error: --candidates must be a non-empty JSON list", file=sys.stderr)
        return 2
    settings = {}
    for pair in args.setting or []:
        k, _, v = pair.partition("=")
        settings[k] = v
    if kind == "airspy" and args.rate is None:
        try:
            rate = airspy_rate(parse_spec(args.device).soapy_args())
        except ValueError as exc:
            print(json.dumps({"event": "autotune", "error": f"cannot open the radio: {exc}"}))
            return 1
    centres = [freq]
    if args.mode == "full" and hi > lo:
        cs = band_centres(lo, hi, rate)
        centres = cs if len(cs) <= 3 else [cs[0], cs[len(cs) // 2], cs[-1]]
    if kind == "simulate":
        radio = SimRadio(rate, args.scenario)
        radio.tune(centres[0])
    else:
        try:
            radio = SoapyCapture(args.device, centres[0], rate, settings)
        except Exception as exc:  # busy, unplugged, no SoapySDR module
            print(json.dumps({"event": "autotune", "error": f"cannot open the radio: {exc}"}))
            return 1
    try:
        res = run(
            radio,
            ladder,
            centres,
            mode=args.mode,
            dwell=args.dwell or (0.15 if args.mode == "quick" else 0.4),
            around=args.around,
            headroom_db=args.headroom,
            knee_db=args.knee,
            emit=(lambda d: print(json.dumps(d), flush=True)) if args.steps else None,
            own=own_noise_step(kind),
        )
    except Exception as exc:
        print(json.dumps({"event": "autotune", "error": str(exc)}))
        return 1
    finally:
        radio.close()
    res.update(device=args.device, freq=freq, rate=rate)
    loss = getattr(radio, "loss", None)  # none in a simulated one
    if loss is not None:
        res["overflows"] = loss.overflows
        if loss.any:
            res["warnings"].append(
                f"the radio lost samples {loss.overflows} time{'s' * (loss.overflows != 1)} "
                "during the test: a short signal "
                "can be missing from the levels. Test again with less running on this computer"
            )
    print(json.dumps(res), flush=True)
    return 0


def _run_cli(args) -> None:
    # The shared dispatcher ignores handler return values. Preserve the
    # structured JSON error for sdrbox and signal failure to shell callers.
    status = cmd_autotune(args)
    if status:
        raise SystemExit(status)


def add_parser(sub) -> None:
    p = sub.add_parser("autotune", help="best receive gain for a radio and band (receive only)")
    p.add_argument(
        "device", help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, or simulate"
    )
    p.add_argument("freq", help="frequency to tune at, e.g. 144.8M")
    p.add_argument("--band", help="start:stop; full mode measures across it")
    p.add_argument("--mode", choices=["quick", "full"], default="quick")
    p.add_argument(
        "--rate",
        help="sample rate (Airspy auto-detected, Airspy HF+ 768k, SDRplay 2M, otherwise 2.4M)",
    )
    p.add_argument("--dwell", type=float, help="seconds per capture (quick 0.15, full 0.4)")
    p.add_argument(
        "--candidates",
        help='JSON list of settings, least gain first: [{"elements": {"LNA": 8}, "total": 8, '
        '"gain_db": 8}, ...] ("gain_db" only when it is really dB)',
    )
    p.add_argument("--around", type=int, help="quick: start near this ladder index")
    p.add_argument("--headroom", type=float, default=3.0, help="dB kept under full scale")
    p.add_argument("--knee", type=float, default=4.0, help="floor rise (dB) that marks the knee")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.add_argument("--steps", action="store_true", help="print every measurement as it happens")
    p.add_argument("--scenario", choices=["quiet", "busy"], default="quiet", help="simulate only")
    p.set_defaults(fn=_run_cli)

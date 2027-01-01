"""Clock error (ppm) of a radio from a DAB+ broadcast: no generator needed.

DAB+ transmitters run on GPS-disciplined clocks (single-frequency networks
need it), so their timing and frequency are references good to far better
than 0.01 ppm. Switzerland has no 2G left for kalibrate, but DAB+ covers the
whole country. Two independent measurements come out of one recording:

    timing   frames arrive every 96 ms exactly and each starts with the same
             phase reference symbol; a radio whose clock runs fast counts
             too many samples per frame. Locating that symbol in every frame
             over a few seconds gives the sample-clock error with no
             ambiguity.
    carrier  the cyclic prefix of each symbol repeats its end; the phase
             between the two gives the frequency offset within +-500 Hz,
             and the timing estimate picks which 1 kHz step it is in.

On all four radios here the tuner and the ADC share one crystal, so both
should agree; if they do not, something (a converter LO, a bad reference
input) is in between. Analyse at 2.048 MS/s (DAB mode I native rate).
Live Airspy R2 and Mini streams are converted from 2.5 and 3 MS/s.

    sdrdsp calibrate dab rtlsdr:serial=00000001 --scan        strongest ensemble
    sdrdsp calibrate dab hackrf 12C --seconds 10
    sdrdsp calibrate dab airspy 12C --seconds 5
    sdrdsp calibrate dab simulate 12C --simulate-ppm 2.5      no radio needed
    sdrdsp calibrate dab file:dab.sigmf-meta                  a recording

ppm uses the convention of `sdrdsp bench` and the stations file: positive
when the radio's clock runs fast.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import asdict, dataclass

import numpy as np

from .streamloss import ms

RATE = 2.048e6
AIRSPY_MAX_SECONDS = 10  # at most 30 million native complex samples
# Gains to try when none is given. At 30 dB a weak ensemble stays below the HackRF's
# 8-bit steps, at 68 a strong one can be too much. Its amplifier is off in all three.
# An Airspy's 45 is every stage at its end: an R2 received a weak ensemble best
# there. 17 and 9 are steps of its preset (gainenv.py) with 31 and 15 in all, for
# stronger ones.
PROBE_GAINS = {"airspy": (45.0, 17.0, 9.0), "hackrf": (68.0, 48.0, 30.0)}
PROBE_SECONDS = 0.15
SCAN_LEVEL = 0.15  # a channel below this prefix correlation holds no ensemble
SCAN_TRIES = 3  # channels to measure when the best one gives no usable timing
SCAN_BUDGET = 60.0  # seconds after which a scan starts no further channel
USABLE_PPM = 0.2  # largest timing uncertainty that still says something
PRECISE_FRAMES, PRECISE_PPM = 20, 0.02  # from here the timing is the better value
TU = 2048  # useful symbol (samples at 2.048 MS/s): 1 kHz carrier spacing
TG = 504  # cyclic prefix
TS = TU + TG
TNULL = 2656
SYMBOLS = 76  # including the phase reference symbol
FRAME = TNULL + SYMBOLS * TS  # 196608 samples = 96 ms
CARRIERS = 1536

# Band III channel centres (MHz), ETSI EN 300 401.
CHANNELS = {
    "5A": 174.928, "5B": 176.640, "5C": 178.352, "5D": 180.064,
    "6A": 181.936, "6B": 183.648, "6C": 185.360, "6D": 187.072,
    "7A": 188.928, "7B": 190.640, "7C": 192.352, "7D": 194.064,
    "8A": 195.936, "8B": 197.648, "8C": 199.360, "8D": 201.072,
    "9A": 202.928, "9B": 204.640, "9C": 206.352, "9D": 208.064,
    "10A": 209.936, "10N": 210.096, "10B": 211.648, "10C": 213.360, "10D": 215.072,
    "11A": 216.928, "11N": 217.088, "11B": 218.640, "11C": 220.352, "11D": 222.064,
    "12A": 223.936, "12N": 224.096, "12B": 225.648, "12C": 227.360, "12D": 229.072,
    "13A": 230.784, "13B": 232.496, "13C": 234.208, "13D": 235.776, "13E": 237.488,
    "13F": 239.200,
}  # fmt: skip


def channel_hz(name: str) -> float:
    key = name.strip().upper()
    if key in CHANNELS:
        return CHANNELS[key] * 1e6
    from .units import parse_hz

    return parse_hz(name)


@dataclass
class DabResult:
    freq: float
    ppm: float | None  # the value for the stations file (timing once it is precise)
    ppm_timing: float | None
    ppm_carrier: float | None
    offset_hz: float | None  # where the ensemble appeared vs its nominal centre
    frames: int
    symbols: int
    timing_rms: float | None  # frame position misfit (samples)
    ppm_timing_err: float | None  # 1-sigma uncertainty of ppm_timing
    quality: float  # cyclic-prefix correlation, 0 (noise) .. 1 (clean DAB)
    agree: bool | None  # timing and carrier agree, see agreement()
    tone: bool = False  # every frame was covered by a steady tone
    jumped: int = 0  # frames left out: they arrived over another path
    tone_hz: float | None = None  # no result, and a narrow line stands here

    @property
    def usable(self) -> bool:
        return self.ppm is not None and self.ppm_timing_err <= USABLE_PPM and bool(self.agree)

    @property
    def beside(self) -> bool:
        """The clock is measured well, and the radio does not tune where that clock says."""
        return self.ppm is not None and self.ppm_timing_err <= PRECISE_PPM and not self.agree

    def to_dict(self) -> dict:
        d = asdict(self)
        for k in ("ppm", "ppm_timing", "ppm_carrier", "ppm_timing_err"):
            if d[k] is not None:
                d[k] = round(d[k], 3) + 0.0
        for k in ("offset_hz", "tone_hz"):
            if d[k] is not None:
                d[k] = round(d[k], 1)
        d["timing_rms"] = None if d["timing_rms"] is None else round(d["timing_rms"], 3)
        d["quality"] = round(d["quality"], 3)
        return {"event": "calibration", "method": "dab", **d}


def _without_dc(x: np.ndarray) -> np.ndarray:
    """A double-precision copy without its mean.

    Zero-IF radios (HackRF, bladeRF) add a DC spike at the centre of the
    recording. DAB has no carrier there, so nothing of the signal is lost.
    Removing it per frame also follows a slow drift.
    """
    x = np.asarray(x, np.complex128)  # long running sums need double precision
    return x - x.mean() if len(x) else x


def cp_metric(x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Cyclic-prefix correlation at every start n, and its normalised size."""
    x = _without_dc(x)
    prod = x[:-TU] * np.conj(x[TU:])
    c = np.concatenate([[0], np.cumsum(prod)])
    gamma = c[TG:] - c[:-TG]
    p = np.abs(x) ** 2
    e = np.concatenate([[0], np.cumsum(p)])
    energy = (e[TG : len(gamma) + TG] - e[: len(gamma)]) + (
        e[TG + TU : len(gamma) + TG + TU] - e[TU : len(gamma) + TU]
    )
    return gamma, 2 * np.abs(gamma) / np.maximum(energy, 1e-30)


# In a frame that starts at its null symbol: the starts whose window holds no prefix.
BETWEEN = (
    np.arange(SYMBOLS - 1)[:, None] * TS + np.arange(TNULL + TG + 40, TNULL + TS - TG - 40, 16)
).ravel()


def _without_tone(
    gamma: np.ndarray, norm: np.ndarray, between: np.ndarray | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """The correlation without what is the same at every start.

    A steady tone repeats itself after any delay, so it adds one constant to
    the whole correlation. The prefixes of DAB only add peaks, and most starts
    lie between them: the average of those is the tone. Without this a weak
    tone in noise scores like a weak ensemble, and a tone inside an ensemble
    pulls its carrier. `between` names those starts where the frame is known.
    """
    if between is None:
        some = gamma[::16]
        away = np.abs(some - complex(np.median(some.real), np.median(some.imag)))
        some = some[away <= np.median(away)]
    else:
        some = gamma[between]
    rest = gamma - some.mean()
    return rest, norm * np.abs(rest) / np.maximum(np.abs(gamma), 1e-30)


def tone_offset(x: np.ndarray) -> float | None:
    """Where a narrow line stands, in Hz from the centre, or None.

    The bins of noise and of DAB vary around their mean by 11 dB at most, over
    as many bins as this uses. A line 20 dB over it is something else."""
    x = _without_dc(x[: int(0.25 * RATE)])
    if len(x) < TS:
        return None
    power = np.abs(np.fft.fft(x * np.hanning(len(x)))) ** 2
    peak = int(np.argmax(power))
    if power[peak] < 100 * power.mean():
        return None
    return float(np.fft.fftfreq(len(x), 1 / RATE)[peak])


def null_starts(x: np.ndarray) -> list[int]:
    """Start of each frame's null symbol (power dip), one per whole frame."""

    # Only the initial search needs a whole frame. Keep the double-precision
    # scratch arrays bounded even for a long recording.
    def minimum(lo, hi):
        p = np.abs(_without_dc(x[lo : hi + TNULL - 1])) ** 2
        c = np.concatenate([[0], np.cumsum(p)])
        return lo + int(np.argmin(c[TNULL:] - c[:-TNULL]))

    if len(x) < FRAME + TNULL - 1:
        return []
    out = []
    pos = minimum(0, FRAME)
    while pos + FRAME <= len(x):
        pos = minimum(max(0, pos - 400), pos + 400)
        out.append(pos)
        pos += FRAME
    return out


def _locate(ref: np.ndarray, seg: np.ndarray) -> float:
    """Where `ref` starts inside `seg` (samples, sub-sample precision)."""
    from .tdoa import _refine

    m = 1 << math.ceil(math.log2(len(seg) + len(ref)))
    cross = np.fft.fft(seg, m) * np.conj(np.fft.fft(ref, m))
    corr = np.fft.ifft(cross)
    valid = len(seg) - len(ref) + 1
    k = int(np.argmax(np.abs(corr[:valid])))
    return _refine(corr, k)


def agreement(carrier: float, timing: float, err: float) -> bool:
    """0.2 ppm, or three standard errors of the timing up to 0.3 ppm.

    Without that end, a timing that is wrong and uncertain agrees with anything."""
    return bool(abs(carrier - timing) <= min(0.3, max(0.2, 3 * err)))


def _main_path(idx: np.ndarray, pos: np.ndarray) -> np.ndarray:
    """Which frames arrived over the path most of them used.

    Two transmitters of a network can be about equally strong. The position
    then jumps by their distance whenever the other one takes over, which a
    straight line through all frames would read as a clock error.
    """
    n = len(idx)
    if n < 4:
        return np.ones(n, bool)
    # Medians ignore a few jumps. The longer baseline keeps the slope exact
    # enough over the recording, and a jump only touches a quarter of the pairs.
    steps = np.diff(pos) / np.diff(idx)
    lag = max(1, n // 4)
    slope = np.median((pos[lag:] - pos[:-lag]) / (idx[lag:] - idx[:-lag]))
    jitter = 1.4826 * float(np.median(np.abs(steps - np.median(steps)))) / math.sqrt(2)
    limit = max(3.0, 5 * jitter)  # samples
    rest = pos - slope * idx
    keep = np.abs(rest - np.sort(rest)[n // 2]) <= limit
    for _ in range(3):
        if np.count_nonzero(keep) < 3:
            break
        line = np.polyfit(idx[keep], pos[keep], 1)
        again = np.abs(pos - np.polyval(line, idx)) <= limit
        if np.array_equal(again, keep):
            break
        keep = again
    return keep


def measure(x: np.ndarray, freq: float, rate: float = RATE) -> DabResult:
    """Both clock estimates from a recording centred on a DAB ensemble.

    Timing: the phase reference symbol (the first after each null) is the
    same in every frame, so each frame's copy is located against the first
    one by cross-correlation; the spacing of the copies is FRAME samples
    times (1 + clock error). Carrier: prefix phase, as described above.
    """
    if abs(rate - RATE) > 1:
        raise ValueError(f"record at 2.048 MS/s for DAB (got {rate / 1e6:g} MS/s)")
    x = np.asarray(x, np.complex64)
    nulls = []
    phases, quality = [], []
    starts = null_starts(x)
    for n0 in starts:
        # Prefix windows only need samples from this frame and 40 samples
        # of overlap. A whole 10 s capture at double precision can exceed 2 GiB.
        gamma, norm = cp_metric(x[n0 : n0 + FRAME + 40])
        if _continuous_tone(norm):
            continue
        gamma, norm = _without_tone(gamma, norm, BETWEEN)
        nulls.append(n0)
        for sym in range(SYMBOLS):
            k = TNULL + sym * TS
            lo, hi = k - 40, k + 40
            if lo < 0 or hi >= len(norm):
                continue
            j = lo + int(np.argmax(norm[lo:hi]))
            quality.append(norm[j])
            phases.append(gamma[j])
    q = float(np.median(quality)) if quality else 0.0
    margin = 200
    usable = [n0 for n0 in nulls if n0 + TNULL - margin >= 0 and n0 + TNULL + TS + margin <= len(x)]
    if len(usable) < 2 or q < SCAN_LEVEL:
        line = tone_offset(x)
        return DabResult(
            freq, None, None, None, None, len(nulls), len(phases), None, None, q, None,
            tone=bool(starts) and not nulls,
            tone_hz=None if line is None else freq + line,
        )  # fmt: skip
    p0 = usable[0] + TNULL
    ref = _without_dc(x[p0 : p0 + TS])
    idx, pos = [], []
    for n0 in usable:
        f = round((n0 - usable[0]) / FRAME)
        start = n0 + TNULL - margin
        pos.append(start + _locate(ref, _without_dc(x[start : start + TS + 2 * margin])))
        idx.append(f)
    idx_a, pos_a = np.array(idx, float), np.array(pos)
    keep = _main_path(idx_a, pos_a)
    jumped = len(idx) - int(np.count_nonzero(keep))
    if len(idx) - jumped < max(2, 0.4 * len(idx)):
        return DabResult(
            freq, None, None, None, None, len(nulls), len(phases), None, None, q, None,
            jumped=jumped,
        )  # fmt: skip
    idx_a, pos_a = idx_a[keep], pos_a[keep]
    slope, icpt = np.polyfit(idx_a, pos_a, 1)
    res = pos_a - (icpt + slope * idx_a)
    ppm_t = (slope / FRAME - 1) * 1e6
    if len(idx_a) > 2:
        sxx = float(np.sum((idx_a - idx_a.mean()) ** 2))
        ppm_t_err = float(np.sqrt(np.sum(res**2) / (len(idx_a) - 2) / sxx)) / FRAME * 1e6
    else:
        ppm_t_err = 0.05 / FRAME * 1e6  # two frames: a twentieth of a sample
    ppm_t_err = max(ppm_t_err, 0.002)
    # Fine offset within +-500 Hz from the prefix phase, the 1 kHz step from timing.
    g = np.sum(phases)
    frac = -math.atan2(g.imag, g.real) * rate / (2 * math.pi * TU)
    spacing = rate / TU
    predicted = -ppm_t * 1e-6 * freq
    k = round((predicted - frac) / spacing)
    offset = frac + k * spacing
    ppm_c = -offset / freq * 1e6
    # The carrier also contains the steps in which a tuner can be set, which
    # differ per channel. The timing does not, so it is the clock error once
    # it is precise. Too noisy to pick the 1 kHz step, it stands alone as well.
    precise = len(idx_a) >= PRECISE_FRAMES and ppm_t_err <= PRECISE_PPM
    sure = 3 * ppm_t_err * 1e-6 * freq < spacing / 2
    best = ppm_c if sure and not precise else ppm_t
    return DabResult(
        freq,
        best,
        ppm_t,
        ppm_c,
        offset,
        len(nulls),
        len(phases),
        float(np.sqrt(np.mean(res**2))),
        ppm_t_err,
        q,
        agreement(ppm_c, ppm_t, ppm_t_err),
        jumped=jumped,
    )


def synthesize(
    seconds: float, freq: float, clock_ppm: float = 0.0, snr_db: float = 20.0, seed: int = 5
) -> np.ndarray:
    """A DAB mode I-like signal as a radio clock_ppm fast would record it.

    Random QPSK on 1536 carriers, real frame layout (null, 76 symbols with
    prefixes). The radio's clock error shifts the ensemble by -freq*ppm and
    stretches time by (1 + ppm); both are applied, so `measure` must find
    clock_ppm twice.
    """
    rng = np.random.default_rng(seed)
    over = 4
    e = clock_ppm * 1e-6
    n_out = int(seconds * RATE)
    n_tx = int(n_out / (1 + e)) + 2 * FRAME
    frames = n_tx // FRAME + 1
    nfft = TU * over
    ks = np.concatenate([np.arange(-CARRIERS // 2, 0), np.arange(1, CARRIERS // 2 + 1)])
    idx = ks % nfft
    tx = np.zeros(frames * FRAME * over, np.complex64)
    prs = np.exp(1j * np.pi / 2 * np.random.default_rng(1).integers(0, 4, CARRIERS))
    for f in range(frames):
        base = (f * FRAME + TNULL) * over
        spec = np.zeros((SYMBOLS, nfft), complex)
        qpsk = (rng.integers(0, 2, (SYMBOLS, CARRIERS)) * 2 - 1) + 1j * (
            rng.integers(0, 2, (SYMBOLS, CARRIERS)) * 2 - 1
        )
        spec[:, idx] = qpsk
        spec[0, idx] = prs  # the phase reference symbol is the same in every frame
        sym = np.fft.ifft(spec, axis=1) * (nfft / math.sqrt(2 * CARRIERS))  # unit power
        for s in range(SYMBOLS):
            block = np.concatenate([sym[s, -TG * over :], sym[s]])
            tx[base + s * TS * over : base + (s + 1) * TS * over] = block
    # The radio samples at its own rate (1+e) and its LO sits freq*e high.
    t_rx = np.arange(n_out) / (RATE * (1 + e))  # true seconds of each radio sample
    start = 0.37 * FRAME / RATE  # start mid-frame, as a real recording would
    pos = (t_rx + start) * RATE * over
    i = pos.astype(np.int64)
    w = (pos - i).astype(np.float32)
    x = tx[i] * (1 - w) + tx[i + 1] * w
    x = x * np.exp(-2j * np.pi * freq * e * (t_rx + start)).astype(np.complex64)
    sigma = 10 ** (-snr_db / 20) / math.sqrt(2)
    x += (rng.normal(0, sigma, n_out) + 1j * rng.normal(0, sigma, n_out)).astype(np.complex64)
    return (x * 0.2).astype(np.complex64)


def _continuous_tone(norm: np.ndarray) -> bool:
    # A strong CW tone correlates at *every* lag position. A real DAB prefix
    # peaks only near each symbol boundary. cp_metric has removed the DC spike.
    return bool(np.median(norm[::16]) > 0.5)


def scan_score(x: np.ndarray) -> float:
    """How DAB-like a short recording is: median prefix correlation at symbol peaks."""
    gamma, norm = cp_metric(x)
    if len(norm) < TS * 4 or _continuous_tone(norm):
        return 0.0
    _, norm = _without_tone(gamma, norm)
    n = len(norm) // TS
    peaks = [norm[i * TS : (i + 1) * TS].max() for i in range(n)]
    return float(np.median(peaks))


def cmd_dab(args) -> int:
    from . import sigmf_io

    seconds = args.seconds
    if args.device.startswith("file:"):
        meta = sigmf_io.read_meta(args.device[5:])
        x = sigmf_io.read_samples(args.device[5:])
        result = measure(
            x,
            meta["frequency"] if not args.channel else channel_hz(args.channel),
            meta["sample_rate"],
        )
        print(json.dumps({**result.to_dict(), "device": args.device}))
        return 0
    if not 0 < seconds <= 20:
        raise ValueError("DAB capture needs a positive duration of at most 20 seconds")
    channel = args.channel
    names = ()
    if args.scan or not channel:
        names = args.only.split(",", len(CHANNELS)) if args.only else list(CHANNELS)
        if len(names) > len(CHANNELS):
            raise ValueError("DAB scan exceeds the number of channels in Band III")
    capture_rate = RATE
    gains: tuple = (None,)
    stages: dict[float, str] = {}  # what a gain meant on this radio, stage by stage
    lost = {"s": 0.0}  # what the last capture missed without a word of the driver
    mixer = {"tried": False, "restored": False}  # a HackRF's, written again at most once
    spec = None
    if args.device == "simulate":

        def grab(freq, secs, gain):
            return synthesize(secs, freq, args.simulate_ppm, seed=int(freq) % 1000)
    else:
        from .bench import stream_soapy
        from .devices import airspy_rate, parse_spec

        spec = parse_spec(args.device)
        dev = spec.device
        gains = (
            PROBE_GAINS.get(dev.driver, (dev.default_gain,)) if args.gain is None else (args.gain,)
        )
        settings = dict(dev.settings)
        for pair in args.setting or []:
            key, sep, value = pair.partition("=")
            if not key or not sep:
                raise SystemExit("--setting needs key=value")
            settings[key] = value
        if dev.driver == "airspy":
            if seconds > AIRSPY_MAX_SECONDS:
                raise ValueError("Airspy DAB capture is limited to 10 seconds. Use --seconds 10.")
            try:
                from scipy.signal import resample_poly
            except ImportError:
                raise ValueError("Airspy DAB requires SciPy in the sdrdsp environment.") from None
            capture_rate = airspy_rate(spec.soapy_args())
            if capture_rate not in (2.5e6, 3e6):
                raise ValueError("Airspy DAB needs an advertised 2.5 or 3 MS/s rate.")

        def grab(freq, secs, gain):
            stats, data = stream_soapy(
                spec.soapy_args(),
                freq,
                capture_rate,
                gain,
                settings,
                secs,
                keep=int(secs * capture_rate),
            )
            if stats.gain_stages:
                stages[gain] = stats.gain_stages
            if stats.errors or stats.overflows or stats.timeouts:
                raise SystemExit("error: discontinuous DAB capture, check USB load and sample rate")
            lost["s"] = stats.lost_s
            if stats.rate_configured is None or not math.isclose(
                stats.rate_configured, capture_rate, abs_tol=1
            ):
                raise SystemExit(
                    f"error: driver did not confirm the DAB sample rate of {capture_rate / 1e6:g} MS/s"
                )
            if capture_rate != RATE:
                if len(data) < secs * capture_rate * 0.95:
                    raise SystemExit("error: discontinuous DAB capture, too few Airspy samples")
                # The *nominal* rate ratio preserves the oscillator error. A
                # wall-clock rate here would bias the frame timing estimate.
                return resample_poly(data, int(RATE), int(capture_rate))
            return data

    def score(ch, gain):
        return round(scan_score(grab(channel_hz(ch), PROBE_SECONDS, gain)), 3)

    def capture(ch):
        # Weak signals need the highest gain, strong ones overload the radio there.
        gain = gains[0] if len(gains) == 1 else max(gains, key=lambda g: score(ch, g))
        # A gap that the driver keeps quiet about moves the frames behind it. They are
        # left out, or the result is too poor to be used: then once more.
        for again in (True, False):
            lost["s"] = 0.0
            result = measure(grab(channel_hz(ch), seconds, gain), channel_hz(ch))
            if not lost["s"] or result.usable:
                break
            print(
                f"sdrdsp: about {ms(lost['s'])} of signal missing in the DAB capture, which the "
                "radio's driver did not report: "
                + ("measuring again" if again else "a lower load or another USB port helps"),
                file=sys.stderr,
            )
        if result.beside and spec and not mixer["tried"]:
            from . import hackrf

            mixer["tried"] = True
            if hackrf.restore_for(spec):
                lost["s"] = 0.0
                result = measure(grab(channel_hz(ch), seconds, gain), channel_hz(ch))
                if result.usable:
                    mixer["restored"] = True
                    print(
                        "sdrdsp: this HackRF tuned beside every frequency. A setting of its "
                        "mixer was lost and is written again; now it tunes right.",
                        file=sys.stderr,
                    )
        return ch, gain, result, lost["s"]

    def rank(taken):
        r = taken[2]
        return r.usable, r.ppm is not None, -(r.ppm_timing_err or 0.0)

    scores = {}
    candidates = [channel]
    started = time.monotonic()
    if names:
        # A pass over Band III takes about 40 s on a HackRF: at most two.
        for gain in dict.fromkeys((gains[0], gains[-1])):
            scores = {ch: score(ch, gain) for ch in names}
            candidates = [ch for ch in names if scores[ch] >= SCAN_LEVEL]
            if candidates:
                break
        else:
            raise SystemExit("error: no DAB ensemble found (antenna for Band III connected?)")
        candidates = sorted(candidates, key=scores.get, reverse=True)[:SCAN_TRIES]
    taken = []
    for ch in candidates:
        # The best score can belong to a channel without a usable ensemble.
        if taken and time.monotonic() - started > SCAN_BUDGET:
            break
        taken.append(capture(ch))
        if taken[-1][2].usable:
            break
    channel, gain, result, missing = max(taken, key=rank)
    out = {
        **result.to_dict(),
        "device": args.device,
        "channel": channel.upper(),
        "capture_rate": capture_rate,
    }
    if gain is not None:
        out["gain"] = gain
        if gain in stages:
            out["gain_stages"] = stages[gain]
    if missing:
        out["lost_s"] = missing
    if mixer["restored"]:
        out["mixer_restored"] = True
    if scores:
        out["scan"] = scores
    if passed := [ch.upper() for ch, *_ in taken if ch != channel]:
        out["passed_over"] = passed
    print(json.dumps(out))
    return 0 if result.ppm is not None else 1


def add_parser(sub) -> None:
    p = sub.add_parser("calibrate", help="clock error (ppm) from a GPS-locked broadcast")
    csub = p.add_subparsers(dest="cal_cmd", required=True)
    d = csub.add_parser("dab", help="from a DAB+ ensemble (timing and carrier)")
    d.add_argument("device", help="rtlsdr[:serial=..], airspy, hackrf, bladerf, simulate, file:<x>")
    d.add_argument("channel", nargs="?", help="e.g. 12C, or a frequency (default: --scan)")
    d.add_argument("--scan", action="store_true", help="measure on the strongest ensemble")
    d.add_argument("--only", help="channels to scan, e.g. 7D,12C,12D")
    d.add_argument("--seconds", type=float, default=5.0, help="up to 20 s (10 s on Airspy)")
    d.add_argument(
        "--gain", type=float, help="dB (default: the radio's; Airspy and HackRF try three)"
    )
    d.add_argument("--setting", action="append", metavar="KEY=VALUE", help="Soapy setting")
    d.add_argument("--simulate-ppm", type=float, default=0.0, help=argparse.SUPPRESS)
    d.set_defaults(fn=cmd_dab)

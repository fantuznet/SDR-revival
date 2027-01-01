"""Steady carriers: what electronics near the antenna, or the radio itself, send all the time.

A clock, a switching supply or a screen near the antenna leaves narrow lines in the
spectrum that never stop. In a wide receiver they add to the noise, in a narrow one they
cover the channel they fall on. This measures one stretch of spectrum around a frequency,
as wide as the radio's sample rate, and says:

    floor_dbfs_hz   the noise, dBFS per Hz. It means something only next to another
                    measurement with the same radio, gain and band
    carriers        every line that was there in all looks (1.7 s at 2.4 MS/s):
                    where it is, how far it stands over the noise of a 12.5 kHz channel,
                    and its power as a share of all the noise in the stretch
    from            "outside" when it stays in place while the radio tunes a little away,
                    "radio" when it moves along: then no antenna brings it
    comb            whether lines sit on the multiples of a reference (10 MHz)

**The comb.** A reference of 10 MHz that leaks from its cable or its clock shows at its
multiples. The radio's own crystal is a little off, so they all seem to be off by the same
parts per million. It looks at the multiples next to the frequency and searches for one such
offset that fits several of them. How likely chance alone would do that is worked out from
the number of lines the looks hold, and stands in the result. A radio that runs from the same
reference has multiples of it inside: there the answer needs the cable off the radio.

    sdrdsp steady rtlsdr:serial=00000001 --freq 1090M
    sdrdsp steady airspy --freq 145M --gain 15 --comb 10M
    sdrdsp steady simulate --freq 1090M              no radio needed

One JSON line on stdout. Nothing is transmitted.
"""

from __future__ import annotations

import json
import math

import numpy as np

from .noisemap import ADC_BITS, ADC_MARGIN_DB, CLIP

SIZE = 1 << 16  # samples of one spectrum: 37 Hz a bin at 2.4 MS/s
LOOKS = 8  # a steady line stands in every one of them
SAMPLES = SIZE * LOOKS * 8  # 1.7 s at 2.4 MS/s
COMB_LOOKS = 4
COMB_SAMPLES = SIZE * COMB_LOOKS * 2
OVER = 8.0  # over the noise of a bin, in the weakest look
NARROW = 6.0  # over what is beside it
EDGE = 0.44  # of the rate, either side: the filter takes the rest
DC_HZ = 600.0  # the radio's own offset at the middle of its band
CHANNEL_HZ = 12_500.0
MOST = 24  # lines in the result
MULTIPLES = 6
REACH_PPM = 100.0  # how far a cheap crystal can be off
FIT_PPM = 1.5  # lines of one source agree this well
SAME_BINS = 3.0
CHANCE = 1e-3  # below this, chance is no explanation any more
GAINS = {
    "rtlsdr": 30.0,
    "airspy": 15.0,
    "airspyhf": 0.0,
    "hackrf": 68.0,
    "bladerf": 30.0,
    "sdrplay": 20.0,
}


def spectra(iq: np.ndarray, looks: int) -> np.ndarray:
    """Mean power per bin, one row per look, lowest frequency first. The bins of a row
    add up to the mean power of the samples."""
    from .fastfft import backend

    fft, keywords = backend()
    each = len(iq) // SIZE // looks
    if each < 1 or not np.isfinite(iq).all() or not iq.any():
        raise ValueError("the capture was too short, silent or not finite")
    window = np.hanning(SIZE).astype(np.float32)
    scale = float(np.sum(window**2)) * SIZE
    out = np.empty((looks, SIZE))
    for k in range(looks):
        total = np.zeros(SIZE)
        for j in range(k * each, (k + 1) * each):  # one at a time: a Pi has little memory
            total += np.abs(fft.fft(iq[j * SIZE : (j + 1) * SIZE] * window, **keywords)) ** 2
        out[k] = np.fft.fftshift(total / each / scale)
    return out


def noise(mean: np.ndarray) -> np.ndarray:
    """The noise around each bin: the middle value of its 32nd of the band."""
    return np.median(mean.reshape(32, -1), axis=1).repeat(SIZE // 32)


def lines(looks: np.ndarray, rate: float) -> list[dict]:
    """The steady lines: offset from the middle (Hz), power, and noise per Hz beside them."""
    mean, low = looks.mean(0), looks.min(0)
    floor = noise(mean)
    around = sum(np.roll(mean, k) for k in (-30, -20, -12, 12, 20, 30)) / 6
    offsets = (np.arange(SIZE) - SIZE // 2) * rate / SIZE
    high = (low > OVER * floor) & (mean > NARROW * around)
    high &= (np.abs(offsets) > DC_HZ) & (np.abs(offsets) < EDGE * rate)
    where = np.flatnonzero(high)
    out: list[dict] = []
    for k in where[np.argsort(-mean[where])].tolist():
        a, b, c = np.log(mean[k - 1 : k + 2])
        bin_ = k + 0.5 * (a - c) / min(a - 2 * b + c, -1e-9)
        if any(abs(bin_ - x["bin"]) < 12 for x in out):
            continue  # the foot of a stronger one
        power = float(np.sum(np.maximum(mean[k - 3 : k + 4] - floor[k], 0)))
        out.append(
            {
                "bin": bin_,
                "offset": (bin_ - SIZE // 2) * rate / SIZE,
                "power": power,
                "density": float(floor[k]) * SIZE / rate,
            }
        )
    return out


def _db(x: float) -> float:
    return 10 * math.log10(max(x, 1e-30))


def level(iq: np.ndarray, looks: np.ndarray, rate: float, bits: int | None) -> dict:
    """The noise and how full the converter is."""
    inside = slice(int(SIZE * (0.5 - EDGE)), int(SIZE * (0.5 + EDGE)))
    floor = float(np.median(looks.mean(0)[inside]))
    clip = float(np.mean((np.abs(iq.real) >= CLIP) | (np.abs(iq.imag) >= CLIP)) * 100)
    out = {
        "floor_dbfs_hz": round(_db(floor * SIZE / rate), 1),
        "top_dbfs": round(2 * _db(float(np.max(np.abs(iq)))), 1),
        "clip_pct": round(clip, 4),
    }
    if bits is not None:
        # The noise of rounding to `bits`, spread over the whole rate.
        own = 2 * (2.0 ** (1 - bits)) ** 2 / 12 / rate
        # A strong signal that clips presses the noise down: then this says nothing.
        out["adc_limited"] = clip < 0.01 and _db(floor * SIZE / rate) < _db(own) + ADC_MARGIN_DB
    return out


def compare(first: list[dict], second: list[dict], shift: float, rate: float) -> list[dict]:
    """The lines of the first look that are there in the second, tuned `shift` Hz higher.

    One that stands still on the air is `shift` lower in the band, one from the radio's own
    clocks does not move there. A mirrored one is the radio's work too."""
    same = SAME_BINS * rate / SIZE
    out = []
    for x in first:
        for y in second:
            if abs(10 * math.log10(x["power"] / y["power"])) > 10:
                continue
            if abs(y["offset"] - (x["offset"] - shift)) < same:
                out.append({**x, "from": "outside"})
            elif (
                abs(y["offset"] - x["offset"]) < same
                or abs(y["offset"] - x["offset"] - shift) < same
            ):
                out.append({**x, "from": "radio"})
            else:
                continue
            break
    return out


def multiples(freq: float, reference: float, able, own: float = 0.0) -> list[int]:
    """The multiples of the reference next to `freq` that the radio reaches. Those of its
    own crystal are left out: there it would find itself."""
    if not 1e6 <= reference <= 1e9:
        raise ValueError("the reference must be between 1 and 1000 MHz")
    middle = round(freq / reference)
    out = []
    for step in range(200):
        for n in {middle + step, middle - step}:
            f = n * reference
            if n < 2 or not able(f) or (own and abs((f + own / 2) % own - own / 2) < 5e5):
                continue
            out.append(n)
        if len(out) >= MULTIPLES:
            break
    return sorted(out, key=lambda n: abs(n * reference - freq))[:MULTIPLES]


def comb(looks: list[tuple[int, list[float], float]], reference: float) -> dict:
    """Do lines sit on the multiples? `looks`: multiple, line frequencies, width looked at.

    All lines of one reference are off by the same share. Tries every offset that a line
    near a multiple gives, and takes the one that fits the most multiples."""
    offers = []
    for n, found, _ in looks:
        for f in found:
            ppm = (f / (n * reference) - 1) * 1e6
            if abs(ppm) <= REACH_PPM:
                offers.append((n, ppm, f))
    best: list[tuple[int, float, float]] = []
    for _, ppm, _ in offers:
        near = {}
        for n, p, f in offers:
            if abs(p - ppm) <= FIT_PPM and (n not in near or abs(p - ppm) < abs(near[n][0] - ppm)):
                near[n] = (p, f)
        spread = sum(abs(p - ppm) for p, _ in near.values())
        kept = sum(abs(p - ppm) for _, p, _ in best)
        if len(near) > len(best) or (len(near) == len(best) and spread < kept):
            best = [(n, p, f) for n, (p, f) in near.items()]
    # By chance: lines spread evenly over what was looked at. For one offset, a multiple is
    # hit with this probability, and there are REACH / FIT offsets to choose from.
    hit = [
        min(1.0, len(found) * 2 * FIT_PPM * 1e-6 * n * reference / width)
        for n, found, width in looks
    ]
    many = [1.0]  # probability of exactly k hits
    for p in hit:
        many = [
            (many[k] if k < len(many) else 0) * (1 - p) + (many[k - 1] * p if k else 0)
            for k in range(len(many) + 1)
        ]
    chance = min(1.0, sum(many[max(len(best), 1) :]) * REACH_PPM / FIT_PPM)
    if len(best) >= 3 and chance < CHANCE:
        verdict = "yes"
    elif len(best) >= 2 and chance < 0.05:
        verdict = "likely"
    else:
        verdict, best = "no", []
    return {
        "reference": reference,
        "looked_at": [n * reference for n, _, _ in looks],
        "found": sorted(f for _, _, f in best),
        "ppm": round(float(np.median([p for _, p, _ in best])), 2) if best else None,
        "chance": float(f"{chance:.1g}"),
        "verdict": verdict,
    }


def measure(
    grab, freq: float, rate: float, *, bits=None, reference=0.0, able=None, own=0.0
) -> dict:
    """The whole check. `grab(tuned, samples)` gives samples of the radio."""
    tuned = freq - 0.1 * rate  # the frequency itself stays clear of the middle
    shift = 0.0371 * rate
    iq = grab(tuned, SAMPLES)
    looks = spectra(iq, LOOKS)
    out = level(iq, looks, rate, bits)
    first = lines(looks, rate)
    del iq
    second = lines(spectra(grab(tuned + shift, SAMPLES), LOOKS), rate)
    total = 10 ** (out["floor_dbfs_hz"] / 10) * rate
    found = compare(first, second, shift, rate)
    out["carriers"] = [
        {
            "freq": round(tuned + x["offset"], 1),
            "from": x["from"],
            "channel_db": round(_db(x["power"] / (x["density"] * CHANNEL_HZ)), 1),
            "noise_pct": float(f"{100 * x['power'] / total:.2g}"),
        }
        for x in found[:MOST]
    ]
    out["lines"] = len(found)
    out["span"] = [tuned - EDGE * rate, tuned + EDGE * rate]
    if reference:
        rows = []
        width = 2 * EDGE * rate
        for k, n in enumerate(multiples(freq, reference, able or (lambda f: True), own)):
            # A line of the radio's own stands at the same place of its band every time. From
            # another distance each time it cannot pass for a multiple.
            at = n * reference - (0.15 + 0.027 * k) * rate
            seen = lines(spectra(grab(at, COMB_SAMPLES), COMB_LOOKS), rate)
            rows.append((n, [at + x["offset"] for x in seen], width))
        out["comb"] = comb(rows, reference)
        ppm = out["comb"]["ppm"]
        for c in out["carriers"]:
            n = round(c["freq"] / reference)
            if (
                ppm is not None
                and n
                and abs((c["freq"] / (n * reference) - 1) * 1e6 - ppm) <= FIT_PPM
            ):
                c["multiple"] = n
    return out


# -- a made-up radio -----------------------------------------------------------------

DEMO_PPM = -67.0  # what the 10 MHz clock looked like on a real stick


def simulated(tuned: float, samples: int, rate: float, gain: float = 30.0) -> np.ndarray:
    """Noise, a leaking 10 MHz reference seen by a crystal that is off, a line of the radio's
    own, and a station that sends now and then."""
    rng = np.random.default_rng(int(tuned) % 99991)
    sigma = 10 ** ((-68 + 0.7 * gain) / 20) / math.sqrt(2)
    x = np.empty(samples, np.complex64)
    x.real = rng.normal(0, sigma, samples)
    x.imag = rng.normal(0, sigma, samples)
    power = 2 * sigma**2
    seen = 1 + DEMO_PPM * 1e-6
    tones = [
        (n * 10e6 * seen - tuned, 0.02 * (1 + n % 3), 0)
        for n in range(max(1, int((tuned - rate) / 10e6)), int((tuned + rate) / 10e6) + 2)
    ]
    tones.append((0.21 * rate, 0.004, 0))  # moves along with the tuning
    tones.append((round(tuned / 1e5) * 1e5 + 33e3 - tuned, 0.05, 1))
    t = np.arange(samples) / rate
    for offset, share, keyed in tones:
        if abs(offset) < rate / 2:
            tone = math.sqrt(share * power) * np.exp(2j * np.pi * offset * t)
            x += (tone * (np.sin(2 * np.pi * 1.3 * t) > 0) if keyed else tone).astype(np.complex64)
    return x


def cmd_steady(args) -> int:
    from .units import parse_hz

    freq = parse_hz(args.freq)
    reference = parse_hz(args.comb) if args.comb not in ("", "0", "off") else 0.0
    rate = parse_hz(args.rate) if args.rate else None
    bits, own, stages = None, 0.0, ""
    if args.device == "simulate":
        rate = rate or 2.4e6
        gain = 30.0 if args.gain is None else args.gain

        def grab(tuned, count):
            return simulated(tuned, count, rate, gain)

        def able(f):
            return 24e6 <= f <= 1.766e9

    else:
        from . import gainenv
        from .bench import stream_soapy
        from .devices import airspy_rate, check_tuning, parse_spec

        spec = parse_spec(args.device)
        if spec.kind == "file":
            raise ValueError("steady needs a radio, or simulate")
        if gainenv.from_env():
            raise ValueError(f"unset {gainenv.ENV}: the gain must be the same every time")
        dev, bits = spec.device, ADC_BITS.get(spec.kind)
        gain = GAINS.get(spec.kind, 20.0) if args.gain is None else args.gain
        low, high = dev.gain_range
        if not low <= gain <= high:
            raise ValueError(f"{spec.kind} gains must be between {low:g} and {high:g} dB")
        settings = dict(dev.settings)
        for pair in args.setting or []:
            k, sep, v = pair.partition("=")
            if not sep or not k:
                raise ValueError("--setting needs KEY=VALUE")
            settings[k] = v
        if rate is None:
            rate = airspy_rate(spec.soapy_args()) if spec.kind == "airspy" else dev.default_rate
        own = 28.8e6 if spec.kind == "rtlsdr" else 0.0

        def able(f):
            try:
                check_tuning(spec, f - 0.2 * rate, rate, settings)
            except ValueError:
                return False
            return True

        for f in (freq - 0.1 * rate, freq):
            check_tuning(spec, f, rate, settings)

        def grab(tuned, count):
            nonlocal stages
            try:
                stats, data = stream_soapy(
                    spec.soapy_args(), tuned, rate, gain, settings, count / rate, keep=count
                )
            except (RuntimeError, OSError, ImportError) as exc:
                raise ValueError(f"no samples at {tuned / 1e6:g} MHz: {exc}") from None
            stages = stats.gain_stages or stages
            actual = stats.rate_configured
            if actual is None or abs(actual - rate) > 1:
                raise ValueError(f"asked for {rate:g} S/s, the driver took {actual}")
            if stats.errors or stats.overflows or stats.timeouts or len(data) < count * 0.9:
                raise ValueError(
                    f"samples were lost at {tuned / 1e6:g} MHz ({len(data)} of {count}). "
                    "Check the load of the USB"
                )
            return data

    if not 2e5 <= rate <= 2e7:
        raise ValueError("choose a rate between 200 kS/s and 20 MS/s")
    row = measure(grab, freq, rate, bits=bits, reference=reference, able=able, own=own)
    row = {"event": "steady", "freq": freq, "rate": rate, "gain": gain, **row}
    if stages:
        row["gain_stages"] = stages
    print(json.dumps(row, allow_nan=False), flush=True)
    return 0


def add_parser(sub) -> None:
    p = sub.add_parser("steady", help="noise floor, and carriers that never stop")
    p.add_argument(
        "device", help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, or simulate"
    )
    p.add_argument("--freq", required=True, help="the frequency that matters to you, e.g. 1090M")
    p.add_argument("--gain", type=float, help="the same every time, by default as `sdrbox checkup`")
    p.add_argument("--rate", help="the radio's usual one by default")
    p.add_argument("--comb", default="10M", help="reference whose multiples to look for, or off")
    p.add_argument("--setting", action="append", metavar="KEY=VALUE")
    p.set_defaults(fn=cmd_steady)

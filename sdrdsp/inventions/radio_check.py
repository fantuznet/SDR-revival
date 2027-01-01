"""Radio self-test: frequency error, image rejection, phase noise, DC spike and spurs.

Record a few seconds of one clean carrier placed off the centre of the
band: a harmonic of the 10 MHz GPSDO, a signal generator, or the HackRF
transmitting into the Airspy through 60 dB or more of attenuators (behind
the TX guard, on an amateur band, with your callsign; never on the air).
From that one recording this module measures what a datasheet promises:

- frequency error in ppm against the carrier's true frequency;
- image rejection: an IQ radio with unequal I and Q paths shows a ghost
  of the carrier mirrored around the centre (the Airspy's digital IQ
  has almost none, a zero-IF HackRF some);
- phase noise in dBc/Hz at 1, 10 and 100 kHz from the carrier;
- the DC spike and other spurs above the noise floor;
- clipping, when the gain is too high.

Each check says pass or warn, or unknown when the carrier was too weak to
tell the radio from the noise, so the same recording made every month shows
a radio that is ageing or a cable that is failing. A station that carries
sound is refused: its own modulation would be measured, not the radio.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import cnoise, read_iq, rng

META = {
    "name": "radio-check",
    "title": "Radio self-test: ppm, image rejection, phase noise, spurs",
    "hardware": "Airspy R2 or HackRF, a clean carrier (GPSDO harmonic, generator, or HackRF into attenuators)",
    "input": "SigMF recording of one carrier off-centre, with its true frequency as an option",
    "inventiveness": 2,
    "usefulness": 5,
    "difficulty": 2,
    "summary": "A datasheet check of your radio from one recording of a clean carrier",
    "references": [
        ("Image rejection ratio (Wikipedia)", "https://en.wikipedia.org/wiki/Image_response"),
        ("Phase noise (Wikipedia)", "https://en.wikipedia.org/wiki/Phase_noise"),
    ],
}

# Below this a carrier is only a few steps of an 8-bit converter high. I and Q then see it
# with a gain of their own, which depends on where their offset sits between two steps, and
# a healthy HackRF shows a ghost almost as strong as the carrier (issue 313).
WEAK_DBFS = -35.0
LIMITS = {"ppm": 2.0, "image_rejection_db": 30.0, "dc_spike_dbfs": -20.0, "phase_noise_10k": -80.0}

CLEAN_SHARE = 0.5  # of the power within 100 kHz of a carrier that is the carrier itself


def spectrum(x: np.ndarray, rate: float, nfft: int = 65536) -> tuple[np.ndarray, np.ndarray, float]:
    """Averaged power spectrum (linear, per bin), frequencies, and the window's noise bandwidth (Hz)."""
    nfft = int(min(nfft, 1 << int(math.log2(max(len(x), 64)))))
    segs = len(x) // nfft
    w = np.blackman(nfft)
    p = np.zeros(nfft)
    for i in range(segs):
        p += np.abs(np.fft.fft(x[i * nfft : (i + 1) * nfft] * w)) ** 2
    p /= segs * w.sum() ** 2  # a full-scale tone -> its power
    enbw = rate * (w**2).sum() / w.sum() ** 2
    return np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate)), np.fft.fftshift(p), enbw


def _band_power(f, p, centre, half):
    sel = np.abs(f - centre) <= half
    return float(p[sel].sum()) if sel.any() else 0.0


def _grade(good: bool, buried: bool | None = False) -> str:
    """pass or warn; unknown when the noise, not the radio, set a bad figure."""
    return "pass" if good else "unknown" if buried else "warn"


def check(x: np.ndarray, rate: float, centre: float = 0.0, ref_hz: float | None = None) -> dict:
    x = np.asarray(x, np.complex128)
    if len(x) < 4096:
        raise ValueError(f"only {len(x)} samples: record a second or more of the carrier")
    f, p, enbw = spectrum(x, rate)
    df = f[1] - f[0]
    floor = float(np.median(p))
    away = np.abs(f) > 5 * df  # not the DC spike
    k = int(np.argmax(np.where(away, p, 0)))
    # Fine carrier frequency from the phase slope after removing the coarse estimate.
    t = np.arange(len(x)) / rate
    z = x * np.exp(-2j * np.pi * f[k] * t)
    m = max(1, int(rate / 2000))
    dec = z[: len(z) // m * m].reshape(-1, m).mean(axis=1)
    ph = np.unwrap(np.angle(dec))
    fine = float(np.polyfit(np.arange(len(ph)) * m / rate, ph, 1)[0] / (2 * np.pi))
    off = float(f[k] + fine)
    bins = enbw / df  # a tone spreads over this many bins' worth of power
    carrier = _band_power(f, p, f[k], 4 * df) / bins
    if not floor > 0 or carrier < 100 * floor / bins:
        raise ValueError("no clear carrier in the recording: is the generator on and off-centre?")
    # Modulation spreads a signal over far more than the line of a carrier.
    around = (np.abs(f - f[k]) < 100e3) & (np.abs(f) > 20 * df) & (np.abs(f + off) > 20 * df)
    share = carrier * bins / max(float((p[around] - floor).sum()), 1e-30)
    if share < CLEAN_SHARE:
        raise ValueError(
            f"the strongest signal, {off / 1e3:+.0f} kHz from the centre, is not a clean carrier "
            "(a station with sound or data?): use a generator or a harmonic of the GPSDO"
        )
    out = {
        "carrier_offset_hz": off,
        "carrier_dbfs": 10 * math.log10(max(carrier, 1e-30)),
        "noise_floor_dbfs_hz": 10 * math.log10(max(floor, 1e-30) / enbw),
        "snr_db_hz": 10 * math.log10(max(carrier / (floor / enbw), 1e-30)),
    }
    checks = {}
    if centre:
        out["carrier_hz"] = centre + off
    if ref_hz and centre:
        ppm = (centre + off - ref_hz) / ref_hz * 1e6
        out["ppm"] = ppm
        checks["ppm"] = "pass" if abs(ppm) <= LIMITS["ppm"] else "warn"
    image = _band_power(f, p, -off, 4 * df) / bins
    img_floor = floor * 9 / bins  # the same bins with no image in them
    out["image_rejection_db"] = 10 * math.log10(max(carrier, 1e-30) / max(image, 1e-30))
    if image < 4 * img_floor:  # lost in the noise: report the bound
        out["image_rejection_db"] = 10 * math.log10(carrier / img_floor)
        out["image_below_noise"] = True
    checks["image_rejection_db"] = _grade(
        out["image_rejection_db"] >= LIMITS["image_rejection_db"],
        out.get("image_below_noise") or out["carrier_dbfs"] < WEAK_DBFS,
    )
    dc = float(p[np.abs(f) <= 2 * df].max())
    out["dc_spike_db"] = 10 * math.log10(max(dc / floor, 1e-30))
    # Every zero-IF radio (HackRF, bladeRF) has a DC spike far above the noise of
    # one bin. It is a fault when it takes up the converter's range.
    out["dc_spike_dbfs"] = 10 * math.log10(max(dc, 1e-30))
    checks["dc_spike_dbfs"] = _grade(out["dc_spike_dbfs"] <= LIMITS["dc_spike_dbfs"])
    pn = {}
    for o in (1e3, 1e4, 1e5):
        if abs(off) + o < rate / 2 * 0.9 and o > 8 * df:
            side = np.abs(f - (f[k] + o)) <= max(o * 0.05, 2 * df)
            level = float(np.mean(p[side]))
            pn[f"{int(o / 1e3)}k"] = 10 * math.log10(max(level / enbw / carrier, 1e-30))
    out["phase_noise_dbc_hz"] = pn
    if "10k" in pn:
        buried = pn["10k"] < out["noise_floor_dbfs_hz"] - out["carrier_dbfs"] + 3
        checks["phase_noise_10k"] = _grade(pn["10k"] <= LIMITS["phase_noise_10k"], buried)
        if buried:
            out["phase_noise_note"] = (
                "at the noise floor: a stronger carrier would show the real figure"
            )
    # Spurs: narrow peaks well above the floor that are not the carrier, its image or DC.
    spurs = []
    loud = np.where(p > floor * 10**1.5)[0]
    for i in loud:
        fi = f[i]
        if abs(fi - f[k]) < max(2e3, 20 * df) or abs(fi + off) < 20 * df or abs(fi) < 20 * df:
            continue
        if p[i] < p[max(i - 1, 0)] or p[i] < p[min(i + 1, len(p) - 1)]:
            continue
        local = float(np.median(p[max(0, i - 64) : i + 65]))
        if p[i] < local * 10**1.5:  # a bump on a skirt, not a spur
            continue
        spurs.append(
            {"offset_hz": float(fi), "dbc": 10 * math.log10(p[i] / carrier)}
        )  # peak bin = tone power
    spurs.sort(key=lambda s: -s["dbc"])
    out["spurs"] = spurs[:8]
    clip = float(np.mean((np.abs(x.real) > 0.995) | (np.abs(x.imag) > 0.995)))
    out["clipped_percent"] = 100 * clip
    checks["clipping"] = "pass" if clip < 1e-4 else "warn"
    out["checks"] = checks
    found = set(checks.values())
    out["verdict"] = "warn" if "warn" in found else "incomplete" if "unknown" in found else "pass"
    if out["verdict"] == "incomplete":
        out["hint"] = (
            "the carrier is too weak for what is marked unknown: use more gain or a stronger one"
        )
    return out


def simulate(seed=1, rate=2.5e6, seconds=0.4, offset=200e3, ppm=1.2, gain_db=0.3, phase_deg=1.5):
    """A carrier with a clock error, IQ imbalance, phase noise, DC offset and one spur."""
    r = rng(seed)
    n = int(rate * seconds)
    centre = 100e6
    true = centre + offset
    f_seen = offset + true * ppm * 1e-6
    t = np.arange(n) / rate
    diffusion = 2.0  # rad^2/s: phase noise L(f) = D / (4 pi^2 f^2)
    phi = np.cumsum(r.normal(0, math.sqrt(diffusion / rate), n))
    s = 0.3 * np.exp(1j * (2 * np.pi * f_seen * t + phi))
    g = 10 ** (gain_db / 20)
    ph = math.radians(phase_deg)
    x = s.real + 1j * g * (s.real * math.sin(ph) + s.imag * math.cos(ph))  # Q path off
    x = x + 0.01 + 0.004j  # DC offset
    x = x + 3e-4 * np.exp(2j * np.pi * -612.5e3 * t)  # a spur
    x = x + cnoise(r, n, 1e-7)
    a = g * math.cos(ph)
    irr = 10 * math.log10((1 + 2 * a + g**2) / (1 - 2 * a + g**2))
    truth = {
        "ppm": ppm,
        "image_rejection_db": irr,
        "phase_noise_10k": 10 * math.log10(diffusion / (4 * math.pi**2 * 1e4**2)),
        "spur_hz": -612.5e3,
    }
    return x, rate, centre, true, truth


def demo(seed: int = 1) -> dict:
    x, rate, centre, true, truth = simulate(seed)
    res = check(x, rate, centre, true)
    res["truth"] = truth
    spur_found = any(abs(s["offset_hz"] - truth["spur_hz"]) < 200 for s in res["spurs"])
    res["ok"] = bool(
        abs(res["ppm"] - truth["ppm"]) < 0.02
        and abs(res["image_rejection_db"] - truth["image_rejection_db"]) < 1.5
        and abs(res["phase_noise_dbc_hz"]["10k"] - truth["phase_noise_10k"]) < 2
        and res["dc_spike_db"] > 20
        and spur_found
    )
    return res


def run(path: str, opts: dict) -> dict:
    seconds = float(opts.get("seconds", 2))
    if not 0 < seconds < 3600:
        raise ValueError(f"seconds={seconds:g}: give 0.1 to 60")
    iq, rate, centre = read_iq(path, int(seconds * 1e7))
    skip = int(0.05 * rate)  # the first milliseconds after tuning are not settled
    iq = iq[skip:]
    ref = float(opts["ref"]) if opts.get("ref") else None
    res = check(iq, rate, centre, ref)
    if ref is None:
        ask = "give the carrier's true frequency (--set ref=<Hz>) to get the ppm error"
        res["hint"] = f"{res['hint']}; {ask}" if "hint" in res else ask
    return res

"""Navigate like an aircraft: your bearing from a VOR, your side of an ILS.

A VOR beacon (108-118 MHz) sends two 30 Hz tones: one as amplitude
modulation whose phase rotates with direction, one as FM on a 9960 Hz
subcarrier that is the same everywhere. Their phase difference IS the
magnetic bearing ("radial") from the beacon to you. Two VORs give a
position fix without GPS. The ILS localizer of a runway is two
overlapping beams modulated at 90 Hz and 150 Hz; the difference in depth
of modulation (DDM) says how far left or right of the extended centreline
you are.

Both decoders work on an AM-demodulated channel, so any of the radios
works; look up the beacons' frequencies in the Swiss AIP (skyguide).
Receive only, as every aircraft does.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import analytic, fft_filter, rng, tone_phasor

META = {
    "name": "navaids",
    "title": "VOR radial and ILS localizer decoder",
    "hardware": "Any receiver, the airband/VHF antenna; two VORs in view for a fix",
    "input": "SigMF recording centred on the beacon (AM channel, >= 24 kS/s)",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 3,
    "summary": "Your magnetic bearing from a VOR and your offset from an ILS centreline, decoded from the beacons",
    "references": [
        ("VOR (Wikipedia)", "https://en.wikipedia.org/wiki/VHF_omnidirectional_range"),
        ("ILS (Wikipedia)", "https://en.wikipedia.org/wiki/Instrument_landing_system"),
    ],
}


def am_demod(iq: np.ndarray, rate: float, offset: float = 0.0, bw: float = 25e3) -> np.ndarray:
    x = fft_filter(iq, rate, offset - bw / 2, offset + bw / 2)
    env = np.abs(x)
    return env / env.mean() - 1  # modulation as a fraction of the carrier


def vor_radial(audio: np.ndarray, rate: float) -> dict:
    """Radial (deg) = phase of the 30 Hz FM reference minus the 30 Hz AM variable."""
    sec = int(rate) * (len(audio) // int(rate))  # whole seconds: 30 Hz fits exactly
    audio = audio[:sec]
    var = fft_filter(audio, rate, 20, 40)
    sub = fft_filter(audio, rate, 9960 - 700, 9960 + 700)
    phase = np.unwrap(np.angle(analytic(sub)))
    inst = np.diff(phase) * rate / (2 * np.pi) - 9960
    inst = np.append(inst, inst[-1])
    ref = fft_filter(inst, rate, 20, 40)
    pv = tone_phasor(var, rate, 30.0)
    pr = tone_phasor(ref, rate, 30.0)
    radial = (math.degrees(np.angle(pr) - np.angle(pv))) % 360
    return {
        "radial_deg": radial,
        "am30_depth": abs(pv),
        "fm_deviation_hz": abs(pr),
        "valid": bool(abs(pv) > 0.1 and 300 < abs(pr) < 700),
    }


def ils_ddm(audio: np.ndarray, rate: float) -> dict:
    """Difference in depth of modulation; positive = 90 Hz dominates (left of course)."""
    sec = int(rate) * max(1, len(audio) // int(rate))
    a = audio[:sec]
    m90, m150 = abs(tone_phasor(a, rate, 90.0)), abs(tone_phasor(a, rate, 150.0))
    ddm = m90 - m150
    side = "on course" if abs(ddm) < 0.005 else ("left" if ddm > 0 else "right")
    # the localizer is built so that DDM 0.155 is at the edge of the course sector
    return {"m90": m90, "m150": m150, "ddm": ddm, "side": side, "full_scale": ddm / 0.155}


def simulate_vor(radial_deg=137.0, rate=48000.0, seconds=2.0, seed=1):
    r = rng(seed)
    t = np.arange(int(rate * seconds)) / rate
    w = 2 * np.pi * 30 * t
    sub_phase = 2 * np.pi * 9960 * t + (480 / 30) * np.sin(w)  # FM 480 Hz deviation
    m = (
        0.3 * np.cos(w - math.radians(radial_deg))
        + 0.3 * np.cos(sub_phase)
        + 0.1 * np.cos(2 * np.pi * 1020 * t)  # Morse ident tone
    )
    iq = (1 + m) * np.exp(1j * r.uniform(0, 6.28)) + 0.02 * (
        r.normal(size=len(t)) + 1j * r.normal(size=len(t))
    )
    return iq, rate


def simulate_ils(m90=0.24, m150=0.16, rate=24000.0, seconds=1.0, seed=1):
    r = rng(seed)
    t = np.arange(int(rate * seconds)) / rate
    a = 1 + m90 * np.sin(2 * np.pi * 90 * t) + m150 * np.sin(2 * np.pi * 150 * t)
    return a + 0.01 * r.normal(size=len(t)) + 0j, rate


def demo(seed: int = 1) -> dict:
    iq, rate = simulate_vor(137.0, seed=seed)
    vor = vor_radial(am_demod(iq, rate), rate)
    iq2, rate2 = simulate_ils(seed=seed)
    ils = ils_ddm(am_demod(iq2, rate2, bw=2000), rate2)
    err = abs((vor["radial_deg"] - 137.0 + 180) % 360 - 180)
    return {
        "truth": {"radial_deg": 137.0, "ddm": 0.08},
        "vor": vor,
        "ils": ils,
        "ok": bool(vor["valid"] and err < 1.0 and abs(ils["ddm"] - 0.08) < 0.005),
    }


def run(path: str, opts: dict) -> dict:
    from ._common import read_iq

    iq, rate, _ = read_iq(path)
    audio = am_demod(iq, rate, float(opts.get("offset", 0)))
    if opts.get("kind", "vor") == "ils":
        return ils_ddm(audio, rate)
    return vor_radial(audio, rate)

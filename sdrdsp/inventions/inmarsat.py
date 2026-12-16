"""Inmarsat: watch a geostationary satellite wobble, and read the safety broadcasts.

Two experiments on the L-band (about 1.54 GHz) signals of the Inmarsat
satellite over Europe, with the Airspy or HackRF and a small patch or helix
antenna pointed south-east:

1. **Doppler wobble.** A "geostationary" satellite is never quite still:
   a small orbital inclination and eccentricity make it trace a figure of
   eight once per sidereal day (23 h 56 min). Its carrier's Doppler shift
   follows a sine with that period. With the GPSDO locking the receiver,
   two days of carrier frequency give the wobble's line-of-sight speed and
   an inclination-equivalent angle: orbital mechanics from your balcony.

2. **EGC SafetyNET.** The STD-C network broadcasts Enhanced Group Calls:
   navigational warnings, weather forecasts and search-and-rescue alerts
   for ships (NAVAREA and METAREA bulletins). These are public safety
   broadcasts. Decoders such as stdcdec/Scytale-C also print private
   ship-to-shore messages; this module counts those and drops them, so
   their content is never stored or shown (Swiss and French law forbid
   using non-public traffic).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict

import numpy as np

from ._common import C, rng

META = {
    "name": "inmarsat",
    "title": "Inmarsat: geostationary wobble from Doppler, EGC safety broadcasts",
    "hardware": "Airspy R2 or HackRF + L-band patch/helix and LNA (1.5 GHz); GPSDO for the Doppler study",
    "input": "CSV of t (s), carrier frequency (Hz); or decoder JSON lines (EGC)",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 3,
    "summary": "Measure a geostationary satellite's daily wobble and keep the public maritime safety bulletins",
    "references": [
        (
            "GMDSS (Wikipedia)",
            "https://en.wikipedia.org/wiki/Global_Maritime_Distress_and_Safety_System",
        ),
        (
            "Inmarsat (Wikipedia)",
            "https://en.wikipedia.org/wiki/Inmarsat",
        ),
    ],
}

SIDEREAL_DAY = 86164.0905
R_GEO = 42_164_000.0
OMEGA = 2 * math.pi / SIDEREAL_DAY


def fit_wobble(t: np.ndarray, f: np.ndarray, period: float = SIDEREAL_DAY) -> dict:
    """Least squares: f = f0 + drift t + A sin(w t) + B cos(w t) + harmonic (eccentricity)."""
    w = 2 * np.pi / period
    cols = [
        np.ones_like(t),
        t - t.mean(),
        np.sin(w * t),
        np.cos(w * t),
        np.sin(2 * w * t),
        np.cos(2 * w * t),
    ]
    a = np.stack(cols, axis=1)
    coef, *_ = np.linalg.lstsq(a, f, rcond=None)
    resid = f - a @ coef
    f0 = coef[0]
    amp = math.hypot(coef[2], coef[3])
    v = amp * C / f0
    return {
        "f0_hz": float(f0),
        "drift_hz_per_day": float(coef[1] * 86400),
        "doppler_amplitude_hz": amp,
        "los_speed_amplitude_ms": v,
        "inclination_equiv_deg": math.degrees(v / (OMEGA * R_GEO)),
        "phase_deg": math.degrees(math.atan2(coef[3], coef[2])) % 360,
        "residual_hz": float(np.std(resid)),
        "note": "inclination_equiv assumes the north-south motion is fully along the line of sight; it is a lower bound",
    }


EGC_TOPICS = [
    ("navigational warning", ("navarea", "nav warning", "navigational", "wreck", "buoy", "light ")),
    ("meteorological", ("metarea", "gale", "storm", "forecast", "wind", "sea state")),
    ("search and rescue", ("sar", "mayday", "distress", "overdue", "missing")),
    ("piracy", ("piracy", "pirate", "armed robbery")),
]


def topic(text: str) -> str:
    t = text.lower()
    return next((name for name, keys in EGC_TOPICS if any(k in t for k in keys)), "other")


def egc(records: list[dict]) -> dict:
    """Keep EGC broadcasts; count and drop everything addressed to someone."""
    kept, dropped = [], 0
    topics: dict[str, int] = defaultdict(int)
    for r in records:
        kind = str(r.get("type", "")).lower()
        if kind != "egc":
            dropped += 1
            continue
        text = str(r.get("text", ""))
        tp = topic(text)
        topics[tp] += 1
        area = (
            r.get("area")
            or (re.search(r"(NAVAREA|METAREA)\s*([IVX]+|\d+)", text, re.I) or [None])[0]
        )
        kept.append(
            {
                "time": r.get("time"),
                "service": r.get("service", "SafetyNET"),
                "priority": r.get("priority", "routine"),
                "area": area,
                "topic": tp,
                "text": text[:2000],
            }
        )
    return {"egc": kept, "by_topic": dict(topics), "private_dropped": dropped}


def simulate_doppler(seed=1, hours=48, f0=1_541_450_000.0, incl_deg=1.2, los=0.7):
    r = rng(seed)
    t = np.arange(0, hours * 3600, 60.0)
    v = los * OMEGA * R_GEO * math.radians(incl_deg) * np.sin(OMEGA * t + 0.8)
    v += 1.5 * np.sin(2 * OMEGA * t)  # a little eccentricity
    f = f0 * (1 - v / C) + 0.5 * t / 86400 + r.normal(0, 3, len(t))  # GPSDO drift is tiny
    return t, f, {"los_speed_amplitude_ms": los * OMEGA * R_GEO * math.radians(incl_deg)}


def simulate_egc():
    return [
        {"type": "egc", "service": "SafetyNET", "priority": "safety", "text": "NAVAREA III 0412/26 WESTERN MEDITERRANEAN. UNLIT BUOY ADRIFT 41-10N 005-20E."},
        {"type": "egc", "service": "SafetyNET", "text": "METAREA III GALE WARNING: NORTHWEST 8 IN GULF OF LION."},
        {"type": "egc", "service": "SafetyNET", "priority": "distress", "text": "SAR: VESSEL OVERDUE, ALL SHIPS KEEP A SHARP LOOKOUT"},
        {"type": "message", "from": "a ship", "to": "a company", "text": "private: must never be kept"},
        {"type": "message", "text": "another private one"},
    ]  # fmt: skip


def demo(seed: int = 1) -> dict:
    t, f, truth = simulate_doppler(seed)
    w = fit_wobble(t, f)
    e = egc(simulate_egc())
    private_leaked = any("private" in m["text"] for m in e["egc"])
    return {
        "wobble": w,
        "egc": e,
        "truth": truth,
        "ok": bool(
            abs(w["los_speed_amplitude_ms"] - truth["los_speed_amplitude_ms"]) < 0.5
            and e["private_dropped"] == 2
            and not private_leaked
            and e["by_topic"]
            == {"navigational warning": 1, "meteorological": 1, "search and rescue": 1}
        ),
    }


def run(path: str, opts: dict) -> dict:
    if str(path).endswith(".csv"):
        from ._common import read_csv2

        t, f = read_csv2(path)
        return fit_wobble(t, f)
    from ._common import read_jsonl

    return egc(read_jsonl(path))

"""How a quartz crystal feels the temperature: warm-up and ppm per degree.

Every radio's frequency comes from a quartz crystal (or a TCXO that tries to
correct one). Quartz is piezoelectric and its resonance shifts with
temperature: an AT-cut crystal follows a cubic curve with a flat "turnover"
near room temperature, a cheap crystal drifts tens of ppm, a TCXO a few
tenths. Log the radio's frequency error against the GPSDO (`clocks`
experiment or `sdrbox calibrate ppm`) together with a temperature (a USB
thermometer taped to the case, or `sensors`), from a cold start:

- the warm-up curve is an exponential: its time constant says how long to
  wait before a TDOA or hydrogen-line run;
- error versus temperature gives the coefficient (ppm per degree) and the
  turnover temperature: solid-state physics with a dongle and a hair dryer.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import rng

META = {
    "name": "crystal-tempco",
    "title": "Quartz crystal warm-up and temperature coefficient",
    "hardware": "GPSDO as reference, each radio in turn, a USB thermometer on the case (and a hair dryer)",
    "input": "CSV of t (s), error (ppm), temperature (°C)",
    "inventiveness": 3,
    "usefulness": 4,
    "difficulty": 1,
    "summary": "Warm-up time constant and ppm per degree of every radio's oscillator",
    "references": [
        (
            "Crystal oscillator temperature behaviour (Wikipedia)",
            "https://en.wikipedia.org/wiki/Crystal_oscillator#Temperature_effects",
        ),
        ("Allan deviation (NIST)", "https://tf.nist.gov/general/pdf/2220.pdf"),
    ],
}


def warmup(t: np.ndarray, ppm: np.ndarray) -> dict:
    """Fit ppm(t) = final + (start - final) exp(-t / tau) by scanning tau."""
    best = None
    for tau in np.geomspace(10, max(20.0, t[-1] - t[0]), 200):
        e = np.exp(-(t - t[0]) / tau)
        a = np.stack([np.ones_like(e), e], axis=1)
        coef, *_ = np.linalg.lstsq(a, ppm, rcond=None)
        err = float(np.sum((a @ coef - ppm) ** 2))
        if best is None or err < best[0]:
            best = (err, tau, coef)
    _, tau, coef = best
    return {
        "tau_s": float(tau),
        "final_ppm": float(coef[0]),
        "start_ppm": float(coef[0] + coef[1]),
        "settled_within_0_1ppm_s": float(tau * math.log(max(abs(coef[1]) / 0.1, 1.0))),
    }


def tempco(temp_c: np.ndarray, ppm: np.ndarray) -> dict:
    """Cubic fit of error vs temperature; slope at 25 °C and the turnover point."""
    x = temp_c - 25.0
    coef = np.polyfit(x, ppm, 3)  # c3 x^3 + c2 x^2 + c1 x + c0
    slope = np.polyder(coef)
    roots = [float(r.real) + 25 for r in np.roots(slope) if abs(r.imag) < 1e-9]
    in_range = [r for r in roots if temp_c.min() - 10 <= r <= temp_c.max() + 10]
    return {
        "ppm_per_c_at_25": float(np.polyval(slope, 0.0)),
        "turnover_c": sorted(in_range),
        "span_ppm": float(ppm.max() - ppm.min()),
        "residual_ppm": float(np.std(ppm - np.polyval(coef, x))),
    }


def analyse(t, ppm, temp_c) -> dict:
    return {"warmup": warmup(t, ppm), "tempco": tempco(temp_c, ppm)}


def simulate(seed=1, minutes=90, kind="crystal"):
    """Cold start: the case warms from 18 to 41 °C; an AT-cut cubic with its inflection at 28 °C
    (turnover points at about 17 and 39 °C)."""
    r = rng(seed)
    t = np.arange(0, minutes * 60, 10.0)
    temp = 18 + 23 * (1 - np.exp(-t / 900))
    scale = 1.0 if kind == "crystal" else 0.02
    x = temp - 28
    ppm = 12 + scale * (0.0001 * x**3 - 0.035 * x) + r.normal(0, 0.01, len(t))
    return t, ppm, temp


def demo(seed: int = 1) -> dict:
    t, ppm, temp = simulate(seed)
    res = analyse(t, ppm, temp)
    # truth: d/dT at 25 °C = 3e-4 * 9 - 0.035 = -0.0323 ppm/°C; turnovers 28 -+ 10.8 °C;
    # the case warms with tau = 900 s, the frequency (a cubic of it) a little faster
    res["truth"] = {"ppm_per_c_at_25": -0.0323, "turnover_c": [17.2, 38.8], "case_tau_s": 900}
    turns = res["tempco"]["turnover_c"]
    res["ok"] = bool(
        abs(res["tempco"]["ppm_per_c_at_25"] + 0.0323) < 0.003
        and any(abs(x - 17.2) < 1.5 for x in turns)
        and 300 < res["warmup"]["tau_s"] < 1300
    )
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    rows = []
    for line in Path(path).read_text().splitlines():
        try:
            a, b, c = (float(x) for x in line.split(",")[:3])
            rows.append((a, b, c))
        except ValueError:
            continue
    arr = np.array([r for r in rows if all(np.isfinite(r))]).reshape(-1, 3)
    if len(arr) < 10:
        raise ValueError(f"only {len(arr)} rows of t,ppm,temp: log for an hour or more")
    return analyse(arr[:, 0], arr[:, 1], arr[:, 2])

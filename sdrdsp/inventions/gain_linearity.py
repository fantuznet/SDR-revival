"""Gain linearity: where your radio starts to compress, and its dynamic range.

Feed a carrier in steps of known level (a step attenuator after a signal
generator, or the HackRF transmitting into the Airspy through attenuators:
behind the TX guard, amateur band, callsign, never on the air) and write
down what the radio reports. A perfect receiver's output follows the input
dB for dB. A real one has a noise floor at the bottom and compresses at the
top: the 1 dB compression point is where the output has fallen 1 dB below
the straight line. Between the two lies the dynamic range, and it moves
with the gain setting: a third column with the gain lets one run compare
the Airspy's linearity/sensitivity presets or the HackRF's LNA and VGA
steps, and pick the one that suits a strong-signal site.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from ._common import rng

META = {
    "name": "gain-linearity",
    "title": "Gain linearity: 1 dB compression and dynamic range per gain setting",
    "hardware": "Airspy R2 or HackRF, a carrier and a step attenuator (or HackRF TX into attenuators)",
    "input": "CSV of input level (dB), measured level (dBFS)[, gain setting]",
    "inventiveness": 2,
    "usefulness": 4,
    "difficulty": 2,
    "summary": "The 1 dB compression point, noise floor and usable range of each gain setting",
    "references": [
        ("Gain compression (Wikipedia)", "https://en.wikipedia.org/wiki/Gain_compression"),
        (
            "Spurious-free dynamic range (Wikipedia)",
            "https://en.wikipedia.org/wiki/Spurious-free_dynamic_range",
        ),
    ],
}


def analyse_series(pin: np.ndarray, pout: np.ndarray) -> dict:
    """Fit the linear middle, find the floor below and 1 dB compression above."""
    order = np.argsort(pin)
    pin, pout = np.asarray(pin, float)[order], np.asarray(pout, float)[order]
    if len(pin) < 5:
        raise ValueError("need five or more level steps for a linearity curve")
    slope = np.gradient(pout, pin)
    lin = np.abs(slope - 1) < 0.25  # steps where 1 dB in gives 1 dB out
    if lin.sum() < 3:
        raise ValueError("no linear region found: are the input levels in dB, and going up?")
    gain = float(np.median((pout - pin)[lin]))
    for _ in range(3):  # tighten: only points on the line decide the gain
        lin = np.abs(pout - pin - gain) < 0.5
        if lin.sum() < 3:
            raise ValueError("no linear region found: the steps are too noisy")
        gain = float(np.median((pout - pin)[lin]))
    err = pout - (pin + gain)
    out = {
        "gain_db": gain,
        "linear_from_db": float(pin[lin].min()),
        "linear_to_db": float(pin[lin].max()),
    }
    # Floor: below the line the output stays up; take the signal away to see the noise.
    low = (pin < pin[lin].min()) & (err > 1.0)
    if low.any():
        noise = 10 ** (pout[low] / 10) - 10 ** ((pin[low] + gain) / 10)
        out["floor_dbfs"] = float(10 * np.log10(np.median(noise)))
    else:
        out["floor_dbfs"] = None
    # 1 dB compression: first input above the linear region where err <= -1 dB.
    above = np.where((pin > pin[lin].max() - 1e-9) & (err <= -1.0))[0]
    if len(above):
        i = int(above[0])
        x0, x1, e0, e1 = pin[i - 1], pin[i], err[i - 1], err[i]
        p1 = float(x0 + (-1.0 - e0) * (x1 - x0) / (e1 - e0)) if e1 != e0 else float(x1)
        out["p1db_input_db"] = p1
        out["p1db_output_dbfs"] = p1 + gain - 1.0
        if out["floor_dbfs"] is not None:
            out["dynamic_range_db"] = out["p1db_output_dbfs"] - out["floor_dbfs"]
    else:
        out["p1db_input_db"] = None
        out["note"] = "no compression seen: step the input higher"
    return out


def analyse(rows: list[tuple[float, float, str]]) -> dict:
    series: dict[str, list[tuple[float, float]]] = {}
    for a, b, g in rows:
        series.setdefault(g, []).append((a, b))
    res = {}
    for g, pts in series.items():
        arr = np.array(pts)
        res[g or "default"] = analyse_series(arr[:, 0], arr[:, 1])
    best = max(res, key=lambda k: res[k].get("dynamic_range_db") or -1e9)
    return {
        "settings": res,
        "best_dynamic_range": best if res[best].get("dynamic_range_db") else None,
    }


def read_rows(path: str) -> list[tuple[float, float, str]]:
    rows = []
    for line in Path(path).read_text().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if line.lstrip().startswith("#") or len(parts) < 2:
            continue
        try:
            a, b = float(parts[0]), float(parts[1])
        except ValueError:
            continue
        if math.isfinite(a) and math.isfinite(b):
            rows.append((a, b, parts[2] if len(parts) > 2 else ""))
    if not rows:
        raise ValueError(f"no numeric rows in {Path(path).name}: want input_db,output_dbfs[,gain]")
    return rows


def model(pin, gain, floor, p_sat, smooth=2.0):
    """Rapp-style compression plus a noise floor, all in dB."""
    lin = 10 ** ((np.asarray(pin) + gain) / 20)
    sat = 10 ** (p_sat / 20)
    amp = lin / (1 + (lin / sat) ** (2 * smooth)) ** (1 / (2 * smooth))
    return 10 * np.log10(amp**2 + 10 ** (floor / 10))


def simulate(seed=1):
    r = rng(seed)
    pin = np.arange(-130, -9, 3.0)
    settings = {"lna10": (35.0, -95.0, -3.0), "lna20": (45.0, -88.0, -3.0)}
    rows, truth = [], {}
    for name, (g, floor, psat) in settings.items():
        out = model(pin, g, floor, psat) + r.normal(0, 0.1, len(pin))
        rows += [(float(a), float(b), name) for a, b in zip(pin, out, strict=True)]
        fine = np.arange(-130, -9, 0.01)
        err = model(fine, g, -400, psat) - (fine + g)
        truth[name] = float(fine[np.argmax(err <= -1)])
    return rows, truth


def demo(seed: int = 1) -> dict:
    rows, truth = simulate(seed)
    res = analyse(rows)
    ok = all(
        abs(res["settings"][k]["p1db_input_db"] - v) < 1.5 for k, v in truth.items()
    )  # 3 dB steps
    res["truth_p1db_input_db"] = truth
    res["ok"] = bool(ok and res["best_dynamic_range"] == "lna10")
    return res


def run(path: str, opts: dict) -> dict:
    return analyse(read_rows(path))

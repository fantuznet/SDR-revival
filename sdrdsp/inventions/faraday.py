"""Faraday rotation: weigh the ionosphere with a cubesat beacon.

Many cubesats send their beacons from a simple linear antenna. On the way
down, the ionosphere's free electrons in the Earth's magnetic field turn
the wave's plane of polarisation by

    Omega = 2.365e4 * B_par * TEC / f^2   (radians; B in tesla, TEC in electrons/m^2)

so a linear antenna on the ground sees the signal fade every time the
polarisation turns through 90 degrees to it. During a pass the slant path
through the ionosphere changes, and each fade is one more half turn: at
145.9 MHz one fade is about 6 TECU (1 TECU = 1e16 electrons/m^2), at
437 MHz about 55. Counting the fades with an Airspy R2 or a HackRF and a
linear 2 m antenna (a ground plane, a Yagi held still) gives the change of
the ionosphere's electron content along the pass. Satellites that tumble
fade too, but at a steady rate; Faraday fades come faster at low
elevation, where the slant path is long.

Receive only.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import read_csv2, read_iq, rng

META = {
    "name": "faraday",
    "title": "Faraday rotation: ionospheric electron content from satellite fades",
    "hardware": "Airspy R2 or HackRF, a linearly polarised 2 m or 70 cm antenna",
    "input": "SigMF recording of a satellite pass, or a CSV of t, level (dB)",
    "inventiveness": 5,
    "usefulness": 2,
    "difficulty": 3,
    "summary": "Count polarisation fades of a cubesat beacon and turn them into electrons per square metre",
    "references": [
        ("Faraday effect (Wikipedia)", "https://en.wikipedia.org/wiki/Faraday_effect"),
        (
            "Total electron content (Wikipedia)",
            "https://en.wikipedia.org/wiki/Total_electron_content",
        ),
    ],
}

K_FARADAY = 2.365e4  # rad m^2 / (T electron) ... times B_par * TEC / f^2
TECU = 1e16


def tecu_per_fade(freq_hz: float, b_par: float = 4.5e-5) -> float:
    """TEC change (TECU) that turns the polarisation by half a turn (pi)."""
    return math.pi * freq_hz**2 / (K_FARADAY * b_par) / TECU


def level_track(iq: np.ndarray, rate: float, block_s: float = 0.25, search_hz: float = 5000.0):
    """Carrier level (dB) per block: the strongest bin within +-search_hz (follows Doppler)."""
    n = max(64, int(rate * block_s))
    blocks = len(iq) // n
    if blocks < 8:
        raise ValueError(f"recording too short: {len(iq) / rate:.1f} s, a pass needs minutes")
    f = np.fft.fftfreq(n, 1 / rate)
    sel = np.abs(f) <= search_hz
    w = np.hanning(n)
    spec = np.abs(np.fft.fft(iq[: blocks * n].reshape(blocks, n) * w, axis=1)) ** 2
    lvl = 10 * np.log10(np.maximum(spec[:, sel].max(axis=1), 1e-30))
    return np.arange(blocks) * block_s, lvl


def fades(
    t: np.ndarray, level_db: np.ndarray, depth_db: float = 6.0, smooth_s: float = 1.0
) -> list[float]:
    """Times of fades: minima whose prominence (dip below the lower of the two
    surrounding peaks) is at least depth_db."""
    t = np.asarray(t, float)
    dt = float(np.median(np.diff(t))) if len(t) > 1 else 1.0
    k = max(1, int(smooth_s / dt))
    s = np.asarray(level_db, float)
    if k > 1 and len(s) > k:
        s = np.convolve(np.pad(s, (k // 2, k - 1 - k // 2), mode="edge"), np.ones(k) / k, "valid")
    n = len(s)
    out = []
    for i in range(1, n - 1):
        if not (s[i] < s[i - 1] and s[i] <= s[i + 1]):
            continue
        j = i - 1
        left = s[i]
        while j >= 0 and s[j] >= s[i]:
            left = max(left, s[j])
            j -= 1
        j = i + 1
        right = s[i]
        while j < n and s[j] >= s[i]:
            right = max(right, s[j])
            j += 1
        if min(left, right) - s[i] >= depth_db:
            out.append(float(t[i]))
    return out


def analyse(
    t: np.ndarray,
    level_db: np.ndarray,
    freq_hz: float,
    b_par: float = 4.5e-5,
    depth_db: float = 6.0,
) -> dict:
    found = fades(t, level_db, depth_db)
    step = tecu_per_fade(freq_hz, b_par)
    out = {
        "freq_mhz": freq_hz / 1e6,
        "fades": len(found),
        "fade_times_s": [round(x, 2) for x in found],
        "tecu_per_fade": step,
        "delta_tec_tecu": len(found) * step if found else 0.0,
        "duration_s": float(t[-1] - t[0]) if len(t) else 0.0,
    }
    if len(found) >= 3:
        gaps = np.diff(found)
        out["rotation_deg_per_min"] = [round(180.0 / g * 60, 1) for g in gaps]
        cv = float(np.std(gaps) / np.mean(gaps))
        out["gap_spread"] = cv
        # A tumbling satellite fades like a clock; the ionosphere does not.
        out["looks_like"] = (
            "spin (steady fades)" if cv < 0.1 else "Faraday rotation (fades speed up and slow down)"
        )
    return out


def simulate(seed=1, freq=145.9e6, seconds=600.0, dt=0.25, b_par=4.5e-5, tec_v=18.0):
    """Level of a linear beacon during a pass: slant TEC follows the elevation."""
    r = rng(seed)
    t = np.arange(0, seconds, dt)
    el = np.radians(5 + 70 * np.sin(np.pi * t / seconds))  # rises, culminates, sets
    re, h = 6371.0, 350.0
    obliq = 1 / np.sqrt(1 - (re * np.cos(el) / (re + h)) ** 2)  # thin-shell mapping
    tec = tec_v * obliq * (1 + 0.05 * r.normal())  # TECU along the path
    omega = K_FARADAY * b_par * tec * TECU / freq**2 + r.uniform(0, np.pi)
    amp = np.abs(np.cos(omega)) + 0.02
    path_db = -20 * np.log10(1 / np.sin(el + 0.05))  # farther at low elevation
    level = 20 * np.log10(amp) + path_db + r.normal(0, 0.7, len(t))
    turns = np.abs(np.diff(np.floor((omega - np.pi / 2) / np.pi))).sum()
    return t, level, {"fades": int(turns), "delta_tec_tecu": float(abs(np.diff(tec)).sum())}


def demo(seed: int = 1) -> dict:
    t, lvl, truth = simulate(seed)
    res = analyse(t, lvl, 145.9e6)
    res["truth"] = truth
    res["ok"] = bool(abs(res["fades"] - truth["fades"]) <= 2)
    return res


def run(path: str, opts: dict) -> dict:
    b_par = float(opts.get("b", 4.5e-5))
    depth = float(opts.get("depth", 6))
    if str(path).endswith(".csv"):
        t, lvl = read_csv2(path)
        freq = float(opts.get("freq", 145.9e6))
    else:
        iq, rate, centre = read_iq(path)
        t, lvl = level_track(
            iq, rate, search_hz=float(opts.get("search", min(5000.0, rate * 0.45)))
        )
        freq = float(opts.get("freq", 0)) or centre
        if not freq:
            raise ValueError("the recording has no frequency: give --set freq=<Hz>")
    return analyse(t, lvl, freq, b_par, depth)

"""Find TETRA carriers in a wideband recording and describe each one.

A radio sees 2-20 MHz at once; TETRA downlinks sit on a 25 kHz raster
(with optional 6.25 / 12.5 kHz offsets). The scan averages the spectrum,
keeps raster channels that stand out of the noise, and hands each to the
single-carrier receiver. Carriers that carry sync bursts name their
network; the others are reported as pi/4-DQPSK carriers (traffic carriers
of a cell, or too weak to read).

Budgets: MAX_CARRIERS channels are decoded per scan (strongest first),
each from at most DECODE_SECONDS of the recording.
"""

from __future__ import annotations

import math

import numpy as np

from .. import fastfft
from . import mac, phy, receiver

MAX_CARRIERS = 16
DECODE_SECONDS = 4.0  # frame 18 (sync bursts) comes every 1.02 s
THRESHOLD_DB = 8.0
EDGE_HZ = 20_000.0
AGREE_PPM, WORST_PPM = 1.0, 150.0  # of a radio's error, told by cells that agree on it

# Bands where European TETRA lives (downlink and uplink halves both listed).
BANDS = [
    ("380-400 MHz", 380e6, 400e6, "public safety (in CH/FR mostly TETRAPOL/Polycom, not TETRA)"),
    ("410-430 MHz", 410e6, 430e6, "civil TETRA: transport, airports, utilities"),
    ("450-470 MHz", 450e6, 470e6, "civil TETRA and PMR"),
    ("870-876 / 915-921 MHz", 870e6, 921e6, "civil TETRA in some countries"),
]


def band_of(hz: float) -> str | None:
    for name, lo, hi, _ in BANDS:
        if lo <= hz <= hi:
            return name
    return None


def candidates(x: np.ndarray, rate: float, centre_hz: float) -> list[tuple[float, float]]:
    """[(offset Hz, dB over the noise)] of raster channels that stand out, strongest first."""
    nfft = 1 << max(8, math.ceil(math.log2(rate / 1000)))
    frames = min(len(x) // nfft, 400)
    if frames < 4:
        return []
    seg = x[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    p = np.fft.fftshift(fastfft.power(seg).mean(axis=0))
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    bin_hz = rate / nfft
    width = max(1, round(18_000 / bin_hz))
    box = np.convolve(p, np.ones(width) / width, mode="same")
    floor = float(np.median(box)) or 1e-30
    found: list[tuple[float, float]] = []
    lo_abs = centre_hz - rate / 2 + EDGE_HZ
    hi_abs = centre_hz + rate / 2 - EDGE_HZ
    for off in mac.CARRIER_OFFSET_HZ:
        first = math.ceil((lo_abs - off) / 25_000)
        last = math.floor((hi_abs - off) / 25_000)
        for n in range(first, last + 1):
            rel = n * 25_000 + off - centre_hz
            i = round((rel - f[0]) / bin_hz)
            step = round(6_250 / bin_hz)
            if not step <= i < len(box) - step:
                continue
            db = 10 * math.log10(max(box[i], 1e-30) / floor)
            edge = max(box[i - step], box[i + step]) > 2 * box[i]
            if db >= THRESHOLD_DB and not edge:  # not the flank of a stronger channel
                found.append((rel, db))
    found.sort(key=lambda c: -c[1])
    kept: list[tuple[float, float]] = []
    for rel, db in found:
        if all(abs(rel - k) >= 18_750 for k, _ in kept):
            kept.append((rel, db))
    return kept


def far_off(carriers: list[dict]) -> float | None:
    """The error (ppm) of a radio so far off that no carrier is where its cell says, such as
    a cheap stick at 420 MHz. A cell's traffic carriers are elsewhere too, but only the radio
    itself moves several cells by the same ppm. Marks their main carriers."""
    told = []  # carrier, the main carrier its cell announces, how far they are apart
    for c in carriers:
        if c.get("cell"):
            main = c["cell"]["main_carrier_hz"]
            told.append((c, main, (c["frequency_hz"] / main - 1) * 1e6))
    alike = [[t for t in told if abs(t[2] - ppm) < AGREE_PPM] for _, _, ppm in told]
    best = max(alike, key=lambda some: len({main for _, main, _ in some}), default=[])
    if not best:
        return None
    cells = {main for _, main, _ in best}
    ppm = float(np.median([off for _, _, off in best]))
    # Whole channels away they could be traffic carriers after all: ask for one cell more.
    apart = min(cells) * ppm * 1e-6
    whole = abs(apart - 25_000 * round(apart / 25_000)) < 1_500
    if len(cells) < 2 + whole or abs(ppm) > WORST_PPM:
        return None
    for c, _, off in best:
        c["cell"]["is_main_carrier"], c["radio_error_ppm"] = True, round(off, 2)
    return ppm


def scan_iq(x: np.ndarray, rate: float, centre_hz: float, max_carriers: int = MAX_CARRIERS):
    x = np.asarray(x)
    if len(x):  # zero-IF radios add a constant: a spike on the carrier in the middle
        x = x - np.complex64(x.mean(dtype=complex))
    cands = candidates(x, rate, centre_hz)
    piece = x[: int(DECODE_SECONDS * rate)]
    spec = fastfft.fft(piece) if len(piece) else piece
    carriers = []
    ppm = None  # the radio's error, once a main carrier has told us
    for rel, db in cands[:max_carriers]:
        shift = 0.0 if ppm is None else ppm * 1e-6 * (centre_hz + rel)
        y = phy.band_from_spectrum(spec, rate, rel + shift, receiver.WORK_RATE)
        res = receiver.decode_iq(
            y, receiver.WORK_RATE, centre_hz + rel + shift, offset_hz=0.0, refine=ppm is None
        )
        if any(abs(res["frequency_hz"] - c["frequency_hz"]) < 4_000 for c in carriers):
            continue  # the same carrier seen from a neighbouring raster point
        res["level_db"] = round(db, 1)
        res["band"] = band_of(res["frequency_hz"])
        cell = res.get("cell") or {}
        if cell.get("is_main_carrier"):
            err = res["frequency_hz"] - cell["main_carrier_hz"]
            res["radio_error_ppm"] = round(err / cell["main_carrier_hz"] * 1e6, 2)
            if ppm is None:
                ppm = err / cell["main_carrier_hz"] * 1e6
        carriers.append(res)
    if ppm is None:
        ppm = far_off(carriers)
    networks: dict[str, dict] = {}
    for c in carriers:
        net = c.get("network")
        if not net:
            continue
        key = f"{net['mcc']}-{net['mnc']}"
        n = networks.setdefault(
            key,
            {
                **net,
                "carriers": [],
                "location_areas": set(),
                "main_carriers": set(),
                "cells": set(),
                "security": set(),
                "neighbours": {},
            },
        )
        for near in c.get("neighbours", []):
            if near["main_carrier_hz"]:
                n["neighbours"][near["main_carrier_hz"]] = near
        n["carriers"].append(round(c["frequency_hz"]))
        cell = c.get("cell") or {}
        if cell:
            # Every carrier of a cell repeats its identity: count the cell once.
            n["cells"].add((cell["location_area"], cell["main_carrier_hz"]))
            n["location_areas"].add(cell["location_area"])
            n["main_carriers"].add(cell["main_carrier_hz"])
            n["air_encryption"] = n.get("air_encryption", False) or cell["air_encryption"]
            if cell.get("security"):
                n["security"].add(cell["security"]["text"])
    for n in networks.values():
        n["cells"] = len(n["cells"])
        n["location_areas"] = sorted(n["location_areas"])
        n["main_carriers"] = sorted(n["main_carriers"])
        n["security"] = sorted(n["security"])
        n["neighbours"] = [row for _, row in sorted(n["neighbours"].items())]
    return {
        "centre_hz": centre_hz,
        "radio_error_ppm": None if ppm is None else round(ppm, 2),
        "rate": rate,
        "candidates": len(cands),
        "decoded": len(carriers),
        "capped": len(cands) > max_carriers,
        "carriers": carriers,
        "networks": list(networks.values()),
        "tetra_carriers": sum(1 for c in carriers if c.get("tetra")),
    }


def scan_recording(meta_path, max_carriers: int = MAX_CARRIERS) -> dict:
    from .. import sigmf_io

    meta = sigmf_io.read_meta(meta_path)
    rate = float(meta["sample_rate"])
    x = sigmf_io.read_samples(meta_path, 0, int(DECODE_SECONDS * rate))
    out = scan_iq(x, rate, float(meta["frequency"] or 0), max_carriers)
    out["recording"] = str(meta_path)
    return out

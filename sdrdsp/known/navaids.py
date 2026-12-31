"""VOR and ILS of airports: always on, at public places, and each says its name in Morse.

Both are carriers with amplitude modulation, 108 to 117.95 MHz, every 50 kHz. What is on
the carrier tells them from anything else:

    VOR   30 Hz, and a tone at 9960 Hz that swings by 480 Hz thirty times a second
    ILS   90 and 150 Hz (the localizer; its glide path sends elsewhere)

The name is a tone of 1020 Hz, two to four letters, about seven words a minute, every
ten seconds or so. A look may cut it in two: what was not read whole is left out, and
said by another look (`memory`). The frequency and the list of places tell the rest.
"""

from __future__ import annotations

import csv
from functools import cache
from pathlib import Path

import numpy as np

from .. import iqscan, morse
from ._tools import db

RASTER = 50e3
SLIP_HZ = 6e3  # the radio's own error, 50 ppm at most
OVER = 10.0  # a carrier's line over the noise beside it, dB
CHANNEL_HZ = 25e3
RATE = 32e3
MOST = 24
TONE_HZ = 1020.0
DOT_S = (0.06, 0.24)  # of a name: 5 to 20 words a minute
LIST = Path(__file__).with_name("vor.csv")


@cache
def places() -> tuple[tuple[str, str, int, float, float], ...]:
    """(name, place, Hz, latitude, longitude) of every VOR on Earth (OurAirports, public
    domain)."""
    with LIST.open(encoding="utf-8", newline="") as f:
        return tuple(
            (r["ident"], r["name"], round(float(r["mhz"]) * 1e6), float(r["lat"]), float(r["lon"]))
            for r in csv.DictReader(line for line in f if not line.startswith("#"))
        )


def _carriers(power: np.ndarray, bin_hz: float, centre: float) -> list[tuple[int, float]]:
    """(channel, offset from the centre of the look) where a narrow line stands."""
    n = power.size
    half = 0.45 * n * bin_hz
    out = []
    for ch in range(
        int(np.ceil((centre - half) / RASTER)), int(np.floor((centre + half) / RASTER)) + 1
    ):
        hz = ch * RASTER
        if not 108e6 <= hz <= 118e6:
            continue
        mid = n // 2 + round((hz - centre) / bin_hz)
        reach, slip = round(20e3 / bin_hz), round(SLIP_HZ / bin_hz)
        around = power[max(0, mid - reach) : mid + reach + 1]
        near = power[max(0, mid - slip) : mid + slip + 1]
        if not near.size:
            continue
        k = int(np.argmax(near))
        if db(near[k] / (np.median(around) + 1e-30)) >= OVER:
            out.append((ch, (max(0, mid - slip) + k - n // 2) * bin_hz, float(near[k])))
    return [(ch, off) for ch, off, _ in sorted(out, key=lambda c: -c[2])[:MOST]]


def name_of(audio: np.ndarray, rate: float) -> str | None:
    """The Morse name on the 1020 Hz tone, when a whole one is in it."""
    from ..inventions._common import fft_filter

    n = np.arange(audio.size)
    tone = fft_filter(audio, rate, TONE_HZ - 60, TONE_HZ + 60)
    base = tone * np.exp(-2j * np.pi * TONE_HZ * n / rate)
    width = max(1, round(0.02 * rate))
    total = np.cumsum(np.concatenate(([0], base)))
    amp = np.abs(total[width:] - total[:-width])[:: max(1, width // 5)] / width
    step = max(1, width // 5) / rate
    high = float(np.percentile(amp, 95))
    if high < 0.01 or high < 4 * float(np.percentile(amp, 20)):
        return None  # no tone, or one that never stops
    down = np.concatenate(([0], (amp > 0.5 * high).astype(np.int8), [0]))
    edges = np.flatnonzero(np.diff(down)).reshape(-1, 2) * step
    marks = [(a, b) for a, b in edges if b - a >= 0.5 * DOT_S[0]]
    end = amp.size * step
    unit = morse.timing_unit(marks)
    if not DOT_S[0] <= unit <= DOT_S[1]:
        return None
    groups: list[list[tuple[float, float]]] = []
    for m in marks:
        if groups and m[0] - groups[-1][-1][1] < 7 * unit:
            groups[-1].append(m)
        else:
            groups.append([m])
    told = []
    for g in groups:
        # Silence before and after: the look has not cut it.
        if g[0][0] < 7 * unit or end - g[-1][1] < 7 * unit:
            continue
        # The marks of a machine are one or three units long, and nothing between.
        if any(min(abs((b - a) / unit - 1), abs((b - a) / unit - 3)) > 0.5 for a, b in g):
            continue
        text = morse.decode_marks(g)[0].replace(" ", "")
        if 2 <= len(text) <= 4 and text.isalpha():
            told.append(text)
    return max(told, key=told.count) if told else None


def tell(iq: np.ndarray, rate: float) -> dict | None:
    """What stands on one carrier, with the carrier near zero."""
    from ..inventions._common import fft_filter, tone_phasor
    from ..inventions.navaids import vor_radial

    n = iq.size
    lines = np.abs(np.fft.fft(iq * np.hanning(n)))
    lines[np.abs(np.fft.fftfreq(n, 1 / rate)) > SLIP_HZ] = 0
    offset = float(np.fft.fftfreq(n, 1 / rate)[int(np.argmax(lines))])
    x = fft_filter(iq, rate, offset - 11.5e3, offset + 11.5e3)
    x = x * np.exp(-2j * np.pi * offset * np.arange(n) / rate)
    # In step with the carrier: the noise at right angles to it stays out.
    slow = fft_filter(x, rate, -8, 8)
    audio = (x * np.conj(slow) / (np.abs(slow) ** 2 + 1e-30)).real - 1
    second = int(rate)
    audio = audio[: n // second * second]
    if not audio.size:
        return None
    depth = {hz: abs(tone_phasor(audio, rate, hz)) for hz in (90.0, 150.0)}
    rest = float(np.median([abs(tone_phasor(audio, rate, hz)) for hz in range(71, 171, 7)]))
    if min(depth.values()) > max(0.06, 5 * rest) and 0.2 < sum(depth.values()) < 0.7:
        return {"system": "ILS", "name": name_of(audio, rate), "offset_hz": offset}
    vor = vor_radial(audio, rate)
    # Of noise alone the 30 Hz of the subcarrier swings far beyond 480 Hz or not at all.
    if vor["valid"] and vor["am30_depth"] > 5 * rest:
        return {
            "system": "VOR",
            "name": name_of(audio, rate),
            "offset_hz": offset,
            "radial_deg": round(vor["radial_deg"], 1),
        }
    return None


def read(path, centre: float, t0=None, memory=None) -> dict:
    out = []
    with iqscan.open_pair(path) as (mf, f, size):
        datatype, rate, centre = iqscan.read_metadata(mf)
        count = iqscan.sample_count(size, datatype)
        bps = iqscan.sigmf_io.DATATYPES[datatype][0]
        power, bin_hz, constant = iqscan.spectrum(f, 0, count, bps, datatype, rate)
        found = _carriers(power, bin_hz, centre)
        for part in (found[i : i + 8] for i in range(0, len(found), 8)):
            iq, got_rate, exact = iqscan.extract(
                f, 0, count, datatype, rate, [off for _, off in part], constant, RATE, 13e3, 16e3
            )
            floor = _floor(power)
            for (ch, _), x, off in zip(part, iq, exact, strict=True):
                got = tell(x, got_rate)
                if got is None:
                    continue
                mid = power.size // 2 + round((ch * RASTER - centre) / bin_hz)
                wide = round(CHANNEL_HZ / 2 / bin_hz)
                level = power[max(0, mid - wide) : mid + wide + 1].mean() / floor - 1
                got["frequency_hz"] = round(ch * RASTER)
                got["error_hz"] = round(off + got.pop("offset_hz") + centre - ch * RASTER)
                got["level_db"] = round(db(level), 1)
                out.append(got)
    if memory is not None:  # a name that an earlier look has read
        names = memory.setdefault("names", {})
        for s in out:
            key = (s["frequency_hz"], s["system"])
            if s["name"]:
                names[key] = s["name"]
            s["name"] = names.get(key)
    return {"senders": sorted(out, key=lambda s: s["frequency_hz"])}


def _floor(power: np.ndarray) -> float:
    return float(np.percentile(power, 30)) or 1e-30


def simulate(system: str, name: str, rate: float, seconds: float, depth: float = 0.1,
             start: float = 1.5) -> np.ndarray:  # fmt: skip
    """The modulation of a made-up VOR or localizer, a carrier of 1 included."""
    n = int(rate * seconds)
    t = np.arange(n) / rate
    if system == "VOR":
        w = 2 * np.pi * 30 * t
        m = 0.3 * np.cos(w - 1.2) + 0.3 * np.cos(2 * np.pi * 9960 * t + 16 * np.sin(w))
    else:
        m = 0.2 * np.sin(2 * np.pi * 90 * t) + 0.2 * np.sin(2 * np.pi * 150 * t)
    key = np.zeros(n)
    env = morse.envelope(name, 7, rate)
    for a in range(int(start * rate), n, int(10 * rate)):
        part = env[: n - a]
        key[a : a + part.size] = part
    return (1 + m + depth * key * np.cos(2 * np.pi * TONE_HZ * t)).astype(np.complex64)

"""PMR446 channel census: which licence-free walkie-talkie channels are busy.

PMR446 is the licence-free walkie-talkie band in Europe (CH and FR alike):
446.0-446.2 MHz, 500 mW, fixed antenna. Analogue FM radios use 16 channels
12.5 kHz apart (446.00625 + 12.5 kHz x (n - 1)); digital radios use dPMR446
(4FSK, 6.25 kHz channels, 446.003125 + 6.25 kHz x (n - 1)) or DMR446
(DMR Tier I, 12.5 kHz). Hunters, building sites, ski schools, events and
families all share these channels, so before an event it pays to know
which ones are quiet. The Americas, Australia, New Zealand, Japan and China
have other handhelds, and there the experiment says which.

From an `rtl_power` or `hackrf_sweep` log over 446.0-446.2 MHz this module
gives, per 12.5 kHz channel:

- occupancy (share of sweeps with a carrier 10 dB over the floor) and the
  number of key-ups;
- the occupied width of each transmission: about 11 kHz is analogue FM or
  DMR446, about 5 kHz is dPMR446 (or NXDN), which sits on a 6.25 kHz
  sub-channel;
- the quietest channels, for your own group to use.

With an FM-demodulated audio recording of one channel (`--audio`), it also
reads the CTCSS sub-tone the group uses ("channel 8, code 12"), which is
how the radios keep out other groups. Only levels and tones are kept: no
audio is stored or played.
"""

from __future__ import annotations

import numpy as np

from ._common import rng
from .spectrum_watch import parse, sweep_csv

META = {
    "name": "pmr446",
    "title": "PMR446 walkie-talkie channel census",
    "hardware": "Any radio (an RTL-SDR is plenty) on a VHF/UHF antenna; rtl_power or hackrf_sweep",
    "input": "rtl_power / hackrf_sweep CSV over 446.0-446.2 MHz (optionally FM audio of one channel)",
    "inventiveness": 2,
    "usefulness": 4,
    "difficulty": 1,
    "summary": "Busy and quiet PMR446 channels, analogue or digital, and the CTCSS codes in use",
    "references": [
        ("PMR446 (Wikipedia)", "https://en.wikipedia.org/wiki/PMR446"),
        ("rtl_power (rtl-sdr)", "https://osmocom.org/projects/rtl-sdr/wiki"),
    ],
}

FIRST = 446.00625e6
STEP = 12.5e3
CHANNELS = 16

# CTCSS codes as numbered on consumer PMR446 radios (code 1 = 67.0 Hz ... 38 = 250.3 Hz)
CTCSS_CODES = [
    67.0, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8,
    97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3, 131.8,
    136.5, 141.3, 146.2, 151.4, 156.7, 162.2, 167.9, 173.8, 179.9, 186.2,
    192.8, 203.5, 210.7, 218.1, 225.7, 233.6, 241.8, 250.3,
]  # fmt: skip


def channel_freq(n: int) -> float:
    return FIRST + STEP * (n - 1)


def channel_of(freq_hz: float) -> int | None:
    n = round((freq_hz - FIRST) / STEP) + 1
    return n if 1 <= n <= CHANNELS and abs(freq_hz - channel_freq(n)) <= STEP / 2 else None


def census(freqs: np.ndarray, grid: np.ndarray, above_db: float = 10.0) -> dict:
    """Per-channel occupancy, key-ups and occupied width from sweeps x bins (dB)."""
    floor = float(np.nanmedian(grid))
    bin_hz = float(np.median(np.diff(freqs))) if len(freqs) > 1 else STEP
    rows = []
    for n in range(1, CHANNELS + 1):
        sel = np.abs(freqs - channel_freq(n)) < STEP / 2
        if not sel.any():
            continue
        sub = grid[:, sel]
        hot = sub > floor + above_db
        on = hot.any(axis=1)
        keyups = int(np.sum(on[1:] & ~on[:-1]) + (1 if on[:1].any() else 0))
        widths = hot[on].sum(axis=1) * bin_hz if on.any() else np.array([])
        width = float(np.median(widths)) if len(widths) else 0.0
        if not on.any():
            mode = "quiet"
        elif width <= 7.5e3:
            mode = "digital 6.25 kHz (dPMR446/NXDN)"
        else:
            mode = "analogue FM or DMR446"
        rows.append(
            {
                "channel": n,
                "mhz": round(channel_freq(n) / 1e6, 5),
                "occupancy": round(float(on.mean()), 3),
                "keyups": keyups,
                "width_khz": round(width / 1e3, 1),
                "level_db": round(float(np.nanmax(sub[on])) - floor, 1) if on.any() else None,
                "mode": mode,
            }
        )
    quiet = sorted(rows, key=lambda r: (r["occupancy"], r["keyups"], r["channel"]))
    return {
        "sweeps": int(grid.shape[0]),
        "floor_db": round(floor, 1),
        "channels": rows,
        "quietest": [r["channel"] for r in quiet[:3]],
        "busiest": max(rows, key=lambda r: r["occupancy"])["channel"] if rows else None,
    }


def ctcss_code(audio: np.ndarray, rate: float) -> dict | None:
    """CTCSS tone and its PMR446 code number in FM-demodulated audio."""
    from .trunk_id import ctcss

    tone = ctcss(np.asarray(audio, dtype=float), rate)
    if tone is None:
        return None
    code = min(range(len(CTCSS_CODES)), key=lambda i: abs(CTCSS_CODES[i] - tone)) + 1
    return {"tone_hz": tone, "code": code}


def simulate(seed=1, sweeps=600, bin_hz=1e3):
    """Ten minutes of 1 s sweeps: channel 1 busy (analogue), 8 a family, 13 dPMR."""
    r = rng(seed)
    freqs = np.arange(446.0e6 + bin_hz / 2, 446.2e6, bin_hz)
    grid = r.normal(-60, 1.0, (sweeps, len(freqs)))
    users = {1: (0.5, 11e3, 0.0), 8: (0.1, 11e3, 0.0), 13: (0.15, 4.5e3, 3.125e3)}
    for ch, (duty, width, off) in users.items():
        centre = channel_freq(ch) - off  # dPMR on the lower 6.25 kHz sub-channel
        band = np.abs(freqs - centre) < width / 2
        s = int(r.integers(0, 60))
        while s < sweeps:
            gap = int(r.exponential(16 * (1 - duty) / duty))
            talk = int(r.integers(3, 30))
            grid[s : s + talk, band] += float(r.uniform(18, 35))
            s += talk + gap
    return freqs, grid, users


def demo(seed: int = 1) -> dict:
    freqs, grid, users = simulate(seed)
    text = sweep_csv(freqs, grid, float(freqs[1] - freqs[0]))
    f2, g2 = parse(text)
    res = census(f2, g2)
    by = {row["channel"]: row for row in res["channels"]}
    rate = 8000.0
    t = np.arange(int(2 * rate)) / rate
    voice = sum(np.sin(2 * np.pi * f * t + i) for i, f in enumerate((440, 700, 1200)))
    audio = 0.4 * voice * (1 + np.sin(2 * np.pi * 3 * t)) + 0.15 * np.sin(2 * np.pi * 94.8 * t)
    tone = ctcss_code(audio, rate)
    res["ctcss_demo"] = tone
    res["truth"] = {"busy": sorted(users), "dpmr": 13, "ctcss": "code 10 (94.8 Hz)"}
    busy = {n for n, row in by.items() if row["occupancy"] > 0.01}
    res["ok"] = bool(
        busy == set(users)
        and by[13]["mode"].startswith("digital")
        and by[1]["mode"].startswith("analogue")
        and tone is not None
        and tone["code"] == 10
    )
    return res


def run(path: str, opts: dict) -> dict:
    from pathlib import Path

    freqs, grid = parse(Path(path).read_text())
    res = census(freqs, grid, float(opts.get("above", 10.0)))
    if opts.get("audio"):
        import wave

        with wave.open(str(opts["audio"])) as w:
            raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
            audio = raw[:: w.getnchannels()].astype(float)
            res["ctcss"] = ctcss_code(audio, float(w.getframerate()))
    return res

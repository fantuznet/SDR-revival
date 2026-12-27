"""Which radio system is that? Identify PMR and trunked-radio signals from their physics.

Professional radio around an airport and a border is a zoo: analogue FM
with CTCSS tones (PMR446, taxis, building sites), DMR (two time slots,
4FSK at 4800 symbols/s), P25 (C4FM, 4800 symbols/s, continuous), NXDN and
dPMR (4FSK at 2400 symbols/s in 6.25 kHz), TETRA (pi/4-DQPSK at 18 000
symbols/s in 25 kHz), TETRAPOL (GMSK at 8000 bit/s in 12.5 kHz: the
technology of Switzerland's Polycom and France's police and gendarmerie
networks) and MPT1327 trunking control channels (FFSK data at 1200 baud,
tones of 1200 and 1800 Hz).

This module looks only at the waveform: occupied bandwidth, whether the
envelope is constant (FM family) or not (TETRA), how many frequency levels
the FM demodulator settles on, the symbol rate, burst timing (DMR's 30 ms
slots, TETRA's 14.17 ms slots), FFSK tones and the CTCSS sub-tone. It
never decodes voice or data, so it works the same on encrypted systems
and stores nothing private: a label, a confidence and the measurements.
"""

from __future__ import annotations

import math

import numpy as np

from ._common import cnoise, fft_filter, rng

META = {
    "name": "trunk-id",
    "title": "PMR and trunked-radio signal identifier",
    "hardware": "Any receiver; the VHF/UHF antennas; 48-96 kS/s around one channel",
    "input": "SigMF recording centred on one channel",
    "inventiveness": 4,
    "usefulness": 4,
    "difficulty": 3,
    "summary": "Name the system on a channel from bandwidth, levels, symbol rate, burst timing and tones, without decoding",
    "references": [
        (
            "ETSI TS 102 361 (DMR air interface)",
            "https://www.etsi.org/deliver/etsi_ts/102300_102399/10236101/",
        ),
        ("ETSI EN 300 392 (TETRA)", "https://www.etsi.org/technologies/tetra"),
        ("Signal Identification Wiki", "https://www.sigidwiki.com/"),
    ],
}

CTCSS = [
    67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2,
    110.9, 114.8, 118.8, 123.0, 127.3, 131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2,
    165.5, 167.9, 171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8, 196.6, 199.5, 203.5,
    206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1,
]  # fmt: skip


def occupied(iq: np.ndarray, rate: float, share: float = 0.99) -> tuple[float, float]:
    """(bandwidth holding `share` of the power, its middle) in Hz, from the averaged spectrum."""
    nfft = 4096
    frames = max(1, len(iq) // nfft)
    x = iq[: frames * nfft].reshape(frames, nfft) * np.hanning(nfft)
    p = np.fft.fftshift((np.abs(np.fft.fft(x, axis=1)) ** 2).mean(axis=0))
    p = np.maximum(p - np.median(p) * 0.5, 0)  # take the noise floor off
    c = np.cumsum(p) / max(p.sum(), 1e-30)
    lo, middle, hi = np.searchsorted(c, ((1 - share) / 2, 0.5, 1 - (1 - share) / 2))
    return float((hi - lo) * rate / nfft), float((middle - nfft / 2) * rate / nfft)


def fm_demod(iq: np.ndarray, rate: float) -> np.ndarray:
    return np.angle(iq[1:] * np.conj(iq[:-1])) * rate / (2 * np.pi)


def burst_timing(iq: np.ndarray, rate: float) -> dict:
    """Duty cycle and the period of on/off bursts (from 0.5 ms power blocks)."""
    step = max(1, int(rate * 0.0005))
    n = len(iq) // step
    p = (np.abs(iq[: n * step]) ** 2).reshape(n, step).mean(axis=1)
    on = p > 0.25 * np.percentile(p, 95)
    duty = float(on.mean())
    if duty > 0.9 or duty < 0.05:
        return {"duty": duty, "period_ms": None}
    x = on - on.mean()
    ac = np.correlate(x, x, "full")[n - 1 :]
    lo = int(0.010 / 0.0005)
    k = lo + int(np.argmax(ac[lo : min(len(ac), int(0.2 / 0.0005))]))
    return {"duty": duty, "period_ms": k * 0.5}


def _segments(mask: np.ndarray, min_len: int) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], mask.astype(int), [0]])))
    return [(a, b) for a, b in zip(edges[::2], edges[1::2], strict=True) if b - a >= min_len]


def levels(
    f: np.ndarray, rate: float, sym_rate: float | None, mask: np.ndarray | None = None
) -> int:
    """Number of frequency levels at the symbol centres (4 for 4FSK, 2 for FSK).

    For each burst the sampling phase that spreads the samples most is the
    symbol centre; the histogram of those samples shows the levels.
    """
    if not sym_rate:
        return 0
    m = np.ones(len(f), bool) if mask is None else mask
    lp = fft_filter(f - np.median(f[m]), rate, 0, 0.8 * sym_rate)
    sps = rate / sym_rate
    picks = []
    for a, b in _segments(m, int(10 * sps)):
        best = None
        for ph in np.linspace(0, sps, 8, endpoint=False):
            idx = np.arange(a + ph, b - 1, sps)
            v = np.interp(idx, np.arange(len(lp)), lp)
            if best is None or np.var(v) > best[0]:
                best = (np.var(v), v)
        picks.append(best[1])
    if not picks:
        return 0
    v = np.concatenate(picks)
    lim = np.percentile(np.abs(v), 99.5)
    hist, _ = np.histogram(v, bins=40, range=(-lim, lim))
    h = np.convolve(hist, np.ones(3) / 3, "same")
    return len(
        [
            i
            for i in range(1, len(h) - 1)
            if h[i] >= h[i - 1] and h[i] > h[i + 1] and h[i] > 0.3 * h.max()
        ]
    )


def has_tetra_clock(iq: np.ndarray, rate: float) -> bool:
    """The power of a TETRA signal goes up and down 18 000 times a second, once a symbol. That
    line stays visible in noise as strong as the signal. Bursts have lines at every multiple of
    their own rate, so it must stand above its neighbours, not above the noise."""
    if rate < 40_000:
        return False
    p = np.abs(iq) ** 2
    spec = np.abs(np.fft.rfft((p - p.mean()) * np.hanning(len(p))))
    away = np.abs(np.fft.rfftfreq(len(p), 1 / rate) - 18_000)
    near = away <= max(5.0, 1.5 * rate / len(p))
    return bool(spec[near].max() > 3 * spec[~near & (away < 500)].max())


def has_msk_clock(iq: np.ndarray, rate: float, baud: float) -> bool:
    """Minimum shift keying turns the carrier by a quarter to one side or the other with each
    bit. Squared, that is half a turn whatever the bit was: seen once a bit, at the right
    moment, the square is a steady tone, and between the bits it is not. A plain carrier is
    steady at any moment. This also holds for a channel at rest that repeats one frame."""
    y, step = iq**2, rate / baud
    n = int((len(y) - 1) / step) - 1
    m = min(n, 2000)  # a quarter of a second at 8000 baud: the carrier may drift after that
    if m < 100:
        return False
    window = np.hanning(m)
    steady = []
    for phase in np.arange(8) / 8 * step:
        at = phase + np.arange(n // m * m) * step
        i = at.astype(int)
        seen = (y[i] * (1 - at + i) + y[i + 1] * (at - i)).reshape(-1, m) * window
        tone = np.abs(np.fft.fft(seen, axis=1)).max(axis=1)
        steady.append(float(np.median(tone / (np.abs(seen).sum(axis=1) + 1e-30))))
    return max(steady) > 0.35 and max(steady) > 1.4 * min(steady)


def is_plain_carrier(iq: np.ndarray, rate: float) -> bool:
    """One steady tone holds nearly all the power: nobody speaks, or it comes from a clock."""
    m = min(len(iq), int(rate / 4))
    parts = iq[: len(iq) // m * m].reshape(-1, m) * np.hanning(m)
    p = np.abs(np.fft.fft(parts, axis=1)) ** 2
    k = p.argmax(axis=1)[:, None] + np.arange(-2, 3)
    return float(np.median(np.take_along_axis(p, k % m, axis=1).sum(axis=1) / p.sum(axis=1))) > 0.7


SYMBOL_RATES = (2400.0, 4800.0, 8000.0)  # NXDN48/dPMR, DMR/P25, TETRAPOL


def symbol_rate(f: np.ndarray, rate: float, mask: np.ndarray | None = None) -> float | None:
    """Symbol rate from the spectral line of |d f / dt| (transitions at symbol edges).

    Only the rates of the systems we know are tried, and the lowest one with
    a clear line wins (a rate's harmonics also show lines). Data that repeats has
    lines at every multiple of how often it does, so a line must also stand above
    those beside it.
    """
    lp = fft_filter(f - np.median(f if mask is None else f[mask]), rate, 0, 10000)
    d = np.abs(np.diff(lp))
    if mask is not None:
        d = d * mask[1:]
    d = d - d.mean()
    spec = np.abs(np.fft.rfft(d * np.hanning(len(d))))
    fr = np.fft.rfftfreq(len(d), 1 / rate)
    floor = np.median(spec[(fr > 1000) & (fr < 10000)]) + 1e-30
    for cand in SYMBOL_RATES:
        away = np.abs(fr - cand)
        near = away < 0.02 * cand
        if near.any() and spec[near].max() > 8 * floor:
            line = float(fr[near][int(np.argmax(spec[near]))])
            beside = (np.abs(fr - line) > max(20.0, 3 * rate / len(d))) & (away < 400)
            if spec[near].max() > 1.5 * spec[beside].max():
                return line
    return None


def ffsk_ratio(f: np.ndarray, rate: float) -> float:
    """FFSK packs the audio between its 1200 and 1800 Hz tones; voice spreads 300-3000 Hz."""
    spec = np.abs(np.fft.rfft((f - f.mean()) * np.hanning(len(f)))) ** 2
    fr = np.fft.rfftfreq(len(f), 1 / rate)
    inside = spec[(fr > 1000) & (fr < 2000)].mean()
    outside = spec[((fr > 300) & (fr < 800)) | ((fr > 2600) & (fr < 3400))].mean() + 1e-30
    return float(inside / outside)


def ctcss(f: np.ndarray, rate: float) -> float | None:
    """The sub-audible CTCSS tone (Hz), if one stands out below 260 Hz."""
    ac = f - f.mean()
    lp = fft_filter(ac, rate, 55, 260)
    if np.std(lp) < 0.02 * np.std(ac):  # nothing sub-audible worth the name
        return None
    n = len(lp)
    spec = np.abs(np.fft.rfft(lp * np.hanning(n), 4 * n))
    fr = np.fft.rfftfreq(4 * n, 1 / rate)
    band = (fr > 60) & (fr < 258)
    k = int(np.argmax(np.where(band, spec, 0)))
    if spec[k] < 10 * np.median(spec[band]):
        return None
    others = band & (np.abs(fr - fr[k]) > max(3.0, 3 * rate / n))
    if spec[k] < 1.5 * spec[others].max(initial=0.0):
        return None  # data that repeats has many such lines, a radio sends one tone
    return min(CTCSS, key=lambda c: abs(c - fr[k]))


NARROW_HZ = 12_500.0  # all but TETRA and the widest analogue FM fit in here
FFSK_RATIO = 5.0  # voice stays near 1
WEAK = 0.17  # an FM signal's envelope varies like this at 12 dB over the noise in NARROW_HZ


def _unclear(why: str) -> dict:
    return {"system": f"unclear: {why}", "confidence": "low"}


def _roughness(iq: np.ndarray, k: int, on: np.ndarray) -> float:
    """How much the envelope varies within k samples: noise does that, fading is slower."""
    amp = np.abs(iq)
    if not on.any():
        return 1.0
    even = (amp / np.sqrt(np.convolve(amp**2, np.ones(k) / k, "same") + 1e-30))[on]
    return float(np.std(even) / np.mean(even))


def identify(iq: np.ndarray, rate: float) -> dict:
    bw, middle = occupied(iq, rate)
    amp = np.abs(iq)
    bt = burst_timing(iq, rate)
    k = max(1, int(rate * 0.001))
    smooth = np.convolve(amp**2, np.ones(k) / k, "same")  # 1 ms power: bursts, not symbols
    on = smooth > 0.3 * np.percentile(smooth, 95)
    # drop 1 ms at each burst edge
    on = np.convolve(on, np.ones(2 * k + 1), "same") >= 2 * k + 1
    env_var = float(np.std(amp[on]) / max(np.mean(amp[on]), 1e-30)) if on.any() else 0.0
    feats = {"bandwidth_hz": bw, "envelope_variation": env_var, **bt}
    if env_var > 0.2 and has_tetra_clock(iq, rate):
        return feats | {
            "system": "TETRA (pi/4-DQPSK, 25 kHz)",
            "confidence": "high"
            if bt["period_ms"] is None or abs(bt["period_ms"] - 56.67) < 3
            else "medium",
        }
    if env_var > 0.1:  # noise: keep out what is beside the signal
        iq = fft_filter(iq, rate, middle - NARROW_HZ / 2, middle + NARROW_HZ / 2)
    if has_msk_clock(iq, rate, 8000.0):
        return feats | {
            "levels": 2,
            "symbol_rate": 8000.0,
            "system": "TETRAPOL (GMSK 8 kbit/s, 12.5 kHz)",
            "confidence": "medium",
        }
    f = fm_demod(iq, rate)
    f_on = f[on[1:]] if on[1:].sum() > rate * 0.05 else f
    ratio = ffsk_ratio(f_on, rate)
    feats["ffsk_ratio"] = ratio
    tones = fft_filter(f_on.astype(complex), rate, 600, 2400)  # one side: it turns one way
    if ratio > FFSK_RATIO and has_msk_clock(tones, rate, 1200.0):
        return feats | {"system": "MPT1327 or FFSK data (1200 baud)", "confidence": "high"}
    mask = on[1:] if on[1:].sum() > rate * 0.05 else None
    sr = symbol_rate(f, rate, mask)
    lv = levels(f, rate, sr, mask)
    feats |= {"levels": lv, "symbol_rate": sr}
    if lv == 4 and sr and abs(sr - 4800) < 200:
        if bt["period_ms"] and abs(bt["period_ms"] - 60) < 4:
            return feats | {"system": "DMR (TDMA, one slot active)", "confidence": "high"}
        return feats | {
            "system": "P25 Phase 1 C4FM (or a DMR repeater: both slots on)",
            "confidence": "medium",
        }
    if sr and abs(sr - 8000) < 300:  # GMSK smears its two levels; the 8000/s line is enough
        return feats | {"system": "TETRAPOL (GMSK 8 kbit/s, 12.5 kHz)", "confidence": "medium"}
    if lv == 4 and sr and abs(sr - 2400) < 150:
        return feats | {"system": "NXDN48 or dPMR (6.25 kHz)", "confidence": "medium"}
    if sr:
        return feats | _unclear(f"data at {sr:.0f} symbols/s, too weak for its name")
    tone = ctcss(f_on, rate)
    if tone is None and is_plain_carrier(iq, rate):
        return feats | {"system": "a carrier without modulation", "confidence": "medium"}
    if tone is None and _roughness(iq, k, on) > WEAK:
        return feats | _unclear("noise, or too weak")
    return feats | {
        "system": "analogue FM" + (f" with CTCSS {tone} Hz" if tone else ""),
        "ctcss_hz": tone,
        "confidence": "medium",
    }


# ------------------------------------------------------------------- simulation

RATE = 96_000.0


def _fm(dev: np.ndarray, rate: float = RATE) -> np.ndarray:
    return np.exp(2j * np.pi * np.cumsum(dev) / rate)


def _fsk4(r, n, sym_rate, inner, rate=RATE):
    sps = int(rate / sym_rate)
    syms = r.choice([-3, -1, 1, 3], int(n / sps) + 1)
    dev = np.repeat(syms, sps)[:n] * inner
    k = max(1, sps // 3)
    return np.convolve(dev, np.ones(k) / k, "same")  # gentle shaping


def simulate(kind: str, seed=1, seconds=1.0, rate=RATE, snr_db=20.0):
    r = rng(seed)
    n = int(seconds * rate)
    t = np.arange(n) / rate
    if kind == "dmr":
        x = _fm(_fsk4(r, n, 4800, 648))
        x *= (t % 0.060) < 0.0275  # one 27.5 ms burst every 60 ms
    elif kind == "p25":
        x = _fm(_fsk4(r, n, 4800, 600))
    elif kind == "nxdn":
        x = _fm(_fsk4(r, n, 2400, 350))
    elif kind == "tetra":
        up = 16  # build at 288 kS/s (16 samples per 18 k symbol), keep every third sample
        nsym = int(seconds * 18000) + 16
        ph = np.cumsum(r.choice([1, 3, 5, 7], nsym) * np.pi / 4)
        z = np.zeros(nsym * up, complex)
        z[::up] = np.exp(1j * ph)
        tt = np.arange(-6 * up, 6 * up + 1) / up
        h = np.sinc(tt) * np.cos(0.35 * np.pi * tt) / (1 - (0.7 * tt) ** 2 + 1e-9)  # raised cosine
        x = np.convolve(z, h, "same")[::3][:n]
        x = x / np.sqrt(np.mean(np.abs(x) ** 2))
    elif kind == "tetrapol":
        sps = int(rate / 8000)
        bits = r.choice([-1, 1], int(n / sps) + 1)
        dev = np.repeat(bits, sps)[:n] * 2000.0
        g = np.exp(-0.5 * (np.arange(-2 * sps, 2 * sps + 1) / (0.35 * sps)) ** 2)
        x = _fm(np.convolve(dev, g / g.sum(), "same"))
    elif kind == "mpt1327":
        bits = r.integers(0, 2, int(seconds * 1200) + 1)
        tone = np.where(np.repeat(bits, int(rate / 1200))[:n] == 1, 1200.0, 1800.0)
        audio = np.sin(2 * np.pi * np.cumsum(tone) / rate)
        x = _fm(1500 * audio)
    elif kind == "analog":
        voice = fft_filter(r.normal(size=n), rate, 300, 3000)
        voice = voice / np.std(voice)
        x = _fm(1500 * voice + 300 * np.sin(2 * np.pi * 88.5 * t))
    else:
        raise ValueError(kind)
    sig = np.mean(np.abs(x) ** 2)
    return x + cnoise(r, n, sig * 10 ** (-snr_db / 10) * 0.25), rate


KINDS = {
    "dmr": "DMR",
    "p25": "P25",
    "nxdn": "NXDN48 or dPMR",
    "tetra": "TETRA ",
    "tetrapol": "TETRAPOL",
    "mpt1327": "MPT1327",
    "analog": "analogue FM with CTCSS 88.5",
}


def demo(seed: int = 1) -> dict:
    out = {}
    for kind, want in KINDS.items():
        iq, rate = simulate(kind, seed)
        res = identify(iq, rate)
        out[kind] = {"system": res["system"], "ok": res["system"].startswith(want)}
    return {"signals": out, "ok": all(v["ok"] for v in out.values())}


def run(path: str, opts: dict) -> dict:
    from ._common import read_iq

    samples = float(opts.get("samples", 2e6))
    if not math.isfinite(samples) or samples <= 0:
        raise ValueError(f"samples={samples:g} must be a positive number")
    iq, rate, freq = read_iq(path, int(samples))
    if len(iq) < rate * 0.05:
        raise ValueError(f"only {len(iq) / rate * 1000:.1f} ms recorded: give it a second or more")
    if opts.get("offset"):
        off = float(opts["offset"])
        iq = iq * np.exp(-2j * np.pi * off * np.arange(len(iq)) / rate)
    bw = float(opts.get("bw", 25e3))
    iq = fft_filter(iq, rate, -bw / 2, bw / 2)
    # Only the channel is left, so the full rate of a wide recording says nothing more.
    every = max(1, int(rate / max(RATE, 3 * bw)))
    iq, rate = iq[::every].copy(), rate / every
    return {"frequency_hz": freq + float(opts.get("offset", 0)), **identify(iq, rate)}

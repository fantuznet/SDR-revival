"""Time of flight of radio echoes: how far away are the mountains that reflect DAB?

A broadcast transmitter reaches you directly and, a few microseconds later,
by reflection off hills, buildings and mountains. Each echo is a delayed
copy, so the received spectrum ripples: |1 + a e^(-j 2 pi f tau)|^2 has a
period of 1/tau in frequency. The Fourier transform of the flattened
spectrum (a delay profile) shows a peak at every echo delay tau, and the
echo travelled c * tau further than the direct wave. A 1.5 MHz wide DAB+
block resolves 0.65 us, about 200 m of extra path, with an Airspy R2 or
a HackRF and the antenna you already have.

The same code measures a cable: split one signal into two cables of
different length and join them again before the radio. The longer cable
makes an "echo" whose delay is its extra length divided by the wave speed
in the cable, so with the length you get the velocity factor (or c, with
the velocity factor). A noise source, or a strong broadcast, is enough.

Receive only.
"""

from __future__ import annotations

import numpy as np

from ._common import C, cnoise, fft_filter, read_iq, rng

META = {
    "name": "echo-tof",
    "title": "Time of flight of broadcast echoes (and of a cable)",
    "hardware": "Airspy R2 or HackRF, VHF antenna; or a splitter and two cables",
    "input": "SigMF recording of a DAB+ block (or any wideband signal), 2 MS/s or more",
    "inventiveness": 4,
    "usefulness": 3,
    "difficulty": 2,
    "summary": "Echo delays and the extra distance they travelled, from the ripple in a broadcast spectrum",
    "references": [
        (
            "Multipath propagation (Wikipedia)",
            "https://en.wikipedia.org/wiki/Multipath_propagation",
        ),
        ("Power cepstrum (Wikipedia)", "https://en.wikipedia.org/wiki/Cepstrum"),
    ],
}

# OFDM useful-symbol lengths (us): their cyclic prefix makes peaks that are not echoes.
OFDM_TU_US = {"dab": (1000.0,), "dvbt": (224.0, 448.0, 896.0), "none": ()}


def psd(x: np.ndarray, rate: float, res_hz: float = 500.0) -> tuple[np.ndarray, np.ndarray]:
    """Averaged power spectrum (Hann, 50 % overlap), frequencies centred on 0."""
    n = 1 << int(np.ceil(np.log2(max(64, rate / res_hz))))
    if len(x) < n:
        raise ValueError(f"need at least {n} samples for {res_hz:g} Hz resolution, got {len(x)}")
    w = np.hanning(n)
    hop = n // 2
    segs = (len(x) - n) // hop + 1
    acc = np.zeros(n)
    for i in range(segs):
        acc += np.abs(np.fft.fft(x[i * hop : i * hop + n] * w)) ** 2
    acc /= segs
    return np.fft.fftshift(np.fft.fftfreq(n, 1 / rate)), np.fft.fftshift(acc)


def delay_profile(
    freqs: np.ndarray, power: np.ndarray, above_db: float = 6.0
) -> tuple[np.ndarray, np.ndarray, float]:
    """Delays (s) and relative echo strength from the ripple of the occupied band."""
    df = freqs[1] - freqs[0]
    db = 10 * np.log10(np.maximum(power, 1e-30))
    floor = np.percentile(db, 10)
    occ = db > floor + above_db
    # The longest run of occupied bins is the signal.
    best, start = (0, 0), None
    for i, o in enumerate(np.append(occ, False)):
        if o and start is None:
            start = i
        elif not o and start is not None:
            if i - start > best[1] - best[0]:
                best = (start, i)
            start = None
    lo, hi = best
    edge = max(2, (hi - lo) // 20)  # keep away from the filter skirts
    lo, hi = lo + edge, hi - edge
    if hi - lo < 32:
        raise ValueError("no wideband signal found: is the transmitter in the recording?")
    band = power[lo:hi]
    # The transmitter's and the radio's filter shape: a smooth curve through the band
    # (in dB). Echoes ripple faster than it, so they survive the division.
    x = np.linspace(-1, 1, len(band))
    db_band = 10 * np.log10(np.maximum(band, 1e-30))
    trend = 10 ** (np.polyval(np.polyfit(x, db_band, 4), x) / 10)
    ripple = band / trend - 1.0
    w = np.hanning(len(ripple))
    nfft = 8 * len(ripple)
    # 2 a cos(2 pi f tau) ripple -> a at tau
    prof = np.abs(np.fft.fft(ripple * w, nfft)) / w.sum()
    delays = np.fft.fftfreq(nfft, df)
    keep = delays > 0
    return delays[keep], prof[keep], float(freqs[hi] - freqs[lo])


def echoes(
    delays: np.ndarray,
    prof: np.ndarray,
    bandwidth: float,
    max_us: float = 200.0,
    min_strength: float = 0.03,
    ofdm: str = "dab",
    count: int = 8,
) -> list[dict]:
    """Strongest peaks of the delay profile, one per resolution cell."""
    res = 1.0 / bandwidth
    sel = (delays > 4 * res) & (delays < max_us * 1e-6)  # shorter ones blur into the band shape
    for tu in OFDM_TU_US.get(ofdm, ()):
        sel &= np.abs(delays - tu * 1e-6) > 3 * res
    d, p = delays[sel], prof[sel]
    if not len(p):
        return []
    floor = float(np.median(p))
    out = []
    order = np.argsort(p)[::-1]
    for i in order:
        if p[i] < max(min_strength, 4 * floor) or len(out) >= count:
            break
        if any(abs(d[i] - e["delay_s"]) < 2.5 * res for e in out):
            continue
        if _ghost(d[i], out, res):
            continue
        if 0 < i < len(p) - 1 and d[i + 1] - d[i] < 2 * res:  # sub-bin peak
            a, b, c = p[i - 1], p[i], p[i + 1]
            den = a - 2 * b + c
            off = 0.5 * (a - c) / den if den < 0 else 0.0
            tau = d[i] + off * (d[1] - d[0])
        else:
            tau = d[i]
        out.append({"delay_s": float(tau), "strength": float(p[i])})
    out.sort(key=lambda e: e["delay_s"])
    for e in out:
        e["delay_us"] = e["delay_s"] * 1e6
        e["extra_path_km"] = e["delay_s"] * C / 1000
        e["strength_db"] = 20 * np.log10(max(e["strength"], 1e-9))
    return out


def _ghost(tau: float, stronger: list[dict], res: float) -> bool:
    """A power spectrum also ripples at the differences and doubles of real delays."""
    ds = [e["delay_s"] for e in stronger]
    for a in ds:
        if abs(tau - 2 * a) < 1.5 * res:
            return True
        for b in ds:
            if a > b and abs(tau - (a - b)) < 1.5 * res:
                return True
    return False


def analyse(x: np.ndarray, rate: float, opts: dict | None = None) -> dict:
    opts = opts or {}
    f, p = psd(x - np.mean(x), rate, float(opts.get("res", 500)))
    d, prof, bw = delay_profile(f, p)
    found = echoes(
        d,
        prof,
        bw,
        max_us=float(opts.get("max_us", 200)),
        min_strength=float(opts.get("min", 0.03)),
        ofdm=str(opts.get("ofdm", "dab")),
    )
    out = {
        "bandwidth_hz": bw,
        "resolution_us": 1e6 / bw,
        "resolution_m": C / bw,
        "echoes": [{k: v for k, v in e.items() if k != "delay_s"} for e in found],
    }
    # Cable mode: a known extra length (m) turns the first echo into a wave speed.
    if opts.get("length") and found:
        v = float(opts["length"]) / found[0]["delay_s"]
        out["wave_speed_ms"] = v
        out["velocity_factor"] = v / C
        if opts.get("vf"):
            out["speed_of_light_ms"] = v / float(opts["vf"])
    # A reflector at a known extra path (m): the speed of light itself.
    if opts.get("path") and found:
        out["speed_of_light_ms"] = float(opts["path"]) / found[0]["delay_s"]
    return out


def simulate(
    seed=1, rate=2.048e6, seconds=0.5, bw=1.536e6, paths=((12.3e-6, 0.3), (41.7e-6, 0.15))
):
    """Band-limited noise (a DAB block stand-in) plus delayed copies and receiver noise."""
    r = rng(seed)
    n = int(rate * seconds)
    pad = int(rate * 100e-6)
    s = fft_filter(cnoise(r, n + pad), rate, -bw / 2, bw / 2)
    y = s[pad:].copy()
    f = np.fft.fftfreq(len(s), 1 / rate)
    spec = np.fft.fft(s)
    for tau, a in paths:  # fractional delays through the FFT
        y += (
            a
            * np.fft.ifft(spec * np.exp(-2j * np.pi * f * tau))[pad:]
            * np.exp(1j * r.uniform(0, 6.3))
        )
    y += cnoise(r, n, 0.01)
    return y, rate, [{"delay_us": t * 1e6, "strength": a} for t, a in paths]


def demo(seed: int = 1) -> dict:
    x, rate, truth = simulate(seed)
    res = analyse(x, rate)
    ok = len(res["echoes"]) >= len(truth)
    for t in truth:
        near = [e for e in res["echoes"] if abs(e["delay_us"] - t["delay_us"]) < 0.3]
        ok = ok and bool(near) and abs(near[0]["strength"] - t["strength"]) < 0.5 * t["strength"]
    res["truth"] = truth
    res["ok"] = bool(ok)
    return res


def run(path: str, opts: dict) -> dict:
    seconds = float(opts.get("seconds", 2))
    if not 0 < seconds <= 600:
        raise ValueError(f"seconds={seconds:g}: give 0.1 to 600")
    iq, rate, _ = read_iq(path, None)
    if rate < 1e6:
        raise ValueError(f"sample rate {rate:g} S/s is too low: record 2 MS/s or more")
    iq = iq[int(0.05 * rate) :][: int(seconds * rate)]
    return analyse(iq, rate, opts)

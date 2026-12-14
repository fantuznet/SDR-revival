"""Simulated scenes for every weak-signal method, each checking its own answer.

Each demo hides a signal in noise where a plain look at the spectrum would
miss it, runs the method, and also runs it on noise alone so a detector
that always fires cannot pass. `sdrdsp weak demo all` prints the table.
"""

from __future__ import annotations

import math

import numpy as np

from . import detect


def _noise(r: np.random.Generator, n: int, power: float = 1.0) -> np.ndarray:
    s = math.sqrt(power / 2)
    return r.normal(0, s, n) + 1j * r.normal(0, s, n)


def _snr_db(y: np.ndarray, s: np.ndarray) -> float:
    """SNR of y against the known clean signal s (least-squares fit)."""
    a = np.vdot(s, y) / max(float(np.vdot(s, s).real), 1e-30)
    noise = float(np.mean(np.abs(y - a * s) ** 2))
    sig = float(abs(a) ** 2 * np.mean(np.abs(s) ** 2))
    return 10 * math.log10(max(sig, 1e-30) / max(noise, 1e-30))


def pn(r: np.random.Generator, n: int) -> np.ndarray:
    return r.choice([-1.0, 1.0], n).astype(np.complex128)


# ------------------------------------------------------------------ demos


def demo_matched(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    n, chips, snr_db = 1 << 16, 2047, -18.0
    code = pn(r, chips)
    at = int(r.integers(1000, n - chips - 1000))
    amp = 10 ** (snr_db / 20)
    x = _noise(r, n)
    x[at : at + chips] += amp * code * np.exp(1j * r.uniform(0, 2 * np.pi))
    _, dets = detect.matched_filter(x, code)
    _, false = detect.matched_filter(_noise(r, n), code)
    found = [d.index for d in dets]
    return {
        "input_snr_db": snr_db,
        "template": chips,
        "expected_gain_db": 10 * math.log10(chips),
        "truth": at,
        "found": found,
        "output_snr_db": dets[0].snr_db if dets else None,
        "noise_only_detections": len(false),
        "ok": bool(found and abs(found[0] - at) <= 1 and len(dets) == 1 and not false),
    }


def demo_fold(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    period, repeats, width, snr_db = 1000, 400, 20, -12.0
    n = period * repeats
    at = int(r.integers(100, period - 100))
    pulse = np.zeros(period, complex)
    pulse[at : at + width] = 10 ** (snr_db / 20) * np.exp(1j * 0.7)
    x = np.tile(pulse, repeats) + _noise(r, n)
    prof, count = detect.fold(x, period, coherent=True)
    p = np.abs(prof) ** 2
    stat = p / (np.median(p) / detect.LN2)
    peak = int(np.argmax(stat))
    thr = detect.pfa_threshold(1e-3, period)
    inc, _ = detect.fold(x, period, coherent=False)
    noise_prof, _ = detect.fold(_noise(r, n), period, coherent=True)
    q = np.abs(noise_prof) ** 2
    false = bool((q / (np.median(q) / detect.LN2)).max() > thr)
    return {
        "input_snr_db": snr_db,
        "repeats": count,
        "expected_gain_db": 10 * math.log10(count),
        "truth": at,
        "found": peak,
        "coherent_peak_stat": float(stat[peak]),
        "incoherent_peak_over_median": float(inc.max() / np.median(inc)),
        "noise_only_detection": false,
        "ok": bool(at <= peak < at + width and stat[peak] > thr and not false),
    }


def demo_carrier(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, snr_db = 48000.0, 1 << 19, -32.0
    f0 = float(r.uniform(-15000, 15000))
    t = np.arange(n) / rate
    x = _noise(r, n) + 10 ** (snr_db / 20) * np.exp(2j * np.pi * f0 * t)
    c = detect.carrier_search(x, rate, nfft=16384)
    z = detect.carrier_search(_noise(r, n), rate, nfft=16384)
    return {
        "input_snr_db": snr_db,
        "truth_hz": f0,
        "found_hz": c.freq_hz,
        "bin_snr_db": c.snr_db,
        "frames": c.frames,
        "noise_only_detected": z.detected,
        "ok": bool(c.detected and abs(c.freq_hz - f0) < 2 * rate / 16384 and not z.detected),
    }


def bpsk(r: np.random.Generator, n: int, sps: int) -> np.ndarray:
    syms = r.choice([-1.0, 1.0], n // sps + 1)
    return np.repeat(syms, sps)[:n].astype(np.complex128)


def demo_cyclo(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, sps, snr_db = 96000.0, 1 << 17, 8, -10.0
    amp = 10 ** (snr_db / 20)
    sig = amp * bpsk(r, n, sps)
    x = sig + _noise(r, n)
    lags = (2, 3, 4, 5)
    _, _, peaks = detect.cyclic_spectrum(x, rate, lags)
    rs = rate / sps
    tone = amp * np.exp(2j * np.pi * 5000 * np.arange(n) / rate) + _noise(r, n)
    _, _, tone_peaks = detect.cyclic_spectrum(tone, rate, lags)
    _, _, noise_peaks = detect.cyclic_spectrum(_noise(r, n), rate, lags)
    # Conjugate cycle: BPSK at offset fo gives a line at 2 fo.
    fo = 3000.0
    xo = sig * np.exp(2j * np.pi * fo * np.arange(n) / rate) + _noise(r, n)
    _, _, conj_peaks = detect.cyclic_spectrum(xo, rate, (0,), conjugate=True)
    best = [abs(p.alpha_hz) for p in peaks[:4]]
    return {
        "input_snr_db": snr_db,
        "symbol_rate_hz": rs,
        "cycles_found_hz": best,
        "tone_cycles": len(tone_peaks),
        "noise_cycles": len(noise_peaks),
        "conjugate_peak_hz": conj_peaks[0].alpha_hz if conj_peaks else None,
        "ok": bool(
            best
            and min(abs(b - rs) for b in best) < 2 * rate / n
            and not tone_peaks
            and not noise_peaks
            and conj_peaks
            and abs(conj_peaks[0].alpha_hz - 2 * fo) < 2 * rate / n
        ),
    }


def demo_kurtosis(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, nfft = 1e6, 1 << 18, 256
    t = np.arange(n) / rate
    x = _noise(r, n)
    f_cw, f_burst = 250e3 - 250e3 % (rate / nfft), -312500.0
    x += 0.5 * np.exp(2j * np.pi * f_cw * t)
    gate = (r.random(n // 2048 + 1) < 0.1).repeat(2048)[:n]
    x += gate * 3.0 * np.exp(2j * np.pi * f_burst * t)
    k = detect.spectral_kurtosis(x, rate, nfft)
    low = set(np.round(k.freqs[k.low]).tolist())
    high = set(np.round(k.freqs[k.high]).tolist())
    clean, frac = detect.excise(x, nfft)
    before = detect.welch(x, rate, nfft)
    after = detect.welch(clean, rate, nfft)
    ib = int(np.argmin(np.abs(before[0] - f_burst)))
    zk = detect.spectral_kurtosis(_noise(r, n), rate, nfft)
    return {
        "steady_carrier_hz": f_cw,
        "burst_hz": f_burst,
        "sk_at_carrier": float(k.sk[np.argmin(np.abs(k.freqs - f_cw))]),
        "sk_at_burst": float(k.sk[ib]),
        "excised_fraction": frac,
        "burst_bin_drop_db": 10 * math.log10(before[1][ib] / max(after[1][ib], 1e-30)),
        "noise_only_flags": int(len(zk.low) + len(zk.high)),
        "ok": bool(
            any(abs(f - f_cw) < rate / nfft for f in low)
            and any(abs(f - f_burst) < rate / nfft for f in high)
            and len(zk.low) + len(zk.high) <= 1
        ),
    }


def demo_blank(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, snr_db = 48000.0, 1 << 18, -25.0
    t = np.arange(n) / rate
    s = 10 ** (snr_db / 20) * np.exp(2j * np.pi * 4000 * t)
    x = s + _noise(r, n)
    clicks = r.choice(n - 8, n // 400, replace=False)
    for c in clicks:
        x[c : c + 4] += r.uniform(30, 100) * np.exp(1j * r.uniform(0, 2 * np.pi))
    before = detect.carrier_search(x, rate, 8192)
    y, frac = detect.blank_impulses(x, k=6, hang=2)
    after = detect.carrier_search(y, rate, 8192)
    gain = _snr_db(y, s) - _snr_db(x, s)  # against the known carrier
    return {
        "input_snr_db": snr_db,
        "clicks": len(clicks),
        "blanked_fraction": frac,
        "strongest_before_hz": before.freq_hz,
        "strongest_after_hz": after.freq_hz,
        "carrier_gain_db": gain,
        "ok": bool(after.detected and gain > 6 and abs(after.freq_hz - 4000) < 12),
    }


def demo_coherence(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, nfft = 1e6, 1 << 18, 512
    f = np.fft.fftfreq(n, 1 / rate)
    band = (f > 100e3) & (f < 160e3)
    spec = np.zeros(n, complex)
    spec[band] = r.normal(size=band.sum()) + 1j * r.normal(size=band.sum())
    sig = np.fft.ifft(spec)
    sig *= math.sqrt(10 ** (-10 / 10) / np.mean(np.abs(sig) ** 2))  # -10 dB of the full band
    # Each receiver has its own loud local noise (3x and 5x the thermal floor).
    a = sig + _noise(r, n, 3.0)
    b = np.roll(sig, 3) * np.exp(1j * 1.1) + _noise(r, n, 5.0)
    c = detect.coherence(a, b, rate, nfft)
    z = detect.coherence(_noise(r, n), _noise(r, n), rate, nfft)
    hits = c.freqs[c.bins]
    inside = float(np.mean((hits > 95e3) & (hits < 165e3))) if len(hits) else 0.0
    return {
        "signal_db_vs_full_band": -10.0,
        "frames": c.frames,
        "threshold": c.threshold,
        "coherent_bins": len(hits),
        "fraction_inside_band": inside,
        "noise_only_bins": len(z.bins),
        "ok": bool(len(hits) > 10 and inside > 0.95 and len(z.bins) <= 1),
    }


def demo_combine(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    rate, n, receivers, snr_db = 2e6, 1 << 16, 4, -6.0
    f = np.fft.fftfreq(n, 1 / rate)
    spec = np.where(np.abs(f) < 400e3, r.normal(size=n) + 1j * r.normal(size=n), 0)
    s = np.fft.ifft(spec)
    s *= 10 ** (snr_db / 20) / math.sqrt(np.mean(np.abs(s) ** 2))
    delays = [0.0, *r.uniform(-20e-6, 20e-6, receivers - 1).tolist()]
    chans = []
    for d in delays:
        delayed = detect._shift(s, rate, -d) * np.exp(1j * r.uniform(0, 2 * np.pi))
        chans.append(delayed + _noise(r, n))
    out = detect.align_and_combine(chans, rate, max_lag=50e-6)
    single = _snr_db(chans[0], s)
    combined = _snr_db(out.samples, s)
    err = max(abs(a - b) for a, b in zip(out.delays_s, delays, strict=True))
    return {
        "receivers": receivers,
        "single_snr_db": single,
        "combined_snr_db": combined,
        "gain_db": combined - single,
        "expected_gain_db": 10 * math.log10(receivers),
        "max_delay_error_ns": err * 1e9,
        "ok": bool(combined - single > 10 * math.log10(receivers) - 1.0 and err < 50e-9),
    }


def demo_coincidence(seed: int = 1) -> dict:
    r = np.random.default_rng(seed)
    duration, real, local, window = 3600.0, 30, 400, 0.02
    shared = r.uniform(0, duration, real)
    chans = []
    for _ in range(3):
        mine = shared + r.normal(0, 0.003, real)
        chans.append(np.concatenate([mine, r.uniform(0, duration, local)]))
    res = detect.coincidence(chans, window, duration, min_channels=3)
    pair = detect.coincidence(chans[:2], window, duration)
    rand = detect.coincidence(
        [r.uniform(0, duration, local) for _ in range(3)], window, duration, 3
    )
    return {
        "shared_events": real,
        "local_events_per_channel": local,
        "triple_matches": len(res.matches),
        "expected_by_chance": res.expected,
        "p_value": res.p_value,
        "pair_matches": len(pair.matches),
        "pair_expected": pair.expected,
        "random_triple_matches": len(rand.matches),
        "ok": bool(
            abs(len(res.matches) - real) <= 2 and res.p_value < 1e-9 and len(rand.matches) <= 1
        ),
    }


DEMOS = {
    "matched": demo_matched,
    "fold": demo_fold,
    "carrier": demo_carrier,
    "cyclo": demo_cyclo,
    "kurtosis": demo_kurtosis,
    "blank": demo_blank,
    "coherence": demo_coherence,
    "combine": demo_combine,
    "coincidence": demo_coincidence,
}

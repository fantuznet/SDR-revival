"""Detection methods for signals at or below the noise floor (numpy only).

Each function states what it assumes about the signal and the noise, the
gain it buys, and a false-alarm threshold that comes from the statistics of
pure noise rather than a hand-tuned number. Rule of thumb:

    known waveform (preamble, sync word, chirp)  -> matched_filter
    repeats with a known period (beacon, pulse)  -> fold (coherent if phase-stable)
    unknown narrow carrier                       -> carrier_search (long FFT + averaging)
    unknown digital signal, any modulation       -> cyclic_spectrum (symbol rate, carrier)
    intermittent RFI or clicks in the band       -> spectral_kurtosis, blank_impulses
    same signal on two or more receivers         -> coherence, align_and_combine
    events from several channels or nodes        -> coincidence
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import combinations

import numpy as np

LN2 = math.log(2.0)


# ------------------------------------------------------------------ statistics


def _z(p: float) -> float:
    """Standard normal quantile for upper-tail probability p (Acklam's approximation)."""
    p = min(max(p, 1e-300), 1 - 1e-16)
    q = 1 - p
    a = (
        -39.6968302866538,
        220.946098424521,
        -275.928510446969,
        138.357751867269,
        -30.6647980661472,
        2.50662827745924,
    )
    b = (
        -54.4760987982241,
        161.585836858041,
        -155.698979859887,
        66.8013118877197,
        -13.2806815528857,
    )
    c = (
        -0.00778489400243029,
        -0.322396458041136,
        -2.40075827716184,
        -2.54973253934373,
        4.37466414146497,
        2.93816398269878,
    )
    d = (0.00778469570904146, 0.32246712907004, 2.445134137143, 3.75440866190742)
    if q < 0.02425:
        t = math.sqrt(-2 * math.log(q))
        return (((((c[0] * t + c[1]) * t + c[2]) * t + c[3]) * t + c[4]) * t + c[5]) / (
            (((d[0] * t + d[1]) * t + d[2]) * t + d[3]) * t + 1
        )
    if q > 1 - 0.02425:
        t = math.sqrt(-2 * math.log(1 - q))
        return -(((((c[0] * t + c[1]) * t + c[2]) * t + c[3]) * t + c[4]) * t + c[5]) / (
            (((d[0] * t + d[1]) * t + d[2]) * t + d[3]) * t + 1
        )
    t = q - 0.5
    r = t * t
    return (
        (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5])
        * t
        / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1)
    )


def pfa_threshold(pfa: float, tests: int = 1, average: int = 1) -> float:
    """Threshold on noise-normalised power (mean 1 under noise) for a false-alarm rate.

    `tests` independent cells are searched and the whole search may raise a
    false alarm with probability `pfa`. With average=1 the cell power is
    exponential (one complex sample); with `average` cells averaged it is
    Gamma(M, 1/M), approximated by Wilson-Hilferty.
    """
    p = 1 - (1 - pfa) ** (1 / max(tests, 1))
    if average <= 1:
        return -math.log(max(p, 1e-300))
    m = float(average)
    z = _z(p)
    return (1 - 1 / (9 * m) + z * math.sqrt(1 / (9 * m))) ** 3


def poisson_sf(k: int, lam: float) -> float:
    """P(X >= k) for X ~ Poisson(lam)."""
    if k <= 0:
        return 1.0
    if lam <= 0:
        return 0.0
    term = math.exp(-lam)
    cdf = term
    for i in range(1, k):
        term *= lam / i
        cdf += term
    return max(0.0, 1.0 - cdf)


def noise_power(x: np.ndarray) -> float:
    """Robust noise power of complex samples: median |x|^2 / ln 2.

    For complex Gaussian noise |x|^2 is exponential, whose median is ln 2
    times its mean. A weak signal or a few clicks barely move the median.
    """
    p = np.abs(np.asarray(x)) ** 2
    return float(np.median(p) / LN2) if len(p) else 0.0


# ------------------------------------------------------------------ known waveform


@dataclass
class Detection:
    index: int  # sample (or bin) where the statistic peaks
    stat: float  # noise-normalised power at the peak (mean 1 under noise)
    snr_db: float  # estimated SNR after the method's gain
    threshold: float


def matched_filter(
    x: np.ndarray, template: np.ndarray, pfa: float = 1e-3
) -> tuple[np.ndarray, list[Detection]]:
    """Correlate with a known waveform; output SNR = template length x input SNR.

    Returns the statistic per lag (|x * t|^2 normalised to mean 1 under
    noise) and the peaks above the threshold for the false-alarm rate over
    all lags. This is optimal for a known waveform in white noise: a 1024
    sample sync word lifts a -20 dB signal to +10 dB.
    """
    x = np.asarray(x, np.complex128)
    t = np.asarray(template, np.complex128)
    n, k = len(x), len(t)
    if k == 0 or n < k:
        return np.zeros(0), []
    m = 1 << math.ceil(math.log2(n + k))
    y = np.fft.ifft(np.fft.fft(x, m) * np.conj(np.fft.fft(t, m)))[: n - k + 1]
    s2 = noise_power(x)
    energy = float(np.sum(np.abs(t) ** 2))
    stat = np.abs(y) ** 2 / max(s2 * energy, 1e-30)
    thr = pfa_threshold(pfa, len(stat))
    dets = []
    above = stat > thr
    if above.any():
        # One detection per run of samples above threshold (its peak).
        idx = np.flatnonzero(above)
        runs = np.split(idx, np.flatnonzero(np.diff(idx) > k // 2 + 1) + 1)
        for r in runs:
            i = int(r[np.argmax(stat[r])])
            dets.append(Detection(i, float(stat[i]), 10 * math.log10(max(stat[i] - 1, 1e-12)), thr))
    return stat, dets


def ca_cfar(power: np.ndarray, guard: int = 2, train: int = 16, pfa: float = 1e-3) -> np.ndarray:
    """Cell-averaging CFAR: indices of local peaks above a running noise estimate.

    The noise level around each cell comes from `train` cells each side
    (skipping `guard` cells), so the detector follows a sloping noise floor.
    Threshold factor alpha = N (pfa^(-1/N) - 1) for N training cells,
    exact for exponential (single FFT bin) power.
    """
    p = np.asarray(power, float)
    n = len(p)
    if n == 0:
        return np.zeros(0, int)
    cs = np.concatenate([[0.0], np.cumsum(p)])
    i = np.arange(n)

    def window_sum(lo, hi):
        lo = np.clip(lo, 0, n)
        hi = np.clip(hi, 0, n)
        return cs[hi] - cs[lo], hi - lo

    s1, n1 = window_sum(i - guard - train, i - guard)
    s2, n2 = window_sum(i + guard + 1, i + guard + 1 + train)
    cnt = np.maximum(n1 + n2, 1)
    noise = (s1 + s2) / cnt
    alpha = cnt * (pfa ** (-1.0 / cnt) - 1)
    hit = p > alpha * noise
    left = np.concatenate([[-np.inf], p[:-1]])
    right = np.concatenate([p[1:], [-np.inf]])
    return np.flatnonzero(hit & (p >= left) & (p >= right))


# ------------------------------------------------------------------ integration


def fold(x: np.ndarray, period: float, coherent: bool = True) -> tuple[np.ndarray, int]:
    """Average a periodic signal over its repeats (epoch folding).

    period is in samples and may be fractional (each repeat starts at the
    nearest sample, so keep period x repeats drift below a sample or
    resample first). Coherent folding averages complex samples: noise power
    drops N times, so SNR gains N, but only if the phase repeats (same
    carrier, locked clocks). Incoherent folding averages |x|^2: gain
    about sqrt(N), works with any phase. Returns the profile and N.
    """
    x = np.asarray(x)
    p = float(period)
    width = math.floor(p)
    count = int((len(x) - width) // p) + 1 if len(x) >= width and width > 0 else 0
    if count <= 0:
        return np.zeros(0), 0
    starts = np.round(np.arange(count) * p).astype(int)
    starts = starts[starts + width <= len(x)]
    rows = x[starts[:, None] + np.arange(width)[None, :]]
    if coherent:
        return rows.mean(axis=0), len(starts)
    return (np.abs(rows) ** 2).mean(axis=0), len(starts)


def welch(x: np.ndarray, rate: float, nfft: int) -> tuple[np.ndarray, np.ndarray, int]:
    """Averaged power spectrum (Hann, 50 % overlap), frequencies centred on 0."""
    x = np.asarray(x, np.complex128)
    if len(x) < nfft:
        nfft = max(8, 1 << int(math.log2(max(len(x), 8))))
        x = np.pad(x, (0, max(0, nfft - len(x))))
    hop = nfft // 2
    frames = 1 + (len(x) - nfft) // hop
    w = np.hanning(nfft)
    idx = np.arange(nfft)[None, :] + hop * np.arange(frames)[:, None]
    spec = np.abs(np.fft.fft(x[idx] * w, axis=1)) ** 2
    psd = np.fft.fftshift(spec.mean(axis=0))
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    return f, psd, frames


@dataclass
class Carrier:
    freq_hz: float
    snr_db: float  # peak bin over the median bin, in the averaged spectrum
    stat: float
    threshold: float
    frames: int
    detected: bool


def carrier_search(x: np.ndarray, rate: float, nfft: int = 8192, pfa: float = 1e-3) -> Carrier:
    """Find an unknown narrow carrier: long FFTs (coherent) averaged (incoherent).

    A carrier with per-sample SNR s sits s x nfft/1.5 above one Hann bin;
    averaging M frames does not raise it further but shrinks the noise
    spread by sqrt(M), which is what lowers the threshold. Long FFTs only
    help while the carrier stays inside a bin (drift < rate/nfft per frame).
    """
    f, psd, frames = welch(x, rate, nfft)
    norm = psd / max(float(np.median(psd)), 1e-30)
    # 50 % Hann overlap leaves ~0.66 independent frames per frame.
    m_eff = max(1, int(frames * 0.66))
    thr = pfa_threshold(pfa, len(norm), m_eff)
    i = int(np.argmax(norm))
    return Carrier(
        float(f[i]),
        10 * math.log10(max(norm[i] - 1, 1e-12)),
        float(norm[i]),
        thr,
        frames,
        bool(norm[i] > thr),
    )


# ------------------------------------------------------------------ cyclostationary


@dataclass
class Cycle:
    alpha_hz: float  # cycle frequency
    stat: float  # noise-normalised strength (mean 1 under stationary noise)


def cyclic_spectrum(
    x: np.ndarray,
    rate: float,
    lags=(1, 2, 3, 4),
    conjugate: bool = False,
    pfa: float = 1e-3,
    min_alpha: float = 0.0,
) -> tuple[np.ndarray, np.ndarray, list[Cycle]]:
    """Cycle frequencies of x: the "hidden periodicities" of a modulated signal.

    Noise is stationary: its lag products x[n+l] x*[n] have no spectral
    lines. A digital signal repeats its statistics every symbol, so the lag
    product has a line at the symbol rate (and harmonics), even when the
    signal is well below the noise; BPSK's conjugate product x[n+l] x[n]
    has a line at twice its carrier offset. This is the cyclic
    autocorrelation R(alpha, l) at lags `lags`, summed in power. It tells a
    modulated signal from noise or from an unmodulated tone without knowing
    the modulation; use lags around half a symbol.

    Returns alpha axis (Hz, centred), normalised strength and the peaks.
    """
    x = np.asarray(x, np.complex128)
    n = len(x)
    acc = None
    for lag in lags:
        lag = int(lag)
        if lag >= n:
            continue
        a, b = x[lag:], x[: n - lag]
        v = a * b if conjugate else a * np.conj(b)
        v = v - (0 if conjugate else v.mean())
        spec = np.abs(np.fft.fft(v, n)) ** 2
        acc = spec if acc is None else acc + spec
    if acc is None:
        return np.zeros(0), np.zeros(0), []
    alpha = np.fft.fftshift(np.fft.fftfreq(n, 1 / rate))
    acc = np.fft.fftshift(acc)
    stat = acc / max(float(np.median(acc)), 1e-30) * LN2
    mask = np.abs(alpha) >= max(min_alpha, 2 * rate / n)
    if not conjugate:
        mask &= np.abs(alpha) > 2 * rate / n  # alpha = 0 is plain power
    thr = pfa_threshold(pfa, int(mask.sum()), len(list(lags)))
    peaks = []
    cand = np.flatnonzero(mask & (stat > thr))
    if len(cand):
        order = cand[np.argsort(-stat[cand])]
        taken: list[int] = []
        for i in order:
            if all(abs(i - j) > 2 for j in taken):
                taken.append(int(i))
                peaks.append(Cycle(float(alpha[i]), float(stat[i])))
            if len(taken) >= 12:
                break
    return alpha, stat, peaks


# ------------------------------------------------------------------ RFI and impulses


@dataclass
class Kurtosis:
    freqs: np.ndarray  # Hz, centred
    sk: np.ndarray  # per bin; 1 for Gaussian noise
    frames: int
    low: np.ndarray  # bins with SK < 1 - k sigma (steady carriers)
    high: np.ndarray  # bins with SK > 1 + k sigma (bursts, impulses, hopping)
    sigma: float


def spectral_kurtosis(x: np.ndarray, rate: float, nfft: int = 256, k: float = 4.0) -> Kurtosis:
    """Spectral kurtosis per bin: tells noise, steady carriers and bursts apart.

    SK = (M+1)/(M-1) (M S2 / S1^2 - 1) over M frames (Nita & Gary 2010).
    Gaussian noise gives 1 with spread 2/sqrt(M); a constant-envelope
    signal pulls it below 1; anything that comes and goes (radar, clicks,
    frequency hoppers, switching supplies) pushes it above 1. Bins with
    SK > 1 are the ones to excise before integrating for a weak signal,
    because averaging them only raises the floor.
    """
    x = np.asarray(x, np.complex128)
    m = len(x) // nfft
    if m < 4:
        raise ValueError(f"need at least {4 * nfft} samples for SK with nfft={nfft}")
    frames = x[: m * nfft].reshape(m, nfft)
    p = np.abs(np.fft.fft(frames, axis=1)) ** 2
    s1 = p.sum(axis=0)
    s2 = (p * p).sum(axis=0)
    sk = (m + 1) / (m - 1) * (m * s2 / np.maximum(s1 * s1, 1e-30) - 1)
    sigma = 2 / math.sqrt(m)
    sk = np.fft.fftshift(sk)
    f = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    return Kurtosis(
        f, sk, m, np.flatnonzero(sk < 1 - k * sigma), np.flatnonzero(sk > 1 + k * sigma), sigma
    )


def excise(
    x: np.ndarray, nfft: int = 256, block: int = 32, k: float = 4.0
) -> tuple[np.ndarray, float]:
    """Zero the time-frequency cells whose spectral kurtosis says "not noise, too bursty".

    Frames of nfft samples (rectangular, no overlap, so the inverse is
    exact) are grouped in blocks of `block` frames; within each block every
    bin with SK above 1 + k sigma is set to zero. Returns the cleaned
    samples and the fraction of cells removed.
    """
    x = np.asarray(x, np.complex128)
    m = len(x) // nfft
    out = x.copy()
    if m < 4:
        return out, 0.0
    spec = np.fft.fft(x[: m * nfft].reshape(m, nfft), axis=1)
    removed = 0
    for b0 in range(0, m, block):
        seg = spec[b0 : b0 + block]
        mm = len(seg)
        if mm < 4:
            continue
        p = np.abs(seg) ** 2
        s1, s2 = p.sum(0), (p * p).sum(0)
        sk = (mm + 1) / (mm - 1) * (mm * s2 / np.maximum(s1 * s1, 1e-30) - 1)
        bad = sk > 1 + k * 2 / math.sqrt(mm)
        seg[:, bad] = 0
        removed += int(bad.sum()) * mm
    out[: m * nfft] = np.fft.ifft(spec, axis=1).reshape(-1)
    return out, removed / (m * nfft)


def blank_impulses(
    x: np.ndarray, k: float = 6.0, hang: int = 4, mode: str = "zero"
) -> tuple[np.ndarray, float]:
    """Noise blanker: remove short impulses (ignition, switching, lightning clicks).

    Samples whose magnitude exceeds k x the noise RMS (estimated from the
    median, so the impulses do not inflate it) are zeroed ("zero") or
    clipped to the threshold ("clip"), plus `hang` samples either side.
    Run it at the widest bandwidth available, before any filter smears the
    impulses out. Returns the cleaned samples and the fraction blanked.
    """
    x = np.asarray(x)
    mag = np.abs(x)
    rms = math.sqrt(noise_power(x)) if np.iscomplexobj(x) else float(np.median(mag) / 0.6745)
    thr = k * rms
    hit = mag > thr
    if hang > 0 and hit.any():
        kernel = np.ones(2 * hang + 1)
        hit = np.convolve(hit.astype(float), kernel, mode="same") > 0
    y = x.copy()
    if mode == "clip":
        over = mag > thr
        y[over] = x[over] / mag[over] * thr
    else:
        y[hit] = 0
    return y, float(hit.mean()) if len(x) else 0.0


# ------------------------------------------------------------------ several receivers


@dataclass
class Coherence:
    freqs: np.ndarray
    coh: np.ndarray  # magnitude-squared coherence per bin, 0..1
    frames: int
    threshold: float  # exact for independent Gaussian noise at the given pfa
    bins: np.ndarray  # bins above the threshold


def coherence(
    a: np.ndarray, b: np.ndarray, rate: float, nfft: int = 1024, pfa: float = 1e-3
) -> Coherence:
    """Magnitude-squared coherence of two receivers: what they hear in common.

    Each receiver's own noise (its LNA, the PC next to it, a neighbour's
    plasma TV) is independent of the other's and averages away in the
    cross spectrum; a signal both hear stays. For independent noise
    P(coh > T) = (1 - T)^(M - 1) over M frames, so the threshold is exact.
    Delays between the receivers must be well below a frame (nfft / rate).
    """
    n = min(len(a), len(b))
    m = n // nfft
    if m < 2:
        raise ValueError(f"need at least {2 * nfft} samples")
    w = np.hanning(nfft)
    fa = np.fft.fft(np.asarray(a[: m * nfft]).reshape(m, nfft) * w, axis=1)
    fb = np.fft.fft(np.asarray(b[: m * nfft]).reshape(m, nfft) * w, axis=1)
    sab = (fa * np.conj(fb)).mean(0)
    saa = (np.abs(fa) ** 2).mean(0)
    sbb = (np.abs(fb) ** 2).mean(0)
    coh = np.abs(sab) ** 2 / np.maximum(saa * sbb, 1e-30)
    p = 1 - (1 - pfa) ** (1 / nfft)
    thr = 1 - p ** (1 / (m - 1))
    coh = np.fft.fftshift(coh)
    return Coherence(
        np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate)), coh, m, thr, np.flatnonzero(coh > thr)
    )


def _shift(x: np.ndarray, rate: float, delay: float) -> np.ndarray:
    """Advance x by `delay` seconds (fractional, circular, via the spectrum)."""
    n = len(x)
    f = np.fft.fftfreq(n, 1 / rate)
    return np.fft.ifft(np.fft.fft(x) * np.exp(2j * np.pi * f * delay))


@dataclass
class Combined:
    samples: np.ndarray
    delays_s: list[float]  # each channel relative to the reference
    weights: list[complex]  # maximal-ratio weights applied
    quality: list[float]  # correlation peak quality per channel


def align_and_combine(
    channels, rate: float, ref: int = 0, max_lag: float | None = None
) -> Combined:
    """Line up the same signal from several receivers and add it coherently.

    Delays come from cross-correlating each channel with the reference
    (the TDOA correlator), phases and amplitudes from the aligned inner
    product, then the channels are summed with maximal-ratio weights. With
    independent noise the SNR grows with the number of receivers (4 equal
    receivers: +6 dB). The correlation integrates over the whole capture,
    so the alignment works even when each sample is below the noise.
    """
    from ..tdoa import xcorr_delay

    chans = [np.asarray(c, np.complex128) for c in channels]
    n = min(len(c) for c in chans)
    chans = [c[:n] for c in chans]
    r = chans[ref]
    aligned, delays, quality = [], [], []
    for i, c in enumerate(chans):
        if i == ref:
            aligned.append(c)
            delays.append(0.0)
            quality.append(float("inf"))
            continue
        tau, q = xcorr_delay(r, c, rate, max_lag)
        aligned.append(_shift(c, rate, tau))
        delays.append(tau)
        quality.append(q)
    # Rotate every channel onto the reference phase, average for a first
    # signal estimate, then derive maximal-ratio weights against it.
    rotated = []
    for c in aligned:
        z = complex(np.vdot(c, r))
        rotated.append(c * (z / abs(z) if z else 1.0))
    s0 = sum(rotated) / len(rotated)
    weights, norm = [], 0j
    for c in aligned:
        g = complex(np.vdot(s0, c) / max(float(np.vdot(s0, s0).real), 1e-30))
        noise = max(float(np.mean(np.abs(c - g * s0) ** 2)), 1e-30)
        weights.append(np.conj(g) / noise)
        norm += weights[-1] * g
    # Divide by sum(w g) so the signal keeps the reference's amplitude and phase.
    out = sum(w * c for w, c in zip(weights, aligned, strict=True)) / (norm or 1.0)
    return Combined(out, delays, weights, quality)


# ------------------------------------------------------------------ coincidence


@dataclass
class Coincidences:
    matches: list[list[tuple[int, float]]]  # each: (channel, time) members
    expected: float  # accidental coincidences expected by chance
    p_value: float  # chance of at least this many by accident
    duration: float


def coincidence(
    times, window: float, duration: float | None = None, min_channels: int = 2
) -> Coincidences:
    """Events seen on at least `min_channels` channels within `window` seconds.

    A real signal (a meteor ping, a lightning click, a burst) shows up on
    several receivers at nearly the same time; a local interference spike
    on one receiver does not. The expected number of chance coincidences
    for channels with rates r_i is, per combination of k channels,
    k w^(k-1) prod(r_i) T; the p-value says whether the matches are more
    than luck.
    """
    chans = [np.sort(np.asarray(t, float)) for t in times]
    allt = [t for c in chans for t in c]
    if not allt:
        return Coincidences([], 0.0, 1.0, duration or 0.0)
    if duration is None:
        duration = max(allt) - min(allt) or 1.0
    ev = sorted((t, i) for i, c in enumerate(chans) for t in c)
    matches = []
    used = [False] * len(ev)
    for j, (t0, _ch) in enumerate(ev):
        if used[j]:
            continue
        group = [j]
        for k in range(j + 1, len(ev)):
            if ev[k][0] - t0 > window:
                break
            if not used[k] and ev[k][1] not in {ev[g][1] for g in group}:
                group.append(k)
        if len({ev[g][1] for g in group}) >= min_channels:
            for g in group:
                used[g] = True
            matches.append([(ev[g][1], ev[g][0]) for g in group])
    rates = [len(c) / duration for c in chans]
    k = min_channels
    expected = 0.0
    for combo in combinations(range(len(chans)), k):
        prod = 1.0
        for i in combo:
            prod *= rates[i]
        expected += k * window ** (k - 1) * prod * duration
    return Coincidences(matches, expected, poisson_sf(len(matches), expected), duration)

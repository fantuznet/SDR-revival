"""Find every DMR channel in a wideband recording and describe each one.

One radio sees 2 to 20 MHz at once, so one short recording can hold all the
DMR repeaters of a band slice. The scan reads the file twice in blocks. The
first pass averages a sparse spectrum and keeps narrow signals that stand
out of the noise. The second cuts all of them out with one FFT per block,
and each goes to the single-channel decoder.

Budgets: MAX_SECONDS and MAX_SAMPLES of the recording, MAX_CHANNELS signals
(strongest first). Memory follows the block size, not the file size.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from . import decoder
from .receiver import CHANNEL_HALF_HZ
from .recording import _metadata, _pair, _sample_count, _samples

DEFAULT_CHANNELS = 32
MAX_CHANNELS = 64
MAX_SECONDS = decoder.MAX_SECONDS
MAX_SAMPLES = 80_000_000
CHANNEL_RATE = 48_000
THRESHOLD_DB = 8.0
GAP_RATIO = 10 ** (-4 / 10)  # the gaps beside a 12.5 kHz channel are 4 dB down
MIN_SPACING_HZ = 9_000
SEGMENTS = 64  # looks at the spectrum, spread over the recording
FRAMES = 8  # FFT frames in each
NOTHING = (
    "No DMR found. Many repeaters transmit only while somebody talks: record 2 to 4 seconds "
    "while they are busy, and check the frequency and the gain."
)


def _spectrum(f, start: int, count: int, bps: int, datatype: str, rate: float):
    """Averaged power spectrum (centre in the middle), its bin width and the DC level.

    Zero-IF radios add a constant, a spike at the tuned frequency that would
    hide a channel there. It is left out of the spectrum.
    """
    nfft = 1 << max(6, math.ceil(math.log2(rate / 800)))
    size = min(nfft * FRAMES, count // nfft * nfft)
    if not size:
        raise ValueError("The recording is too short to scan")
    looks = min(SEGMENTS, count // size)
    window = np.hanning(nfft).astype(np.float32)
    power = np.zeros(nfft)
    constant = 0j
    for i in range(looks):
        f.seek(start + (count - size) * i // max(1, looks - 1) * bps)
        frames = _samples(f, size, datatype).reshape(-1, nfft)
        mean = frames.mean(dtype=complex)
        constant += mean / looks
        frames = (frames - np.complex64(mean)) * window
        power += (np.abs(np.fft.fft(frames, axis=1)) ** 2).sum(axis=0)
    return np.fft.fftshift(power), rate / nfft, np.complex64(constant)


def _smooth(power: np.ndarray, width: int) -> np.ndarray:
    return np.convolve(power, np.ones(width) / width, mode="same")


def signals(power: np.ndarray, bin_hz: float) -> list[tuple[float, float]]:
    """[(offset Hz, dB over the noise)] of narrow signals, strongest first.

    A 12.5 kHz channel leaves gaps 6.25 kHz to either side of its centre,
    even between two occupied neighbours. Wider signals fill them.
    """
    n = len(power)
    wide = _smooth(power, max(1, round(8_000 / bin_hz)))
    narrow = _smooth(power, max(1, round(4_000 / bin_hz)))
    floor = float(np.median(wide)) or 1e-30
    gap, edge = round(6_250 / bin_hz), math.ceil(CHANNEL_HALF_HZ / bin_hz)
    at = np.arange(edge, n - edge)
    level = wide[at]
    loud = level >= floor * 10 ** (THRESHOLD_DB / 10)
    below = narrow[np.clip(at - gap, 0, n - 1)] <= GAP_RATIO * level
    above = narrow[np.clip(at + gap, 0, n - 1)] <= GAP_RATIO * level
    found = at[loud & below & above]
    kept: list[int] = []
    for i in found[np.argsort(-wide[found], kind="stable")]:
        if all(abs(int(i) - k) * bin_hz >= MIN_SPACING_HZ for k in kept):
            kept.append(int(i))
            if len(kept) > MAX_CHANNELS:
                break
    return [((i - n // 2) * bin_hz, 10 * math.log10(wide[i] / floor)) for i in kept]


def _extract(f, start: int, count: int, datatype: str, rate: float, offsets, constant=0):
    """Cut channels out of the recording by overlap-save. Returns IQ, rate, exact offsets."""
    n = 1 << max(9, math.ceil(math.log2(rate / 16)))
    m = min(n, 8 * round(CHANNEL_RATE / 8 * n / rate))
    out_rate = rate * m / n
    f_bins = np.abs(np.fft.fftfreq(m, 1 / out_rate))
    stop = min(20_000, out_rate / 2)
    fall = np.clip((stop - f_bins) / (stop - min(9_000, 0.7 * stop)), 0, 1)
    mask = np.sin(np.pi / 2 * fall) ** 2 * (m / n)
    shifts = [round(offset * n / rate) for offset in offsets]
    bins = np.fft.ifftshift(np.arange(m) - m // 2)
    picks = [(bins + k) % n for k in shifts]
    edge, hop = n // 8, n - n // 4
    blocks = math.ceil(count / hop)
    keep = 3 * m // 4
    out = np.zeros((len(shifts), blocks * keep), np.complex64)
    x = np.zeros(n, np.complex64)
    f.seek(start)
    left = count
    for b in range(blocks):
        # x covers samples b * hop - edge onwards; the first edge is silence.
        have = 2 * edge if b else edge
        if b:
            x[:have] = x[n - have :].copy()
        fresh = min(left, n - have)
        x[have : have + fresh] = _samples(f, fresh, datatype) - constant
        x[have + fresh :] = 0
        left -= fresh
        spectrum = np.fft.fft(x)
        for c, (k, pick) in enumerate(zip(shifts, picks, strict=True)):
            turn = np.exp(-2j * np.pi * (k * (b * hop - edge) % n) / n)
            y = np.fft.ifft(spectrum[pick] * mask)
            out[c, b * keep : (b + 1) * keep] = y[m // 8 : m // 8 + keep] * turn
    length = min(out.shape[1], int(count * m / n))
    return out[:, :length], out_rate, [k * rate / n for k in shifts]


def _group(channels: list[dict]) -> list[dict]:
    """Tier III channels of the same network, by its size class and number."""
    nets: dict[tuple, dict] = {}
    heard = set()
    for ch in channels:
        code = ch["system"]
        if code is None:
            continue
        heard.add(tuple(code.values()))
        net = nets.setdefault(
            (code["model"], code["net"]),
            {"model": code["model"], "net": code["net"], "sites": set(), "channels": [],
             "control_channels": [], "neighbours": {}, "plan": {}},
        )  # fmt: skip
        net["sites"].add(code["site"])
        net["channels"].append(ch["frequency_hz"])
        if ch["control_channel"]:
            net["control_channels"].append(ch["frequency_hz"])
        net["neighbours"] |= {(n["model"], n["net"], n["site"]): n for n in ch["neighbours"]}
        net["plan"] |= {c["channel"]: c["frequency_hz"] for c in ch["channel_plan"]}
    out = []
    for _, net in sorted(nets.items()):
        plan = net.pop("plan")
        near = [
            {**n, "frequency_hz": plan.get(n["channel"]), "heard": where in heard}
            for where, n in sorted(net["neighbours"].items())
        ]
        out.append({**net, "sites": sorted(net["sites"]), "neighbours": near})
    return out


def _survey(f, count: int, bps: int, datatype: str, rate: float, centre: float, limit: int) -> dict:
    """Scan `count` samples from the current position of a seekable file."""
    if count < 0.1 * rate:
        raise ValueError("Need at least 0.1 s of IQ; 2 to 4 s shows how busy a channel is")
    start = f.tell()
    power, bin_hz, constant = _spectrum(f, start, count, bps, datatype, rate)
    found = signals(power, bin_hz)
    offsets = [offset for offset, _ in found[:limit]]
    channels = []
    if offsets:
        iq, out_rate, exact = _extract(f, start, count, datatype, rate, offsets, constant)
        for x, offset, (_, level) in zip(iq, exact, found, strict=False):
            ch = decoder.decode(x, out_rate)
            if ch is not None:
                offset += ch.pop("offset_hz")
                freq = round(centre - offset if ch["iq_swapped"] else centre + offset)
                channels.append({"frequency_hz": freq, "level_db": round(level, 1), **ch})
    channels.sort(key=lambda ch: ch["frequency_hz"])
    return {
        "source": "recording",
        "centre_hz": centre,
        "rate": rate,
        "seconds": round(count / rate, 3),
        "signals": min(len(found), MAX_CHANNELS),
        "examined": len(offsets),
        "capped": len(found) > limit,
        "dmr_channels": len(channels),
        "channels": channels,
        "networks": _group(channels),
        "note": "" if channels else NOTHING,
    }


def survey(path: str | Path, max_channels: int = DEFAULT_CHANNELS) -> dict:
    """Scan a bounded prefix of one regular SigMF IQ pair."""
    if not 1 <= max_channels <= MAX_CHANNELS:
        raise ValueError(f"Choose 1 to {MAX_CHANNELS} channels")
    try:
        with _pair(path) as (mf, data, size):
            datatype, rate, centre = _metadata(mf)
            total = _sample_count(size, datatype)
            count = min(total, int(MAX_SECONDS * rate), MAX_SAMPLES)
            bps = size // max(1, total)
            return _survey(data, count, bps, datatype, rate, centre, max_channels)
    except OSError:
        raise ValueError("Cannot open or read this SigMF pair safely") from None

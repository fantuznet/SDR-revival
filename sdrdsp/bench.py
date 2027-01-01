"""Bench test for one radio: does it stream cleanly, how far off is its clock,
how much noise does it see.

    python3 -m sdrdsp bench rtlsdr:serial=00000001 100M --seconds 30
    python3 -m sdrdsp bench airspy 100.0M --carrier 100.1M   # clock error from a known carrier
    python3 -m sdrdsp bench simulate 100M --carrier 100.1M   # no hardware: synthetic stream

It reads raw samples through SoapySDR's Python bindings (numpy, no GNU
Radio) and prints one JSON line on stdout:

    samples, rate_measured, rate_error_pct   is the radio really delivering its rate?
    overflows, timeouts, errors              dropped samples: must stay 0 on a healthy box
    noise_dbfs, dc_dbfs                      level with a 50 ohm terminator or an antenna
    carrier_offset_hz, carrier_snr_db, ppm   with --carrier: tuning error in ppm, the value
                                             to put in the stations file (devices: <name>: ppm)

ppm follows the rtl_sdr / SoapySDR convention: positive when the radio's
clock runs fast, which makes every signal appear lower than it is.

Tune `freq` a little away from the carrier (e.g. 100 kHz) so the carrier is
not hidden under the radio's DC spike. In Switzerland 2G is switched off, so
kalibrate (GSM) does not work: use a carrier you trust, ideally from a
generator locked to a 10 MHz GPS reference (docs/bringup.md lists options).
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import asdict, dataclass

import numpy as np

from . import streamloss

KEEP_MAX = 1 << 22  # samples kept for analysis (32 MB as complex64)
NFFT_MAX = 1 << 20
WARMUP_S = 0.5  # first samples after start are dropped: PLLs and AGC settle


@dataclass
class StreamStats:
    samples: int = 0
    elapsed: float = 0.0
    overflows: int = 0
    timeouts: int = 0
    errors: int = 0
    # Seconds missing by the clock or the driver's time stamps, reported or not.
    lost_s: float = 0.0
    rate_configured: float | None = (
        None  # actual driver setting, independent of wall-clock throughput
    )
    # What was set stage by stage, "LNA=9,MIX=6,VGA=11". On an Airspy a gain is a
    # step of a preset: a stored result without this had another meaning.
    gain_stages: str | None = None


def noise_dbfs(x: np.ndarray) -> float:
    """Mean power in dB relative to full scale (|x| = 1)."""
    p = float(np.mean(np.abs(x) ** 2)) if len(x) else 0.0
    return round(10 * math.log10(p), 2) if p > 0 else -200.0


def dc_dbfs(x: np.ndarray) -> float:
    m = abs(complex(np.mean(x))) if len(x) else 0.0
    return round(20 * math.log10(m), 2) if m > 0 else -200.0


def spectrum(
    x: np.ndarray, rate: float, nfft: int | None = None, *, remove_dc: bool = False
) -> tuple[np.ndarray, np.ndarray]:
    """Averaged power spectrum (Welch, Hann window): (freqs Hz, power dB), DC in the middle."""
    if nfft is None:
        nfft = min(NFFT_MAX, 1 << max(8, int(math.log2(max(len(x), 256) / 4))))
    nfft = min(nfft, len(x))
    win = np.hanning(nfft).astype(np.float32)
    blocks = len(x) // nfft
    acc = np.zeros(nfft)
    for i in range(blocks):
        seg = x[i * nfft : (i + 1) * nfft]
        if remove_dc:
            # Subtract before windowing, one Welch block at a time. Removing
            # only the FFT centre bin leaves the Hann sidelobes in the search.
            seg = seg - complex(np.mean(seg, dtype=np.complex128))
        acc += np.abs(np.fft.fft(seg * win)) ** 2
    acc = np.fft.fftshift(acc / max(blocks, 1))
    freqs = np.fft.fftshift(np.fft.fftfreq(nfft, 1 / rate))
    return freqs, 10 * np.log10(acc + 1e-30)


def find_carrier(
    x: np.ndarray, rate: float, expected: float, search: float
) -> tuple[float, float] | None:
    """Strongest peak within expected +- search Hz: (offset Hz, SNR dB), or None.

    The peak is refined by fitting a parabola through the three highest bins,
    so the result is far finer than one FFT bin.
    """
    if len(x) < 4 or not 0 < abs(expected) < rate / 2:
        return None
    freqs, pdb = spectrum(x, rate, remove_dc=True)
    df = freqs[1] - freqs[0]
    mask = np.abs(freqs - expected) <= search
    if not mask.any():
        return None
    idx = np.flatnonzero(mask)
    k = int(idx[np.argmax(pdb[idx])])
    # At high tuning frequencies a 50 ppm search can reach the DC spike.
    # A maximum at either search boundary may be an out-of-band sidelobe.
    if k == idx[0] or k == idx[-1] or abs(freqs[k]) <= max(1000, 3 * df):
        return None
    a, b, c = pdb[k - 1], pdb[k], pdb[k + 1]
    den = a - 2 * b + c
    if not den < 0:
        return None
    delta = 0.5 * (a - c) / den
    snr = float(pdb[k] - np.median(pdb))
    return float(freqs[k] + delta * df), round(snr, 1)


def ppm_error(measured: float, expected: float, tuned: float) -> float:
    """Clock error in ppm from where a known carrier showed up.

    The tuner and ADC share a clock. With fractional error e, the observed
    baseband frequency is (tuned + expected) / (1 + e) - tuned. The ADC
    term matters on HF where the baseband offset is a large fraction of RF.
    """
    if tuned + measured <= 0:
        raise ValueError("carrier must be above zero Hz")
    return (expected - measured) / (tuned + measured) * 1e6


# -------------------------------------------------------------------- sources


def stream_soapy(
    args: str,
    freq: float,
    rate: float,
    gain: float | None,
    settings: dict[str, str],
    seconds: float,
    keep: int = KEEP_MAX,
    soapy=None,
) -> tuple[StreamStats, np.ndarray]:
    """Stream from a real radio for `seconds` and count every problem."""
    if soapy is None:
        import SoapySDR as soapy

    from .devices import driver_settings

    settings = driver_settings(settings)
    rx = soapy.SOAPY_SDR_RX
    sdr = soapy.Device(args)
    # Noisemap opens a fresh device for each burst. Confirm the receiver's
    # own rates on this handle, even for an explicit --rate or after a probe.
    from .devices import OWN_RATES, native_rate, soapy_driver

    if soapy_driver(args) in OWN_RATES:
        native_rate(soapy_driver(args), sdr, rx, rate)
    for k, v in settings.items():
        sdr.writeSetting(k, str(v))
    from .devices import bypass_unused_xb200

    bypass_unused_xb200(sdr, soapy_driver(args), freq, settings)
    sdr.setSampleRate(rx, 0, rate)
    sdr.setFrequency(rx, 0, freq)
    try:
        configured = float(sdr.getSampleRate(rx, 0))
    except (AttributeError, RuntimeError, TypeError, ValueError):
        configured = None
    from . import gainenv

    def set_named(name, db):
        sdr.setGain(rx, 0, name, db)

    def known():
        return sdr.listGains(rx, 0)

    if gain is not None:
        if sdr.hasGainMode(rx, 0):
            sdr.setGainMode(rx, 0, False)
        stages = gainenv.set_overall(
            soapy_driver(args), gain, lambda db: sdr.setGain(rx, 0, db), set_named, known
        )
    else:
        if soapy_driver(args) == "hackrf" and any(k.lower() == "amp" for k in gainenv.from_env()):
            # its amplifier does not follow a name alone (gainenv.py)
            sdr.setGain(rx, 0, float(gainenv.hackrf_total(0, gainenv.from_env())))
        stages = gainenv.apply(set_named, known=known)
    stream = sdr.setupStream(rx, soapy.SOAPY_SDR_CF32)
    mtu = int(sdr.getStreamMTU(stream))
    buf = np.empty(mtu, np.complex64)
    kept: list[np.ndarray] = []
    have = 0
    st = StreamStats(
        rate_configured=configured if configured and math.isfinite(configured) else None,
        gain_stages=gainenv.text(stages),
    )
    whole = streamloss.Whole(st.rate_configured or rate)

    def store(count):
        nonlocal have
        if have < keep:
            take = min(count, keep - have)
            kept.append(buf[:take].copy())
            have += take

    def read_late():
        """What waits in the driver when a busy computer let the time run out."""
        sr = sdr.readStream(stream, [buf], mtu, timeoutUs=1_000_000)
        if sr.ret > 0:
            store(sr.ret)
        return sr

    sdr.activateStream(stream)
    try:
        t_start = time.monotonic()
        t0 = None  # clock starts after the warm-up
        while True:
            now = time.monotonic()
            if t0 is not None and now - t0 >= seconds:
                break
            if t0 is None and now - t_start > seconds + 10:
                break  # never got going: report what we have
            sr = sdr.readStream(stream, [buf], mtu, timeoutUs=1_000_000)
            ret = sr.ret
            if ret > 0:
                if t0 is None:
                    if now - t_start < WARMUP_S:
                        continue
                    t0 = time.monotonic()
                    continue  # this block's timing is unknown; count from the next
                st.samples += ret
                whole.came(sr, time.monotonic())
                store(ret)
                if streamloss.told(sr):  # these came, and what followed them was lost
                    st.overflows += 1
            elif ret == soapy.SOAPY_SDR_OVERFLOW:
                if t0 is not None:
                    st.overflows += 1
            elif ret == soapy.SOAPY_SDR_TIMEOUT:
                st.timeouts += 1
            else:
                st.errors += 1
        st.elapsed = (time.monotonic() - t0) if t0 is not None else 0.0
        whole.catch_up(read_late, time.monotonic)
        st.lost_s = round(whole.lost_s, 4)
    finally:
        sdr.deactivateStream(stream)
        sdr.closeStream(stream)
    data = np.concatenate(kept) if kept else np.zeros(0, np.complex64)
    return st, data


def stream_simulated(
    freq: float,
    rate: float,
    seconds: float,
    carrier: float | None = None,
    clock_ppm: float = 0.0,
    noise_dbfs_level: float = -50.0,
    overflows: int = 0,
    keep: int = KEEP_MAX,
    seed: int = 1,
) -> tuple[StreamStats, np.ndarray]:
    """A synthetic radio: noise, an optional carrier, a clock clock_ppm fast."""
    rng = np.random.default_rng(seed)
    n = min(int(rate * seconds), keep)
    sigma = 10 ** (noise_dbfs_level / 20) / math.sqrt(2)
    x = (rng.normal(0, sigma, n) + 1j * rng.normal(0, sigma, n)).astype(np.complex64)
    if carrier is not None:
        # A fast clock tunes the radio high: the carrier lands lower.
        off = carrier / (1 + clock_ppm * 1e-6) - freq
        t = np.arange(n) / rate
        x += (0.1 * np.exp(2j * np.pi * off * t)).astype(np.complex64)
    st = StreamStats(
        samples=int(rate * seconds), elapsed=seconds, overflows=overflows, rate_configured=rate
    )
    return st, x


# ------------------------------------------------------------------- result


def summarize(
    device: str,
    driver: str,
    freq: float,
    rate: float,
    gain: float | None,
    st: StreamStats,
    data: np.ndarray,
    carrier: float | None = None,
    search: float | None = None,
) -> dict:
    measured = st.samples / st.elapsed if st.elapsed > 0 else 0.0
    out: dict = {
        "event": "bench",
        "device": device,
        "driver": driver,
        "freq": freq,
        "rate": rate,
        "gain": gain,
        **asdict(st),
        "rate_measured": round(measured, 1),
        "rate_error_pct": round((measured - rate) / rate * 100, 3) if measured else None,
        "noise_dbfs": noise_dbfs(data),
        "dc_dbfs": dc_dbfs(data),
        "carrier": carrier,
        "carrier_offset_hz": None,
        "carrier_snr_db": None,
        "ppm": None,
    }
    if not st.lost_s:
        del out["lost_s"]  # as everywhere: only once something is missing
    out["elapsed"] = round(st.elapsed, 3)
    if carrier is not None and len(data) >= 4096:
        expected = carrier - freq
        if search is None:
            search = max(5_000.0, freq * 50e-6)  # 50 ppm covers every radio here
        hit = find_carrier(data, rate, expected, search)
        if hit is not None:
            off, snr = hit
            out["carrier_offset_hz"] = round(off, 2)
            out["carrier_snr_db"] = snr
            if (
                snr >= 10
                and st.rate_configured is not None
                and abs(st.rate_configured - rate) <= 1
                and abs(measured - rate) <= rate * 0.005
                and freq + off > 0
            ):
                out["ppm"] = round(ppm_error(off, expected, freq), 3)
    return out


def cmd_bench(args) -> int:
    from .devices import airspy_rate, check_tuning, driver_settings, parse_spec, start_gain
    from .units import parse_hz

    freq = parse_hz(args.freq)
    carrier = parse_hz(args.carrier) if args.carrier else None
    search = parse_hz(args.search) if args.search else None
    settings = {}
    for pair in args.setting or []:
        k, sep, v = pair.partition("=")
        if not sep:
            raise SystemExit(f"--setting needs key=value, got {pair!r}")
        settings[k] = v
    if args.device == "simulate":
        rate = parse_hz(args.rate) if args.rate else 2.4e6
        st, data = stream_simulated(
            freq,
            rate,
            args.seconds,
            carrier=carrier,
            clock_ppm=args.simulate_ppm,
            overflows=args.simulate_overflows,
        )
        result = summarize("simulate", "simulate", freq, rate, args.gain, st, data, carrier, search)
    else:
        spec = parse_spec(args.device)
        if spec.kind == "file":
            raise SystemExit("bench needs a radio (or 'simulate'), not a recording")
        dev = spec.device
        # The same driver serves the R2 and Mini. A Mini can silently keep
        # 6 MS/s when asked for the R2's 2.5 MS/s, invalidating a ppm result.
        if args.rate:
            rate = parse_hz(args.rate)
        elif dev.driver == "airspy":
            rate = airspy_rate(spec.soapy_args())
        else:
            rate = dev.default_rate
        gain = args.gain
        if gain is None:
            gain = start_gain(spec.kind, freq - rate / 2, freq + rate / 2)
        # Setting a bias tee does not extend the radio's tuning range.
        try:
            settings = driver_settings(settings)
            check_tuning(spec, freq, rate, settings)
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        st, data = stream_soapy(
            spec.soapy_args(), freq, rate, gain, {**dev.settings, **settings}, args.seconds
        )
        result = summarize(args.device, spec.kind, freq, rate, gain, st, data, carrier, search)
    print(json.dumps(result), flush=True)
    return 0


def add_parser(sub) -> None:
    b = sub.add_parser("bench", help="stream test: dropped samples, real rate, noise, clock ppm")
    b.add_argument(
        "device", help="rtlsdr[:serial=..], airspy, airspyhf, hackrf, bladerf, sdrplay, or simulate"
    )
    b.add_argument("freq", help="tune here, e.g. 100M")
    b.add_argument("--rate", help="sample rate (Airspy auto-detected, otherwise per device)")
    b.add_argument("--gain", type=float, help="gain in dB (default per device)")
    b.add_argument("--setting", action="append", metavar="KEY=VALUE", help="Soapy setting")
    b.add_argument("--seconds", type=float, default=10.0, help="how long to stream")
    b.add_argument("--carrier", help="frequency of a known carrier: measures ppm")
    b.add_argument("--search", help="look for the carrier this far around it (default 50 ppm)")
    b.add_argument("--simulate-ppm", type=float, default=0.0, help=argparse_hidden())
    b.add_argument("--simulate-overflows", type=int, default=0, help=argparse_hidden())
    b.set_defaults(fn=cmd_bench)


def argparse_hidden() -> str:
    import argparse

    return argparse.SUPPRESS

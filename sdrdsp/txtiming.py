"""Timing and resource checks of the transmit side, without a radio.

`sdrdsp perf --areas tx` measures what a transmission would look like on
the air and how hard the computer works to make it:

    keying      Morse keying (CW, and the Morse ID after every gadget
                transmission): how far each key edge lands from where the
                PARIS timing puts it, over a whole message at 13-30 wpm,
                and how long each edge takes to rise (no key clicks)
    afsk        APRS audio (Bell 202): tone frequencies, bit timing over a
                whole packet, and that the phase never jumps
    chains      the real transmit flowgraphs (`sdrdsp tx-test` CW and NBFM,
                the gadget transmit path) into a stand-in radio sink at the
                HackRF and bladeRF rates: samples out versus the message
                length (a sample clock that drifts shows up here), latency
                through the filters, key edges after resampling, carrier
                offset error, peak level against full scale, how fast the
                chain runs, CPU per second of signal, the time to the first
                sample, the longest stall, and underruns of a radio that
                drains its buffer at the real rate

Every result says how a change may move it (see `guard` in sdrbox perf
check): exact numbers such as edge errors and sample counts must stay put,
speeds may only drop and costs only rise within a tolerance.
"""

from __future__ import annotations

import time

import numpy as np

from . import morse
from .afsk import afsk1200, aprs_frames

AUDIO_RATE = 48000
FBLOCK = 64  # samples per block in the carrier frequency fit

# Ways a guarded number may move; sdrbox perf check reads these.
#   min:   higher is better, fail below baseline * (1 - tol)
#   max:   lower is better, fail above baseline * (1 + tol) + abs
#   exact: fail when further than abs (+ tol * |baseline|) from the baseline
# norm: scale by the run's machine speed index before comparing.


def guard(kind: str, tol: float = 0.0, abs_: float = 0.0, norm: bool = False) -> dict:
    g = {"kind": kind}
    if tol:
        g["tol"] = tol
    if abs_:
        g["abs"] = abs_
    if norm:
        g["norm"] = True
    return g


def _result(name, value, unit, note="", guards=None, **extra) -> dict:
    out = {"area": "tx", "name": name, "value": round(float(value), 3), "unit": unit}
    if note:
        out["note"] = note
    out.update(extra)
    if guards:
        out["guard"] = guards
    return out


# -- edges ---------------------------------------------------------------------


def edges(env: np.ndarray, rate: float, level: float = 0.5) -> np.ndarray:
    """Times (s) where env crosses `level`, interpolated between samples;
    rising edges positive, falling edges negative (sign = direction)."""
    above = env >= level
    idx = np.flatnonzero(above[1:] != above[:-1])
    a, b = env[idx], env[idx + 1]
    frac = np.where(b != a, (level - a) / np.where(b != a, b - a, 1), 0.5)
    t = (idx + frac) / rate
    signed = np.where(above[idx + 1], t, -t)
    # Debounce: ripple on a slow edge can cross the level three times in a
    # few microseconds (up, down, up); keep the first crossing.
    kept: list[float] = []
    skip = False
    for i, e in enumerate(signed):
        if skip:
            skip = False
            continue
        if kept and abs(e) - abs(kept[-1]) < 1e-3 and i + 1 < len(signed):
            skip = True  # drops this back-crossing and the re-crossing after it
            continue
        kept.append(e)
    return np.asarray(kept)


def ideal_edges(text: str, wpm: float, start: float) -> np.ndarray:
    """Where PARIS timing puts each key edge (s) when the text starts at
    `start` (> 0, so that every edge has a sign), same sign convention."""
    dot = 1.2 / wpm
    t, out, on = start, [], False
    for key, n in morse.units(text):
        if key != on:
            out.append(t if key else -t)
            on = key
        t += n * dot
    if on:
        out.append(-t)
    return np.asarray(out)


def edge_errors(measured: np.ndarray, ideal: np.ndarray) -> np.ndarray:
    """Per-edge timing error (s) once the constant delay is taken out."""
    if measured.size != ideal.size or not np.array_equal(np.sign(measured), np.sign(ideal)):
        raise ValueError(f"{measured.size} key edges found, {ideal.size} expected")
    err = np.abs(measured) - np.abs(ideal)
    return err - np.median(err)


def rise_time(env: np.ndarray, rate: float) -> float:
    """Mean 10-90 % rise time (s) of the rising edges."""
    lo, hi = edges(env, rate, 0.1), edges(env, rate, 0.9)
    lo, hi = lo[lo > 0], hi[hi > 0]
    n = min(lo.size, hi.size)
    return float(np.mean(hi[:n] - lo[:n])) if n else 0.0


KEYING_TEXT = "PARIS PARIS VVV DE HB9GUS K"
KEYING_WPM = (13, 18, 20, 25, 30)


def bench_keying(scale: float) -> list[dict]:
    worst, jitter, rises = 0.0, [], []
    for wpm in KEYING_WPM:
        # Silence around the text, as on air, so the first and last edges show.
        pad = np.zeros(AUDIO_RATE // 10)
        env = np.concatenate((pad, morse.envelope(KEYING_TEXT, wpm, AUDIO_RATE), pad))
        err = edge_errors(
            edges(env, AUDIO_RATE), ideal_edges(KEYING_TEXT, wpm, pad.size / AUDIO_RATE)
        )
        worst = max(worst, float(np.abs(err).max()))
        jitter.append(float(err.std()))
        rises.append(rise_time(env, AUDIO_RATE))
    wpms = f"{min(KEYING_WPM)}-{max(KEYING_WPM)} wpm"
    return [
        _result(
            f"CW keying edge error, worst over {wpms}",
            worst * 1e6,
            "us",
            note="key edges against PARIS timing at 48 kS/s, constant delay removed",
            guards={"value": guard("max", abs_=25.0)},
            jitter_us=round(max(jitter) * 1e6, 2),
        ),
        _result(
            "CW key edge rise time (10-90 %)",
            np.mean(rises) * 1e3,
            "ms",
            note="raised-cosine edges against key clicks",
            guards={"value": guard("exact", abs_=0.2)},
        ),
    ]


# -- AFSK ----------------------------------------------------------------------


def _inst_freq(audio: np.ndarray, rate: float, smooth: int) -> np.ndarray:
    n = audio.size
    spec = np.fft.fft(audio)
    h = np.zeros(n)
    h[0] = 1
    h[1 : (n + 1) // 2] = 2
    if n % 2 == 0:
        h[n // 2] = 1
    analytic = np.fft.ifft(spec * h)
    f = np.angle(analytic[1:] * np.conj(analytic[:-1])) * rate / (2 * np.pi)
    if smooth > 1:
        f = np.convolve(f, np.ones(smooth) / smooth, mode="same")
    return f


def afsk_timing(rate: int, packets: int = 2) -> dict:
    """Tone error (Hz), worst bit-edge error (s), baud error (ppm), phase jumps."""
    frames = aprs_frames(packets)
    audio = afsk1200(frames, rate).astype(np.float64) / 32767
    sps = rate / 1200
    f = _inst_freq(audio, rate, max(1, round(sps / 4)))
    env = np.convolve(np.abs(audio) > 0.05, np.ones(round(sps)), mode="same") >= round(sps) * 0.9
    # Edges where the tone switches between 1200 and 2200 Hz, inside packets.
    high = f > 1700
    inside = env[1:-1] & env[2:]
    idx = np.flatnonzero((high[1:] != high[:-1]) & inside)
    # Each edge must sit on a bit boundary of a 1200 baud clock started at the
    # first edge; the residue against that clock is the bit timing error.
    start = idx[0]
    bits = (idx - start) / sps
    err = (bits - np.round(bits)) * sps / rate
    span = np.round(bits[-1]) * sps / rate if bits.size else 0.0
    # Baud error: fit edge time against bit number over the whole packet.
    k = np.round(bits)
    slope = np.polyfit(k, idx / rate, 1)[0] if k.size > 2 else 1 / 1200
    mark = f[(f > 950) & (f < 1450) & env[1:]]
    space = f[(f > 1950) & (f < 2450) & env[1:]]

    tone_err = max(abs(np.median(mark) - 1200), abs(np.median(space) - 2200))
    return {
        "edge_error": float(np.abs(err - np.median(err)).max()),
        "baud_ppm": float((1 / slope - 1200) / 1200 * 1e6),
        "tone_hz": float(tone_err),
        "span": float(span),
    }


def bench_afsk(scale: float) -> list[dict]:
    out = []
    for rate in (48000, 22050):
        m = afsk_timing(rate)
        out.append(
            _result(
                f"APRS AFSK1200 bit timing at {rate} S/s",
                m["edge_error"] * 1e6,
                "us",
                note="worst tone switch against a 1200 baud clock over 2 packets",
                guards={
                    "value": guard("max", abs_=10.0),
                    "baud_ppm": guard("exact", abs_=50.0),
                    "tone_hz": guard("exact", abs_=3.0),
                },
                baud_ppm=round(m["baud_ppm"], 2),
                tone_hz=round(m["tone_hz"], 2),
            )
        )
    return out


# -- transmit chains -----------------------------------------------------------


class _Probe:
    """Stand-in for the radio: a GNU Radio sink that measures what it gets."""

    def __init__(self, rate: float, decim: int, offset: float, steady: float, light: bool = False):
        from gnuradio import gr

        probe = self
        self.rate, self.decim, self.offset = rate, decim, offset
        self.count = 0
        self.peak = 0.0
        self.mags: list[np.ndarray] = []
        self.carry = np.zeros(0, np.float32)
        self.calls: list[tuple[float, int]] = []
        self.zcarry = np.zeros(0, np.complex128)
        self.oncarry = np.zeros(0, bool)
        self.zblock = 0
        self.zmeans: list[tuple[np.ndarray, np.ndarray]] = []
        self.steady = steady
        self.light = light  # timing and count only: what a fast radio sink costs

        class Sink(gr.sync_block):
            def __init__(self):
                gr.sync_block.__init__(self, "tx_probe", [np.complex64], [])

            def work(self, input_items, output_items):
                x = input_items[0]
                probe.take(x)
                return len(x)

        self.block = Sink()

    def take(self, x: np.ndarray) -> None:
        self.calls.append((time.perf_counter(), self.count + x.size))
        if self.light:
            self.count += x.size
            return
        a = np.abs(x)
        if a.size:
            self.peak = max(self.peak, float(a.max()))
        # Carrier: take out the planned offset (exactly, in whole-number
        # arithmetic) and keep the mean of each block of FBLOCK samples that
        # is all key-down; carrier_hz() fits the phase drift of what is left.
        k = self.count + np.arange(x.size, dtype=np.float64)
        turns = np.fmod(self.offset * k, self.rate) / self.rate
        z = np.concatenate((self.zcarry, x * np.exp(-2j * np.pi * turns)))
        on = np.concatenate((self.oncarry, a > self.steady))
        n = z.size // FBLOCK
        if n:
            zb = z[: n * FBLOCK].reshape(n, FBLOCK)
            ok = on[: n * FBLOCK].reshape(n, FBLOCK).all(axis=1)
            idx = self.zblock + np.flatnonzero(ok)
            self.zmeans.append((idx, zb[ok].mean(axis=1)))
        self.zblock += n
        self.zcarry, self.oncarry = z[n * FBLOCK :], on[n * FBLOCK :]
        # Envelope at a low rate for the key edges: means of whole blocks of
        # `decim` samples (the remainder waits for the next call).
        a = np.concatenate((self.carry, a))
        n = a.size // self.decim
        self.mags.append(a[: n * self.decim].reshape(n, self.decim).mean(axis=1))
        self.carry = a[n * self.decim :]
        self.count += x.size

    def envelope(self) -> np.ndarray:
        return np.concatenate(self.mags) if self.mags else np.zeros(0)

    def carrier_hz(self) -> float:
        """Carrier error (Hz) against the planned offset: the phase slope of
        each key-down stretch, pooled (key-up gaps may hide whole turns)."""
        if not self.zmeans:
            return float("nan")
        idx = np.concatenate([i for i, _ in self.zmeans])
        z = np.concatenate([m for _, m in self.zmeans])
        if idx.size < 3:
            return float("nan")
        cut = np.flatnonzero(np.diff(idx) != 1) + 1
        sxy = sxx = 0.0
        for seg_i, seg_z in zip(np.split(idx, cut), np.split(z, cut), strict=True):
            if seg_i.size < 3:
                continue
            t = seg_i * FBLOCK / self.rate
            ph = np.unwrap(np.angle(seg_z))
            t, ph = t - t.mean(), ph - ph.mean()
            sxy += float(np.dot(t, ph))
            sxx += float(np.dot(t, t))
        return sxy / sxx / (2 * np.pi) if sxx else float("nan")

    def underruns(self, t0: float, buffer_s: float) -> int:
        """How often a radio that starts once its buffer is full and then
        drains it at the real rate would have found it empty."""
        need = int(buffer_s * self.rate)
        start = next((t for t, n in self.calls if n >= need), None)
        if start is None:
            return 0 if self.count < need else 1
        runs, last = 0, False
        for t, n in self.calls:
            if t <= start:
                continue
            short = n < min(self.count, (t - start) * self.rate)
            runs += short and not last
            last = short
        return runs


def _tx_chain(kind: str, tx_rate: float, message: np.ndarray, offset: float):
    """The flowgraph block that turns the message into radio samples."""
    if kind == "gadget":
        from .gadgets.txpath import tx_baseband

        return tx_baseband(message.astype(np.complex64), tx_rate, offset)
    from .tx import TxBaseband

    return TxBaseband(kind, message, tx_rate, offset)


def run_chain(kind: str, tx_rate: float, wpm: float = 30.0, carrier_s: float = 0.3) -> dict:
    """One transmit flowgraph into the probe; every timing number of it."""
    from gnuradio import gr

    from .tx import baseband_message

    msg = baseband_message("cw", "HB9GUS", carrier_s=carrier_s, wpm=wpm)
    if kind == "nbfm":
        msg = baseband_message("nbfm", "HB9GUS", carrier_s=carrier_s, wpm=wpm)
    elif kind == "gadget":
        from .gadgets.txpath import with_id

        # A plain carrier at the ID's level, then "DE HB9GUS" keyed (AM).
        quiet = np.zeros(AUDIO_RATE // 10, np.complex64)
        carrier = np.full(int(carrier_s * AUDIO_RATE), 0.7, np.complex64)
        msg = with_id(np.concatenate((quiet, carrier)), "HB9GUS", fm=False, wpm=wpm)
    offset = 100e3
    decim = max(1, int(tx_rate // AUDIO_RATE))
    # Run 1, a radio-like sink that only counts: speed, CPU, stalls, underruns.
    fast = _Probe(tx_rate, decim, offset, 1.0, light=True)
    tb = gr.top_block(f"tx timing {kind}")
    tb.connect(_tx_chain(kind, tx_rate, msg, offset), fast.block)
    cpu0, t0 = time.process_time(), time.perf_counter()
    tb.start()
    tb.wait()
    wall, cpu = time.perf_counter() - t0, time.process_time() - cpu0
    # Run 2, the measuring sink: samples, level, carrier, key edges.
    probe = _Probe(tx_rate, decim, offset, steady=0.6 if kind != "nbfm" else 0.3)
    tb = gr.top_block(f"tx check {kind}")
    tb.connect(_tx_chain(kind, tx_rate, msg, offset), probe.block)
    tb.run()
    seconds = msg.size / AUDIO_RATE
    expected = msg.size * tx_rate / AUDIO_RATE
    out = {
        "seconds": seconds,
        "samples_error": probe.count - expected,
        "duration_ppm": (probe.count - expected) / expected * 1e6,
        "peak_dbfs": 20 * np.log10(max(probe.peak, 1e-12)),
        "carrier_error_hz": probe.carrier_hz(),
        "realtime_x": seconds / max(wall, 1e-9),
        "cpu_per_s": cpu / seconds,
        "first_sample_ms": (fast.calls[0][0] - t0) * 1e3 if fast.calls else float("nan"),
        "longest_stall_ms": max(
            (b[0] - a[0] for a, b in zip(fast.calls, fast.calls[1:], strict=False)),
            default=0.0,
        )
        * 1e3,
        "underruns": fast.underruns(t0, 0.05),
    }
    if kind in ("cw", "gadget"):
        # Key edges at the radio against the same edges in the message.
        env_rate = tx_rate / decim
        got = edges(probe.envelope() / 0.7, env_rate)  # 0.7: the chains' level
        got += decim / 2 / tx_rate  # a block mean belongs to the block's middle
        ideal = edges(np.abs(msg) / (1.0 if kind == "cw" else 0.7), AUDIO_RATE)
        if got.size != ideal.size or not np.array_equal(np.sign(got), np.sign(ideal)):
            raise ValueError(f"{kind}: {got.size} key edges at the radio, {ideal.size} sent")
        err = np.abs(got) - np.abs(ideal)
        out["latency_us"] = float(np.median(err)) * 1e6
        out["edge_error_us"] = float(np.abs(err - np.median(err)).max()) * 1e6
    return out


CHAINS = (
    ("cw", "tx-test CW", 2e6, "hackrf"),
    ("nbfm", "tx-test NBFM", 2e6, "hackrf"),
    ("cw", "tx-test CW", 4e6, "bladerf"),
    ("gadget", "gadget transmit path", 2e6, "hackrf"),
)


def bench_chains(scale: float) -> list[dict]:
    out = []
    for kind, label, rate, radio in CHAINS:
        m = run_chain(kind, rate)
        guards = {
            "value": guard("min", tol=0.4, norm=True),
            # The resamplers drop their last partial block at the end of the
            # message; how much depends on how the scheduler cut the stream.
            "samples_error": guard("exact", abs_=64.0),
            "peak_dbfs": guard("max", abs_=0.3),
            "carrier_error_hz": guard("exact", abs_=0.5),
            "underruns": guard("max"),
            "cpu_per_s": guard("max", tol=0.6, norm=True),
            "first_sample_ms": guard("max", tol=2.0, abs_=100.0),
            "longest_stall_ms": guard("max", tol=2.0, abs_=100.0),
        }
        extra = {
            "samples_error": round(m["samples_error"], 1),
            "duration_ppm": round(m["duration_ppm"], 3),
            "peak_dbfs": round(m["peak_dbfs"], 2),
            "carrier_error_hz": round(m["carrier_error_hz"], 3),
            "cpu_per_s": round(m["cpu_per_s"], 4),
            "first_sample_ms": round(m["first_sample_ms"], 1),
            "longest_stall_ms": round(m["longest_stall_ms"], 1),
            "underruns": m["underruns"],
        }
        if "latency_us" in m:
            guards["latency_us"] = guard("exact", abs_=5.0)
            guards["edge_error_us"] = guard("max", abs_=25.0)
            extra["latency_us"] = round(m["latency_us"], 1)
            extra["edge_error_us"] = round(m["edge_error_us"], 1)
        out.append(
            _result(
                f"{label} at {rate / 1e6:g} MS/s ({radio})",
                m["realtime_x"] * rate / 1e6,
                "MS/s",
                realtime_x=round(m["realtime_x"], 2),
                guards=guards,
                **extra,
            )
        )
    return out


STEPS = (bench_keying, bench_afsk, bench_chains)

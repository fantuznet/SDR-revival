"""Radio feeds for the text inventions: decoder pipes and power sweeps.

The text inventions (APRS, ISM census, PMR446, spectrum watch, coax light)
analyse what a decoder or a sweep prints. `sdrdsp invent live NAME RADIO`
makes those lines from the radio itself, so they run on any radio sdrdsp
knows (Airspy, HackRF, RTL-SDR, bladeRF), not only on the one a tool was
written for:

    direwolf  sdrdsp rx RADIO F nbfm (48 kHz audio on fd 3) | direwolf
    rtl_433   sdrdsp iq RADIO F --channel 250k (ci16 on fd 3) | rtl_433 -r cs16:-
              (on Windows through a named pipe, sdrdsp.winpipe)
    sweep     a SoapySDR step sweep in this process (any radio), or
              hackrf_sweep on a HackRF when the span is wider than one tuning,
              written as hackrf_sweep CSV either way

A recording (file:<rec>.sigmf-meta) goes through the same pipe or, for a
sweep, is cut into the same CSV rows, which is how CI checks these paths
at the Airspy and HackRF sample rates.
"""

from __future__ import annotations

import contextlib
import math
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from .. import procio, streamloss, winpipe
from ..devices import CLEAN_MIDDLE

# Dire Wolf will not start without a config file: a receive-only one.
WINDOWS = sys.platform == "win32"
# Dire Wolf for Windows has no "null" output device: name the first sound card
# (it only receives; nothing is played or keyed).
DIREWOLF_CONF = f"ADEVICE stdin {'0' if WINDOWS else 'null'}\nACHANNELS 1\nCHANNEL 0\nMODEM 1200\n"
# Samples to the decoder: fd 3 on Linux (sdrdsp's stdout moved to stderr by
# the shell); fd 1 on Windows, where a native program inherits only fds 0-2 and
# sdrdsp moves its own stdout to stderr (sdrdsp.sinks.sample_fd).
SAMPLE_FD, SAMPLE_REDIRECT = (1, "") if WINDOWS else (3, " 3>&1 1>&2")
AUDIO_RATE = 48000
DIREWOLF_VOLUME = "0.25"  # packets at 40 to 65 on its scale (sdrbox/commands.py says why)
RTL433_RATE = 250_000
DC_OFFSET_HZ = 250_000
# The rate each radio runs at for one narrow channel (the slowest it does well).
NARROW_RATE = {"airspy": 2.5e6, "hackrf": 2e6, "bladerf": 2e6, "rtlsdr": 1.024e6}
# The rate a sweep runs at: wider steps, fewer retunes.
SWEEP_RATE = {"airspy": 10e6, "hackrf": 10e6, "bladerf": 10e6, "rtlsdr": 2.4e6}
SWEEP_USE = 0.75  # the flat middle of each tuning that is kept
SETTLE_S = 0.02  # samples thrown away after a retune


class FeedError(RuntimeError):
    """A feed cannot start (a program is missing, a span the radio cannot reach)."""


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def hw_flags(hw: dict, rate: float | None = None) -> list[str]:
    """The sdrdsp rx / iq hardware options for a live hw dict."""
    out: list[str] = []
    if rate:
        out += ["--rate", f"{rate:.0f}"]
    if hw.get("gain") is not None:
        out += ["--gain", f"{float(hw['gain']):g}"]
    for k, v in (hw.get("settings") or {}).items():
        out += ["--setting", f"{k}={v}"]
    if hw.get("upconverter"):
        out += ["--upconverter", f"{float(hw['upconverter']):g}"]
    if hw.get("ppm"):
        out += ["--ppm", f"{float(hw['ppm']):g}"]
    return out


def need(tool: str) -> None:
    if not shutil.which(tool):
        from .guide import TOOLS

        raise FeedError(f"{tool} is not installed: {TOOLS.get(tool, 'install it')}")


def pipe_command(
    feed: str,
    source: str,
    kind: str,
    freq: float,
    hw: dict,
    workdir: Path,
    python: str = sys.executable,
) -> str:
    """The shell pipeline that turns a radio (or file:) into decoder lines."""
    prefix = [python, "-m", "sdrdsp"]
    live = kind != "file"
    rate = NARROW_RATE.get(kind) if live else None
    centre = ["--center", f"{freq + DC_OFFSET_HZ:.0f}"] if live and kind not in CLEAN_MIDDLE else []
    if feed == "direwolf":
        need("direwolf")
        conf = workdir / "direwolf-rx.conf"
        conf.write_text(DIREWOLF_CONF)
        rx = [*prefix, "rx", source, f"{freq:.0f}", "nbfm", "--volume", DIREWOLF_VOLUME]
        rx += ["--out", f"fd:{SAMPLE_FD}:{AUDIO_RATE}"]
        rx += centre + hw_flags(hw, rate)
        consumer = ["direwolf", "-c", str(conf), "-r", str(AUDIO_RATE), "-t", "0", "-"]
    elif feed == "rtl_433":
        need("rtl_433")
        rx = [*prefix, "iq", source, f"{freq:.0f}", "--channel", str(RTL433_RATE)]
        rx += ["--out", f"fd:{SAMPLE_FD}", *centre, *hw_flags(hw, rate)]
        # On Windows it reads piped samples as text: hand them over by name there.
        name = winpipe.PLACEHOLDER if WINDOWS else "-"
        consumer = ["rtl_433", "-r", f"cs16:{name}", "-s", str(RTL433_RATE), "-f", f"{freq:.0f}"]
        # autolevel: its fixed limit (-12 dB) misses weak sensors, however clean
        consumer += ["-Y", "autolevel", "-M", "level", "-M", "time:unix", "-F", "json"]
        if WINDOWS:
            consumer = [python, "-m", "sdrdsp.winpipe", *consumer]
    else:
        raise FeedError(f"no pipe for feed {feed!r}")
    # The sample fd carries the samples; sdrdsp's own messages go to stderr.
    return f"{shlex.join(rx)}{SAMPLE_REDIRECT} | {shlex.join(consumer)}"


class Pipe:
    """A running feed pipeline; lines() yields its stdout (None while idle)."""

    def __init__(self, command: str, env: dict | None = None):
        root = str(repo_root())
        env = {**os.environ, **(env or {})}
        env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        self.proc = subprocess.Popen(
            ["sh", "-c", command],
            stdout=subprocess.PIPE,
            text=True,
            errors="replace",
            env=env,
            # one group: stop() ends the whole pipe
            **(
                {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                if WINDOWS
                else {"start_new_session": True}
            ),
        )

    def lines(self) -> Iterator[str | None]:
        from .live import stdin_lines

        try:
            yield from stdin_lines(self.proc.stdout)
        finally:
            self.stop()

    def stop(self) -> None:
        if self.proc.poll() is None and WINDOWS:
            # No process groups to signal: end the shell and its pipe as a tree.
            # Its few status lines are never read: discard them, and do not let
            # a wedged taskkill hold up shutdown.
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=procio.TASKKILL_TIMEOUT,
                )
            with contextlib.suppress(subprocess.TimeoutExpired):
                self.proc.wait(5)
            return
        if self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(5)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)  # type: ignore[attr-defined]


# -- power sweeps ---------------------------------------------------------------


def _bh4(n: int) -> np.ndarray:
    """4-term Blackman-Harris window: sidelobes 92 dB down, so a strong carrier
    does not spill into the next channel of a sweep."""
    k = 2 * np.pi * np.arange(n) / n
    a = (0.35875, 0.48829, 0.14128, 0.01168)
    return (a[0] - a[1] * np.cos(k) + a[2] * np.cos(2 * k) - a[3] * np.cos(3 * k)).astype(
        np.float32
    )


def _psd_db(x: np.ndarray, nfft: int) -> np.ndarray:
    """Averaged power spectrum (dB, fftshifted) of x in nfft-bin pieces."""
    blocks = max(1, len(x) // nfft)
    x = x[: blocks * nfft]
    if len(x) < nfft:
        x = np.concatenate([x, np.zeros(nfft - len(x), x.dtype)])
    win = _bh4(nfft)
    seg = x.reshape(-1, nfft) * win
    p = np.mean(np.abs(np.fft.fft(seg, axis=1)) ** 2, axis=0) / (np.sum(win**2) * nfft)
    return 10 * np.log10(np.fft.fftshift(p) + 1e-20)


def _nfft(rate: float, bin_hz: float) -> int:
    return 1 << max(4, math.ceil(math.log2(max(16.0, rate / bin_hz))))


OVERSAMPLE = 4  # FFT bins per output bin: the window's main lobe stays inside one


def _spectrum(x: np.ndarray, rate: float, bin_hz: float) -> tuple[int, np.ndarray]:
    """(output bins, dB): the FFT runs OVERSAMPLE times finer than `bin_hz` and
    the power is summed back, so a carrier fills one bin, not five."""
    fine = _nfft(rate, bin_hz / OVERSAMPLE)
    db = _psd_db(x, fine)
    p = 10 ** (db / 10)
    nfft = fine // OVERSAMPLE
    return nfft, 10 * np.log10(p.reshape(nfft, OVERSAMPLE).sum(axis=1) + 1e-20)


def csv_row(stamp: float, lo: float, bin_hz: float, n: int, db: np.ndarray) -> str:
    t = time.gmtime(stamp)
    frac = f"{stamp % 1:.3f}"[1:]
    vals = ", ".join(f"{v:.2f}" for v in db)
    hi = lo + bin_hz * len(db)
    return (
        f"{time.strftime('%Y-%m-%d', t)}, {time.strftime('%H:%M:%S', t)}{frac}, "
        f"{lo:.0f}, {hi:.0f}, {bin_hz:.2f}, {n}, {vals}"
    )


def tune_plan(lo: float, hi: float, rate: float) -> list[float]:
    """Centres of the tunings that cover lo..hi with the flat middle of each."""
    use = rate * SWEEP_USE
    steps = max(1, math.ceil((hi - lo) / use))
    first = lo + use / 2
    return [first + i * use for i in range(steps)]


def rows_from_block(
    x: np.ndarray, rate: float, centre: float, lo: float, hi: float, bin_hz: float, zero_if: bool
) -> list[tuple[float, float, np.ndarray]]:
    """One tuning's spectrum cut to its flat middle and to lo..hi: [(lo, bin, dB)]."""
    nfft, db = _spectrum(x, rate, bin_hz)
    width = rate / nfft
    if zero_if:  # the DC spike of a zero-IF radio: patch the middle bins
        mid = nfft // 2
        k = max(1, round(2e3 / width))
        side = np.concatenate([db[mid - 3 * k : mid - k], db[mid + k + 1 : mid + 3 * k + 1]])
        if len(side):
            db[mid - k : mid + k + 1] = np.median(side)
    f = centre + (np.arange(nfft) - nfft // 2 + (OVERSAMPLE - 1) / (2 * OVERSAMPLE)) * width
    half = rate * SWEEP_USE / 2
    keep = (np.abs(f - centre) <= half) & (f >= lo - width / 2) & (f < hi + width / 2)
    if not keep.any():
        return []
    idx = np.nonzero(keep)[0]
    return [(float(f[idx[0]] - width / 2), width, db[idx])]


def soapy_sweep_lines(
    spec,
    lo: float,
    hi: float,
    bin_hz: float,
    hw: dict,
    soapy=None,
    passes: int = 0,
    dwell: float = 0.05,
    clock: Callable[[], float] = time.time,
) -> Iterator[str]:  # pragma: no cover - the radio part; tests use a fake soapy
    """Step a radio across lo..hi and print hackrf_sweep CSV, one row per tuning."""
    if soapy is None:
        import SoapySDR as soapy

    from .. import gainenv
    from ..devices import DEVICES, bypass_unused_xb200, driver_settings, start_gain

    dev = DEVICES[spec.kind]
    rate = float(hw.get("rate") or SWEEP_RATE.get(spec.kind, dev.default_rate))
    up = float(hw.get("upconverter") or 0)
    rx = soapy.SOAPY_SDR_RX
    settings = driver_settings({**dev.settings, **(hw.get("settings") or {})})
    sdr = soapy.Device(spec.soapy_args())
    for k, v in settings.items():
        sdr.writeSetting(k, str(v))
    bypass_unused_xb200(sdr, spec.kind, lo + up, settings)
    sdr.setSampleRate(rx, 0, rate)
    gain = hw.get("gain")
    gain = start_gain(spec.kind, lo + up, hi + up) if gain is None else float(gain)
    if sdr.hasGainMode(rx, 0):
        sdr.setGainMode(rx, 0, False)
    gainenv.set_overall(
        spec.kind,
        gain,
        lambda db: sdr.setGain(rx, 0, db),
        lambda name, db: sdr.setGain(rx, 0, name, db),
        known=lambda: sdr.listGains(rx, 0),
    )
    ppm = float(hw.get("ppm") or 0) if sdr.hasFrequencyCorrection(rx, 0) else 0.0
    stream = sdr.setupStream(rx, soapy.SOAPY_SDR_CF32)
    mtu = int(sdr.getStreamMTU(stream))
    buf = np.empty(mtu, np.complex64)
    want = max(_nfft(rate, bin_hz / OVERSAMPLE) * 4, int(rate * dwell))
    settle = int(rate * SETTLE_S)
    centres = tune_plan(lo, hi, rate)
    zero_if = spec.kind not in CLEAN_MIDDLE
    sdr.activateStream(stream)
    loss = streamloss.Loss()
    teller = streamloss.Teller(loss)
    done = 0
    try:
        while not passes or done < passes:
            for c in centres:
                sdr.setFrequency(rx, 0, c + up)
                if ppm:  # an RTL-SDR's driver sets it back to 0 each time
                    sdr.setFrequencyCorrection(rx, 0, ppm)
                got: list[np.ndarray] = []
                have, thrown, tries = 0, 0, 0
                while have < want and tries < 200:
                    tries += 1
                    sr = sdr.readStream(stream, [buf], mtu, timeoutUs=500_000)
                    if streamloss.told(sr):
                        loss.overflow(time.monotonic())
                        got, have = [], 0  # one measurement holds no gap: start it again
                        continue
                    if sr.ret <= 0:
                        continue
                    if thrown < settle:
                        thrown += sr.ret
                        continue
                    got.append(buf[: sr.ret].copy())
                    have += sr.ret
                teller.tell()
                if not got:
                    raise FeedError(f"{dev.label} sent no samples at {c / 1e6:.3f} MHz")
                x = np.concatenate(got)[:want]
                for row_lo, width, db in rows_from_block(x, rate, c, lo, hi, bin_hz, zero_if):
                    yield csv_row(clock(), row_lo, width, len(x), db)
            done += 1
    finally:
        sdr.deactivateStream(stream)
        sdr.closeStream(stream)


def file_sweep_lines(
    path: str, lo: float, hi: float, bin_hz: float, row_s: float = 0.25
) -> Iterator[str]:
    """A recording as sweep rows: one row per `row_s` seconds over the part of
    lo..hi the recording covers (what a radio parked there would print)."""
    from .. import sigmf_io

    meta = sigmf_io.read_meta(path)
    rate, centre = float(meta["sample_rate"]), float(meta["frequency"])
    t0 = float(meta.get("datetime_epoch") or 0) or time.time()
    n = max(_nfft(rate, bin_hz / OVERSAMPLE) * 4, int(rate * row_s))
    start = 0
    while True:
        x = sigmf_io.read_samples(path, start, n)
        if len(x) < n // 2:
            return
        for row_lo, width, db in _rows_full(x, rate, centre, lo, hi, bin_hz):
            yield csv_row(t0 + start / rate, row_lo, width, len(x), db)
        start += len(x)


def _rows_full(x, rate, centre, lo, hi, bin_hz):
    """Like rows_from_block, over the whole recorded band but its edges."""
    nfft, db = _spectrum(x, rate, bin_hz)
    width = rate / nfft
    f = centre + (np.arange(nfft) - nfft // 2 + (OVERSAMPLE - 1) / (2 * OVERSAMPLE)) * width
    keep = (np.abs(f - centre) <= rate * 0.45) & (f >= lo - width / 2) & (f < hi + width / 2)
    if not keep.any():
        return []
    idx = np.nonzero(keep)[0]
    return [(float(f[idx[0]] - width / 2), width, db[idx])]


def hackrf_sweep_command(spec, lo: float, hi: float, bin_hz: float, hw: dict) -> list[str]:
    """hackrf_sweep for a span wider than one tuning (it sweeps 20 MHz at a time
    much faster than a retune loop); whole MHz, as hackrf_sweep wants."""
    need("hackrf_sweep")
    lo_m, hi_m = int(lo // 1e6), math.ceil(hi / 1e6)
    if hi_m - lo_m < 1:
        hi_m = lo_m + 1
    cmd = ["hackrf_sweep", "-f", f"{lo_m}:{hi_m}", "-w", f"{max(2445, int(bin_hz))}"]
    serial = next(
        (p.split("=", 1)[1] for p in spec.args.split(",") if p.strip().startswith("serial=")), ""
    )
    if serial:
        cmd += ["-d", serial]
    gain = hw.get("gain")
    if gain is not None:
        from ..gainenv import hackrf_stages

        stages = hackrf_stages(float(gain))
        cmd += ["-l", str(stages["LNA"]), "-g", str(stages["VGA"])]
    return cmd


def sweep_lines(
    spec, lo: float, hi: float, bin_hz: float, hw: dict, warn=print
) -> tuple[Iterator[str | None], Pipe | None]:
    """Sweep rows from a radio or a recording; (lines, pipe to stop or None)."""
    from .live import radio_ranges

    if spec.kind == "file":
        return iter(file_sweep_lines(spec.args, lo, hi, bin_hz)), None
    rs = radio_ranges(spec, float(hw.get("upconverter") or 0), hw.get("settings"), lo)
    lo_r = max(lo, min(a for a, b in rs if b >= lo) if any(b >= lo for a, b in rs) else lo)
    hi_r = min(hi, max(b for a, b in rs if a <= hi) if any(a <= hi for a, b in rs) else hi)
    if lo_r >= hi_r:
        raise FeedError(f"{lo / 1e6:g}-{hi / 1e6:g} MHz is outside this radio's range")
    if (lo_r, hi_r) != (lo, hi):
        warn(
            f"sweeping {lo_r / 1e6:g}-{hi_r / 1e6:g} MHz: the radio does not reach all of "
            f"{lo / 1e6:g}-{hi / 1e6:g} MHz",
            file=sys.stderr,
        )
    rate = float(hw.get("rate") or SWEEP_RATE.get(spec.kind, 2.4e6))
    if spec.kind == "hackrf" and hi_r - lo_r > rate * SWEEP_USE and shutil.which("hackrf_sweep"):
        pipe = Pipe(shlex.join(hackrf_sweep_command(spec, lo_r, hi_r, bin_hz, hw)))
        return pipe.lines(), pipe
    return iter(soapy_sweep_lines(spec, lo_r, hi_r, bin_hz, hw)), None

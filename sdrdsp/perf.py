"""Benchmarks of the signal side: how much radio this computer can handle.

    python3 -m sdrdsp perf                 # all areas, about a minute
    python3 -m sdrdsp perf --quick         # a few seconds, for CI smoke runs
    python3 -m sdrdsp perf --areas dsp     # one area: stream, dsp, scans, decoders or tx

No radio is needed: every benchmark works on synthetic samples, with the
same amount of work on every machine, so the numbers from a Debian i5, an
Ubuntu Pi 4 and a GitHub runner compare directly. One JSON object goes to
stdout (`sdrbox perf` merges it with the controller's own benchmarks):

    stream     sample format conversion (what each radio's USB stream needs
               before any DSP), a pipe between two processes (rtl_sdr | decoder
               style), and the GNU Radio scheduler on its own
    dsp        FFTs (spectrum and waterfall) and the real receive chains of
               sdrdsp.chains at RTL, Airspy and HackRF rates, alone and as
               several channels sharing one wide stream; then the shared FFT
               channelizer (sdrdsp.accel) on the CPU and, when there is one,
               a Vulkan GPU, for 8, 16 and 32 channels
    scans      reading a recording of a whole band: FM stations, DMR networks
               and TETRA networks, each with every sender found
    decoders   the built-in signal and Morse decoders, and multimon-ng and
               Dire Wolf (atest) on synthetic APRS packets when installed
    tx         the transmit side (sdrdsp.txtiming): Morse keying and APRS
               timing, and the real transmit flowgraphs into a stand-in radio
               (samples, latency, carrier error, peak level, underruns, CPU)

Every run also reports its peak memory, and the environment carries a
machine speed index (a fixed FFT and Python workload) that `sdrbox perf
check` divides speeds by, so a slower CI runner is not mistaken for a
slower change. Results may carry a `guard` saying how each number may move
against a recorded baseline (see sdrdsp.txtiming.guard).

Every result carries `realtime_x` where it makes sense: 1.0 means exactly
keeping up with a live radio, 10 means one core does ten such jobs (in
theory: USB, memory and other jobs share the machine).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Callable
from pathlib import Path

import numpy as np

from . import procio, txtiming
from .afsk import afsk1200, aprs_frames

AREAS = ("stream", "dsp", "scans", "decoders", "tx")

# What each radio delivers on its USB link (Max's models, at the rates sdrbox uses).
# rate in samples/s, SigMF datatype of the raw stream, bytes per complex sample.
RADIOS = {
    "rtlsdr": (2.4e6, "cu8", 2),
    "airspy": (10e6, "ci16_le", 4),
    "hackrf": (20e6, "ci8", 2),
    "bladerf": (40e6, "ci16_le", 4),
}


def _result(area, name, value, unit, realtime_x=None, note="", **extra) -> dict:
    out = {"area": area, "name": name, "value": round(float(value), 3), "unit": unit}
    if realtime_x is not None:
        out["realtime_x"] = round(float(realtime_x), 2)
    if note:
        out["note"] = note
    out.update(extra)
    return out


def best_of(fn: Callable[[], object], repeat: int = 3) -> float:
    """Shortest wall time of `repeat` runs: the least disturbed by other work."""
    best = math.inf
    for _ in range(max(1, repeat)):
        t0 = time.perf_counter()
        fn()
        best = min(best, time.perf_counter() - t0)
    return max(best, 1e-9)


# -- stream ------------------------------------------------------------------


def _raw_samples(datatype: str, n: int) -> np.ndarray:
    rng = np.random.default_rng(7)
    if datatype == "cu8":
        return rng.integers(0, 256, 2 * n, dtype=np.uint8)
    if datatype == "ci8":
        return rng.integers(-128, 128, 2 * n, dtype=np.int8)
    return rng.integers(-2048, 2048, 2 * n, dtype=np.int16)  # 12-bit ADC in 16 bits


def to_complex(raw: np.ndarray, datatype: str) -> np.ndarray:
    """Raw interleaved IQ -> complex64, as SoapySDR's CF32 conversion does."""
    f = raw.astype(np.float32)
    if datatype == "cu8":
        f -= 127.5
        f *= 1 / 127.5
    elif datatype == "ci8":
        f *= 1 / 128.0
    else:
        f *= 1 / 2048.0
    return f.view(np.complex64)


def bench_convert(scale: float) -> list[dict]:
    out = []
    n = int(4e6 * scale)
    for datatype in ("cu8", "ci8", "ci16_le"):
        raw = _raw_samples(datatype, n)
        secs = best_of(lambda raw=raw, dt=datatype: to_complex(raw, dt))
        msps = n / secs / 1e6
        radios = [r for r, (_, dt, _) in RADIOS.items() if dt == datatype]
        rate = max(RADIOS[r][0] for r in radios)
        out.append(
            _result(
                "stream",
                f"convert {datatype} to cf32",
                msps,
                "MS/s",
                realtime_x=msps * 1e6 / rate,
                note=f"vs {', '.join(radios)} at {rate / 1e6:g} MS/s",
            )
        )
    return out


PIPE_READER = (
    "import sys\n"
    "r = sys.stdin.buffer\n"
    "n = 0\n"
    "while True:\n"
    "    b = r.read(1 << 18)\n"
    "    if not b: break\n"
    "    n += len(b)\n"
    "print(n)\n"
)


def bench_pipe(scale: float) -> list[dict]:
    """Bytes through a pipe to another process: rtl_sdr | multimon-ng style."""
    total = int(256e6 * scale)
    chunk = bytes(1 << 18)
    t0 = time.perf_counter()
    p = subprocess.Popen(
        [sys.executable, "-c", PIPE_READER], stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    sent = 0
    while sent < total:
        p.stdin.write(chunk)
        sent += len(chunk)
    p.stdin.close()
    got = int(p.stdout.read() or 0)
    p.wait()
    secs = time.perf_counter() - t0
    mbps = got / secs / 1e6
    need = RADIOS["bladerf"][0] * RADIOS["bladerf"][2]
    return [
        _result(
            "stream",
            "pipe between processes",
            mbps,
            "MB/s",
            realtime_x=mbps * 1e6 / need,
            note="vs bladeRF 40 MS/s ci16 (160 MB/s)",
            # The kernel's pipes, not our code: halves from run to run on the
            # same runner type, so only a collapse fails.
            guard={"realtime_x": {"kind": "min", "tol": 0.75, "norm": True}},
        )
    ]


def bench_gr_scheduler(scale: float) -> list[dict]:
    from gnuradio import blocks, gr

    n = int(50e6 * scale)
    buf = np.zeros(1 << 16, dtype=np.complex64)

    def run():
        tb = gr.top_block()
        src = blocks.vector_source_c(buf, True)
        tb.connect(
            src, blocks.head(gr.sizeof_gr_complex, n), blocks.null_sink(gr.sizeof_gr_complex)
        )
        tb.run()

    secs = best_of(run, 3)
    msps = n / secs / 1e6
    return [
        _result(
            "stream",
            "GNU Radio source to sink",
            msps,
            "MS/s",
            realtime_x=msps * 1e6 / RADIOS["bladerf"][0],
            note="scheduler and buffers only, vs bladeRF 40 MS/s",
            # Thread hand-offs between two blocks: halves from run to run on
            # the same shared runner (CI, Dec 2026), so only a collapse fails.
            guard={"realtime_x": {"kind": "min", "tol": 0.75, "norm": True}},
        )
    ]


# -- dsp ---------------------------------------------------------------------


def bench_fft(scale: float) -> list[dict]:
    out = []
    for nfft in (4096, 65536):
        rows = max(4, int(2e6 * scale) // nfft)
        x = (np.random.default_rng(3).standard_normal((rows, nfft)) * (1 + 1j)).astype(np.complex64)
        win = np.hanning(nfft).astype(np.float32)

        def run(x=x, win=win):
            spec = np.fft.fft(x * win, axis=1)
            return 10 * np.log10(np.abs(spec) ** 2 + 1e-20)

        secs = best_of(run)
        msps = rows * nfft / secs / 1e6
        out.append(
            _result(
                "dsp",
                f"spectrum FFT {nfft} points",
                msps,
                "MS/s",
                realtime_x=msps * 1e6 / RADIOS["hackrf"][0],
                note="window + FFT + dB, vs HackRF 20 MS/s",
                ffts_per_s=round(rows / secs),
            )
        )
    return out


def _run_receivers(
    in_rate: float, channels: list[tuple[float, str]], seconds: float, engine=None
) -> float:
    """Wall time for `channels` receivers (offset, mode) on `seconds` of one stream.

    engine: an accel Engine whose plan matches `channels`; the receivers then
    share its FFT channelizer instead of each filtering the full stream.
    """
    from gnuradio import blocks, gr

    from .chains import Receiver, widen

    n = int(in_rate * seconds)
    rng = np.random.default_rng(5)
    buf = (rng.standard_normal(1 << 16) + 1j * rng.standard_normal(1 << 16)).astype(np.complex64)
    buf *= 0.1
    tb = gr.top_block()
    # Widened like a real source (sdrdsp.sources): the head block stands in for it.
    src = widen(blocks.vector_source_c(buf, True), in_rate)
    head = widen(blocks.head(gr.sizeof_gr_complex, n), in_rate)
    tb.connect(src, head)
    shared = None
    if engine is not None:
        from .accel.block import FastConvChannelizer

        shared = FastConvChannelizer(engine)
        tb.connect(head, shared)
    for i, (offset, mode) in enumerate(channels):
        if shared is None:
            rx = Receiver(in_rate, offset, mode)
            tb.connect(head, rx, blocks.null_sink(gr.sizeof_float))
        else:
            c = engine.plan.channels[i]
            rx = Receiver(c.out_rate, c.residual, mode)
            tb.connect((shared, i), rx, blocks.null_sink(gr.sizeof_float))
    t0, c0 = time.perf_counter(), time.process_time()
    tb.run()
    _run_receivers.cpu = time.process_time() - c0
    return max(time.perf_counter() - t0, 1e-9)


def _cpu_per_channel(seconds: float, channels: int) -> dict:
    """Cores one live channel keeps busy (all threads, GNU Radio's included)."""
    cpu = getattr(_run_receivers, "cpu", 0.0)
    return {"cpu_per_channel": round(cpu / seconds / channels, 4)}


def bench_receivers(scale: float) -> list[dict]:
    seconds = 2.0 * scale
    cases = [
        ("rtlsdr", "nbfm", 2.4e6),
        ("rtlsdr", "wbfm", 2.4e6),
        ("rtlsdr", "am", 2.4e6),
        ("airspy", "nbfm", 10e6),
        ("hackrf", "nbfm", 20e6),
    ]
    out = []
    for radio, mode, rate in cases:
        # Quick runs are a few tens of milliseconds each, where a shared
        # runner's hiccup halves the number: keep the calmest of three (and
        # that run's CPU time).
        secs, cpu = math.inf, 0.0
        for _ in range(3):
            got = _run_receivers(rate, [(rate / 8, mode)], seconds)
            if got < secs:
                secs, cpu = got, _run_receivers.cpu
        _run_receivers.cpu = cpu
        rt = seconds / secs
        out.append(
            _result(
                "dsp",
                f"{mode.upper()} receiver at {rate / 1e6:g} MS/s ({radio})",
                rate * rt / 1e6,
                "MS/s",
                realtime_x=rt,
                **_cpu_per_channel(seconds, 1),
            )
        )
    # One Airspy covering the 2 m band: 8 NBFM channels from one 10 MS/s stream.
    offs = [(-3.5e6 + i * 1e6, "nbfm") for i in range(8)]
    secs = _run_receivers(10e6, offs, seconds)
    rt = seconds / secs
    out.append(
        _result(
            "dsp",
            "8 NBFM channels from one 10 MS/s stream (airspy)",
            10 * rt,
            "MS/s",
            realtime_x=rt,
            **_cpu_per_channel(seconds, 8),
        )
    )
    return out


def bench_accel(scale: float) -> list[dict]:
    """8, 16 and 32 NBFM channels from 10 MS/s: per-channel filters vs the
    shared FFT channelizer on the CPU and on the GPU (Vulkan, when one works)."""
    from . import accel
    from .accel.engine import CpuBackend, Engine

    seconds = 2.0 * scale
    out = []
    info = accel.probe()
    gpu = info.get("selected")
    note = f"GPU: {gpu['name']} ({gpu['type']})" if gpu else f"no GPU: {info.get('error')}"
    cuda = accel.probe_cuda()
    for count in (8, 16, 32):
        offs = [(-4.6e6 + i * 9.2e6 / (count - 1), "nbfm") for i in range(count)]
        plan = accel.FastConvPlan(10e6, [accel.ChannelSpec(o, 48000, 10.4e3) for o, _ in offs])
        backends = [("off", None), ("cpu", lambda p=plan: CpuBackend(p))]
        if gpu:
            from .accel.vulkan import VulkanBackend

            backends.append(("vulkan", lambda p=plan: VulkanBackend(p)))
        if cuda.get("available"):
            from .accel.engine import CudaBackend

            backends.append(("cuda", lambda p=plan: CudaBackend(p)))
        if count == 8:
            backends = backends[1:]  # bench_receivers already ran the per-channel filters
        for name, make in backends:
            engine = None if make is None else Engine(plan, make(), fallback=False)
            secs = _run_receivers(10e6, offs, seconds, engine)
            if engine is not None:
                engine.close()
            rt = seconds / secs
            label = {
                "off": "per-channel filters",
                "cpu": "FFT channelizer, CPU",
                "vulkan": "FFT channelizer, GPU",
                "cuda": "FFT channelizer, CUDA",
            }[name]
            out.append(
                _result(
                    "dsp",
                    f"{count} NBFM channels from 10 MS/s, {label}",
                    10 * rt,
                    "MS/s",
                    realtime_x=rt,
                    note=note
                    if name == "vulkan"
                    else (f"CUDA: {cuda.get('name')}" if name == "cuda" else ""),
                    accel=name,
                    **({"vulkan_type": gpu["type"]} if name == "vulkan" else {}),
                    **_cpu_per_channel(seconds, count),
                )
            )
    if not gpu:
        out.append(_result("dsp", "FFT channelizer, GPU", 0, "MS/s", skipped=True, note=note))
    out += gpu_checks(gpu, note)
    return out


def gpu_checks(gpu, note: str) -> list[dict]:
    """GPU memory one 32-channel plan needs (computed, so also without a GPU)
    and, with a GPU, how far its channels are from the CPU's."""
    from . import accel
    from .accel.engine import CpuBackend, Engine
    from .accel.vulkan import plan_memory

    offs = [-4.6e6 + i * 9.2e6 / 31 for i in range(32)]
    plan = accel.FastConvPlan(10e6, [accel.ChannelSpec(o, 48000, 10.4e3) for o in offs])
    out = [
        _result(
            "dsp",
            "GPU memory for a 32-channel plan at 10 MS/s",
            plan_memory(plan) / 2**20,
            "MiB",
            note="what sdrvk_chan_new allocates; the GTX 750 has 1-2 GiB",
            guard={"value": {"kind": "max", "tol": 0.1}},
        )
    ]
    if not gpu:
        return out
    from .accel.vulkan import VulkanBackend

    rng = np.random.default_rng(11)
    n = plan.hop * min(plan.blocks, 8)
    x = ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) * 0.1).astype(np.complex64)
    cpu = Engine(plan, CpuBackend(plan), fallback=False)
    vk = Engine(plan, VulkanBackend(plan), fallback=False)
    try:
        err = max(
            float(np.abs(a - b).max()) for a, b in zip(cpu.process(x), vk.process(x), strict=True)
        )
        scale = max(float(np.abs(a).max()) for a in cpu.process(x))
    finally:
        cpu.close()
        vk.close()
    out.append(
        _result(
            "dsp",
            "GPU channelizer error against the CPU, 32 channels",
            err / max(scale, 1e-12) * 1e6,
            "ppm of peak",
            note=note,
            guard={"value": {"kind": "max", "tol": 1.0, "abs": 5.0}},
        )
    )
    return out


# -- scans of a whole band ---------------------------------------------------


def _fm_station(number: int, seconds: float) -> np.ndarray:
    """RDS bits of one made-up station that sends its name over and over."""
    from . import rds

    name = f"PERF {number:02d} "
    groups = [
        [0x4000 + number, 10 << 5 | i, 0xE0E0, ord(name[2 * i]) << 8 | ord(name[2 * i + 1])]
        for i in range(4)
    ]
    need = int(seconds * rds.BIT_RATE / 104) + 1
    return rds.encode((groups * (need // 4 + 1))[:need])


def bench_scans(scale: float, workdir: Path) -> list[dict]:
    """The wait after a recording is made: a band read once, all its senders found.

    A scan needs its second or two of signal, so quick runs do the same work.
    """
    from . import fmscan, sigmf_io
    from .dmr import networks
    from .dmr import synth as dmr
    from .tetra import scan as tetra_scan
    from .tetra import synth as tetra

    def fm(path):
        found = fmscan.survey(path)["stations"]
        return {s["frequency_hz"] for s in found if s["name"]}

    def dmr_channels(path):
        return {ch["frequency_hz"] for ch in networks.survey(path)["channels"]}

    def tetra_carriers(path):
        found = tetra_scan.scan_recording(path)["carriers"]
        return {round(c["cell"]["main_carrier_hz"]) for c in found if c.get("cell")}

    def fm_scene(hz, seconds):
        sent = [fmscan.Sent(f, _fm_station(i, seconds), -float(i)) for i, f in enumerate(hz)]
        return fmscan.scene(sent, 98e6, 5e6, seconds)

    def dmr_scene(hz, seconds):
        sent = [
            dmr.Channel(f, 1 + i % 15, ("voice", "idle"), level_db=-i / 2) for i, f in enumerate(hz)
        ]
        return dmr.scene(sent, 438.8e6, 5e6, seconds)

    def tetra_scene(hz, seconds):
        cells = [(tetra.Cell(dl_hz=f, mnc=i + 1), -3.0 * i) for i, f in enumerate(hz)]
        return tetra.scene(cells, 420e6, 2.048e6, seconds)

    jobs = [
        ("FM stations", "stations", fm_scene, fm, 98e6, 5e6, 1.5,
         [95.8e6 + 400e3 * i for i in range(12)]),
        ("DMR networks", "channels", dmr_scene, dmr_channels, 438.8e6, 5e6, 1.5,
         [436.6e6 + 275e3 * i for i in range(16)]),
        ("TETRA networks", "carriers", tetra_scene, tetra_carriers, 420e6, 2.048e6, 2.0,
         [419.4e6 + 400e3 * i for i in range(4)]),
    ]  # fmt: skip
    out = []
    for name, what, scene, read, centre, rate, seconds, hz in jobs:
        path = sigmf_io.write_samples(
            workdir / f"scan-{what}", scene(hz, seconds), rate, centre, datatype="ci16_le"
        )
        got: set = set()
        secs = best_of(lambda read=read, path=path, got=got: got.update(read(path)), 2)
        for file in workdir.glob(f"scan-{what}.*"):
            file.unlink()
        out.append(
            _result(
                "scans",
                f"{name}, {seconds:g} s at {rate / 1e6:g} MS/s, {len(hz)} {what}",
                secs,
                "s",
                realtime_x=seconds / secs,
                note="time to read the recording",
                decoded=sum(any(abs(f - g) < 1000 for g in got) for f in hz),
                expected=len(hz),
                guard={
                    "realtime_x": {"kind": "min", "tol": 0.4, "norm": True},
                    "decoded": {"kind": "min"},
                },
            )
        )
    return out


# -- decoders ----------------------------------------------------------------


def bench_events(scale: float) -> list[dict]:
    from .events import EventDecoder
    from .testsignal import make_iq

    rate = 48000.0
    out = []
    text = "CQ CQ DE N0CALL N0CALL K " * max(1, round(4 * scale))
    iq = make_iq("am", 1.0, rate, 0.0, morse=text, wpm=25.0)
    seconds = iq.size / rate
    for kind in ("signal", "morse"):
        decoded = []

        def run(kind=kind, decoded=decoded):
            dec = EventDecoder(kind, rate, threshold_db=-20.0)
            evs = []
            for i in range(0, iq.size, 8192):
                evs += dec.feed(iq[i : i + 8192])
            evs += dec.finish()
            decoded[:] = evs

        secs = best_of(run, 5)  # milliseconds of work: take the calmest of five
        extra = {}
        if kind == "morse":
            got = " ".join(e.get("text", "") for e in decoded)
            extra["correct"] = "N0CALL" in got
        out.append(
            _result(
                "decoders",
                f"sdrdsp {kind} events on a 48 kS/s channel",
                seconds / secs,
                "x realtime",
                realtime_x=seconds / secs,
                guard={"realtime_x": {"kind": "min", "tol": 0.5, "norm": True}},
                **extra,
            )
        )
    return out


# Decoder benchmarks print one line per frame; --scale multiplies the frames.
# A run over this ceiling is stopped and counts as nothing decoded.
DECODER_STDOUT_MAX = 8 * 1024 * 1024


def bench_multimon(scale: float, workdir: Path) -> list[dict]:
    exe = shutil.which("multimon-ng")
    if not exe:
        return [_result("decoders", "multimon-ng AFSK1200 (APRS)", 0, "x realtime", skipped=True)]
    count = max(5, int(60 * scale))
    rate = 22050
    audio = afsk1200(aprs_frames(count), rate)
    raw = workdir / "afsk.raw"
    audio.tofile(raw)
    seconds = audio.size / rate
    t0 = time.perf_counter()
    res = procio.run_bounded(
        [exe, "-q", "-t", "raw", "-a", "AFSK1200", str(raw)],
        timeout=600,
        stdout_limit=DECODER_STDOUT_MAX,
    )
    secs = max(time.perf_counter() - t0, 1e-9)
    got = sum(1 for line in res.stdout.splitlines() if "sdrbox perf test packet" in line)
    return [
        _result(
            "decoders",
            "multimon-ng AFSK1200 (APRS)",
            seconds / secs,
            "x realtime",
            realtime_x=seconds / secs,
            decoded=got,
            expected=count,
            # A whole process per run: start-up time weighs in, so more slack.
            guard={
                "realtime_x": {"kind": "min", "tol": 0.6, "norm": True},
                "decoded": {"kind": "min"},
            },
        )
    ]


def bench_atest(scale: float, workdir: Path) -> list[dict]:
    exe = shutil.which("atest")
    if not exe:
        return [_result("decoders", "Dire Wolf AFSK1200 (atest)", 0, "x realtime", skipped=True)]
    count = max(5, int(60 * scale))
    rate = 48000
    audio = afsk1200(aprs_frames(count), rate)
    path = workdir / "afsk.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(audio.tobytes())
    seconds = audio.size / rate
    t0 = time.perf_counter()
    res = procio.run_bounded([exe, str(path)], timeout=600, stdout_limit=DECODER_STDOUT_MAX)
    secs = max(time.perf_counter() - t0, 1e-9)
    text = res.stdout + res.stderr
    got = 0
    for line in text.splitlines():
        # atest ends with "N packets decoded in X seconds."
        if "packets decoded" in line:
            with contextlib.suppress(ValueError):
                got = int(line.split()[0])
    return [
        _result(
            "decoders",
            "Dire Wolf AFSK1200 (atest)",
            seconds / secs,
            "x realtime",
            realtime_x=seconds / secs,
            decoded=got,
            expected=count,
            # A whole process per run: start-up time weighs in, so more slack.
            guard={
                "realtime_x": {"kind": "min", "tol": 0.6, "norm": True},
                "decoded": {"kind": "min"},
            },
        )
    ]


# -- running -----------------------------------------------------------------


def environment() -> dict:
    env = {"numpy": np.__version__, "python": platform.python_version()}
    try:
        from gnuradio import gr

        env["gnuradio"] = gr.version()
    except ImportError:  # pragma: no cover - CI always has GNU Radio here
        env["gnuradio"] = None
    with contextlib.suppress(Exception):
        from .hostcaps import cpu_report
        from .volk import find_profile

        cpu = cpu_report()
        env["cpu_level"] = cpu["level"]
        env["simd"] = cpu["simd"]
        env["volk_profiled"] = find_profile() is not None
    exe = shutil.which("volk-config-info")
    if exe:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            env["volk_machine"] = procio.run_bounded([exe, "--machine"], timeout=10).stdout.strip()
    try:
        cfg = np.show_config(mode="dicts")  # numpy >= 1.26
        blas = cfg.get("Build Dependencies", {}).get("blas", {})
        env["numpy_blas"] = blas.get("name")
        simd = cfg.get("SIMD Extensions", {})
        env["numpy_simd"] = simd.get("found", [])
    except (TypeError, AttributeError):  # pragma: no cover - old numpy
        pass
    return env


def speed_index(repeat: int = 5) -> float:
    """A fixed amount of FFT and plain Python work, in runs per second: the
    yardstick `sdrbox perf check` divides speeds by (1.0 is about one core
    of a 2020 laptop)."""
    x = (np.random.default_rng(1).standard_normal((16, 8192)) * (1 + 1j)).astype(np.complex64)

    def work():
        np.fft.ifft(np.fft.fft(x, axis=1) * x, axis=1)
        acc = 0
        for i in range(60000):
            acc += i * i % 7
        return acc

    return round(0.02 / best_of(work, repeat), 3)


def peak_rss_mb() -> float:
    """Highest resident memory of this process so far (MB)."""
    if sys.platform == "win32":
        return _peak_working_set_mb()
    import resource

    kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return kb / 1024 if sys.platform != "darwin" else kb / 2**20


def _peak_working_set_mb() -> float:
    """Windows: PeakWorkingSetSize of this process (no resource module there)."""
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    psapi = ctypes.WinDLL("psapi")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE  # 64-bit pseudo handle
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
    psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
    c = Counters()
    c.cb = ctypes.sizeof(c)
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb):
        return 0.0
    return c.PeakWorkingSetSize / 2**20


def run(areas=AREAS, quick=False, log=None) -> dict:
    scale = 0.2 if quick else 1.0
    log = log or (lambda msg: print(msg, file=sys.stderr, flush=True))
    results: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="sdrdsp-perf-") as tmp:
        work = Path(tmp)
        steps = {
            "stream": [bench_convert, bench_pipe, bench_gr_scheduler],
            "dsp": [bench_fft, bench_receivers, bench_accel],
            "scans": [lambda s: bench_scans(s, work)],
            "decoders": [
                bench_events,
                lambda s: bench_multimon(s, work),
                lambda s: bench_atest(s, work),
            ],
            "tx": list(txtiming.STEPS),
        }
        for area in areas:
            for step in steps[area]:
                t0 = time.perf_counter()
                try:
                    got = step(scale)
                except Exception as exc:  # one broken benchmark must not hide the others
                    name = getattr(step, "__name__", "benchmark")
                    got = [_result(area, name, 0, "", error=f"{type(exc).__name__}: {exc}")]
                for r in got:
                    log(f"  {r['area']:9} {r['name']:52} {r['value']:>10g} {r['unit']}")
                results += got
                log(f"  ({time.perf_counter() - t0:.1f} s)")
    # One process per area (as sdrbox perf runs it) makes this that area's peak.
    results.append(
        _result(
            areas[0] if len(areas) == 1 else "memory",
            "peak memory" + ("" if len(areas) == 1 else f" ({', '.join(areas)})"),
            peak_rss_mb(),
            "MB",
            note="highest resident memory of the benchmark process",
            guard={"value": {"kind": "max", "tol": 0.25, "abs": 40.0}},
        )
    )
    env = environment()
    env["speed_index"] = speed_index()
    return {"tool": "sdrdsp perf", "quick": quick, "env": env, "results": results}


def cmd_perf(args) -> None:
    areas = [a.strip() for a in args.areas.split(",")] if args.areas else list(AREAS)
    bad = [a for a in areas if a not in AREAS]
    if bad:
        raise SystemExit(f"error: unknown area {', '.join(bad)} (use {', '.join(AREAS)})")
    # GNU Radio blocks print to stdout from C++ (nbfm_rx: "len(audio_taps)"):
    # send fd 1 to stderr while benchmarking so stdout carries only the JSON.
    sys.stdout.flush()
    saved = os.dup(1)
    os.dup2(2, 1)
    try:
        report = run(areas, quick=args.quick)
    finally:
        sys.stdout.flush()
        os.dup2(saved, 1)
        os.close(saved)
    text = json.dumps(report, indent=2)
    if args.json:
        Path(args.json).write_text(text + "\n")
    print(text)


def add_parser(sub) -> None:
    p = sub.add_parser("perf", help="benchmarks without a radio: streaming, DSP, decoders")
    p.add_argument("--quick", action="store_true", help="a fifth of the work (CI smoke runs)")
    p.add_argument("--areas", help=f"comma-separated subset of {', '.join(AREAS)}")
    p.add_argument("--json", metavar="FILE", help="also write the report here")
    p.set_defaults(fn=cmd_perf)

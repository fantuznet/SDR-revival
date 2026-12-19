"""GPU acceleration (sdrdsp.accel): the FFT channelizer's maths, its CPU and
Vulkan engines, the fallback between them and the multi-channel receivers.

The Vulkan tests run on any Vulkan device, software renderers included
(lavapipe in CI). They skip when there is none, unless SDRDSP_REQUIRE_VULKAN=1
(the CI job that installs lavapipe), so the GPU path cannot silently go untested.
"""

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import accel, procio
from sdrdsp.accel import ChannelSpec, FastConvPlan
from sdrdsp.accel import engine as engine_mod
from sdrdsp.accel.engine import CpuBackend, Engine
from sdrdsp.accel.plan import choose_decimation, lowpass

ROOT = Path(__file__).resolve().parent.parent
REQUIRE = os.environ.get("SDRDSP_REQUIRE_VULKAN") == "1"


def noise(n, seed=1):
    rng = np.random.default_rng(seed)
    return ((rng.standard_normal(n) + 1j * rng.standard_normal(n)) / np.sqrt(2)).astype(
        np.complex64
    )


def reference(plan, ch, x):
    """Mixer at the channel's bin, the plan's FIR, keep every decim-th sample."""
    keep = min(ch.spec.keep, 0.42 * ch.out_rate)
    taps = lowpass(ch.taps, (keep + ch.out_rate / 2) / 2, plan.in_rate)
    t = np.arange(len(x))
    mixed = x * np.exp(-2j * np.pi * ch.k * t / plan.n)
    return np.convolve(mixed, taps)[: len(x)][:: ch.decim]


def run(engine, x, step):
    outs = []
    for i in range(0, len(x), step):
        outs.append(engine.process(x[i : i + step]))
    return [np.concatenate(c) for c in zip(*outs, strict=True)]


SPECS = [
    ChannelSpec(-3.21e6, 48000, 10.4e3),
    ChannelSpec(123456.7, 48000, 10.4e3),
    ChannelSpec(0.0, 48000, 7.2e3),
    ChannelSpec(1.5e6, 240000, 160e3),
]


def test_plan_shapes():
    p = FastConvPlan(10e6, SPECS)
    assert p.n & (p.n - 1) == 0 and p.overlap == p.n // 4 and p.hop == p.n - p.overlap
    for c in p.channels:
        assert c.taps - 1 <= p.overlap
        assert p.n % c.decim == 0 and p.overlap % c.decim == 0
        assert c.out_rate >= c.spec.min_rate
        assert abs(c.residual) <= p.in_rate / p.n / 2 + 1e-9
        assert len(c.h) == c.m == p.n // c.decim
    assert [c.decim for c in p.channels] == [128, 128, 128, 16]
    assert "FFT" in p.describe()


def test_decimation_rules():
    assert choose_decimation(2.4e6, ChannelSpec(0, 48000, 10.4e3)) == (32, 10.4e3)
    d, keep = choose_decimation(250e3, ChannelSpec(0, 240000, 160e3))
    assert d == 1 and keep == pytest.approx(105e3)
    with pytest.raises(ValueError, match="below the channel rate"):
        choose_decimation(200e3, ChannelSpec(0, 240000, 160e3))
    with pytest.raises(ValueError, match="outside"):
        FastConvPlan(2.4e6, [ChannelSpec(1.19e6, 48000, 10.4e3)])
    with pytest.raises(ValueError, match="at least one"):
        FastConvPlan(2.4e6, [])
    with pytest.raises(ValueError, match="power of two"):
        FastConvPlan(2.4e6, SPECS[1:2], fft_size=3 << 12)
    with pytest.raises(ValueError, match="too small"):
        FastConvPlan(10e6, SPECS[:1], fft_size=4096)


def test_cpu_engine_is_a_streaming_mixer_filter_decimator():
    p = FastConvPlan(10e6, SPECS)
    x = noise(p.batch_samples * 2 + p.hop * 3)
    outs = run(Engine(p, CpuBackend(p)), x, p.batch_samples)
    for c, y in zip(p.channels, outs, strict=True):
        ref = reference(p, c, x)[: len(y)]
        assert len(y) == len(x) // c.decim
        assert np.abs(y - ref).max() < 2e-4 * np.abs(ref).std() + 1e-4


def test_any_batch_size_gives_the_same_stream():
    p = FastConvPlan(2.4e6, [*SPECS[1:3], ChannelSpec(-500000.0, 48000, 10400.0)])
    x = noise(p.hop * 23, seed=3)
    a = run(Engine(p, CpuBackend(p)), x, p.hop)
    b = run(Engine(p, CpuBackend(p)), x, p.hop * 1)
    c = run(
        Engine(p, CpuBackend(p)),
        np.concatenate([x, np.zeros(p.hop * 9, np.complex64)])[: p.hop * 32],
        p.hop * 16,
    )
    for ya, yb, yc in zip(a, b, c, strict=True):
        np.testing.assert_allclose(ya, yb)
        np.testing.assert_allclose(ya, yc[: len(ya)], atol=1e-5)
    with pytest.raises(ValueError, match="hops"):
        Engine(p, CpuBackend(p)).process(x[: p.hop + 1])


def test_numpy_fft_fallback_matches_scipy(monkeypatch):
    """Without scipy the CPU engine uses numpy.fft (double precision) and
    gives the same stream; channels of every decimation are grouped."""
    p = FastConvPlan(10e6, SPECS)
    assert len({c.m for c in p.channels}) > 1  # several groups
    x = noise(p.batch_samples * 2, seed=11)
    fast = run(Engine(p, CpuBackend(p)), x, p.batch_samples)
    monkeypatch.setattr(engine_mod, "_fft_module", lambda: (np.fft, {}))
    slow = run(Engine(p, CpuBackend(p)), x, p.batch_samples)
    for a, b in zip(fast, slow, strict=True):
        assert a.dtype == b.dtype == np.complex64
        np.testing.assert_allclose(a, b, atol=2e-5)


def test_outputs_survive_the_next_call_and_the_block_counter_wraps():
    """Buffers are reused between calls: earlier outputs must not change. The
    mixer phase only depends on the block number mod n, so a counter far
    along (days of streaming) gives the same samples."""
    p = FastConvPlan(2.4e6, SPECS[1:3])
    x = noise(p.batch_samples * 2, seed=5)
    eng = Engine(p, CpuBackend(p))
    kept = eng.process(x[: p.batch_samples])
    first = [y.copy() for y in kept]
    eng.process(x[p.batch_samples :])
    for a, b in zip(first, kept, strict=True):
        np.testing.assert_array_equal(a, b)
    later = Engine(p, CpuBackend(p))
    later.block = 7 * p.n * 1_000_003
    for a, b in zip(first, later.process(x[: p.batch_samples]), strict=True):
        np.testing.assert_allclose(a, b, atol=1e-6)


def test_tone_lands_at_its_residual_offset():
    p = FastConvPlan(2.4e6, [ChannelSpec(-400e3, 48000, 10.4e3)])
    c = p.channels[0]
    t = np.arange(p.hop * 16)
    x = np.exp(2j * np.pi * (-400e3 + 1000) * t / 2.4e6).astype(np.complex64)
    (y,) = Engine(p, CpuBackend(p)).process(x)
    y = y[200:]
    f = np.fft.fftfreq(len(y), 1 / c.out_rate)[np.abs(np.fft.fft(y)).argmax()]
    assert f == pytest.approx(1000 + c.residual, abs=c.out_rate / len(y) * 1.5)


class Broken:
    name = "vulkan: broken"
    closed = False

    def run(self, stream, nb):
        raise RuntimeError("device lost")

    def close(self):
        Broken.closed = True


def test_gpu_failure_falls_back_without_a_gap(capsys):
    p = FastConvPlan(2.4e6, SPECS[1:3])
    x = noise(p.batch_samples * 2, seed=5)
    good = Engine(p, CpuBackend(p))
    first = good.process(x[: p.batch_samples])
    second = good.process(x[p.batch_samples :])
    eng = Engine(p, CpuBackend(p))
    eng.process(x[: p.batch_samples])
    eng.backend = Broken()
    again = eng.process(x[p.batch_samples :])
    assert eng.name == "cpu" and "device lost" in eng.failure and Broken.closed
    assert "continuing on the CPU" in capsys.readouterr().err
    for a, b in zip(second, again, strict=True):
        np.testing.assert_array_equal(a, b)
    assert len(first[0]) == len(second[0])
    strict = Engine(p, Broken(), fallback=False)
    with pytest.raises(RuntimeError):
        strict.process(x[: p.hop])


def test_modes(monkeypatch):
    monkeypatch.delenv("SDRDSP_ACCEL", raising=False)
    assert accel.resolve_mode() == "auto"
    monkeypatch.setenv("SDRDSP_ACCEL", "CPU")
    assert accel.resolve_mode() == "cpu" and accel.resolve_mode("off") == "off"
    with pytest.raises(ValueError, match="one of"):
        accel.resolve_mode("opencl")
    monkeypatch.setattr(accel, "_probe_cache", {"selected": None, "error": "none"})
    monkeypatch.setattr(accel, "_cuda_cache", {"available": False, "error": "none"})
    monkeypatch.delenv("SDRDSP_FASTCONV_MIN", raising=False)
    # No GPU: per-channel filters for a few channels, the CPU channelizer for many.
    assert accel.use_fastconv("auto", 8) is False
    assert accel.use_fastconv("auto", accel.AUTO_CPU_CHANNELS) is True
    monkeypatch.setenv("SDRDSP_FASTCONV_MIN", "4")
    assert accel.use_fastconv("auto", 4) is True and accel.use_fastconv("auto", 3) is False
    monkeypatch.setenv("SDRDSP_FASTCONV_MIN", "1")
    assert accel.use_fastconv("auto", 1) is False  # one channel never needs it
    monkeypatch.delenv("SDRDSP_FASTCONV_MIN")
    assert accel.use_fastconv("cpu", 1) is True and accel.use_fastconv("off", 8) is False
    eng = accel.make_engine(FastConvPlan(2.4e6, SPECS[1:2]), "vulkan")
    assert eng.name == "cpu" and eng.failure == "none"
    monkeypatch.setattr(accel, "_probe_cache", {"selected": {"name": "x"}})
    assert accel.use_fastconv("auto", 2) is True and accel.use_fastconv("auto", 1) is False


def test_probe_survives_hangs_and_crashes(monkeypatch):
    from sdrdsp.accel import vulkan

    monkeypatch.setattr(vulkan, "library_path", lambda: Path(__file__))

    def hang(*a, **k):
        raise subprocess.TimeoutExpired("probe", 1)

    monkeypatch.setattr(procio, "run_bounded", hang)
    assert "did not finish" in accel.probe(refresh=True)["error"]

    def crash(*a, **k):
        return subprocess.CompletedProcess(a, -11, "", "Segmentation fault\n")

    monkeypatch.setattr(procio, "run_bounded", crash)
    assert "crashed: Segmentation fault" in accel.probe(refresh=True)["error"]
    monkeypatch.setattr(vulkan, "library_path", lambda: None)
    assert "not installed" in accel.probe(refresh=True)["error"]
    monkeypatch.setattr(accel, "_probe_cache", None)


def test_missing_library_is_reported(monkeypatch):
    from sdrdsp.accel import vulkan

    monkeypatch.setattr(vulkan, "_lib", None)
    monkeypatch.setenv("SDRDSP_VK_LIB", "/nonexistent/libsdrdsp-vk.so")
    with pytest.raises(vulkan.VulkanError, match="cannot load"):
        vulkan.load()
    monkeypatch.delenv("SDRDSP_VK_LIB")
    monkeypatch.setattr(vulkan, "SEARCH", [Path("/nonexistent")])
    with pytest.raises(vulkan.VulkanError, match="apt install sdrdsp-vulkan"):
        vulkan.load()


# ------------------------------------------------------------------ Vulkan


@pytest.fixture
def vk(monkeypatch):
    from sdrdsp.accel import vulkan

    monkeypatch.setenv("SDRDSP_VULKAN_SOFTWARE", "1")
    try:
        ctx = vulkan.Context()
    except vulkan.VulkanError as e:
        if REQUIRE:
            pytest.fail(f"SDRDSP_REQUIRE_VULKAN=1 but Vulkan is unusable: {e}")
        pytest.skip(f"no Vulkan device: {e}")
    yield ctx
    ctx.close()


def test_vulkan_channelizer_matches_cpu(vk):
    from sdrdsp.accel.vulkan import VulkanBackend

    for rate, specs in ((10e6, SPECS), (2.4e6, SPECS[1:3])):
        p = FastConvPlan(rate, specs)
        x = noise(p.batch_samples * 2 + p.hop * 5, seed=11)
        cpu = run(Engine(p, CpuBackend(p)), x, p.batch_samples)
        gpu_eng = Engine(p, VulkanBackend(p, vk), fallback=False)
        gpu = run(gpu_eng, x, p.batch_samples)
        assert gpu_eng.name.startswith("vulkan: ")
        gpu_eng.close()
        for a, b in zip(cpu, gpu, strict=True):
            assert np.abs(a - b).max() < 1e-4


def test_vulkan_spectrum_matches_numpy(vk):
    from sdrdsp.accel.vulkan import Spectrum

    n, rows, frames = 512, 3, 4
    x = noise(n * rows * frames, seed=2).reshape(rows * frames, n)
    w = np.hanning(n).astype(np.float32)
    sp = Spectrum(n, rows, frames, w, vk)
    got = sp.run(x)
    sp.close()
    want = (np.abs(np.fft.fft(x * w, axis=1)) ** 2).reshape(rows, frames, n).sum(axis=1)
    np.testing.assert_allclose(got, want, rtol=2e-4, atol=1e-3)
    with pytest.raises(ValueError):
        Spectrum(n, rows, frames, w, vk).run(x[:1])


def test_vulkan_rejects_bad_plans(vk):
    from sdrdsp.accel import vulkan

    with pytest.raises(vulkan.VulkanError, match="bad spectrum plan"):
        vulkan.Spectrum(8, 1, 1, np.ones(8), vk)
    assert vulkan.list_devices()


def test_accel_command_json(vk):
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "accel", "--json", "--channels", "4"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        env={**os.environ, "SDRDSP_VULKAN_SOFTWARE": "1"},
        check=True,
    )
    info = json.loads(r.stdout)
    assert info["selected"] and info["check"]["gpu_ok"], info
    assert info["multi_channel"].startswith("Vulkan on ")


def test_accel_command_without_gpu():
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "accel", "--require-gpu"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=120,
        env={**os.environ, "SDRDSP_VULKAN_SOFTWARE": "0", "SDRDSP_VK_LIB": "/nonexistent.so"},
        check=False,
    )
    assert r.returncode == 1 and "GNU Radio per-channel filters" in r.stdout, r.stdout + r.stderr


# --------------------------------------------------------- GNU Radio multi


@pytest.mark.parametrize("mode", ["off", "cpu", "vulkan"])
def test_multi_with_shared_channelizer(tmp, mode):
    pytest.importorskip("gnuradio.gr")
    from conftest import peak_hz, read_wav

    from sdrdsp.testsignal import write_test_recording

    write_test_recording(
        tmp / "a", "nbfm", seconds=0.6, rate=2.4e6, center=145e6, offset=-400e3, tone=700
    )
    cfg = tmp / "rx.toml"
    cfg.write_text(
        textwrap.dedent(f"""
        [[receiver]]
        name = "two-metre"
        device = "file:a.sigmf-meta"
          [[receiver.channel]]
          name = "s20"
          freq = "144.6M"
          mode = "nbfm"
          out = "wav:{tmp.as_posix()}/s20.wav"
          [[receiver.channel]]
          name = "empty"
          freq = "145.2M"
          mode = "nbfm"
          squelch = -40
          out = "wav:{tmp.as_posix()}/empty.wav"
    """)
    )
    env = {**os.environ, "SDRDSP_VULKAN_SOFTWARE": "1"}
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "multi", str(cfg), "--accel", mode],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
        check=True,
    )
    if mode == "off":
        assert "shared channelizer" not in r.stderr
    else:
        assert "shared channelizer on " in r.stderr
        if mode == "vulkan" and REQUIRE:
            assert "shared channelizer on vulkan" in r.stderr, r.stderr
    audio = read_wav(tmp / "s20.wav")
    assert len(audio) > 0.4 * 48000
    assert peak_hz(audio[8000:]) == pytest.approx(700, abs=10)
    assert np.abs(read_wav(tmp / "empty.wav")).max() < 0.01


def test_waterfall_on_the_gpu_matches_numpy(vk, tmp_path, monkeypatch):
    from sdrdsp import sigmf_io, waterfall

    monkeypatch.setattr(accel, "_probe_cache", None)
    t = np.arange(200_000)
    x = (0.5 * np.exp(2j * np.pi * 0.2 * t) + 0.05 * noise(len(t), seed=9)).astype(np.complex64)
    base = sigmf_io.write_samples(tmp_path / "wf", x, 1e6, 100e6)
    meta = str(base) + ".sigmf-meta" if not str(base).endswith(".sigmf-meta") else str(base)
    cpu = waterfall.compute(meta, rows=70, bins=256, accel="off")
    gpu = waterfall.compute(meta, rows=70, bins=256, accel="vulkan")
    a = np.frombuffer(__import__("base64").b64decode(cpu["data"]), np.uint8).astype(int)
    b = np.frombuffer(__import__("base64").b64decode(gpu["data"]), np.uint8).astype(int)
    assert np.abs(a - b).max() <= 1 and cpu["max_db"] == pytest.approx(gpu["max_db"], abs=0.1)

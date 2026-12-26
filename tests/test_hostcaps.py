"""CPU/GPU feature detection (sdrdsp.hostcaps), VOLK profiles per CPU
(sdrdsp.volk) and the optional CUDA channelizer (checked with numpy standing
in for CuPy, so it runs without an NVIDIA card)."""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import accel, hostcaps, volk
from sdrdsp.accel import ChannelSpec, FastConvPlan
from sdrdsp.accel.engine import CpuBackend, CudaBackend, Engine

ROOT = Path(__file__).resolve().parent.parent


def cpuinfo(model, flags, n=2):
    return "\n\n".join(
        f"processor\t: {i}\nmodel name\t: {model}\nflags\t\t: {flags}" for i in range(n)
    )


BASE = "fpu vme de pse tsc msr pae mce cx8 apic sep mtrr pge mca cmov pat pse36 clflush mmx fxsr sse sse2"
WESTMERE = BASE + " pni ssse3 cx16 sse4_1 sse4_2 popcnt lahf_lm aes"  # first-gen Core i5
SANDY = WESTMERE + " avx xsave"  # Core i5-2xxx: AVX, no AVX2/FMA
HASWELL = SANDY + " avx2 fma bmi1 bmi2 f16c abm movbe"
SKYLAKE_X = HASWELL + " avx512f avx512bw avx512cd avx512dq avx512vl avx512_vnni"

PI3_64 = """processor\t: 0
BogoMIPS\t: 38.40
Features\t: fp asimd evtstrm crc32 cpuid
CPU implementer\t: 0x41
CPU architecture: 8
CPU part\t: 0xd03
"""
PI3_32 = """processor\t: 0
model name\t: ARMv7 Processor rev 4 (v7l)
Features\t: half thumb fastmult vfp edsp neon vfpv3 tls vfpv4 idiva idivt vfpd32 lpae evtstrm crc32
CPU part\t: 0xd03
"""
PI4_64 = PI3_64.replace("0xd03", "0xd08")


@pytest.mark.parametrize(
    ("flags", "level", "has", "lacks"),
    [
        (BASE, "x86-64-v1", ["sse2"], ["sse3", "avx"]),
        (WESTMERE, "x86-64-v2", ["sse4.2"], ["avx", "avx2"]),
        (SANDY, "x86-64-v2", ["avx"], ["avx2", "fma"]),
        (HASWELL, "x86-64-v3", ["avx2", "fma"], ["avx512f"]),
        (SKYLAKE_X, "x86-64-v4", ["avx512f", "avx512vnni"], []),
    ],
)
def test_x86_levels(flags, level, has, lacks):
    rep = hostcaps.cpu_report(cpuinfo("Intel(R) Core(TM) i5", flags), machine="x86_64")
    assert rep["family"] == "x86"
    assert rep["level"] == level
    for f in has:
        assert f in rep["simd"]
    for f in lacks:
        assert f not in rep["simd"]


def test_without_cpuinfo_numpy_tells_the_flags(monkeypatch):
    """On Windows: the report said "SIMD: none found" there."""
    monkeypatch.setattr(hostcaps, "_read", lambda path: "")
    have = ["SSE2", "SSE3", "SSSE3", "SSE41", "SSE42", "POPCNT", "LAHF", "CX16", "AVX", "F16C"]
    have += ["FMA3", "AVX2", "MOVBE", "BMI", "BMI2", "LZCNT"]
    monkeypatch.setattr(hostcaps, "_numpy_flags", lambda: have)
    rep = hostcaps.cpu_report(machine="AMD64")
    assert rep["level"] == "x86-64-v3" and rep["simd"][-2:] == ["fma", "avx2"]


def test_simd_listed_oldest_first():
    rep = hostcaps.cpu_report(cpuinfo("x", SKYLAKE_X), machine="x86_64")
    assert rep["simd"].index("sse2") < rep["simd"].index("avx") < rep["simd"].index("avx512f")


@pytest.mark.parametrize(
    ("text", "machine", "model", "simd"),
    [
        (PI3_64, "aarch64", "Cortex-A53 (Pi 3, Pi Zero 2)", "neon/asimd"),
        (PI4_64, "aarch64", "Cortex-A72 (Pi 4)", "neon/asimd"),
        (PI3_32, "armv7l", "ARMv7 Processor rev 4 (v7l)", "neon"),
    ],
)
def test_arm(tmp_path, text, machine, model, simd):
    board = tmp_path / "model"
    board.write_text("Raspberry Pi 3 Model B Rev 1.2\x00")
    rep = hostcaps.cpu_report(text, machine=machine, model_file=board)
    assert rep["family"] == "arm"
    assert rep["model"] == model
    assert simd in rep["simd"]
    assert rep["board"] == "Raspberry Pi 3 Model B Rev 1.2"


def test_aarch64_always_has_asimd(tmp_path):
    rep = hostcaps.cpu_report(
        "Features\t: fp evtstrm\n", machine="aarch64", model_file=tmp_path / "x"
    )
    assert rep["simd"][0] == "neon/asimd"


def test_advice_for_old_and_small_cpus():
    old = {"cpu": {"family": "x86", "level": "x86-64-v2", "simd": []}, "volk": {"installed": True}}
    tips = " ".join(hostcaps.advice(old))
    assert "no AVX2" in tips and "not profiled" in tips
    pi3 = {
        "cpu": {"family": "arm", "model": "Cortex-A53 (Pi 3)"},
        "volk": {"installed": True, "profiled": True},
    }
    tips = " ".join(hostcaps.advice(pi3))
    assert "Pi 3" in tips and "profiled" not in tips


def test_numpy_simd_report():
    rep = hostcaps.numpy_simd()
    assert rep["version"] == np.__version__
    assert set(rep.get("dispatch_used", [])).isdisjoint(rep.get("dispatch_missing", []))


def test_cuda_absent_or_off(monkeypatch):
    monkeypatch.setenv("SDRDSP_CUDA", "0")
    assert hostcaps.cuda() == {"available": False, "error": "turned off (SDRDSP_CUDA=0)"}
    monkeypatch.delenv("SDRDSP_CUDA")
    monkeypatch.setattr(hostcaps.importlib.util, "find_spec", lambda name: None)
    got = hostcaps.cuda()
    assert not got["available"] and "CuPy not installed" in got["error"]


def test_child_probe_survives_crash_and_garbage():
    assert "crashed" in hostcaps._child("raise SystemExit(3)")["error"]
    assert hostcaps._child("print('no json')")["error"] == "probe printed no answer"
    assert hostcaps._child("import json; print(json.dumps({'available': True}))") == {
        "available": True
    }


def test_cpu_command_json_without_gpu():
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "cpu", "--json", "--no-gpu"],
        capture_output=True,
        text=True,
        cwd=ROOT,
        timeout=60,
        check=True,
    )
    rep = json.loads(r.stdout)
    assert rep["cpu"]["level"] and "volk" in rep and "gpu" not in rep


# -- VOLK --------------------------------------------------------------------


def test_fingerprint_follows_cpu_and_volk_version():
    a = volk.fingerprint(cpuinfo("A", HASWELL), lib="3.1.2")
    assert a == volk.fingerprint(cpuinfo("A", HASWELL, n=8), lib="3.1.2")  # core count: same CPU
    assert a != volk.fingerprint(cpuinfo("A", SANDY), lib="3.1.2")
    assert a != volk.fingerprint(cpuinfo("B", HASWELL), lib="3.1.2")
    assert a != volk.fingerprint(cpuinfo("A", HASWELL), lib="3.2.0")


def test_library_version(tmp_path):
    for name in ("libvolk.so.3.1", "libvolk.so.3.1.2"):
        (tmp_path / name).touch()
    assert volk.library_version([str(tmp_path / "libvolk.so.*")]) == "3.1.2"
    assert volk.library_version([str(tmp_path / "none.*")]) is None


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOLK_DIR", str(tmp_path))
    monkeypatch.setattr(volk, "fingerprint", lambda *a, **k: "cpu123")
    return tmp_path


def fake_volk_profile(monkeypatch, rc=0):
    monkeypatch.setattr(volk.shutil, "which", lambda name: f"/usr/bin/{name}")
    calls = []

    def runner(argv, **kw):
        calls.append(argv)
        if rc == 0:
            out = Path(argv[argv.index("-p") + 1])
            out.mkdir(parents=True, exist_ok=True)
            (out / "volk_config").write_text("volk_32fc_x2_multiply_32fc u_avx u_avx\n")
        return subprocess.CompletedProcess(argv, rc, "", "boom" if rc else "")

    return runner, calls


def test_profile_writes_per_cpu_folder_and_link(state, monkeypatch):
    runner, calls = fake_volk_profile(monkeypatch)
    got = volk.profile(iterations=7, link=True, runner=runner, log=lambda m: None)
    assert got == state / "cpu123"
    assert calls[0][1:3] == ["-i", "7"]
    assert (state / "cpu123/volk/volk_config").is_file()
    assert os.readlink(state / "current") == "cpu123"
    info = json.loads((state / "cpu123/info.json").read_text())
    assert info["iterations"] == 7 and info["fingerprint"] == "cpu123"
    assert not [p for p in state.iterdir() if p.name.startswith(".")]  # no temp left
    # --if-needed: nothing to do the second time
    assert volk.profile(if_needed=True, runner=runner, log=lambda m: None) == got
    assert len(calls) == 1


def test_profile_failure_leaves_nothing(state, monkeypatch):
    runner, _ = fake_volk_profile(monkeypatch, rc=1)
    with pytest.raises(RuntimeError, match="boom"):
        volk.profile(runner=runner, log=lambda m: None)
    assert list(state.iterdir()) == []


def test_profile_without_volk_profile(state, monkeypatch):
    monkeypatch.setattr(volk.shutil, "which", lambda name: None)
    assert volk.profile(log=lambda m: None) is None


def test_apply_env(state):
    env = {}
    assert volk.apply_env(env) is None and "VOLK_CONFIGPATH" not in env
    (state / "cpu123/volk").mkdir(parents=True)
    (state / "cpu123/volk/volk_config").write_text("x\n")
    assert volk.apply_env(env) == str(state / "cpu123")
    # the shell-wide `current` link is replaced by the exact profile ...
    env = {"VOLK_CONFIGPATH": "/var/lib/sdrdsp/volk/current"}
    assert volk.apply_env(env) == str(state / "cpu123")
    # ... but a path the user chose is kept
    env = {"VOLK_CONFIGPATH": "/home/me/myvolk"}
    assert volk.apply_env(env) == "/home/me/myvolk"


def test_status_reports_profile(state, monkeypatch):
    runner, _ = fake_volk_profile(monkeypatch)
    volk.profile(link=True, runner=runner, log=lambda m: None)
    monkeypatch.setattr(volk, "_run", lambda argv, timeout=10: "avx2_64_mmx_orc")
    st = volk.status()
    assert st["profiled"] and st["current_link_ok"] and st["machine"] == "avx2_64_mmx_orc"
    assert st["info"]["iterations"] == volk.DEFAULT_ITERATIONS


# -- CUDA channelizer (numpy in CuPy's place) ---------------------------------


def make_plan(channels=6):
    offs = np.linspace(-0.4, 0.4, channels) * 10e6
    return FastConvPlan(10e6, [ChannelSpec(o + 777.0, 48000, 10.4e3) for o in offs])


def test_cuda_backend_matches_cpu():
    plan = make_plan()
    rng = np.random.default_rng(3)
    n = plan.batch_samples * 3
    x = (rng.standard_normal(n) + 1j * rng.standard_normal(n)).astype(np.complex64)
    outs = []
    for backend in (CpuBackend(plan), CudaBackend(plan, xp=np, fft=np.fft)):
        eng = Engine(plan, backend, fallback=False)
        got = [
            eng.process(x[i * plan.batch_samples : (i + 1) * plan.batch_samples]) for i in range(3)
        ]
        outs.append([np.concatenate(c) for c in zip(*got, strict=True)])
    for a, b in zip(*outs, strict=True):
        assert a.dtype == np.complex64
        assert np.abs(a - b).max() < 1e-4


def test_auto_prefers_cuda_then_falls_back(monkeypatch):
    plan = make_plan(4)
    monkeypatch.setattr(
        accel, "probe_cuda", lambda refresh=False: {"available": True, "name": "GTX 750"}
    )
    monkeypatch.setattr(accel, "probe", lambda refresh=False: {"selected": None, "error": "none"})
    import sdrdsp.accel.engine as eng_mod

    real = eng_mod.CudaBackend
    monkeypatch.setattr(eng_mod, "CudaBackend", lambda p: real(p, xp=np, fft=np.fft))
    eng = accel.make_engine(plan, "auto")
    assert eng.name == "cuda"
    assert accel.use_fastconv("auto", 2)  # a GPU makes sharing worth it from 2 channels

    def broken(p):
        raise RuntimeError("cudaErrorNoDevice")

    monkeypatch.setattr(eng_mod, "CudaBackend", broken)
    eng = accel.make_engine(plan, "cuda")
    assert eng.name == "cpu" and "cudaErrorNoDevice" in eng.failure


def test_cuda_failure_mid_stream_continues_on_cpu():
    plan = make_plan(3)

    class Flaky(CudaBackend):
        calls = 0

        def run(self, stream, nb):
            Flaky.calls += 1
            if Flaky.calls == 2:
                raise RuntimeError("device lost")
            return super().run(stream, nb)

    x = np.zeros(plan.batch_samples, np.complex64)
    eng = Engine(plan, Flaky(plan, xp=np, fft=np.fft))
    eng.process(x)
    eng.process(x)
    assert eng.name == "cpu" and "device lost" in eng.failure


def test_modes_include_cuda():
    assert "cuda" in accel.MODES
    assert accel.resolve_mode("CUDA") == "cuda"

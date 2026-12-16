"""NVIDIA detection and driver advice (sdrdsp.gpuinfo), and the GPU memory
caps of the Vulkan channelizer. The Maxwell cases (GTX 745 and GTX 750) are
fake sysfs trees: CI has no GPU."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sdrdsp import gpuinfo
from sdrdsp.gpuinfo import NVIDIA

# Linux driver advice: fake sysfs trees ("0000:01:00.0" is not a Windows file
# name) and the apt/ubuntu-drivers shell planner.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Linux sysfs and apt")

ROOT = Path(__file__).resolve().parent.parent
REQUIRE = os.environ.get("SDRDSP_REQUIRE_VULKAN") == "1"


def fake_pci(tmp_path, devices):
    """devices: (slot, class, vendor, device, driver or None)."""
    root = tmp_path / "pci"
    drivers = tmp_path / "drivers"
    for slot, cls, vendor, device, driver in devices:
        d = root / slot
        d.mkdir(parents=True)
        (d / "class").write_text(f"0x{cls:06x}\n")
        (d / "vendor").write_text(f"0x{vendor:04x}\n")
        (d / "device").write_text(f"0x{device:04x}\n")
        if driver:
            (drivers / driver).mkdir(parents=True, exist_ok=True)
            (d / "driver").symlink_to(drivers / driver)
    return root


def proc_version(tmp_path, text):
    p = tmp_path / "nvidia-version"
    p.write_text(text)
    return p


def osrel(tmp_path, os_id):
    p = tmp_path / "os-release"
    p.write_text(f'ID={os_id}\nPRETTY_NAME="{os_id}"\n')
    return p


NV580 = (
    "NVRM version: NVIDIA UNIX x86_64 Kernel Module  580.95.05  Tue Sep 23 09:55:41 UTC 2025\n"
    "GCC version:  gcc version 14.2.0 (Debian 14.2.0-19)\n"
)
NV580_OPEN = "NVRM version: NVIDIA UNIX Open Kernel Module for x86_64  580.95.05  Release Build\n"
NV590 = "NVRM version: NVIDIA UNIX x86_64 Kernel Module  590.44.01  Release Build\n"


def report(tmp_path, gpus, module=None, os_id="debian", mesa="25.0.7-2", vendors=None):
    return gpuinfo.report(
        sysfs=fake_pci(tmp_path, gpus),
        proc_version=proc_version(tmp_path, module) if module else tmp_path / "none",
        osrel=osrel(tmp_path, os_id),
        mesa_runner=lambda argv: mesa,
        vulkan_vendors=vendors,
    )


def levels(rep, slot=None):
    g = next(g for g in rep["gpus"] if slot is None or g["slot"] == slot)
    return [(a["level"], a["text"]) for a in g["advice"]]


@pytest.mark.parametrize(
    ("device", "gen"),
    [
        (0x1382, "maxwell1"),  # GTX 745
        (0x1381, "maxwell1"),  # GTX 750
        (0x1380, "maxwell1"),  # GTX 750 Ti
        (0x13C2, "maxwell2"),  # GTX 970
        (0x1B80, "pascal"),  # GTX 1080
        (0x1D81, "volta"),
        (0x1E87, "turing"),
        (0x2204, "ampere+"),
        (0x1187, "kepler"),
        (0x0DE1, "fermi"),
    ],
)
def test_generations(device, gen):
    assert gpuinfo.nvidia_generation(device) == gen


def test_gtx745_and_750_are_known_and_compared():
    m745, m750 = gpuinfo.MODELS[0x1382], gpuinfo.MODELS[0x1381]
    assert m745["chip"] == m750["chip"] == "GM107"
    assert m750["relative"] == 1.0
    assert 0.3 < m745["relative"] < 0.45  # DDR3 vs GDDR5: bandwidth bound


def test_driver_version_decoding():
    v = (580 << 22) | (95 << 14) | (5 << 6)
    assert gpuinfo.decode_driver_version(NVIDIA, v) == "580.95.05"
    assert gpuinfo.decode_driver_version(0x10005, (25 << 22) | (2 << 12) | 8) == "25.2.8"


def test_gtx750_on_nvidia_580_is_fine(tmp_path):
    rep = report(
        tmp_path,
        [("0000:01:00.0", 0x030000, NVIDIA, 0x1381, "nvidia")],
        NV580,
        vendors={NVIDIA},
    )
    g = rep["gpus"][0]
    assert g["label"] == "NVIDIA GeForce GTX 750 (GM107)"
    assert g["last_branch"] == 580
    adv = levels(rep)
    assert ("ok", "NVIDIA driver 580.95.05 loaded") in adv
    assert not [a for a in adv if a[0] in ("warn", "fail")]
    assert rep["nvidia_module"]["major"] == 580 and not rep["nvidia_module"]["open"]


def test_open_kernel_modules_fail_on_maxwell(tmp_path):
    rep = report(
        tmp_path, [("0000:01:00.0", 0x030000, NVIDIA, 0x1382, "nvidia")], NV580_OPEN, "ubuntu"
    )
    fails = [t for lv, t in levels(rep) if lv == "fail"]
    assert fails and "open" in fails[0] and "nvidia:580" in fails[0]


def test_590_cannot_drive_maxwell(tmp_path):
    rep = report(tmp_path, [("0000:01:00.0", 0x030000, NVIDIA, 0x1381, "nvidia")], NV590)
    assert any(lv == "fail" and "up to branch 580" in t for lv, t in levels(rep))


def test_driver_without_vulkan_icd(tmp_path):
    rep = report(
        tmp_path,
        [("0000:01:00.0", 0x030000, NVIDIA, 0x1381, "nvidia")],
        NV580,
        os_id="ubuntu",
        vendors=set(),
    )
    assert any("libnvidia-gl-580" in t for _, t in levels(rep))
    rep = report(
        tmp_path / "d", [("0000:01:00.0", 0x030000, NVIDIA, 0x1381, "nvidia")], NV580, vendors=set()
    )
    assert any("nvidia-vulkan-icd" in t for _, t in levels(rep))


def test_debian13_mesa_hides_maxwell_from_nvk(tmp_path):
    rep = report(tmp_path, [("0000:01:00.0", 0x030000, NVIDIA, 0x1382, "nouveau")], mesa="25.0.7-2")
    warn = [t for lv, t in levels(rep) if lv == "warn"]
    assert warn and "hides" in warn[0] and "non-free" in warn[0]
    # Ubuntu 26.04's Mesa enumerates it, at boot clocks.
    rep = report(
        tmp_path / "u",
        [("0000:01:00.0", 0x030000, NVIDIA, 0x1382, "nouveau")],
        os_id="ubuntu",
        mesa="26.0.3-1ubuntu1",
    )
    warn = [t for lv, t in levels(rep) if lv == "warn"]
    assert warn and "boot clocks" in warn[0] and "nvidia:580" in warn[0]


def test_no_driver_and_old_generations(tmp_path):
    rep = report(
        tmp_path,
        [
            ("0000:01:00.0", 0x030000, NVIDIA, 0x1381, None),
            ("0000:02:00.0", 0x030000, NVIDIA, 0x1187, "nouveau"),
            ("0000:03:00.0", 0x030000, NVIDIA, 0x0DE1, None),
            ("0000:00:02.0", 0x030000, 0x8086, 0x3E92, "i915"),
            ("0000:00:1f.0", 0x060100, 0x8086, 0xA306, None),  # not a display controller
        ],
    )
    assert len(rep["gpus"]) == 4
    assert any("no kernel driver" in t for _, t in levels(rep, "0000:01:00.0"))
    assert any("470" in t for _, t in levels(rep, "0000:02:00.0"))
    assert any("Fermi" in t for _, t in levels(rep, "0000:03:00.0"))
    assert levels(rep, "0000:00:02.0") == []
    assert rep["gpus"][0]["label"].startswith("Intel GPU")


def test_shell_lines_for_the_installer(tmp_path):
    rep = report(tmp_path, [("0000:01:00.0", 0x030000, NVIDIA, 0x1382, "nvidia")], NV580_OPEN)
    lines = dict(line.split("=", 1) for line in gpuinfo.shell(rep).splitlines())
    assert lines["NV_PRESENT"] == "'1'"
    assert lines["NV_GENERATION"] == "'maxwell1'"
    assert lines["NV_LAST_BRANCH"] == "'580'"
    assert lines["NV_MODULE_OPEN"] == "'1'"
    assert lines["NV_NAME"] == "'NVIDIA GeForce GTX 745 (GM107)'"
    assert gpuinfo.shell({"gpus": []}) == "NV_PRESENT=0\n"


def test_nvidia_smi_parsing():
    out = "  52, 1023, 97, [N/A], [Not Supported]\n"
    rows = gpuinfo.nvidia_smi(
        ["temperature.gpu", "memory.total", "memory.used", "power.draw", "power.limit"],
        runner=lambda argv: out,
    )
    assert rows == [
        {
            "temperature.gpu": "52",
            "memory.total": "1023",
            "memory.used": "97",
            "power.draw": "",
            "power.limit": "",
        }
    ]
    assert gpuinfo.nvidia_free_mib(runner=lambda argv: "926\n") == 926.0
    assert gpuinfo.nvidia_free_mib(runner=lambda argv: "") is None

    def missing(argv):
        raise FileNotFoundError(argv[0])

    assert gpuinfo.nvidia_smi(["name"], runner=missing) == []


def test_gpuinfo_runs_as_a_module():
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp.gpuinfo", "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert "gpus" in json.loads(r.stdout)


# ------------------------------------------------------------ memory caps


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


def plan32():
    from sdrdsp.accel import ChannelSpec, FastConvPlan

    return FastConvPlan(10e6, [ChannelSpec(-4.6e6 + i * 0.29e6, 48000, 10.4e3) for i in range(32)])


def test_context_reports_ids_and_vram(vk):
    from sdrdsp.accel import vulkan

    info = vk.info
    assert info["vram"] > 0 and info["plan_memory_cap"] == info["vram"] // vulkan.VRAM_SHARE
    assert isinstance(info["vendor_id"], int) and info["driver_version"].count(".") == 2
    devs = vulkan.list_devices()
    assert all("vram" in d and "device_id" in d for d in devs)


def test_plan_memory_is_small_and_capped(vk, monkeypatch):
    from sdrdsp.accel import vulkan

    p = plan32()
    need = vulkan.plan_memory(p)
    assert 1 << 20 < need < 64 << 20  # a few MiB: fits a 1 GB GTX 750 many times
    be = vulkan.VulkanBackend(p, vk)
    assert be.memory == need
    be.close()
    monkeypatch.setenv("SDRDSP_VK_MAX_MEMORY_MB", "1")
    vk.info["plan_memory_cap"] = vulkan.memory_cap(vk.info["vram"])
    with pytest.raises(vulkan.VulkanError, match="over the 1 MiB cap"):
        vulkan.VulkanBackend(p, vk)


def test_low_free_vram_on_nvidia_falls_back(vk, monkeypatch):
    from sdrdsp import gpuinfo as gi
    from sdrdsp.accel import vulkan

    monkeypatch.setitem(vk.info, "vendor_id", NVIDIA)
    monkeypatch.setattr(gi, "nvidia_free_mib", lambda runner=None: 40.0)
    with pytest.raises(vulkan.VulkanError, match="only 40 MiB free"):
        vulkan.VulkanBackend(plan32(), vk)
    monkeypatch.setenv("SDRDSP_VK_MIN_FREE_MB", "0")
    monkeypatch.setattr(gi, "nvidia_free_mib", lambda runner=None: 400.0)
    vulkan.VulkanBackend(plan32(), vk).close()


def test_make_engine_falls_back_when_over_the_cap(monkeypatch):
    from sdrdsp import accel
    from sdrdsp.accel import vulkan

    monkeypatch.setenv("SDRDSP_VULKAN_SOFTWARE", "1")
    monkeypatch.setenv("SDRDSP_VK_MAX_MEMORY_MB", "0.5")
    monkeypatch.setattr(accel, "_probe_cache", None)
    try:
        vulkan.Context().close()
    except vulkan.VulkanError as e:
        if REQUIRE:
            pytest.fail(str(e))
        pytest.skip(str(e))
    eng = accel.make_engine(plan32(), "auto")
    assert eng.backend.name == "cpu" and "cap per receiver" in (eng.failure or "")
    monkeypatch.setattr(accel, "_probe_cache", None)


def test_accel_sweep_and_hardware(vk):
    r = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "accel", "--json", "--sweep", "--channels", "4"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=600,
        env={**os.environ, "SDRDSP_VULKAN_SOFTWARE": "1"},
        check=True,
    )
    info = json.loads(r.stdout)
    assert "gpus" in info["hardware"]
    assert [c["channels"] for c in info["sweep"]] == [8, 16, 32, 64]
    assert all(c["gpu_memory"] > 0 and "cpu_realtime" in c for c in info["sweep"])


# ------------------------------------------------------ 08-nvidia.sh plan

SCRIPT = ROOT / "scripts/08-nvidia.sh"


def nvidia_plan(tmp_path, os_id, codename, nv, *args):
    osr = tmp_path / f"os-{os_id}"
    osr.write_text(f"ID={os_id}\nVERSION_CODENAME={codename}\n")
    info = tmp_path / "nv"
    info.write_text("".join(f"{k}='{v}'\n" for k, v in nv.items()))
    return subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        env={**os.environ, "SDR_OS_RELEASE": str(osr), "SDR_NVIDIA_INFO": str(info)},
        check=False,
    )


GTX745 = {
    "NV_PRESENT": "1",
    "NV_NAME": "NVIDIA GeForce GTX 745 (GM107)",
    "NV_GENERATION": "maxwell1",
    "NV_LAST_BRANCH": "580",
    "NV_DRIVER": "nouveau",
}


def test_nvidia_script_plans(tmp_path):
    r = nvidia_plan(tmp_path, "ubuntu", "resolute", GTX745, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "ubuntu-drivers install nvidia:580" in r.stdout and "-open" not in r.stdout
    assert "Pin: version 59*" in r.stdout
    r = nvidia_plan(tmp_path, "debian", "trixie", GTX745, "--dry-run", "--headless")
    assert "non-free" in r.stdout and "nvidia-kernel-dkms" in r.stdout
    assert "nvidia-vulkan-icd" in r.stdout and " nvidia-driver" not in r.stdout
    turing = {**GTX745, "NV_GENERATION": "turing", "NV_LAST_BRANCH": ""}
    r = nvidia_plan(tmp_path, "ubuntu", "resolute", turing, "--dry-run")
    assert "ubuntu-drivers install " in r.stdout and "Pin:" not in r.stdout
    kepler = {**GTX745, "NV_GENERATION": "kepler", "NV_LAST_BRANCH": "470"}
    r = nvidia_plan(tmp_path, "debian", "trixie", kepler, "--dry-run")
    assert r.returncode == 0 and "Nothing installed" in r.stdout
    r = nvidia_plan(tmp_path, "debian", "trixie", {"NV_PRESENT": "0"}, "--dry-run")
    assert r.returncode == 0 and "nothing to do" in r.stdout
    r = nvidia_plan(tmp_path, "debian", "trixie", {**GTX745, "NV_MODULE_OPEN": "1"}, "--check")
    assert r.returncode == 1 and "not loaded" in r.stdout


def test_nvidia_pin_is_valid_for_apt(tmp_path):
    r = nvidia_plan(tmp_path, "ubuntu", "resolute", GTX745, "--dry-run")
    text = r.stdout.split("sdr-box-nvidia-legacy:\n", 1)[1].split("  enable sdrbox-gpu")[0]
    # apt ignores malformed records silently, so check their shape here: every
    # record names packages, a version glob and a negative priority. (Checked by
    # hand against Ubuntu's real 590 packages: they show priority -1.)
    records = [r.strip() for r in "\n".join(ln[4:] for ln in text.splitlines()).split("\n\n")]
    pins = [r for r in records if "Pin:" in r]
    assert len(pins) == 2
    for rec in pins:
        keys = [ln.split(":", 1)[0] for ln in rec.splitlines()]
        assert keys[-3:] == ["Package", "Pin", "Pin-Priority"], rec
        assert "Pin-Priority: -1" in rec and "Package: *nvidia*" in rec
    assert "Pin: version 59*" in pins[0] and "Pin: version [6-9]*" in pins[1]
    if not shutil.which("apt-cache"):
        return
    parts = tmp_path / "prefs"
    parts.mkdir()
    (parts / "sdr-box-nvidia-legacy").write_text(
        "\n".join(line[4:] for line in text.splitlines()) + "\n"
    )
    r = subprocess.run(
        ["apt-cache", "-o", f"Dir::Etc::PreferencesParts={parts}", "policy", "nvidia-smi"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert r.returncode == 0 and "E:" not in r.stderr, r.stderr

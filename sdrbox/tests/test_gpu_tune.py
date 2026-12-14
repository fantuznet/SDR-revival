"""NVIDIA telemetry and limits (sdrbox gpu) and system tuning (sdrbox tune),
against canned nvidia-smi output: CI has no GPU. The GTX 750 rows are what a
Maxwell GeForce card reports with driver 580: no power reading, no power
limit."""

import io
import json

import pytest
from sdrbox.cli import main

from sdrbox import gpu, perf, tune
from sdrbox import metrics as mx

GTX750 = (
    "0, NVIDIA GeForce GTX 750, 00000000:01:00.0, 580.95.05, P8, 41, 3, 1, 2048, 96, "
    "[N/A], [N/A], [N/A], [N/A], 135, 405, 1306, 33, Enabled"
)
GTX745_HOT = (
    "0, NVIDIA GeForce GTX 745, 00000000:01:00.0, 580.95.05, P0, 93, 97, 64, 4096, 4000, "
    "[N/A], [N/A], [N/A], [N/A], 1032, 900, 1032, [N/A], Disabled"
)
GTX1060 = (
    "1, NVIDIA GeForce GTX 1060 6GB, 00000000:02:00.0, 580.95.05, P2, 86, 50, 20, 6144, 600, "
    "42.5, 120.00, 60.00, 140.00, 1500, 4000, 1900, 40, Disabled"
)


class Smi:
    """A fake command runner: nvidia-smi answers `rows`, other commands from `answers`."""

    def __init__(self, rows, answers=None):
        self.rows = rows
        self.answers = answers or {}
        self.calls = []

    def __call__(self, argv, timeout):
        self.calls.append(list(argv))
        if argv[0] == "nvidia-smi" and argv[1].startswith("--query-gpu"):
            return (0, "\n".join(self.rows)) if self.rows is not None else (127, "")
        return self.answers.get(tuple(argv[:3]), (0, ""))


def test_query_maxwell_fields():
    (g,) = gpu.query(Smi([GTX750]))
    assert g["name"] == "NVIDIA GeForce GTX 750" and g["driver_version"] == "580.95.05"
    assert g["memory.total"] == 2048 and g["temperature.gpu"] == 41
    assert g["power.draw"] is None and g["power.limit"] is None
    assert not gpu.can_cap_power(g)
    assert gpu.query(Smi(None)) == []
    assert gpu.query(Smi(["garbage line"])) == []


def test_telemetry_caches_and_reports_health():
    smi = Smi([GTX745_HOT, GTX1060])
    t = gpu.Telemetry(smi, max_age=60)
    t.gpus()
    t.gpus()
    assert len(smi.calls) == 1
    h = t.health()
    assert h[0][:3] == ("gpu0", "temperature", "FAIL")
    assert any(r[1] == "memory" and "fall back to the CPU" in r[3] for r in h)
    assert next(r for r in h if r[0] == "gpu1")[:3] == ("gpu1", "temperature", "WARN")


def test_metrics_series():
    e = mx.Exposition()
    gpu.Telemetry(Smi([GTX750])).metrics(e.add)
    text = e.text()
    assert 'sdrbox_gpu_info{gpu="0",model="NVIDIA GeForce GTX 750",driver="580.95.05"} 1' in text
    assert 'sdrbox_gpu_memory_total_bytes{gpu="0"} 2147483648' in text
    assert 'sdrbox_gpu_pstate{gpu="0"} 8' in text
    assert 'sdrbox_gpu_clock_hertz{gpu="0"} 135000000' in text
    assert "sdrbox_gpu_power_watts" not in text  # [N/A] on Maxwell GeForce: left out


def test_metrics_extension_includes_gpu(client, tmp_path):
    m = client.manager
    e = mx.MetricsExtension(
        m, data_dir=tmp_path, kernel_cmd=None, gpu=gpu.Telemetry(Smi([GTX745_HOT]))
    )
    e.attach(m)
    assert "sdrbox_gpu_temperature_celsius" in e.render()
    assert any(r.device == "gpu0" and r.status == "FAIL" for r in e.health())


def test_apply_persistence_and_power(tmp_path):
    # nvidia-persistenced installed: enable it; GTX 750 has no power limit.
    smi = Smi([GTX750], {("systemctl", "cat", "nvidia-persistenced.service"): (0, "")})
    lines = gpu.apply({"SDRBOX_GPU_POWER_LIMIT_W": "40"}, smi)
    assert lines[0] == "nvidia-persistenced enabled"
    assert "no power limit" in lines[1]
    assert ["systemctl", "enable", "--now", "nvidia-persistenced.service"] in smi.calls
    assert not any("-pl" in c for c in smi.calls)
    # No daemon: nvidia-smi -pm 1. A Pascal card takes the limit, clamped to its range.
    smi = Smi([GTX1060], {("systemctl", "cat", "nvidia-persistenced.service"): (1, "")})
    lines = gpu.apply({"SDRBOX_GPU_POWER_LIMIT_W": "20"}, smi)
    assert lines == ["persistence mode on (nvidia-smi -pm 1)", "gpu1: power limit 60 W"]
    assert ["nvidia-smi", "-i", "1", "-pl", "60"] in smi.calls
    # Persistence off, no limit: nothing runs.
    smi = Smi([GTX1060])
    assert gpu.apply({"SDRBOX_GPU_PERSISTENCE": "0"}, smi) == []
    assert gpu.apply({}, Smi(None)) == ["no NVIDIA GPU or no nvidia-smi: nothing to do"]


def test_apply_reports_failures():
    smi = Smi(
        [GTX1060],
        {
            ("systemctl", "cat", "nvidia-persistenced.service"): (1, ""),
            ("nvidia-smi", "-pm", "1"): (4, "Insufficient Permissions"),
            ("nvidia-smi", "-i", "1"): (4, "Insufficient Permissions"),
        },
    )
    lines = gpu.apply({"SDRBOX_GPU_POWER_LIMIT_W": "100"}, smi)
    assert lines[0].startswith("persistence: failed: Insufficient")
    assert lines[1].startswith("gpu1: -pl failed")


def test_read_config(tmp_path):
    p = tmp_path / "sdrbox-gpu"
    p.write_text("# comment\nSDRBOX_GPU_PERSISTENCE=1\n\nSDRBOX_GPU_POWER_LIMIT_W='45'\nbad line\n")
    assert gpu.read_config(p) == {"SDRBOX_GPU_PERSISTENCE": "1", "SDRBOX_GPU_POWER_LIMIT_W": "45"}
    assert gpu.read_config(tmp_path / "missing") == {}


def test_gpu_commands(monkeypatch, tmp_path):
    out = io.StringIO()
    monkeypatch.setattr(gpu, "_run", Smi(None))
    monkeypatch.setattr(gpu.query, "__defaults__", (Smi(None), 5.0))
    assert main(["gpu", "status"], out=out) == 0 and "No NVIDIA GPU" in out.getvalue()
    monkeypatch.setattr(gpu.query, "__defaults__", (Smi([GTX750]), 5.0))
    out = io.StringIO()
    main(["gpu", "status"], out=out)
    text = out.getvalue()
    assert "GTX 750" in text and "cannot be changed on this card" in text and "power n/a" in text
    out = io.StringIO()
    main(["gpu", "status", "--json"], out=out)
    assert json.loads(out.getvalue())["gpus"][0]["pstate"] == "P8"
    monkeypatch.setattr(gpu.query, "__defaults__", (Smi(None), 5.0))
    out = io.StringIO()
    assert main(["gpu", "apply", "--config", str(tmp_path / "none")], out=out) == 0
    assert "nothing to do" in out.getvalue()


def test_perf_host_names_the_gpu(monkeypatch):
    monkeypatch.setattr(
        gpu,
        "query",
        lambda timeout=5.0: [{"name": "NVIDIA GeForce GTX 745", "driver_version": "580.95.05"}],
    )
    host = perf.host_info()
    assert host["gpu"] == "NVIDIA GeForce GTX 745 (NVIDIA 580.95.05)"
    rep = {"label": "box", "host": host, "sdrdsp": {}}
    assert "GPU NVIDIA GeForce GTX 745" in perf.describe_host(rep)


# ------------------------------------------------------------------ tune


def fake_root(tmp_path, **over):
    files = {
        "sys/module/usbcore/parameters/usbfs_memory_mb": "0",
        "sys/module/usbcore/parameters/autosuspend": "-1",
        "proc/sys/net/core/rmem_max": str(104857600),
        "proc/sys/net/core/wmem_max": str(212992),
        "sys/devices/system/cpu/cpu0/cpufreq/scaling_governor": "performance",
        "proc/swaps": "Filename Type Size Used Priority\n/dev/zram0 partition 4194300 0 100\n",
        "proc/sys/vm/dirty_bytes": "0",
        "proc/sys/vm/dirty_ratio": "20",
        "proc/cmdline": "BOOT_IMAGE=/vmlinuz root=/dev/sda1 ro quiet preempt=full",
    }
    files.update(over)
    for path, text in files.items():
        if text is None:
            continue
        p = tmp_path / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text + "\n")
    return tmp_path


def by_id(rows):
    return {r["id"]: r for r in rows}


def test_tune_check(tmp_path):
    runner = Smi(
        ["Enabled"],
        {
            ("systemctl", "show", "-p"): (0, "LimitNOFILE=65536\nLimitRTPRIO=50"),
            ("systemctl", "is-active", "irqbalance.service"): (3, "inactive"),
        },
    )

    def run(argv, timeout):
        if argv[0] == "nvidia-smi":
            return 0, "Enabled\n"
        return runner(argv, timeout)

    root = fake_root(tmp_path, **{"proc/driver/nvidia/version": "NVRM version: 580.95.05"})
    rows = by_id(tune.check_all(tune.Env(root, run)))
    assert {k: rows[k]["state"] for k in rows} == {
        "usbfs": "ok",
        "usb-autosuspend": "ok",
        "net-buffers": "off",  # wmem_max too small
        "cpu-governor": "ok",
        "zram": "ok",
        "service-limits": "ok",
        "gpu-persistence": "ok",
        "nvidia-pin": rows["nvidia-pin"]["state"],  # depends on sdrdsp being importable
        "rt-users": "off",
        "writeback": "off",
        "irqbalance": "off",
        "preempt-full": "ok",
        "cstates": "off",
        "gpu-power-cap": "off",
    }
    assert rows["usbfs"]["current"] == "0 MB (unlimited)"
    text = tune.render(list(rows.values()))
    assert "want rmem_max and wmem_max 100 MiB" in text and "how: add intel_idle" in text


def test_tune_nothing_readable(tmp_path):
    rows = by_id(tune.check_all(tune.Env(tmp_path, lambda a, t: (127, ""))))
    assert rows["usbfs"]["state"] == "n/a" and rows["zram"]["state"] == "off"
    assert rows["service-limits"]["state"] == "n/a"
    assert rows["gpu-persistence"]["state"] == "n/a"


def test_nvidia_pin_check(tmp_path):
    pytest.importorskip("sdrdsp.gpuinfo")
    root = fake_root(tmp_path, **{"proc/driver/nvidia/version": "NVRM 580"})
    dev = root / "sys/bus/pci/devices/0000:01:00.0"
    dev.mkdir(parents=True)
    for k, v in (("class", "0x030000"), ("vendor", "0x10de"), ("device", "0x1381")):
        (dev / k).write_text(v)
    env = tune.Env(root, lambda a, t: (127, ""))
    assert by_id(tune.check_all(env))["nvidia-pin"]["state"] == "off"
    pin = root / "etc/apt/preferences.d/sdr-box-nvidia-legacy"
    pin.parent.mkdir(parents=True)
    pin.write_text("x")
    assert by_id(tune.check_all(env))["nvidia-pin"]["state"] == "ok"


def test_tune_apply_and_revert(tmp_path):
    root = fake_root(tmp_path)
    calls = []
    env = tune.Env(root, lambda argv, t: calls.append(list(argv)) or (0, ""))
    lines = tune.apply(["writeback", "rt-users", "usbfs", "nope"], env)
    assert (root / "etc/sysctl.d/61-sdr-box-writeback.conf").read_text().count("vm.dirty") == 2
    assert "@plugdev - rtprio 95" in (root / "etc/security/limits.d/95-sdr-box.conf").read_text()
    assert ["sysctl", "-q", "-p", "/etc/sysctl.d/61-sdr-box-writeback.conf"] in calls
    assert "usbfs: not a proposed setting (see `sdrbox tune`)" in lines
    assert by_id(tune.check_all(env))["rt-users"]["state"] == "ok"
    lines = tune.revert(["writeback", "rt-users", "irqbalance", "usbfs"], env)
    assert not (root / "etc/sysctl.d/61-sdr-box-writeback.conf").exists()
    assert any("undo by hand" in ln for ln in lines) and "usbfs: not a proposed setting" in lines
    env = tune.Env(root, lambda argv, t: (100, "E: no network"))
    assert any("FAILED: E: no network" in ln for ln in tune.apply(["irqbalance"], env))


def test_tune_command(tmp_path):
    root = fake_root(tmp_path)
    out = io.StringIO()
    assert main(["tune", "--root", str(root), "--json"], out=out) == 0
    assert by_id(json.loads(out.getvalue()))["usbfs"]["state"] == "ok"
    out = io.StringIO()
    assert main(["tune", "--root", str(root)], out=out) == 0
    assert "Proposed: sudo sdrbox tune apply ID" in out.getvalue()
    out = io.StringIO()
    assert main(["tune", "apply", "--root", str(root)], out=out) == 2
    out = io.StringIO()
    assert main(["tune", "apply", "rt-users", "--root", str(root)], out=out) == 0
    assert (root / "etc/security/limits.d/95-sdr-box.conf").exists()
    out = io.StringIO()
    assert main(["tune", "revert", "rt-users", "--root", str(root)], out=out) == 0
    assert main(["tune", "apply", "usbfs", "--root", str(root)], out=io.StringIO()) == 1

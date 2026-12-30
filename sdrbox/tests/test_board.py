import io
import subprocess

import pytest
from sdrbox.cli import main
from sdrbox.inventory import SimulatedBackend
from sdrbox.manager import Manager

from sdrbox import board, health
from sdrbox import config as cfg


@pytest.mark.parametrize(
    ("model", "key"),
    [
        ("Raspberry Pi 3 Model B Rev 1.2\x00", "pi3"),
        ("Raspberry Pi 3 Model B Plus Rev 1.3", "pi3"),
        ("Raspberry Pi Zero 2 W Rev 1.0", "pi3"),
        ("Raspberry Pi 4 Model B Rev 1.5", "pi4"),
        ("Raspberry Pi 400 Rev 1.0", "pi4"),
        ("Raspberry Pi Compute Module 4 Rev 1.0", "pi4"),
        ("Raspberry Pi 5 Model B Rev 1.0", "pi4"),
        ("Some x86 board", "pc"),
    ],
)
def test_from_model(model, key):
    b = board.from_model(model)
    assert b.key == key
    assert b.edge == (key != "pc")
    if key != "pc":
        assert b.model == model.replace("\x00", "").strip()


def test_detect_reads_device_tree_and_honours_override(tmp_path):
    f = tmp_path / "model"
    f.write_text("Raspberry Pi 4 Model B Rev 1.4\x00")
    assert board.detect({}, (tmp_path / "missing", f)).key == "pi4"
    assert board.detect({}, (tmp_path / "missing",)).key == "pc"
    assert board.detect({"SDRBOX_BOARD": "pi3"}, (f,)).key == "pi3"
    with pytest.raises(ValueError, match="SDRBOX_BOARD"):
        board.detect({"SDRBOX_BOARD": "pi9"}, (f,))


def conf_with(stations):
    devices = {
        "rtl": {"match": {"driver": "rtlsdr", "serial": "1"}},
        "rtl2": {"match": {"driver": "rtlsdr", "serial": "2"}},
        "air": {"match": {"driver": "airspy"}},
        "blade": {"match": {"driver": "bladerf"}},
    }
    return cfg.parse({"devices": devices, "stations": stations})


DRIVERS = {"rtl": "rtlsdr", "rtl2": "rtlsdr", "air": "airspy", "blade": "bladerf"}


def test_assess_pc_has_no_limits():
    conf = conf_with({"a": {"device": "air", "run": "recorder", "freq": "100M", "rate": "10M"}})
    assert board.assess(board.PC, conf, DRIVERS) == []


def test_assess_pi3_rtl_decoders_fit():
    conf = conf_with(
        {
            "adsb": {"device": "rtl", "run": "decoder", "decoder": "readsb", "freq": "1090M"},
            "ism": {"device": "rtl2", "run": "decoder", "decoder": "rtl_433", "freq": "433.92M"},
        }
    )
    (f,) = board.assess(board.PI3, conf, DRIVERS)
    assert f.status == "PASS" and "5.3 MB/s" in f.detail


def test_assess_pi3_airspy_at_10msps_fails_and_overloads():
    conf = conf_with({"rec": {"device": "air", "run": "recorder", "freq": "137.9M", "rate": "10M"}})
    found = board.assess(board.PI3, conf, DRIVERS)
    assert [f.status for f in found] == ["FAIL", "WARN"]
    assert "2.5 MS/s at most" in found[0].detail
    assert "dropped samples" in found[1].detail


def test_assess_pi4_bladerf_10msps_passes():
    conf = conf_with({"rec": {"device": "blade", "run": "recorder", "freq": "435M", "rate": "10M"}})
    assert [f.status for f in board.assess(board.PI4, conf, DRIVERS)] == ["PASS"]


def test_assess_skips_free_and_non_autostart():
    conf = conf_with(
        {
            "x": {"device": "blade", "run": "free"},
            "y": {
                "device": "air",
                "run": "recorder",
                "freq": "1M",
                "rate": "10M",
                "autostart": False,
            },
        }
    )
    (f,) = board.assess(board.PI3, conf, DRIVERS)
    assert f.status == "PASS" and "0.0 MB/s" in f.detail


def test_describe_throttled():
    assert board.describe_throttled(0) == ""
    assert board.describe_throttled(0x50005) == (
        "under-voltage now, throttled now, under-voltage has occurred since boot, "
        "throttling has occurred"
    )


def test_throttled_parses_vcgencmd(monkeypatch):
    monkeypatch.setattr(board.shutil, "which", lambda _: "/usr/bin/vcgencmd")

    def runner(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, stdout="throttled=0x10000\n", stderr="")

    assert board.throttled(runner) == "under-voltage has occurred since boot"
    monkeypatch.setattr(board.shutil, "which", lambda _: None)
    assert board.throttled(runner) is None


def test_cmd_board_on_pi3(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pi3")
    monkeypatch.setattr(board, "throttled", lambda: "")
    path = tmp_path / "s.yaml"
    path.write_text(
        "devices:\n  air: {match: {driver: airspy}}\n"
        "stations:\n  rec: {device: air, run: recorder, freq: 100M, rate: 10M}\n"
    )
    sim = tmp_path / "sim.yaml"
    sim.write_text("- {driver: airspy, serial: a7}\n")
    out = io.StringIO()
    assert main(["--config", str(path), "--simulate", str(sim), "board"], out) == 1
    text = out.getvalue()
    assert "Raspberry Pi 3 (pi3), edge-node profile" in text
    assert "FAIL rec: airspy at 10 MS/s" in text
    assert "Power: no under-voltage" in text


def test_cmd_board_on_pc(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    monkeypatch.setattr(board, "throttled", lambda: None)
    out = io.StringIO()
    assert main(["--config", str(tmp_path / "none.yaml"), "board"], out) == 0
    assert "PC (pc), full profile" in out.getvalue()


def test_health_check_added_on_edge(monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pi4")
    monkeypatch.setattr(board, "throttled", lambda: "under-voltage now")
    conf = conf_with({"rec": {"device": "blade", "run": "recorder", "freq": "435M", "rate": "20M"}})
    m = Manager(conf, SimulatedBackend([{"driver": "bladerf", "serial": "b1"}]))
    assert board.make_extension(None, conf, m) is None
    results = {(r.device, r.check): r for r in health.check(m)}
    assert results[("board", "rec")].status == "FAIL"
    assert results[("board", "power")].status == "WARN"


def test_nothing_to_report_on_a_pc_without_radios(monkeypatch):
    monkeypatch.setenv("SDRBOX_BOARD", "pc")
    conf = conf_with({})
    m = Manager(conf, SimulatedBackend([]))
    board.make_extension(None, conf, m)
    assert [r for r in health.check(m) if r.device == "board"] == []

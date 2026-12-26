import io
import os

from sdrbox.cli import main

from sdrbox import config as cfg


def run(*argv):
    out = io.StringIO()
    code = main(list(argv), out=out)
    return code, out.getvalue()


def test_devices_demo():
    code, text = run("--simulate", "demo", "devices")
    assert code == 0
    assert "airspy" in text and "00000002" in text


def test_check(example_config_path):
    code, text = run("--config", str(example_config_path), "check")
    assert code == 0 and "6 devices, 15 stations" in text


def test_check_bad(tmp_path):
    bad = tmp_path / "s.yaml"
    bad.write_text("devices: {x: {}}\n")
    code, text = run("--config", str(bad), "check")
    assert code == 2 and "error" in text


def test_status_all_present(example_config_path):
    code, text = run("--config", str(example_config_path), "--simulate", "demo", "status")
    assert code == 0
    assert "adsb: decoder readsb @ 1.09 GHz" in text
    assert "explore: free" in text


def test_status_missing_and_unnamed(example_config_path, tmp_path):
    sim = tmp_path / "devs.yaml"
    sim.write_text("- {driver: rtlsdr, serial: '00000001'}\n- {driver: rtlsdr, serial: '99'}\n")
    code, text = run("--config", str(example_config_path), "--simulate", str(sim), "status")
    assert code == 1
    assert "not plugged in" in text
    assert "rtlsdr:99" in text and "not in stations file" in text


def test_jobs_are_told_the_stations_file(example_config_path, tmp_path, monkeypatch):
    """What sdrdsp reads there (position, licence) must be that of this sdrbox."""
    before = os.environ["SDRBOX_STATIONS"]
    run("--simulate", "demo", "devices")
    assert os.environ["SDRBOX_STATIONS"] == before
    monkeypatch.chdir(example_config_path.parent)
    run("--config", example_config_path.name, "check")
    assert os.environ["SDRBOX_STATIONS"] == str(example_config_path)


def test_the_clock_command_starts_with_and_without_a_stations_file(
    example_config_path, monkeypatch
):
    """Its own --config must not replace the one of sdrbox with nothing."""
    from sdrbox import clockref

    seen = []
    monkeypatch.setattr(clockref, "cmd_clock", lambda args, out: seen.append(args.config) or 0)
    assert run("clock", "--cached")[0] == 0
    assert run("--config", str(example_config_path), "clock", "--cached")[0] == 0
    assert run("clock", "--cached", "--config", str(example_config_path))[0] == 0
    assert seen == [str(cfg.DEFAULT_PATH), str(example_config_path), str(example_config_path)]

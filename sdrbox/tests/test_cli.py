import io

from sdrbox.cli import main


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
    assert code == 0 and "6 devices, 13 stations" in text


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

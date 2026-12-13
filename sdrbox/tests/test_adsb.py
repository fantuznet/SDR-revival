import io

import pytest
from sdrbox.cli import main

from sdrbox import adsb, extensions
from sdrbox import config as cfg

GOOD = """
devices:
  rtl-adsb: {match: {driver: rtlsdr, serial: "00001090"}}
stations:
  adsb: {device: rtl-adsb, run: decoder, decoder: readsb, freq: 1090M, beast_port: 30105}
location: {lat: 45.12345, lon: 7.54321, alt: 430}
"""


@pytest.fixture
def stations(tmp_path):
    path = tmp_path / "stations.yaml"
    path.write_text(GOOD)
    return path


def test_registered():
    assert "sdrbox.adsb" in extensions.FEATURES


def test_render(stations):
    text, problems = adsb.render(cfg.load(stations), "Europe/Zurich")
    assert problems == []
    assert "TZ=Europe/Zurich\n" in text and "BEASTPORT=30105\n" in text
    assert "LAT=45.12345\n" in text and "LONG=7.54321\n" in text
    assert "BEASTHOST=host.docker.internal\n" in text


def test_render_warns():
    conf = cfg.parse(
        {
            "devices": {"r": {"match": {"driver": "rtlsdr"}}},
            "stations": {
                "a": {"device": "r", "run": "decoder", "decoder": "dump1090", "freq": "1090M"}
            },
        }
    )
    text, problems = adsb.render(conf, "UTC")
    assert any("without a serial" in p for p in problems)
    assert any("no `location" in p for p in problems)
    assert "LAT=" not in text and "BEASTPORT=30005" in text
    _, problems = adsb.render(cfg.parse({"devices": {}, "stations": {}}), "UTC")
    assert problems[0].startswith("no ADS-B station")


def test_cli_writes_env_private(stations, tmp_path):
    env = tmp_path / "adsb" / ".env"
    out = io.StringIO()
    code = main(["--config", str(stations), "adsb", "env", "--write", str(env), "--tz", "UTC"], out)
    assert code == 0 and "Wrote" in out.getvalue()
    assert "LAT=45.12345" in env.read_text()
    assert env.stat().st_mode & 0o777 == 0o640


def test_cli_check_without_station(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("devices: {}\nstations: {}\n")
    out = io.StringIO()
    assert main(["--config", str(path), "adsb"], out) == 1
    assert "warning: no ADS-B station" in out.getvalue()
    assert main(["--config", str(tmp_path / "missing.yaml"), "adsb"], io.StringIO()) == 2


def test_cli_write_error(stations, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("")
    out = io.StringIO()
    args = ["--config", str(stations), "adsb", "env", "--write", str(blocker / "x" / ".env")]
    assert main(args, out) == 1 and "cannot write" in out.getvalue()


def test_timezone(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    tzfile = tmp_path / "timezone"
    tzfile.write_text("Europe/Zurich\n")
    assert adsb.timezone(tmp_path / "none", tzfile) == "Europe/Zurich"
    link = tmp_path / "localtime"
    link.symlink_to("/usr/share/zoneinfo/Europe/Paris")
    assert adsb.timezone(link, tmp_path / "none") == "Europe/Paris"
    assert adsb.timezone(tmp_path / "none", tmp_path / "none") == "UTC"
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    assert adsb.timezone() == "Europe/Berlin"


def test_example_has_an_adsb_station():
    from pathlib import Path

    example = Path(__file__).resolve().parents[1] / "examples" / "stations.yaml"
    st = adsb.adsb_station(cfg.load(example))
    assert st is not None and st.decoder == "readsb"

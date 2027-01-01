"""One-off SoapySDR discovery stays local even if a driver returns extra entries."""

import sys
from types import SimpleNamespace

import pytest

from sdrdsp import __main__ as cli


def test_device_queries_are_scoped(monkeypatch, capsys):
    calls = []

    def scan(query):
        assert set(query) == {"driver"}
        driver = query["driver"]
        calls.append(driver)
        if driver == "airspy":
            raise RuntimeError("unavailable")
        return [
            {"driver": driver, "label": "local radio"},
            {"driver": driver, "remote": "ignored"},
            {"driver": "audio", "label": "ignored"},
        ]

    monkeypatch.setitem(
        sys.modules, "SoapySDR", SimpleNamespace(Device=SimpleNamespace(enumerate=scan))
    )
    parser = cli.build_parser()
    cli.cmd_devices(
        parser.parse_args(["devices", "--extra-driver", "lime", "--extra-driver", "lime"])
    )
    assert calls == ["airspy", "airspyhf", "bladerf", "hackrf", "rtlsdr", "sdrplay", "lime"]
    out = capsys.readouterr()
    assert "airspy: unavailable" in out.err
    assert "Attached now (6)" in out.out
    assert out.out.count("local radio") == 6
    assert "--setting amp=1" not in out.out
    assert "default gain 68" in out.out and "AMP=14" in out.out
    assert "--setting bias_tx=true" in out.out
    with pytest.raises(ValueError, match="at most"):
        cli.cmd_devices(parser.parse_args(["devices"] + ["--extra-driver", "lime"] * 33))
    assert len(calls) == 7


@pytest.mark.parametrize("driver", ["audio", "remote", "x" * 65, "driver=uhd", ""])
def test_reject_nonlocal_driver(driver):
    with pytest.raises(SystemExit) as err:
        cli.build_parser().parse_args(["devices", "--extra-driver", driver])
    assert err.value.code == 2

"""The offline field comparison only consumes bounded, caller-supplied scan reports."""

import json
import os

import pytest

from sdrdsp.tetra import field


def _carrier(error_hz=0):
    return {
        "tetra": True,
        "bsch_ok": 3,
        "network": {"mcc": 228, "mnc": 12},
        "cell": {"is_main_carrier": True, "main_carrier_hz": 420_000_000},
        "frequency_hz": 420_000_000 + error_hz,
        "radio_error_ppm": 0.0,  # stale rounded result must not override the frequencies
    }


def _check(tmp_path, *carriers, reference=0.0):
    report = tmp_path / "private.json"
    scan = {
        "rate": 2_048_000,
        "carriers": carriers,
        "radio_error_ppm": 0.0,
        "recording": "/home/private/measurement.sigmf-meta",
    }
    report.write_text(json.dumps(scan))
    return field.verify(report, "synthetic", "hackrf", 32, reference)


@pytest.mark.parametrize("sign", [-1, 1])
def test_exact_ppm_threshold_and_reference_sign(tmp_path, sign):
    passed = _check(tmp_path, _carrier(sign * 252), reference=sign * 0.1)
    assert passed["ok"] and passed["declared_source"] == "synthetic"
    assert passed["measurements"][0]["delta_ppm"] == 0.5
    assert (passed["radio"], passed["gain_db"]) == ("hackrf", 32)
    assert "private" not in json.dumps(passed)
    failed = _check(tmp_path, _carrier(sign * 252.01), reference=sign * 0.1)
    assert not failed["ok"] and failed["result"] == "fail"
    assert failed["measurements"][0]["within_tolerance"] is False


def test_no_combining_partial_carriers_or_conflicting_measurements(tmp_path):
    partial = [
        _carrier() | change
        for change in (
            {"tetra": False},
            {"bsch_ok": 1},
            {"network": {"mcc": 228}},
            {"network": {"mcc": True, "mnc": 12}},
            {"cell": None},
            {"cell": {"is_main_carrier": False, "main_carrier_hz": 420_000_000}},
            {"frequency_hz": None},
            {"frequency_hz": float("inf")},
        )
    ]
    missing = _check(tmp_path, *partial)
    assert missing["result"] == "inconclusive" and not missing["measurements"]
    no_reference = _check(tmp_path, _carrier(), reference=None)
    assert no_reference["result"] == "inconclusive" and no_reference["gpsdo_ppm"] is None
    mixed = _check(tmp_path, _carrier(), _carrier(211))
    assert mixed["result"] == "inconclusive" and len(mixed["measurements"]) == 2


def test_invalid_or_oversize_scan(tmp_path):
    path = tmp_path / "scan.json"
    for bad in (
        b" " * (field.MAX_SCAN_BYTES + 1),
        b"[" * 1300 + b"]" * 1300,
        b"{}",
        b'{"carriers":[false]}',
        b'{"carriers":[],"rate":1e1000}',
        json.dumps({"carriers": [{}] * 65, "rate": 250000}).encode(),
    ):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            field.verify(path, "recording", "airspy", 20, 0)
    with pytest.raises(ValueError, match="reference"):
        field.verify(path, "recording", "airspy", 20, float("nan"))
    with pytest.raises(ValueError, match="gain"):
        field.verify(path, "recording", "airspy", float("inf"), 0)
    with pytest.raises(ValueError, match="cannot open"):
        field.verify(tmp_path / "missing", "recording", "airspy", 20, 0)


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFOs only")
def test_scan_input_never_blocks_on_a_pipe(tmp_path):
    path = tmp_path / "pipe"
    os.mkfifo(path)
    with pytest.raises(ValueError, match="regular"):
        field.verify(path, "recording", "airspy", 20, 0)

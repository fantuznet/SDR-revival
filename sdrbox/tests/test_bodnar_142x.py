"""Synthetic 0x4B HID replies. No Leo Bodnar clock is needed or opened."""

from __future__ import annotations

import pytest

from sdrbox import bodnar_142x as newer


class Reader:
    def __init__(self, reply: bytes):
        self.reply = reply
        self.calls = 0

    def get_feature(self, report_id, size):
        self.calls += 1
        assert self.calls == 1
        assert (report_id, size) == (0x4B, 60)
        return self.reply


def report(flags=0x7F, out1=10_000_000, out2=25_000_000):
    buf = bytearray(60)
    buf[0:2] = bytes((0x4B, flags))
    buf[6:10] = out1.to_bytes(4, "little")
    buf[14:18] = out2.to_bytes(4, "little")
    return buf


@pytest.mark.parametrize("pid", ["2210", "2211", "2445", "unknown"])
def test_other_models_are_never_read(pid):
    reader = Reader(b"")
    with pytest.raises(ValueError, match="product id"):
        newer.read_status(pid, reader)
    assert not newer.supports(pid) and reader.calls == 0


@pytest.mark.parametrize("pid", ["2443", "2444", "226f"])
@pytest.mark.parametrize("reply", [b"", b"K", b"K" * 59, b"K" * 61, bytes(60)])
def test_bad_length_or_report_id_never_produces_lock(pid, reply):
    with pytest.raises(ValueError, match="0x4B"):
        newer.read_status(pid, Reader(reply))


@pytest.mark.parametrize("flags", [0, 1, 2, 3, 4, 7])
def test_common_flags_and_no_output_inference_for_differential_clock(flags):
    # The 1423 has a dedicated PPS connector. Even a plausible 1421-style
    # frequency and mode must not turn into a claimed external reference.
    status, settings = newer.read_status("226f", Reader(bytes(report(flags | 0xE0))))
    assert settings is None
    assert status["sat_lock"] is bool(flags & 1)
    assert status["pll_lock"] is bool(flags & 2)
    assert status["locked"] is (flags in (3, 7))
    assert status["antenna_ok"] is bool(flags & 4)
    assert status["loss_count"] is status["pps_enabled"] is status["mode"] is None


def test_1420_single_output_has_unknown_enable_and_distinct_power_byte():
    buf = report(flags=0x87, out1=1_600_000_000)
    buf[10] = buf[18] = 1
    status, settings = newer.read_status("2443", Reader(bytes(buf)))
    assert status["locked"] and status["mode"] == "FLL" and status["pps_enabled"] is None
    assert settings["drive_ma"] is settings["drive_dbm"] is None
    (out,) = settings["outputs"]
    assert out["enabled"] is None and out["power_low"]
    assert out["hz"] == 1_600_000_000 and out["text"] == "1.6 GHz"


def test_1421_dual_output_flags_and_full_precision():
    buf = report(flags=0x27, out1=10_000_001)
    buf[10] = buf[20] = 1
    status, settings = newer.read_status("2444", Reader(bytes(buf)))
    assert status["locked"] and status["mode"] == "PLL" and not status["pps_enabled"]
    a, b = settings["outputs"]
    assert a["enabled"] and not b["enabled"] and not a["power_low"] and b["power_low"]
    assert a["hz"] == 10_000_001 and a["text"] == "10.000001 MHz"
    assert b["hz"] == 25_000_000 and b["text"] == "25 MHz"


def test_pps_is_not_a_10mhz_reference():
    status, settings = newer.read_status("2444", Reader(bytes(report(0xFF))))
    assert status["pps_enabled"]
    a, b = settings["outputs"]
    assert a["text"] == "1 PPS" and a["hz"] == 1
    assert b["hz"] == 25_000_000


def test_disabled_output_without_a_programmed_rate_is_unknown():
    _, settings = newer.read_status("2444", Reader(bytes(report(0x27, out2=0))))
    assert settings["outputs"][1]["hz"] is None


@pytest.mark.parametrize(
    ("pid", "raw"),
    [
        ("2443", report(out1=0)),
        ("2443", report(out1=1_600_000_001)),
        ("2444", report(out1=1_400_000_001)),
        ("2444", report(out2=1_400_000_001)),
    ],
)
def test_bad_frequency_preserves_independent_lock_evidence(pid, raw):
    status, settings = newer.read_status(pid, Reader(bytes(raw)))
    assert settings is None and status["locked"]
    assert "frequency" in status["error"]

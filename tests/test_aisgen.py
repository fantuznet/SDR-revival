"""Synthetic AIS (sdrdsp/aisgen.py): the frame is right, and AIS-catcher,
where installed (scripts/10-ais-acars.sh), decodes every report."""

import contextlib
import json
import shutil
import subprocess

import numpy as np
import pytest

from sdrdsp import afsk, aisgen
from sdrdsp.__main__ import main


def _bits(data: bytes) -> str:
    return "".join(f"{b:08b}" for b in data)


def test_position_report_fields():
    msg = aisgen.position_report(269000001, 46.4, 6.5, sog=7.5, cog=90.0)
    assert len(msg) == 21  # 168 bits
    bits = _bits(msg)
    assert int(bits[0:6], 2) == 1 and int(bits[8:38], 2) == 269000001
    assert int(bits[50:60], 2) == 75  # speed in 0.1 kn
    assert int(bits[61:89], 2) == round(6.5 * 600000)


def test_frame_has_a_valid_fcs():
    f = aisgen.frame(aisgen.position_report(1, 0, 0))
    assert afsk._crc_x25(f[:-2]) == f[-2] | f[-1] << 8


def test_gmsk_is_constant_envelope_and_alternates_channels():
    burst = aisgen.gmsk(np.array([1, -1, 1, 1], dtype=np.float32), 96000)
    assert np.allclose(np.abs(burst), 1, atol=1e-5)
    iq = aisgen.ais_iq(2, rate=288000, snr_db=60)
    spec = np.abs(np.fft.fftshift(np.fft.fft(iq))) ** 2
    freqs = np.fft.fftshift(np.fft.fftfreq(iq.size, 1 / 288000))
    low, high = spec[freqs < 0].sum(), spec[freqs > 0].sum()
    assert 0.5 < low / high < 2  # one report on each channel


@pytest.mark.skipif(not shutil.which("AIS-catcher"), reason="AIS-catcher not installed")
def test_ais_catcher_decodes_every_report(tmp_path):
    base = tmp_path / "ais"
    main(["testsignal", str(base), "--ais", "6", "--rate", "288k", "--snr", "25"])
    p = subprocess.run(
        ["AIS-catcher", "-r", "CS16", f"{base}.sigmf-data", "-s", "288000", "-o", "5"],
        capture_output=True,
        text=True,
        timeout=60,
    )
    msgs = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    assert sorted(m["mmsi"] for m in msgs) == [aisgen.TEST_MMSI + i for i in range(6)], (
        p.stdout[-2000:] + p.stderr[-2000:]
    )
    assert {m["channel"] for m in msgs} == {"A", "B"}


def test_sdrdsp_iq_slices_a_recording_onto_a_descriptor(tmp_path):
    """sdrdsp iq: 1.2 MS/s around 162 MHz in, 288 kS/s ci16 out, with the
    reports still on +-25 kHz."""
    pytest.importorskip("gnuradio.gr")
    import os

    meta = aisgen.write_recording(tmp_path / "ais", 2, rate=1.2e6, snr_db=40)
    out = tmp_path / "slice.cs16"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o644)
    try:
        main(["iq", f"file:{meta}", "162M", "--channel", "288k", "--out", f"fd:{fd}"])
    finally:
        with contextlib.suppress(OSError):  # GNU Radio's sink closes it itself
            os.close(fd)
    raw = np.fromfile(out, dtype="<i2").astype(np.float32)
    iq = raw[0::2] + 1j * raw[1::2]
    expected = aisgen.ais_iq(2, rate=1.2e6).size * 288 / 1200
    assert abs(iq.size - expected) < 2000
    spec = np.abs(np.fft.fftshift(np.fft.fft(iq))) ** 2
    freqs = np.fft.fftshift(np.fft.fftfreq(iq.size, 1 / 288000))
    near = spec[(np.abs(np.abs(freqs) - 25000) < 10000)].sum()
    assert near / spec.sum() > 0.8
    with pytest.raises(SystemExit, match="file descriptor"):
        main(["iq", f"file:{meta}", "162M", "--channel", "288k", "--out", "fd:x"])

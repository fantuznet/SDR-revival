"""Reducing a wide recording to one channel (sdrdsp/narrow.py)."""

import json
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import iqscan, narrow, sigmf_io
from sdrdsp.__main__ import main

RATE = 2.5e6


def wide(tmp_path, tones, seconds=1.0, rate=RATE, datatype="ci16_le", noise=0.0, **more):
    """A recording with tones (Hz beside the centre, amplitude)."""
    t = np.arange(int(seconds * rate)) / rate
    x = sum(a * np.exp(2j * np.pi * f * t) for f, a in tones)
    if noise:
        rng = np.random.default_rng(1)
        x = x + noise * (rng.standard_normal(len(t)) + 1j * rng.standard_normal(len(t)))
    return sigmf_io.write_samples(tmp_path / "pass", x, rate, 137.9e6, datatype, **more)


def levels(meta, *freqs):
    """dB of each tone, relative to the first, away from the ends."""
    x = sigmf_io.read_samples(meta)[4000:-4000]
    rate = sigmf_io.read_meta(meta)["sample_rate"]
    x = x * np.hanning(len(x))
    t = np.arange(len(x)) / rate
    got = [abs(np.vdot(np.exp(2j * np.pi * f * t), x)) for f in freqs]
    return [20 * np.log10(g / got[0]) for g in got]


def test_a_channel_a_tenth_of_the_size(tmp_path):
    source = wide(tmp_path, [(20e3, 0.02), (-55e3, 0.02), (300e3, 0.5), (240e3, 0.3)], 1.3)
    got = narrow.reduce(source, tmp_path / "out/small")
    small = sigmf_io.read_meta(got["path"])
    assert small["sample_rate"] == got["rate"] == 250e3
    assert small["frequency"] == 137.9e6 and small["datatype"] == "ci16_le"
    assert got["samples"] == 325_000 == small["data"].stat().st_size // 4
    assert got["from_bytes"] == 10 * got["bytes"] and got["clipped"] == 0
    # Both tones of the channel are whole. 240 and 300 kHz would fold to -10 and 50.
    a, b, folded, folded2 = levels(got["path"], 20e3, -55e3, -10e3, 50e3)
    assert a == 0 and abs(b) < 0.1 and folded < -70 and folded2 < -70
    x = sigmf_io.read_samples(got["path"])
    assert 0.05 < np.sqrt(np.mean(np.abs(x) ** 2)) < 0.15  # a level a decoder can use


def test_no_seams_between_the_blocks(tmp_path, monkeypatch):
    monkeypatch.setattr(iqscan, "MAX_STACK", 1)  # every block on its own
    source = wide(tmp_path, [(103_000.0, 0.3)], 1.0)
    got = narrow.reduce(source, tmp_path / "small", offset=100e3)
    x = sigmf_io.read_samples(got["path"])[200:-200]
    centre = sigmf_io.read_meta(got["path"])["frequency"]
    step = np.angle(x[1:] * np.conj(x[:-1]))
    want = 2 * np.pi * (137.9e6 + 103_000.0 - centre) / got["rate"]
    assert np.max(np.abs(step - want)) < 0.01
    assert abs(centre - 138e6) < 80


@pytest.mark.parametrize(
    "rate, kept", [(2.4e6, 2.4e6 / 9), (10e6, 250e3), (300e3, 300e3), (200e3, 200e3)]
)
def test_other_rates(tmp_path, rate, kept):
    source = wide(tmp_path, [(30e3, 0.2)], 0.2, rate, "ci8")
    got = narrow.reduce(source, tmp_path / "small")
    assert got["rate"] == pytest.approx(kept) and got["seconds"] == pytest.approx(0.2, abs=1e-4)


def test_the_constant_of_a_radio_goes(tmp_path):
    source = wide(tmp_path, [(0.0, 0.3), (30e3, 0.02)], 0.5)
    got = narrow.reduce(source, tmp_path / "small")
    assert levels(got["path"], 30e3, 0.0)[1] < -40


def test_a_channel_cut_before_is_not_cut_again(tmp_path):
    source = wide(tmp_path, [(20e3, 0.2), (59e3, 0.1)], 0.5)
    first = narrow.reduce(source, tmp_path / "small")
    again = narrow.reduce(first["path"], tmp_path / "again")
    assert again["rate"] == first["rate"] and again["bytes"] == first["bytes"]
    files = [tmp_path / f"{n}.sigmf-data" for n in ("small", "again")]
    assert files[0].read_bytes() == files[1].read_bytes()
    # A narrower channel of it is cut as before.
    narrower = narrow.reduce(first["path"], tmp_path / "narrow", width=60e3)
    assert levels(narrower["path"], 20e3, 59e3)[1] < -40


def test_description_is_kept_and_annotations_are_not(tmp_path):
    source = wide(tmp_path, [(0.1e3, 0.2)], 0.2, hw="Airspy R2", description="meteor-m2-4")
    doc = json.loads(source.read_text())
    doc["global"]["sdrbox:keep"] = True
    doc["captures"][0]["core:datetime"] = "2026-12-26T02:10:00Z"
    doc["annotations"] = [{"core:sample_start": 0, "core:sample_count": 10}]
    source.write_text(json.dumps(doc))
    small = json.loads(Path(narrow.reduce(source, tmp_path / "small")["path"]).read_text())
    g = small["global"]
    assert g["core:hw"] == "Airspy R2" and g["core:description"] == "meteor-m2-4"
    assert small["captures"][0]["core:datetime"] == "2026-12-26T02:10:00Z"
    assert small["annotations"] == [] and "sdrbox:keep" not in g
    assert g["sdrbox:reduced_from"] == "pass.sigmf-meta"


def test_refusals_leave_nothing(tmp_path, monkeypatch):
    source = wide(tmp_path, [(0.1e3, 0.2)], 0.2)
    before = sorted(p.name for p in tmp_path.iterdir())
    with pytest.raises(ValueError, match="there already"):
        narrow.reduce(source, tmp_path / "pass")
    with pytest.raises(ValueError, match="outside the recording"):
        narrow.reduce(source, tmp_path / "small", offset=1.24e6)
    with pytest.raises(ValueError, match="need a rate"):
        narrow.reduce(source, tmp_path / "small", width=240e3)
    monkeypatch.setattr(narrow, "RESERVE", 1 << 62)
    with pytest.raises(ValueError, match="are free"):
        narrow.reduce(source, tmp_path / "small")
    monkeypatch.undo()
    real = iqscan.read_samples
    calls = []

    def broken(f, n, kind):
        calls.append(n)
        if len(calls) > narrow.LOOKS * 3:
            raise ValueError("Recording truncated during the scan")
        return real(f, n, kind)

    monkeypatch.setattr(iqscan, "read_samples", broken)
    monkeypatch.setattr(iqscan, "SEGMENTS", 1)
    with pytest.raises(ValueError, match="truncated"):
        narrow.reduce(source, tmp_path / "small")
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_command(tmp_path, capsys):
    source = wide(tmp_path, [(10e3, 0.2)], 0.2)
    argv = ["reduce", str(source), str(tmp_path / "small"), "--width", "100k", "--rate", "200k"]
    main([*argv, "--json"])
    got = json.loads(capsys.readouterr().out)
    assert got["event"] == "reduced" and got["rate"] == pytest.approx(2.5e6 / 12)
    with pytest.raises(SystemExit, match="there already"):
        main(argv)

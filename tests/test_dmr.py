"""DMR sync monitor, synthetic signals only."""

import json
import os
from io import BytesIO

import numpy as np
import pytest

from sdrdsp import __main__, iqscan, panel, sigmf_io
from sdrdsp.dmr import demo, receiver, recording
from sdrdsp.inventions import trunk_id

FREQ = 438_500_000


def _pair(tmp_path):
    iq, rate = demo.fixture()
    return sigmf_io.write_samples(tmp_path / "radio", iq, rate, FREQ)


def test_cli_and_panel_same_aggregate(tmp_path, capsys):
    meta = _pair(tmp_path)
    __main__.main(["dmr", "demo"])
    result = json.loads(capsys.readouterr().out)
    assert result == {
        "dmr": True,
        "source": "synthetic",
        "seconds": 0.72,
        "frequency_hz": FREQ,
        "sync_count": 14,
        "slot_syncs": [12, 2],
        "data_syncs": 12,
        "voice_syncs": 2,
        "colour_code": 7,
        "channel": result["channel"],
        "note": result["note"],
    }
    assert result["channel"]["colour_code"] == 7 and result["channel"]["mode"] == "repeater"
    assert panel.main(["dmr-demo"]) == 0
    assert json.loads(capsys.readouterr().out) == result
    result["source"] = "recording"
    __main__.main(["dmr", "scan", str(meta)])
    assert json.loads(capsys.readouterr().out) == result
    assert panel.main(["dmr-scan", str(meta), "--freq", "438.5M"]) == 0
    assert json.loads(capsys.readouterr().out) == result
    with pytest.raises(SystemExit) as e:
        __main__.main(["dmr", "scan", str(meta), "--freq", "439M"])
    assert e.value.code == 2
    assert "12.5 kHz" in json.loads(capsys.readouterr().out)["error"]
    assert panel.main(["dmr-scan", str(meta) + "missing"]) != 0
    assert "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("datatype", "rate"),
    [("cf32_le", 1024000), ("ci16_le", 192000), ("ci8", 44100), ("cu8", 24000)],
)
def test_retune_and_recover_under_sample_drift(tmp_path, datatype, rate):
    # Cropped at a fractional-symbol offset and resampled across input block boundaries.
    x, fs = demo.fixture()
    times = np.arange(153.3, len(x) - 1, fs * 1.000055 / rate)
    hz = rate / 5
    phase = np.interp(times, np.arange(len(x)), np.unwrap(np.angle(x)))
    iq = 0.8 * np.exp(1j * (phase + (2 * np.pi * hz / rate) * np.arange(len(times))))
    base = tmp_path / "off"
    if datatype == "cu8":
        sigmf_io.write_meta(base, datatype, rate, FREQ - hz)
        (iq.astype("complex64").view("float32") * 127.5 + 127.5).astype("uint8").tofile(
            sigmf_io.paths(base)[0]
        )
    else:
        sigmf_io.write_samples(base, iq, rate, FREQ - hz, datatype=datatype)
    r = recording.scan(base, "438.5M")
    assert r["frequency_hz"] == FREQ and r["dmr"]
    assert r["slot_syncs"] == [12, 2] and r["colour_code"] == 7


def test_known_codewords_and_uncertain_fields():
    assert receiver._golay(1) == 0x018EB
    assert receiver._golay(2) == 0x0293E
    assert receiver._golay(0x79) == 0x79D1E

    # Build ideal discriminator samples independently of the matched filter.
    def bursts(slot_types, step=144):
        pulses = np.zeros(len(slot_types) * step)
        for n, word in enumerate(slot_types):
            fields = demo._levels(word, 10)
            pulses[n * step + 61 : n * step + 95] = (
                fields[:5] + demo._levels(0xDFF57D75DF5D, 24) + fields[5:]
            )
        return np.repeat(pulses * 648.0, receiver.SPS)

    assert not receiver._bursts(bursts([0x79D1E] * 2))  # two markers do not qualify
    assert not receiver._bursts(bursts([0x79D1E] * 5, step=150))  # wrong recurrence
    assert [c for _, _, c in receiver._bursts(bursts([0x79D1E, 0x79D1F, 0x10367]))] == [7, None, 1]
    assert receiver._colour(np.zeros(10)) is None


def test_conflicting_colour_codes_stay_unknown(monkeypatch):
    for codes in [[1, None, None], [1, 1, 2]]:
        monkeypatch.setattr(receiver, "_bursts", lambda _, cc=codes: [(0, True, c) for c in cc])
        assert demo.demo()["colour_code"] is None


@pytest.mark.parametrize("kind", ["analog", "p25", "dmr", "tetra", "noise"])
def test_no_sync_no_detection(kind):
    if kind == "noise":
        rng = np.random.default_rng(1)
        x, rate = rng.normal(size=48000) + 1j * rng.normal(size=48000), 48000
    else:
        # The existing DMR waveform fixture has a TDMA envelope but no sync.
        x, rate = trunk_id.simulate(kind)
    r = receiver.analyse(x, rate, FREQ, "synthetic")
    assert not r["dmr"] and r["sync_count"] == 0 and r["colour_code"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("core:datatype", "other"),
        ("core:num_channels", 2),
        ("core:sample_rate", 0),
        ("core:sample_rate", "NaN"),
        ("core:sample_rate", 20_000_001),
    ],
)
def test_bad_metadata(tmp_path, field, value):
    meta = _pair(tmp_path)
    doc = json.loads(meta.read_text())
    doc["global"][field] = value
    meta.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        recording.scan(meta)


def test_metadata_bounds_and_truncated_samples(tmp_path):
    meta = _pair(tmp_path)
    data, _ = sigmf_io.paths(meta)
    data.write_bytes(b"\x00")
    with pytest.raises(ValueError, match="Incomplete"):
        recording.scan(meta)
    data.write_bytes(b"")
    with pytest.raises(ValueError, match="70 ms"):
        recording.scan(meta)
    data.write_bytes(np.array([np.inf + 1j], dtype="<c8").tobytes())
    with pytest.raises(ValueError, match="floating point"):
        recording.scan(meta)
    meta.write_bytes(b" " * (iqscan.MAX_METADATA + 1))
    with pytest.raises(ValueError, match="256 KiB"):
        recording.scan(meta)
    meta.write_text('{"global":{},"captures":[{},{}]}')
    with pytest.raises(ValueError, match="one SigMF"):
        recording.scan(meta)


def test_sample_budget_and_short_read(monkeypatch):
    buf = BytesIO(bytes(2 * 120_000))
    x, rate = recording._channel(buf, 240_000, "ci8", 48_000, 0)
    assert len(x) == 2 * rate == 96_000
    assert buf.tell() == 192_000
    buf.seek(0)
    monkeypatch.setattr(recording, "MAX_SAMPLES", 10000)
    x, rate = recording._channel(buf, 240_000, "ci8", 48_000, 0)
    assert len(x) == 10000 and buf.tell() == 20000
    with pytest.raises(ValueError, match="truncated"):
        recording._channel(BytesIO(b""), 1000, "ci8", 48_000, 0)


@pytest.mark.skipif(os.name != "posix", reason="POSIX links")
@pytest.mark.parametrize("member", ["meta", "data", "parent", "hard"])
def test_pair_refuses_links(tmp_path, member):
    folder = tmp_path / "files"
    folder.mkdir()
    meta = _pair(folder)
    if member == "parent":
        shortcut = tmp_path / "alias"
        shortcut.symlink_to(folder, target_is_directory=True)
        meta = shortcut / meta.name
    elif member == "hard":
        os.link(meta, tmp_path / "second")
    else:
        path = meta if member == "meta" else sigmf_io.paths(meta)[0]
        original = path.rename(tmp_path / "original")
        path.symlink_to(original)
    with pytest.raises(ValueError):
        recording.scan(meta)


def test_recheck_members_and_close_when_file_changes(tmp_path):
    meta = _pair(tmp_path)
    with (
        pytest.raises(ValueError, match="changed"),
        iqscan.open_pair(meta) as (mf, data, _),
        meta.open("ab") as out,
    ):
        out.write(b" ")
    assert mf.closed and data.closed

"""A whole recorded pass of an amateur satellite (sdrdsp/downlink.py), made up."""

import json
from datetime import datetime

import numpy as np
import pytest

from sdrdsp import afsk, downlink, fastfft, g3ruh, morse, sigmf_io, sstv
from sdrdsp.__main__ import main

RATE = 125_000
FM = 48_000
SENT = 437.625e6
TUNED = SENT - 25e3
SECONDS = 90
STEP = 5.0
SHARE = 2.2e-5 * np.tanh(-(np.arange(0, SECONDS + STEP, STEP) - 45) / 15)  # 19 kHz in all
FRAMES = [afsk.ax25_frame("N0CALL", "CQ", f"telemetry {i:03d}") for i in range(4)]
MORSE = "DE RS44 RS44 UBAT 14.2V"


def picture() -> np.ndarray:
    y, x = np.mgrid[0:240, 0:320]
    return np.stack([x * 255 / 319, y * 255 / 239, 0 * x + 90], -1).astype(np.uint8)


def sky(parts, noise_db=14.0, ground=None, seed=1) -> np.ndarray:
    """(start, kind, audio) of each part, sent at SENT + 300 Hz and received with its
    Doppler shift, a spike at the tuned frequency and `ground`, a steady carrier."""
    rng = np.random.default_rng(seed)
    fm, on = np.zeros(SECONDS * FM), np.zeros(SECONDS * FM)
    for start, kind, wave in parts:
        a = round(start * FM)
        if kind == "cw":
            on[a : a + wave.size] = wave
        else:
            fm[a : a + wave.size] = 3000.0 * (wave / np.abs(wave).max())
            on[a : a + wave.size] = 1
    t = np.arange(SECONDS * RATE) / RATE
    at = np.arange(fm.size) / FM
    doppler = downlink.Doppler(STEP, SHARE)
    turns = np.interp(t, at, np.cumsum(fm) / FM) + (SENT + 300 - TUNED) * t + SENT * doppler.path(t)
    x = np.interp(t, at, on) * np.exp(2j * np.pi * np.mod(turns, 1))
    sigma = np.sqrt(RATE / downlink.CHANNEL_HZ * 10 ** (-noise_db / 10) / 2)
    x += sigma * (rng.normal(size=t.size) + 1j * rng.normal(size=t.size)) + 0.5
    if ground is not None:
        x += np.exp(2j * np.pi * np.mod((ground - TUNED) * t, 1))
    return (x / 20).astype(np.complex64)


def record(folder, samples):
    return sigmf_io.write_samples(folder / "pass", samples, RATE, TUNED, "ci16_le")


def plan(folder, links) -> str:
    path = folder / "plan.json"
    doc = {"doppler": {"step": STEP, "share": SHARE.tolist()}, "downlinks": links}
    path.write_text(json.dumps(doc))
    return str(path)


@pytest.fixture(scope="module")
def everything(tmp_path_factory):
    folder = tmp_path_factory.mktemp("pass")
    parts = [
        (4, "fm", sstv.sound(sstv.encode(picture(), "Robot 36", FM), FM)),
        (45, "fm", g3ruh.modulate(FRAMES, FM)),
        (50, "fm", afsk.afsk1200(FRAMES[:2], FM)),
        (58, "cw", morse.envelope(MORSE, 20, FM)),
    ]
    return folder, str(record(folder, sky(parts)))


def test_pictures_packets_and_morse_of_one_pass(everything, capsys):
    folder, recording = everything
    out = folder / "out"
    links = [
        {"freq": SENT, "modes": ["sstv", "afsk"]},
        {"freq": SENT, "modes": ["fsk", "cw"], "baud": 9600},
    ]
    main(["downlink", recording, str(out), "--plan", plan(folder, links), "--json"])
    got = json.loads(capsys.readouterr().out)
    first, second = got["downlinks"]
    (shown,) = first["pictures"]
    assert shown["mode"] == "Robot 36" and shown["header"] and shown["rows"] > 235
    assert (out / shown["file"]).read_bytes()[:4] == b"\x89PNG"
    assert (first["packets"], second["packets"], got["packets"]) == (2, 4, 6)
    assert [b["text"] for b in second["beacons"]] == [MORSE]
    assert abs(first["offset_hz"] - 300) < 60
    assert first["peak_db"] == pytest.approx(14, abs=1.5)
    assert 50 < first["signal_s"] < 84 and len(first["levels"]) == SECONDS / 2
    rows = [json.loads(line) for line in (out / "packets.jsonl").read_text().splitlines()]
    assert [r["text"] for r in rows if r["mode"] == "fsk"] == [
        f"telemetry {i:03d}" for i in range(4)
    ]
    began, first_at = (datetime.fromisoformat(t) for t in (got["began"], rows[0]["at"]))
    assert 45 < (first_at - began).total_seconds() < 46
    frames = (out / "packets.kss").read_bytes().split(b"\xc0\xc0")
    assert len(frames) == 6 and frames[0].strip(b"\xc0") == b"\x00" + bytes.fromhex(rows[0]["hex"])
    # The cut channel is a file of 20 MB and more for a real pass: gone unless asked for.
    assert not list(out.glob("*.sigmf-*"))


def test_without_the_orbit_the_signal_drifts_away(everything, capsys):
    folder, recording = everything
    main(["downlink", recording, str(folder / "by-hand"), "--freq", "437.625M", "--mode", "fsk,cw"])
    text = capsys.readouterr().out
    assert "437.6250 MHz (fsk, cw)" in text and "signal for" in text
    assert MORSE not in text


def test_a_carrier_on_the_ground_is_no_satellite(tmp_path):
    path = record(tmp_path, sky([], ground=SENT + 2000))
    links, doppler = downlink.read_plan(plan(tmp_path, [{"freq": SENT, "modes": ["cw"]}]))
    got = downlink.decode(path, tmp_path / "out", links, doppler, keep=True)
    (one,) = got["downlinks"]
    assert one["signal_s"] == 0 and one["peak_db"] is None and one["beacons"] == []
    (kept,) = got["channels"]
    meta = sigmf_io.read_meta(tmp_path / "out" / kept)
    assert meta["frequency"] == SENT and meta["sample_rate"] == pytest.approx(48_000, rel=0.02)
    assert meta["raw"]["global"]["sdrbox:doppler_removed"] is True


def test_the_edge_of_a_recording_is_no_signal(tmp_path):
    """The noise falls by 25 dB across the channel, as at the edge of the recorder's filter.
    With the ISS on 31 December 2026 that slope counted as a signal for the whole pass and
    moved a clear picture 6 kHz away (#626)."""
    x = sky([(30, "fm", sstv.sound(sstv.encode(picture(), "Robot 36", FM), FM))])
    hz = np.fft.fftfreq(x.size, 1 / RATE)
    past = np.clip((np.abs(hz) - (SENT - TUNED) + 8e3) / 20e3, 0, 1)  # flat to 8 kHz below it
    path = record(tmp_path, np.fft.ifft(np.fft.fft(x) * 10 ** (-25 / 20 * past)))
    links, doppler = downlink.read_plan(plan(tmp_path, [{"freq": SENT, "modes": ["sstv"]}]))
    (one,) = downlink.decode(path, tmp_path / "out", links, doppler)["downlinks"]
    assert abs(one["offset_hz"] - 300) < 1000 and one["signal_s"] < 50
    assert [p["mode"] for p in one["pictures"]] == ["Robot 36"]


def test_a_signal_is_not_taken_for_the_shape_of_the_noise():
    power = np.ones(512)
    power[100:110] = 50  # a strong one that stands still
    power[:40] = np.linspace(0.01, 1, 40)
    hz, share = downlink.noise_shape(power[None], 100.0)
    assert hz[256] == 0 and share[60:500] == pytest.approx(1)
    assert share[20] == pytest.approx(power[20], rel=0.1)


def test_what_is_refused(tmp_path):
    path = record(tmp_path, np.zeros(RATE, np.complex64) + 0.01)
    good = downlink.Downlink(SENT, ("sstv",))
    with pytest.raises(ValueError, match="outside the recording"):
        downlink.decode(path, tmp_path / "a", [downlink.Downlink(SENT + 1e6, ("cw",))])
    with pytest.raises(ValueError, match="at once"):
        downlink.decode(path, tmp_path / "a", [good] * 9)
    with pytest.raises(ValueError, match="Unknown mode"):
        downlink.Downlink(SENT, ("lora",))
    with pytest.raises(ValueError, match="baud"):
        downlink.Downlink(SENT, ("fsk",), 19200)
    with pytest.raises(ValueError, match="impossible"):
        downlink.Doppler(1, np.array([0.5]))
    bad = tmp_path / "plan.json"
    bad.write_text('{"downlinks": [{}]}')
    with pytest.raises(ValueError, match="not complete"):
        downlink.read_plan(bad)
    bad.write_text(" " * (downlink.MAX_PLAN + 1))
    with pytest.raises(ValueError, match="256 KiB"):
        downlink.read_plan(bad)
    with pytest.raises(SystemExit, match="--freq or --plan"):
        main(["downlink", str(path), str(tmp_path / "a")])
    # Nothing half written stays.
    assert not list((tmp_path / "a").glob("*"))


def test_the_path_is_the_sum_of_the_shift():
    doppler = downlink.Doppler(STEP, SHARE)
    t = np.linspace(0, SECONDS + 7, 5000)
    step = np.diff(doppler.path(t)) / np.diff(t)
    assert np.allclose(step, doppler.at((t[1:] + t[:-1]) / 2), atol=1e-9)


def test_kiss_escapes():
    assert downlink.kiss(b"\xc0a\xdb") == b"\xc0\x00\xdb\xdca\xdb\xdd\xc0"


def test_good_sizes_have_small_factors_only():
    for n in [1, 7, 11, 97, 1021, 48_001, 1_607_999]:
        size = fastfft.good_size(n)
        assert size >= n and size <= 1.15 * n + 1
        for p in (2, 3, 5):
            while size % p == 0:
                size //= p
        assert size == 1

"""The built-in AFSK1200 / AX.25 receiver (sdrdsp/afsk_rx.py). Synthetic signals only."""

import wave

import numpy as np
import pytest

from sdrdsp import afsk, afsk_rx, sigmf_io
from sdrdsp.__main__ import main

RATE = 48000
FRAMES = [
    afsk.ax25_frame("N0CALL-9", "APRS", "!4903.50N/07201.75W>Test 1"),
    afsk.ax25_frame("HB9X", "APDW16", ">status from a Swiss station"),
    afsk.ax25_frame("N0WX", "APRS", "_10090556c220s004g005t077r000p000P000h50b09900"),
]


def bell202(frames, rate=RATE, baud=1200.0, mark_gain=1.0, space_gain=1.0, seed=3):
    """Like afsk.afsk1200, with a baud error and a tone tilt (de-emphasis, twist)."""
    bits = []
    for f in frames:
        bits += afsk._hdlc_bits(f) + [None] * 240
    sps = rate / baud
    tones, level = [], 1
    for b in bits:
        if b is None:
            tones.append(0.0)
            continue
        if b == 0:
            level ^= 1
        tones.append(1200.0 if level else 2200.0)
    idx = np.minimum((np.arange(int(len(tones) * sps)) / sps).astype(int), len(tones) - 1)
    freq = np.asarray(tones)[idx]
    phase = 2 * np.pi * np.cumsum(freq) / rate
    gain = np.where(freq == 1200.0, mark_gain, space_gain)
    audio = np.where(freq > 0, np.sin(phase) * gain, 0.0) * 0.5
    return audio + np.random.default_rng(seed).standard_normal(audio.size) * 0.002


def noisy(audio, sigma, seed=1):
    return audio + np.random.default_rng(seed).standard_normal(audio.size) * sigma


def texts(frames):
    return [f["info"] for f in frames]


def test_crc_residue_of_a_good_frame():
    for f in FRAMES:
        assert afsk_rx.crc_register(f) == afsk_rx.GOOD_RESIDUE


def test_clean_audio_gives_every_frame_once_in_order():
    got = afsk_rx.decode_audio(bell202(FRAMES), RATE)
    assert texts(got) == ["!4903.50N/07201.75W>Test 1", ">status from a Swiss station",
                          FRAMES[2][16:-2].decode()]  # fmt: skip
    first = got[0]
    assert first["tnc2"] == "N0CALL-9>APRS:!4903.50N/07201.75W>Test 1"
    assert first["repaired"] == 0 and 0 < first["time"] < got[1]["time"]


@pytest.mark.parametrize("mark_gain, space_gain", [(1.0, 0.25), (0.25, 1.0)])
def test_tone_tilt_of_twelve_db_either_way(mark_gain, space_gain):
    got = afsk_rx.decode_audio(bell202(FRAMES, mark_gain=mark_gain, space_gain=space_gain), RATE)
    assert len(got) == 3


@pytest.mark.parametrize("baud", [1188.0, 1212.0])
def test_a_transmitter_one_percent_off_speed(baud):
    assert len(afsk_rx.decode_audio(bell202(FRAMES, baud=baud), RATE)) == 3


def test_noisy_audio_still_decodes_most_frames():
    frames = [
        afsk.ax25_frame("N0CALL-9", "APRS", f">packet {i:02d} " + "x" * 40) for i in range(10)
    ]
    got = afsk_rx.decode_audio(noisy(bell202(frames), 0.35), RATE)
    assert len(got) >= 8
    assert all(g["info"].startswith(">packet ") for g in got)


def test_noise_alone_gives_no_frames():
    audio = np.random.default_rng(5).standard_normal(RATE * 10) * 0.3
    assert afsk_rx.decode_audio(audio, RATE) == []


def _stuffed(frame):
    return afsk._hdlc_bits(frame, flags=2)


def _margin(n, weak, seed=2):
    """Read margins: clear everywhere but at `weak` (and a few decoys)."""
    m = 0.5 + np.random.default_rng(seed).random(n) * 0.5
    m[np.random.default_rng(seed).choice(n, 6, replace=False)] = 0.2  # decoys
    m[list(weak)] = 0.05
    return m


def test_one_wrong_bit_or_one_wrong_symbol_is_repaired():
    f = FRAMES[1]
    bits = _stuffed(f)
    at = 16 + 8 * 20 + 3  # inside the info field, away from any stuffed bit
    one = list(bits)
    one[at] ^= 1
    (r1,) = afsk_rx.hdlc_frames(one, margin=_margin(len(bits), [at]))
    assert r1["frame"] == f[:-2] and r1["repaired"] == 1
    pair = list(bits)
    pair[at] ^= 1
    pair[at + 1] ^= 1  # one NRZI symbol wrong flips two data bits
    (r2,) = afsk_rx.hdlc_frames(pair, margin=_margin(len(bits), [at, at + 1]))
    assert r2["frame"] == f[:-2] and r2["repaired"] == 2
    assert afsk_rx.hdlc_frames(pair, margin=_margin(len(bits), [at]), repair=False) == []
    assert afsk_rx.hdlc_frames(pair) == []  # no margins: nothing to choose from
    # A clear bit is not a candidate: the repair stays with the weak ones.
    assert afsk_rx.hdlc_frames(one, margin=_margin(len(bits), [at + 40])) == []


def test_three_wrong_bits_never_give_a_wrong_frame():
    f = FRAMES[0]
    bits = _stuffed(f)
    rng = np.random.default_rng(7)
    for _ in range(200):
        b = list(bits)
        for at in rng.choice(np.arange(16, len(bits) - 24), 3, replace=False):
            b[at] ^= 1
        for got in afsk_rx.hdlc_frames(b, margin=_margin(len(b), [])):
            assert got["frame"] == f[:-2]


def test_ax25_addresses_path_and_repeated_flags():
    frame = afsk.ax25_frame("N0CALL-9", "APRS", ">hi")[:-2]
    assert afsk_rx.ax25_decode(frame)["tnc2"] == "N0CALL-9>APRS:>hi"
    # Two digipeaters, the first has repeated it (H bit): Dire Wolf marks the last one so.
    digi = afsk._ax25_address("HB9DIG", False)[:6] + bytes([0x60 | 0x80])
    wide = afsk._ax25_address("WIDE2-1", True)
    src = afsk._ax25_address("N0CALL-9", False)
    body = afsk._ax25_address("APRS", False) + src + digi + wide + b"\x03\xf0>hi"
    d = afsk_rx.ax25_decode(body)
    assert d["path"] == ["HB9DIG*", "WIDE2-1"] and d["tnc2"] == "N0CALL-9>APRS,HB9DIG*,WIDE2-1:>hi"
    bad = bytearray(frame)
    bad[0] = ord("a") << 1  # lower case is not a callsign
    assert afsk_rx.ax25_decode(bytes(bad)) is None
    assert afsk_rx.ax25_decode(b"\x00" * 10) is None


def test_nbfm_iq_off_centre():
    audio = bell202(FRAMES[:2])
    phase = 2 * np.pi * 3000 / 0.5 * np.cumsum(audio) / RATE
    rate = 4 * RATE
    up = np.repeat(phase, 4)
    t = np.arange(up.size) / rate
    iq = (np.exp(1j * (up + 2 * np.pi * 25e3 * t)) * 0.5).astype(np.complex64)
    got = afsk_rx.decode_iq(iq, rate, offset=25e3)
    assert texts(got) == texts(afsk_rx.decode_audio(audio, RATE))


@pytest.mark.parametrize("deviation", [1500, 2000])
def test_cb_packet_with_its_small_deviation(deviation):
    """CB has channels of 10 kHz, so less deviation than APRS on 2 m (docs/cb-radio.md)."""
    frames = [afsk.ax25_frame("CH1AAA", "BEACON", "Mailbox on channel 24")]
    audio = bell202(frames)
    phase = 2 * np.pi * deviation / np.abs(audio).max() * np.cumsum(audio) / RATE
    noise = np.random.default_rng(5).normal(size=(2, phase.size)) * 0.05
    iq = (np.exp(1j * phase) + noise[0] + 1j * noise[1]).astype(np.complex64)
    assert texts(afsk_rx.decode_iq(iq, RATE)) == ["Mailbox on channel 24"]


def test_files_sigmf_and_wav_in_blocks_find_a_frame_on_the_edge_once(tmp_path, monkeypatch):
    frames = [afsk.ax25_frame("N0CALL-9", "APRS", f">frame {i}") for i in range(6)]
    audio = bell202(frames)
    path = tmp_path / "a.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((audio * 20000).astype("<i2").tobytes())
    monkeypatch.setattr(afsk_rx, "BLOCK_S", 2.0)  # several blocks, frames across the edges
    res = afsk_rx.decode_file(str(path))
    assert texts(res["frames"]) == [f">frame {i}" for i in range(6)]
    assert res["truncated"] is False
    short = afsk_rx.decode_file(str(path), max_seconds=1.0)
    assert short["truncated"] is True and short["seconds"] == pytest.approx(1.0, abs=0.01)
    phase = 2 * np.pi * 3000 / 0.5 * np.cumsum(audio) / RATE
    sigmf_io.write_samples(tmp_path / "n", np.exp(1j * phase).astype(np.complex64), RATE, 144.8e6)
    res = afsk_rx.decode_file(str(tmp_path / "n.sigmf-meta"))
    assert len(res["frames"]) == 6 and res["frequency"] == 144.8e6
    with pytest.raises(afsk_rx.GadgetError, match="outside"):
        afsk_rx.decode_file(str(tmp_path / "n.sigmf-meta"), freq=145.5e6)


def test_cli_prints_tnc2_lines_and_what_aprs_makes_of_them(tmp_path, capsys):
    audio = bell202(FRAMES[:1])
    path = tmp_path / "x.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((audio * 20000).astype("<i2").tobytes())
    main(["gadget", "aprs", "decode", str(path)])
    out = capsys.readouterr().out
    assert "N0CALL-9>APRS:!4903.50N/07201.75W>Test 1" in out and "49.05833" in out
    main(["gadget", "aprs", "decode", str(path), "--json"])
    import json

    row = json.loads(capsys.readouterr().out.splitlines()[0])
    assert row["aprs"]["kind"] == "position" and row["src"] == "N0CALL-9"

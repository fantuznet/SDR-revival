"""5-tone selective calling (sdrdsp/gadgets/selcall.py): ZVEI, CCIR, EEA, EIA. Synthetic only."""

import json
import wave

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.__main__ import main
from sdrdsp.gadgets import selcall

RATE = 22050


def call(tones, standard, rate=RATE, lead=0.3, scale=1.0, seed=1):
    audio = selcall.encode(tones, standard, rate, freq_scale=scale)
    pad = np.zeros(int(lead * rate))
    a = np.concatenate((pad, audio, pad))
    return a + np.random.default_rng(seed).standard_normal(a.size) * 0.01


@pytest.mark.parametrize("standard", selcall.STANDARDS)
def test_every_standard_round_trips_and_names_itself(standard):
    (got,) = selcall.decode_audio(call("13579", standard), RATE)
    assert got["tones"] == "13579" and got["address"] == "13579"
    # Digits 0-9 sound the same in the ZVEI variants, and in CCIR and EEA
    # apart from the tone length: those come back under the family's first name.
    assert got["protocol"] == selcall.FAMILY_NAME.get(standard, standard)
    assert got["time"] == pytest.approx(0.3, abs=0.03)


def test_a_repeated_digit_is_sent_as_the_repeat_tone_and_read_back():
    assert selcall.tones_for("12245") == "12E45"
    (got,) = selcall.decode_audio(call("12245", "CCIR"), RATE)
    assert got["tones"] == "12E45" and got["address"] == "12245"


def test_letters_of_the_named_standard():
    (got,) = selcall.decode_audio(call("1A2F3", "ZVEI3"), RATE, standards=["ZVEI3"])
    assert got["tones"] == "1A2F3" and got["protocol"] == "ZVEI3"


def test_ccir_and_eea_told_apart_by_tone_length():
    ccir = selcall.decode_audio(call("24680", "CCIR"), RATE)
    eea = selcall.decode_audio(call("24680", "EEA"), RATE)
    assert [c["protocol"] for c in ccir + eea] == ["CCIR", "EEA"]


def test_noise_an_oscillator_error_and_two_calls():
    a = call("54321", "ZVEI1", scale=1.012)  # 1.2 % off, a cheap radio
    a = a + np.random.default_rng(3).standard_normal(a.size) * 0.25
    (got,) = selcall.decode_audio(a, RATE)
    assert got["tones"] == "54321"
    two = np.concatenate((call("11111", "ZVEI1"), call("22222", "ZVEI1")))
    assert [g["tones"] for g in selcall.decode_audio(two, RATE)] == ["1E1E1", "2E2E2"]


def test_noise_and_a_steady_tone_are_not_calls():
    noise = np.random.default_rng(4).standard_normal(RATE * 5) * 0.4
    assert selcall.decode_audio(noise, RATE) == []
    t = np.arange(RATE * 2) / RATE
    assert selcall.decode_audio(np.sin(2 * np.pi * 1060 * t), RATE) == []  # one long tone


def test_bad_input_is_refused():
    with pytest.raises(selcall.GadgetError):
        selcall.encode("12G45", "ZVEI1")
    with pytest.raises(selcall.GadgetError):
        selcall.encode("1" * (selcall.MAX_TONES + 1), "ZVEI1")
    with pytest.raises(selcall.GadgetError):
        selcall.decode_audio(np.zeros(100), RATE, standards=["NOPE"])


def test_files_in_blocks_wav_and_sigmf(tmp_path, monkeypatch):
    calls = ["12345", "67890", "13579", "24680"]
    audio = np.concatenate([call(c, "ZVEI1", lead=0.7) for c in calls])
    path = tmp_path / "s.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes((audio * 15000).astype("<i2").tobytes())
    monkeypatch.setattr(selcall, "BLOCK_S", 2.0)  # calls across block edges
    res = selcall.decode_file(str(path))
    assert [c["tones"] for c in res["calls"]] == calls and res["truncated"] is False
    phase = 2 * np.pi * 3000 * np.cumsum(audio) / RATE
    sigmf_io.write_samples(tmp_path / "n", np.exp(1j * phase).astype(np.complex64), RATE, 466e6)
    res = selcall.decode_file(str(tmp_path / "n.sigmf-meta"))
    assert [c["tones"] for c in res["calls"]] == calls


def test_cli_send_and_decode(tmp_path, capsys):
    from sdrdsp.gadgets import cli

    assert cli.SELCALL_STANDARDS == selcall.STANDARDS
    out = tmp_path / "call.wav"
    main(["gadget", "selcall", "send", "12245", "--standard", "CCIR", "--out", str(out)])
    assert out.exists()
    main(["gadget", "selcall", "decode", str(out)])
    text = capsys.readouterr().out
    assert "CCIR" in text and "12245" in text and "12E45" in text
    main(["gadget", "selcall", "decode", str(out), "--json"])
    row = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert row["address"] == "12245" and row["protocol"] == "CCIR"

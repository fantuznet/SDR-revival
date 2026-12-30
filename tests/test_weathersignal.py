"""Made-up signals of weather satellites: what they are made of, and that they are files
a decoder can read. SatDump itself reads them in `sdrbox weathersats test`."""

import json
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp import weathersignal as ws

ROOT = Path(__file__).resolve().parent.parent


def test_the_bytes_every_frame_is_mixed_with():
    # CCSDS 131.0-B, section 10: the sequence begins 1111 1111 0100 1000 0000 1110 1100 0000.
    assert ws.scramble()[:8].tobytes().hex() == "ff480ec09a0d70bc"
    bits = np.unpackbits(ws.scramble())
    assert len(bits) == 2040 and bits.sum() == 1024  # 2040 = 8 * 255: one more 1 than 0, 8 times


def test_the_check_bytes_make_a_code_word():
    """All 32 roots of the polynomial give zero, and a changed byte does not."""
    exp, log, _dual, plain = ws._tables()
    rng = np.random.default_rng(1)
    data = rng.integers(0, 256, 223, dtype=np.uint8).tobytes()
    word = np.frombuffer(data + ws.check_bytes(data), np.uint8)

    def left_over(w):
        out = []
        for i in range(32):
            root, value = (11 * (112 + i)) % 255, 0
            for c in plain[w]:
                value = (int(exp[log[value] + root]) if value else 0) ^ int(c)
            out.append(value)
        return out

    assert left_over(word) == [0] * 32
    wrong = word.copy()
    wrong[100] ^= 1
    assert any(left_over(wrong))
    assert ws.check_bytes(bytes(223)) == bytes(32)


@pytest.mark.parametrize(("codewords", "size"), [(4, 1024), (5, 1279), (0, 1024)])
def test_a_frame(codewords, size):
    one = ws.frame(3, codewords)
    assert len(one) == size and one[:4] == ws.ASM
    body = np.frombuffer(one[4:], np.uint8)
    plain = body ^ np.resize(ws.scramble(), len(body))
    assert plain[:6].tobytes() == bytes((0x40, 0x3F, 0, 0, 3, 0))


def test_the_convolutional_code():
    one = np.zeros(12, np.uint8)
    one[0] = 1
    out = ws.encode(one, "1/2")
    assert out[0::2][:7].tolist() == [1, 1, 1, 1, 0, 0, 1]  # 171 octal
    assert out[1::2][:7].tolist() == [1, 0, 1, 1, 0, 1, 1]  # 133 octal
    assert len(ws.encode(one, "3/4")) == 16  # 4 bits for every 3


@pytest.mark.parametrize("kind", list(ws.KINDS))
def test_a_signal_has_its_width_and_strength(kind, tmp_path):
    k = ws.KINDS[kind]
    meta = ws.write(kind, tmp_path / "x", seconds=0.02, snr=20)
    info = sigmf_io.read_meta(str(meta))
    assert (info["frequency"], info["sample_rate"]) == (k.freq, k.sample_rate)
    x = np.fromfile(info["data"], "<i2").astype(float)
    x = x[::2] + 1j * x[1::2]
    assert len(x) == round(0.02 * k.sample_rate)
    size = 1024
    power = np.abs(np.fft.fftshift(np.fft.fft(x[: len(x) // size * size].reshape(-1, size)), 1))
    power = np.mean(power**2, 0)
    f = np.abs(np.arange(size) - size / 2) * k.sample_rate / size
    wide = 2 * k.baud if k.mode == "pm" else k.baud
    # A split-phase signal has its two humps beside the middle.
    low, high = (0.3, 0.45) if k.mode == "pm" else (0, 0.2)
    inside, outside = power[(f >= low * wide) & (f < high * wide)], power[f > 1.2 * wide]
    if len(outside) > 20:
        # Energy a symbol over the noise density is the density ratio in the middle.
        assert 14 < 10 * np.log10(np.median(inside) / np.median(outside)) < 23
    with pytest.raises(FileExistsError):
        ws.write(kind, tmp_path / "x", seconds=0.02)


def test_the_doppler_shift(tmp_path):
    meta = ws.write("hrpt", tmp_path / "x", seconds=0.05, snr=30, offset=36e3, slope=-1e5)
    x = np.fromfile(sigmf_io.read_meta(str(meta))["data"], "<i2").astype(float)
    x = x[::2] + 1j * x[1::2]
    n = 1 << 16  # 6.5 ms: the carrier of HRPT stands out
    for first, want in ((0, 36e3), (len(x) - n, 36e3 - 1e5 * 0.047)):
        top = np.argmax(np.abs(np.fft.fft(x[first : first + n] * np.hanning(n))))
        got = (top if top < n / 2 else top - n) * 10e6 / n
        assert got == pytest.approx(want, abs=600)


@pytest.mark.parametrize(
    "more",
    [{"seconds": 0}, {"seconds": 61}, {"rate": 1e6}, {"rate": 41e6}, {"rate": 20e6, "seconds": 60}],
)
def test_what_cannot_be_made(more, tmp_path):
    with pytest.raises(ValueError):
        ws.write("metop", tmp_path / "x", **more)
    assert not list(tmp_path.iterdir())


def test_the_sound_of_apt(tmp_path):
    path = ws.write_apt(tmp_path / "x", seconds=5)
    with wave.open(str(path)) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (20800, 1, 5 * 20800)
        x = np.frombuffer(w.readframes(-1), "<i2").astype(float)
    assert abs(np.argmax(np.abs(np.fft.rfft(x))) / 5 - 2400) < 1  # the tone that carries it
    with pytest.raises(ValueError):
        ws.write_apt(tmp_path / "y", seconds=0)


def test_the_command(tmp_path):
    argv = [sys.executable, "-m", "sdrdsp", "weathersignal"]
    out = subprocess.run(
        [*argv, "lrit", str(tmp_path / "a"), "--seconds", "0.05"],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    doc = json.loads(Path(out.stdout.strip()).read_text())
    assert "made-up" in doc["global"]["core:description"]
    out = subprocess.run(
        [*argv, "metop", str(tmp_path / "b"), "--rate", "1M"],
        cwd=ROOT, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert out.returncode and "sample rate" in out.stderr

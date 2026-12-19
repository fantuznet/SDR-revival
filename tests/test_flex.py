"""FLEX 1600 (sdrdsp/gadgets/flex.py): made and read here, checked against multimon-ng."""

import json
import shutil
import subprocess

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.__main__ import main
from sdrdsp.gadgets import flex
from sdrdsp.gadgets.common import fm_demod, lowpass, mix

PAGES = [
    {"capcode": 1234567, "kind": "alpha", "text": "FIRE ALARM building 4"},
    {"capcode": 200, "kind": "numeric", "text": "0123 456-789"},
    {"capcode": 1933312, "kind": "tone", "text": ""},
]


def iq_for(pages=PAGES, lead=0.2, noise=0.0, seed=1, **kw):
    iq = flex.page_iq(pages, **kw)
    pad = np.zeros(int(lead * 48000), np.complex64)
    x = np.concatenate((pad, iq, pad))
    if noise:
        rng = np.random.default_rng(seed)
        x = x + (rng.standard_normal(x.size) + 1j * rng.standard_normal(x.size)) * noise
    return x.astype(np.complex64)


def test_bch_words_check_and_two_bit_repair():
    for data in (0, 1, 0x1FFFFF, 0x0ABCDE, 0x8000 + 1234567):
        w = flex.bch_word(data)
        assert flex.fix_word(w) == (data, 0)
        assert bin(w).count("1") % 2 == 0  # even parity over all 32 bits
        for flips in ((3,), (0, 30), (7, 31)):
            bad = w
            for b in flips:
                bad ^= 1 << b
            assert flex.fix_word(bad) == (data, len(flips))
    assert flex.fix_word(flex.bch_word(5) ^ 0b111)[0] is None  # three wrong: refused


def test_checksum_nibbles():
    for v in (0, 0x12345 << 4, 0x1FFFF0):
        w = flex.with_checksum(v)
        nib = sum((w >> s) & 0xF for s in (0, 4, 8, 12, 16)) + ((w >> 20) & 1)
        assert nib & 0xF == 0xF and w >> 4 == v >> 4


def test_frame_round_trip_every_kind():
    got = flex.decode_auto(iq_for(), 48000)
    assert [(p["capcode"], p["kind"], p["text"]) for p in got] == [
        (1234567, "alpha", "FIRE ALARM building 4"),
        (200, "numeric", "0123 456-789"),
        (1933312, "tone", ""),
    ]
    first = got[0]
    assert first["protocol"] == "FLEX1600" and first["levels"] == 2 and first["phase"] == "A"
    assert (first["cycle"], first["frame"]) == (0, 0) and first["fragment"] == "K"
    assert first["errors"] == 0 and first["bad"] == 0
    # The frame starts after the lead and page_iq's 160 extra bits of bit sync.
    assert first["time"] == pytest.approx(0.2 + 160 / 1600, abs=0.01)


def test_cycle_frame_and_inverted_signal():
    iq = iq_for(cycle=7, frame=99)
    (p, *_) = flex.decode_auto(np.conj(iq), 48000)  # FM the other way round
    assert (p["cycle"], p["frame"], p["text"]) == (7, 99, "FIRE ALARM building 4")


def test_noise_and_offset_and_a_slow_clock():
    iq = iq_for(noise=0.45, seed=4)
    t = np.arange(iq.size) / 48000
    iq = (iq * np.exp(2j * np.pi * 2500 * t)).astype(np.complex64)  # 2.5 kHz off
    got = flex.decode_auto(iq, 48000)
    assert [p["text"] for p in got][:2] == ["FIRE ALARM building 4", "0123 456-789"]
    slow = flex.decode_auto(iq_for(baud=1597.0), 48000)  # 0.2 % slow transmitter
    assert len(slow) == 3


def test_a_damaged_word_costs_only_its_page():
    words = flex.frame_words(PAGES)
    words[flex.message_start(PAGES) + 1] ^= 0b10101  # three wrong bits in the alpha text
    got = flex.decode_words(words)
    alpha = next(p for p in got if p["kind"] == "alpha")
    assert alpha["bad"] == 1 and "?" in alpha["text"]
    assert [p["text"] for p in got if p["kind"] != "alpha"] == ["0123 456-789", ""]


def test_noise_alone_and_bad_requests():
    rng = np.random.default_rng(2)
    noise = (rng.standard_normal(48000 * 6) + 1j * rng.standard_normal(48000 * 6)).astype(
        np.complex64
    )
    assert flex.decode_auto(noise, 48000) == []
    with pytest.raises(flex.GadgetError, match="capcode"):
        flex.frame_words([{"capcode": 0, "kind": "alpha", "text": "x"}])
    with pytest.raises(flex.GadgetError, match="capcode"):
        flex.frame_words([{"capcode": 1933313, "kind": "alpha", "text": "x"}])
    with pytest.raises(flex.GadgetError, match="fit one frame"):
        flex.frame_words([{"capcode": 5, "kind": "alpha", "text": "x" * 400}])
    with pytest.raises(flex.GadgetError, match="digits"):
        flex.frame_words([{"capcode": 5, "kind": "numeric", "text": "12a"}])


def test_file_in_blocks_and_cli(tmp_path, capsys, monkeypatch):
    frames = [flex.page_iq([{"capcode": 100 + i, "kind": "alpha", "text": f"msg {i}"}],
                           frame=i) for i in range(4)]  # fmt: skip
    iq = np.concatenate(frames)
    sigmf_io.write_samples(tmp_path / "f", iq, 48000, 929.6125e6)
    monkeypatch.setattr(flex, "BLOCK_S", 5.0)
    res = flex.decode_file(tmp_path / "f.sigmf-meta")
    assert [p["text"] for p in res["pages"]] == [f"msg {i}" for i in range(4)]
    assert [p["frame"] for p in res["pages"]] == [0, 1, 2, 3]
    out = tmp_path / "s"
    main(["gadget", "flex", "send", "--capcode", "1234", "--text", "TEST 1", "--out", str(out),
          "--freq", "929.6125M"])  # fmt: skip
    main(["gadget", "flex", "decode", f"{out}.sigmf-meta"])
    text = capsys.readouterr().out
    assert "FLEX1600" in text and "1234" in text and "TEST 1" in text
    main(["gadget", "flex", "decode", f"{out}.sigmf-meta", "--json"])
    row = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert row["capcode"] == 1234 and row["text"] == "TEST 1"


@pytest.mark.skipif(not shutil.which("multimon-ng"), reason="multimon-ng not installed")
def test_multimon_ng_reads_our_frames():
    """The independent check: multimon-ng decodes what flex.py sends."""
    iq = iq_for(lead=0.5)
    y = lowpass(mix(iq, 48000, 0.0), 48000, 25e3)
    audio = fm_demod(y) * 48000 / flex.DEVIATION  # +-1 at full deviation
    idx = np.arange(0, audio.size, 48000 / 22050).astype(int)
    pcm = (np.clip(audio[idx], -1, 1) * 16000).astype("<i2").tobytes()
    out = subprocess.run(
        ["multimon-ng", "-q", "-t", "raw", "-a", "FLEX", "-"],
        input=pcm,
        capture_output=True,
        timeout=60,
        check=False,
    ).stdout.decode(errors="replace")
    assert "1234567" in out and "FIRE ALARM building 4" in out, out
    assert "0123 456-789".replace(" ", "") in out.replace(" ", ""), out
    assert "1933312" in out, out

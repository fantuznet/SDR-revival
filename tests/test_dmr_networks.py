"""DMR channels in depth and wideband scans, on made-up signals.

The generator's random speech, data and addresses must never reappear in a
result. DSDcc, an independent decoder, checks the generator and the decoder
in CI (scripts/ci/dmr-reference.sh); those tests skip where it is missing.
"""

import json
import os
import re
import shutil
import subprocess
import tokenize
from collections import Counter
from io import BytesIO, StringIO
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import __main__, panel, sigmf_io
from sdrdsp.dmr import coding, decoder, demo, link, networks, receiver, synth
from sdrdsp.inventions import dmr_monitor, live, trunk_id
from sdrdsp.tetra import synth as tetra_synth

ROOT = Path(__file__).resolve().parents[1]
HOME = link.SystemCode(1, 31, 5)


def _bits(text):
    return np.array([int(c) for c in text], np.uint8)


def _noisy(ch, seconds=2.0, snr=25.0, rate=48_000, seed=1):
    return synth.scene([ch], ch.freq_hz, rate, seconds, snr, seed)


# --- channel coding --------------------------------------------------------


def test_block_codes_against_published_words():
    # Slot types and embedded signalling as printed in other implementations.
    assert [receiver._golay(i) for i in range(256)] == [
        coding.bits_int(coding.GOLAY.encode(i)) for i in range(256)
    ]
    assert coding.bits_int(coding.GOLAY.encode(0x79)) == 0x79D1E
    assert coding.bits_int(coding.QR.encode(1)) == 0x0273
    for code, fixes in ((coding.GOLAY, 3), (coding.QR, 2), (coding.TACT, 1)):
        r = np.random.default_rng(fixes)
        for value in range(0, 1 << 4, 3):
            word = 2.0 * code.encode(value) - 1
            word[r.choice(len(word), fixes, replace=False)] *= -1
            assert [int(v[0]) for v in code.decode(word[None])] == [value, fixes]


def test_link_control_from_on_air_examples():
    """Two Short LCs and one embedded LC published with other open decoders."""
    idle = coding.short_lc_decode(
        _bits("00000000000010010000000000000011000000110011000010011001101000000000")
    )
    assert idle is not None and link.parse_short_lc(idle)["opcode"] == 1
    other = coding.short_lc_decode(
        _bits("00110000001110010011000000110000010101011010111111110101011010101001")
    )
    assert other is not None
    lc = coding.embedded_lc_decode(
        _bits(
            "00001010000000000000001100001010000101110000101000000110000001010000"
            "110000010001001000100000000000000101001000100011111100111010"
        )
    )
    assert lc is not None and link.parse_lc(lc) == {"privacy": False, "fid": 0}


def test_block_product_code_repairs_and_refuses():
    r = np.random.default_rng(2)
    info = r.integers(0, 2, (400, 96)).astype(np.uint8)
    sent = np.array([coding.bptc_encode(row) for row in info])
    for row in sent:
        row[r.choice(196, 3, replace=False)] ^= 1
    got, clean = coding.bptc_decode(sent)
    assert clean.all() and (got == info).all()
    assert not coding.bptc_decode(r.integers(0, 2, (2000, 196)))[1].any()


def test_checksums_catch_a_wrong_mask():
    info = np.random.default_rng(3).integers(0, 2, 80).astype(np.uint8)
    block = np.concatenate([info, coding.crc16(info, "csbk")])
    assert coding.crc16_ok(block, "csbk") and not coding.crc16_ok(block, "pi")
    lc = info[:72]
    block = np.concatenate([lc, coding.rs_parity(lc, "header")])
    assert coding.rs_ok(block, "header") and not coding.rs_ok(block, "terminator")
    info = info[:28]
    assert (coding.short_lc_decode(coding.short_lc_encode(info)) == info).all()


# --- what the parsers keep -------------------------------------------------


def test_parsers_drop_addresses():
    """Changing every address bit changes nothing in the parsed result."""
    r = np.random.default_rng(4)
    for _ in range(50):
        block = r.integers(0, 2, 96).astype(np.uint8)
        for parse, private in (
            (link.parse_pi, range(16, 80)),
            (link.parse_lc, range(24, 72)),
            (link.parse_csbk, [*range(16, 40), *range(54, 80)]),
            (link.parse_short_lc, range(18, 28)),
        ):
            flipped = block.copy()
            flipped[list(private)] ^= 1
            assert parse(block) == parse(flipped)
        alias = block.copy()
        alias[2:8] = coding.int_bits(4, 6)  # talker alias
        assert link.parse_lc(alias) is None


def test_result_does_not_depend_on_who_talks():
    """Other addresses, speech and data in the same calls: the same answer."""
    ch = synth.Channel(colour=2, slots=("encrypted", "data"), system=HOME, fid=0x10)
    results = [decoder.decode(synth.baseband(ch, 2.0, seed), synth.BASE_RATE) for seed in (1, 2, 3)]
    for got in results:
        assert abs(got.pop("offset_hz")) < 10
    assert results[0] == results[1] == results[2]


def test_system_code_sizes():
    for model in range(4):
        code = link.SystemCode(model, 1, 2)
        assert link.SystemCode.parse(code.bits()) == code
    assert HOME.describe() == {"model": "small", "net": 31, "site": 5}
    with pytest.raises(ValueError, match="NET 0-127"):
        link.SystemCode(1, 128, 0)


def test_no_decryption_voice_or_address_code_in_the_package():
    names = {
        token.string.lower()
        for path in (ROOT / "sdrdsp" / "dmr").glob("*.py")
        for token in tokenize.generate_tokens(StringIO(path.read_text()).readline)
        if token.type == tokenize.NAME
    }
    banned = r"decrypt|decipher|rc4|keystream|ambe|vocoder|talk_?group|_id$|^(dst|src|alias|keys|key_)|_key"
    assert len(names) > 300 and not [n for n in names if re.search(banned, n)]


# --- one channel -----------------------------------------------------------


@pytest.mark.parametrize("snr", [25, 9])
def test_repeater_with_one_encrypted_call(snr):
    ch = synth.Channel(colour=9, slots=("encrypted", "idle"), fid=0x10)
    got = decoder.decode(_noisy(ch, 3.0, snr), 48_000)
    assert got["mode"] == "repeater" and got["type"] == "conventional"
    assert got["colour_code"] == 9 and got["system"] is None
    assert got["makers"] == ["Motorola"] and got["algorithms"] == ["0x21"]
    one, two = got["slots"]
    assert (one["slot"], one["encryption"]) == ("1", "encrypted")
    assert (two["slot"], two["encryption"]) == ("2", None)
    assert one["traffic_share"] > 0.8 and two["traffic_share"] == 0
    assert got["encryption"] == "encrypted" and got["readable_share"] > 0.95


def test_both_slots_talk_at_once():
    ch = synth.Channel(colour=3, slots=("voice", "encrypted"))
    got = decoder.decode(_noisy(ch, 3.0), 48_000)
    assert [s["encryption"] for s in got["slots"]] == ["clear", "encrypted"]
    assert got["encryption"] == "mixed" and got["failed_checks"] == 0


@pytest.mark.parametrize("control", [True, False])
def test_tier3_identity(control):
    slots = ("control", "idle") if control else ("data", "idle")
    ch = synth.Channel(colour=0, slots=slots, system=link.SystemCode(2, 11, 200))
    got = decoder.decode(_noisy(ch), 48_000)
    assert got["type"] == "tier3" and got["control_channel"] is control
    assert got["system"] == {"model": "large", "net": 11, "site": 200}
    assert got["colour_code"] == 0
    assert got["slots"][0]["traffic_share"] > 0.5 or control


@pytest.mark.parametrize("mode", ["mobile", "direct-1", "direct-2"])
def test_radio_without_a_repeater(mode):
    ch = synth.Channel(colour=5, slots=("voice", "idle"), mode=mode)
    got = decoder.decode(_noisy(ch), 48_000)
    assert got["mode"] == mode and got["type"] == "simplex" and got["colour_code"] == 5
    assert len(got["slots"]) == 1 and got["encryption"] == "clear"
    # The single-channel check agrees, although no base station sync exists.
    got = receiver.analyse(_noisy(ch), 48_000, ch.freq_hz, "synthetic")
    assert got["dmr"] and got["sync_count"] == 0 and "without a repeater" in got["note"]


def test_mistuned_drifting_and_low_rate():
    ch = synth.Channel(colour=11, slots=("idle", "voice"))
    x = _noisy(ch, 3.0, 20)
    at = np.arange(777.4, len(x) - 1, 2 * 1.00005)  # 24 kS/s from a clock 50 ppm off
    x = np.interp(at, np.arange(len(x)), x.real) + 1j * np.interp(at, np.arange(len(x)), x.imag)
    x *= np.exp(2j * np.pi * 900 / 24_000 * np.arange(len(x)))
    got = decoder.decode(x, 24_000)
    assert got["colour_code"] == 11 and abs(got["offset_hz"] - 900) < 30
    assert [s["traffic_share"] > 0.5 for s in got["slots"]] == [False, True]


def test_recording_with_swapped_iq(tmp_path):
    ch = synth.Channel(438.6e6, 13, ("voice", "data"))
    x = np.conj(synth.scene([ch], 438.5e6, 512_000, 1.5))
    got = networks.survey(_write(tmp_path, x, 512_000, 438.5e6))["channels"]
    assert len(got) == 1 and got[0]["iq_swapped"] and got[0]["colour_code"] == 13
    assert abs(got[0]["frequency_hz"] - ch.freq_hz) < 60 and got[0]["encryption"] == "clear"
    assert not decoder.decode(_noisy(ch), 48_000)["iq_swapped"]


@pytest.mark.parametrize("gap", [0, np.exp(2j * np.pi * 648 / 48_000 * np.arange(48_000))])
def test_pause_in_the_middle_is_not_colour_code_zero(gap):
    x = _noisy(synth.Channel(colour=6, slots=("voice", "idle"), mode="direct-1"), 2.5)
    x[48_000:96_000] = gap  # a squelched recorder or a bare carrier
    got = decoder.decode(x, 48_000)
    assert got["colour_code"] == 6 and got["encryption"] == "clear"


def test_nothing_found_in_other_signals():
    r = np.random.default_rng(5)
    assert decoder.decode(r.normal(size=96_000) + 1j * r.normal(size=96_000), 48_000) is None
    for kind in ("analog", "p25", "dmr", "tetra"):  # this "dmr" has the shape but no sync
        x, rate = trunk_id.simulate(kind)
        assert decoder.decode(x, rate) is None, kind
    assert decoder.decode(np.zeros(48_000, np.complex64), 48_000) is None
    assert decoder.decode(np.zeros(10), 48_000) is None
    with pytest.raises(ValueError, match="limits"):
        decoder.decode(np.zeros(9_600), 9_600)


# --- wideband scan ---------------------------------------------------------


def _write(tmp_path, x, rate, centre, datatype="ci16_le"):
    return sigmf_io.write_samples(tmp_path / "band", x, rate, centre, datatype=datatype)


@pytest.mark.parametrize(
    ("rate", "seconds", "datatype"), [(1_024_000, 1.37, "ci8"), (2_400_000, 1.0, "cf32_le")]
)
def test_survey_finds_every_channel(tmp_path, rate, seconds, datatype):
    channels = [
        synth.Channel(438.2e6, 3, ("control", "voice"), system=HOME),
        synth.Channel(438.225e6, 3, ("voice", "idle"), system=HOME, level_db=-3),
        # Neighbours on a 12.5 kHz raster, 15 dB apart.
        synth.Channel(438.5e6, 7, ("voice", "idle")),
        synth.Channel(438.5125e6, 4, ("idle", "data"), level_db=-15),
        synth.Channel(438.7e6, 1, ("voice", "idle"), mode="mobile", level_db=-6),
    ]
    x = synth.scene(channels, 438.4e6, rate, seconds, 28)
    got = networks.survey(_write(tmp_path, x, rate, 438.4e6, datatype))
    assert got["dmr_channels"] == got["signals"] == got["examined"] == 5 and not got["capped"]
    for want, ch in zip(channels, got["channels"], strict=True):
        assert abs(ch["frequency_hz"] - want.freq_hz) < 60
        assert ch["colour_code"] == want.colour and ch["readable_share"] > 0.9
    (net,) = got["networks"]
    assert (net["model"], net["net"], net["sites"]) == ("small", 31, [5])
    assert len(net["channels"]) == 2 and len(net["control_channels"]) == 1


def test_survey_keeps_dmr_apart_from_everything_else(tmp_path):
    rate, n = 1_024_000, 1_024_000
    r = np.random.default_rng(6)
    t = np.arange(n) / rate
    x = 0.03 * (r.normal(size=n) + 1j * r.normal(size=n))
    assert networks.survey(_write(tmp_path, x, rate, 438e6))["signals"] == 0

    def fm(offset, tone, deviation):
        return np.exp(
            2j * np.pi * offset * t + 1j * deviation / tone * np.sin(2 * np.pi * tone * t)
        )

    x += fm(-300e3, 700, 2_500) + 2 * np.exp(2j * np.pi * 400e3 * t)  # speech channel, carrier
    x += 3 * fm(150e3, 3_000, 50_000)  # broadcast FM
    x += 0.5 * tetra_synth.scene([(tetra_synth.Cell(dl_hz=437.9e6), 0.0)], 438e6, rate, 1.0, 40)[:n]
    got = networks.survey(_write(tmp_path, x, rate, 438e6))
    assert got["signals"] and got["dmr_channels"] == 0 and got["networks"] == []
    assert got["note"].startswith("No DMR found")


def test_channel_under_the_spike_of_a_zero_if_radio(tmp_path):
    channels = [synth.Channel(438.8e6, 3), synth.Channel(438.8125e6, 4)]
    x = synth.scene(channels, 438.8e6, 1_024_000, 1.0) + 0.5 * np.exp(1j)
    got = networks.survey(_write(tmp_path, x, 1_024_000, 438.8e6, "cf32_le"))
    assert [c["colour_code"] for c in got["channels"]] == [3, 4]


def test_survey_budget_and_bad_input(tmp_path, monkeypatch):
    channels = [synth.Channel(438e6 + i * 25e3, i, level_db=-i) for i in range(5)]
    x = synth.scene(channels, 438.05e6, 256_000, 0.6)
    meta = _write(tmp_path, x, 256_000, 438.05e6)
    got = networks.survey(meta, 2)
    assert got["capped"] and got["signals"] == 5 and got["examined"] == 2
    assert [c["colour_code"] for c in got["channels"]] == [0, 1]  # the strongest two
    monkeypatch.setattr(networks, "MAX_SAMPLES", 128_000)
    assert networks.survey(meta)["seconds"] == 0.5
    for bad in (0, networks.MAX_CHANNELS + 1):
        with pytest.raises(ValueError, match="Choose 1 to 64"):
            networks.survey(meta, bad)
    with pytest.raises(ValueError, match=r"0\.1 s"):
        networks.survey(_write(tmp_path, x[:9_000], 256_000, 438e6))
    with pytest.raises(ValueError, match="safely"):
        networks.survey(tmp_path / "missing")
    with pytest.raises(ValueError, match="truncated"):
        networks._survey(BytesIO(bytes(100_000)), 100_000, 2, "ci8", 256_000, 438e6, 4)


def test_scene_limits():
    ch = synth.Channel()
    for kwargs, why in (
        ({"rate": 24_000}, "rate"),
        ({"rate": 20e6, "seconds": 5}, "too many"),
        ({"centre_hz": 438e6, "rate": 100_000}, "fit"),
    ):
        with pytest.raises(ValueError, match=why):
            synth.scene([ch], **{"centre_hz": ch.freq_hz, "rate": 48_000, **kwargs})
    for kwargs in ({"colour": 16}, {"mode": "x"}, {"slots": ("voice", "x")}):
        with pytest.raises(ValueError):
            synth.Channel(**kwargs)


# --- command line and panel ------------------------------------------------


def _json(capsys):
    return json.loads(capsys.readouterr().out)


def test_cli_and_panel(tmp_path, capsys):
    base = tmp_path / "made-up"
    args = ["--colour", "6", "--slot2", "encrypted", "--network", "tiny:300:7", "--rate", "96k"]
    __main__.main(["dmr", "synth", str(base), "--seconds", "1.5", *args])
    meta = _json(capsys)["recording"]
    __main__.main(["dmr", "networks", meta, "--max", "4"])
    got = _json(capsys)
    assert got["channels"][0]["encryption"] == "mixed"
    assert got["networks"][0]["net"] == 300 and got["networks"][0]["model"] == "tiny"
    assert panel.main(["dmr-networks", meta, "--max", "4"]) == 0
    assert _json(capsys) == got
    __main__.main(["dmr", "scan", meta])
    assert _json(capsys)["channel"]["system"] == {"model": "tiny", "net": 300, "site": 7}
    __main__.main(["dmr", "bands"])
    assert any(b["band"] == "amateur 70 cm" for b in _json(capsys)["bands"])
    for bad in (["synth", str(base), "--network", "small"], ["networks", meta, "--max", "0"]):
        with pytest.raises(SystemExit) as e:
            __main__.main(["dmr", *bad])
        assert e.value.code == 2 and "error" in _json(capsys)


def test_networks_self_test(capsys):
    __main__.main(["dmr", "demo", "--networks"])
    got = _json(capsys)
    assert got["ok"] and all(got["checks"].values()) and got["source"] == "synthetic"
    assert panel.main(["dmr-demo", "--networks"]) == 0
    assert _json(capsys) == got


def test_experiment_on_live_blocks(tmp_path):
    """A repeater that falls silent, in the blocks a radio delivers."""
    rate, centre = 1_024_000, 438.8e6
    busy = [
        synth.Channel(438.7e6, 7, ("voice", "encrypted"), system=HOME, fid=0x68),
        synth.Channel(439.0e6, 2, ("idle", "data"), level_db=-6),
    ]
    blocks = [(synth.scene(busy[:n], centre, rate, 1.0, 25), rate, centre) for n in (2, 1)]
    blocks.append((synth.scene([], centre, rate, 1.0, 25), rate, centre))
    out = []
    assert live.run_iq("dmr", dmr_monitor, iter(blocks), {"max": "8"}, emit=out.append) == 3
    assert [o["result"]["dmr_channels"] for o in out] == [2, 1, 0]
    first, second = out[0]["result"]["channels"]
    assert abs(first.pop("frequency_hz") - 438.7e6) < 60 and first.pop("level_db") > 10
    slots = first.pop("slots")
    assert first == {
        "type": "tier3",
        "colour_code": 7,
        "system": {"model": "small", "net": 31, "site": 5},
        "control_channel": False,
        "makers": ["Hytera"],
        "encryption": "mixed",
    }
    assert [(s["slot"], s["encryption"]) for s in slots] == [("1", "clear"), ("2", "encrypted")]
    assert all(s["voice_bursts"] > 10 and s["data_bursts"] == 0 for s in slots)
    assert second["slots"][1]["data_bursts"] > 10
    assert out[0]["result"]["networks"][0]["net"] == 31
    assert len(json.dumps(out[0])) < 2_000  # every block goes into the message store

    # Unlike the panel's reader, an experiment may run in a linked folder (/tmp on some systems).
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    meta = _write(tmp_path / "link", *blocks[0])
    assert dmr_monitor.run(str(meta), {})["dmr_channels"] == 2
    assert dmr_monitor.demo()["ok"]
    for bad in ("lots", "0", "65"):
        with pytest.raises(ValueError, match=r"1 to 64|1-64"):
            dmr_monitor.run(str(meta), {"max": bad})


def test_failed_self_test_exits_nonzero(monkeypatch):
    monkeypatch.setattr(demo, "networks_demo", lambda: {"ok": False})
    with pytest.raises(SystemExit) as e:
        __main__.main(["dmr", "demo", "--networks"])
    assert e.value.code == 1


# --- agreement with DSDcc --------------------------------------------------

DSDCC = shutil.which("dsdccx")
SAMPLE = os.environ.get("DMR_SAMPLE")  # samples/dmr_it_8.dis from DSDcc's source


def _dsdcc(path, tmp_path):
    """What DSDcc sees per slot: {(colour code, burst kind)}. The rest of its log is ignored."""
    log = tmp_path / "dsdcc.txt"
    subprocess.run(
        [DSDCC, "-i", str(path), "-fr", "-n", "-T3", "-o", str(tmp_path / "audio.raw"),
         "-M", str(log), "-L", str(tmp_path / "dsdcc.log")],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=False,
    )  # fmt: skip
    seen = re.findall(r"S1: .(\d\d) (\w{3}).*?S2: .(\d\d) (\w{3})", log.read_text())
    assert len(seen) > 20
    count = Counter((i, int(m[2 * i]), m[2 * i + 1]) for m in seen for i in (0, 1))
    # One stray line can precede the first full pair of slots.
    return [
        {(c, kind) for (i, c, kind), n in count.items() if i == slot and n > 1} for slot in (0, 1)
    ]


@pytest.mark.skipif(DSDCC is None, reason="DSDcc (dsdccx) not installed")
@pytest.mark.parametrize(
    ("slots", "expected"),
    [
        (("idle", "voice"), [{"IDL"}, {"VOX", "IDL"}]),
        (("encrypted", "idle"), [{"VOX", "IDL"}, {"IDL"}]),
        (("control", "data"), [{"CSB"}, {"DAH", "D12", "IDL"}]),
    ],
)
def test_dsdcc_reads_our_signal(tmp_path, slots, expected):
    ch = synth.Channel(colour=7, slots=slots, system=HOME if "control" in slots else None)
    iq = synth.baseband(ch, 8.0)
    hz = np.angle(iq[1:] * iq[:-1].conj()) * (synth.BASE_RATE / (2 * np.pi))
    path = tmp_path / "ours.dis"
    (hz * 5).astype("<i2").tofile(path)
    seen = _dsdcc(path, tmp_path)
    assert {colour for slot in seen for colour, _ in slot} == {7}
    for kinds, want in zip(seen, expected, strict=True):
        assert want <= {kind for _, kind in kinds}


@pytest.mark.skipif(DSDCC is None or not SAMPLE, reason="needs DSDcc and its DMR sample")
def test_we_agree_with_dsdcc_on_a_real_repeater(tmp_path):
    """A public off-air sample: discriminator audio at 48 kS/s, turned back into FM."""
    one, two = _dsdcc(SAMPLE, tmp_path)
    assert one == {(4, "IDL")} and (4, "VOX") in two
    hz = np.fromfile(SAMPLE, "<i2") * (1944 / 13_000)
    iq = np.exp(2j * np.pi / 48_000 * np.cumsum(hz))
    for start in range(0, 20, 4):
        got = decoder.decode(iq[start * 48_000 :], 48_000)
        assert got["mode"] == "repeater" and got["colour_code"] == 4
        first, second = got["slots"]
        assert set(first["bursts"]) == {"idle"} and second["bursts"]["voice"] > 40
        assert got["encryption"] == "clear" and got["readable_share"] == 1

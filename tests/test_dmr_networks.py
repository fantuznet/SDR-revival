"""DMR channels in depth and wideband scans, on made-up signals.

The generator's random speech, data and addresses must never reappear in a
result. Two independent decoders check the generator and the decoder in CI:
DSDcc (scripts/ci/dmr-reference.sh) and dsd-fme for what a control channel says
(scripts/ci/dmr-control-reference.sh). Those tests skip where one is missing.
"""

import json
import os
import re
import shutil
import subprocess
import tokenize
import wave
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


def test_the_gated_coverage_view_reads_one_source_address():
    """The one exception to the rule above: the gated coverage view reads the
    transmitting radio's ID back from a clear voice LC. The network parsers never
    call source_address, so a plain watch still reads no address (see above)."""
    lc = np.zeros(72, np.uint8)
    lc[48:72] = coding.int_bits(0xABCDEF, 24)  # the source radio of a group call
    assert link.source_address(lc) == 0xABCDEF
    individual = lc.copy()
    individual[2:8] = coding.int_bits(3, 6)
    assert link.source_address(individual) == 0xABCDEF
    alias = lc.copy()
    alias[2:8] = coding.int_bits(4, 6)  # a talker-alias LC carries no call source
    assert link.source_address(alias) is None
    assert link.source_address(lc[:40]) is None  # too short to hold a source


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


# --- announcements and vendor systems --------------------------------------

# Control blocks received off the air, from the tests of ok-dmrlib and SDRTrunk.
ADJACENT_SITE = _bits(
    "101010000000000000110110100000001001011011010000"
    "000001111100000000000000110011101001101100111001"
)
CAPACITY_PLUS = ("BE10E1000000000000004E15", "BA10E13B61115100000046BE")


def _fields(*pairs):
    """Bits from (value, width) pairs, as a table in the standard lists them."""
    return np.concatenate([coding.int_bits(value, n) for value, n in pairs])


def test_neighbour_site_received_off_the_air():
    assert coding.crc16_ok(ADJACENT_SITE, "csbk")
    got = link.parse_csbk(ADJACENT_SITE)
    assert got["kind"] == "announcement"
    assert got["system"].describe() == {"model": "huge", "net": 1, "site": 1}
    assert got["neighbour"] == link.Neighbour(link.SystemCode(3, 1, 4), 206, True)


def test_vendor_systems_received_off_the_air():
    """The neighbour block names Capacity Plus. The third kind is not in the list of names."""
    names = []
    for text in CAPACITY_PLUS:
        block = np.unpackbits(np.frombuffer(bytes.fromhex(text), np.uint8))
        assert coding.crc16_ok(block, "csbk")
        names.append(link.parse_csbk(block)["trunking"])
    assert names == ["Capacity Plus", None]


def test_neighbours_without_a_channel_number_and_other_announcements():
    own = coding.bits_int(HOME.bits())

    def block(kind, first, second):
        info = _fields(
            (0b10, 2), (40, 6), (0, 8), (kind, 5), (first, 14), (1, 1), (0, 4), (own, 14), (0, 2), (second, 24)
        )  # fmt: skip
        return link.parse_csbk(np.concatenate([info, coding.crc16(info, "csbk")]))

    # Without a channel number, or with one that follows in a second block.
    code = coding.bits_int(link.SystemCode(1, 31, 6).bits())
    assert block(6, code, 0)["neighbour"] == link.Neighbour(link.SystemCode(1, 31, 6), None, None)
    assert block(2, code, 0x800FFF)["neighbour"].channel is None
    assert block(2, code, 0x800FFF)["neighbour"].online is False
    # Timers, the clock, mass registration (it holds an address), site parameters:
    # nothing is kept but whose block it is.
    for kind in (1, 3, 4, 7, 8, 31):
        assert set(block(kind, 0x2AAA, 0xABCDEF)) == {"kind", "fid", "system", "trunking"}
    # The site's own control channels: colour codes 3 and 7, the second one withdrawn.
    got = block(0, (3 << 4 | 7) << 2 | 0b01, 12 << 12 | 13)["control_channels"]
    assert got == [link.ControlChannel(12, 3, True), link.ControlChannel(13, 7, False)]
    assert block(0, 0, 0xFFF000)["control_channels"] == []  # neither is a number


def test_frequencies_that_come_with_a_grant_or_a_neighbour():
    """0xFFF in the first block: number and frequency are in the second one."""
    six = link.SystemCode(1, 31, 6)
    ch = synth.Channel(
        colour=3, slots=("control", "idle"), system=HOME, neighbours=((six, link.FOLLOWS),),
        absolute=((77, 438_712_500),), own_control=(link.ControlChannel(12, 3, True),),
    )  # fmt: skip
    got = decoder.decode(_noisy(ch, 3.0), 48_000)
    assert got["failed_checks"] == 0
    (near,) = got["neighbours"]
    assert near["site"] == 6 and near["channel"] is None  # it said so, and nothing followed
    (granted,) = got["granted"]
    assert granted["channel"] == 77 and granted["frequency_hz"] == 438_712_500
    assert granted["times"] == len(got["grant_times"]) > 5
    assert got["own_control_channels"] == [{"channel": 12, "colour_code": 3, "active": True}]

    r = decoder._Reading()
    r.neighbours[HOME, six] = link.Neighbour(six, None, True)
    first = {"system": HOME, "neighbour": r.neighbours[HOME, six]}
    decoder._note_channel((206, 438_212_500, 430_612_500), (first, 1.0), r)
    assert decoder._layout(HOME, r)["neighbours"][0]["channel"] == 206
    assert decoder._layout(HOME, r)["channel_plan"][0]["frequency_hz"] == 438_212_500


def test_when_channels_are_handed_out_and_when_slots_are_in_use():
    control = synth.Channel(
        colour=3, slots=("control", "idle"), system=HOME, grants_at=((0.6, 206, 2), (1.8, 206, 1))
    )
    got = decoder.decode(_noisy(control, 3.0), 48_000)
    assert [(n, slot) for _, n, slot in got["grant_times"]] == [(206, 2)] * 2 + [(206, 1)] * 2
    assert [round(t) for t, _, _ in got["grant_times"]] == [1, 1, 2, 2]

    traffic = synth.Channel(
        colour=3, slots=("idle", "idle"), system=HOME, calls_at=((2, 0.8, 1.6), (1, 2.0, 2.6))
    )
    got = decoder.decode(_noisy(traffic, 3.0), 48_000)
    one, two = got["slots"]
    ((a, b),), ((c, d),) = one["in_use"], two["in_use"]
    assert abs(a - 2.0) < 0.1 and 2.4 < b < 3.0 and abs(c - 0.8) < 0.1 and 1.4 < d < 1.9
    # A repeater outside a trunked network: when people talk there is not told.
    other = synth.Channel(colour=3, slots=("idle", "idle"), calls_at=((1, 0.5, 1.5),))
    assert all("in_use" not in s for s in decoder.decode(_noisy(other, 2.0), 48_000)["slots"])
    assert decoder._stretches([0.0, 0.06, 0.5, 0.56, 0.62]) == [[0.0, 0.09], [0.5, 0.65]]
    assert len(decoder._stretches(list(range(1000)))) == decoder.MAX_TIMES


def test_channel_frequency_in_a_second_block():
    def second(channel, up, down, last=1, kind=0):
        fields = ((last, 1), (0, 1), (40, 6), (0, 4), (5, 4), (kind, 4), (0, 2), (channel, 12))
        return _fields(*fields, *up, *down, (0, 16))

    up, down = ((410, 10), (1500, 13)), ((420, 10), (1700, 13))
    assert link.parse_channel(second(206, up, down)) == (206, 420_212_500, 410_187_500)
    assert link.parse_channel(second(206, up, down, last=0)) is None  # more blocks follow
    assert link.parse_channel(second(206, up, down, kind=1)) is None  # another layout
    assert link.parse_channel(second(0, up, down)) is None
    assert link.parse_channel(second(206, up, ((420, 10), (8001, 13)))) is None  # over 1 MHz


NEIGHBOURS = ((link.SystemCode(1, 31, 6), 206), (link.SystemCode(1, 31, 7), 44))
PLAN = ((206, 438_212_500), (44, 439_400_000), (17, 438_200_000))


def test_network_layout_from_one_control_channel():
    ch = synth.Channel(
        colour=3, slots=("control", "idle"), system=HOME, neighbours=NEIGHBOURS, plan=PLAN
    )
    got = decoder.decode(_noisy(ch, 3.0), 48_000)
    assert got["control_channel"] and got["failed_checks"] == 0 and got["trunking"] is None
    assert got["neighbours"] == [
        {"model": "small", "net": 31, "site": 6, "channel": 206, "online": True},
        {"model": "small", "net": 31, "site": 7, "channel": 44, "online": True},
    ]
    assert got["channel_plan"] == [
        {"channel": 17, "frequency_hz": 438_200_000, "uplink_hz": 430_600_000},
        {"channel": 44, "frequency_hz": 439_400_000, "uplink_hz": 431_800_000},
        {"channel": 206, "frequency_hz": 438_212_500, "uplink_hz": 430_612_500},
    ]


def test_announcements_of_another_network_are_dropped(monkeypatch):
    """A block whose own identity is not the channel's was misread or belongs elsewhere."""
    ch = synth.Channel(colour=3, slots=("control", "idle"), system=HOME, neighbours=NEIGHBOURS)
    real = link.parse_csbk

    def foreign(block):
        got = real(block)
        if "neighbour" in got and got["neighbour"].channel == 44:
            got["system"] = link.SystemCode(1, 30, 1)
        return got

    monkeypatch.setattr(link, "parse_csbk", foreign)
    got = decoder.decode(_noisy(ch, 3.0), 48_000)
    assert got["system"]["net"] == 31 and [n["site"] for n in got["neighbours"]] == [6]


@pytest.mark.parametrize(
    ("name", "maker"),
    [("Capacity Plus", "Motorola"), ("Connect Plus", "Trident Micro Systems"), ("XPT", "Hytera")],
)
def test_vendor_trunking_is_named(name, maker):
    ch = synth.Channel(colour=4, slots=("control", "voice"), trunking=name)
    got = decoder.decode(_noisy(ch, 3.0), 48_000)
    assert (got["type"], got["trunking"], got["system"]) == ("manufacturer", name, None)
    assert maker in got["makers"] and got["neighbours"] == got["channel_plan"] == []


@pytest.mark.parametrize(("votes", "name"), [(2, None), (3, "XPT")])
def test_vendor_short_lc_needs_three_readings(votes, name):
    """The Short LC has an 8-bit check only: one false match in 256."""
    reading = decoder._Reading()
    reading.short_lc[8] = votes
    assert decoder._describe("repeater", [(0, 1944.0, 0.0)], reading)["trunking"] == name


def test_survey_joins_neighbours_with_the_channel_plan(tmp_path):
    channels = [
        synth.Channel(
            438.2e6, 3, ("control", "idle"), system=HOME, neighbours=NEIGHBOURS, plan=PLAN[:1]
        ),
        synth.Channel(438.5e6, 5, ("control", "idle"), system=link.SystemCode(1, 31, 7)),
    ]
    x = synth.scene(channels, 438.4e6, 1_024_000, 2.0, 28)
    (net,) = networks.survey(_write(tmp_path, x, 1_024_000, 438.4e6))["networks"]
    assert net["sites"] == [5, 7]
    common = {"model": "small", "net": 31, "online": True}
    assert net["neighbours"] == [
        {**common, "site": 6, "channel": 206, "frequency_hz": 438_212_500, "heard": False},
        {**common, "site": 7, "channel": 44, "frequency_hz": None, "heard": True},
    ]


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
        "trunking": None,
        "makers": ["Hytera"],
        "encryption": "mixed",
        "read_share": 1.0,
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


def test_live_blocks_carry_the_network_layout_once():
    ch = synth.Channel(
        438.7e6, 7, ("control", "idle"), system=HOME, neighbours=NEIGHBOURS, plan=PLAN[:1]
    )
    out = []
    block = (synth.scene([ch], 438.8e6, 1_024_000, 1.5, 25), 1_024_000, 438.8e6)
    live.run_iq("dmr", dmr_monitor, iter([block]), {}, emit=out.append)
    (got,) = out[0]["result"]["channels"]
    assert [(n["site"], n["channel"]) for n in got["neighbours"]] == [(6, 206), (7, 44)]
    assert got["channel_plan"] == [{"channel": 206, "frequency_hz": 438_212_500}]
    assert "neighbours" not in out[0]["result"]["networks"][0]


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


# --- agreement with dsd-fme ------------------------------------------------

DSD_FME = os.environ.get("DSD_FME")  # built by scripts/ci/dmr-control-reference.sh
ABSOLUTE = (77, 438_712_500)
OWN = (link.ControlChannel(12, 7, True), link.ControlChannel(13, 5, False))


@pytest.mark.skipif(not DSD_FME, reason="dsd-fme (DSD_FME) not built")
def test_dsd_fme_reads_our_control_channel(tmp_path):
    """The same channels handed out, equally often, on the same frequencies, by the same site."""
    ch = synth.Channel(
        colour=7, slots=("control", "idle"), system=HOME, neighbours=NEIGHBOURS, plan=PLAN,
        grants=(PLAN[0][0], PLAN[0][0], PLAN[1][0], 1, 4094), absolute=(ABSOLUTE,), own_control=OWN,
    )  # fmt: skip
    iq = synth.baseband(ch, decoder.MAX_SECONDS)
    hz = np.angle(iq[1:] * iq[:-1].conj()) * (synth.BASE_RATE / (2 * np.pi))
    path = tmp_path / "ours.wav"
    with wave.open(str(path), "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(int(synth.BASE_RATE))
        sound.writeframes((hz * 5).astype("<i2").tobytes())
    done = subprocess.run(
        [DSD_FME, "-fs", "-i", str(path), "-o", "null"],
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=True,
    )  # fmt: skip
    log = done.stderr.decode(errors="replace")

    ours = decoder.decode(iq, synth.BASE_RATE)
    granted = Counter(int(n) for n in re.findall(r"LPCN: (\d{4}); TS: 1;", log))
    # A grant with the frequency in its second block: "RX APCN" gives the number.
    given = re.findall(r"RX APCN: (\d+);.*?\n +Frequency: ([\d.]+) MHz", log)
    assert given.count((f"{ABSOLUTE[0]:04d}", f"{ABSOLUTE[1] / 1e6:.6f}")) == len(given)
    granted[ABSOLUTE[0]] = len(given)
    assert abs(granted.pop(link.FOLLOWS) - len(given)) <= 1
    assert set(granted) == {*ch.grants, ABSOLUTE[0]}
    assert granted == {g["channel"]: g["times"] for g in ours["granted"]}
    assert {(n, slot) for _, n, slot in ours["grant_times"]} == {(n, 1) for n in granted}
    assert min(granted.values()) > 3 and granted[PLAN[0][0]] == 2 * granted[1]
    own = re.findall(r"LPCN CH1: (\d+); CC: (\d+); Add; LPCN CH2: (\d+); CC: (\d+); Remove;", log)
    assert {tuple(map(int, line)) for line in own} == {
        tuple(n for c in ours["own_control_channels"] for n in (c["channel"], c["colour_code"]))
    }
    plan = re.findall(r"\n APCN: (\d+); .*?RX Freq: (\d+);.*?TX Freq: (\d+);", log, re.DOTALL)
    assert {tuple(map(int, line)) for line in plan} == {
        (c["channel"], c["frequency_hz"], c["uplink_hz"])
        for c in ours["channel_plan"]
        if c["channel"] != ABSOLUTE[0]
    }
    own = set(re.findall(r"C_ALOHA_SYS_PARMS: .*?SYS: (\w{4});", log))
    near = re.findall(r"Adjacent_Site\)\s+.*?SYS: (\w{4});.*?LPCN: +(\d+);", log)
    assert own == {_hex(HOME)}
    assert {(code, int(n)) for code, n in near} == {(_hex(s), n) for s, n in NEIGHBOURS}
    assert set(re.findall(r"Color Code=(\d+)", log)) == {"07"}


def _hex(system):
    """A system identity code the way dsd-fme prints it."""
    return f"{coding.bits_int(system.bits()):04X}"

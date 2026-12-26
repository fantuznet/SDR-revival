"""RDS (sdrdsp.rds): the station's own name on an FM broadcast."""

import os
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import rds

RATE = 256_000

# Groups heard off the air, from the tests of redsea (ISC licence): a station in
# Finland and one in Slovenia. Its third block repeats the code, as the standard has it.
YLE = [0x62040130966B594C, 0x6204013193CD4520, 0x62040132E4725833, 0x62040137966B4D20]
KRKA = [0x9423080094232020, 0x9423080194234B52, 0x9423080294234B41, 0x9423080794232020]


def _bits(groups: list[int]) -> np.ndarray:
    return rds.encode([[g >> s & 0xFFFF for s in (48, 32, 16, 0)] for g in groups])


def test_the_check_words_are_those_of_the_standard():
    # Block A of a group with code 0x6204, by hand: message times x^10, modulo the
    # generator x^10+x^8+x^7+x^5+x^4+x^3+1, plus offset word A.
    value = 0x6204 << 10
    for i in range(25, 9, -1):
        if value >> i & 1:
            value ^= 0x5B9 << (i - 10)
    word = 0x6204 << 10 | (value ^ 0x0FC)
    assert rds.block(0x6204, "A") == word
    assert [rds.OFFSETS[k] for k in ("A", "B", "C", "C'", "D")] == [
        0x0FC, 0x198, 0x168, 0x350, 0x1B4,
    ]  # fmt: skip


@pytest.mark.parametrize("lead", [0, 1, 25, 57, 103])
def test_real_groups_give_code_name_and_type(lead):
    r = np.random.default_rng(lead)
    bits = np.concatenate([r.integers(0, 2, lead), _bits(YLE * 3), r.integers(0, 2, 40)])
    got = rds.read(bits.astype(np.uint8))
    assert got["pi"] == "6204"
    assert got["name"] == "YLE X3M"
    assert got["type"] == "Varied"
    assert rds.read(_bits(KRKA * 3))["name"] == "KRKA"


def test_the_extended_country_code_comes_from_group_1a():
    ecc = [[0x4001, 1 << 12, 0x00E1, 0]] * 2
    name = [[0x4001, 0x0000 | i, 0xE0E0, 0x4142 + i] for i in range(4)] * 3
    got = rds.read(rds.encode(name + ecc))
    assert got["ecc"] == 0xE1 and rds.country(got["pi"], got["ecc"]) == ["CH"]


def test_countries_of_a_code_without_the_extension():
    assert set(rds.country("4001", None)) >= {"CH", "MK"}
    assert set(rds.country("D318", None)) >= {"DE", "RS"}
    assert rds.country("E201", 0xE2) == ["ES"]
    assert rds.country("0001", None) == []


def test_american_codes_follow_from_the_call_sign():
    # The two worked examples of NRSC-4, annex D.
    assert rds.call_code("KGTB") == "21C7" and rds.call_code("wkti-FM") == "7106"
    # A zero in the wrong place would mean "no other frequencies": 1045 is sent as A145,
    # 1C00 as AF1C, and 3000 needs both.
    calls = {code: call for call in ("KACR", "KEOE", "KMDC") if (code := rds.call_code(call))}
    assert calls == {"A145": "KACR", "AF1C": "KEOE", "AFA3": "KMDC"}
    # Three letters have a table of their own.
    assert rds.call_code("KEX") == "9950" and rds.call_code("WMC-FM") == "999E"
    assert rds.call_code("K215ZZ") is None and rds.call_code("KXY") is None
    assert [rds.american_country(c) for c in ("21C7", "C123", "F001", "0001")] == [
        ["US"], ["CA"], ["MX"], [],
    ]  # fmt: skip
    assert len(rds.AMERICAN_TYPES) == len(rds.TYPES) == len(set(rds.TYPES)) == 32


def test_canadian_codes_follow_from_the_call_sign():
    # Codes that stations send, as listeners noted them (db.wtfda.org, December 2026).
    heard = {
        "CKKL-FM": "CD1F", "CIDR-FM": "C6E5", "CJOC-FM": "CAC1", "CKEC-FM": "CC73",
        "CKZM-FM": "CEB6", "CKCN-FM": "CC48", "CIMG-FM": "C7CE", "CFGW-FM": "C1BA",
        "CFXE-FM": "C375", "CIRX-FM": "C867", "CHNW-FM": "C539",
    }  # fmt: skip
    assert {call: rds.call_code(call) for call in heard} == heard
    # The first and the last, and the two calls of Newfoundland.
    calls = {"CFA": "C101", "CFAA": "C102", "CKZZ": "CEC3", "VOCM-FM": "CEC5"}
    assert {call: rds.call_code(call) for call in calls} == calls
    # The CBC's stations send the code of their network. Calls with a number have none.
    assert rds.call_code("CBL-FM") is None and rds.call_code("CF12") is None
    abc = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    every = [rds.call_code(p + a + b) for p in rds.CANADIAN_CALLS for a in abc for b in ["", *abc]]
    assert len(set(every)) == len(every) == 3510 and not any(c.endswith("00") for c in every)


def test_networks_of_the_cbc_are_canadian():
    codes = ("B202", "B309", "AC12", "AFC1")
    assert [rds.american_country(c) for c in codes] == [["CA"]] * 4
    assert rds.american_country("B210") == rds.american_country("AF12") == ["US"]


def test_the_extended_codes_of_the_world():
    assert rds.country("4001", 0xF0) == ["AU"] and rds.country("9123", 0xF2) == ["JP"]
    assert rds.country("C123", 0xA6) == ["BR"] and rds.country("E123", 0xE0) == ["ES"]
    # Without one only Europe's are named, unless the finder knows where it is.
    assert "AU" not in rds.country("4001", None)
    assert (0xF0, "AU") in rds.candidates("4001") and rds.candidates("0001") == []


def test_two_wrong_bits_in_a_row_are_repaired_but_never_make_a_code():
    bits = _bits(YLE * 3)
    # Name blocks (the fourth of each group) with one or two flipped bits.
    for g in range(12):
        bits[104 * g + 78 + g : 104 * g + 80 + g] ^= 1
    assert rds.read(bits)["name"] == "YLE X3M"
    # The same damage in every first block: no code, so nothing is claimed.
    bits = _bits(YLE * 3)
    for g in range(12):
        bits[104 * g + 3 : 104 * g + 5] ^= 1
    assert rds.read(bits) is None


def test_random_bits_are_no_station():
    r = np.random.default_rng(1)
    assert all(rds.read(r.integers(0, 2, 6000, np.uint8)) is None for _ in range(30))
    assert rds.read(np.zeros(0, np.uint8)) is None
    assert rds.read(np.zeros(3000, np.uint8)) is None


def test_a_scrolling_name_gives_a_whole_one():
    """Some stations send short texts in the name. Halves of two texts are not a name."""

    def shown(text):
        return [[0x5201, i, 0xE0E0, ord(text[2 * i]) << 8 | ord(text[2 * i + 1])] for i in range(4)]

    got = rds.read(rds.encode((shown("RADIO   ") * 3 + shown("ITALIA  ") * 2) * 2))
    assert got["name"] == "RADIO"


def test_accents_come_from_the_standards_own_table():
    text = [0x82, 0x97, 0x99, 0x9B, 0xD9, 0x20, 0x20, 0x20]
    groups = [[0x4001, i, 0xE0E0, text[2 * i] << 8 | text[2 * i + 1]] for i in range(4)]
    assert rds.read(rds.encode(groups * 3))["name"] == "éöüçÜ"


@pytest.mark.parametrize("n", [1, 1000, 1021, 767_999, 1_300_003])
def test_lengths_that_transform_fast(n):
    got = rds.fast_length(n)
    assert got <= n
    left = got
    for factor in (2, 3, 5):
        while left % factor == 0:
            left //= factor
    assert left == 1 and got > 0.97 * n


@pytest.mark.parametrize("ppm", [0, 40, -40])
@pytest.mark.parametrize("stereo", [True, False])
def test_from_the_signal(ppm, stereo):
    mpx = rds.synth(_bits(YLE * 6), RATE, stereo=stereo, ppm=ppm, seed=2)
    got = rds.station(mpx, RATE)
    assert got["pi"] == "6204" and got["name"] == "YLE X3M"
    assert got["stereo"] is stereo
    assert got["blocks_good"] > 0.95


def test_a_station_without_rds_and_noise():
    mpx = rds.synth(None, RATE, seconds=2.0, seed=3)
    got = rds.station(mpx, RATE)
    assert got["stereo"] is True and got["pi"] is None and got["name"] is None
    noise = np.random.default_rng(4).normal(size=2 * RATE)
    got = rds.station(noise, RATE)
    assert got["stereo"] is False and got["pi"] is None


RECORDING = Path(os.environ.get("SDR_SAMPLES", "/nonexistent")) / "yle-yksi.wav"


@pytest.mark.skipif(not RECORDING.is_file(), reason="SDR_SAMPLES: see scripts/ci/recordings.sh")
def test_a_published_recording_of_a_real_station():
    """0.7 s of a Finnish station, from the tests of redsea. Eight groups are enough."""
    with wave.open(str(RECORDING)) as w:
        mpx = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(float)
        got = rds.station(mpx, w.getframerate())
    assert (got["pi"], got["name"], got["type"]) == ("6201", "YLE YKSI", "Serious classical")
    assert got["stereo"] and got["blocks_good"] == 1

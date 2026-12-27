"""Text messages on DMR and TETRA: read when they are clear, closed when they are not."""

import json
import os
import re
import subprocess
import time
from types import SimpleNamespace

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from test_calls import DSD_FME, HZ, OTHER_HZ, SPEECH, _dsd_fme_log, box  # noqa: F401

from sdrdsp.calls import dmr, dmrdata, live, sds, sound, store, tetra, tetra_synth, texts
from sdrdsp.calls import dmrdata_synth as made
from sdrdsp.dmr import coding, link, synth
from sdrdsp.tetra import mle, phy

TEXT = "Meet at 14:30 at the club station, bring the spare battery. Grüsse, Zoë"
PLAIN = "Meet at 14:30 at the club station."


def _bits7(text):
    codes = np.array([[ord(c)] for c in text], np.uint8)
    return np.unpackbits(codes, axis=1)[:, 1:].ravel()


def _octets(data):
    return np.unpackbits(np.frombuffer(data, np.uint8))


def _motorola(text=TEXT, seed=1, **more):
    return made.packet(4007, made.motorola(text, **more), seed)


def _heard(bursts, noise=0.0, seed=1):
    """What the reader makes of bursts, one after the other."""
    r = np.random.default_rng(seed)
    reader, out = dmrdata.Reader(), []
    for i, (kind, bits) in enumerate(bursts):
        soft = 2.0 * bits - 1 + r.normal(0, noise, 196)
        out += [
            text for _, _, text in reader.push(kind, (soft > 0).astype(np.uint8), soft, i * 0.06)
        ]
    return out, reader


# --- what looks like writing ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "charset", "text"),
    [
        (b"Hello\0\0\0", "utf-8", "Hello"),
        (b"one\r\ntwo\rthree\n", "iso8859-1", "one\ntwo\nthree"),
        ("Привет, база".encode("iso8859-5"), "iso8859-5", "Привет, база"),
        ("緊急訓練、14時".encode("utf-16-be"), "utf-16", "緊急訓練、14時"),
        ("😀 ok".encode("utf-16"), "utf-16", "😀 ok"),
        (b"Hel\x01lo", "utf-8", None),  # a control code
        (b"\xff\xfeabc", "utf-8", None),
        ("אבג привет 한국".encode(), "utf-8", None),  # Hebrew and Korean in one text
        (b"  \0", "utf-8", None),
        (b"... ---", "utf-8", None),  # no letter and no digit
        (b"a" * 1025, "utf-8", None),
    ],
)
def test_what_is_a_text(data, charset, text):
    assert texts.decode(data, charset) == text


@pytest.mark.parametrize("charset", ["utf-8", "utf-16-be", "iso8859-1"])
def test_random_octets_are_no_text(charset):
    r = np.random.default_rng(5)
    assert sum(texts.decode(r.bytes(40), charset) is not None for _ in range(2_000)) == 0


# --- DMR -----------------------------------------------------------------------------------

KINDS = {
    "Motorola": lambda: made.message(_motorola()),
    "Motorola, with an address": lambda: made.message(_motorola(address=b"\x0c\x01\x02\x03")),
    "Motorola, without more headers": lambda: made.message(_motorola(more=b"")),
    "confirmed, 3/4": lambda: made.message(_motorola(), dmrdata.THREE_QUARTERS, confirmed=True),
    "confirmed, 1/2": lambda: made.message(_motorola(), confirmed=True),
    "confirmed, full rate": lambda: made.message(_motorola(), dmrdata.FULL_RATE, confirmed=True),
    "Vertex Standard": lambda: made.message(
        made.packet(5007, made.vertex(TEXT)), dmrdata.FULL_RATE
    ),
    "standard port": lambda: made.message(made.packet(5016, TEXT.encode("utf-16-be"))),
    "short header": lambda: made.message(
        b"\0\1\0\1\1" + TEXT.encode("utf-16-be"), dmrdata.THREE_QUARTERS, holds=3
    ),
    "short header with ports": lambda: made.message(
        b"\0\1\0\0\0" + (4007).to_bytes(2, "big") * 2 + made.motorola(TEXT), holds=3
    ),
    "short data": lambda: made.short_data(TEXT.encode(), 18),
    "short data, Latin": lambda: made.short_data(
        TEXT.encode("iso8859-1"), 3, dmrdata.THREE_QUARTERS
    ),
    "short data, UTF-16": lambda: made.short_data(TEXT.encode("utf-16-le"), 21),
}


@pytest.mark.parametrize("name", KINDS)
def test_dmr_texts_are_read(name):
    got, reader = _heard(KINDS[name]())
    assert got == [TEXT] and reader.left_closed == 0


@pytest.mark.parametrize(
    ("bits", "alphabet", "text"),
    [
        (_bits7(PLAIN), 3, PLAIN),
        (_octets("Zoë kommt".encode("iso8859-1")), 4, "Zoë kommt"),
        (_octets("База 7".encode("utf-16-be")), 7, "База 7"),
    ],
)
def test_short_messages_of_a_trunked_network(bits, alphabet, text):
    assert _heard(made.short_message(bits, alphabet))[0] == [text]
    got, reader = _heard(made.short_message(bits, alphabet, protected=True))
    assert got == [] and reader.left_closed == 1


@pytest.mark.parametrize(
    ("name", "noise"), [("Motorola", 0.45), ("confirmed, 3/4", 0.35), ("short data", 0.45)]
)
def test_noise_is_corrected_or_the_text_is_left_out(name, noise):
    """At 0.45 one bit in 80 is wrong, at 0.35 one in 440, and one in 6 at the last level."""
    for seed in range(10):
        assert _heard(KINDS[name](), noise, seed)[0] == [TEXT]
        assert _heard(KINDS[name](), 1.0, seed)[0] == []


def test_the_checksum_is_that_of_the_radios():
    """A message as dsd-fme prints it, with the checksum that dsd-fme accepts."""
    whole = bytes.fromhex(
        "4500004C85F1000040115A9D0C10C28C0C37B3440FA70FA70038000000"
        "2EE00082040D000A00480061006C006C006F002000460075006E006B0020003100"
    )
    assert dmrdata.crc32(whole[: len(whole) // 2 * 2]) == dmrdata.crc32(bytes(whole[:62]))
    assert dmrdata.crc32(b"\0" * 12) == b"\0" * 4
    # x^32 divided by the generator, for the last bit of the last pair's first octet
    assert dmrdata.crc32(b"\1\0") == (0x04C11DB7).to_bytes(4, "little")


def test_the_trellis_code_finds_the_nearest_words():
    """Three wrong bits are always put right. With more, what comes out is at least as near
    to the signal as what was sent."""
    r = np.random.default_rng(2)
    for wrong in range(12):
        for _ in range(20):
            bits = r.integers(0, 2, 144).astype(np.uint8)
            sent = dmrdata.trellis_encode(bits)
            soft = 2.0 * sent - 1
            soft[r.choice(196, wrong, replace=False)] *= -0.3
            back = dmrdata.trellis_decode(soft)
            nearest = 2.0 * dmrdata.trellis_encode(back) - 1
            assert (back == bits).all() or wrong > 3
            assert soft @ nearest >= soft @ (2.0 * sent - 1) - 1e-9


# --- what stays closed --------------------------------------------------------------------


def _scrambled(data, seed=9):
    """As an encrypted packet looks: nothing of it is what it was."""
    noise = np.random.default_rng(seed).integers(0, 256, len(data), np.uint8)
    return bytes(np.frombuffer(data, np.uint8) ^ noise)


CLOSED = {
    "announced as encrypted": lambda: made.message(_scrambled(_motorola()), encrypted=True),
    "announced, with a clear text": lambda: made.message(_motorola(), encrypted=True),
    "encrypted and not announced": lambda: made.message(_scrambled(_motorola())),
    "short header, not announced": lambda: made.message(
        _scrambled(b"\0\1\0\1\1" + TEXT.encode("utf-16-be")), holds=3
    ),
    "short data, not announced": lambda: made.short_data(_scrambled(TEXT.encode()), 18),
    "a position": lambda: made.message(made.packet(4001, b"\x0d\x0a" + bytes(20))),
    "a registration": lambda: made.message(made.packet(4005, b"1234567")),
    "an unknown port": lambda: made.message(made.packet(9999, made.motorola(TEXT))),
    "a confirmation of a text": lambda: made.message(made.packet(4007, b"\0\3\xbf\0\1")),
    "part of a packet": lambda: made.message(_motorola()[:60]),
    "another alphabet": lambda: made.short_data(TEXT.encode(), 40),
    "a wrong length": lambda: made.message(made.packet(4007, b"\xff\xff" + made.motorola("x")[2:])),
}


@pytest.mark.parametrize("name", CLOSED)
def test_what_is_not_a_clear_text_stays_closed(name):
    got, reader = _heard(CLOSED[name]())
    assert got == [] and reader.left_closed == 1 and reader.now is None


def test_a_message_with_a_missing_burst_is_dropped():
    bursts = KINDS["Motorola"]()
    for gone in range(len(bursts)):
        reader, out = dmrdata.Reader(), []
        for i, (kind, bits) in enumerate(bursts):
            if i != gone:
                out += reader.push(kind, bits, 2.0 * bits - 1, 0.06 * i)
        reader.drop()
        assert out == [] and reader.left_closed == (gone > 0)


def test_an_unreadable_second_header_does_not_open_the_message():
    head, second, *rest = made.message(_motorola(), encrypted=True)
    broken = second[0], second[1] ^ (np.arange(196) % 3 == 0)
    assert _heard([head, broken, *rest])[0] == []
    # Without the second header there is one block less than the first one promised.
    got, reader = _heard([head, *rest])
    assert got == [] and reader.now is not None


def test_a_repeated_header_and_a_repeated_text():
    head, *rest = KINDS["Motorola"]()
    got, reader = _heard([head, head, *rest, head, *rest])
    assert got == [TEXT] and reader.left_closed == 0
    later = [(t, *found) for i, (kind, bits) in enumerate([head, *rest])
             for t, *found in reader.push(kind, bits, 2.0 * bits - 1, 60 + 0.06 * i)]  # fmt: skip
    assert later == [(60, "Motorola", TEXT)]


def test_addresses_are_not_looked_at():
    """The same text whoever sends it, and no trace of the addresses."""
    for seed in range(5):
        bursts = made.message(made.packet(4007, made.motorola(TEXT), seed), seed=seed)
        block = coding.bptc_decode(bursts[0][1][None])[0][0]
        hidden = np.concatenate([block[:16], np.zeros(48, np.uint8), block[64:80]])
        assert dmrdata._begin(block[:80], 0.0) == dmrdata._begin(hidden, 0.0)
        assert _heard(bursts)[0] == [TEXT]


@settings(max_examples=60, deadline=None)
@given(
    st.lists(
        st.tuples(
            st.sampled_from([*dmrdata.KINDS, link.DATA_HEADER]), st.binary(min_size=12, max_size=12)
        ),
        max_size=12,
    )
)
def test_any_burst_is_survived(blocks):
    reader = dmrdata.Reader()
    for i, (kind, data) in enumerate(blocks):
        info = _octets(data)
        if kind == link.DATA_HEADER:  # one that passes its checksum
            info = np.concatenate([info[:80], coding.crc16(info[:80], "data")])
        bits = coding.bptc_encode(info)
        list(reader.push(kind, bits, 2.0 * bits - 1, 0.06 * i))


# --- from the signal ----------------------------------------------------------------------


def _listen(reader, x, piece=9_000):
    out = [o for i in range(0, len(x), piece) for o in reader.push(x[i : i + piece])]
    return [*out, *reader.end()]


@pytest.mark.parametrize("piece", [1_000, 19_200, 400_000])
def test_texts_and_speech_on_one_channel(piece):
    given = ((2, 1.0, KINDS["Motorola"]()), (2, 3.0, KINDS["short data"]()))
    ch = synth.Channel(HZ, 5, ("voice", "idle"), speech=SPEECH, given_at=given)
    reader = dmr.Channel()
    got = _listen(reader, synth.scene([ch], HZ, dmr.RATE, 6.0, 20.0, 3), piece)
    written = [o for o in got if isinstance(o, texts.Text)]
    assert [(t.text, t.slot, t.colour_code, t.system) for t in written] == [(TEXT, "2", 5, "dmr")]
    assert written[0].start == pytest.approx(1.06, abs=0.01)
    spoken = [o for o in got if not isinstance(o, texts.Text)]
    assert len(spoken) >= 2 and {c.slot for c in spoken} == {"1"}


def test_lost_samples_end_a_message():
    ch = synth.Channel(HZ, 5, ("idle", "idle"), given_at=((1, 1.0, KINDS["Motorola"]()),))
    x = synth.scene([ch], HZ, dmr.RATE, 3.0, 20.0, 3)
    reader, at = dmr.Channel(), int(1.4 * dmr.RATE)
    out = [*reader.push(x[:at]), *reader.gap(), *_listen(reader, x[at:])]
    assert out == [] and reader.stats()["closed_data"] == 1


# --- TETRA --------------------------------------------------------------------------------


@pytest.mark.parametrize("protocol", [2, 9, 130, 137])
@pytest.mark.parametrize("alphabet", [1, 13, 16, sds.UTF16])
def test_tetra_texts_are_read(protocol, alphabet):
    text = "Übung um 14:30"
    assert sds.read(tetra_synth.short_data(text, protocol, alphabet)) == text
    if protocol > 128:
        for dated, stored in ((True, False), (False, True), (True, True)):
            sdu = tetra_synth.short_data(text, protocol, alphabet, dated, stored)
            assert sds.read(sdu) == text


@pytest.mark.parametrize("protocol", [1, 3, 8, 10, 12, 131, 136, 138, 140, 200])
def test_other_short_data_stays_closed(protocol):
    """Positions, end-to-end encrypted messages, pieces of a chain and the rest."""
    assert sds.read(tetra_synth.short_data(PLAIN, protocol)) is False


def test_what_is_no_short_data_is_not_counted():
    talk = tetra_synth.Talk(np.zeros((1, 274), np.uint8))
    assert sds.read(tetra_synth.set_up(talk)) is None and sds.read([1] * 40) is None
    sdu = tetra_synth.short_data(PLAIN)
    assert sds.read(sdu[:-40]) is False  # its end is missing
    assert sds.read(tetra_synth.short_data(PLAIN, 130, 0)) is False  # an alphabet nobody reads


@pytest.mark.parametrize("length", [1, 10, 24, 25, 60, 200])
def test_a_text_in_pieces(length):
    text = ("Position report every hour. " * 8)[:length].strip()
    blocks = mle.fragments(tetra_synth.short_data(text), 268, address=5)
    inbox = sds.Messages()
    got = [t for i, b in enumerate(blocks) for t in inbox.texts(4 * i, b, i * 0.06)]
    assert got == [text] and (length < 25 or len(blocks) > 1)
    if len(blocks) > 2:  # without one of them nothing is told
        inbox = sds.Messages()
        some = [b for i, b in enumerate(blocks) if i != 1]
        assert not [t for i, b in enumerate(some) for t in inbox.texts(4 * i, b, i * 0.06)]
        assert inbox.left_closed == 1


@settings(max_examples=100, deadline=None)
@given(st.lists(st.binary(min_size=34, max_size=34), max_size=6), st.booleans())
def test_any_block_is_survived(blocks, clear):
    inbox = sds.Messages()
    for i, data in enumerate(blocks):
        bits = _octets(data)[:268]
        if clear:
            bits[:2] = 0
            bits[4:6] = 0
        inbox.texts(4 * i, bits, 0.1 * i)
        assert sum(len(p.bits) for p in inbox.pending.values()) <= sds.Messages.longest + 268


def test_tetra_texts_from_the_signal():
    notes = [
        tetra_synth.Note(TEXT * 2, 24),
        tetra_synth.Note("closed", 40, encrypted=True),
        tetra_synth.Note("closed", 42, 136),
        tetra_synth.Note("База, ответьте", 44, 9, 5),
        tetra_synth.Note(TEXT * 2, 46),  # once more, for nobody confirmed it
    ]
    carrier = tetra_synth.Carrier(notes=notes)
    reader = tetra.Channel(carrier.cell.dl_hz)
    got = _listen(reader, tetra_synth.iq(carrier, 4.5, snr_db=20.0, seed=2))
    assert [(t.text, t.slot, t.system) for t in got] == [
        (TEXT * 2, "1", "tetra"),
        ("База, ответьте", "1", "tetra"),
    ]
    assert reader.stats() == {"encrypted": 0, "unconfirmed": 0, "closed_data": 1}


# --- on the disk --------------------------------------------------------------------------


def _record(folder, hz, **more):
    ch = synth.Channel(hz, 5, ("idle", "idle"), given_at=((1, 0.6, KINDS["Motorola"]()),))
    x = synth.scene([ch], hz + 1e5, 250e3, 2.4, 20, 5)
    lines = []
    job = live.Recorder(folder, 250e3, hz + 1e5, [live.Wanted(hz)], lines.append, **more)
    job.run(live.pieces_of(x, job.cutter.hop, time.time()))
    return lines


def test_a_text_is_kept_and_does_not_leave_the_folder(tmp_path):
    lines = _record(tmp_path, HZ)
    (about,) = [line for line in lines if line["event"] == "call"]
    assert about["kind"] == "text" and TEXT not in json.dumps(lines, ensure_ascii=False)
    (kept,) = store.listing(tmp_path)
    assert (
        kept["text"] == TEXT and kept["form"] == "Motorola" and kept["allowed"]["kind"] == "amateur"
    )
    assert not kept["sound"] and store.totals(tmp_path)["total"] == 1
    path = store.find(tmp_path, kept["id"])
    assert [p.name for p in path.parent.iterdir()] == [path.name]
    with pytest.raises(store.StoreError, match="nothing to hear"):
        sound._system(path)
    assert "seconds" not in kept and lines[-1]["kept"] == 1
    assert store.tidy(tmp_path, kept["until"] + 1) == 1 and not list(tmp_path.iterdir())


def test_the_longest_text_fits(tmp_path):
    text = texts.Text(0.0, "1", 1, "repeater", "\U00020000" * texts.MAX_TEXT, "ETSI")
    grant = SimpleNamespace(kind="permanent", who="é" * 200, reason="é" * 200, keep_s=60)
    about = store.keep(tmp_path, text, HZ, time.time(), grant)
    assert store.listing(tmp_path)[0]["text"] == about["text"]


def test_no_text_where_listening_is_not_allowed(tmp_path):
    with pytest.raises(ValueError):
        _record(tmp_path, OTHER_HZ)
    assert not list(tmp_path.iterdir())


# --- against programs of others -----------------------------------------------------------


def _content(kind, bits):
    """The 96, 144 or 192 bits in a block."""
    if kind == dmrdata.HALF_RATE:
        return coding.bptc_decode(bits[None])[0][0]
    return dmrdata.trellis_decode(2.0 * bits - 1) if kind == 8 else np.r_[bits[:96], bits[100:]]


def _digits(bits):
    return np.packbits(bits).tobytes().hex().upper()


@pytest.mark.skipif(not DSD_FME, reason="dsd-fme (DSD_FME_VOICE) not built")
def test_dsd_fme_reads_the_same_texts(tmp_path):
    """Each kind of message, with its checksum accepted. dsd-fme takes about one bit in a
    hundred of a made-up signal wrong, always the same ones. The full rate corrects nothing:
    there other texts are sent, and those of their blocks compared that it finds good."""
    whole = {
        "Motorola": made.message(_motorola(PLAIN)),
        "3/4": made.message(_motorola(PLAIN), dmrdata.THREE_QUARTERS, confirmed=True),
        "short header": made.message(b"\0\1\0\1\1" + PLAIN.encode("utf-16-be"), holds=3),
        "short data": made.short_data(PLAIN.encode(), 18),
    }
    full_rate = [
        made.message(_motorola(f"{i} {PLAIN}", seed=i), dmrdata.FULL_RATE, confirmed=True)
        for i in range(8)
    ]
    network = made.short_message(_bits7(PLAIN), 3)
    given, at = [], 1.0
    for turn in range(8):
        for bursts in (*whole.values(), full_rate[turn], network):
            given.append((1, at, bursts))
            at += 0.06 * len(bursts) + 0.12
    channel = synth.Channel(HZ, 7, ("idle", "idle"), given_at=tuple(given))
    log = _dsd_fme_log(synth.baseband(channel, at + 0.5), tmp_path)

    good = re.findall(r"(?m)^(?<!ERR\n).*PDU Message\n((?:  [0-9A-F]+ *\n)+)", log)
    seen = {re.sub(r"\s", "", dump) for dump in good}
    for name, bursts in whole.items():
        skip = 16 * (name == "3/4")
        assert _digits(np.concatenate([_content(*b)[skip:] for b in bursts[1:]])) in seen, name
    blocks = re.findall(r"R_1C *\n(?: Slot.*\n|  [0-9A-F]+ *\n)* DMR PDU Payload (\S+)", log)
    seen = {re.sub(r"\W", "", block) for block in blocks}
    sent = {_digits(_content(*b)[16:]) for bursts in full_rate for b in bursts[1:]}
    assert seen <= sent and len(seen) > len(sent) / 3
    assert f"Text: --{PLAIN}" in log and f"UDT ISO7 Text: {PLAIN}" in log
    assert f"(UTF-16BE Text Message); {PLAIN}" in log  # of short data it shows only the end
    print(f"{len(whole) + 2} kinds of text messages read the same in dsd-fme")


@pytest.mark.skipif(not os.environ.get("TETRA_RX"), reason="osmo-tetra tetra-rx not installed")
def test_osmo_tetra_finds_the_same_texts(tmp_path):
    """tetra-rx puts the pieces together and says that it is short data. What it holds, bit
    for bit, is read here: osmo-tetra does not go further."""
    notes = [
        tetra_synth.Note(PLAIN, 80),
        tetra_synth.Note(TEXT * 2, 84),
        tetra_synth.Note("closed", 95, encrypted=True),
    ]
    bits = tetra_synth.slot_bits(tetra_synth.Carrier(notes=notes), 8.0)[17 * 4 * phy.SLOT_BITS :]
    bits.tofile(tmp_path / "t.bits")
    out = subprocess.run(
        [os.environ["TETRA_RX"], "-d", str(tmp_path), str(tmp_path / "t.bits")],
        capture_output=True, text=True, timeout=120,
    ).stdout  # fmt: skip
    found = re.findall(r"TL-SDU\(CMCE\): ([01]+) D-SDS", out)
    assert [sds.read([0, 0, 1, 0, *map(int, f)]) for f in found] == [PLAIN, TEXT * 2]
    print("osmo-tetra: the same 2 text messages, whole and in pieces")

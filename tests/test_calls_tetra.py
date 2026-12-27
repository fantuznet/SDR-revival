"""Recording clear TETRA calls: every bit of them, and nothing that may be encrypted."""

import os
import re
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest
from test_calls import HZ, SPEECH, box  # noqa: F401 - a fixture that every test here uses

from sdrdsp.calls import demo, dmr, live, permit, sound, store, tchs, tetra, tetra_synth, words
from sdrdsp.dmr import synth as dmr_synth
from sdrdsp.tetra import coding, mac, phy

CARRIER = 438_512_500.0  # amateur
SEED = coding.scramble_seed(901, 9999, 1)


def _speech(n=30, seed=3):
    return np.random.default_rng(seed).integers(0, 2, (n, tchs.SPEECH_BITS)).astype(np.uint8)


def _talk(n=30, seed=3, **more):
    return tetra_synth.Talk(_speech(n, seed), **{"frame": 30, **more})


def _bursts(talk):
    return [tetra.record(s, True) for s in talk.speech]


def _calls(talks, seconds=6.0, piece=9_000, encryption=True, says=(), lose=None, **more):
    """What is kept of a made-up carrier. Its first synchronisation burst is in frame 17."""
    home = tetra_synth.cell(encryption)
    home.dl_hz = CARRIER
    carrier = tetra_synth.Carrier(home, list(talks), list(says))
    x = tetra_synth.iq(carrier, seconds, **{"snr_db": 25.0, **more})
    reader = tetra.Channel(CARRIER)
    if lose:  # these seconds never arrive
        a, b = (round(t * tetra.RATE) for t in lose)
        parts = [x[:a], x[b:]]
    else:
        parts = [x]
    out = []
    for k, part in enumerate(parts):
        if k:
            out += reader.gap()
        for i in range(0, len(part), piece):
            out += reader.push(part[i : i + piece])
    return [*out, *reader.end()], reader


# --- the speech code ------------------------------------------------------------------------


def test_speech_comes_back_through_the_code():
    speech = _speech(50)
    sent = 2.0 * tchs.encode(speech, SEED) - 1
    back, good, wrong = tchs.decode(sent, SEED)
    assert (back == speech).all() and good.all() and not wrong.any()
    _, good, wrong = tchs.decode(sent, SEED + 4)  # another cell
    assert good.mean() < 0.1 and wrong.mean() > 25


@pytest.mark.parametrize(("share", "low", "high"), [(0.02, 0.01, 0.03), (0.05, 0.03, 0.07)])
def test_how_wrong_a_slot_was(share, low, high):
    speech = _speech(200)
    flips = np.random.default_rng(1).random((200, tchs.SLOT_BITS)) < share
    back, good, wrong = tchs.decode((2.0 * tchs.encode(speech, SEED) - 1) * (1 - 2 * flips), SEED)
    assert low < wrong.mean() / tchs.CODED_BITS < high
    assert good.mean() > 0.9
    important = tchs.ORDER[tchs.N0 + tchs.N1 :]
    assert (back[good][:, important] == speech[good][:, important]).all()


# --- what is kept -------------------------------------------------------------------------


@pytest.mark.parametrize("piece", [1_000, 19_200, 400_000])
def test_every_bit_whatever_the_pieces(piece):
    talks = [_talk(30, 3, slot=2), _talk(40, 4, slot=3, marker=33, frame=33)]
    calls, reader = _calls(talks, piece=piece)
    assert [(c.slot, c.bursts) for c in calls] == [(str(t.slot), _bursts(t)) for t in talks]
    assert all((c.colour_code, c.error_rate, c.missed, c.more) == (1, 0, 0, False) for c in calls)
    assert calls[0].seconds == 1.8 and abs(calls[0].start - 33 * 4 * tetra.SLOT_S) < 0.1
    assert reader.stats() == {"encrypted": 0, "unconfirmed": 0, "closed_data": 0}
    assert reader.identity == (901, 9999, 1) and not reader.no_encryption


@pytest.mark.parametrize("offset", [-5_000.0, 700.0, 4_500.0])
def test_a_radio_whose_clock_is_off(offset):
    talk = _talk()
    calls, _ = _calls([talk], offset_hz=offset, snr_db=20.0)
    assert [c.bursts for c in calls] == [_bursts(talk)]


def test_a_weak_carrier_is_kept_with_its_mistakes():
    calls, _ = _calls([_talk(60)], snr_db=9.0)
    assert len(calls) == 1 and calls[0].seconds > 3.4
    assert 0.0005 < calls[0].error_rate < 0.06


ENCRYPTED = {
    "on the air": {"encrypted": True},
    "from end to end": {"radios": True},
    "from end to end, and the network says it is clear": {"radios": True, "said_clear": True},
    "at the last moment": {"ends_encrypted": True},
}


@pytest.mark.parametrize("how", ENCRYPTED)
@pytest.mark.parametrize("encryption", [True, False])
def test_an_encrypted_call_is_thrown_away(how, encryption):
    """Also in a cell that says it offers no encryption."""
    calls, reader = _calls([_talk(40, **ENCRYPTED[how])], encryption=encryption)
    assert calls == [] and reader.stats() == {"encrypted": 1, "unconfirmed": 0, "closed_data": 0}
    assert not any(s.records for s in reader.slots)


UNKNOWN = {
    "nobody says that its slot is clear": {"set_up": False},
    "and nobody who may talk": {"set_up": False, "says_who_may_talk": False},
}


@pytest.mark.parametrize("why", UNKNOWN)
def test_a_call_that_nobody_calls_clear_is_not_kept(why):
    calls, reader = _calls([_talk(40, **UNKNOWN[why])])
    assert calls == [] and reader.stats() == {"encrypted": 0, "unconfirmed": 1, "closed_data": 0}


def test_a_cell_without_encryption():
    """There the word of who may talk is enough, and without it nothing is."""
    talk = _talk(40, set_up=False)
    calls, _ = _calls([talk], encryption=False)
    assert [c.bursts for c in calls] == [_bursts(talk)]
    calls, reader = _calls([_talk(40, **UNKNOWN["and nobody who may talk"])], encryption=False)
    assert calls == [] and reader.stats()["unconfirmed"] == 1


def test_a_call_that_was_under_way():
    """The set-up is repeated for those who come late: what was said before it is kept too."""
    talk = _talk(60, frame=5)
    calls, _ = _calls([talk], 7.0)
    kept = _bursts(talk)
    assert len(calls) == 1 and 45 <= len(calls[0].bursts) < 60
    assert calls[0].bursts == kept[-len(calls[0].bursts) :]


def test_each_who_talks_is_asked_again():
    """The second one of the same call encrypts, the third does not."""
    first, second, third = (
        _talk(25, 3, frame=30),
        _talk(25, 4, frame=62, radios=True, set_up=False),
        _talk(25, 5, frame=98, set_up=False),
    )
    calls, reader = _calls([first, second, third], 9.0)
    assert [c.bursts for c in calls] == [_bursts(first), _bursts(third)]
    assert reader.stats() == {"encrypted": 1, "unconfirmed": 0, "closed_data": 0}


def test_nothing_is_carried_over_a_gap():
    """After samples were lost, somebody else may be talking."""
    talk = _talk(110)
    whole = _bursts(talk)
    calls, _ = _calls([talk], 9.0, lose=(3.0, 3.4))
    first, second = (c.bursts for c in calls)
    assert first == whole[: len(first)] and second == whole[-len(second) :]
    assert len(first) > 15 and len(second) > 50 and len(first) + len(second) < 110
    talk.set_up = False  # nobody says it again: the second part stays unconfirmed
    calls, reader = _calls([talk], 9.0, encryption=False, lose=(3.0, 3.4))
    assert len(calls) == 1 and reader.stats()["unconfirmed"] == 1


def test_a_long_call_comes_in_pieces(monkeypatch):
    monkeypatch.setattr(tetra, "MAX_CALL_S", 1.5)
    talk = _talk(70)
    calls, _ = _calls([talk], 7.0)
    assert [c.more for c in calls] == [True, True, False]
    assert [b for c in calls for b in c.bursts] == _bursts(talk)


def test_speech_does_not_wait_for_ever(monkeypatch):
    monkeypatch.setattr(tetra, "WAIT_RECORDS", 10)
    calls, reader = _calls([_talk(50, set_up=False)])
    assert calls == [] and reader.stats()["unconfirmed"] >= 4
    assert all(len(s.records) <= 11 for s in reader.slots)


def test_noise_is_nothing():
    r = np.random.default_rng(1)
    reader = tetra.Channel(CARRIER)
    x = (r.normal(size=(240_000, 2)) @ [1, 1j]).astype(np.complex64)
    assert [*reader.push(x), *reader.end()] == [] and reader.bursts["all"] == 0
    assert [*reader.push(np.zeros(96_000, np.complex64)), *reader.end()] == []


def test_a_carrier_is_followed_faster_than_it_sends():
    import time

    x = tetra_synth.iq(tetra_synth.Carrier(talks=[_talk(80)]), 8.0)
    began = time.process_time()
    list(tetra.Channel(CARRIER).push(x))
    assert time.process_time() - began < 4.0


# --- what the network says -------------------------------------------------------------------


def _word(bits):
    return list(words.Listener().block(np.array(bits)))


def test_words_of_a_call():
    talk = _talk(slot=3, marker=41)
    (word, *rest) = _word(
        tetra_synth._resource(tetra_synth.set_up(talk), 268, False, talk, CARRIER)
    )
    band, number, offset = mac.carrier_fields(CARRIER)
    assert (word.marker, word.slots, word.carrier) == (41, (3,), (number, band, offset))
    assert (word.encrypted, word.ends_with_radios, word.speech) == (False, False, True)
    assert not word.over and not word.says_who
    assert all(w == words.Word() for w in rest)
    (word, *_) = _word(tetra_synth._resource(tetra_synth.set_up(talk), 268, True, talk, CARRIER))
    assert word == words.Word(encrypted=True, marker=41)  # and nothing else of it is read
    (word, *_) = _word(tetra_synth._resource(tetra_synth.ceased(), 124, False, None, CARRIER))
    assert word.over and word.marker is None and word.ends_with_radios is None


def test_an_allocation_at_the_end_of_a_message_in_pieces():
    talk = _talk(slot=4, marker=9)
    whole = tetra_synth._resource(tetra_synth.set_up(talk), 268, False, talk, CARRIER)
    head = mac.resource_header(0, 0x3F, 6) + mac.put(1, 24) + mac.put(9, 6) + [0, 0, 0]
    head += tetra_synth.set_up(talk)
    at = 16 + 30 + 2  # behind header, address, power and grant flags
    allocation = whole[at : at + 1 + 11 + 12 + 1 + 10]
    end = [0, 1, 1, 0, 0, *mac.put(8, 6), 0, *allocation]
    listener = words.Listener()
    (first,) = listener.block([*head, *[0] * (268 - len(head))])
    assert first.carrier is None and first.ends_with_radios is False
    (last, *_) = listener.block([*end, *[0] * (268 - len(end))])
    assert (last.marker, last.slots, last.ends_with_radios) == (9, (4,), False)
    assert list(words.Listener().block([*end, *[0] * (268 - len(end))])) == []  # no beginning


@pytest.mark.parametrize("seed", range(4))
def test_any_bits_are_survived(seed):
    r = np.random.default_rng(seed)
    listener, assigned = words.Listener(), tetra.Assigned()
    for _ in range(3_000):
        bits = r.integers(0, 2, r.choice([0, 15, 16, 40, 124, 268]))
        for word in listener.block(bits, bool(r.integers(2))):
            assigned.hear(word, CARRIER, 0.0)
    assert len(assigned.slots) <= tetra.MAX_ASSIGNED and len(assigned.barred) <= 64


def test_an_encrypted_message_takes_a_marker_back():
    assigned = tetra.Assigned()
    given = words.Word(marker=20, slots=(2,), carrier=(1, None, 0), ends_with_radios=False)
    number, band, offset = mac.carrier_fields(CARRIER)[1], *mac.carrier_fields(CARRIER)[::2]
    given.carrier = (number, band, offset)
    assigned.hear(given, CARRIER, 1.0)
    assert assigned.find(CARRIER, 2, 20) and not assigned.find(CARRIER + 25_000, 2, 20)
    assigned.hear(words.Word(encrypted=True, marker=20), CARRIER, 2.0)
    assert assigned.barred == {20: 2.0}


def _slot(channel=None):
    """Timeslot 2 of a carrier that was given to a clear call with marker 20, and is asked
    slot by slot. `say` takes (what the slot is used as, a word or speech, was it guessed)."""
    channel = channel or tetra.Channel(CARRIER)
    slot, kept, frame = channel.slots[1], [], [0]
    noise = _speech(200, 9)

    def say(use, what=None, guessed=False):
        if frame[0] % 18 == 17:
            frame[0] += 1
        f = frame[0]
        frame[0] += 1
        s = tetra._Read(4 * f * tetra.SLOT_S, "n", np.zeros(0), 4 * f + 1, use, guessed)
        if what == "speech":
            s.speech, s.good = noise[f], True
        elif what is not None:
            s.kind = "p"
            s.signals.append(np.array(tetra_synth._resource(what, 124, False, None, CARRIER)))
        got = list(slot.push(s))
        kept.extend(got)
        return got

    def give(marker=20, encrypted=False, ends=False):
        word = words.Word(encrypted, marker, None, (2,), ends, True)
        number, band, offset = mac.carrier_fields(CARRIER)[1], *mac.carrier_fields(CARRIER)[::2]
        word.carrier = (number, band, offset)
        channel.assigned.hear(word, CARRIER, 4 * frame[0] * tetra.SLOT_S)

    return say, give, kept, slot


def test_slots_whose_use_could_not_be_read():
    """They belong to the call when it is still the same one afterwards, else to nobody."""
    say, give, kept, slot = _slot()
    give()
    for guessed in (False, False, True, True, False, True, False, False):
        say(20, "speech", guessed)
    assert len(slot.records) == 8 and not slot.unsure
    for _ in range(3):
        say(20, "speech", True)  # the last ones, and then the slot is somebody else's
    say(33, "speech")
    say(33, "speech")
    (call,) = kept
    assert len(call.bursts) == 8 and slot.marker == 33 and len(slot.records) == 1
    assert say(20, "speech") == [] and slot.marker == 33  # one reading error changes nothing
    assert len(slot.records) == 1


def test_a_word_for_the_call_that_begins():
    """It comes with the first slot of the new marker, while the old one still counts."""
    say, give, _, slot = _slot()
    give()
    for _ in range(8):
        say(20, "speech")
    say(22, tetra_synth.granted(_talk(radios=True)))
    say(22, "speech")
    assert slot.marker == 22 and slot.encrypted and slot.stats["encrypted"] == 1


def test_a_set_up_heard_in_the_slot_says_nothing_about_it():
    """It invites to another call. Only a word on who may talk is about the call itself."""
    say, give, kept, slot = _slot()
    give(ends=None)
    say(20, "speech")
    say(20, tetra_synth.set_up(_talk()))
    assert slot.radios is None
    say(20, tetra_synth.granted(_talk()))
    assert slot.radios is False
    for _ in range(8):
        say(20, "speech")
    say(20, tetra_synth.set_up(_talk(radios=True)))  # when in doubt it is
    assert slot.encrypted and kept == []


def test_what_was_said_of_an_earlier_talk_does_not_count():
    """Also not when the slot is given again to the same call without a word on it."""
    say, give, _, slot = _slot()
    give()
    for _ in range(8):
        say(20, "speech")
    assert len(say(20, tetra_synth.ceased())) == 1
    give(ends=None)
    for _ in range(8):
        say(20, "speech")
    assert say(20, tetra_synth.ceased()) == [] and slot.stats["unconfirmed"] == 1


def test_the_end_of_an_encrypted_message_is_not_put_to_an_earlier_one():
    talk = _talk(slot=4, marker=9)
    head = [0, 0, 0, 0, 0, 0, 0, *mac.put(0x3F, 6), *mac.put(6, 3), *mac.put(1, 24), *mac.put(9, 6)]
    clear = [*head, 0, 0, 0, *tetra_synth.set_up(talk)]
    hidden = [*head, 0, 0, 1, *np.random.default_rng(1).integers(0, 2, 80)]
    hidden[4:6] = [1, 0]
    listener = words.Listener()
    pad = [0] * 268
    assert [w.encrypted for w in listener.block([*clear, *pad][:268])] == [False]
    assert [w.encrypted for w in listener.block([*hidden, *pad][:268])] == [True]
    end = [0, 1, 1, 0, 0, *mac.put(8, 6), 0, 1, *mac.put(0, 2), *mac.put(1, 4), 1, 1]
    assert list(listener.block([*end, *pad][:268])) == []


# --- with other channels in one stream ------------------------------------------------------

RATE = 1.024e6
CENTRE = 438.7e6
SECOND = 438_912_500.0


def test_a_call_that_another_carrier_sets_up(tmp_path):
    """Control channel on one carrier, speech on another, and a DMR channel beside them."""
    seconds = 6.0
    first, second = tetra_synth.cell(True), tetra_synth.cell(True)
    first.dl_hz, second.dl_hz, second.main_hz = CARRIER, SECOND, CARRIER
    clear = _talk(40, 3, slot=1, marker=20, set_up=False, carrier_hz=SECOND)
    hidden = _talk(40, 4, slot=2, marker=21, encrypted=True, set_up=False, carrier_hz=SECOND)
    announced = [
        tetra_synth.Talk(t.speech, t.slot, t.marker, t.frame, t.encrypted, carrier_hz=SECOND)
        for t in (clear, hidden)
    ]
    scene = [
        tetra_synth.iq(tetra_synth.Carrier(home, talks, says), seconds, RATE, snr_db=None,
                       offset_hz=home.dl_hz - CENTRE)
        for home, talks, says in ((first, [], announced), (second, [clear, hidden], []))
    ]  # fmt: skip
    beside = dmr_synth.Channel(438.6e6, 1, ("voice", "idle"), speech=SPEECH, level_db=-3)
    x = dmr_synth.scene([beside], CENTRE, RATE, seconds, 30.0)
    n = min(len(x), *map(len, scene))
    x = (x[:n] * 0.2 / np.abs(x).max() + scene[0][:n] + scene[1][:n]).astype(np.complex64)
    wanted = [live.Wanted(CARRIER, "tetra"), live.Wanted(SECOND, "tetra"), live.Wanted(438.6e6)]
    lines = []
    job = live.Recorder(tmp_path, RATE, CENTRE, wanted, lines.append)
    job.run(live.pieces_of(x, job.cutter.hop, 1_800_000_000.0))
    kept = {c["system"]: c for c in lines if c["event"] == "call"}
    call = kept["tetra"]
    assert (call["frequency_hz"], call["slot"], call["seconds"]) == (SECOND, "1", 2.4)
    path = store.find(tmp_path, call["id"])
    assert store.speech(path, "tetra") == _bursts(clear)
    assert kept["dmr"]["frequency_hz"] == 438_600_000 and kept["dmr"]["error_rate"] == 0
    state = lines[-1]["channels"]
    assert [c["system"] for c in state] == ["tetra", "tetra", "dmr"]
    assert (state[1]["encrypted"], state[0]["speech_s"]) == (1, 0)
    assert len(store.listing(tmp_path)) == len([c for c in lines if c["event"] == "call"])
    store.delete(path)
    assert not list(tmp_path.rglob("*.tetra"))


def test_how_channels_are_named():
    assert live.Wanted.parse("438.5125M") == (438.5125e6, "dmr")
    assert live.Wanted.parse(" TETRA:420.1125M ") == (420.1125e6, "tetra")
    for bad in ("p25:420M", ":420M", "tetra:", "tetra:x"):
        with pytest.raises(ValueError):
            live.Wanted.parse(bad)
    eight = [live.Wanted(420e6 + 25e3 * i, "tetra") for i in range(8)]
    assert live.channels_of(eight) == eight
    with pytest.raises(live.CallsError, match="counts as two"):
        live.channels_of([*eight, live.Wanted(438e6)])
    with pytest.raises(live.CallsError, match="twice"):
        live.channels_of([live.Wanted(438e6), live.Wanted(438e6, "tetra")])


# --- sound ----------------------------------------------------------------------------------

AMATEUR = permit.Grant("amateur", "", "amateur band", (), None, 30)


def _call(bursts):
    return tetra.Call(0.0, "3", 1, bursts, 0, 1)


def test_what_the_voice_decoder_is_given():
    speech = _speech(2)
    given = sound.TetraDecoder(Path("x")).words(
        [tetra.record(speech[0], True), None, tetra.record(speech[1], False)]
    )
    assert given.shape == (6, 138) and list(given[:, 0]) == [0, 0, 1, 1, 1, 1]
    assert (given[0:2, 1:].ravel() == speech[0]).all()
    assert (given[4:6, 1:].ravel() == speech[1]).all() and not given[2:4, 1:].any()


@pytest.mark.skipif(os.name == "nt", reason="the stand-in is a shell script")
def test_sound_through_a_stand_in(tmp_path, monkeypatch):
    """A program that writes 240 samples for each frame it reads, as ETSI's does."""
    program = tmp_path / "codecs" / "tetra-sdecoder"
    program.parent.mkdir()
    program.write_text(
        '#!/bin/sh\nn=$(($(wc -c < "$1") / 276 * 480))\nhead -c $n /dev/urandom > "$2"\n'
    )
    program.chmod(0o755)
    speech = _speech(5)
    bursts = [tetra.record(s, i != 3) for i, s in enumerate(speech)]
    about = store.keep(tmp_path, _call([*bursts, None]), HZ, 1_800_000_000.0, AMATEUR)
    with pytest.raises(sound.NoDecoder, match="TETRA is installed"):
        sound.make(tmp_path, about["id"])
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(program.parent))
    assert sound.decoders() == {"dmr": False, "tetra": True}
    made = sound.make(tmp_path, about["id"])
    assert (made["frames"], made["bad_frames"]) == (10, 2)
    with wave.open(made["sound"]) as w:
        assert (w.getframerate(), w.getnframes()) == (8000, 12 * 240)
        heard = np.frombuffer(w.readframes(9_999), "<i2")
    assert np.abs(heard[: 10 * 240]).max() > 1_000 and not heard[10 * 240 :].any()
    program.write_text("#!/bin/sh\nexit 1\n")
    with pytest.raises(sound.NoDecoder, match="usable"):
        sound.make(tmp_path, about["id"])
    program.write_text('#!/bin/sh\necho x > "$2"\n')
    with pytest.raises(sound.NoDecoder, match="samples"):
        sound.make(tmp_path, about["id"])


# --- against programs of others -------------------------------------------------------------

ETSI = os.environ.get("ETSI_CODEC")  # the folder with ETSI's four programs


def _etsi(program, *files):
    subprocess.run(
        [f"{ETSI}/{program}", *map(str, files)], check=True, capture_output=True, timeout=60
    )
    return np.fromfile(files[1], np.int16)


@pytest.mark.skipif(not os.environ.get("TETRA_RX"), reason="osmo-tetra tetra-rx not installed")
def test_osmo_tetra_finds_the_same_speech(tmp_path):
    """tetra-rx writes the slots of each usage marker as they came: they must be those that
    we keep of the clear call. With ETSI's channel decoder, also the same bits."""
    talks = demo.tetra_talks()
    for t in talks:
        t.frame += 40  # tetra-rx takes a while to find the network
    carrier = tetra_synth.Carrier(talks=talks)
    bits = tetra_synth.slot_bits(carrier, 11.0)[17 * 4 * phy.SLOT_BITS :]
    bits.tofile(tmp_path / "t.bits")
    out = subprocess.run(
        [os.environ["TETRA_RX"], "-d", str(tmp_path), str(tmp_path / "t.bits")],
        capture_output=True, text=True, timeout=120,
    ).stdout  # fmt: skip
    said = re.findall(r"TL-SDU\(CMCE\): [01]+ (D-\S+(?: \S+)?)", out)
    assert {"D-SETUP", "D-TX GRANTED", "D-TX CEASED"} <= set(said)
    assert re.search(r"Usage Marker\(\d+/U20\) ChanAlloc=Replace \(TN4/", out)  # slot 2, as a bit
    x = tetra_synth.iq(carrier, 11.0, snr_db=25.0)
    reader = tetra.Channel(carrier.cell.dl_hz)
    (ours,) = [*reader.push(x), *reader.end()]
    blocks = np.fromfile(tmp_path / "traffic_20_1.out", np.int16).reshape(-1, 690)
    places = [i for i in range(436) if i % 115]
    scrambling = 1.0 - 2.0 * coding.scramble(np.zeros(tchs.SLOT_BITS, np.uint8), SEED)
    # +127 is a 0 there, and the scrambling of the cell is gone already.
    speech, good, _ = tchs.decode(-blocks[:, places] * scrambling, SEED)
    theirs = [tetra.record(s, g) for s, g in zip(speech, good, strict=True)]
    assert [b for b in theirs if b in set(ours.bursts)] == ours.bursts == _bursts(talks[0])
    print(f"osmo-tetra: {len(ours.bursts)} slots of the clear call, all of them the same")
    if ETSI:
        frames = _etsi("cdecoder", tmp_path / "traffic_20_1.out", tmp_path / "speech")
        frames = frames.reshape(-1, 2, 138)
        read = [np.packbits(f[:, 1:].ravel()).tobytes() for f in frames if not f[1, 0]]
        mine = [b[1:] for b in ours.bursts]
        assert [b for b in read if b in set(mine)] == mine
        print(f"ETSI's channel decoder: {len(mine)} slots, every bit of them the same")


def _voice(seconds=3.0, pitch=125):
    """Something like a vowel: pulses of the vocal cords through three resonances."""
    n = round(seconds * 8000 / 480) * 480
    x = np.zeros(n)
    x[:: 8000 // pitch] = 1.0
    for hz, width in ((700, 80), (1_220, 90), (2_600, 120)):
        r = np.exp(-np.pi * width / 8000)
        ring = r ** np.arange(400) * np.sin(2 * np.pi * hz / 8000 * np.arange(1, 401))
        x = np.convolve(x, ring)[:n]
    return np.round(12_000 * x / np.abs(x).max()).astype(np.int16)


@pytest.fixture
def coded(tmp_path):
    """That voice through ETSI's speech coder: slots of 274 bits, and the file it wrote."""
    if not ETSI:
        pytest.skip("ETSI's speech coder is not here")
    _voice().tofile(tmp_path / "voice")
    frames = _etsi("scoder", tmp_path / "voice", tmp_path / "code", tmp_path / "local")
    frames = frames.reshape(-1, 138)
    assert not frames[:, 0].any() and set(np.unique(frames[:, 1:])) == {0, 1}
    return frames[:, 1:].reshape(-1, tchs.SPEECH_BITS).astype(np.uint8), tmp_path / "code"


def test_etsis_own_channel_coder(coded, tmp_path):
    """Every bit that is sent for a slot is the same. The program writes 127 for a 0 and -127
    for a 1, with a marker before each 114 of them. It fills the lower byte only: -127 is 129."""
    speech, code = coded
    blocks = _etsi("ccoder", code, tmp_path / "sent").reshape(-1, 690)
    sent = blocks[:, [i for i in range(436) if i % 115]].astype(np.int8)
    ours = coding.scramble(tchs.encode(speech, SEED), SEED)  # it knows no scrambling
    wrong = (ours[: len(sent)] != (sent < 0)).mean(axis=1)
    assert len(sent) == len(speech) >= 50 and not wrong.any(), (np.unique(sent), wrong)
    print(f"ETSI's channel coder: {len(sent)} slots, every bit of them the same")


def test_a_voice_through_etsis_own_coder(coded, tmp_path, monkeypatch):
    """Coded by ETSI's program, sent by ours, received, and made to sound: the same as if
    ETSI's decoder had been given the code directly."""
    speech, code = coded
    talk = tetra_synth.Talk(speech, slot=2, marker=20, frame=30)
    (call,), _ = _calls([talk], 7.0)
    assert call.bursts == _bursts(talk)
    about = store.keep(tmp_path, call, HZ, 1_800_000_000.0, AMATEUR)
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", os.environ["SDRDSP_TEST_VOICE_CODECS"])
    made = sound.make(tmp_path, about["id"])
    with wave.open(made["sound"]) as w:
        heard = np.frombuffer(w.readframes(w.getnframes()), "<i2")
    direct = _etsi("sdecoder", code, tmp_path / "direct")
    assert made["bad_frames"] == 0 and heard.tolist() == direct.tolist()
    middle = heard[8_000:16_000].astype(float)
    # It repeats itself after one period of 64 samples, and not after one and a half.
    same, other = (np.corrcoef(middle[lag:], middle[:-lag])[0, 1] for lag in (64, 96))
    assert same > 0.6 and same > other + 0.2 and np.abs(middle).max() > 1_000, (same, other)
    print(f"a voice of 125 Hz: {len(speech)} slots, {same:.2f} alike from period to period")


def test_no_other_system_is_opened():
    assert set(live.READERS) == set(store.FORMATS) == set(sound.PROGRAMS) == {"dmr", "tetra"}
    assert dmr.Channel.HALF_HZ < tetra.Channel.HALF_HZ


@pytest.mark.parametrize("seconds", [4.0, 4.13])
def test_tetra_stops_at_valid_samples_on_both_sides_of_a_gap(tmp_path, seconds):
    import time

    clear = _talk(30, slot=2)
    hidden = _talk(30, slot=3, marker=33, encrypted=True)
    home = tetra_synth.cell(True)
    home.dl_hz = CARRIER
    x = tetra_synth.iq(tetra_synth.Carrier(home, [clear, hidden], []), seconds, snr_db=25)
    reader = tetra.Channel(CARRIER)
    (expected,) = [*reader.push(x), *reader.end()]
    now, lines = round(time.time()), []
    wanted = [live.Wanted(CARRIER, "tetra")]
    job = live.Recorder(tmp_path, tetra.RATE, CARRIER, wanted, lines.append)

    def source():
        yield from live.pieces_of(x, job.cutter.hop, now)
        for i, (part, end, _) in enumerate(live.pieces_of(x, job.cutter.hop, now + 10)):
            yield part, end, i == 0
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        job.run(source())
    assert lines[-1]["final"] and lines[-1]["kept"] == 2
    for i, call in enumerate(reversed(store.listing(tmp_path))):
        assert call["start"] == round(now + 10 * i + expected.start, 2)
        assert store.speech(store.find(tmp_path, call["id"]), "tetra") == expected.bursts

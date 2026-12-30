"""Recording clear DMR calls: every bit of them, nothing of an encrypted one, only where allowed."""

import contextlib
import difflib
import http.server
import io
import json
import os
import re
import shlex
import subprocess
import threading
import time
import tokenize
import wave
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.__main__ import main
from sdrdsp.calls import cli, demo, dmr, dmr_voice, live, permit, sound, store, terminal
from sdrdsp.dmr import link, synth

ROOT = Path(__file__).resolve().parent.parent
HZ = 438_512_500.0  # amateur
OTHER_HZ = 451_212_500.0  # not amateur anywhere
SPEECH = demo.made_up_speech()
DASHBOARD = terminal.dashboard  # as it is, for the tests that ask one
HOME = link.SystemCode(1, 31, 5)


@pytest.fixture(autouse=True)
def box(tmp_path_factory, monkeypatch):
    """A box of its own: no switch is on, no voice decoder is there, the country is known."""
    home = tmp_path_factory.mktemp("box")
    (home / "stations.yaml").write_text("licence: {country: CH}\n")
    monkeypatch.setenv("SDRBOX_STATIONS", str(home / "stations.yaml"))
    monkeypatch.setenv("SDRBOX_LOCATION_FILE", str(home / "state" / "location.yaml"))
    monkeypatch.setenv("SDRDSP_CLEAR_TRAFFIC", str(home / "clear-traffic.toml"))
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(home / "none"))
    monkeypatch.setenv("SDR_DATA", str(home / "data"))
    for name in ("SDRBOX_LAT", "SDRBOX_LON", "SDRBOX_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        terminal, "dashboard", lambda: ("", {})
    )  # one that runs here is another box
    return home


def _calls(x, piece=9_000):
    c = dmr.Channel()
    out = [call for i in range(0, len(x), piece) for call in c.push(x[i : i + piece])]
    return [*out, *c.end()], c


def _signal(slots=("voice", "idle"), seconds=6.0, snr=20.0, seed=3, **more):
    ch = synth.Channel(HZ, 5, slots, speech=SPEECH, **more)
    return synth.scene([ch], HZ, dmr.RATE, seconds, snr, seed)


# --- reading a channel -----------------------------------------------------------------


def test_self_test():
    res = demo.demo()
    assert res["ok"] and res["calls"] >= 4 and res["encrypted_thrown_away"] >= 4


@pytest.mark.parametrize("piece", [1_000, 19_200, 400_000])
def test_every_bit_of_every_call_whatever_the_pieces(piece):
    calls, c = _calls(_signal(("voice", "voice"), 6.0), piece)
    whole = [x for x in calls if not x.unconfirmed]
    assert {x.slot for x in whole} == {"1", "2"} and len(whole) >= 5
    assert all(x.bursts == list(SPEECH[: len(x.bursts)]) for x in whole)
    assert all((x.seconds, x.colour_code, x.mode) == (1.44, 5, "repeater") for x in whole[:4])
    assert c.stats()["encrypted"] == 0


@pytest.mark.parametrize("mode", ["mobile", "direct-1", "direct-2"])
def test_a_radio_without_a_repeater(mode):
    calls, _ = _calls(_signal(mode=mode))
    assert len(calls) >= 2 and all(x.slot is None and x.mode == mode for x in calls)
    assert calls[0].bursts == list(SPEECH)


def test_late_entry_starts_with_the_first_burst_that_was_heard():
    x = _signal(seconds=3.0)[int(0.6 * dmr.RATE) :]
    calls, _ = _calls(x)
    first = calls[0].bursts
    at = SPEECH.index(first[0])
    assert 0 < at < 12 and first == list(SPEECH[at:])


def test_a_weak_signal_shows_in_the_error_rate():
    clean, _ = _calls(_signal(snr=25))
    weak, _ = _calls(_signal(snr=8, seconds=9))
    assert clean[0].error_rate == 0 and weak
    assert 0.001 < np.mean([c.error_rate for c in weak]) < 0.1


def test_lost_samples_end_the_call_and_the_next_one_is_whole():
    x = _signal(seconds=8.0)
    c = dmr.Channel()
    first = [*c.push(x[: int(0.9 * dmr.RATE)]), *c.gap()]
    rest = [*c.push(x[int(1.0 * dmr.RATE) :]), *c.end()]
    assert len(first) == 1 and 0 < first[0].seconds < 0.9
    assert any(call.bursts == list(SPEECH) for call in rest)


def test_bits_that_can_be_checked():
    bits = np.unpackbits(np.frombuffer(b"".join(SPEECH), np.uint8)).reshape(-1, 216)
    assert not dmr.bit_errors(bits).any()
    bad = bits.copy()
    bad[0, dmr._FIRST[[0, 7, 23]]] ^= 1  # three of the first frame's 24
    assert dmr.bit_errors(bad)[:3].tolist() == [3, 0, 0]


# --- encrypted calls leave nothing ------------------------------------------------------


@pytest.mark.parametrize("snr", [20.0, 9.0])
def test_nothing_of_an_encrypted_call_is_kept(snr):
    calls, c = _calls(_signal(("encrypted", "voice"), 8.0, snr, fid=0x10, system=HOME))
    assert calls and {x.slot for x in calls} == {"2"}
    assert c.stats()["encrypted"] >= 3
    assert not any(s.kept or s.waiting for s in c.slots)


def test_an_encrypted_call_that_is_entered_late():
    """Its header and privacy header went by unheard: only the speech bursts tell."""
    calls, c = _calls(_signal(("encrypted", "idle"), 2.2, fid=0x68)[int(0.5 * dmr.RATE) :])
    assert not calls and c.stats()["encrypted"] >= 1


def _burst(at, kind="speech", **more):
    return dmr._Burst(0.06 * at, 2 * at, kind, SPEECH[at % 24], colour=5, mode="repeater", **more)


def _slot(*bursts):
    slot, out = dmr._Slot(), []
    for b in bursts:
        out += slot.push(b)
    return slot, [*out, *slot._finish()]


def test_one_word_of_encryption_throws_the_whole_call_away():
    clear = [_burst(0, "header", clear=True), *[_burst(i) for i in range(1, 60)]]
    end = _burst(90, "terminator", clear=True)
    assert len(_slot(*clear[:30], _burst(30, "terminator", clear=True))[1]) == 1
    for word in (_burst(70, "encrypted"), _burst(70, "terminator", clear=False)):
        confirmed = [*clear[:20], *[_burst(i) for i in range(20, 30)]]
        slot, calls = _slot(*confirmed, dmr._Burst(1.86, 62, word.kind, clear=word.clear), end)
        assert not calls and slot.stats["encrypted"] == 1


def test_speech_that_nothing_confirms_is_not_kept():
    speech = [_burst(i) for i in range(1, 200)]
    slot, calls = _slot(*speech)
    assert not calls and slot.stats["unconfirmed"] == 1
    assert len(slot.waiting) == 0
    # A header alone does not vouch for what comes after it either.
    assert not _slot(_burst(0, "header", clear=True), *speech[:20])[1]
    # Confirmed until burst 20, then never again: the rest is thrown away.
    _, calls = _slot(*speech[:20], _burst(21, "terminator", clear=True))
    assert calls[0].bursts == [b.speech for b in speech[:20]]


def test_a_header_starts_a_new_call_when_the_end_was_not_heard():
    one = [_burst(0, "header", clear=True), *[_burst(i) for i in range(1, 12)]]
    slot = dmr._Slot()
    out = [c for b in one for c in slot.push(b)]
    slot._word(True, dmr.STRONG, 0.7)
    out += slot.push(_burst(13, "header", clear=False))
    assert len(out) == 1 and len(out[0].bursts) == 11  # the clear one before stays
    assert slot.encrypted and not slot.kept


def test_what_counts_as_protected():
    def lc(protect=0, opcode=0, fid=0, options=0):
        value = protect << 71 | opcode << 64 | fid << 56 | options << 48 | 0xABCDEF
        return np.array([value >> i & 1 for i in range(71, -1, -1)], np.uint8)

    assert dmr.says_clear(lc()) is True and dmr.says_clear(lc(opcode=3)) is True
    assert dmr.says_clear(lc(options=0x40)) is False
    assert dmr.says_clear(lc(protect=1)) is False
    assert dmr.says_clear(lc(protect=1, fid=dmr.HYTERA)) is True
    assert dmr.says_clear(lc(protect=1, fid=dmr.HYTERA, options=0x40)) is False
    assert dmr.says_clear(lc(opcode=8)) is None  # not about a call: no word either way


def test_a_long_call_comes_in_pieces(monkeypatch):
    monkeypatch.setattr(dmr, "MAX_CALL_S", 1.0)
    slot, out = dmr._Slot(), []
    for i in range(60):
        out += slot.push(_burst(i))
        if i % 6 == 5:
            slot._word(True, dmr.WEAK, 0.06 * i)
    out += slot._finish()
    assert len(out) == 4 and [c.more for c in out] == [True, True, True, False]
    assert sum(len(c.bursts) for c in out) == 60


def test_no_cipher_and_no_numbers_of_people_in_the_package():
    names = {
        token.string.lower()
        for path in (ROOT / "sdrdsp" / "calls").glob("*.py")
        for token in tokenize.generate_tokens(io.StringIO(path.read_text()).readline)
        if token.type == tokenize.NAME
    }
    banned = r"decrypt|decipher|rc4|aes|keystream|talk_?group|^(dst|src|alias|key_)|_key"
    assert len(names) > 300 and not [n for n in names if re.search(banned, n)]


# --- where it is allowed ------------------------------------------------------------------


def _switch(box, text):
    (box / "clear-traffic.toml").write_text(text)


ON = 'enabled = true\nwho = "HB9XYZ"\nreason = "network of our club"\n'


def test_amateur_bands_need_no_switch():
    assert permit.grant(HZ).kind == "amateur"
    assert permit.grant(145.6e6).kind == "amateur"
    for hz in (OTHER_HZ, 440e6, 429.999e6, 446.1e6):  # half a channel outside is outside
        with pytest.raises(permit.NotAllowed, match="not in an amateur band"):
            permit.grant(hz)


def test_amateur_bands_follow_the_country(box):
    (box / "stations.yaml").write_text("licence: {country: US}\n")
    assert permit.grant(442e6).kind == "amateur" and permit.grant(147e6).kind == "amateur"
    (box / "stations.yaml").write_text("{}\n")  # not known: what all regions share
    assert permit.grant(145e6).kind == "amateur"
    with pytest.raises(permit.NotAllowed):
        permit.grant(147e6)


def test_the_permanent_switch(box):
    _switch(box, ON)
    got = permit.grant(OTHER_HZ)
    assert (got.kind, got.who, got.reason) == ("permanent", "HB9XYZ", "network of our club")
    _switch(box, ON + 'channels = ["451.2125M"]\nkeep_days = 5\n')
    assert permit.grant(OTHER_HZ + 900).keep_s == 5 * 86400
    with pytest.raises(permit.NotAllowed):
        permit.grant(OTHER_HZ + 12_500)


@pytest.mark.parametrize(
    "text",
    [
        "",
        ON.replace("true", "false"),
        ON.replace("true", '"yes"'),
        "enabled = true\n",
        'enabled = true\nwho = "HB9XYZ"\n',
        'enabled = true\nwho = "HB9XYZ"\nreason = "  "\n',
        ON + "everything = true\n",
        ON + "keep_days = 4000\n",
        ON + 'channels = "451M"\n',
        ON + 'channels = ["nowhere"]\n',
        ON + "x" * permit.MAX_BYTES,
        "not toml",
    ],
)
def test_a_switch_with_a_mistake_opens_nothing(box, text):
    _switch(box, text)
    with pytest.raises(permit.NotAllowed):
        permit.grant(OTHER_HZ)
    assert permit.state()["permanent"] is None
    assert permit.grant(HZ).kind == "amateur"


def test_test_mode_ends_by_itself():
    now = 1_800_000_000.0
    permit.start_test("HB9XYZ", "setting up our own repeater", 2, ["451.2125M"], now)
    got = permit.grant(OTHER_HZ, now + 60)
    assert got.kind == "test" and got.until == now + 7200 and got.keep_s == permit.TEST_KEEP_S
    with pytest.raises(permit.NotAllowed):
        permit.grant(452e6, now + 60)
    for later in (now + 7200, now + 1e6, now - 3600):  # also when the clock jumps back
        with pytest.raises(permit.NotAllowed):
            permit.grant(OTHER_HZ, later)
    permit.stop_test()
    permit.stop_test()
    with pytest.raises(permit.NotAllowed):
        permit.grant(OTHER_HZ, now + 60)


def test_test_mode_cannot_be_made_to_last():
    now = 1_800_000_000.0
    for hours in (0, -1, 24.1, float("nan"), "2"):
        with pytest.raises(permit.NotAllowed, match="at most 24"):
            permit.start_test("HB9XYZ", "a reason", hours, now=now)
    for who, why in (("", "a reason"), ("HB9XYZ", ""), ("HB9XYZ", "x" * 300), ("a\nb", "why not")):
        with pytest.raises(permit.NotAllowed):
            permit.start_test(who, why, 1, now=now)
    permit.start_test("HB9XYZ", "a reason", 1, now=now)
    path = permit.test_file()
    doc = json.loads(path.read_text())
    path.write_text(json.dumps({**doc, "until": now + 1e9}))
    assert permit.test_mode(now + 5) is None
    path.write_text("[" * 5000)
    assert permit.test_mode(now + 5) is None


def test_state_says_what_is_on(box):
    _switch(box, ON + "surprise = 1\n")
    now = 1_800_000_000.0
    permit.start_test("HB9XYZ", "a reason", 1, now=now)
    got = permit.state(now + 1)
    assert "surprise" in got["trouble"] and got["permanent"] is None
    assert got["test"]["who"] == "HB9XYZ" and [430_000_000, 440_000_000] in got["amateur_bands"]
    json.dumps(got, allow_nan=False)


# --- on the disk --------------------------------------------------------------------------


def _call(start=0.0, slot="1", bursts=SPEECH):
    return dmr.Call(start, slot, 5, "repeater", list(bursts), 3)


AMATEUR = permit.Grant("amateur", reason="amateur band")


def test_a_call_on_the_disk(tmp_path):
    began = 1_800_000_000.0
    a = store.keep(tmp_path, _call(bursts=[SPEECH[0], None, SPEECH[2]]), HZ, began, AMATEUR)
    b = store.keep(tmp_path, _call(), HZ, began, AMATEUR)
    assert a["id"] != b["id"] and b["id"].endswith("-2")
    path = store.find(tmp_path, a["id"])
    assert store.speech(path) == [SPEECH[0], None, SPEECH[2]]
    assert a["missed_s"] == 0.06 and a["until"] == began + 30 * 86400
    assert {c["id"] for c in store.listing(tmp_path, now=began)} == {a["id"], b["id"]}
    assert not any(c["sound"] for c in store.listing(tmp_path, now=began))
    store.delete(path)
    assert [c["id"] for c in store.listing(tmp_path, now=began)] == [b["id"]]


@pytest.mark.parametrize("bad", ["", "x", "../a/b", "2026-12-26/../../x", "2026-12-26/x", 5, None])
def test_only_names_of_calls_reach_the_disk(tmp_path, bad):
    with pytest.raises(store.StoreError):
        store.find(tmp_path, bad)


def test_tidy_deletes_by_time_and_by_size(tmp_path):
    began = 1_800_000_000.0
    test = permit.Grant("test", keep_s=permit.TEST_KEEP_S)
    old = store.keep(tmp_path, _call(), HZ, began, test)
    ids = [store.keep(tmp_path, _call(), HZ, began + i, AMATEUR)["id"] for i in range(1, 4)]
    assert store.tidy(tmp_path, began + 60) == 0
    assert store.tidy(tmp_path, began + 4 * 86400) == 1  # test mode's are gone after 3 days
    with pytest.raises(store.StoreError):
        store.find(tmp_path, old["id"])
    one = store._size(store.find(tmp_path, ids[-1]))
    assert store.tidy(tmp_path, began + 60, most=2 * one + 5) == 1
    assert [c["id"] for c in store.listing(tmp_path, now=began)] == ids[:0:-1]  # the oldest went
    assert store.tidy(tmp_path, began + 40 * 86400) == 2
    assert not list(tmp_path.iterdir())


def _past_and_fresh(folder):
    """A test call whose 3 days were over a minute ago, and one of a minute ago."""
    grant = permit.Grant("test", keep_s=permit.TEST_KEEP_S)
    began = time.time() - 60
    past = store.keep(folder, _call(), HZ, began - permit.TEST_KEEP_S, grant)
    return past["id"], store.keep(folder, _call(), HZ, began, grant)["id"]


def test_the_list_deletes_what_is_past_its_time(tmp_path):
    """The recorder may have stopped days ago: nobody else would do it."""
    past, fresh = _past_and_fresh(tmp_path)
    got = cli.answer(["list", f"--folder={tmp_path}"])
    assert [c["id"] for c in got["calls"]] == [fresh] and got["total"] == 1
    assert [d.name for d in tmp_path.iterdir()] == [fresh.split("/")[0]] and past not in str(got)


def test_a_call_past_its_time_is_not_shown_where_it_can_not_be_deleted(tmp_path, monkeypatch):
    past, fresh = _past_and_fresh(tmp_path)

    def refused(path):
        raise PermissionError(path)

    monkeypatch.setattr(store, "delete", refused)
    assert [c["id"] for c in cli.answer(["list", f"--folder={tmp_path}"])["calls"]] == [fresh]
    assert store.find(tmp_path, past).exists()


def test_a_call_past_its_time_is_not_played(tmp_path):
    past, fresh = _past_and_fresh(tmp_path)
    with pytest.raises(store.StoreError, match="no such call"):
        sound.make(tmp_path, past)
    with pytest.raises(sound.NoDecoder):  # this one could be, with a voice decoder
        sound.make(tmp_path, fresh)


def test_beside_the_recorder_only_what_is_past_its_time_is_deleted(tmp_path, monkeypatch):
    """`tidy` belongs to the recorder. What it alone judges stays: files that can not be
    read, calls over the limits, an empty folder that the next call goes to."""
    past, fresh = _past_and_fresh(tmp_path)
    broken = tmp_path / fresh.split("/")[0] / "000000-438.51250-1.json"
    broken.write_text("{")
    (tmp_path / "2020-01-01").mkdir()
    monkeypatch.setattr(store, "MAX_CALLS", 1)
    assert store.expire(tmp_path) == 1 and store.expire(tmp_path) == 0
    assert broken.exists() and store.find(tmp_path, fresh) and (tmp_path / "2020-01-01").is_dir()
    with pytest.raises(store.StoreError):
        store.find(tmp_path, past)


def test_other_files_in_the_folder_are_left_alone(tmp_path):
    (tmp_path / "2026-12-26").mkdir()
    (tmp_path / "2026-12-26" / "notes.json").write_text("{}")
    (tmp_path / "mine.txt").write_text("x")
    assert store.tidy(tmp_path) == 0 and store.listing(tmp_path) == []
    assert (tmp_path / "2026-12-26" / "notes.json").exists() and (tmp_path / "mine.txt").exists()


def test_a_file_that_is_no_call(tmp_path):
    magic = store.FORMATS["dmr"][0]
    for data in (b"", magic, magic + b"\x01" * 27, b"RIFF" + b"\x00" * 60):
        with pytest.raises(store.StoreError):
            store.unpack(data)


# --- cutting channels out of a radio's stream ------------------------------------------------


@pytest.mark.parametrize("rate", [48_000, 1.024e6, 2.5e6, 2.4e6])
def test_channels_come_out_without_a_seam(rate):
    offsets = [0.0] if rate == 48_000 else [-203_125.0, 0.0, 318_750.0]
    cutter = live.Channelizer(rate, map(live.Wanted, offsets))
    n = 4 * cutter.hop
    t = np.arange(n) / rate
    x = sum(np.exp(2j * np.pi * (o + 1_200) * t) for o in offsets).astype(np.complex64)
    out = [cutter.push(x[i : i + cutter.hop]) for i in range(0, n, cutter.hop)]
    for c in range(len(offsets)):
        y = np.concatenate([o[c] for o in out])[2_500:]
        hz = np.angle(y[1:] * y[:-1].conj()) * dmr.RATE / (2 * np.pi)
        assert len(out[0][c]) == 19_200 and np.abs(np.abs(y) - 1).max() < 0.02
        assert np.abs(hz - 1_200).max() < 30  # no jump of phase from block to block


def test_channels_that_cannot_be_cut():
    with pytest.raises(live.CallsError, match="outside"):
        live.Channelizer(1e6, [live.Wanted(499_000)])
    with pytest.raises(live.CallsError, match="multiple of 20"):
        live.Channelizer(1_000_001, [live.Wanted(0)])
    with pytest.raises(live.CallsError, match="more than the radio"):
        live.middle([438e6, 439e6], 1e6)
    at = live.middle([438.5e6, 438.6e6, 438.55e6], 1e6)
    assert all(abs(at - c) >= 25_000 for c in (438.5e6, 438.6e6, 438.55e6))


RATE = 1.024e6
CENTRE = 438.6e6


def _wide(seconds=5.0):
    channels = [
        synth.Channel(HZ, 1, ("voice", "encrypted"), fid=0x10, speech=SPEECH),
        synth.Channel(438.7e6, 3, ("idle", "voice"), speech=SPEECH),
    ]
    return synth.scene(channels, CENTRE, RATE, seconds, 20, 5)


@pytest.fixture(scope="module")
def wide():
    return _wide()


def _recorder(folder, lines, channels=(HZ, 438.7e6), centre=CENTRE, **more):
    wanted = [live.Wanted(hz) for hz in channels]
    return live.Recorder(folder, RATE, centre, wanted, lines.append, **more)


def test_two_channels_of_a_wide_signal(tmp_path, wide):
    lines = []
    job = _recorder(tmp_path, lines)
    total = job.run(live.pieces_of(wide, job.cutter.hop, 1_800_000_000.0))
    calls = [x for x in lines if x["event"] == "call"]
    assert total["kept"] == len(calls) >= 4 and total["not_allowed"] == 0
    assert {(c["frequency_hz"], c["slot"]) for c in calls} == {
        (438_512_500, "1"),
        (438_700_000, "2"),
    }
    assert all(c["error_rate"] == 0 and c["allowed"] == "amateur" for c in calls)
    first = min(calls, key=lambda c: c["start"])
    assert abs(first["start"] - 1_800_000_000.13) < 0.1
    assert store.speech(store.find(tmp_path, first["id"])) == list(SPEECH)
    state = lines[-1]["channels"][0]
    assert state["encrypted"] >= 2 and state["colour_code"] == 1
    kept = {p.suffix for p in tmp_path.rglob("*") if p.is_file()}
    assert kept == {".json", ".dmr"}
    text = json.dumps(lines)
    assert not re.search(r"talkgroup|source|address|radio_id", text)


def test_a_channel_that_is_not_allowed_never_starts(tmp_path):
    with pytest.raises(permit.NotAllowed):
        _recorder(tmp_path, [], [OTHER_HZ], OTHER_HZ - 1e5)
    for channels in ([], [HZ, HZ], [HZ + i * 12_500 for i in range(17)]):
        with pytest.raises(live.CallsError):
            _recorder(tmp_path, [], channels)


def test_recording_ends_with_test_mode(tmp_path, wide, monkeypatch):
    """The same signal, as if it were outside the amateur bands, while test mode runs out."""
    monkeypatch.setattr(permit, "amateur_bands", lambda: ())
    clock = [1_800_000_000.0]
    permit.start_test("HB9XYZ", "a reason", 1, now=clock[0])
    lines = []
    job = _recorder(tmp_path, lines, clock=lambda: clock[0])

    def pieces():
        for i, piece in enumerate(live.pieces_of(wide, job.cutter.hop, clock[0])):
            if i == 7:
                clock[0] += 3600  # over
            yield piece[0], clock[0] + 0.4 * i, piece[2]

    total = job.run(pieces())
    kept = [x for x in lines if x["event"] == "call"]
    assert kept and all(c["allowed"] == "test" and c["start"] < 1_800_000_010 for c in kept)
    assert any(x.get("state") == "ended" for x in lines)
    assert total["kept"] == len(kept) == len(store.listing(tmp_path, now=clock[0]))


class _Radio:
    """Gives the same signal over and over; may lose samples or break."""

    def __init__(self, x, breaks_at=None):
        self.x, self.at, self.breaks_at, self.closed = x, 0, breaks_at, False
        self.stopping, self.lost = threading.Event(), 0
        self.loss = self

    def counts(self):
        return {"overflows": self.lost} if self.lost else {}

    def read(self, n):
        if self.breaks_at is not None and self.at >= self.breaks_at:
            raise RuntimeError("the radio was unplugged")
        part = self.x[self.at : self.at + n]
        self.at += n
        return np.concatenate([part, np.zeros(n - len(part), np.complex64)])

    def close(self):
        self.closed = True


def test_a_radio_is_read_in_a_thread_and_closed(tmp_path, wide):
    lines, radio = [], _Radio(wide)
    job = _recorder(tmp_path, lines)
    pieces = live.Pieces(radio, job.cutter.hop, 4.8)
    slow = iter(pieces)

    def patient():
        for piece in slow:
            yield piece
            time.sleep(0)

    total = job.run(patient(), lambda: pieces.left_out)
    assert radio.closed and not pieces.thread.is_alive()
    assert total["kept"] >= 1 or pieces.left_out  # a made-up radio is faster than real time


def test_a_computer_that_is_too_slow_says_so(wide):
    radio = _Radio(wide)
    pieces = live.Pieces(radio, 1000, 20)  # 50 pieces, nobody takes them
    pieces.thread.start()
    pieces.thread.join(5) if pieces.left_out else time.sleep(0.3)
    assert pieces.left_out >= 50 - live.WAITING - 1
    got = list(p[2] for p in _drain(pieces))
    assert not any(got[: live.WAITING])
    radio.stopping.set()


def _drain(pieces):
    while isinstance(item := pieces.ready.get(timeout=2), tuple):
        yield item


def test_lost_samples_are_marked(wide):
    radio = _Radio(wide)
    pieces = live.Pieces(radio, 1000, 2)
    read = radio.read

    def losing(n):
        radio.lost += radio.at == 2000
        return read(n)

    radio.read = losing
    assert [p[2] for p in pieces] == [False, False, True, False, False]


def test_a_radio_that_breaks_ends_the_job(wide):
    radio = _Radio(wide, breaks_at=3000)
    with pytest.raises(RuntimeError, match="unplugged"):
        list(live.Pieces(radio, 1000))
    assert radio.closed


# --- sound -------------------------------------------------------------------------------------


def test_without_a_voice_decoder_the_call_is_still_kept(tmp_path):
    about = store.keep(tmp_path, _call(), HZ, time.time(), AMATEUR)
    says = "calls codecs dmr" if sound.WINDOWS else "13-voice-codecs"
    with pytest.raises(sound.NoDecoder, match=says):
        sound.make(tmp_path, about["id"])
    with pytest.raises(sound.NoDecoder, match="not a usable"):
        broken = tmp_path / "libmbe.so"
        broken.write_bytes(b"no library")
        sound.Decoder(broken)


def test_every_bit_of_a_frame_has_its_place():
    """The layout that mbelib takes: 24, 23, 11 and 14 bits, each used once."""
    assert len(set(sound.LAYOUT)) == 72
    assert [sum(row == r for row, _ in sound.LAYOUT) for r in range(4)] == [24, 23, 11, 14]
    assert [sound.LAYOUT[i] for i in dmr._FIRST] == [(0, k) for k in range(23, -1, -1)]


def test_sound_is_made_beside_the_radio(tmp_path, monkeypatch):
    """The recorder goes on while a decoder works, and tells of a call when its sound is there."""
    lines, working = [], threading.Event()

    def make(folder, call_id, *, cancel):
        working.wait(5)
        if call_id.endswith("bad"):
            raise sound.NoDecoder("gave up")
        return {"frames": 72, "bad_frames": 1}

    monkeypatch.setattr(sound, "make", make)
    maker = live.SoundMaker(tmp_path, lines.append)
    maker.add({"id": "good"})
    maker.add({"id": "bad"})
    assert not lines
    working.set()
    maker.close()
    assert lines[0] == {"id": "good", "frames": 72, "bad_frames": 1}
    assert lines[1]["sound_error"] == "gave up"


def _codecs() -> Path | None:
    """The real decoder, where CI (or a developer) has built it."""
    folder = os.environ.get("SDRDSP_TEST_VOICE_CODECS")
    return Path(folder) if folder else None


needs_decoder = pytest.mark.skipif(
    _codecs() is None, reason="needs a voice decoder: SDRDSP_TEST_VOICE_CODECS names its folder"
)


def _harmonic_share(x: np.ndarray, pitch: float) -> float:
    """How much of the sound's power lies on multiples of the pitch."""
    n = 1 << 16
    power = np.abs(np.fft.rfft(x * np.hanning(len(x)), n)) ** 2
    f = np.fft.rfftfreq(n, 1 / sound.SAMPLE_RATE)
    away = np.abs(f - pitch * np.maximum(1, np.round(f / pitch)))
    return float(power[away < 0.08 * pitch].sum() / power.sum())


@needs_decoder
@pytest.mark.parametrize("number", [20, 50, 90])
def test_the_real_decoder_gives_the_pitch_that_was_sent(number, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(_codecs()))
    d = sound.Decoder()
    one = dmr_voice.vowel(number)[0]
    x = np.concatenate([d.burst(one) for _ in range(30)])[4800:].astype(float)
    pitch = dmr_voice.pitch_hz(number)
    others = [_harmonic_share(x, pitch * k) for k in np.linspace(1.1, 1.9, 33)]
    assert d.bad == 0 and x.std() > 300
    assert _harmonic_share(x, pitch) > 0.9 > 0.5 > np.median(others)


@needs_decoder
def test_from_the_antenna_to_a_wav_file(tmp_path, monkeypatch):
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(_codecs()))
    ch = synth.Channel(HZ, 1, ("voice", "encrypted"), fid=0x10, speech=dmr_voice.vowel(50))
    x = synth.scene([ch], HZ + 1e5, 250e3, 5, 20, 5)
    lines = []
    job = live.Recorder(tmp_path, 250e3, HZ + 1e5, [live.Wanted(HZ)], lines.append)
    job.run(live.pieces_of(x, job.cutter.hop, time.time()))
    calls = [c for c in lines if c["event"] == "call"]
    assert len(calls) >= 2 and all(c["bad_frames"] == 0 for c in calls)
    whole = next(c for c in calls if c["frames"] == 72)
    with wave.open(str(store.find(tmp_path, whole["id"]).with_suffix(".wav"))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (8000, 1, 72 * 160)
        sent = np.frombuffer(w.readframes(1 << 20), "<i2").astype(float)
    assert _harmonic_share(sent[2400:], dmr_voice.pitch_hz(50)) > 0.9
    assert store.listing(tmp_path)[0]["sound"]


@needs_decoder
def test_a_missed_burst_is_silence(monkeypatch):
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(_codecs()))
    assert not sound.Decoder().burst(None).any()


# --- against dsd-fme, and on a real repeater -------------------------------------------------

DSD_FME = os.environ.get("DSD_FME_VOICE")  # both from scripts/ci/voice-codecs.sh
SAMPLE = os.environ.get("DMR_SAMPLE")
needs_dsd_fme = pytest.mark.skipif(not DSD_FME, reason="dsd-fme (DSD_FME_VOICE) not built")


def _dsd_fme_log(iq: np.ndarray, folder: Path) -> str:
    """What dsd-fme says about a signal, without its colours."""
    audio = np.angle(iq[1:] * iq[:-1].conj()) * dmr.RATE / (2 * np.pi) * 5
    return re.sub(r"\x1b\[[0-9;]*m", "", _run_dsd_fme(audio, folder))


def _run_dsd_fme(audio: np.ndarray, folder: Path) -> str:
    path = folder / "discriminator.wav"
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(dmr.RATE)
        out.writeframes(audio.astype("<i2").tobytes())
    done = subprocess.run(
        [DSD_FME, "-fs", "-Z", "-i", str(path), "-o", "null"],
        cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=120, check=True,
    )  # fmt: skip
    return done.stderr.decode(errors="replace")


def _dsd_fme(audio: np.ndarray, folder: Path) -> list[str]:
    """The 49 bits of every speech frame that dsd-fme reads, in hexadecimal digits."""
    return re.findall(r"AMBE (\w{14}) err = ", _run_dsd_fme(audio, folder))


def _hex(bits) -> str:
    return np.packbits(np.asarray(bits, np.uint8)).tobytes().hex().upper()


def _our_frames(calls) -> list[str]:
    out = []
    for call in calls:
        d = sound.Decoder()
        for speech in filter(None, call.bursts):
            for bits in np.unpackbits(np.frombuffer(speech, np.uint8)).reshape(3, 72):
                d._one(bits)
                out.append(_hex(list(d.data)))
    return out


@needs_decoder
@needs_dsd_fme
def test_dsd_fme_reads_the_same_speech(tmp_path, monkeypatch):
    """Two receivers, the same 49 bits in every frame, and those that were sent."""
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(_codecs()))
    r = np.random.default_rng(1)
    sent = [dmr_voice.anything(r) for _ in range(72)]
    frames = [dmr_voice.frame(*numbers) for numbers in sent]
    speech = tuple(dmr_voice.burst(*frames[i : i + 3]) for i in range(0, 72, 3))
    iq = synth.baseband(synth.Channel(HZ, 7, ("voice", "idle"), speech=speech), 8.0)
    ours = _our_frames([c for c in _calls(iq)[0] if len(c.bursts) == 24])
    want = [_hex(dmr_voice.packed(*numbers)) for numbers in sent]
    assert ours == want * (len(ours) // 72) and len(ours) >= 3 * 72
    # dsd-fme takes some symbols of a made-up signal wrong: about one bit in a hundred. With
    # another order of the bits, half of them would differ.
    audio = np.angle(iq[1:] * iq[:-1].conj()) * dmr.RATE / (2 * np.pi) * 5
    theirs = [int(x, 16) for x in _dsd_fme(audio, tmp_path)]
    differ = min(
        np.mean([(x ^ int(want[(i + shift) % 72], 16)).bit_count() for i, x in enumerate(theirs)])
        for shift in range(72)
    )
    print(f"{len(theirs)} frames in dsd-fme, {differ:.2f} of 49 bits differ")
    assert len(theirs) >= 3 * 72 and differ < 1.5


@needs_decoder
@needs_dsd_fme
@pytest.mark.skipif(not SAMPLE, reason="needs the DMR sample of DSDcc's source package")
def test_a_real_call_off_the_air(tmp_path, monkeypatch):
    """A repeater that DSDcc's authors recorded: how clean it is, and that dsd-fme agrees."""
    monkeypatch.setenv("SDRDSP_VOICE_CODECS", str(_codecs()))
    audio = np.fromfile(SAMPLE, "<i2")
    iq = np.exp(2j * np.pi / dmr.RATE * np.cumsum(audio * (1944 / 13_000)))
    calls, c = _calls(iq)
    assert c.stats() == {"encrypted": 0, "unconfirmed": 0, "closed_data": 0} and c.colour == 4
    assert {x.slot for x in calls} == {"2"} and sum(x.seconds for x in calls) > 19
    assert all(x.missed == 0 and x.error_rate < 0.005 for x in calls)
    ours, theirs = _our_frames(calls), _dsd_fme(audio, tmp_path)
    pairs = difflib.SequenceMatcher(None, ours, theirs, autojunk=False).get_matching_blocks()
    same = sum(p.size for p in pairs)
    print(f"{len(ours)} frames here, {len(theirs)} in dsd-fme, {same} the same")
    assert same > 0.9 * max(len(ours), len(theirs))


# --- the command line -----------------------------------------------------------------------------


def _run(capsys, *argv):
    try:
        main(["calls", *map(str, argv)])
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def test_command_line(tmp_path, capsys, wide):
    assert _run(capsys, "demo")[1]["ok"]
    code, got = _run(capsys, "allowed")
    assert (
        code == 0
        and got["voice_decoders"] == {"dmr": False, "tetra": False}
        and got["test"] is None
    )
    meta = sigmf_io.write_samples(tmp_path / "rec", wide, RATE, CENTRE)
    out = tmp_path / "kept"
    code, got = _run(capsys, "read", meta, "--freq", "438.5125M", "--folder", out)
    assert code == 0 and got["kept"] == len(got["calls"]) >= 2
    code, got = _run(capsys, "list", "--folder", out)
    call_id = got["calls"][0]["id"]
    assert _run(capsys, "sound", call_id, "--folder", out)[0] == 2
    assert _run(capsys, "delete", call_id, "--folder", out)[1] == {"deleted": [call_id]}
    assert _run(capsys, "delete", call_id, "--folder", out)[0] == 2
    code, got = _run(capsys, "read", meta, "--freq", "451.2125M", "--folder", out)
    assert code == 2 and "not in an amateur band" in got["error"]
    code, got = _run(capsys, "live", "rtlsdr", "--freq", "451.2125M")
    assert code == 2 and "not in an amateur band" in got["error"]


def test_switches_on_the_command_line(box, capsys):
    who = ["--who", "HB9XYZ", "--reason", 'our "own" network, Zürich']
    code, got = _run(capsys, "test", "start", "--hours", 3, "--freq", "451.2125M", *who)
    assert code == 0 and got["test"]["channels"] == [OTHER_HZ]
    assert permit.grant(OTHER_HZ).kind == "test"
    assert _run(capsys, "test", "stop")[1]["test"] is None
    assert _run(capsys, "test", "start", "--hours", 48, *who)[0] == 2

    code, got = _run(capsys, "switch", "on", *who)  # nobody said yes
    assert code == 2 and not (box / "clear-traffic.toml").exists()
    code, got = _run(capsys, "switch", "on", "--yes", "--keep-days", 90, *who)
    assert code == 0 and got["permanent"]["reason"] == 'our "own" network, Zürich'
    assert permit.grant(OTHER_HZ).keep_s == 90 * 86400
    for bad in (["--keep-days", 0, *who], ["--who", "HB9XYZ"], ["--freq", "x", *who]):
        assert _run(capsys, "switch", "on", "--yes", *bad)[0] == 2
    assert permit.grant(OTHER_HZ).keep_s == 90 * 86400  # a refusal leaves it as it was
    assert _run(capsys, "switch", "off")[1]["permanent"] is None


class _Typed(io.StringIO):
    """Somebody at a terminal, who types these lines."""

    def isatty(self):
        return True


def _type(monkeypatch, capsys, words, *lines):
    """The exit code of a command typed in a terminal, and all that it said there."""
    screen = _Typed()
    monkeypatch.setattr("sys.stdin", _Typed("".join(f"{line}\n" for line in lines)))
    monkeypatch.setattr("sys.stderr", screen)
    monkeypatch.setattr("sys.stdout", screen)
    try:
        main(["calls", *words.split()])
        code = 0
    except SystemExit as exc:
        code = exc.code
    return code, screen.getvalue()


def test_the_permanent_switch_asks_for_what_is_missing(box, monkeypatch, capsys):
    """As it went on the first real box: "yes" was typed before the name was asked for."""
    lines = [
        "yes",
        "Max",
        "",
        '"our own network"',
        "451.2125",
        "451.2125M; 451.4 MHz",
        "Max",
        "yes",
    ]
    code, said = _type(monkeypatch, capsys, "switch on", *lines)
    assert code == 0 and "{" not in said
    order = ["offence", "Who answers", "first the name", "Why listening", "is missing", "Which channels",
             "between 1 MHz", "451.21250 MHz, 451.40000 MHz", "30 days", "word yes", "is on", "no voice decoder"]  # fmt: skip
    places = [said.lower().index(part.lower()) for part in order]
    assert places == sorted(places)
    assert str(box / "clear-traffic.toml") in said
    opened = permit.permanent()
    assert (opened.who, opened.reason) == ("Max", "our own network")
    assert opened.channels == (451.2125e6, 451.4e6)

    code, said = _type(monkeypatch, capsys, "switch off")
    assert code == 0 and "is off now" in said and permit.permanent() is None
    code, said = _type(monkeypatch, capsys, "switch off")
    assert code == 0 and "was not on here" in said and str(box / "clear-traffic.toml") in said


@pytest.mark.parametrize(
    "lines",
    [
        [],  # Ctrl+D, or Ctrl+C on Windows
        ["Max"],
        ["Max", "our own network", "", "no"],
        ["Max", "our own network", "", ""],
        ["Max", "our own network", "", "Max", "HB9XYZ", "ok"],
        ["x", "x", "x", "x"],
    ],
)
def test_without_a_yes_nothing_is_switched_on(box, monkeypatch, capsys, lines):
    code, said = _type(monkeypatch, capsys, "switch on", *lines)
    assert code == 2 and said.endswith("Not done: nothing was changed\n")
    assert not (box / "clear-traffic.toml").exists()


def test_test_mode_asks_too(monkeypatch, capsys):
    code, said = _type(monkeypatch, capsys, "test start --hours 3", "HB9XYZ", "a new repeater", "")
    assert code == 0 and "on for 3 hours" in said and "yes" not in said
    assert permit.grant(OTHER_HZ).reason == "a new repeater"
    assert _type(monkeypatch, capsys, "test stop")[0] == 0 and permit.test_mode() is None


def test_a_script_is_told_the_whole_command(box, capsys):
    """Not in a terminal there is nobody to ask."""
    for words, whole in ((["switch", "on"], "calls switch on --who"), (["test", "start"], "calls test start --who")):  # fmt: skip
        with pytest.raises(SystemExit) as code:
            main(["calls", *words])
        out = capsys.readouterr()
        assert code.value.code == 2 and "who (the person" in json.loads(out.out)["error"]
        line = next(line for line in out.err.splitlines() if whole in line)
        # What it shows is a command that works.
        argv = shlex.split(line)[shlex.split(line).index("calls") :]
        with contextlib.suppress(SystemExit):
            main([*argv, *(["--yes"] if words[0] == "switch" else [])])
        assert permit.grant(OTHER_HZ).kind == {"switch": "permanent", "test": "test"}[words[0]]
        capsys.readouterr()
        permit.switch_off()


def test_the_dashboards_own_request_asks_nobody(monkeypatch):
    """It may have been started in a terminal, whose keyboard is not for this."""
    monkeypatch.setattr("sys.stdin", _Typed("HB9XYZ\nour network\n\n"))
    monkeypatch.setattr("sys.stderr", _Typed())
    with pytest.raises(permit.NotAllowed, match="missing"):
        cli.answer(["test", "start"])
    assert cli.answer(["test", "start", "--who=HB9XYZ", "--reason=our network"])["test"]


@pytest.mark.skipif(os.name == "nt", reason="there is no sudo on Windows")
def test_who_may_not_write_it_hears_so_before_any_question(box, monkeypatch, capsys):
    (box / "etc").mkdir(mode=0o500)
    if os.geteuid() == 0:  # may write everywhere
        monkeypatch.setattr("os.access", lambda *_: False)
    monkeypatch.setenv("SDRDSP_CLEAR_TRAFFIC", str(box / "etc" / "sdrdsp" / "clear-traffic.toml"))
    code, said = _type(monkeypatch, capsys, "switch on", "HB9XYZ")
    assert code == 2 and "sudo sdrdsp calls switch on" in said and "Who answers" not in said


@pytest.fixture
def running(monkeypatch):
    """A dashboard on this computer that answers with `running.says`."""

    class Answer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            code, body = self.server.says
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Answer) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        monkeypatch.setattr(terminal, "dashboard", DASHBOARD)
        monkeypatch.setenv("SDRBOX_URL", f"http://127.0.0.1:{server.server_port}")
        yield server
        server.shutdown()


def test_it_says_whether_the_dashboard_reads_the_same_switch(box, running, monkeypatch, capsys):
    """A second copy of the program on Windows has settings of its own."""
    mine, other = str(permit.switch_file()), str(box / "other" / "clear-traffic.toml")
    how = {"open": "start C:\\other\\sdr-shell.cmd"}
    typed = "switch on --who HB9XYZ --reason club --yes"
    running.says = 200, {"allowed": {"switch_file": mine}}
    code, said = _type(monkeypatch, capsys, typed)
    assert code == 0 and "reads it." in said and "NOT" not in said
    running.says = 200, {"allowed": {"switch_file": other}, "terminal": how}
    code, said = _type(monkeypatch, capsys, typed)
    assert code == 0 and f"does NOT read it. It looks in {other}" in said
    assert ("start C:\\other\\sdr-shell.cmd" in said) == sound.WINDOWS
    # It is also said before the yes, while there is time to go to the other copy.
    code, said = _type(monkeypatch, capsys, "switch on --who HB9XYZ --reason club", "no")
    assert code == 2 and said.index("NOT read it") < said.index("Type yes")
    assert "NOT read it" in _type(monkeypatch, capsys, "switch off")[1]
    running.says = 200, {"demo": True}
    assert "reads no switch" in _type(monkeypatch, capsys, typed)[1]
    for says in ((401, {}), (404, {}), (200, []), (200, {"allowed": None}), (200, {"allowed": {}})):
        running.says = says
        code, said = _type(monkeypatch, capsys, typed)
        assert code == 0 and "dashboard" not in said.lower()


def test_another_computers_dashboard_is_not_asked(monkeypatch):
    monkeypatch.setenv("SDRBOX_URL", "https://box.example:8080")
    monkeypatch.setattr(terminal, "_ask_dashboard", lambda *_: pytest.fail("it was asked"))
    assert DASHBOARD() == ("", {})


def test_the_token_goes_only_where_the_owner_said(running, monkeypatch):
    seen = []
    monkeypatch.setenv("SDRBOX_TOKEN", "secret-token")
    monkeypatch.setattr("sdrdsp.txguard._urlopen", lambda r, _: seen.append(r) or 1 / 0)
    for url, own in (("http://127.0.0.1:1", False), ("http://127.0.0.1:1", True), ("https://127.0.0.1:1", False)):  # fmt: skip
        with pytest.raises(ZeroDivisionError):
            terminal._ask_dashboard(url, own)
    assert [r.get_header("Authorization") for r in seen] == [None, "Bearer secret-token", "Bearer secret-token"]  # fmt: skip


def test_how_to_get_a_voice_decoder_on_windows(monkeypatch):
    monkeypatch.setattr(sound, "WINDOWS", True)
    assert "sdrdsp calls codecs tetra" in sound.missing(["tetra"])
    assert "scripts/" not in sound.missing(["dmr"])
    with pytest.raises(sound.NoDecoder, match="sdrdsp calls codecs dmr"):
        sound.Decoder()
    monkeypatch.setattr(sound, "WINDOWS", False)
    assert "for TETRA is installed" in sound.missing({"tetra"}) and sound.missing([]) == ""


def test_the_dashboard_asks_through_the_panel(tmp_path, capsys):
    from sdrdsp import panel

    about = store.keep(tmp_path, _call(), HZ, time.time(), AMATEUR)
    assert panel.main(["calls", "list", "--folder", str(tmp_path)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["total"] == 1 and got["bytes"] > 600 and got["calls"][0]["id"] == about["id"]
    for bad in (["delete", "../x"], ["sound", about["id"], "--folder", str(tmp_path)]):
        assert panel.main(["calls", *bad]) != 0
        assert json.loads(capsys.readouterr().out)["error"]


def test_help_names_the_rules():
    assert "never kept" in cli.__doc__ and "administrator" in cli.__doc__


def _short_call():
    ch = synth.Channel(HZ, 3, ("voice", "encrypted"), fid=0x10, speech=SPEECH)
    return synth.scene([ch], HZ, dmr.RATE, 2, 25, 5)


@pytest.mark.parametrize("stop", [None, KeyboardInterrupt, SystemExit, RuntimeError])
@pytest.mark.parametrize("length", [1.6, 1.63, 2.0])
def test_last_confirmed_call_is_kept_once_on_stop(tmp_path, length, stop):
    samples = _short_call()[: round(length * dmr.RATE)]
    direct, _ = _calls(samples)
    now, lines = round(time.time()), []
    job = live.Recorder(tmp_path, dmr.RATE, HZ, [live.Wanted(HZ)], lines.append)

    def source():
        yield from live.pieces_of(samples, job.cutter.hop, now)
        if stop:
            raise stop("capture ended")

    with pytest.raises(stop, match="capture ended") if stop else contextlib.nullcontext():
        job.run(source())
    (call,) = store.listing(tmp_path)
    assert call["start"] == round(now + direct[0].start, 2)
    assert store.speech(store.find(tmp_path, call["id"])) == direct[0].bursts == list(SPEECH)
    assert lines[-1]["final"] and lines[-1]["kept"] == 1
    assert lines[-1]["input_s"] == length


@pytest.mark.parametrize("gap", [0.2, 1.2, 31])
def test_a_gap_cannot_move_or_join_calls(tmp_path, gap):
    samples = _short_call()
    now, lines = round(time.time()), []
    job = live.Recorder(tmp_path, dmr.RATE, HZ, [live.Wanted(HZ)], lines.append)

    def source():
        yield from live.pieces_of(samples, job.cutter.hop, now)
        for i, (x, end, _) in enumerate(live.pieces_of(samples, job.cutter.hop, now + 2 + gap)):
            yield x, end, i == 0

    job.run(source())
    assert [round(c["start"] - now, 2) for c in reversed(store.listing(tmp_path))] == [
        0.13,
        round(2.13 + gap, 2),
    ]
    assert lines[-1]["gaps"] == 1


def test_stop_does_not_grant_permission(tmp_path, monkeypatch):
    monkeypatch.setattr(permit, "amateur_bands", lambda: ())
    now = [time.time()]
    permit.start_test("HB9XYZ", "test receiver", 1, now=now[0])
    job = live.Recorder(
        tmp_path, dmr.RATE, HZ, [live.Wanted(HZ)], lambda _: None, clock=lambda: now[0]
    )

    def source():
        yield from live.pieces_of(_short_call(), job.cutter.hop, now[0])
        now[0] += 3601

    assert job.run(source()) == {"kept": 0, "not_allowed": 1}
    assert not list(tmp_path.rglob("*.dmr"))


@pytest.mark.parametrize("seconds", [0.1, 0.4, 1.0, 60, 0.10001])
def test_timed_capture_ends_at_the_requested_sample(seconds):
    radio = _Radio(np.zeros(100, np.complex64))
    pieces = live.Pieces(radio, 100, seconds)
    list(pieces)
    assert radio.at == int(np.ceil(seconds * 250))
    assert radio.closed and not pieces.thread.is_alive()


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--seconds", "0"),
        ("--seconds", "-1"),
        ("--seconds", "inf"),
        ("--seconds", "nan"),
        ("--rate", "4M"),
        ("--rate", "0"),
        ("--ppm", "nan"),
        ("--gain", "inf"),
    ],
)
def test_bad_live_options_fail_before_opening_a_radio(capsys, flag, value):
    code, got = _run(capsys, "live", "rtlsdr", "--freq", "438.5M", "--check", flag, value)
    assert code == 2 and got["error"]


@pytest.mark.parametrize(
    ("rates", "requested", "expected"),
    [
        ((3e6, 6e6), None, 3e6),
        ((10e6, 2.5e6), None, 2.5e6),
        ((3e6, 6e6), "6M", 6e6),
        ((3e6, 6e6), "2.5M", None),
        ((), None, None),
    ],
)
def test_live_airspy_uses_native_rate_after_check(monkeypatch, capsys, rates, requested, expected):
    import sys

    from test_netwatch import FakeSoapy

    device = FakeSoapy(rates)
    monkeypatch.setitem(sys.modules, "SoapySDR", device)
    args = ["live", "airspy", "--freq", "438.5M", "--seconds", "0.001", "--no-sound"]
    if requested:
        args.extend(["--rate", requested])
    code, info = _run(capsys, *args, "--check")
    assert code == 0 and info["rate_provisional"] == (requested is None)
    assert not device.log
    code, result = _run(capsys, *args, "--leased")
    if expected is None:
        assert code == 2 and "Airspy" in result["error"]
        assert all(row[0] == "getSampleRateRange" for row in device.log)
    else:
        assert code == 0 and result["rate"] == expected and result["final"]
        assert [key for key, *_ in device.log].count("closeStream") == 1


def test_stopping_a_radio_skips_the_cancelled_read(tmp_path, monkeypatch):
    radio = _Radio(_short_call())
    lines = []
    job = live.Recorder(tmp_path, dmr.RATE, HZ, [live.Wanted(HZ)], lines.append)
    pieces = live.Pieces(radio, job.cutter.hop)
    read = radio.read

    def until_stop(n):
        if radio.at == len(radio.x):
            pieces.stop()
        return read(n)

    monkeypatch.setattr(radio, "read", until_stop)
    with pieces.handle_stop():
        job.run(pieces)
    assert radio.closed and not pieces.thread.is_alive()
    assert lines[-1]["final"] and lines[-1]["input_s"] == 2.0
    assert lines[-1]["kept"] == 1 and lines[-1]["left_out"] == 0


@pytest.mark.parametrize("dtype", ["cf32_le", "cu8", "ci8", "ci16_le"])
def test_replay_reads_one_piece_at_a_time_and_keeps_the_source_clock(tmp_path, monkeypatch, dtype):
    from datetime import UTC, datetime

    from sdrdsp import iqscan

    x = _short_call()[: round(1.63 * dmr.RATE)]
    x /= 1.05 * abs(x).max()
    base = tmp_path / "capture"
    captured = datetime(2020, 1, 1, tzinfo=UTC)
    if dtype == "cu8":
        data, _ = sigmf_io.paths(base)
        np.rint(127.5 * (1 + x.view(np.float32))).astype("u1").tofile(data)
        sigmf_io.write_meta(base, dtype, dmr.RATE, HZ, start=captured)
    else:
        sigmf_io.write_samples(base, x, dmr.RATE, HZ, dtype, start=captured)
    expected, _ = _calls(sigmf_io.read_samples(base))
    reads = []
    read = iqscan.read_samples

    def counted(handle, n, kind):
        reads.append((handle, n))
        return read(handle, n, kind)

    monkeypatch.setattr(iqscan, "read_samples", counted)
    out = tmp_path / "kept"
    args = ["read", str(base), "--freq", str(HZ), "--folder", str(out)]
    result = cli.answer(args)
    assert result["kept"] == 1 and result["processed_samples"] == len(x)
    assert result["total_s"] == result["end_s"] == 1.63 and not result["cutoff"]
    assert len({handle for handle, _ in reads}) == 1 and reads[0][0].closed
    assert [n for _, n in reads] == [19200] * 4 + [1440]
    (call,) = result["calls"]
    assert store.speech(store.find(out, call["id"])) == expected[0].bursts
    assert call["capture_start"] == round(captured.timestamp() + expected[0].start, 2)
    assert abs(time.time() - call["start"]) < 60


def test_replay_windows_beyond_ten_minutes_and_early_validation(tmp_path, monkeypatch):
    from sdrdsp import iqscan

    base = tmp_path / "later"
    rate = int(dmr.RATE)
    sigmf_io.write_meta(base, "ci8", rate, HZ)
    data, _ = sigmf_io.paths(base)
    # Simulate a large file without allocating 600 s of samples or relying on sparse files.
    total = 601 * rate
    data.touch()
    reads = []

    @contextlib.contextmanager
    def pair(path):
        with sigmf_io.paths(path)[1].open("rb") as mf, data.open("rb") as f:
            yield mf, f, total * 2

    def read(f, count, datatype):
        reads.append((f, f.tell(), count))
        f.seek(count * 2, 1)
        return np.zeros(count, np.complex64)

    monkeypatch.setattr(iqscan, "open_pair", pair)
    monkeypatch.setattr(iqscan, "read_samples", read)
    args = ["read", str(base), "--freq", str(HZ), "--folder", str(tmp_path / "kept")]
    for invalid in (
        ["--seconds", "601"],
        ["--start", "nan"],
        ["--start", "601"],
        ["--seconds", "-1"],
        ["--freq", str(HZ)],
    ):
        with pytest.raises(ValueError):
            cli.answer(args + invalid)
    with pytest.raises(permit.NotAllowed):
        cli.answer(["read", str(base), "--freq", str(OTHER_HZ)])
    assert not reads
    result = cli.answer([*args, "--start", "599.7", "--seconds", "0.5"])
    assert result["cutoff"] and result["total_s"] == 601 and result["next_start_s"] == 600.2
    assert reads[0][1] == round(599.7 * rate) * 2
    assert [n for _, _, n in reads] == [19200, 4800]
    result = cli.answer([*args, "--start", str(result["next_start_s"])])
    assert result["end_s"] == 601 and result["processed_samples"] == 38400
    assert not result["cutoff"] and all(f.closed for f, _, _ in reads)


def test_replay_closes_the_capture_on_interruption(tmp_path, monkeypatch):
    from sdrdsp import iqscan

    files = []

    def cancel(handle, count, datatype):
        files.append(handle)
        raise KeyboardInterrupt

    meta = sigmf_io.write_samples(tmp_path / "short", _short_call(), dmr.RATE, HZ)
    monkeypatch.setattr(iqscan, "read_samples", cancel)
    with pytest.raises(KeyboardInterrupt):
        cli.answer(["read", str(meta), "--freq", str(HZ)])
    assert files[0].closed


def test_audio_shutdown_with_a_full_queue_keeps_the_speech(tmp_path, monkeypatch):
    working = threading.Event()
    lines = []

    def wait_for_stop(folder, call_id, *, cancel):
        working.set()
        assert cancel.wait(5)
        raise sound.NoDecoder("audio deferred")

    monkeypatch.setattr(sound, "make", wait_for_stop)
    monkeypatch.setattr(live.SoundMaker, "WAITING", 1)
    worker = live.SoundMaker(tmp_path, lines.append)
    worker.add({"id": "one"})
    assert working.wait(5)
    worker.add({"id": "two"})
    worker.close(timeout=0.01)
    assert not worker.thread.is_alive()
    assert [line["id"] for line in lines] == ["one", "two"]
    assert lines[0]["sound_error"] == "audio deferred"


def test_stop_handlers_restore_the_previous_signal_and_bound_the_drain(monkeypatch):
    import signal

    radio = _Radio(np.zeros(100, np.complex64))
    pieces = live.Pieces(radio, 100)
    before = signal.getsignal(signal.SIGTERM)
    with pieces.handle_stop():
        signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)
        end = pieces.deadline
        signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
        assert pieces.stopping.is_set() and pieces.deadline == end
        pieces.ready.put_nowait((radio.x, time.time(), False))
        monkeypatch.setattr(live.time, "monotonic", lambda: end + 1)
        assert not list(pieces)
    assert signal.getsignal(signal.SIGTERM) == before
    assert pieces.dropped_samples == 100 and pieces.left_out == 1
    assert not pieces.thread.is_alive() and radio.closed


def test_overflow_and_cpu_overload_are_distinct(tmp_path):
    radio = _Radio(_short_call())
    lines = []
    job = live.Recorder(tmp_path, dmr.RATE, HZ, [live.Wanted(HZ)], lines.append)
    read = radio.read

    def losing(n):
        radio.lost += radio.at == job.cutter.hop
        return read(n)

    radio.read = losing
    job.run(live.Pieces(radio, job.cutter.hop, 1.2))
    status = lines[-1]
    assert status["gaps"] == status["overflows"] == 1
    assert status["left_out"] == status["dropped_s"] == 0
    assert status["processing_s"] > 0 and status["rate"] == dmr.RATE
    assert status["peak_queue"] <= status["queue_limit"] and status["final"]

"""TETRAPOL monitor (sdrdsp/tetrapol): channel coding, messages, receiver, scan, limits."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import netwatch, sigmf_io
from sdrdsp.__main__ import main
from sdrdsp.tetrapol import cli, coding, link, monitor, phy, receiver, scan, synth

ROOT = Path(__file__).resolve().parents[1]
HERE = 392.05e6
NEXT, FAR = link.Neighbour(3245), link.Neighbour(3290, False, False, -84)
SENT, CLEAR, DATA = (
    link.Grant(3216, 55, True), link.Grant(3245, 12, False), link.Grant(3250, 13, None)
)  # fmt: skip
OWN = link.OwnChannel(3265, 61, "data")


def _info(**kw):
    facts = {"country": 99, "network": 5, "version": 1, "location_area": 3, "base_network": 7,
             "switch": 2, "station": 33, "simulcast": True, "up_scrambling": 17,
             "min_level_dbm": -80}  # fmt: skip
    return link.SystemInfo(False, **facts | kw)


def _cell(code=42, grants=(SENT, CLEAR, DATA), **kw):
    given = {"neighbours": (NEXT, FAR), "grants": grants, "busy": 0.5}
    return synth.Carrier(HERE, code, _info(), **given | kw)


def _soft(bits):
    return 1.0 - 2.0 * np.asarray(bits, float).reshape(-1, coding.FRAME_BITS)


def _air(parts):
    """The blocks of a message as the channel decoder hands them on."""
    return [np.concatenate([[1], b]) for b in link.frame_up(parts)]


def _read(x, rate=64e3, centre=HERE, offset=0.0):
    return receiver.decode_iq(x, rate, centre, offset)


# --- channel coding -----------------------------------------------------------


@pytest.mark.parametrize("code", [0, 1, 67, 127])
def test_data_frames_come_back_and_voice_frames_give_nothing(code):
    r = np.random.default_rng(code)
    info = r.integers(0, 2, (12, 68)).astype(np.uint8)
    said = r.integers(0, 2, (12, 122)).astype(np.uint8)
    frames = [coding.encode_data(i, code) for i in info]
    frames += [coding.encode_voice(i, code) for i in said]
    soft = _soft(np.concatenate(frames)) + r.normal(0, 0.35, (24, coding.FRAME_BITS))
    coded = coding.coded_soft(soft)
    assert coding.find_scramble(coded)[0] == code
    kind, bits = coding.decode_frames(coded, code)
    assert kind[:12].tolist() == [coding.DATA] * 12
    assert (bits[:12, 1:69] == info).all()
    assert (kind[12:] == coding.VOICE).mean() > 0.8
    assert not bits[12:].any()  # nothing of the speech is handed on


def test_a_wrong_scrambling_code_reads_almost_nothing():
    r = np.random.default_rng(1)
    frames = [coding.encode_data(r.integers(0, 2, 68), 21) for _ in range(200)]
    kind, _ = coding.decode_frames(coding.coded_soft(_soft(np.concatenate(frames))), 22)
    assert (kind == coding.BROKEN).mean() > 0.85


def test_scrambling_sequences():
    s = coding.SCRAMBLING
    assert (
        not s[0].any() and s[1, :6].all() and not s[1, 6]
    )  # code 0 adds nothing, the others are one sequence
    assert len({row.tobytes() for row in s}) == 128
    assert (s[5, :147] == s[1, 4:151]).all()


# --- messages -------------------------------------------------------------------


def test_the_check_is_the_one_of_x25():
    assert link.check(b"123456789") == bytes([0x6E, 0x90])


@pytest.mark.parametrize("size", [6, 14, 22, 30, 38, 46, 54, 62])
def test_messages_of_every_length(size):
    data = b"\x11\x22\x00" + bytes(range(size - 3))
    (m,) = link.messages(_air(link.split(data)))
    assert m.whole and m.data == data
    assert m.blocks == {6: 1, 14: 2, 22: 4, 30: 5, 38: 6, 46: 7, 54: 8, 62: 9}[size]


def test_one_lost_block_of_a_long_message_is_repaired_two_are_not():
    data = b"\x11\x22\x00" + bytes(range(27))
    whole = _air(link.split(data))
    for lost in range(len(whole)):
        got = [m for m in link.messages([None if i == lost else b for i, b in enumerate(whole)])
               if m.whole]  # fmt: skip
        assert [m.data for m in got] == [data], lost
    assert not [m for m in link.messages([None, None, *whole[2:]]) if m.whole]


def test_cell_and_neighbours_round_trip():
    info = _info(second_paging=True)
    assert link.SystemInfo.parse(info.content()) == info
    alone = bytes([link.SYSTEM_INFO, 0x20 | 4, 0x40 | 9, 7, 17, 0, 3, 0, 0])
    got = link.SystemInfo.parse(alone)  # a cell that lost its network
    assert not got.connected and got.network is None and got.min_level_dbm == -80
    assert link.neighbours(link.neighbours_content([NEXT, FAR])) == [NEXT, FAR]
    assert link.neighbours(info.content()) is None
    for short in range(17):
        assert link.SystemInfo.parse(info.content()[:short]) is None


def test_channels_a_cell_keeps_for_itself():
    """The octets of a message with one and with three data channels, and one with a second
    control channel, as the layout says."""
    one = bytes([0x97, 0x1A, 0xBC, 63, 16])
    assert link.own_channels(one) == [link.OwnChannel(0xABC, 16, "data")]
    three = bytes([0x97, 0x31, 0x23, 0x45, 0x67, 0x89, 1, 2, 3, 4, 5, 6])
    got = [(o.channel, o.scrambling) for o in link.own_channels(three)]
    assert got == [(0x123, 2), (0x456, 4), (0x789, 6)]
    more = bytes([0x95, 0, 0x0A, 0xBC, 7, 9])
    assert link.own_channels(more) == [link.OwnChannel(0xABC, 9, "control")]
    for n in range(1, 8):
        rows = [link.OwnChannel(100 * k + 7, k, "data") for k in range(1, n + 1)]
        assert link.own_channels(link.own_channels_content(rows)) == rows
    for bad in (b"", three[:-1], more[:-1], bytes([0x94, 0, 1, 2, 3, 4])):
        assert link.own_channels(bad) == []


def test_a_cell_that_names_its_own_channels():
    own = (link.OwnChannel(3300, 5, "control"), link.OwnChannel(3310, 6, "data"),
           link.OwnChannel(3320, 7, "data"))  # fmt: skip
    x = synth.scene([_cell(own=own)], HERE, 64e3, 10.0, 20, seed=3)
    assert _read(x)["own_channels"] == [
        {"channel": o.channel, "scrambling_code": o.scrambling, "use": o.use} for o in own
    ]


def _sent(g):
    """The message that sends radios to a channel."""
    r = np.random.default_rng(3)
    return next(iter(link.messages(_air(synth._sent_to(r, g)))))


@pytest.mark.parametrize("g", [SENT, CLEAR, DATA])
def test_no_number_of_a_radio_or_group_gets_out(g):
    """Every bit of a message is turned in turn. A result can only change with the kind of the
    message, the channel, its scrambling code and the number of the key: never with who is
    called. The number of the key says one thing: is there one?"""
    m = _sent(g)
    assert link.grant(m) == g
    assert set(vars(g)) == {"channel", "scrambling", "encrypted"}
    content = len(m.data) - (17 if g is DATA else 0)
    matters = set()
    for bit in range(8 * content):
        data = bytearray(m.data)
        data[bit // 8] ^= 1 << bit % 8
        if link.grant(link.Message(0, m.blocks, bytes(data), True)) != g:
            matters.add(bit // 8)
    assert 0 not in matters and 1 not in matters  # the address
    if m.data[2] == link.DATAGRAM:  # a group call: command, length, kind, group, coverage, ...
        assert m.data[5] == link.GROUP_CALL
        assert not matters & {6, 7, 8}  # the group


def test_other_messages_are_not_opened():
    for kind in range(256):
        content = bytes([kind, 0, 0x0A, 0x8C, 0, 12, 0x13, 1, 2, 3, 4, 5, 6, 7, 8, 9])
        r = np.random.default_rng(kind)
        (m,) = link.messages(_air(synth._to_a_radio(r, content)))
        opened = kind in (*link.GROUP_CALLS, *link.CALLS, link.DATA_CHANNEL)
        assert (link.grant(m) is not None) == opened, hex(kind)
        assert link.Broadcasts().push(m) is None


def test_frames_that_call_radios_are_never_opened():
    """The same carrier with other content in the paging and access frames: one report."""
    frames = synth.frame_bits(_cell(), 8.0, seed=5, start=0).reshape(-1, coding.FRAME_BITS)
    r = np.random.default_rng(9)
    other = frames.copy()
    places = [i for i in range(len(frames)) if link.channel_of(i) in ("paging", "access")]
    assert len(places) == 2 * (4 + 8)
    for i in places:
        other[i] = coding.encode_data(r.integers(0, 2, 68), 42)
    reports = []
    for given in (frames, other):
        x = phy.modulate(given.reshape(-1))
        reports.append(json.dumps(receiver.decode_iq(x, 64e3, HERE, 0.0), sort_keys=True))
    assert reports[0] == reports[1]


# --- receiver ---------------------------------------------------------------------


@pytest.mark.parametrize(("rate", "offset", "snr"), [(64e3, 0.0, 25.0), (250e3, 60e3, 12.0),
                                                     (2.048e6, -400e3, 8.0)])  # fmt: skip
def test_receiver_reads_cell_neighbours_channels_and_flags(rate, offset, snr):
    x = synth.scene([_cell()], HERE - offset, rate, 8.0 if rate < 1e6 else 4.5, snr, seed=2)
    x = x * np.exp(2j * np.pi * 700 * np.arange(len(x)) / rate)  # a radio 1.8 ppm off
    res = receiver.decode_iq(x, rate, HERE - offset, offset)
    assert res["tetrapol"] and res["kind"] == "control" and res["direction"] == "down"
    assert res["frames_read"] > 0.97 * res["frames"]
    assert abs(res["frequency_hz"] - HERE - 700) < 30 and res["scrambling_code"] == 42
    assert res["network"] == {"country_code": 99, "network": 5, "version": 1}
    cell = res["cell"]
    assert (cell["base_network"], cell["switch"], cell["station"]) == (7, 2, 33)
    assert cell["location_area"] == 3 and cell["simulcast"] and cell["min_level_dbm"] == -80
    assert [n["channel"] for n in res["neighbours"]] == [3245, 3290]
    assert 0.3 < res["signalling_share"] < 0.9
    told = {(g["channel"], g["scrambling_code"]): g for g in res["granted"]}
    assert told[3216, 55]["encrypted"] == told[3216, 55]["times"] > 0
    assert told[3245, 12]["clear"] > 0 and not told[3245, 12]["encrypted"]
    assert not told[3250, 13]["clear"] and not told[3250, 13]["encrypted"]
    assert res["encryption"].startswith("mixed")


def test_receiver_says_no_on_noise_and_on_other_signals():
    r = np.random.default_rng(3)
    noise = (r.normal(size=128_000) + 1j * r.normal(size=128_000)).astype(np.complex64)
    tone = np.exp(2j * np.pi * 0.01 * np.arange(128_000)) + 0.05 * noise
    fm = np.exp(1j * np.cumsum(0.2 * np.sin(2 * np.pi * 0.015 * np.arange(128_000)))) + 0.05 * noise
    for x in (noise, tone, fm):
        res = _read(x)
        assert not res["tetrapol"] and "scrambling_code" not in res and res["note"]
        assert "repeats" not in res
    with pytest.raises(ValueError, match=r"0\.2 s"):
        _read(noise[:1000])
    with pytest.raises(ValueError, match="kS/s"):
        _read(noise, 10e3)


def test_another_system_that_repeats_a_frame_is_not_taken_for_tetrapol():
    """Any 160 bits, again and again, with the first eight nearly right."""
    r = np.random.default_rng(4)
    for k in range(40):
        frame = r.integers(0, 2, coding.FRAME_BITS).astype(np.uint8)
        frame[:8] = coding.SYNC ^ (np.arange(8) == k % 9)
        x = phy.modulate(np.tile(frame, 60))
        x = x + 0.05 * (r.normal(size=len(x)) + 1j * r.normal(size=len(x)))
        res = _read(x)
        assert not res["tetrapol"] and res["repeats"] and "scrambling_code" not in res, k


def test_a_carrier_that_repeats_an_unknown_frame_gets_a_row_with_nothing_read(tmp_path):
    frame = np.random.default_rng(6).integers(0, 2, coding.FRAME_BITS).astype(np.uint8)
    x = synth.scene([_cell(21)], 392e6, 256e3, 2.5, 25, seed=3)
    odd = phy.modulate(np.tile(frame, 130))  # at 64 kS/s
    odd = np.repeat(odd, 4)[: len(x)] * np.exp(-2j * np.pi * 50e3 / 256e3 * np.arange(len(x)))
    x = x + 0.5 * np.std(x) * odd
    meta = str(sigmf_io.write_samples(tmp_path / "r", x.astype(np.complex64), 256e3, 392e6))
    result = monitor.run(meta, {})
    assert [c["site"] for c in result["carriers"] if "site" in c] == ["7-2-33"]
    where, news = netwatch.Slice(("tetrapol",), 392e6), netwatch.News(lambda: 0.0)
    assert news.worth(where, "tetrapol", result)
    (row,) = (c for c in result["carriers"] if c.get("repeats"))
    assert abs(row.pop("frequency_hz") - 391.95e6) < 100 and row.pop("level_db") > 5
    assert row == {"repeats": True, "traffic_share": 0.0}


@pytest.mark.parametrize("snr", [25, 6])
def test_a_traffic_channel_in_a_call_and_at_rest(snr):
    for seed in range(8):
        for used in (1.0, 0.4, 0.0):
            code = 1 + 15 * seed
            x = synth.scene([synth.Carrier(HERE, code, used=used)], HERE, 64e3, 2.5, snr, seed)
            res = _read(x)
            assert res["kind"] == "traffic" and res["scrambling_code"] == code, (seed, used)
            assert abs(res["used_share"] - used) < 0.05 and abs(res["voice_share"] - used) < 0.05
            assert res["network"] is None and res["cell"] is None


@pytest.mark.parametrize(("seconds", "snr", "kind"), [(2.5, 25, "data"), (2.5, 8, "data"),
                                                       (1.0, 25, "control")])  # fmt: skip
def test_signalling_without_a_cell(seconds, snr, kind):
    """A cell names itself every two seconds. Who did not listen as long cannot tell."""
    res = _read(synth.scene([synth.Carrier(HERE, 30, data=True)], HERE, 64e3, seconds, snr, seed=5))
    assert res["kind"] == kind and res["scrambling_code"] == 30 and res["note"]
    assert res["network"] is None and res["cell"] is None


def test_a_radio_that_answers_is_told_from_a_base_station():
    x = synth.scene([synth.Carrier(HERE, 9, direction=phy.UP)], HERE, 64e3, 2.5, 20, seed=4)
    assert _read(x)["direction"] == "up"


def test_a_carrier_that_comes_and_goes():
    """The base station switches on in the middle."""
    x = synth.scene([synth.Carrier(HERE, 77)], HERE, 64e3, 4.0, None, seed=6)
    x[: len(x) // 2] = 0
    r = np.random.default_rng(1)
    x = x + 0.01 * (r.normal(size=len(x)) + 1j * r.normal(size=len(x)))
    res = _read(x)
    assert res["scrambling_code"] == 77 and 0.4 < res["on_air_share"] < 0.6


# --- scan and command -----------------------------------------------------------


def _scene():
    cells = [
        _cell(21, (SENT,), own=(OWN,)),
        synth.Carrier(HERE + 400e3, 21, _info(version=2, station=34)),
    ]
    lent = [synth.Carrier(HERE + 600e3, 61, data=True)]
    return [*cells, *lent, synth.Carrier(HERE - 250e3, 33, level_db=-10, used=0.0)]


def test_scan_finds_carriers_and_counts_a_network_once():
    """Two cells of one network may differ in the version of the network they give."""
    x = synth.scene(_scene(), 392e6, 1.6e6, 3.0, 25, seed=3)
    res = scan.scan_iq(x, 1.6e6, 392e6)
    found = {round(c["frequency_hz"] / 5000) * 5000: c for c in res["carriers"] if c["tetrapol"]}
    assert set(found) == {392_050_000, 392_450_000, 391_800_000, 392_650_000}
    assert res["tetrapol_carriers"] == 4 and not res["capped"]
    (net,) = res["networks"]
    assert (net["country_code"], net["network"]) == (99, 5) and net["cells"] == 2
    levels = [found[hz]["level_db"] for hz in (392_050_000, 391_800_000)]
    assert 7 < levels[0] - levels[1] < 13
    capped = scan.scan_iq(x, 1.6e6, 392e6, max_carriers=1)
    assert capped["capped"] and len(capped["carriers"]) == 1


def test_weak_carriers_take_turns_where_a_block_has_no_time_for_all():
    found = [(1e3 * ((7 * k) % 20 - 10), 30.0 - k) for k in range(20)]  # strongest first
    assert scan.chosen(found, 12) == [(*f, 1.0) for f in found[:12]]  # one recording: no turns
    assert scan.chosen(found[:12], 12, 5) == [(*f, 1.0) for f in found[:12]]  # room for all
    seen = dict.fromkeys(found, 0.0)
    for turn in range(100, 104):
        looks = scan.chosen(found, 12, turn)
        assert len(looks) == len(set(looks)) == 12
        assert [f[:2] for f in looks[:4]] == found[:4]
        for hz, db, blocks in looks:
            seen[hz, db] += blocks
    assert set(seen.values()) == {4.0}  # so each stands for all the blocks


def test_the_watch_reads_the_weaker_carriers_in_turns(tmp_path, monkeypatch):
    """Four carriers and time for three: two are read each time, the others every second time."""
    monkeypatch.setattr(scan, "TURNS", 1)
    scene = [
        synth.Carrier(392e6 + hz, code, level_db=db, used=used)
        for hz, code, db, used in (
            (-300e3, 11, 0, 1.0), (-100e3, 12, -2, 1.0), (200e3, 13, -8, 0.5), (500e3, 14, -10, 0.0)
        )
    ]  # fmt: skip
    x = synth.scene(scene, 392e6, 1.6e6, 2.5, 25, seed=8)
    where = netwatch.Slice(("tetrapol",), 392e6)
    news, told = netwatch.News(lambda: 0.0), []
    meta = str(sigmf_io.write_samples(tmp_path / "r", x, 1.6e6, 392e6))
    for block in range(4):
        result = monitor.run(meta, {"max": 3, "turn": block})
        news.heard(where, "tetrapol", result)
        told.append({c["scrambling_code"]: c.get("blocks") for c in result["carriers"]})
    first, second = {11: None, 12: None, 13: 2.0}, {11: None, 12: None, 14: 2.0}
    assert told == [first, second, first, second] and result["capped"]
    # A line stands for all blocks. The carrier that waits is told in a line when it was read.
    news.told(where, "tetrapol", result)
    assert [c["looks"]["blocks"] for c in result["carriers"]] == [4, 4, 4]
    again = monitor.run(meta, {"max": 3, "turn": 0})
    news.heard(where, "tetrapol", again)
    news.told(where, "tetrapol", again)
    assert [c["looks"]["blocks"] for c in again["carriers"]] == [1, 1, 6]
    assert 0.4 < again["carriers"][2]["looks"]["traffic_share"] < 0.6


def test_the_row_for_the_network_watch(tmp_path):
    x = synth.scene(_scene(), 392e6, 1.6e6, 2.5, 25, seed=3)
    meta = str(sigmf_io.write_samples(tmp_path / "r", x, 1.6e6, 392e6))
    found = monitor.run(meta, {})
    assert found["networks"] == [{"network": "99-5", "cells": 2, "carriers": 2}]
    rows = {r["scrambling_code"]: r for r in found["carriers"] if r.get("site") != "7-2-34"}
    cell, rest = rows[21], rows[33]
    assert cell["network"] == "99-5" and cell["site"] == "7-2-33" and cell["kind"] == "control"
    assert cell["neighbours"] == [3245, 3290] and cell["granted"][0][:2] == [3216, 55]
    assert cell["own"] == [[OWN.channel, 61, "data"]] and "direction" not in cell
    assert rows[61]["kind"] == "data" and "traffic_share" not in rows[61]
    assert rest["kind"] == "traffic" and rest["traffic_share"] == 0.0 and "network" not in rest


def test_a_line_of_a_full_slice_is_short_enough_for_another_box(capsys):
    """24 carriers, half of them cells with eight neighbours that hand out ten channels each."""
    near = [vars(link.Neighbour(4000 + n)) for n in range(8)]
    given = [{"channel": 3000 + n, "scrambling_code": 100 + n, "times": 12 + n, "encrypted": 12 + n,
              "clear": 0} for n in range(10)]  # fmt: skip
    own = [{"channel": 3900, "scrambling_code": 99, "use": "data"}]
    cell = {
        "frequency_hz": 392_050_012.3, "level_db": 41.2, "kind": "control", "direction": "down",
        "scrambling_code": 101, "network": {"country_code": 99, "network": 1}, "neighbours": near,
        "cell": vars(_info(connected=True, station=101)), "granted": given, "own_channels": own,
        "signalling_share": 0.678,
    }  # fmt: skip
    rest = {**cell, "kind": "traffic", "network": None, "cell": None, "used_share": 0.123}
    rest = {k: v for k, v in rest.items() if k not in ("neighbours", "granted", "own_channels")}
    rows = [monitor.row(c) for c in [cell, rest] * 12]
    assert [g[0] for g in rows[0]["granted"]] == [3009, 3008, 3007, 3006, 3005]
    where = netwatch.Slice(("tetrapol",), 392e6)
    news = netwatch.News()
    news.heard(where, "tetrapol", {"carriers": rows})
    told = news.told(where, "tetrapol", {"carriers": rows})
    head = {"event": "invent", "block": 12345, "name": "tetrapol", "t": 1.8e9 + 0.123}
    netwatch._emit({**head, "watch": told, "result": {"carriers": rows, "networks": []}})
    kept = json.dumps(json.loads(capsys.readouterr().out))  # as the message store writes it
    assert len(kept) < 8192  # far below MAX_FOLLOWED_DATA in sdrbox/store.py


def test_commands(tmp_path, capsys):
    def run(*args):
        main(["tetrapol", *args])
        return json.loads(capsys.readouterr().out)

    base = str(tmp_path / "t")
    made = run("synth", base, "--centre", "392.1M", "--bits", base + ".bits")
    assert (tmp_path / "t.bits").stat().st_size == 5 * 50 * 160
    one = run("decode", made["recording"], "--freq", "392.05M")
    assert one["kind"] == "control" and one["network"]["country_code"] == 99
    assert run("scan", made["recording"])["tetrapol_carriers"] == 1
    assert "Polycom" in json.dumps(run("bands"))
    with pytest.raises(SystemExit) as stop:
        run("scan", made["recording"], "--max", "0")
    assert stop.value.code == 2 and "error" in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("seed", [1, 2])
def test_self_test(seed):
    res = cli.demo(seed)
    assert res["ok"], res["checks"]


def test_no_decryption_or_voice_code_in_the_package():
    src = "\n".join(p.read_text() for p in (ROOT / "sdrdsp" / "tetrapol").glob("*.py"))
    assert not re.search(r"def\s+\w*(decrypt|decipher|keystream|speech|rpcelp|vocod)", src, re.I)
    assert not re.search(r"^\s*(from|import)\s.*(crypt|cipher|calls|hashlib)", src, re.M)


# --- TETRAPOL-kit agreement (CI builds tetrapol_dump; skipped where it is missing) ----


def _dump() -> str | None:
    return os.environ.get("TETRAPOL_DUMP") or shutil.which("tetrapol_dump")


def _tetrapol_kit(path: Path, bits: np.ndarray, kind: str) -> tuple[str, list[dict]]:
    synth.steps(bits).tofile(path)
    cmd = [_dump(), "-i", str(path), "-b", "UHF", "-t", kind, "-d", "DOWN"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return p.stderr, [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]


@pytest.mark.skipif(_dump() is None, reason="TETRAPOL-kit's tetrapol_dump not installed")
def test_tetrapol_kit_reads_our_signal(tmp_path):
    bits = synth.frame_bits(_cell(), 12.0, seed=9)
    text, events = _tetrapol_kit(tmp_path / "c.bits", bits, "CCH")
    assert events[-1]["event"] != "scr" and {"event": "scr", "scr": 42} in events
    frames = [e["frame"] for e in events if e["event"] == "frame"]
    assert len(frames) > 590 and all(f["state"] == "ok" for f in frames)

    def said(name):
        return {int(n) for n in re.findall(rf"\b{name}=(-?\d+)", text)}

    assert said("COUNTRY_CODE") == {99} and said("NETWORK") == {5} and said("VERSION") == {1}
    assert said("LOC_ID") == {3} and said("BN_ID") == {7} and said("SIM") == {1}
    assert set(re.findall(r"CELL_ID=(\S+)", text)) == {"000-2-33"}
    near = re.findall(r"BN_NB=\d CHANNEL_ID=(\d+) .* BN=(\d) LOC=(\d)", text)
    assert set(near) == {("3245", "1", "1"), ("3290", "0", "0")}
    # What it says of group calls, against what the own reader took from the same signal.
    groups = re.findall(
        r"D_GROUP_ACTIVATION\).*?CHANNEL_ID=(\d+).*?D_CH_SCRAMBLING=(\d+).*?KEY_INDEX=(\d+)",
        text, re.S,
    )  # fmt: skip
    theirs = {(int(n), int(code), int(key) != 0) for n, code, key in groups}
    assert theirs == {(3216, 55, True), (3245, 12, False)}
    ours = receiver.decode_iq(phy.modulate(bits), 64e3, HERE, 0.0)["granted"]
    assert theirs <= {(g["channel"], g["scrambling_code"], g["encrypted"] > 0) for g in ours}


@pytest.mark.skipif(_dump() is None, reason="TETRAPOL-kit's tetrapol_dump not installed")
def test_tetrapol_kit_takes_our_traffic_channel_for_one(tmp_path):
    bits = synth.frame_bits(synth.Carrier(HERE, 55, used=0.5), 4.0)
    _, events = _tetrapol_kit(tmp_path / "t.bits", bits, "TCH")
    assert {"event": "scr", "scr": 55} in events
    kinds = [e["frame"]["type"] for e in events if e["event"] == "frame"]
    assert abs(kinds.count("VOICE") - 100) < 3 and abs(kinds.count("DATA") - 100) < 3


@pytest.mark.parametrize("seed", [1026, 1079, 3077, 5012])
def test_a_dmr_channel_at_rest_is_no_tetrapol(seed):
    """Issue 489: it repeats 60 ms, three frames of TETRAPOL, and one of them fitted by chance."""
    from sdrdsp.dmr import synth as dmr

    r = np.random.default_rng(seed)
    x = dmr.baseband(dmr.Channel(slots=("idle", "idle")), 4.0, seed)
    noise = r.normal(size=len(x)) + 1j * r.normal(size=len(x))
    spec = np.fft.fft(x + 0.1 / np.sqrt(2) * noise)  # 48 kS/s
    longer = np.zeros(len(x) * 4 // 3, complex)  # and 64 kS/s
    half = len(x) // 2
    longer[:half], longer[-half:] = spec[:half], spec[-half:]
    heard = receiver._Heard()
    receiver._piece(np.fft.ifft(longer), heard)
    assert not heard.kinds

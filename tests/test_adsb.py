"""The Mode S / ADS-B receiver: frames from the literature, made-up signals of
known strength, and aircraft.json as sdrbox reads it."""

import argparse
import io
import json
import math
import shutil
import signal as signals
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import adsb, modes

ROOT = Path(__file__).resolve().parents[1]


def signal(
    frames, rate=2_400_000, seconds=1.0, snr_db=25.0, seed=1, full_scale=0.05, drift=0, start=0
):
    """Noise with one frame every so often, each at its own fraction of a sample.
    `drift`: of the carrier in a frame, Hz. `start`: the preamble's phase against the data."""
    rng = np.random.default_rng(seed)
    n, fine = int(rate * seconds), 20  # slices of a sample
    pulse = rate * adsb.PULSE * fine
    x = rng.normal(0, 0.5**0.5, (n, 2)) @ np.array([1, 1j])
    peak = 10 ** (snr_db / 20)
    for i, msg in enumerate(frames):
        bits = np.unpackbits(np.frombuffer(msg, np.uint8))
        starts = [
            *adsb.PULSES,
            *(adsb.DATA + 2 * k + (0 if bit else 1) for k, bit in enumerate(bits)),
        ]
        at, shift = int((i + 0.5) / len(frames) * n), int(rng.integers(0, fine))
        shape = np.zeros((int(adsb.FRAME * pulse / fine) + 4) * fine)
        for p in starts:
            shape[shift + round(p * pulse) : shift + round((p + 1) * pulse)] = 1
        level = shape.reshape(-1, fine).mean(1)
        turn = 2 * np.pi * rng.uniform(-3e4, 3e4) / rate * np.arange(len(level))
        turn += np.pi * drift / len(level) / rate * (np.arange(len(level)) - len(level) / 2) ** 2
        turn[: round(adsb.DATA * pulse / fine)] += start
        x[at : at + len(level)] += peak * level * np.exp(1j * (turn + rng.uniform(0, 6)))
    return (x * full_scale / peak).astype(np.complex64)


def receive(x, rate=2_400_000, known=(), block=0.1, *, suppress=False):
    receiver, out = adsb.Receiver(rate, suppress=suppress), []
    size = int(rate * block)
    for i in range(0, len(x), size):
        out += receiver.feed(x[i : i + size], known)
    return out


def masked(kind, code, address, size=7):
    """An answer to a radar: DF 4, 5, 20 or 21 with the address in its parity."""
    head = bytes([kind << 3]) + bytes([0]) + code.to_bytes(2, "big") + bytes(size - 7)
    return head + (modes.crc24(head) ^ address).to_bytes(3, "big")


POSITIONS = [
    modes.encode_position(0x4B1800 + i, 47.4, 8.5 + i / 50, 12000, i % 2) for i in range(40)
]


def test_weak_frames_whose_preamble_has_another_phase_than_the_data():
    # Three of eight aircraft heard on one evening sent like that, about -140 degrees.
    for start in (-2.5, 1.5, 3.1):
        heard = 0
        for seed in (1, 2, 3):
            got = {f.msg for _, f in receive(signal(POSITIONS, snr_db=8, seed=seed, start=start))}
            assert not got - set(POSITIONS)
            heard += len(got)
        assert heard > 60  # of 120; 5 when the preamble must have the data's phase


@pytest.mark.parametrize("drift", [-60_000, 60_000])
def test_weak_frames_whose_carrier_drifts_while_they_last(drift):
    heard = 0
    for seed in (1, 2, 3):
        got = {f.msg for _, f in receive(signal(POSITIONS, snr_db=9, seed=seed, drift=drift))}
        assert not got - set(POSITIONS)
        heard += len(got)
    assert heard > 70  # of 120; 44 and 48 without a look at the drift, 108 without drift


@pytest.mark.parametrize("rate", [2_400_000, 2_500_000, 3_000_000, 4_000_000, 10_000_000])
def test_strong_frames_are_all_heard_once_and_in_order(rate):
    got = receive(signal(POSITIONS, rate), rate)
    msgs = [f.msg for _, f in got]
    assert len(msgs) == len(set(msgs))
    assert set(msgs) == set(POSITIONS)
    times = [t for t, _ in got]
    assert times == sorted(times)
    assert abs(times[0] - 0.5 / 40) < 1e-4


def test_frames_across_two_blocks_are_not_lost():
    x = signal(POSITIONS)
    whole = {f.msg for _, f in receive(x)}
    for block in (0.0031, 0.017):  # some frames start in one block and end in the next
        got = [f.msg for _, f in receive(x, block=block)]
        assert set(got) == whole and len(got) == len(whole)


@pytest.mark.parametrize(("snr_db", "share"), [(13, 0.98), (11, 0.97), (9, 0.85)])
def test_weak_frames(snr_db, share):
    # A peak so far over the noise of 2.4 MHz. FlightAware's dump1090 11.1 reads 0.94,
    # 0.58 and 0.07 of these. Without the phase it was 0.99, 0.86 and 0.17 here.
    frames = [modes.encode_position(0x400000 + i, 47, 8, 30000, i % 2) for i in range(200)]
    got = {f.msg for _, f in receive(signal(frames, seconds=2, snr_db=snr_db))}
    assert got <= set(frames) and len(got) > share * len(frames)


def test_an_aircraft_that_is_known_is_heard_when_weaker():
    # Its type and address are given then: 29 bits that need no repair, and up to four
    # wrong ones among the others. dump1090x reads 0.76 of such frames.
    known = list(range(0x400000, 0x400014))
    frames = [
        modes.encode_position(known[i % 20], 47 + i / 500, 8, 30000, i % 2) for i in range(200)
    ]
    x = signal(frames, seconds=2, snr_db=8)
    first = {f.msg for _, f in receive(x)}
    got = {f.msg for _, f in receive(x, known=known)}
    assert got <= set(frames) and len(got) > 0.75 * len(frames) > 1.2 * len(first)
    calls = [all_call(a) for a in known] * 5
    x = signal(calls, seconds=1, snr_db=7)
    got = [f.msg for _, f in receive(x, known=known)]
    assert {m[1:4] for m in got} <= {c[1:4] for c in calls}  # the radar's number may be wrong
    assert len(got) > 0.6 * len(calls)


def test_frames_that_overlap():
    # Each has two weaker ones on top. None may come out wrong.
    known = [0x4B1800 + i for i in range(20)]
    frames = [
        modes.encode_position(known[i % 20], 47 + i / 700, 8, 30000, i % 2) for i in range(300)
    ]
    x = signal(frames, seconds=1, snr_db=20)
    for seed, level in ((2, 0.4), (3, 0.15)):
        moved = np.roll(signal(frames[::-1], seconds=1, snr_db=20, seed=seed), 40 * seed)
        x = x + level * moved
    got = [f for _, f in receive(x, known=known)]
    assert {f.msg for f in got} <= set(frames) and len(got) > 290


def test_a_steady_carrier_near_by_hides_nothing():
    # Electronics near the antenna sent one in every real recording, 74 kHz below the
    # middle. One as strong as all the noise: dump1090x reads 0.27 of these then.
    frames = [
        modes.encode_position(0x400000 + i % 20, 47 + i / 500, 8, 30000, i % 2) for i in range(200)
    ]
    x = signal(frames, seconds=2, snr_db=10)
    noise = np.median(np.abs(x)) / 0.8326
    t = np.arange(len(x)) / 2.4e6
    carriers = np.exp(-2j * np.pi * (74e3 * t + 25 * t * t)) + 0.3 * np.exp(2e6j * t)
    y = (x + noise * carriers).astype(np.complex64)
    quiet = adsb.Steady(2_400_000).remove(y)
    assert np.abs(y).std() > 1.1 * np.abs(x).std()
    assert np.abs(quiet - x).mean() < 0.1 * noise
    alone, beside = ({f.msg for _, f in receive(s)} for s in (x, y))
    assert beside <= set(frames) and len(beside) > 0.97 * len(alone) > 0.8 * len(frames)
    # Nothing is taken where there is none, not even from a strong frame.
    x = signal(frames[:20], seconds=0.2, snr_db=40)
    assert np.array_equal(adsb.Steady(2_400_000).remove(x), x)


@pytest.mark.parametrize("kind", ["drift", "fm", "comb"])
def test_optional_off_centre_suppression_preserves_frame_times(kind):
    rate = 2_400_000
    clean = signal(POSITIONS, seconds=0.2, snr_db=13)
    t = np.arange(len(clean)) / rate
    if kind == "drift":
        jammer = np.exp(-2j * np.pi * (645e3 * t + 45e3 * t**2))
    elif kind == "fm":
        jammer = np.exp(-2j * np.pi * 645e3 * t + 20j * np.sin(2 * np.pi * 832 * t))
    else:
        lines = [(250e3 + i * 39e3) * (-1 if i % 2 else 1) for i in range(20)]
        jammer = sum(np.exp(2j * np.pi * f * t) for f in lines) / np.sqrt(len(lines))
    noisy = (clean + (6 * np.median(np.abs(clean)) / 0.8326) * jammer).astype(np.complex64)
    noisy.setflags(write=False)
    original = receive(noisy)
    recovered = receive(noisy, suppress=True)
    assert len(recovered) > len(original) + 25
    assert len({frame.msg for _, frame in recovered}) == len(recovered)
    for when, frame in recovered:
        at = (POSITIONS.index(frame.msg) + 0.5) * 0.2 / len(POSITIONS)
        assert abs(when - at) < 2 / rate


@pytest.mark.parametrize("rate", [2_400_000, 12_000_000])
def test_optional_filter_leaves_clean_or_short_blocks_and_centre_alone(rate):
    clean = signal(POSITIONS[:3], seconds=0.01, rate=rate)
    assert adsb.suppress_interference(clean, rate) is clean
    short = clean[:6000]
    assert adsb.suppress_interference(short, rate) is short
    # An offset well inside the protected band is left to the existing decoder.
    t = np.arange(len(clean)) / rate
    centred = (clean + 0.01 * np.exp(2j * np.pi * 50e3 * t)).astype(np.complex64)
    assert adsb.suppress_interference(centred, rate) is centred
    assert np.all(np.isfinite(adsb.suppress_interference(np.zeros_like(clean), rate)))


def test_noise_is_no_aircraft():
    assert receive(signal([], seconds=2)) == []


def test_noise_of_one_step_is_no_work():
    # An RTL-SDR on a quiet antenna: noise of one or two steps of its 8 bits. Its median is
    # far below its mean, and 15,000 places a second looked like a frame.
    rng = np.random.default_rng(1)
    x = rng.normal(0, 0.0095 * 0.5**0.5, (240_000, 2))
    x = ((np.floor(x * 127.5) + 0.5) / 127.5).astype(np.float32).view(np.complex64)[:, 0]
    levels = adsb._Levels(x.copy(), 6, 5)
    at, _ = adsb._candidates(levels, len(x) * 5)
    assert len(at) < 30


def test_one_wrong_bit_is_repaired_but_starts_no_aircraft():
    good = POSITIONS[0]
    wrong = bytearray(good)
    wrong[6] ^= 0x10
    [(t, frame)] = receive(signal([bytes(wrong)], seconds=0.3))
    assert frame.msg == good and frame.repaired
    sky = adsb.Sky()
    sky.add(t, frame)
    assert not sky.aircraft
    sky.add(t, adsb.Frame(0, good, 0.1, 0x4B1800))
    sky.add(t, frame)
    assert sky.aircraft[0x4B1800].messages == 3


def test_two_repaired_frames_with_one_address_start_an_aircraft():
    def frame(address):
        return adsb.Frame(0, modes.encode_position(address, 47, 8, 30000, 0), 0.1, address, 2)

    sky = adsb.Sky()
    for t, address in ((0, 0x4B1800), (1, 0x4B1801), (90, 0x4B1801), (91, 0x4B1802)):
        sky.add(t, frame(address))
    assert not sky.aircraft  # another address each time, or too long ago
    sky.add(100, frame(0x4B1802))
    assert list(sky.aircraft) == [0x4B1802]
    assert sky.aircraft[0x4B1802].messages == 2


def test_the_first_repaired_frame_counts_once_the_aircraft_is_sure():
    def frame(feet, odd, repaired):
        msg = modes.encode_position(0x4B1800, 47.0, 8.0, feet, odd)
        return adsb.Frame(0, msg, 0.1, 0x4B1800, repaired)

    sky = adsb.Sky()
    sky.add(0.0, frame(30000, 0, 2))
    assert not sky.aircraft
    sky.add(4.0, frame(30100, 1, 0))
    [row] = sky.report(4.0, 4.0)["aircraft"]
    assert row["messages"] == 2 and row["lat"] == pytest.approx(47.0, abs=1e-3)
    assert row["alt_baro"] == 30100
    sky = adsb.Sky()
    sky.add(0.0, frame(8000, 0, 2))  # a wrong repair: no aircraft climbs like that
    sky.add(4.0, frame(30100, 1, 0))
    assert sky.aircraft[0x4B1800].messages == 1


def test_a_repaired_message_without_an_altitude_is_not_refused_for_one():
    """The parity of a DF 11 stands where a DF 17 has its type: it looked like an altitude."""
    replies = ((a, all_call(a)) for a in range(0x4B0000, 0x4C0000, 257))
    address, reply = next((a, m) for a, m in replies if 9 <= modes.typecode(m) <= 18)
    sky = adsb.Sky()
    sky.add(0.0, adsb.Frame(0, modes.encode_position(address, 47, 8, 9000, 0), 0.1, address))
    sky.add(1.0, adsb.Frame(0, reply, 0.1, address, 2))
    assert sky.aircraft[address].messages == 2
    assert sky.aircraft[address].data["alt_baro"] == 9000


def test_a_wrong_repair_moves_no_aircraft():
    def frame(lat, feet, odd, repaired):
        msg = modes.encode_position(0x4B1800, lat, 8.0, feet, odd)
        return adsb.Frame(0, msg, 0.1, 0x4B1800, repaired)

    sky = adsb.Sky()
    row = lambda t: sky.report(t, t)["aircraft"][0]  # noqa: E731
    sky.add(0.0, frame(47.0, 30000, 0, 0))
    sky.add(0.5, frame(47.0, 30000, 1, 0))
    sky.add(1.0, frame(47.0, 12000, 0, 2))
    assert row(1.0)["alt_baro"] == 30000 and row(1.0)["messages"] == 2
    sky.add(1.5, frame(47.3, 30000, 0, 2))
    assert row(1.5)["lat"] == pytest.approx(47.0, abs=1e-3)
    sky.add(2.0, frame(47.002, 30100, 0, 2))  # a right one
    assert row(2.0)["lat"] == pytest.approx(47.002, abs=1e-3) and row(2.0)["alt_baro"] == 30100
    sky.add(2.5, frame(47.3, 12000, 0, 0))  # a whole frame is believed
    assert row(2.5)["lat"] == pytest.approx(47.3, abs=1e-3) and row(2.5)["alt_baro"] == 12000


def test_answers_to_radars_need_a_known_address():
    x = signal([masked(5, 0x0808, 0x4B1800)], seconds=0.3)
    assert receive(x) == []
    [(_, frame)] = receive(x, known=[0x111111, 0x4B1800])
    assert frame.address == 0x4B1800 and modes.df(frame.msg) == 5


@pytest.mark.parametrize("phase", [True, False])
def test_weak_answers_to_radars(phase, monkeypatch):
    # No bit of theirs can be repaired. What helps them: no limit on the preamble of
    # their own (with it 0.53 were read), and no part of a neighbour's pulse in a bit
    # (0.65 before that). It must work without the phase too: newer transponders may
    # send data in the phase of their pulses (DO-260C).
    if not phase:
        monkeypatch.setattr(adsb, "_by_phase", lambda *_: [])
    known = [0x4B1800, 0x3C6444, 0xA0B1C2]
    kinds = ((4, 7), (5, 7), (20, 14))
    answers = [
        masked(kinds[i % 3][0], 0x0010 + (i << 7), known[i // 3 % 3], kinds[i % 3][1])
        for i in range(60)
    ]
    got = [f.msg for _, f in receive(signal(answers * 4, seconds=2.4, snr_db=13), known=known)]
    assert set(got) <= set(answers) and len(got) > (0.95 if phase else 0.85) * 4 * len(answers)


def test_the_carrier_may_be_far_off():
    # The stick's clock and the transponder's: up to 1 MHz each way is allowed.
    x = signal(POSITIONS, snr_db=11)
    for offset in (-900e3, -300e3, 250e3, 700e3):
        shifted = x * np.exp(2j * np.pi * offset / 2.4e6 * np.arange(len(x))).astype(np.complex64)
        got = {f.msg for _, f in receive(shifted)}
        assert got <= set(POSITIONS) and len(got) >= 36


def test_noise_that_fits_an_address_changes_no_aircraft():
    # The parity of an answer to a radar carries the address, so nothing else shows that
    # it is one. A value that is new and far from the last one must come twice.
    def answer(kind, code):
        return adsb.Frame(0, masked(kind, code, 0x4B1800), 0.1, 0x4B1800)

    def row(t):
        return sky.report(t, t)["aircraft"][0]

    level, near, far = 0x1838, 0x1839, 0x0838
    assert [adsb.altitude13(c) for c in (level, near, far)] == [38000, 38025, 12400]
    sky = adsb.Sky()
    sky.add(0.0, adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    sky.add(1.0, answer(4, level))
    sky.add(2.0, answer(4, far))
    assert row(2.0)["alt_baro"] == 38000 and row(2.0)["messages"] == 2
    sky.add(3.0, answer(4, near))
    assert row(3.0)["alt_baro"] == 38025
    sky.add(4.0, answer(0, far))  # twice: so it was the first one that was wrong
    assert row(4.0)["alt_baro"] == 12400
    sky.add(6.0, answer(4, 0x0040))  # metres: no aircraft sends that
    assert row(6.0)["messages"] == 4
    sky.add(7.0, answer(5, 0x0808))
    first = row(7.0)["squawk"]
    sky.add(8.0, answer(5, 0x0AAA))
    assert row(8.0)["squawk"] == first
    sky.add(9.0, answer(21, 0x0AAA))
    assert row(9.0)["squawk"] == adsb.squawk(0x0AAA) != first


def all_call(address, radar=0):
    """DF 11: what an aircraft sends by itself (radar 0), or answers to that radar."""
    head = bytes([11 << 3 | 5]) + address.to_bytes(3, "big")
    return head + (modes.crc24(head) ^ radar).to_bytes(3, "big")


@pytest.mark.parametrize(
    "first, kind",
    [(0x8D, "mode_s"), (0x90, "adsb_icao_nt"), (0x91, "adsb_other"), (0x92, "tisb_icao")],
)
def test_a_ground_station_is_told_from_an_aircraft(first, kind):
    # The box's antenna meter needs senders that never fly. 24: the state of a ground system.
    head = bytes([first]) + (0x4B3FFF).to_bytes(3, "big") + bytes([24 << 3, 0, 0, 0, 0, 0, 0])
    sky = adsb.Sky()
    for t in range(3):
        sky.add(float(t), adsb.Frame(0, head + modes.crc24(head).to_bytes(3, "big"), 0.1, 0x4B3FFF))
    (row,) = sky.report(3.0, 1e9)["aircraft"]
    assert (row["type"], row["messages"]) == (kind, 3) and "alt_baro" not in row


def test_an_answer_with_a_radar_number_names_no_new_aircraft():
    # 80 of the 2^24 parities would do for one, so noise came through as an aircraft
    # that was heard once.
    x = signal([all_call(0x4B1800, 42)], seconds=0.3)
    assert receive(x) == []
    assert [f.address for _, f in receive(x, known=[0x111111, 0x4B1800])] == [0x4B1800]
    assert [f.address for _, f in receive(signal([all_call(0x4B1800)], seconds=0.3))] == [0x4B1800]


def test_an_aircraft_heard_once_is_not_shown_yet():
    sky = adsb.Sky()
    sky.add(0.0, adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    assert sky.report(1.0, 1.0)["aircraft"] == [] and sky.known(1.0) == [0x4B1800]
    sky.add(1.5, adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    assert [p["messages"] for p in sky.report(2.0, 2.0)["aircraft"]] == [2]


def test_a_repaired_answer_must_say_what_the_aircraft_said_before():
    def answer(kind, code, repaired):
        return adsb.Frame(0, masked(kind, code, 0x4B1800), 0.1, 0x4B1800, repaired)

    def row(t):
        return sky.report(t, t)["aircraft"][0]

    sky = adsb.Sky()
    sky.add(0.0, adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    sky.add(0.1, adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    sky.add(0.5, answer(4, 0x1838, 1))
    sky.add(0.6, answer(5, 0x0808, 2))
    assert row(0.6)["messages"] == 2 and "alt_baro" not in row(0.6) and "squawk" not in row(0.6)
    sky.add(1.0, answer(4, 0x1838, 0))  # 38000 ft
    sky.add(1.1, answer(5, 0x0808, 0))
    sky.add(1.5, answer(4, 0x1839, 2))  # 38025 ft
    sky.add(1.6, answer(5, 0x0808, 1))
    assert row(1.6)["messages"] == 6 and row(1.6)["alt_baro"] == 38025
    for t in (2.0, 2.1, 2.2):  # not even when it comes again: the same noise may fit
        sky.add(t, answer(4, 0x1938, 1))
        sky.add(t, answer(5, 0x0809, 1))
    assert row(2.2)["messages"] == 6 and row(2.2)["alt_baro"] == 38025


def test_a_busy_computer_leaves_the_weakest_out():
    told, receiver = [], adsb.Receiver(2_400_000)
    pace = adsb.Pace(receiver, told.append)
    for _ in range(100):
        pace.add(0.05, 0.1)
    assert receiver.phase and not told
    for _ in range(60):
        pace.add(0.12, 0.1)
    assert not receiver.phase and len(told) == 1
    assert receiver.feed(signal(POSITIONS)[:240_000])  # the others still come
    for _ in range(500):
        pace.add(0.02, 0.1)
    assert not receiver.phase
    for _ in range(200):
        pace.add(0.02, 0.1)
    assert receiver.phase and len(told) == 1
    # Still too busy: the next try comes later. After a good minute it starts anew.
    for _ in range(60):
        pace.add(0.12, 0.1)
    assert not receiver.phase and "again in 2 minutes" in told[1]
    for _ in range(1900):
        pace.add(0.02, 0.1)
    assert receiver.phase
    for _ in range(60):
        pace.add(0.12, 0.1)
    assert not receiver.phase and "again in a minute" in told[2]


def test_a_computer_too_slow_for_the_strong_ones_too_is_told_once():
    told, receiver = [], adsb.Receiver(2_400_000)
    pace = adsb.Pace(receiver, told.append)
    for _ in range(400):
        pace.add(0.2, 0.1)
    assert not receiver.phase and len(told) == 2
    assert "about 50 % of the samples are lost" in told[1]


def test_two_masked_lengths():
    long = masked(20, 0x1838, 0x4B1800, size=14)
    [(_, frame)] = receive(signal([long], seconds=0.3), known=[0x4B1800])
    assert frame.msg == long


def test_rates():
    for rate, step in ((2.4e6, 5), (2.5e6, 4), (3e6, 4), (4e6, 3), (6e6, 2), (10e6, 1), (12e6, 1)):
        assert adsb.grid_step(rate) == step
    for rate in (2.0e6, 20e6):
        with pytest.raises(ValueError, match=r"2\.4 to 12"):
            adsb.Receiver(rate)
    with pytest.raises(ValueError, match="no pulse grid"):
        adsb.Receiver(2_413_331)


# -- fields; the frames are those of "The 1090 MHz Riddle" and pyModeS' tests --


def hexmsg(text):
    return bytes.fromhex(text)


PLACE = (46.5, 7.0)  # a made-up antenna
FAST = 420, 90.0  # knots, toward east


def flying(address, lat, lon, feet, odd, repaired=0):
    return adsb.Frame(
        0, modes.encode_position(address, lat, lon, feet, odd), 0.1, address, repaired
    )


def speed(address, knots, track, above=0):
    """A type 19 squitter; `above`: feet of the height by GPS over the one by pressure."""
    east, north = (knots * f(math.radians(track)) for f in (math.sin, math.cos))
    me = 19 << 51 | 1 << 48 | (east < 0) << 42 | (abs(round(east)) + 1) << 32
    me |= (north < 0) << 31 | (abs(round(north)) + 1) << 21 | (above < 0) << 7
    return adsb.Frame(0, modes.squitter(address, me | (abs(above) // 25 + 1)), 0.1, address)


def rolling(address, lat, lon, odd, code=0, heading=None, repaired=0):
    c = modes.cpr_encode(lat, lon, odd, modes.GROUND)
    turn = 0 if heading is None else 1 << 43 | round(heading * 128 / 360) << 36
    me = 7 << 51 | code << 44 | turn | c.odd << 34 | c.lat << 17 | c.lon
    return adsb.Frame(0, modes.squitter(address, me), 0.1, address, repaired)


def seen(sky, t):
    return {int(r["hex"], 16): r for r in sky.report(t, t)["aircraft"]}


def test_a_place_on_the_ground_needs_two_messages_that_agree():
    sky = adsb.Sky(near=PLACE)
    sky.add(0.0, rolling(0x4B1800, 46.6, 7.1, 0, 37, 90.0))
    sky.add(1.0, rolling(0x4B1800, 46.6, 7.1, 0, 37, 90.0))
    row = seen(sky, 1.0)[0x4B1800]
    assert "lat" not in row and (row["alt_baro"], row["gs"], row["track"]) == ("ground", 14.0, 90.0)
    sky.add(2.0, rolling(0x4B1800, 46.6, 7.1, 1, 1))
    row = seen(sky, 2.0)[0x4B1800]
    assert (row["lat"], row["lon"]) == pytest.approx((46.6, 7.1), abs=1e-4)
    assert row["gs"] == 0 and row["type"] == "adsb_icao"
    # From then on one is enough, also a repaired one, but not if it jumps.
    sky.add(60.0, rolling(0x4B1800, 46.61, 7.12, 0, repaired=2))
    sky.add(61.0, rolling(0x4B1800, 46.95, 7.12, 0, repaired=2))
    assert seen(sky, 61.0)[0x4B1800]["lat"] == pytest.approx(46.61, abs=1e-4)
    # An airport 130 km away would come out on this side: its two halves tell.
    for t, odd in ((0.0, 0), (1.0, 1), (2.0, 0)):
        sky.add(100 + t, rolling(0x4B1801, 47.7, 7.0, odd))
    assert "lat" not in seen(sky, 102.0)[0x4B1801]
    # Without the antenna's place nothing says which of the zones it is.
    blind = adsb.Sky()
    for t in range(4):
        blind.add(float(t), rolling(0x4B1800, 46.6, 7.1, t % 2))
    assert "lat" not in seen(blind, 3.0)[0x4B1800]


@pytest.mark.parametrize(
    "code, knots",
    [(1, 0), (2, 0.125), (9, 1), (13, 2), (39, 15), (94, 70), (109, 100), (123, 170), (124, 175)],
)
def test_speeds_on_the_ground(code, knots):
    assert adsb.taxiing(rolling(1, *PLACE, 0, code).msg) == {"gs": knots}


def test_a_place_on_the_ground_without_speed_or_direction():
    assert (
        adsb.taxiing(rolling(1, *PLACE, 0).msg)
        == adsb.taxiing(rolling(1, *PLACE, 0, 125).msg)
        == {}
    )


def test_a_low_aircraft_has_a_place_from_one_message():
    sky = adsb.Sky(near=PLACE)
    for address, feet, repaired in ((0x4B1800, 3000, 0), (0x4B1801, 30000, 0), (0x4B1802, 3000, 1)):
        sky.add(0.0, adsb.Frame(0, all_call(address), 0.1, address))
        sky.add(1.0, flying(address, 46.9, 6.5, feet, 0, repaired))
    rows = seen(sky, 1.0)
    assert (rows[0x4B1800]["lat"], rows[0x4B1800]["lon"]) == pytest.approx((46.9, 6.5), abs=1e-4)
    assert "lat" not in rows[0x4B1801]  # may be a zone further away
    assert "lat" not in rows[0x4B1802]  # repaired


def test_two_messages_far_apart_give_a_place_when_the_speed_is_known():
    def heard(lat, lon, fast=True, pause=40.0):
        sky = adsb.Sky(near=PLACE)
        sky.add(0.0, flying(0x4B1800, lat, lon, 35000, 0))
        if fast:
            sky.add(1.0, speed(0x4B1800, *FAST))
        east = 420 * 1.852 / 3600 * pause / 111.2 / math.cos(math.radians(lat))
        sky.add(pause, flying(0x4B1800, lat, lon + east, 35000, 1))
        row = seen(sky, pause)[0x4B1800]
        return (row["lat"] - lat, row["lon"] - lon - east) if "lat" in row else None

    assert heard(47.5, 8.0) == pytest.approx((0, 0), abs=1e-4)
    assert heard(47.5, 8.0, fast=False) is None  # nobody knows how far it flew
    assert heard(47.5, 8.0, pause=80.0) is None
    for lat, lon in ((50.2, 7.0), (42.9, 7.0), (46.5, 12.5), (46.5, 1.5)):  # beyond 333 km
        assert heard(lat, lon) is None


def test_zones_of_one_width_say_nothing():
    """Where the number of zones changes, those of an even and an odd message can be equally
    wide: both halves of an aircraft 508 km away then agree on the same wrong place."""
    sky = adsb.Sky(near=PLACE)
    sky.add(0.0, flying(0x4B1800, 44.196, 12.5, 35000, 0))
    sky.add(1.0, speed(0x4B1800, 420, 180.0))
    sky.add(25.7, flying(0x4B1800, 44.146, 12.5, 35000, 1))
    assert "lat" not in seen(sky, 26.0)[0x4B1800]


def test_after_a_silence_one_message_goes_on_from_the_last_place():
    sky = adsb.Sky()
    sky.add(0.0, flying(0x4B1800, 47.0, 8.0, 35000, 0))
    sky.add(0.5, flying(0x4B1800, 47.0, 8.0, 35000, 1))
    sky.add(150.0, flying(0x4B1800, 47.0, 8.4, 35000, 0))
    row = seen(sky, 150.0)[0x4B1800]
    assert row["lon"] == pytest.approx(8.4, abs=1e-4) and row["seen_pos"] == 0.0
    sky.add(190.0, flying(0x4B1800, 47.0, 9.9, 35000, 0))  # 114 km in 40 s
    assert seen(sky, 190.0)[0x4B1800]["lon"] == pytest.approx(8.4, abs=1e-4)


def test_the_height_by_gps():
    assert adsb.height_above(hexmsg("8D485020994409940838175B284F")) == 550
    sky = adsb.Sky()
    sky.add(0.0, flying(0x4B1800, 47.0, 8.0, 35000, 0))
    sky.add(1.0, speed(0x4B1800, *FAST, above=-300))
    assert seen(sky, 1.0)[0x4B1800]["alt_geom"] == 34700
    sky.add(30.0, flying(0x4B1800, 47.0, 8.0, 36000, 0))
    assert seen(sky, 30.0)[0x4B1800]["alt_geom"] == 35700
    assert "alt_geom" not in seen(sky, 90.0)[0x4B1800]  # the weather and the place change it
    sky.add(91.0, rolling(0x4B1800, 47.0, 8.0, 0))
    sky.add(92.0, speed(0x4B1800, *FAST, above=100))
    assert "alt_geom" not in seen(sky, 92.0)[0x4B1800]
    nothing = modes.squitter(1, 19 << 51 | 1 << 48)
    assert adsb.height_above(nothing) is None and adsb.height_above(nothing[:10] + b"\x7f") is None


def test_what_a_ground_station_repeats_does_not_mix_with_the_aircraft():
    def repeated(t, form, lat):
        msg = bytearray(modes.encode_position(0x4B1800, lat, 8.0, 9000, int(t) % 2))
        msg[0] = 18 << 3 | form
        head = bytes(msg[:11])
        sky.add(t, adsb.Frame(0, head + modes.crc24(head).to_bytes(3, "big"), 0.1, 0x4B1800))

    sky = adsb.Sky()
    for t in range(4):
        repeated(float(t), 3, 47.0)  # coarse: bits of another meaning
    assert not {"lat", "alt_baro", "type"} & (seen(sky, 3.0)[0x4B1800].keys() - {"type"})
    repeated(4.0, 2, 47.0)
    repeated(5.0, 2, 47.0)
    row = seen(sky, 5.0)[0x4B1800]
    assert row["type"] == "tisb_icao" and row["lat"] == pytest.approx(47.0, abs=1e-4)
    sky.add(6.0, flying(0x4B1800, 47.01, 8.0, 9000, 0))  # its own word counts more
    repeated(7.0, 2, 47.05)
    row = seen(sky, 7.0)[0x4B1800]
    assert row["type"] == "adsb_icao" and row["lat"] == pytest.approx(47.01, abs=1e-4)


def test_callsign():
    assert adsb.callsign(hexmsg("8D4840D6202CC371C32CE0576098")) == "KLM1023"
    assert adsb.category(hexmsg("8D4840D6202CC371C32CE0576098")) == "A0"


def test_velocity_over_ground():
    v = adsb.velocity(hexmsg("8D485020994409940838175B284F"))
    assert v["gs"] == pytest.approx(159.2, abs=0.1) and v["track"] == pytest.approx(182.9, abs=0.1)
    assert v["geom_rate"] == -832 or v.get("baro_rate") == -832


def test_airspeed_and_heading():
    v = adsb.velocity(hexmsg("8DA05F219B06B6AF189400CBC33F"))
    assert v["tas"] == 375 and v["mag_heading"] == pytest.approx(244.0, abs=0.1)
    assert v["baro_rate"] == -2304 or v.get("geom_rate") == -2304


def test_altitudes():
    assert adsb.altitude12(0xC38) == 38000  # 8D40621D58C382D690C8AC2863A7
    assert adsb.altitude13(0x14B4) == 32300  # A02014B400000000000000F9D514
    assert adsb.altitude13(0) is None
    for feet in range(-1000, 50000, 25):
        n = (feet + 1000) // 25
        code = (n & 0x7E0) << 2 | (n & 0x10) << 1 | 0x10 | n & 0xF
        assert adsb.altitude13(code) == feet


def test_altitudes_in_steps_of_100_feet():
    heights = [adsb.altitude13(code) for code in range(1, 1 << 13) if not code & 0x50]
    heights = [h for h in heights if h is not None]
    assert len(heights) == len(set(heights)) and min(heights) == -1200
    assert {h for h in heights if h <= 126700} >= set(range(-1000, 60000, 100))


def test_squawk():
    assert adsb.squawk(0x092D) == "1346"  # A800292DFFBBA9383FFCEB903D01


def test_positions_and_the_report():
    sky = adsb.Sky(near=(52.0, 4.0))
    for t, text in (
        (0.0, "8D40621D58C382D690C8AC2863A7"),
        (1.0, "8D40621D58C386435CC412692AD6"),
        (2.0, "8D4840D6202CC371C32CE0576098"),
        (2.0, "8D4840D6202CC371C32CE0576098"),
    ):
        msg = hexmsg(text)
        sky.add(t, adsb.Frame(0, msg, 0.1, int.from_bytes(msg[1:4], "big")))
    doc = sky.report(3.0, 1_000_003.0)
    assert doc["messages"] == 4 and doc["now"] == 1_000_003.0
    first, second = doc["aircraft"]
    assert first["hex"] == "40621d" and first["alt_baro"] == 38000
    assert (first["lat"], first["lon"]) == pytest.approx((52.266, 3.939), abs=0.02)
    assert first["seen"] == first["seen_pos"] == 2.0 and first["rssi"] == -20.0
    assert second["flight"] == "KLM1023" and "lat" not in second
    # A position the antenna cannot hear is a decoding error.
    far = adsb.Sky(near=(0.0, 0.0))
    for t, text in ((0.0, "8D40621D58C382D690C8AC2863A7"), (1.0, "8D40621D58C386435CC412692AD6")):
        far.add(t, adsb.Frame(0, hexmsg(text), 0.1, 0x40621D))
    assert "lat" not in far.report(1.0, 1.0)["aircraft"][0]
    assert sky.report(1000.0, 1.0)["aircraft"] == []


def identity(address, name="TEST123"):
    letters = [adsb.CHARSET.index(c) if c != " " else 32 for c in name.ljust(8)]
    me = 4 << 51 | 3 << 48 | sum(v << (42 - 6 * k) for k, v in enumerate(letters))
    return adsb.Frame(0, modes.squitter(address, me), 0.1, address)


def test_squitters_are_counted_by_what_they_say():
    """`es`: what sdrbox/reachcount.py compares with the rates aircraft send at."""
    sky, plane = adsb.Sky(near=PLACE), 0x4B1800
    assert adsb.callsign(identity(plane).msg) == "TEST123"
    for k in range(6):
        sky.add(k / 2, flying(plane, 46.6, 7.1 + k / 1000, 9000, k % 2))
    for k in range(4):
        sky.add(k / 2 + 0.1, speed(plane, *FAST))
    sky.add(3.0, identity(plane))
    row = sky.report(3.0, 1_000_123.4)["aircraft"][0]
    assert row["es"] == [6, 0, 4, 1, 123] and row["messages"] == 11
    # The mark stays as long as the aircraft is followed.
    assert sky.report(9.0, 1_000_999.0)["aircraft"][0]["es"] == [6, 0, 4, 1, 123]
    # Answers to radars, a position it cannot have said, and what a ground station
    # repeats are none of what it sends at a known rate.
    sky.add(10.0, adsb.Frame(0, masked(4, 0x1838, plane), 0.1, plane))
    sky.add(10.1, adsb.Frame(0, all_call(plane), 0.1, plane))
    sky.add(10.2, flying(plane, 48.6, 7.1, 9000, 0, repaired=2))
    message = bytearray(flying(plane, 46.6, 7.1, 9000, 1).msg)
    message[0] = 18 << 3 | 2
    head = bytes(message[:11])
    for t in (10.3, 80.0):  # beside its own messages, and long after them
        sky.add(t, adsb.Frame(0, head + modes.crc24(head).to_bytes(3, "big"), 0.1, plane))
    assert sky.report(80.0, 2_000_000.0)["aircraft"][0]["es"] == [6, 0, 4, 1, 123]
    # A repaired one that fits counts once. On the ground there is another count.
    sky.add(81.0, flying(plane, 46.6, 7.1, 9000, 0, repaired=1))
    sky.add(82.0, rolling(plane, 46.6, 7.1, 0, 37, 90.0))
    assert sky.report(82.0, 2_000_000.0)["aircraft"][0]["es"] == [7, 1, 4, 1, 123]
    # Away for more than five minutes: it starts again, with another mark.
    sky.report(500.0, 2_000_400.0)
    sky.add(501.0, identity(plane))
    sky.add(502.0, identity(plane))
    assert sky.report(502.0, 2_000_457.0)["aircraft"][0]["es"] == [0, 0, 0, 2, 457]


def test_the_first_repaired_squitter_of_an_aircraft_counts_once():
    sky = adsb.Sky(near=PLACE)
    sky.add(0.0, flying(0x4B1800, 46.6, 7.1, 9000, 0, repaired=1))
    sky.add(0.5, flying(0x4B1800, 46.6, 7.1, 9000, 1))
    assert seen(sky, 1.0)[0x4B1800]["es"][:4] == [2, 0, 0, 0]


def test_what_only_answers_radars_has_no_count():
    sky = adsb.Sky()
    for t in range(3):
        sky.add(float(t), adsb.Frame(0, all_call(0x4B1800), 0.1, 0x4B1800))
    assert "es" not in seen(sky, 3.0)[0x4B1800]


@pytest.mark.parametrize(("snr_db", "least", "most"), [(25, 1.0, 1.0), (8, 0.1, 0.95)])
def test_the_counts_are_the_messages_that_were_read(snr_db, least, most):
    """Made-up samples through the whole decoder: strong ones all, weak ones as many as
    came out of it, each once."""
    planes, sent = [0x4B1800 + i for i in range(5)], []
    for k in range(48):
        for i, plane in enumerate(planes):
            place = 46.5 + i / 10, 7 + k / 2000
            sent.append((plane, 0, flying(plane, *place, 9000, k % 2).msg))
            sent.append((plane, 2, speed(plane, 400 + k, 90.0).msg))
            if k % 10 == i:
                sent.append((plane, 3, identity(plane, f"TEST{k:02d}").msg))
    x = signal([m for *_, m in sent], seconds=4, snr_db=snr_db)
    read, sky = {}, adsb.Sky(near=PLACE)
    add = sky.add

    def watched(t, frame):
        plane = sky.aircraft.get(frame.address)
        before = plane.messages if plane else 0
        add(t, frame)  # calls this again for a first repaired one that was kept
        plane = sky.aircraft.get(frame.address)
        if modes.df(frame.msg) == 17 and plane and plane.messages == before + 1:
            read[frame.msg] = read.get(frame.msg, 0) + 1

    sky.add = watched
    docs = []
    blocks = (x[i : i + 240_000] for i in range(0, len(x), 240_000))
    adsb.run(blocks, 2_400_000, sky, docs.append, lambda: 1e9)
    assert set(read.values()) == {1} and set(read) <= {m for *_, m in sent}
    assert least * len(sent) <= len(read) <= most * len(sent)
    want = {p: [0, 0, 0, 0] for p in planes}
    for plane, kind, msg in sent:
        want[plane][kind] += msg in read
    assert {int(r["hex"], 16): r["es"][:4] for r in docs[-1]["aircraft"]} == want


def samples(x):
    raw = np.empty((len(x), 2), "<i2")
    raw[:, 0], raw[:, 1] = x.real * 32767, x.imag * 32767
    return raw.tobytes()


def command(*argv):
    parser = argparse.ArgumentParser()
    adsb.add_parser(parser.add_subparsers())
    args = parser.parse_args(["adsb", *argv])
    args.fn(args)


@pytest.fixture
def stdin(monkeypatch):
    """The command reads samples from here; its stop signals are put back."""
    x = signal(POSITIONS[:2] * 20, seconds=2.5)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(samples(x) + b"\0\0")))
    before = signals.getsignal(signals.SIGTERM)
    yield
    signals.signal(signals.SIGTERM, before)


def test_a_stream_of_samples_becomes_aircraft_json(tmp_path, stdin, monkeypatch, capsys):
    monkeypatch.setattr(adsb, "TELL_S", 2)
    command("-", "--json-dir", str(tmp_path / "decoded" / "adsb"), "--lat", "47", "--lon", "8")
    doc = json.loads((tmp_path / "decoded" / "adsb" / "aircraft.json").read_text())
    assert doc["messages"] == 40 and abs(doc["now"] - time.time()) < 60
    a, b = doc["aircraft"]
    assert (a["hex"], b["hex"]) == ("4b1800", "4b1801") and a["messages"] == 20
    assert a["alt_baro"] == 12000 and "2 aircraft, 0 with a position" in capsys.readouterr().err
    assert [p.name for p in (tmp_path / "decoded" / "adsb").iterdir()] == ["aircraft.json"]


@pytest.mark.parametrize("options", [(), ("--suppress-interference",)])
def test_without_a_file_it_prints_what_it_heard(stdin, capsys, options):
    command("-", *options)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["hex"] for r in rows] == ["4b1800", "4b1801"]


def test_a_reader_that_holds_the_file_stops_nothing(tmp_path, monkeypatch):
    def held(*_args):
        raise PermissionError("in use")  # Windows, while somebody reads it

    monkeypatch.setattr(adsb.os, "replace", held)
    adsb.write_json(tmp_path / "aircraft.json", {"now": 1})


@pytest.fixture
def recording(tmp_path):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp import sigmf_io

    x = signal(POSITIONS[:2] * 10, seconds=1.0, rate=3_000_000)
    return sigmf_io.write_samples(tmp_path / "r", x, 3_000_000, 1090e6)


def test_a_recording(recording, capsys):
    before = signals.getsignal(signals.SIGTERM)
    try:
        command(f"file:{recording}")
    finally:
        signals.signal(signals.SIGTERM, before)
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["hex"] for r in rows] == ["4b1800", "4b1801"]


@pytest.mark.skipif(not shutil.which("env"), reason="needs env")
def test_the_windows_station_of_sdrbox(tmp_path, recording, monkeypatch):
    """The command sdrbox starts for an aircraft station there, on a recording."""
    commands = pytest.importorskip("sdrbox.commands")
    from sdrbox.config import parse
    from sdrbox.inventory import Device

    monkeypatch.setattr(commands.oscompat, "WINDOWS", True)
    station = {"device": "d", "run": "decoder", "decoder": "readsb", "freq": "1090M"}
    station["source"] = f"file:{recording}"
    conf = parse({"devices": {"d": {"match": {"driver": "rtlsdr"}}}, "stations": {"air": station}})
    settings = commands.Settings(
        data_dir=tmp_path, sdrdsp_dir=ROOT, sdrdsp_python=sys.executable, location=(47.0, 8.0)
    )
    monkeypatch.delenv("RUNTIME_DIRECTORY", raising=False)
    radio = Device("rtlsdr", "00000001")
    argv = commands.build(conf.stations["air"], radio, conf.devices["d"], settings)
    done = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    doc = json.loads((commands.live_json_dir(settings, "air") / "aircraft.json").read_text())
    assert [a["hex"] for a in doc["aircraft"]] == ["4b1800", "4b1801"], done.stderr

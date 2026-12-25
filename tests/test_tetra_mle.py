"""Neighbour cells and the security class: what a TETRA cell broadcasts about its network."""

from __future__ import annotations

import json

import numpy as np
import pytest

from sdrdsp.tetra import coding, mac, mle, receiver, scan, synth

HERE = 420.1125e6
NEAR = mle.Neighbour(cell_id=3, main_carrier=1404, load=1, synchronised=True, la=8)
ABROAD = mle.Neighbour(
    cell_id=9, main_carrier=776, band=4, offset=1, duplex=0, reverse=0, mcc=208, mnc=2, la=300
)


def _cell(**kw):
    return synth.Cell(mcc=228, mnc=12, colour=7, dl_hz=HERE, la=7, **kw)


def _heard(cell, seconds=2.2, seed=5):
    x = synth.iq(synth.slot_bits(cell, seconds, seed=seed), 144e3, 0.0, 25.0, seed=seed)
    return receiver.decode_iq(x, 144e3, HERE)


# --- the PDUs ---------------------------------------------------------------


def test_network_broadcast_round_trip():
    pdu = mle.Broadcast(load=2, neighbours=[NEAR, ABROAD])
    assert mle.Broadcast.parse(pdu.bits()) == pdu
    # The network time in front of the cells (48 bits) is skipped.
    timed = [*pdu.bits()[:22], 1, *mac.put(0x5B2A40BA7FF, 48), *pdu.bits()[23:]]
    assert mle.Broadcast.parse(timed) == pdu
    empty = mle.Broadcast()
    assert len(empty.bits()) == 22 and mle.Broadcast.parse(empty.bits()) == empty


def test_optional_fields_of_a_neighbour_are_skipped_in_order():
    """Power, access level, class, services, timeshare and frame offset stand after the LA."""
    more = mac.put(1, 1) + mac.put(5, 3) + mac.put(1, 1) + mac.put(9, 4)
    more += mac.put(1, 1) + mac.put(0xABCD, 16) + mac.put(1, 1) + mac.put(0x123, 12)
    more += mac.put(1, 1) + mac.put(17, 5) + mac.put(1, 1) + mac.put(40, 6)
    first = NEAR.bits()[:-6] + more
    head = [*mle.Broadcast().bits()[:-1], 1, 0, 1, *mac.put(2, 3)]
    got = mle.Broadcast.parse(head + first + ABROAD.bits())
    assert got.neighbours == [NEAR, ABROAD]


@pytest.mark.parametrize("kind", ["BL-UDATA", "BL-DATA", "BL-UDATA-FCS"])
def test_only_a_clear_message_to_everybody_is_opened(kind):
    sdu = mle.sdu(mle.Broadcast(neighbours=[NEAR]), kind)
    assert mle.read_sdu(sdu).neighbours == [NEAR]
    block = mle.resource(sdu, coding.SCH_F.n_type1)
    assert mle.Assembler().push(1, 0, block) == [mle.Broadcast(neighbours=[NEAR])]
    # The same message to one radio, or behind encryption: not looked at.
    for change in ({"address": 0x00BEEF}, {"encryption": 2}):
        assert mle.Assembler().push(1, 0, mle.resource(sdu, 268, **change)) == []
    if kind.endswith("FCS"):
        sdu[20] ^= 1
        assert mle.read_sdu(sdu) is None


def test_message_after_another_one_in_the_same_slot():
    other = mle.resource([1, 0, 1, 1], 0, address=0x00BEEF)
    block = other + mle.resource(mle.sdu(mle.Broadcast(neighbours=[NEAR])), 268 - len(other))
    (got,) = mle.Assembler().push(1, 0, block)
    assert got.neighbours == [NEAR]


def test_long_broadcast_arrives_in_fragments():
    cells = [ABROAD] * 7
    blocks = mle.fragments(mle.sdu(mle.Broadcast(neighbours=cells)), coding.SCH_F.n_type1)
    assert len(blocks) > 1 and all(len(b) == 268 for b in blocks)
    a = mle.Assembler()
    got = [a.push(2, 4 * i, b) for i, b in enumerate(blocks)]
    assert got[:-1] == [[]] * (len(blocks) - 1) and got[-1][0].neighbours == cells
    # A fragment that was lost, or came on another timeslot, ends the message.
    a = mle.Assembler()
    assert [a.push(2, 40 * i, b) for i, b in enumerate(blocks)] == [[]] * len(blocks)
    a = mle.Assembler()
    assert [a.push(i, 4 * i, b) for i, b in enumerate(blocks)] == [[]] * len(blocks)


def test_random_bits_never_crash_and_stay_bounded():
    r = np.random.default_rng(1)
    a = mle.Assembler()
    for i in range(3000):
        block = r.integers(0, 2, int(r.choice([124, 268]))).tolist()
        if i % 2:  # a plausible header in front: clear, to everybody
            block = (mle.resource([], 0, start=True) + block)[:268]
        for got in a.push(i % 4, i, block):
            assert len(got.neighbours) <= 7
    assert all(len(p.bits) <= mle.MAX_SDU_BITS for p in a.pending.values())


# --- on the air -------------------------------------------------------------


def test_receiver_lists_the_neighbour_cells():
    res = _heard(_cell(neighbours=[NEAR, ABROAD]))
    assert res["network"]["neighbour_broadcast"]
    assert res["neighbours"] == [
        {
            "cell_id": 9,
            "main_carrier_hz": 419_406_250,
            "uplink_hz": 409_406_250,
            "location_area": 300,
            "network": "208-2",
            "load": "unknown",
            "synchronised": False,
        },
        {
            "cell_id": 3,
            "main_carrier_hz": 435_112_500,  # the serving cell's band and offset
            "uplink_hz": 425_112_500,
            "location_area": 8,
            "network": "228-12",
            "load": "low",
            "synchronised": True,
        },
    ]
    assert "ssi" not in json.dumps(res).lower() and "address" not in json.dumps(res)
    assert _heard(_cell())["neighbours"] == []


def test_security_class_is_read_whichever_option_most_sysinfos_carry():
    res = _heard(_cell(security=mac.Security(authentication=True, class1=False, class3=True)))
    assert res["cell"]["security"] == {
        "authentication_required": True,
        "classes": [3],
        "text": "class 3 (changing keys), authentication required",
    }
    assert _heard(_cell())["cell"]["security"] is None


@pytest.mark.parametrize(
    ("raw", "encrypts", "classes", "text"),
    [
        # Bit order: authentication, class 1 accepted, class 3 instead of 2, then class details.
        (0b1_0_1_00000 << 12, True, [3], "class 3 (changing keys), authentication required"),
        (0b0_1_0_00101 << 12, True, [1, 2], "class 2 (fixed key), clear radios accepted too"),
        (0b1_0_0_00000 << 12, False, [1], "class 1 (no encryption), authentication required"),
        (0, False, [1], "class 1 (no encryption)"),
    ],
)
def test_security_information_element(raw, encrypts, classes, text):
    got = mac.Security.parse(raw).describe(encrypts)
    assert got["classes"] == classes and got["text"] == text


def test_scan_adds_neighbours_and_security_to_the_network():
    cells = [
        (_cell(neighbours=[NEAR], security=mac.Security(class1=True, class3=True)), 0.0),
        (synth.Cell(mcc=208, mnc=2, colour=9, dl_hz=419.40625e6, la=300), -6.0),
    ]
    x = synth.scene(cells, 420e6, rate=2.048e6, seconds=2.3, snr_db=30)
    nets = {n["mcc"]: n for n in scan.scan_iq(x, 2.048e6, 420e6)["networks"]}
    assert nets[228]["security"] == ["class 3 (changing keys), clear radios accepted too"]
    assert [c["main_carrier_hz"] for c in nets[228]["neighbours"]] == [435_112_500]
    assert nets[208]["security"] == [] and nets[208]["neighbours"] == []

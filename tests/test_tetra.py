"""sdrdsp.tetra: channel coding, PDUs, the receiver, the scan, and osmo-tetra agreement."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.inventions import tetra_monitor
from sdrdsp.tetra import coding, mac, mle, phy, receiver, scan, synth

ROOT = Path(__file__).resolve().parents[1]


# --- channel coding --------------------------------------------------------


@pytest.mark.parametrize("ch", [coding.BSCH, coding.SCH_HD, coding.SCH_F], ids=lambda c: c.name)
def test_channel_coding_round_trip_with_noise(ch):
    r = np.random.default_rng(5)
    seed = coding.scramble_seed(228, 12, 7)
    msgs = r.integers(0, 2, (40, ch.n_type1)).astype(np.uint8)
    coded = np.array([ch.encode(m, seed) for m in msgs])
    assert coded.shape[1] == ch.n_type5
    soft = (2.0 * coded - 1) + r.normal(0, 0.45, coded.shape)
    for (bits, ok), m in zip(ch.decode(soft, seed), msgs, strict=True):
        assert ok and (bits == m).all()


def test_wrong_scrambling_code_fails_the_crc():
    msg = np.random.default_rng(1).integers(0, 2, 124).astype(np.uint8)
    coded = coding.SCH_HD.encode(msg, coding.scramble_seed(228, 12, 7))
    [(_, ok)] = coding.SCH_HD.decode(2.0 * coded - 1, coding.scramble_seed(228, 12, 8))
    assert not ok


def test_crc_residue_and_rm_code():
    t2 = coding.add_crc_tail(np.ones(60, np.uint8))
    assert coding.crc_ok(t2, 60)
    t2[3] ^= 1
    assert not coding.crc_ok(t2, 60)
    info = np.array([1, 0, 1, 1, 0, 0, 1, 0, 1, 1, 1, 0, 0, 1], np.uint8)
    word = coding.rm3014_encode(info)
    soft = 2.0 * word - 1
    soft[[2, 9, 20]] *= -1  # three wrong bits: inside the code's reach
    bits, errs = coding.rm3014_decode(soft)
    assert (bits == info).all() and errs == 3


def test_scrambler_matches_the_standard_bsch_sequence_start():
    # BSCH seed (all identity bits zero): the sequence is fixed for every network.
    seq = coding.scramble_sequence(coding.BSCH_SEED, 32)
    assert seq.tolist() == coding.scramble_sequence(3, 32).tolist()
    assert coding.scramble_seed(0, 0, 0) == coding.BSCH_SEED


# --- PDUs ------------------------------------------------------------------


def test_sync_and_sysinfo_round_trip():
    s = mac.Sync(mcc=228, mnc=12, colour=7, tn=3, fn=18, mn=42, nwrk_broadcast=2)
    assert len(s.bits()) == 60
    assert mac.Sync.parse(s.bits()) == s
    si = synth.Cell(dl_hz=420.1125e6, encrypted_share=0.5).sysinfo()
    back = mac.SysInfo.parse(si.bits())
    assert back == si
    d = back.describe()
    assert d["main_carrier_hz"] == 420_112_500 and d["air_encryption"]
    assert d["uplink_hz"] == 410_112_500  # duplex code 0 in band 4: 10 MHz below


def test_raster_and_offsets():
    assert mac.carrier_fields(419.40625e6) == (4, 776, 1)
    assert mac.downlink_hz(4, 776, 1) == 419_406_250
    with pytest.raises(ValueError):
        mac.carrier_fields(420.001e6)


def test_summaries_never_carry_addresses():
    pdu = mac.resource_header(2) + [1] * 24 + [0] * 100
    s = mac.summarise(pdu)
    assert s.kind == "resource" and s.encryption == 2 and not s.extra
    assert mac.summarise(mac.null_pdu_bits(124)).kind == "null"


# --- receiver --------------------------------------------------------------


def _cell(**kw):
    return synth.Cell(mcc=228, mnc=12, colour=7, dl_hz=420.1125e6, **kw)


@pytest.mark.parametrize(
    ("rate", "offset", "snr"),
    [(144e3, 0.0, 25.0), (250e3, 3_500.0, 12.0), (2.048e6, -400e3, 15.0)],
)
def test_receiver_reads_network_cell_load_and_encryption(rate, offset, snr):
    bits = synth.slot_bits(_cell(encrypted_share=0.3, traffic_share=0.2), 3.0, seed=2)
    x = synth.iq(bits, rate, offset, snr, seed=2)
    res = receiver.decode_iq(x, rate, 420.1125e6 - offset, None if offset > -1e5 else offset)
    assert res["tetra"] and res["bsch_ok"] >= 3
    assert res["network"]["mcc"] == 228 and res["network"]["country"] == "Switzerland"
    assert res["network"]["colour_code"] == 7
    assert res["cell"]["main_carrier_hz"] == 420_112_500 and res["cell"]["is_main_carrier"]
    assert res["cell"]["air_encryption"]
    assert res["encryption"] == "mixed: some signalling encrypted"
    assert 0.1 < res["traffic_share"] < 0.35
    assert 0.15 < res["signalling"]["encrypted_share"] < 0.5
    assert abs(res["frequency_hz"] - 420.1125e6) < 30
    text = json.dumps(res)
    assert "address" not in text and "ssi" not in text.lower()


def test_receiver_survives_clock_drift_and_says_no_on_noise():
    bits = synth.slot_bits(_cell(), 3.0)
    x = synth.iq(bits, 250e3, 0, 18)
    n = len(x)
    idx = np.arange(0, n - 1, 1.00002)  # a 20 ppm sample clock
    drifted = np.interp(idx, np.arange(n), x.real) + 1j * np.interp(idx, np.arange(n), x.imag)
    res = receiver.decode_iq(drifted, 250e3)
    assert res["tetra"] and res["signalling"]["crc_failures"] == 0
    noise = np.random.default_rng(3).normal(0, 1, (2, 250_000))
    res = receiver.decode_iq(noise[0] + 1j * noise[1], 250e3)
    assert not res["tetra"] and "network" not in res


def test_traffic_slots_are_counted_not_decoded():
    bits = synth.slot_bits(_cell(traffic_share=0.6), 3.0, seed=4)
    res = receiver.decode_iq(synth.iq(bits, 144e3, 0, 30), 144e3)
    assert res["slot_usage"]["traffic"] > 50
    assert res["signalling"]["crc_failures"] == 0  # no traffic slot went to the decoder


def test_clear_cell():
    res = receiver.decode_iq(synth.iq(synth.slot_bits(_cell(), 2.5), 144e3, 0, 30), 144e3)
    assert res["encryption"] == "clear: no air-interface encryption offered or seen"


# --- scan ------------------------------------------------------------------


def test_scan_finds_neighbouring_carriers_and_networks():
    cells = [
        (_cell(la=7), 0.0),
        (synth.Cell(mcc=228, mnc=12, colour=7, dl_hz=420.1375e6, la=7), -3.0),
        (synth.Cell(mcc=208, mnc=2, colour=9, dl_hz=419.40625e6, la=300), -12.0),
    ]
    x = synth.scene(cells, 420e6, rate=2.048e6, seconds=2.5, snr_db=30)
    x = x * np.exp(2j * np.pi * 1700 * np.arange(len(x)) / 2.048e6)
    res = scan.scan_iq(x, 2.048e6, 420e6)
    mains = sorted(c["cell"]["main_carrier_hz"] for c in res["carriers"] if c.get("cell"))
    assert mains == [419_406_250, 420_112_500, 420_137_500]
    assert {n["mcc"] for n in res["networks"]} == {208, 228}
    ppm = [c["radio_error_ppm"] for c in res["carriers"] if "radio_error_ppm" in c]
    assert ppm and all(abs(p - 1700 / 420e6 * 1e6) < 0.2 for p in ppm)


@pytest.mark.parametrize("ppm", [67.3, -41.0])
def test_a_stick_that_is_far_off_is_noticed_from_two_cells(ppm):
    # A real RTL-SDR: 28 kHz at 420 MHz, more than a channel, so no carrier was where its
    # cell said, and the watch never knew.
    cells = [
        (_cell(la=7), 0.0),
        (synth.Cell(mcc=228, mnc=12, colour=7, dl_hz=420.3375e6, la=7), -3.0),
    ]
    x = synth.scene(cells, 420e6, rate=2.048e6, seconds=2.5, snr_db=30)
    x = x * np.exp(2j * np.pi * ppm * 420 * np.arange(len(x)) / 2.048e6)
    res = scan.scan_iq(x, 2.048e6, 420e6)
    assert res["radio_error_ppm"] == pytest.approx(ppm, abs=0.3)
    assert [c["cell"]["is_main_carrier"] for c in res["carriers"] if c.get("cell")] == [True] * 2
    # The dashboard gets where they really are, or it would list each of them beside itself.
    rows = tetra_monitor._compact(res)["carriers"]
    assert sorted(r["frequency_hz"] for r in rows) == pytest.approx(
        [420.1125e6, 420.3375e6], abs=200
    )


def _told(*rows):
    return [
        {"frequency_hz": hz, "cell": {"main_carrier_hz": main, "is_main_carrier": False}}
        for hz, main in rows
    ]


def test_traffic_carriers_are_no_error_of_the_radio():
    # One cell alone, two cells with different distances, and two that are both one channel
    # away, as their traffic carriers may be.
    a, b = 420_112_500, 421_237_500
    assert scan.far_off([]) is None and scan.far_off(_told((a + 28_000, a))) is None
    assert scan.far_off(_told((a + 28_000, a), (a + 53_000, a))) is None
    assert scan.far_off(_told((a + 28_000, a), (b - 50_000, b))) is None
    assert scan.far_off(_told((a + 25_000, a), (b + 25_000, b))) is None
    c = 422_012_500
    three = _told((a + 25_000, a), (b + 25_000, b), (c + 25_000, c), (c + 75_000, c))
    assert scan.far_off(three) == pytest.approx(59.4, abs=0.2)
    assert [t["cell"]["is_main_carrier"] for t in three] == [True, True, True, False]


def test_carrier_under_the_spike_of_a_zero_if_radio():
    """The live monitor tunes the middle of the slice, where such a radio adds a constant."""
    cells = [(synth.Cell(mcc=228, dl_hz=420e6), 0.0), (synth.Cell(mcc=208, dl_hz=420.05e6), 0.0)]
    x = synth.scene(cells, 420e6, rate=1.024e6, seconds=1.5) + 0.5 * np.exp(1j)
    res = scan.scan_iq(x, 1.024e6, 420e6)
    assert {c["network"]["mcc"] for c in res["carriers"] if c.get("network")} == {208, 228}


def test_scan_counts_a_cell_once_however_many_carriers_it_has(monkeypatch):
    def carrier(y, rate, freq, **_kw):
        main = 426_087_500 if freq < 428e6 else 425_237_500
        return {
            "frequency_hz": freq,
            "tetra": True,
            "network": {"mcc": 901, "mnc": 9999, "colour_code": 1},
            "cell": {
                "location_area": 7 if freq < 428e6 else 8,
                "main_carrier_hz": main,
                "air_encryption": False,
                "is_main_carrier": False,
            },
        }

    found = [(-1.9125e6, 20.0), (-2.4e6, 15.0), (2.1625e6, 12.0)]
    monkeypatch.setattr(scan, "candidates", lambda *_a: found)
    monkeypatch.setattr(scan.receiver, "decode_iq", carrier)
    res = scan.scan_iq(np.zeros(50_000, np.complex64), 5e6, 428e6)
    (net,) = res["networks"]
    assert len(net["carriers"]) == 3
    assert net["cells"] == 2 and net["main_carriers"] == [425_237_500, 426_087_500]


def test_scan_budget_caps_the_carriers():
    cells = [(synth.Cell(dl_hz=420e6 + k * 50e3, mnc=k + 1), 0.0) for k in range(4)]
    x = synth.scene(cells, 420.1e6, rate=1.024e6, seconds=1.5)
    res = scan.scan_iq(x, 1.024e6, 420.1e6, max_carriers=2)
    assert res["decoded"] == 2 and res["capped"]


# --- CLI, invention, panel entry point -------------------------------------


def _sdrdsp(*args, check=True):
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    p = subprocess.run(
        [sys.executable, "-m", "sdrdsp", *args], capture_output=True, text=True, env=env, cwd=ROOT
    )
    if check:
        assert p.returncode == 0, p.stderr + p.stdout
    return p


def test_cli_synth_decode_scan_and_demo(tmp_path):
    base = tmp_path / "t"
    _sdrdsp("tetra", "synth", str(base), "--freq", "420.1125M", "--centre", "420.2M",
            "--rate", "1.024M", "--encrypted", "1", "--mcc", "228", "--mnc", "5")  # fmt: skip
    meta = str(base) + ".sigmf-meta"
    one = json.loads(_sdrdsp("tetra", "decode", meta, "--freq", "420.1125M").stdout)
    assert one["network"]["mnc"] == 5 and one["encryption"] == "signalling encrypted"
    many = json.loads(_sdrdsp("tetra", "scan", meta).stdout)
    assert many["tetra_carriers"] == 1
    report = tmp_path / "scan.json"
    report.write_text(json.dumps(many))
    verify = (
        "tetra",
        "verify",
        str(report),
        "--source",
        "synthetic",
        "--radio",
        "other",
        "--gain-db",
        "0",
    )
    result = json.loads(_sdrdsp(*verify, "--gpsdo-ppm", "0").stdout)
    assert result["result"] == "pass" and result["measurements"][0]["mnc"] == 5
    assert "recording" not in result
    unknown = _sdrdsp(*verify, check=False)
    assert unknown.returncode == 1 and json.loads(unknown.stdout)["result"] == "inconclusive"
    assert json.loads(_sdrdsp("tetra", "demo").stdout)["ok"]
    assert json.loads(_sdrdsp("tetra", "bands").stdout)["bands"][1]["band"] == "410-430 MHz"
    bad = _sdrdsp("tetra", "scan", meta, "--max", "0", check=False)
    assert bad.returncode == 2 and "error" in json.loads(bad.stdout)


def test_a_full_slice_can_go_to_another_box():
    """Sixteen cells of one network, the most that are read, each with seven neighbours."""
    from sdrdsp.inventions import tetra_monitor

    net = {"mcc": 901, "mnc": 9999, "country": "international / test", "colour_code": 12}
    channel = lambda k: 390_012_500 + 25_000 * k  # noqa: E731
    carriers = [
        {
            "frequency_hz": channel(6 * i) + 0.4, "level_db": 23.4, "tetra": True, "network": net,
            "cell": {
                "location_area": 1000 + i, "is_main_carrier": True, "air_encryption": True,
                "main_carrier_hz": channel(6 * i), "security": {"text": "class 3, " * 5},
            },
            "neighbours": [
                {"cell_id": k, "main_carrier_hz": channel(k), "location_area": 1000 + k,
                 "network": "901-9999", "load": "unknown"} for k in range(7)
            ],
            "granted": [{"carrier_hz": channel(100 + k), "times": 12} for k in range(6)],
            "encryption": "encrypted", "traffic_share": 0.333, "radio_error_ppm": -0.12,
        }
        for i in range(scan.MAX_CARRIERS)
    ]  # fmt: skip
    found = {**net, "carriers": carriers, "location_areas": [*range(1000, 1016)], "security": []}
    line = tetra_monitor._compact(
        {"radio_error_ppm": -0.1, "carriers": carriers, "networks": [found], "tetra_carriers": 16,
         "candidates": 40, "capped": True}
    )  # fmt: skip
    assert len(json.dumps(line)) < 24_000  # with what a watch adds under store.MAX_FOLLOWED_DATA


def test_invention_run_and_demo(tmp_path):
    from sdrdsp.inventions import tetra_monitor

    assert tetra_monitor.demo()["ok"]
    x = synth.iq(synth.slot_bits(_cell(), 2.0), 250e3, 0, 25)
    meta = str(sigmf_io.write_samples(tmp_path / "r", x, 250e3, 420.1125e6))
    res = tetra_monitor.run(meta, {})
    assert res["tetra_carriers"] == 1 and res["networks"][0]["network"] == "228-12"
    demo = tetra_monitor.demo()
    row = next(c for c in demo["carriers"] if c["neighbours"])
    assert len(row["neighbours"]) == 2 and row["security"] is None
    assert [c["security"][:7] for c in demo["carriers"] if c["security"]] == ["class 3"]
    # A neighbour of the same network does not name it once more.
    assert set(row["neighbours"][0]) == {"main_carrier_hz", "location_area", "load"}
    with pytest.raises(ValueError, match=r"1\.1 s"):
        tetra_monitor.run(str(sigmf_io.write_samples(tmp_path / "s", x[:100_000], 250e3, 0)), {})
    with pytest.raises(ValueError, match="max"):
        tetra_monitor.run(meta, {"max": "lots"})


def test_no_decryption_or_voice_code_in_the_package():
    src = "\n".join(p.read_text() for p in (ROOT / "sdrdsp" / "tetra").glob("*.py"))
    assert not re.search(r"def\s+\w*(decrypt|tea[1-4]|keystream|speech|acelp)", src, re.I)


# --- osmo-tetra agreement (CI builds tetra-rx; skipped where it is missing) ----


def _tetra_rx() -> str | None:
    return os.environ.get("TETRA_RX") or shutil.which("tetra-rx")


@pytest.mark.skipif(_tetra_rx() is None, reason="osmo-tetra tetra-rx not installed")
def test_osmo_tetra_reads_our_signal(tmp_path):
    cell = synth.Cell(mcc=228, mnc=12, colour=7, dl_hz=420.1125e6, encrypted_share=0.4)
    bits = synth.slot_bits(cell, 3.0, seed=9)
    path = tmp_path / "t.bits"
    bits.tofile(path)
    out = subprocess.run(
        [_tetra_rx(), str(path)], capture_output=True, text=True, timeout=120
    ).stdout
    syncs = re.findall(r"TMB-SAP SYNC CC \S+\(0x(\w+)\).*MCC \S+\((\d+)\) MNC \S+\((\d+)\)", out)
    assert syncs and all((int(c, 16), int(m), int(n)) == (7, 228, 12) for c, m, n in syncs)
    si = re.findall(r"BNCH SYSINFO \(DL (\d+) Hz, UL (\d+) Hz\), service_details 0x(\w+)", out)
    assert si and si[0][:2] == ("420112500", "410112500")
    assert int(si[0][2], 16) == cell.sysinfo().services
    encr = {int(e) for e in re.findall(r"RESOURCE Encr=(\d)", out)}
    assert 0 in encr and encr & {1, 2, 3}
    # And our own receiver reads the same bits after modulation.
    res = receiver.decode_iq(synth.iq(bits, 144e3, 0, 30), 144e3)
    assert res["network"]["mnc"] == 12
    # The neighbour cells: whole in one slot, and in fragments over several frames.
    for count in (1, 7):
        near = [mle.Neighbour(i, 700 + i, la=i, mcc=208, mnc=2) for i in range(count)]
        told = synth.Cell(dl_hz=420.1125e6, neighbours=near)
        synth.slot_bits(told, 2.2, seed=9).tofile(path)
        out = subprocess.run(
            [_tetra_rx(), str(path)], capture_output=True, text=True, timeout=120
        ).stdout
        seen = set(re.findall(r"TL-SDU\(MLE\): ([01]+) D-NWRK BROADCAST", out))
        want = [*mac.put(5, 3), *mle.Broadcast(neighbours=near).bits()]
        assert seen == {"".join(str(int(bit)) for bit in want)}
    # The carriers a control channel hands out, and how often. The bits start with the
    # synchronisation bursts of frame 18, because tetra-rx reads nothing before one.
    handing = synth.Cell(dl_hz=420.1125e6, encrypted_share=0.3, assigns=(424.0125e6, 429.98125e6))
    bits = synth.slot_bits(handing, 4.0, seed=9)[17 * 4 * phy.SLOT_BITS :]
    bits.tofile(path)
    out = subprocess.run(
        [_tetra_rx(), str(path)], capture_output=True, text=True, timeout=120
    ).stdout
    theirs = Counter(int(hz) for hz in re.findall(r"ChanAlloc=Replace \(TN15/[^)]*/(\d+)Hz\)", out))
    ours = receiver.decode_iq(synth.iq(bits, 144e3, 0, 30), 144e3)["granted"]
    assert set(theirs) == {424_012_500, 429_981_250}
    assert {g["carrier_hz"]: g["times"] for g in ours} == theirs

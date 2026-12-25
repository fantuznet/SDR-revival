"""The network watch from end to end: sdrbox plans, sdrdsp decodes made-up radio signals,
and the plan grows with what the control channels say. No radio, no transmission."""

import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "sdrbox" / "src"))
pytest.importorskip("yaml")

from sdrbox.store import Store

from sdrbox import dmr_heard, netdemo, netplan, networks, tetra
from sdrdsp import netwatch, netwatch_sim
from sdrdsp.inventions.live import pick_rate

MAIN, TRAFFIC, FAR, NEXT = (int(hz) for hz in (
    netwatch_sim.MAIN, netwatch_sim.TRAFFIC, netwatch_sim.FAR, netwatch_sim.NEXT))  # fmt: skip


def test_both_sides_write_slices_the_same_way():
    for text in ("tetra:420M", "dmr:438.8M", "tetra+dmr:460.0125M"):
        assert str(netplan.parse_slice(text)) == str(netwatch.Slice.parse(text)) == text
    assert netplan.MAX_SLICES == netwatch.MAX_SLICES and netplan.DWELL_S == netwatch.DWELL_S
    assert netplan.SYSTEMS == netwatch.SYSTEMS


def test_the_planner_knows_the_rate_every_radio_gets():
    rates = {kind: pick_rate(kind, netwatch.WANTED_RATE) for kind in netplan.RATES}
    assert rates == netplan.RATES


def _listen(store, plan, radios, blocks=1):
    """Every radio works through its slices once, with the real decoders."""
    for name, looks in plan.looks.items():
        radio = radios[name]

        def captures(radio=radio, looks=looks):
            for x in looks:
                s = netwatch.Slice.parse(x.text())
                radio.tune(s.hz)
                for _ in range(blocks):
                    n = int(netwatch.BLOCK_S * radio.rate)
                    yield s, x.role == "search", radio.read(n), time.time()

        netwatch.watch(
            captures(), radio.rate, emit=lambda line, name=name: store.add(f"netwatch@{name}", line)
        )


def _view(store):
    readers = {"tetra": tetra.new_reader(), "dmr": dmr_heard.Heard()}
    raw = {name: r.raw(store, 1, time.time() + 1) for name, r in readers.items()}
    return networks.build(raw["tetra"], raw["dmr"], lambda st: st.rpartition("@")[2])


def test_radios_find_a_network_from_its_control_channel(tmp_path):
    """The bands hold the control channels only. Everything else is learned from them."""
    store = Store(tmp_path / "messages.db")
    everywhere = ((24e6, 1.7e9),)
    planned = [netplan.Radio(n, everywhere, 2.4e6) for n in ("one", "two", "three")]
    radios = {
        "one": netwatch_sim.Radio(ppm=1.5),
        "two": netwatch_sim.Radio(ppm=-0.8),
        "three": netwatch_sim.Radio(),
    }
    bands = netplan.parse_bands(["tetra:419.9M-420.9M", "dmr:455.8M-456.8M"])
    plan, rounds = netplan.plan(planned, [], bands), 0
    while rounds < 4:
        _listen(store, plan, radios)
        rounds += 1
        view, looks = _view(store)
        targets = networks.targets(view, looks)
        new = netplan.plan(planned, targets, bands, looks.last())
        if not netplan.better(plan, new, targets):
            break
        plan = new
    assert rounds < 4  # it settles
    nets = {n["id"]: n for n in view["networks"]}
    assert set(nets) == {"901-9999", "31 (small)"}
    ch = {c["frequency_hz"]: c for c in nets["901-9999"]["channels"]}
    assert set(ch) == {MAIN, TRAFFIC, FAR, NEXT}
    assert all(c["state"] == "heard" for c in ch.values())
    assert ch[FAR]["site"] == MAIN and ch[FAR]["handed_out"] > 0
    assert [s["id"] for s in nets["901-9999"]["sites"]] == [MAIN, NEXT]
    dmr = nets["31 (small)"]
    assert [s["id"] for s in dmr["sites"]] == [5, 6] and all(s["heard"] for s in dmr["sites"])
    (granted,) = [c for c in dmr["channels"] if c.get("number") == 206]
    assert granted["state"] == "heard" and granted["encryption"] == "encrypted"
    assert abs(granted["frequency_hz"] - netwatch_sim.GRANTED) < 1500
    stays = [x for looks in plan.looks.values() for x in looks if x.role == "stay"]
    assert len(stays) == 2 and {x.systems for x in stays} == {("tetra",), ("dmr",)}
    store.close()


def test_the_demo_job_speaks_like_the_real_one():
    """The dashboard's demo must not show fields that a radio never sends."""
    lines = []
    for hz, system in ((420.4e6, "tetra"), (456.2e6, "dmr")):
        radio = netwatch_sim.Radio()
        radio.tune(hz)
        x = radio.read(int(netwatch.BLOCK_S * radio.rate))
        s = netwatch.Slice((system,), hz)
        netwatch.watch([(s, False, x, 1.0)], radio.rate, emit=lines.append)
    given = {"slices": ["tetra:420.4M", "dmr:438.8M"], "dwell": 2.5}
    made = [line for line, _ in zip(netdemo.lines("a", given), range(4), strict=False) if line]
    for real, demo, rows in zip(lines, made, ("carriers", "channels"), strict=True):
        assert real.keys() == demo.keys() and real["watch"].keys() == demo["watch"].keys()
        fields = set().union(*(r.keys() for r in real["result"][rows]))
        assert set().union(*(r.keys() for r in demo["result"][rows])) == fields
        near = [r["neighbours"][0] for r in real["result"][rows] if r.get("neighbours")]
        ours = [r["neighbours"][0] for r in demo["result"][rows] if r.get("neighbours")]
        assert near[0].keys() == ours[0].keys()
        assert real["result"].keys() >= {k for k in demo["result"] if k != "candidates"}

"""Transmit timing without a radio (sdrdsp.txtiming): absolute limits that
hold whatever the baseline says, so a change that breaks on-air timing
fails here before any benchmark runs."""

import numpy as np
import pytest

from sdrdsp import morse, txtiming


def test_edges_find_crossings_with_direction():
    env = np.r_[np.zeros(10), np.ones(10), np.zeros(10)]
    got = txtiming.edges(env, 10.0)
    assert got.tolist() == pytest.approx([0.95, -1.95])


def test_edges_ignore_ripple_on_a_slow_edge():
    env = np.r_[np.zeros(50), 0.49, 0.51, 0.499, 0.52, np.ones(50), np.zeros(5)]
    assert np.sign(txtiming.edges(env, 1e6)).tolist() == [1, -1]


@pytest.mark.parametrize("wpm", [13, 18, 25, 30])
def test_morse_keying_follows_paris_timing(wpm):
    # Every element ends where the running total of dot units puts it: within
    # half a sample (10.4 us at 48 kS/s), never drifting over the message.
    pad = np.zeros(4800)
    env = np.r_[pad, morse.envelope(txtiming.KEYING_TEXT, wpm, 48000), pad]
    err = txtiming.edge_errors(
        txtiming.edges(env, 48000), txtiming.ideal_edges(txtiming.KEYING_TEXT, wpm, 0.1)
    )
    assert np.abs(err).max() < 11e-6


def test_morse_length_matches_paris_duration():
    for wpm in (13, 20, 27):
        env = morse.envelope("CQ DE HB9GUS", wpm, 48000)
        assert env.size == round(morse.duration("CQ DE HB9GUS", wpm) * 48000)


def test_key_edges_are_soft():
    rise = txtiming.bench_keying(1.0)[1]
    assert 2.0 < rise["value"] < 4.0  # ms: no key clicks, no mushy keying


def test_afsk_timing():
    for rate in (48000, 22050):
        m = txtiming.afsk_timing(rate)
        assert m["edge_error"] < 1.5 / rate  # tone switches on the bit clock
        assert abs(m["baud_ppm"]) < 50
        assert m["tone_hz"] < 3


@pytest.mark.parametrize(("kind", "rate"), [("cw", 2e6), ("nbfm", 2e6), ("gadget", 2e6)])
def test_transmit_chains(kind, rate):
    pytest.importorskip("gnuradio")
    m = txtiming.run_chain(kind, rate)
    assert m["peak_dbfs"] < -1.0  # headroom: the DAC never clips
    assert abs(m["carrier_error_hz"]) < 0.5  # the LO offset lands where planned
    # Only the resamplers' last partial block goes missing (silence anyway).
    assert -0.002 * rate < m["samples_error"] <= 0
    # One pause of a shared CI machine is not slow code: that shows every time.
    for _ in range(2):
        if m["underruns"] == 0 and m["realtime_x"] > 1:
            break
        m = txtiming.run_chain(kind, rate)
    assert m["underruns"] == 0 and m["realtime_x"] > 1
    if kind != "nbfm":
        assert m["edge_error_us"] < 100  # key edges survive resampling
        assert abs(m["latency_us"]) < 2000


def test_probe_counts_underruns():
    pytest.importorskip("gnuradio")
    p = txtiming._Probe(1000.0, 10, 0.0, 0.5)
    # 50 ms buffer filled at t=0.05; a radio draining 1000 S/s then needs 50
    # samples by t=0.10 and 100 by 0.15: the gap after 0.10 is one underrun.
    p.calls = [(0.05, 50), (0.10, 60), (0.15, 70), (0.30, 300)]
    p.count = 300
    assert p.underruns(0.0, 0.05) == 1
    p.calls = [(0.05, 50), (0.06, 300)]
    assert p.underruns(0.0, 0.05) == 0

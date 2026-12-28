"""sync-id: name a digital-voice mode from its frame sync pattern, with none confused."""

from __future__ import annotations

import numpy as np
import pytest

from sdrdsp.inventions import sync_words as sw
from sdrdsp.inventions import trunk_id

MODES = list(sw.MODES)


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_each_mode_is_named_from_its_sync(mode, seed):
    iq, rate = sw.simulate(mode, seed=seed, snr_db=16.0)
    got = sw.classify(iq, rate)
    assert got["system"] == mode, got["scores"]
    assert got["confidence"] in ("medium", "high")


def test_the_right_sync_word_wins_by_a_clear_margin():
    iq, rate = sw.simulate("P25 Phase 1", seed=4)
    ranks = {m: s["rank"] for m, s in sw.classify(iq, rate)["scores"].items()}
    best = max(ranks, key=ranks.get)
    assert best == "P25 Phase 1"
    runner_up = sorted(ranks.values())[-2]
    assert ranks[best] >= sw.MARGIN * runner_up


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("cut", [137, 601, 1511])
def test_named_even_when_the_recording_starts_off_sync(mode, cut):
    # A real recording never begins exactly on a frame sync. Dropping the first
    # samples shifts the sync off the sample-0 grid; the labeller must still find it.
    iq, rate = sw.simulate(mode, seed=2, snr_db=18.0)
    got = sw.classify(iq[cut:], rate)
    assert got["system"] == mode, (cut, got["scores"])


@pytest.mark.parametrize("mode", ["P25 Phase 1", "DMR", "YSF", "M17"])
def test_a_slow_clock_error_still_names_the_mode(mode):
    # 25 ppm between the sender's and the receiver's clocks: the frame period drifts
    # by a fraction of a symbol over the recording, which the windowed comb tolerates.
    iq, rate = sw.simulate(mode, seed=3, snr_db=18.0)
    idx = np.round(np.arange(0, len(iq), 1 + 25e-6)).astype(int)
    idx = idx[idx < len(iq)]
    assert sw.classify(iq[idx], rate)["system"] == mode


def test_no_false_positive_on_noise_or_other_signals():
    r = np.random.default_rng(7)
    noise = (r.normal(size=96000) + 1j * r.normal(size=96000)) / np.sqrt(2)
    assert sw.classify(noise, 96000.0)["system"] is None
    # Analogue FM voice and TETRAPOL (GMSK, not one of the voice modes) must not match.
    for kind in ("analog", "tetrapol"):
        x, rate = trunk_id.simulate(kind, seed=2, seconds=0.4)
        assert sw.classify(x, rate)["system"] is None, kind


@pytest.mark.parametrize("seed", [1, 2, 3, 4, 5])
def test_a_foreign_frame_length_is_not_called_m17(seed):
    # M17's sync is only eight symbols, so it can line up with another signal by
    # chance. A TETRA time slot (14 ms = 68 symbols at 4800 baud) is where it was
    # seen to: its eight symbols recur at 68, not at M17's 192-symbol frame. Such a
    # signal must be left unnamed, not called M17. Here M17's own sync is made to
    # recur at 68 symbols, the TETRA slot, which is exactly that trap.
    iq, rate = sw.simulate("M17", seed=seed, seconds=0.6, snr_db=18.0, period=68)
    assert sw.classify(iq, rate)["system"] != "M17"


@pytest.mark.parametrize("seed", [2, 4, 34])
def test_m17_is_still_named_when_it_recurs_at_its_own_frame(seed):
    # The guard must not refuse a real M17: its sync at the true 192-symbol frame. Nine such
    # frames are as long as DMR's 1728 symbols, so with seeds 4 and 34 parts of the signal
    # resemble a DMR sync at that distance.
    iq, rate = sw.simulate("M17", seed=seed, seconds=4.0 if seed == 4 else 2.0, snr_db=18.0)
    assert sw.classify(iq, rate)["system"] == "M17"


def test_the_frames_are_as_long_as_the_specifications_say():
    # Made-up signals once had a sync every 130 symbols or so, and the search ended at 400:
    # P25, YSF, D-STAR and DMR voice were named in the tests and never on the air.
    ms = {m: 1000 * f[0] / sw.MODES[m]["rates"][0] for m, f in sw.FRAMES.items()}
    assert ms == {
        "P25 Phase 1": 180, "DMR": 360, "NXDN": 40, "dPMR": 160, "YSF": 100, "M17": 40,
        "D-STAR": 420,
    }  # fmt: skip


@pytest.mark.parametrize("period", [360, 700])
def test_a_long_sync_counts_at_a_control_channels_distance_too(period):
    iq, rate = sw.simulate("P25 Phase 1", seed=5, period=period)
    assert (sw.classify(iq, rate)["system"] == "P25 Phase 1") is (period == 360)


@pytest.mark.parametrize("rate", [48e3, 72e3, 250e3])
@pytest.mark.parametrize("use", ["call", "short calls", "idle"])
def test_dmr_as_its_own_decoder_knows_it(use, rate):
    """Calls with header and end between the voice syncs, 15 dB over the noise in 12.5 kHz.
    At 72 kS/s a symbol has 7.5 samples."""
    from sdrdsp.dmr import synth

    ch = synth.Channel(slots=("voice", "voice") if use == "short calls" else ("idle", "idle"))
    if use == "call":
        ch.calls_at = ((1, 0.0, 2.0), (2, 0.0, 2.0))
    iq = synth.scene([ch], ch.freq_hz + 1500, rate, 2.0, snr_db=15.0, seed=3)
    assert sw.classify(iq, rate)["system"] == "DMR"


@pytest.mark.parametrize("traffic", [0.0, 0.9])
def test_a_tetra_channel_has_no_name_here(traffic):
    from sdrdsp.tetra import synth

    iq = synth.iq(synth.slot_bits(synth.Cell(traffic_share=traffic), 2.0, seed=4), 72e3)
    assert sw.classify(iq, 72e3)["system"] is None


def test_sync_templates_match_the_published_values():
    # The C4FM dibit mapping 01->+3, 00->+1, 10->-1, 11->-3, confirmed against the
    # P25 and M17 specs. Guard a couple of derived templates against silent drift.
    p25 = sw._c4fm("5575F5FF77FF", 48)
    assert len(p25) == 24
    assert list(p25[:6]) == [3, 3, 3, 3, 3, -3]  # matches the published P25 frame sync
    assert len(sw._c4fm("55F7", 16)) == 8  # M17 link-setup sync is 8 symbols
    assert set(np.unique(sw.MODES["D-STAR"]["syncs"][0])) == {-1.0, 1.0}  # GMSK, two levels


def test_demo_names_every_mode():
    out = sw.demo(seed=1)
    assert out["ok"] is True
    assert set(out["signals"]) == set(MODES)


def test_run_reads_a_recording(tmp_path):
    from sdrdsp import sigmf_io

    iq, rate = sw.simulate("YSF", seed=1, seconds=0.5)
    sigmf_io.write_samples(tmp_path / "ysf", iq, rate, 433.0e6, "ci16_le")
    got = sw.run(str(tmp_path / "ysf.sigmf-meta"), {})
    assert got["system"] == "YSF"
    assert got["frequency_hz"] == pytest.approx(433.0e6, rel=1e-6)


def _intermittent(*signals, rate=48000):
    """Unrelated start times and noise during each quiet gap."""
    gap = rate * 2 + 319
    size = sum(map(len, signals)) + gap * (len(signals) + 1)
    iq = sw.cnoise(np.random.default_rng(42), size, 0.01)
    at = gap
    for signal in signals:
        iq[at : at + len(signal)] += signal
        at += gap + len(signal)
    return iq


@pytest.mark.parametrize(
    "mode,period",
    [
        ("DMR", 1728),
        ("DMR", 288),
        ("DMR", 144),
        ("P25 Phase 1", 864),
        ("YSF", 480),
        ("D-STAR", 2016),
    ],
)
def test_pauses_longer_than_the_transmission(mode, period):
    burst, rate = sw.simulate(mode, rate=48000, period=period, seconds=1.8)
    result = sw.classify(_intermittent(burst), rate)
    assert result["system"] == mode
    assert result["matching_windows"] == result["active_windows"] == 1


def test_independent_call_starts_are_not_joined_across_a_pause():
    from sdrdsp.dmr import synth

    ch = synth.Channel(slots=("idle", "idle"))
    ch.calls_at = ((1, 0.0, 2.0), (2, 0.0, 2.0))
    call = synth.scene([ch], ch.freq_hz + 1500, 72000, 2.0, snr_db=15.0, seed=3)
    result = sw.classify(_intermittent(call, call, rate=72000), 72000)
    assert result["system"] == "DMR"
    assert result["matching_windows"] == result["active_windows"] == 2


def test_different_modes_in_separate_windows_are_left_unnamed():
    first, rate = sw.simulate("DMR", rate=48000)
    second, _ = sw.simulate("YSF", rate=48000)
    result = sw.classify(_intermittent(first, second), rate)
    assert result["active_windows"] == 2
    assert result["system"] is None and result["confidence"] == "none"
    assert result["reason"] == "conflicting modes"


def test_paused_noise_and_unrelated_frames_stay_unnamed():
    from sdrdsp.tetra import synth

    cell = synth.iq(synth.slot_bits(synth.Cell(traffic_share=0.9), 2, seed=4), 72000)
    noise = sw.cnoise(np.random.default_rng(13), 2 * 72000)
    result = sw.classify(_intermittent(noise, cell, rate=72000), 72000)
    assert result["active_windows"] == 2
    assert result["system"] is None


def test_activity_windows_bound_work_bridge_slots_and_ignore_clicks():
    # 20 ms blocks at 1 kHz. Tiny spikes cannot create a sync grid.
    block = np.zeros(6000)
    block[1100:1140] = 1
    block[1400:5600] = 1
    block[1880:1960] = 0
    assert sw._active_windows(block, 1000) == [(1400, 4400)]
    assert len(sw._active_windows(np.tile(block, 10), 1000)) == sw.MAX_WINDOWS
    assert sw._active_windows(np.ones(6000), 1000) == []


@pytest.mark.parametrize("count", [-1, "nan", "inf", sw.MAX_SAMPLES + 1])
def test_input_limit_before_any_recording_is_opened(count):
    with pytest.raises(ValueError, match="samples"):
        sw.run("missing.sigmf-meta", {"samples": count})

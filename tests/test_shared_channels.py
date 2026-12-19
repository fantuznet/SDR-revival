"""Bounded event decoding and the JSON handoff from one controller station."""

import json

import numpy as np
import pytest

from sdrdsp import __main__ as cli
from sdrdsp import afsk_rx, events, multi, sigmf_io, testsignal


def plan():
    return dict(
        device="airspy:serial=00f1",
        center=145000000,
        rate=2500000,
        gain=None,
        settings={},
        upconverter=0,
        ppm=0.2,
        channel=[
            dict(name="local", freq=144800000, mode="nbfm", events="aprs", threshold=-40),
            dict(name="beacon", freq=144410000, mode="am", events="morse", threshold=-40),
        ],
    )


def test_shared_selector_and_power_checked_before_source(monkeypatch):
    seen = []

    def build(cfg, **kwargs):
        seen.append(cfg["receiver"])
        assert kwargs["managed"]
        raise StopIteration

    monkeypatch.setattr(multi, "build", build)
    argv = ["multi", "--shared", json.dumps(plan()), "--receiver-bias", "airspy:serial=00F1", "off"]
    with pytest.raises(StopIteration):
        cli.cmd_multi(cli.build_parser().parse_args(argv))
    assert seen == [[dict(plan(), settings={"biastee": "false"})]]
    argv[2] = json.dumps(dict(plan(), settings={"biastee": "true"}))
    with pytest.raises(ValueError, match="conflicting"):
        cli.cmd_multi(cli.build_parser().parse_args(argv))
    assert len(seen) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"receiver": []},
        {"device": "airspy"},
        {"device": "hackrf:serial=a,driver=airspy"},
        {"channel": []},
        {"channel": [dict(ch, out="audio") for ch in plan()["channel"]]},
        {"channel": [dict(ch, freq=146250000) for ch in plan()["channel"]]},
        {"channel": [dict(ch, name="same") for ch in plan()["channel"]]},
        {"channel": [dict(plan()["channel"][0], name=str(i)) for i in range(3)]},
        {"channel": [dict(ch, events="aprs") for ch in plan()["channel"]]},
        {"gain": float("inf")},
        {"rate": 10000001},
        {"settings": 12},
        {"settings": {"test": "a" * 8192}},
    ],
)
def test_invalid_shared_inputs(change):
    with pytest.raises(ValueError):
        multi.load_shared(json.dumps(dict(plan(), **change)))


def test_recording_metadata_budget(tmp_path):
    p = sigmf_io.write_meta(tmp_path / "band", "cf32_le", 240000, 145000000)
    n = p.stat().st_size
    assert sigmf_io.read_meta(p, max_bytes=n)["sample_rate"] == 240000
    with pytest.raises(ValueError, match="exceeds"):
        sigmf_io.read_meta(p, max_bytes=n - 1)


def test_aprs_stream_blocks_split_and_deduplicate_packets():
    samples = testsignal.make_iq("nbfm", 10, 48000, 0, aprs=19)
    dec = afsk_rx.PacketEvents(48000, 144800000, "local")
    rows = []
    for i in range(0, len(samples), 8191):
        rows.extend(dec.feed(samples[i : i + 8191]))
        assert dec.used < 7 * 48000
    rows.extend(dec.finish())
    assert len(dec.seen) == dec.used == 0
    assert [r["info"] for r in rows] == [f">sdrbox perf test packet {i:04d}" for i in range(19)]
    assert all(
        r["channel"] == "local" and r["event"] == "aprs" and r["freq"] == 144800000 for r in rows
    )
    assert dec.finish() == []
    with pytest.raises(ValueError, match="48 kS"):
        afsk_rx.PacketEvents(240000, 144800000, "local")


def test_uninterrupted_morse_is_bounded():
    decoder = events.EventDecoder("morse", 48000, freq=144410000, name="beacon")
    # One mark and one gap per cycle, never a long silence.
    cycle = np.repeat(np.array([1, 0], np.complex64), 480)
    rows = decoder.feed(np.tile(cycle, events.MAX_MORSE_MARKS + 1))
    assert len(rows) == 1 and rows[0]["channel"] == "beacon"
    assert len(decoder.finish()) == 1


def test_inline_group_near_nyquist_uses_ordinary_filters(capsys):
    from sdrdsp.accel import ChannelSpec

    # At 240 kS/s a 105 kHz offset leaves room for the 6.5 kHz cutoff
    # but the FFT slice needs 30 kHz either side. TOML jobs still report it.
    edge = ChannelSpec(105000, 48000, 10400)
    middle = ChannelSpec(50000, 48000, 10400)
    assert multi._fft_plan(240000, [middle, edge], managed=True) is None
    assert "per-channel filters" in capsys.readouterr().err
    with pytest.raises(ValueError, match="outside"):
        multi._fft_plan(240000, [middle, edge], managed=False)
    assert multi._fft_plan(240000, [middle], managed=True) is not None

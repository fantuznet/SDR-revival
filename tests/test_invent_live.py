"""`sdrdsp invent live`: experiments on a live stream (radio, decoder pipe, sdrbox feed)."""

import io
import json
import os
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import sigmf_io
from sdrdsp.inventions import ism_census, live, meteors, registry
from sdrdsp.inventions.cli import cmd_invent

REG = registry()


def test_every_invention_has_a_live_plan():
    assert set(live.LIVE) == set(REG)
    for name, lv in live.LIVE.items():
        assert lv.kind in ("iq", "lines", None), name
        assert lv.kind or lv.why, f"{name}: say why it cannot run live"
        if lv.kind == "iq":
            assert lv.rate and lv.seconds > 0, name


def test_file_blocks_cut_a_recording_like_a_live_stream(tmp_path):
    x = (np.arange(10_000) % 7).astype(np.complex64)
    meta = sigmf_io.write_samples(tmp_path / "r", x, 1000.0, 143.049e6)
    blocks = list(live.file_blocks(str(meta), 3.0))
    assert [len(b[0]) for b in blocks] == [3000, 3000, 3000, 1000]
    assert np.array_equal(np.concatenate([b[0] for b in blocks]), x)
    assert blocks[0][1:] == (1000.0, 143.049e6)


def test_meteors_live_from_a_replayed_stream(tmp_path):
    x, truth = meteors.simulate(3)
    meta = sigmf_io.write_samples(tmp_path / "graves", x, 8000.0, 143.049e6)
    out = []
    n = live.run_iq("meteors", meteors, live.file_blocks(str(meta), 40.0), {}, emit=out.append)
    assert n == 3 == len(out)
    found = sum(o["result"]["count"] for o in out)
    # a ping cut by a block edge may count twice or vanish; most are found
    assert abs(found - len(truth)) <= 2
    assert all(o["event"] == "invent" and o["seconds"] == 40.0 for o in out)


def test_iq_blocks_are_skipped_while_the_tx_guard_is_active(tmp_path):
    x = np.zeros(8000, np.complex64)
    meta = sigmf_io.write_samples(tmp_path / "q", x, 8000.0, 145.5e6)
    out = []
    n = live.run_iq(
        "meteors",
        meteors,
        live.file_blocks(str(meta), 0.5),
        {},
        tx_check=lambda f: "TX near",
        emit=out.append,
    )
    assert n == 0 and [o["state"] for o in out] == ["paused", "paused"]


def test_tx_blocks_reads_the_sdrbox_guard():
    tx = {"active": {"freq": 145_500_000, "device": "hackrf"}, "guard": {"guard": 20_000_000}}
    assert "transmitting" in live.tx_blocks(tx, "hackrf", 433.92e6)
    assert "near" in live.tx_blocks(tx, "airspy", 144.8e6)
    assert live.tx_blocks(tx, "airspy", 433.92e6) is None
    assert live.tx_blocks({"active": None}, "airspy", 144.8e6) is None
    assert live.tx_blocks(None, "airspy", 144.8e6) is None


STATUS = {
    "devices": [
        {"name": "airspy", "key": "airspy:a74068c8", "active": "hf"},
        {"name": "rtl-1", "key": "rtlsdr:00000001", "active": None},
        {"name": "rtl-2", "key": "rtlsdr:00000002", "active": "ism"},
    ]
}


def test_a_radio_held_by_a_station_is_refused():
    with pytest.raises(live.Busy, match="'hf'"):
        live.check_lease("airspy", "", STATUS)
    live.check_lease("rtlsdr", "serial=00000001", STATUS)  # free stick: fine
    with pytest.raises(live.Busy, match="'ism'"):
        live.check_lease("rtlsdr", "serial=00000002", STATUS)
    with pytest.raises(live.Busy, match="by serial"):
        live.check_lease("rtlsdr", "", STATUS)  # which stick? the busy one might be first
    live.check_lease("hackrf", "", STATUS)
    live.check_lease("airspy", "", None)  # no sdrbox running: nothing to respect


def test_ism_census_live_from_a_decoder_pipe():
    recs, _, _ = ism_census.simulate(2)
    text = "\n".join(json.dumps(r) for r in recs) + "\n"
    out = []
    ticks = iter(range(10**6))
    n = live.run_lines(
        "ism-census",
        ism_census,
        live.stdin_lines(io.StringIO(text)),
        {},
        every=len(recs) // 2,
        live=live.LIVE["ism-census"],
        emit=out.append,
        clock=lambda: next(ticks),
    )
    assert n >= 2
    assert out[-1]["lines"] == len(recs)
    assert (
        out[-1]["result"]["cars_estimate"]
        == ism_census.census(recs, None, "sdrbox")["cars_estimate"]
    )


def test_station_feed_becomes_json_lines():
    feed = [
        {"station": "ism", "received": 2.0, "data": {"model": "B", "id": 2}},
        {"station": "ism", "received": 1.0, "data": {"model": "A", "id": 1}},
    ]

    class Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    calls = []

    def opener(req, timeout):
        calls.append(req.full_url)
        return Resp(json.dumps(feed).encode())

    gen = live.station_lines("http://box:8080", "ism", poll=0, opener=opener)
    got = [next(gen), next(gen), next(gen)]
    assert [json.loads(g)["model"] for g in got[:2]] == ["A", "B"] and got[2] is None
    assert next(gen) is None  # nothing new on the next poll
    assert calls[0] == "http://box:8080/api/feed?station=ism&limit=1000"


def _args(**kw):
    base = dict(
        action="live",
        name="meteors",
        input=None,
        set=None,
        seed=1,
        freq=None,
        rate=None,
        seconds=None,
        blocks=0,
        every=30.0,
        updates=0,
        gain=None,
        setting=None,
        upconverter=None,
        ppm=0.0,
        realtime=False,
        sdrbox=None,
        leased=False,
    )
    return SimpleNamespace(**{**base, **kw})


def test_cli_live_replays_a_recording(tmp_path, capsys):
    x, _ = meteors.simulate(1, seconds=60)
    meta = sigmf_io.write_samples(tmp_path / "m", x, 8000.0, 143.049e6)
    rc = cmd_invent(_args(input=f"file:{meta}", seconds=30.0))
    lines = [json.loads(ln) for ln in capsys.readouterr().out.splitlines()]
    assert rc == 0 and [ln["block"] for ln in lines] == [0, 1]


@pytest.mark.skipif(sys.platform == "win32", reason="Windows stops a job with Ctrl-Break")
def test_a_stopped_experiment_leaves_no_samples_behind(tmp_path):
    x, _ = meteors.simulate(1, seconds=60)
    meta = sigmf_io.write_samples(tmp_path / "m", x, 8000.0, 143.049e6)
    cmd = [sys.executable, "-m", "sdrdsp", "invent", "live", "meteors", f"file:{meta}"]
    cmd += ["--seconds", "2", "--realtime"]
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    with subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as job:
        assert b"invent" in job.stdout.readline()
        assert list(tmp_path.glob("invent-live-*/block*"))
        job.terminate()
        assert job.wait(20) == 143
        assert b"Traceback" not in job.stderr.read()
    assert not list(tmp_path.glob("invent-live-*"))


def test_cli_live_says_why_an_experiment_cannot_run_live(capsys):
    assert cmd_invent(_args(name="passive-radar", input="airspy")) == 2
    assert "two coherent channels" in capsys.readouterr().err
    assert cmd_invent(_args(name="sid", input="airspy", leased=True)) == 2
    err = capsys.readouterr().err
    assert "outside the Airspy R2's range" in err and "SpyVerter" in err
    assert cmd_invent(_args(name="spectrum-watch", input="airspy", leased=True)) == 2
    assert "2400 MHz-2500 MHz is outside" in capsys.readouterr().err
    assert cmd_invent(_args(name="all")) == 2


def test_cli_live_list(capsys):
    assert cmd_invent(_args(action="live-list")) == 0
    out = capsys.readouterr().out
    assert "meteors" in out and "143.049 MHz" in out and "not live" in out


def test_sdrbox_knows_the_same_live_experiments():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdrbox" / "src"))
    from sdrbox.sdrdsp_jobs import INVENT_FEED, INVENT_LIVE

    iq = {n: (lv.freq, lv.rate, lv.seconds) for n, lv in live.LIVE.items() if lv.kind == "iq"}
    assert iq == INVENT_LIVE
    feed = {
        n: (lv.span[0], lv.span[1]) if lv.span else (lv.freq, lv.freq)
        for n, lv in live.LIVE.items()
        if lv.kind == "lines" and lv.feed
    }
    assert {n: v[:2] for n, v in INVENT_FEED.items()} == feed


def test_self_test_tunes_beside_the_reference_carrier():
    """Tuned right on the 100 MHz harmonic, the carrier hides under the DC spike (#313)."""
    from sdrdsp.inventions import live

    assert 50e3 < abs(live.LIVE["radio-check"].freq - 100e6) < 1e6


@pytest.mark.parametrize(
    ("name", "kind", "offset"),
    [
        ("gps-tof", "rtlsdr", 0.0),
        ("echo-tof", "hackrf", 0.0),
        ("dmr", "hackrf", 0.0),
        ("tetra", "rtlsdr", 0.0),
        ("radio-check", "hackrf", 0.0),
        ("hydrogen", "rtlsdr", None),
    ],
)
def test_wideband_spread_signals_are_tuned_centred(monkeypatch, name, kind, offset):
    """GPS (and a DAB block) fill the whole block: tuning a quarter of the rate
    away to dodge the DC spike pushed L1 half out of an RTL-SDR capture. The DMR and
    TETRA scans would lose the lower channels of the slice. The self-test looks for
    the spike and the image where they belong, around the tuned frequency (#313)."""
    import sdrdsp.sources
    from sdrdsp.devices import parse_spec
    from sdrdsp.inventions import live

    tuned = {}

    def fake_open(spec, freq=None, **hw):
        tuned["freq"], tuned["rate"] = freq, hw["rate"]
        return object()

    monkeypatch.setattr(sdrdsp.sources, "open_source", fake_open)
    monkeypatch.setattr(live, "iq_blocks", lambda *a, **k: iter(()))
    lv = live.LIVE[name]
    hw = {"rate": lv.rate}
    list(live.radio_blocks(parse_spec(kind), lv.freq, None, 1.0, hw, lv))
    want = tuned["rate"] / 4 if offset is None else offset
    assert tuned["freq"] - lv.freq == pytest.approx(want)

"""sdrdsp listen: is a channel free before a beacon sends (issue 340)?"""

import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

from sdrdsp import listen
from sdrdsp.__main__ import main

RATE, OFFSET = 2.4e6, -200e3  # the channel sits 200 kHz under the tuned frequency


def noise(seconds=1.0, seed=1, level=0.01):
    rng = np.random.default_rng(seed)
    n = int(RATE * seconds)
    return (level * (rng.normal(size=n) + 1j * rng.normal(size=n))).astype(np.complex64)


def tone(x, offset, amp, start=0.0, stop=None):
    t = np.arange(len(x)) / RATE
    on = (t >= start) & (t < (stop or t[-1] + 1))
    return x + (amp * np.exp(2j * np.pi * offset * t) * on).astype(np.complex64)


def heard(x, width=12.5e3):
    return listen.channel(x, RATE, OFFSET, width)


@pytest.mark.parametrize("seed", range(4))
def test_noise_alone_is_a_free_channel(seed):
    got = heard(noise(seed=seed))
    assert not got["busy"] and abs(got["over_db"]) < 3
    assert not heard(noise(seed=seed), 1e3)["busy"]


def test_a_station_in_the_channel_is_heard():
    # 25 dB under the noise of the whole view, and 5 dB over it in the channel's kHz.
    assert heard(tone(noise(), OFFSET + 300, 0.0008), 1e3)["busy"]
    got = heard(tone(noise(), OFFSET + 2e3, 0.02))
    assert got["busy"] and got["over_db"] > 10


def test_a_short_packet_counts_too():
    assert heard(tone(noise(), OFFSET, 0.01, start=0.45, stop=0.6))["busy"]


def test_neighbours_and_the_radio_itself_do_not_count():
    assert not heard(tone(noise(), OFFSET + 25e3, 0.3))["busy"]  # the next channel
    assert not heard(tone(noise(), 0.0, 0.5))["busy"]  # the radio's own DC offset
    # A crowded band does not lift what counts as quiet.
    x = noise()
    for k in range(20):
        x = tone(x, -900e3 + 37e3 * k * 2 + 5e3, 0.05)
    assert not heard(x)["busy"]


def test_a_capture_that_says_nothing_is_an_error():
    for bad in (np.zeros(100000, np.complex64), noise(0.01), noise() * np.nan):
        with pytest.raises(ValueError):
            heard(bad)


def test_command_line(capsys):
    main(["listen", "simulate", "144.8M", "--width", "12.5k", "--seconds", "0.3"])
    got = json.loads(capsys.readouterr().out)
    assert got["event"] == "listen" and got["busy"] is False and got["freq"] == 144.8e6
    main(["listen", "simulate:busy", "144.8M", "--seconds", "0.3"])
    assert json.loads(capsys.readouterr().out)["busy"] is True


def test_a_radio_is_tuned_beside_the_channel(monkeypatch, capsys):
    from sdrdsp import bench

    seen = {}

    def stream(args, freq, rate, gain, settings, seconds, keep):
        seen.update(args=args, freq=freq, rate=rate, settings=settings)
        return bench.StreamStats(rate_configured=rate), noise(0.5)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    argv = ["listen", "rtlsdr:serial=1", "144.8M", "--seconds", "0.5", "--setting", "biastee=false"]
    main(argv)
    assert seen["freq"] == 144.8e6 + 200e3 and seen["settings"]["biastee"] == "false"
    assert json.loads(capsys.readouterr().out)["busy"] is False


def test_a_radio_that_gives_too_little_is_no_free_channel(monkeypatch, capsys):
    from sdrdsp import bench

    def stream(*_a, **_k):
        return bench.StreamStats(rate_configured=RATE, errors=3, timeouts=2), noise(0.05)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    with pytest.raises(SystemExit, match=r"120000 of 1200000 samples.*it may be in use"):
        main(["listen", "rtlsdr", "144.8M", "--seconds", "0.5"])
    assert "busy" not in capsys.readouterr().out


@pytest.mark.parametrize("missing", [1, 120000])
def test_short_capture_cannot_clear_a_channel_even_without_a_driver_warning(
    monkeypatch, capsys, missing
):
    from sdrdsp import bench

    short = noise(0.5)[:-missing]
    stats = bench.StreamStats(rate_configured=RATE)
    monkeypatch.setattr(bench, "stream_soapy", lambda *_a, **_k: (stats, short))
    with pytest.raises(SystemExit, match=rf"{len(short)} of 1200000 samples.*it may be in use"):
        main(["listen", "rtlsdr", "144.8M", "--seconds", "0.5"])
    assert not capsys.readouterr().out


@pytest.mark.parametrize("lost", [{"overflows": 1}, {"lost_s": 0.0066}])
@pytest.mark.parametrize("station", [False, True])
def test_a_capture_with_a_gap_is_no_answer(monkeypatch, capsys, lost, station):
    from sdrdsp import bench

    x = tone(noise(0.5), OFFSET, 0.3) if station else noise(0.5)
    stats = bench.StreamStats(rate_configured=RATE, **lost)
    monkeypatch.setattr(bench, "stream_soapy", lambda *_a, **_k: (stats, x))
    with pytest.raises(SystemExit, match="lost samples while it listened"):
        main(["listen", "rtlsdr", "144.8M", "--seconds", "0.5"])
    assert not capsys.readouterr().out


@pytest.mark.parametrize("lossy", ["0:0", "20:2", "20:2:silent"])
def test_the_command_and_a_radio_that_loses_samples(lossy):
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "LOSSY_RADIO": lossy}
    env["PYTHONPATH"] = os.pathsep.join([str(root), str(root / "tests/fixtures/lossy_radio")])
    argv = ["listen", "rtlsdr:serial=1", "144.8M", "--seconds", "0.4"]
    clocked = root / "tests/fixtures/lossy_radio/clocked_cli.py"
    p = subprocess.run(
        [sys.executable, str(clocked), *argv],
        env=env, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    if lossy == "0:0":
        assert p.returncode == 0 and json.loads(p.stdout)["busy"] is False
    else:
        assert p.returncode and not p.stdout and "it may be in use" in p.stderr.splitlines()[-1]
        assert "lost samples while it listened" in p.stderr

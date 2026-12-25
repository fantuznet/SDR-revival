"""sdrdsp listen: is a channel free before a beacon sends (issue 340)?"""

import json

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
    from types import SimpleNamespace

    from sdrdsp import bench

    seen = {}

    def stream(args, freq, rate, gain, settings, seconds, keep):
        seen.update(args=args, freq=freq, rate=rate, settings=settings)
        return SimpleNamespace(rate_configured=rate, errors=0, overflows=1, timeouts=0), noise(0.5)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    argv = ["listen", "rtlsdr:serial=1", "144.8M", "--seconds", "0.5", "--setting", "biastee=false"]
    main(argv)
    assert seen["freq"] == 144.8e6 + 200e3 and seen["settings"]["biastee"] == "false"
    assert json.loads(capsys.readouterr().out)["busy"] is False


def test_a_radio_that_gives_too_little_is_no_free_channel(monkeypatch, capsys):
    from types import SimpleNamespace

    from sdrdsp import bench

    def stream(*_a, **_k):
        return SimpleNamespace(rate_configured=RATE, errors=3, overflows=0, timeouts=2), noise(0.05)

    monkeypatch.setattr(bench, "stream_soapy", stream)
    with pytest.raises(SystemExit, match="120000 of 1200000 samples"):
        main(["listen", "rtlsdr", "144.8M", "--seconds", "0.5"])
    assert "busy" not in capsys.readouterr().out

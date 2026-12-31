"""Keeping a satellite's signal in the middle of a recording (sdrdsp/carrier.py)."""

import json

import numpy as np
import pytest

from sdrdsp import carrier, narrow, sigmf_io
from sdrdsp.__main__ import main

BAUD = 72e3
RATE = 4 * BAUD  # 288 kS/s


def pulse(per_symbol, alpha=0.5, span=8):
    """Root raised cosine, as the satellites use."""
    t = np.arange(-span * per_symbol, span * per_symbol + 1) / per_symbol + 1e-9
    top = np.sin(np.pi * t * (1 - alpha)) + 4 * alpha * t * np.cos(np.pi * t * (1 + alpha))
    h = top / (np.pi * t * (1 - (4 * alpha * t) ** 2))
    return h / np.sqrt(np.sum(h**2))


def oqpsk(seconds, rate=RATE, seed=1):
    """An offset QPSK signal of power 1 at 0 Hz."""
    rng = np.random.default_rng(seed)
    per = round(rate / BAUD)
    n = round(seconds * BAUD)
    size = 1 << int(np.ceil(np.log2(n * per + 1000)))
    shape = np.fft.rfft(pulse(per), size)
    rails = []
    for _ in range(2):
        x = np.zeros(size, np.float32)
        x[: n * per : per] = rng.choice([-1.0, 1.0], n)
        rails.append(np.fft.irfft(np.fft.rfft(x) * shape, size)[: n * per].astype(np.float32))
    z = rails[0] + 1j * np.roll(rails[1], per // 2)
    return (z / np.sqrt(np.mean(np.abs(z) ** 2))).astype(np.complex64)


def passing(seconds, rate=RATE, off=-3500.0, steep=28.0, seed=1):
    """The same from a satellite that flies over: (samples, carrier in Hz of each)."""
    z = oqpsk(seconds, rate, seed)
    t = np.arange(len(z)) / rate
    wide = 3000.0 / steep  # the steepest fall is `steep` Hz/s, in the middle
    hz = off - 3000.0 * np.tanh((t - seconds / 2) / wide)
    turns = np.cumsum(hz) / rate % 1.0
    return (z * np.exp(2j * np.pi * turns)).astype(np.complex64), hz


def noise(n, power, seed=2):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((n, 2), np.float32) * np.float32(np.sqrt(power / 2))
    return x[:, 0] + 1j * x[:, 1]


def ci16(x, level=2000.0):
    return np.rint(np.column_stack([x.real, x.imag]) * level).astype("<i2")


@pytest.fixture(scope="module")
def flyover():
    """40 s, 3 dB above the noise within 72 kHz, and nothing at all for 6 s."""
    x, hz = passing(40.0)
    x[int(17 * RATE) : int(23 * RATE)] = 0
    return x + noise(len(x), RATE / BAUD / 2), hz


def test_the_carrier_is_followed_through_a_fade(flyover):
    x, hz = flyover
    got = carrier.follow(ci16(x), RATE, BAUD)
    assert 28 < got.clear_s < 40
    at = lambda s: hz[int(s * RATE)]  # noqa: E731
    for s in (2, 8, 15, 25, 32, 38):
        assert abs(got.at(s) - at(s)) < 15, s
    # In the fade the carrier goes on as a satellite's does.
    assert abs(got.at(20) - at(20)) < 60


def test_it_ends_up_in_the_middle(flyover):
    y = ci16(flyover[0])
    carrier.centre(y, RATE, carrier.follow(y, RATE, BAUD))
    again = carrier.follow(y, RATE, BAUD)
    assert all(abs(again.at(s)) < 15 for s in (2, 8, 15, 25, 32, 38))


def test_no_signal_is_said():
    n = int(20 * RATE)
    assert carrier.follow(ci16(noise(n, 1.0)), RATE, BAUD) is None
    # A strong steady carrier beside the middle is not the satellite.
    tone = np.exp(2j * np.pi * 21e3 * np.arange(n) / RATE)
    assert carrier.follow(ci16(noise(n, 1.0) + 2 * tone), RATE, BAUD) is None
    assert carrier.follow(np.zeros((1000, 2), "<i2"), RATE, BAUD) is None


def test_what_it_cannot_follow_is_refused(monkeypatch):
    with pytest.raises(ValueError, match="S/s or more"):
        carrier.follow(np.zeros((1000, 2), "<i2"), 150e3, BAUD)
    with pytest.raises(ValueError, match="symbol rate"):
        carrier.follow(np.zeros((1000, 2), "<i2"), 250e3, 0.0)
    monkeypatch.setattr(carrier, "MAX_S", 5.0)
    with pytest.raises(ValueError, match="at most"):
        carrier.follow(np.zeros((int(6 * RATE), 2), "<i2"), RATE, BAUD)


def test_reduce_refuses_before_it_writes(tmp_path):
    x = noise(20_000, 0.01)
    source = sigmf_io.write_samples(tmp_path / "pass", x, 4 * RATE, 137.9e6, "ci16_le")
    with pytest.raises(ValueError, match="S/s or more"):
        narrow.reduce(source, tmp_path / "small", rate=160e3, follow=BAUD)
    assert not list(tmp_path.glob("small*"))


def test_reduce_puts_the_satellite_in_the_middle(tmp_path, capsys):
    rate = 4 * RATE
    x, hz = passing(12.0, rate, off=-4000.0, steep=200.0 / 6)
    x = x * 0.1 + noise(len(x), 0.01 * rate / BAUD / 8)
    source = sigmf_io.write_samples(tmp_path / "pass", x, rate, 137.9e6, "ci16_le")
    argv = ["reduce", str(source), str(tmp_path / "small"), "--follow", "72k", "--json"]
    main(argv)
    got = json.loads(capsys.readouterr().out)
    assert got["rate"] == RATE and got["followed"]["baud"] == BAUD
    assert got["followed"]["clear_s"] > 10
    assert abs(got["followed"]["from_hz"] - hz[0]) < 40
    assert abs(got["followed"]["to_hz"] - hz[-1]) < 40
    # Its way through the pass, a point a second, for the comparison with the orbit.
    points = got["followed"]["track"]
    assert 8 < len(points) <= 13
    assert all(abs(at - hz[int(s * rate)]) < 30 for s, at in points)
    small = np.fromfile(tmp_path / "small.sigmf-data", "<i2").reshape(-1, 2)
    after = carrier.follow(small, RATE, BAUD)
    assert all(abs(after.at(s)) < 15 for s in (2, 6, 10))
    note = json.loads((tmp_path / "small.sigmf-meta").read_text())["global"]
    assert note["sdrbox:followed_baud"] == BAUD
    # Once more from the small one: nothing is filtered or moved again.
    argv[1:3] = [str(tmp_path / "small.sigmf-meta"), str(tmp_path / "again")]
    main(argv)
    assert json.loads(capsys.readouterr().out)["followed"] == {"baud": BAUD, "before": True}
    assert np.array_equal(np.fromfile(tmp_path / "again.sigmf-data", "<i2").reshape(-1, 2), small)
    note = json.loads((tmp_path / "again.sigmf-meta").read_text())["global"]
    assert note["sdrbox:followed_baud"] == BAUD
    main([*argv[:2], str(tmp_path / "third"), "--follow", "72k"])
    assert "in the middle already" in capsys.readouterr().out


def test_reduce_without_a_satellite_only_reduces(tmp_path):
    x = noise(int(4 * 4 * RATE), 0.01)
    source = sigmf_io.write_samples(tmp_path / "pass", x, 4 * RATE, 137.9e6, "ci16_le")
    plain = narrow.reduce(source, tmp_path / "plain")
    got = narrow.reduce(source, tmp_path / "small", follow=BAUD)
    assert got["followed"] is None and "followed" not in plain
    assert "followed_baud" not in (tmp_path / "small.sigmf-meta").read_text()
    assert (tmp_path / "small.sigmf-data").read_bytes() == (
        tmp_path / "plain.sigmf-data"
    ).read_bytes()

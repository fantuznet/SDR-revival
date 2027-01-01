"""Band occupancy: which share of the looks each channel is in use (made-up signals)."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import occupancy
from sdrdsp.__main__ import main
from sdrdsp.occupancy import Meter, OccupancyError, Plan, measure


class Radio:
    """Noise, and senders (Hz, amplitude, share of the looks) wherever it is tuned."""

    def __init__(self, rate, senders=(), stop_after=None):
        self.rate, self.senders, self.hz, self.looks = rate, senders, 0.0, 0
        self.rng, self.closed, self.stop_after = np.random.default_rng(3), False, stop_after

    def tune(self, hz):
        self.hz = hz

    def skip(self, n):
        pass

    def read(self, n):
        self.looks += 1
        if self.looks == self.stop_after:
            raise KeyboardInterrupt
        x = (self.rng.standard_normal(n) + 1j * self.rng.standard_normal(n)) * 0.001 + 0.02
        t = np.arange(n) / self.rate
        for hz, amplitude, share in self.senders:
            if abs(hz - self.hz) < self.rate / 2 and self.looks % 10 < 10 * share:
                x += amplitude * np.exp(2j * np.pi * (hz - self.hz) * t)
        return x.astype(np.complex64)

    def close(self):
        self.closed = True


def run(radio, plan, **more):
    lines = []
    measure(radio, plan, lines.append, clock=lambda: 1000.0, **more)
    return lines


def channel(line, hz):
    return round((hz - line["first"]) / line["step"])


def share(line, hz):
    i = channel(line, hz)
    return line["on"][i] / line["looked"][i]


def test_a_known_duty_cycle_comes_out():
    plan = Plan.make(144.0e6, 144.6e6, 1.024e6)
    senders = [(144.1e6, 0.002, 1.0), (144.3e6, 0.002, 0.3), (144.5e6 + 2e3, 0.002, 0.1)]
    radio = Radio(plan.rate, senders)
    line, *rest = run(radio, plan, every=20.0, rounds=1, gain=30.0)
    assert not rest and radio.closed
    assert (line["first"], line["step"], line["gain"], line["t"]) == (144_000_000, 12_500, 30, 1000)
    assert plan.slices == 1 and 20 <= line["seconds"] < 20.2
    assert share(line, 144.1e6) == 1
    assert share(line, 144.3e6) == pytest.approx(0.3, abs=0.02)
    assert share(line, 144.5e6) == pytest.approx(0.1, abs=0.02)
    # Carriers 6 dB over the noise sample by sample are far over it in one channel.
    assert 20 < line["level"][channel(line, 144.1e6)] < 50
    # Nothing else, not even next to a sender, and noise that is what was put in.
    used = {channel(line, hz) for hz, _, _ in senders}
    assert sum(on for i, on in enumerate(line["on"]) if i not in used) == 0
    wanted = 10 * math.log10(2 * 0.001**2 / plan.rate)
    assert line["noise_dbfs_hz"] == pytest.approx(wanted, abs=1)


def test_the_spike_in_the_middle_is_no_sender_and_hides_no_channel_for_good():
    plan = Plan.make(144.0e6, 144.6e6, 1.024e6)
    first, second = run(Radio(plan.rate), plan, every=5.0, rounds=2)
    hidden = [{i for i, n in enumerate(x["looked"]) if not n} for x in (first, second)]
    assert all(len(h) <= 1 for h in hidden) and not hidden[0] & hidden[1]
    assert not any(first["on"]) and not any(second["on"])
    assert plan.centre(0, 0) != plan.centre(0, 1)


def test_a_wide_band_is_covered_in_slices():
    plan = Plan.make(144e6, 148e6, 1.024e6, 25e3)
    assert plan.count == 161 and plan.slices == math.ceil(161 / plan.per_slice) > 2
    for turn in (0, 1):  # all of a slice lies in the clean part of the spectrum
        for k in range(plan.slices):
            first, end = plan.channels(k)
            for edge in (first, end):
                off = plan.low + edge * plan.step - plan.centre(k, turn)
                assert abs(off) <= occupancy.USED * plan.rate / 2
    line, *_ = run(Radio(plan.rate, [(147.5e6, 0.003, 1.0)]), plan, every=5.0, rounds=1)
    assert min(n for n in line["looked"]) >= 2 and share(line, 147.5e6) == 1
    assert line["seconds"] >= 5


def test_a_slice_full_of_signal_is_seen_beside_quiet_ones():
    plan = Plan.make(100e6, 104e6, 1.024e6, 50e3)
    meter, rng = Meter(plan), np.random.default_rng(1)

    def noise(level):
        return (rng.standard_normal((2, 102_400)) * level).view(np.float64)

    for k in range(plan.slices):
        for _ in range(2):
            a, b = noise(0.03 if k == 2 else 0.001)
            meter.look(k, 0, a + 1j * b)
    first, end = plan.channels(2)
    mine = meter.on[first + 1 : end - 1] / np.maximum(meter.looked[first + 1 : end - 1], 1)
    assert (mine >= 0.5).mean() > 0.9  # its own noise would have hidden all of it
    assert meter.on[: plan.channels(1)[0]].sum() == 0


def test_what_was_seen_when_it_is_stopped_is_printed():
    plan = Plan.make(144.0e6, 144.6e6, 1.024e6)
    radio, lines = Radio(plan.rate, stop_after=8), []
    with pytest.raises(KeyboardInterrupt):
        measure(radio, plan, lines.append, every=60.0)
    assert radio.closed and len(lines) == 1 and max(lines[0]["looked"]) == 7
    assert lines[0]["seconds"] == pytest.approx(0.8)


def test_a_line_fits_and_says_what_was_lost():
    plan = Plan.make(144e6, 144.6e6, 1.024e6)
    radio = Radio(plan.rate)
    radio.loss = SimpleNamespace(counts=lambda: {"overflows": 3, "lost_s": 0.2})
    (line,) = run(radio, plan, every=5.0, rounds=1)
    assert line["overflows"] == 3 and len(line["on"]) == plan.count
    assert occupancy.MAX_CHANNELS == 800
    line = {**line, "looked": [6000] * 800, "on": [6000] * 800, "level": [120] * 800}
    assert len(json.dumps(line)) < 32_768  # sdrbox reads no longer ones (processio.py)


@pytest.mark.parametrize(
    ("low", "high", "rate", "step", "why"),
    [
        (88e6, 108e6, 2.4e6, 12.5e3, "at most 800"),
        (100e6, 3e9, 2.4e6, 5e6, "too wide for 2.4 MS/s"),
        (144e6, 144.1e6, 20e6, 1e3, "too narrow"),
        (144e6, 146e6, 2.4e6, 100, "1 kHz to 10 MHz"),
    ],
)
def test_impossible_plans_are_refused(low, high, rate, step, why):
    with pytest.raises(OccupancyError, match=why):
        Plan.make(low, high, rate, step)


def test_the_width_of_a_channel_follows_the_band():
    assert occupancy.channel_width(400e3) == 6.25e3
    assert occupancy.channel_width(2e6) == 12.5e3
    assert occupancy.channel_width(19e6) == 25e3
    assert occupancy.channel_width(20e6) == 50e3


def test_the_command(capsys):
    main(["occupancy", "sim", "--span", "144M:146M", "--every", "5", "--rounds", "1"])
    out, err = capsys.readouterr()
    line = json.loads(out)
    assert line["event"] == "occupancy" and "161 channels of 12.5 kHz, 2 slices" in err
    assert share(line, 144.8e6) == 1 and share(line, 144.85e6) == 0


@pytest.mark.parametrize(
    ("args", "why"),
    [
        (["sim", "--span", "146M:144M"], "LOW:HIGH"),
        (["sim", "--span", "144M"], "LOW:HIGH"),
        (["sim", "--span", "144M:146M", "--every", "2"], "--every"),
        (["sim", "--span", "144M:146M", "--threshold", "1"], "--threshold"),
        (["sim", "--span", "100M:160M", "--channel", "500k", "--every", "5"], "takes 36 s"),
        (["file:x.cf32", "--span", "144M:146M"], "too short"),
    ],
)
def test_bad_requests_say_why(args, why, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["occupancy", *args])
    assert stop.value.code == 2 and why in capsys.readouterr().err


def test_a_real_radio_needs_its_lease_and_reaches_the_band(monkeypatch, capsys):
    from sdrdsp import netwatch
    from sdrdsp.inventions import live

    class Rtl(Radio):
        description, up, settings, loss = "RTL-SDR", 0.0, {}, None

        def __init__(self, spec, first, hw):
            super().__init__(1.024e6)
            self.gain = hw["gain"]  # as the real one says what it took
            seen.append((spec.kind, round(first(self.rate)), hw["gain"]))

    seen, given = [], ["occupancy", "rtlsdr", "--span", "144M:144.6M", "--every", "5"]
    monkeypatch.setattr(netwatch, "SoapyRadio", Rtl)
    monkeypatch.setattr(live, "_lease_ok", lambda spec, args, url: args.leased)
    with pytest.raises(SystemExit) as stop:  # another program has the radio
        main(given)
    assert stop.value.code == 3 and not seen
    main([*given, "--rounds", "1", "--leased", "--gain", "20"])
    line = json.loads(capsys.readouterr().out)
    assert seen[0][0] == "rtlsdr" and seen[0][1] == pytest.approx(144.3e6, abs=20e3)
    assert line["gain"] == 20 and not any(line["on"])
    with pytest.raises(SystemExit) as stop:
        main(["occupancy", "rtlsdr", "--span", "5G:5.0006G", "--leased"])
    assert stop.value.code == 2 and capsys.readouterr().err

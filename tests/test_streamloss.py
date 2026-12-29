"""Lost samples are counted, measured and told, on every way into sdrdsp.

Nothing here is a real radio: the losses are made up, some by a stand-in for
the SoapySDR module (fixtures/lossy_radio), some by one for GNU Radio's source.
"""

import base64
import io
import itertools
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import autotune, bench, netwatch, sigmf_io, streamloss, tdoa
from sdrdsp import spectrum as sp
from sdrdsp.devices import parse_spec
from sdrdsp.gadgets import common
from sdrdsp.inventions import feeds, live
from sdrdsp.streamloss import END_ABRUPT, HAS_TIME, OVERFLOW, Loss, Teller, Whole

ROOT = Path(__file__).resolve().parents[1]
RATE = 2.4e6


class Stream:
    """A radio's samples by a made-up clock: how late each look at them is."""

    def __init__(self, loss, ppm=0.0, seed=1):
        self.loss, self.ppm, self.rng = loss, ppm, np.random.default_rng(seed)
        self.t, self.gone = 0.0, 0.0

    def run(self, seconds, late=0.0, step=0.1):
        """late: at most this long behind, anew at every look."""
        for _ in range(round(seconds / step)):
            self.t += step
            came = (self.t - self.gone - self.rng.uniform(0, late)) * self.loss.rate
            self.loss.progress(self.t, int(came * (1 + self.ppm * 1e-6)))

    def lose(self, seconds, told=True):
        self.gone += seconds
        if told:
            self.loss.overflow(self.t)


# --- the two signs ------------------------------------------------------------


@pytest.mark.parametrize("ppm", [-150, 0, 150])
def test_a_clean_stream_has_no_loss_however_late_it_is_read(ppm):
    loss = Loss(RATE)
    # An hour: a crystal 150 ppm off alone makes half a second of difference.
    Stream(loss, ppm).run(3600, late=0.3)
    assert loss.counts() == {"overflows": 0} and not loss.any


def test_every_overflow_is_measured_at_once():
    loss = Loss(RATE)
    s = Stream(loss)
    s.run(20)
    for k in range(1, 6):
        s.lose(0.82)
        s.run(0.3)
        assert loss.counts() == {"overflows": k, "lost_s": pytest.approx(0.82 * k, abs=0.01)}
    s.run(30)
    assert loss.lost_s == pytest.approx(4.1, abs=0.01)
    assert (loss.first, loss.last) == (pytest.approx(20), pytest.approx(21.2))


def test_overflows_without_a_quiet_moment_still_add_up():
    loss = Loss(RATE)
    s = Stream(loss)
    s.run(1)
    for _ in range(100):  # never the seconds that a window needs
        s.lose(0.1)
        s.run(0.5, late=0.02)
    assert loss.overflows == 100 and loss.lost_s == pytest.approx(10, rel=0.02)


def test_a_loss_nobody_reports_is_seen_by_the_clock():
    loss = Loss(RATE)
    s = Stream(loss)
    s.run(12, late=0.05)
    s.lose(0.5, told=False)
    s.run(12, late=0.05)
    assert loss.overflows == 0 and loss.lost_s == pytest.approx(0.5, abs=0.05)
    assert 12 < loss.first <= 24 and "did not report it" in loss.text()


@pytest.mark.parametrize(("every", "minutes"), [(1, 1), (3, 3)])
def test_small_losses_that_nobody_reports_add_up(every, minutes):
    """One buffer of an Airspy each second: 0.65 % for ever, and never 50 ms at once."""
    loss = Loss(RATE)
    s = Stream(loss, ppm=100)
    s.run(20, late=0.02)
    assert not loss.any
    for _ in range(minutes * 60 // every):
        s.lose(0.0065, told=False)
        s.run(every, late=0.02)
    s.run(10, late=0.02)
    lost = 0.0065 * minutes * 60 // every
    assert loss.overflows == 0 and lost - 0.12 < loss.lost_s < s.gone + 0.05
    assert "did not report it" in loss.text()


@pytest.mark.parametrize("ppm", [-700, -200, 200, 700])
def test_a_clock_that_is_off_never_adds_up_to_a_loss(ppm):
    """200 ppm of a crystal, and 500 ppm while the system sets its own clock right."""
    loss = Loss(RATE)
    s = Stream(loss, ppm=ppm)
    s.run(3 * 3600, late=0.03, step=0.2)
    assert not loss.any and loss.lost_s == 0


def test_a_computer_that_gets_busier_bit_by_bit_and_calm_again_lost_nothing():
    loss = Loss(RATE)
    s = Stream(loss)
    s.run(20)
    for behind in (0.03, 0.06, 0.09, 0.06, 0.03, 0.0):
        s.gone = behind
        s.run(5)
    s.run(20)
    assert loss.lost_s < 0.001 and not loss.any


def test_a_large_loss_is_not_counted_twice():
    loss = Loss(RATE)
    s = Stream(loss)
    for told in (True, False, True):
        s.run(30, late=0.01)
        s.lose(0.2, told=told)
    s.run(60, late=0.01)
    assert loss.overflows == 2 and loss.lost_s == pytest.approx(0.6, abs=0.03)


def test_a_reader_that_was_late_and_catches_up_lost_nothing():
    loss = Loss(RATE)
    s = Stream(loss)
    s.run(10)
    s.gone = 0.4  # the samples wait in the driver's queue for a long moment
    s.run(12)
    assert loss.lost_s == pytest.approx(0.4, abs=0.01)
    s.gone = 0.0
    s.run(12)
    assert not loss.any and loss.counts() == {"overflows": 0}


def test_large_buffers_at_a_low_rate_are_no_loss():
    # 131072 samples are half a second at 250 kS/s, and a row can wait for them.
    loss = Loss(250e3)
    Stream(loss).run(600, late=0.52, step=2.0)
    assert not loss.any


@pytest.mark.parametrize(
    ("ret", "flags", "want"),
    [(100, 0, False), (100, END_ABRUPT, True), (OVERFLOW, 0, True), (OVERFLOW, END_ABRUPT, True),
     (-1, END_ABRUPT, False), (-2, 0, False), (100, 4, False)],
)  # fmt: skip
def test_which_answers_of_a_driver_mean_a_loss(ret, flags, want):
    assert streamloss.told(SimpleNamespace(ret=ret, flags=flags)) is want


def test_the_line_on_stderr_comes_seldom_and_ends_the_drivers_marks():
    out = io.StringIO()
    loss = Loss(RATE)
    teller = Teller(loss, out)
    teller.tell(0.0)
    assert out.getvalue() == ""
    for t in range(1, 25):
        if t <= 20:
            out.write("O")
            loss.overflow(t)
        teller.tell(float(t))
    lines = out.getvalue().splitlines()
    said = [x for x in lines if "lost samples" in x]
    assert [x.split(" since")[0] for x in said] == [
        "Osdrdsp: lost samples: 1 overflow",
        "Osdrdsp: lost samples: 11 overflows",
        "sdrdsp: lost samples: 20 overflows",
    ]
    assert sum(x == "O" for x in lines) == 18 and max(map(len, lines)) < 200


# --- the live spectrum ----------------------------------------------------------


class Soapy:
    """A SoapySDR module that answers readStream from a script: a number of
    samples, an error, or (samples, flags). Then it goes on with `after`."""

    SOAPY_SDR_RX, SOAPY_SDR_CF32 = 0, "CF32"
    SOAPY_SDR_TIMEOUT, SOAPY_SDR_OVERFLOW = -1, OVERFLOW

    def __init__(self, script=(), after=1000):
        outer, self.script, self.after, self.count = self, iter(script), after, 0

        class Device:
            def __init__(self, args=""):
                pass

            def __getattr__(self, name):
                return lambda *a, **k: None

            def setSampleRate(self, d, c, r):
                self.rate = r

            def getSampleRate(self, d, c):
                return self.rate

            def getStreamMTU(self, s):
                return 1000

            def listGains(self, d, c):
                return ["TUNER"]

            def readStream(self, s, bufs, n, timeoutUs=0):
                ret, flags = outer.answer()
                ret = min(ret, n)
                if ret > 0:
                    # A tone whose phase jumps where samples are missing.
                    k = np.arange(outer.count, outer.count + ret)
                    bufs[0][:ret] = 0.1 * np.exp(2j * np.pi * k / 8.0)
                    outer.count += ret
                if streamloss.told(SimpleNamespace(ret=ret, flags=flags)):
                    outer.count += 3
                return SimpleNamespace(ret=ret, flags=flags)

        self.Device = Device

    def answer(self):
        got = next(self.script, self.after)
        return got if isinstance(got, tuple) else (got, 0)


def spectrum_rows(monkeypatch, soapy, count, bins=64, average=4):
    monkeypatch.setitem(sys.modules, "SoapySDR", soapy)
    loss = Loss(1e6)
    src = sp.radio("rtlsdr", 100e6, 1e6, 20, bins * average, 500, loss=loss, frame=bins)
    try:
        return list(itertools.islice(sp.rows(src, bins, average, rate=1e6, loss=loss), count))
    finally:
        src.close()


@pytest.mark.parametrize("answer", [OVERFLOW, (100, END_ABRUPT)])
def test_rows_count_what_the_radio_says_it_lost(monkeypatch, answer):
    # 2000 samples a row: the first is clean, the second has two losses.
    rows = spectrum_rows(monkeypatch, Soapy([1000, 1000, answer, 500, answer]), 3)
    assert [r["overflows"] for r in rows] == [0, 2, 2]
    assert "lost_first_t" not in rows[0]
    assert rows[1]["lost_first_t"] >= 0 and rows[2]["lost_last_t"] == rows[1]["lost_last_t"]


def test_no_transform_goes_across_a_gap(monkeypatch):
    def spread(script):
        row = spectrum_rows(monkeypatch, Soapy(script), 1)[0]
        q = np.frombuffer(base64.b64decode(row["data"]), np.uint8) / 255
        db = row["min_db"] + q * (row["max_db"] - row["min_db"])
        return np.sort(db)[-6] - db.max()  # all but the tone's own bins

    clean = spread([1000, 1000])
    assert spread([100, OVERFLOW, 1000, 1000]) == pytest.approx(clean, abs=0.5)
    assert spread([(100, END_ABRUPT), 1000, 1000]) == pytest.approx(clean, abs=0.5)


def test_a_stream_that_only_fails_ends_the_view(monkeypatch):
    with pytest.raises(sp.SpectrumError, match="error -2"):
        spectrum_rows(monkeypatch, Soapy([1000, *[-2] * 5, 1000], after=-2), 5)


def run_spectrum(lossy, frames, *more):
    env = {**os.environ, "LOSSY_RADIO": lossy}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "tests/fixtures/lossy_radio")])
    argv = ["--source", "rtlsdr:serial=1", "--freq", "100M", "--rate", "2.4M", *more]
    p = subprocess.run(
        [sys.executable, "-m", "sdrdsp", "spectrum", *argv, "--frames", str(frames)],
        env=env, capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    lines = [json.loads(x) for x in p.stdout.splitlines()]
    assert lines[0]["source"] == "radio"
    return [x for x in lines if x["type"] == "row"], p.stderr


def test_the_command_tells_a_loss_in_its_rows_and_on_stderr():
    # 60 buffers of 6.8 ms, then 60 lost: 0.41 s missing after each 0.41 s.
    rows, err = run_spectrum("60:60", 16)
    last = rows[-1]
    assert rows[0]["overflows"] == 0 and last["overflows"] >= 3
    assert last["lost_s"] == pytest.approx(0.41 * last["overflows"], abs=0.25)
    assert 0.3 < last["lost_first_t"] < last["lost_last_t"] <= last["t"] + 0.1
    assert err.startswith("sdrdsp: lost samples: 1 overflow")


def test_the_command_has_nothing_to_tell_about_a_clean_radio():
    rows, err = run_spectrum("0:0", 8)
    assert {r["overflows"] for r in rows} == {0} and "lost_s" not in rows[-1] and not err


def test_recordings_and_made_up_bands_have_no_count(capsys):
    from sdrdsp.__main__ import main

    main(["spectrum", "--simulate", "--frames", "2", "--fps", "30"])
    rows = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    assert rows[1]["type"] == "row" and "overflows" not in rows[1]


# --- the other readers of a radio -------------------------------------------------

HW = {"rate": 1e6, "gain": 20, "settings": {}, "ppm": 0, "upconverter": 0}


def test_the_network_watch_tells_it_with_every_result(monkeypatch, capsys):
    soapy = Soapy([1000, OVERFLOW, 1000, (1000, END_ABRUPT), OVERFLOW, 1000])
    radio = netwatch.SoapyRadio(parse_spec("rtlsdr"), 440e6, HW, soapy=soapy)
    block = radio.read(3000)
    radio.skip(2000)  # a loss in what is thrown away anyway costs nothing
    assert radio.loss.counts() == {"overflows": 2}
    assert "lost samples: 2 overflows" in capsys.readouterr().err
    found = SimpleNamespace(run=lambda path, opts: {"carriers": []})
    monkeypatch.setattr(netwatch, "_decoders", lambda: {"tetra": found})
    lines = []
    here = netwatch.Slice(("tetra",), 440e6)
    netwatch.watch([(here, False, block, 1.0)], 1e6, lines.append, loss=radio.loss)
    assert lines[0]["overflows"] == 2


def test_the_gain_test_warns(monkeypatch, capsys):
    soapy = Soapy([OVERFLOW] * 3 + [1000] * 100 + [OVERFLOW])
    monkeypatch.setitem(sys.modules, "SoapySDR", soapy)
    # The gain settles for a while by the clock: here the samples are the clock.
    monkeypatch.setattr(autotune.time, "monotonic", lambda: soapy.count / 1e6)
    monkeypatch.setattr(
        autotune, "run", lambda radio, *a, **k: {"warnings": [], "n": len(radio.grab(0.1))}
    )
    args = ["autotune", "rtlsdr", "100M", "--rate", "1M", "--candidates", '[{"gain": 1}]']
    from sdrdsp.__main__ import main

    main(args)
    got = json.loads(capsys.readouterr().out)
    # The three in front came while the gain settled, and are not measured.
    assert got["overflows"] == 1 and got["n"] == 100_000
    assert "lost samples 1 time" in got["warnings"][0]


def test_a_sweep_measures_again_what_a_loss_cut(capsys):
    soapy = Soapy([1000] * 40 + [OVERFLOW])
    hw = {**HW, "rate": 1e6}
    row = next(feeds.soapy_sweep_lines(parse_spec("rtlsdr"), 100e6, 100.5e6, 10e3, hw, soapy))
    assert int(row.split(",")[5]) == 50_000  # the whole dwell, from one side of the gap
    assert "1 overflow" in capsys.readouterr().err


def test_gadgets_say_it(monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, "SoapySDR", Soapy([100, OVERFLOW]))
    blocks = common.radio_blocks("rtlsdr", 100e6, 1e6, 20, 1000)
    assert [next(blocks)[0], next(blocks)[0]] == [0, 1000]
    blocks.close()
    assert "1 overflow" in capsys.readouterr().err
    monkeypatch.setitem(sys.modules, "SoapySDR", Soapy(after=-2))
    with pytest.raises(common.GadgetError, match="error -2"):
        next(common.radio_blocks("rtlsdr", 100e6, 1e6, 20, 1000))


def test_the_bench_test_counts_the_flag_too(monkeypatch):
    soapy = Soapy(after=(1000, END_ABRUPT))
    monkeypatch.setitem(sys.modules, "SoapySDR", soapy)
    monkeypatch.setattr(bench, "WARMUP_S", 0.0)
    stats, _ = bench.stream_soapy("driver=rtlsdr", 100e6, 1e6, None, {}, 0.02)
    assert stats.overflows == stats.samples // 1000 > 0


@pytest.mark.parametrize(
    ("script", "after", "why"),
    [([500, OVERFLOW], 1000, "dropped samples"), ([(500, END_ABRUPT)], 1000, "dropped samples"),
     ([500], -1, "sends no samples"), ([500], -2, "stream error -2")],
)  # fmt: skip
def test_a_position_recording_never_has_a_gap(script, after, why):
    with pytest.raises(RuntimeError, match=f"a: .*{why}"):
        tdoa.capture_all({"a": "driver=x"}, 1e8, 1e4, 0.2, soapy=Soapy(script, after))


# --- a short capture that must be whole --------------------------------------------


class Timed(Soapy):
    """A radio by a made-up clock that never reports a loss.

    It fills a buffer of `size` samples after another and hands them over from the
    moment each is full. `lost` are the numbers of the buffers that never come.
    `held` is (buffer, seconds): the reader's machine does nothing for so long when
    it has taken that buffer; or several of them. `stamps`: every buffer carries its time stamp."""

    def __init__(self, rate, size, start=0.0, ppm=0.0, lost=(), held=None, stamps=False):
        super().__init__()
        self.now, self.size, self.real = 100.0, size, rate * (1 + ppm * 1e-6)
        pairs = [held] if held and not isinstance(held[0], tuple) else held or ()
        self.begin, self.held, self.stamps = 100.0 + start, dict(pairs), stamps
        self.numbers = (k for k in itertools.count() if k not in lost)
        self.left, self.told_rate = 0, rate
        device, outer = self.Device, self

        class Radio(device):
            def getSampleRate(self, d, c):
                return outer.told_rate

            def readStream(self, s, bufs, n, timeoutUs=0):
                return outer.read(bufs[0], n)

        self.Device = Radio

    def clock(self):
        return self.now

    def read(self, buf, n):
        fresh = not self.left
        if fresh:
            self.number, self.left = next(self.numbers), self.size
            # A radio's samples never wait for the reader; the reader waits for them.
            self.now = max(self.now, self.begin + (self.number + 1) * self.size / self.real)
        n = min(n, self.left, len(buf))
        self.left -= n
        buf[:n] = 0.1
        self.now += 1e-4
        if not self.left:
            self.now += self.held.get(self.number, 0.0)
        stamped = self.stamps and fresh
        time_ns = int(self.number * self.size / self.told_rate * 1e9) if stamped else 0
        return SimpleNamespace(ret=n, flags=HAS_TIME if stamped else 0, timeNs=time_ns)


def position(radio, rate, seconds=0.5):
    got, _ = tdoa.capture_all({"a": "driver=x"}, 1e8, rate, seconds, soapy=radio, clock=radio.clock)
    return got["a"]


AIRSPY = (10e6, 65536)  # rate and buffer: 6.5 ms, the shortest loss of a whole buffer
RTLSDR = (2.4e6, 131072)  # 55 ms


@pytest.mark.parametrize("rate, size", [AIRSPY, RTLSDR])
@pytest.mark.parametrize(
    "how",
    [{}, {"start": 0.9}, {"ppm": -150}, {"ppm": 150}, {"stamps": True},
     {"held": (3, 0.12)}, {"held": (8, 0.4)}, {"held": (8, 0.4), "stamps": True}],
)  # fmt: skip
def test_a_late_start_or_a_late_reader_is_no_loss(rate, size, how):
    # The recording never ends with a buffer, so the last read comes late as well.
    assert len(position(Timed(rate, size, **how), rate)) == rate * 0.5


@pytest.mark.parametrize(
    ("radio", "how", "ms"),
    [(AIRSPY, {"lost": [5]}, 6.6), (AIRSPY, {"lost": [1]}, 6.6), (AIRSPY, {"lost": [75]}, 6.6),
     (AIRSPY, {"lost": [5], "start": 0.9, "ppm": -150}, 6.6), (RTLSDR, {"lost": [5]}, 55),
     (AIRSPY, {"lost": [5], "held": (20, 0.1)}, 6.6),
     (RTLSDR, {"lost": range(4, 13)}, 492)],
)  # fmt: skip
def test_a_loss_the_driver_keeps_quiet_ends_a_position_recording(radio, how, ms):
    with pytest.raises(RuntimeError, match=f"a: about {ms:g} ms of signal missing.*too late"):
        position(Timed(*radio, **how), radio[0])


def test_a_time_stamp_shows_one_lost_datagram():
    # 360 samples through SoapyRemote: 0.15 ms, far too short for the clock.
    lost = Timed(2.4e6, 360, lost=[1000], stamps=True)
    with pytest.raises(RuntimeError, match=r"a: about 0.15 ms of signal .*stamps jump"):
        position(lost, 2.4e6)
    position(Timed(2.4e6, 360, stamps=True), 2.4e6)


@pytest.mark.parametrize("still", [0.9, 1.1, 2.5])
def test_a_computer_that_stands_still_twice_has_lost_nothing(still):
    # Late at the end of the recording, and once more while it reads on (#480).
    position(Timed(*AIRSPY, held=[(76, 0.02), (77, still)]), 10e6)
    with pytest.raises(RuntimeError, match=r"a: about 6\.6 ms of signal missing"):
        position(Timed(*AIRSPY, held=[(76, 0.02), (77, still)], lost=[5]), 10e6)


def test_a_reader_that_never_catches_up_has_lost_samples():
    clock = itertools.count().__next__
    whole = Whole(1e6)
    whole.came(SimpleNamespace(ret=1000), 0.0)
    whole.came(SimpleNamespace(ret=1000), 0.5)
    reads = iter([SimpleNamespace(ret=0)] * 5)  # more of them end the test
    whole.catch_up(reads.__next__, clock)
    assert whole.lost_s == pytest.approx(0.499)


@pytest.mark.parametrize(("extra", "lost"), [(0.0, 0.0), (0.02, 0.026)])
def test_a_slow_crystal_is_no_loss_in_a_long_capture(extra, lost):
    whole = Whole(1e6)
    for k in range(1, 401):  # 40 s, 150 ppm slow: 6 ms in the end
        whole.came(SimpleNamespace(ret=100_000), k * 0.1 * (1 + 150e-6) + extra * (k > 200))
    assert whole.lost_s == pytest.approx(lost, abs=0.001)


@pytest.mark.parametrize("lost", [(), (3,)])
def test_a_capture_keeps_what_a_busy_computer_reads_late(monkeypatch, lost):
    # The computer stops for 0.3 s and the time is up: the samples wait in the driver.
    radio = Timed(2.4e6, 16384, held=(40, 0.3), lost=lost)
    monkeypatch.setattr(bench, "time", SimpleNamespace(monotonic=radio.clock))
    monkeypatch.setattr(bench, "WARMUP_S", 0.0)
    want = int(2.4e6 * 0.4)
    stats, x = bench.stream_soapy("driver=x", 1e8, 2.4e6, None, {}, 0.4, want, soapy=radio)
    assert len(x) >= want * 0.95
    assert stats.lost_s == pytest.approx(16384 / 2.4e6 if lost else 0, abs=2e-4)


@pytest.mark.parametrize(("lossy", "buffers"), [("0:0", 0), ("20:2:silent", 6), ("20:4:silent", 8)])
def test_the_bench_test_measures_what_nobody_reported(lossy, buffers):
    env = {**os.environ, "LOSSY_RADIO": lossy}
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT), str(ROOT / "tests/fixtures/lossy_radio")])
    argv = ["bench", "rtlsdr:serial=1", "100M", "--seconds", "0.4"]
    clocked = ROOT / "tests/fixtures/lossy_radio/clocked_cli.py"
    p = subprocess.run(
        [sys.executable, str(clocked), *argv],
        env=env, capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    got = json.loads(p.stdout.splitlines()[-1])
    assert got["overflows"] == 0 and ("lost_s" in got) == bool(buffers), got
    if buffers:
        # Three 2-buffer gaps or two 4-buffer gaps after the 0.5 s warmup.
        assert got["lost_s"] == pytest.approx(buffers * 16384 / 2.4e6, abs=0.00005)


# --- GNU Radio's flowgraphs -----------------------------------------------------


def lossy_block(rate, every, lose):
    """What gr-soapy's source does: real time, and a rate tag behind each overflow."""
    gr = pytest.importorskip("gnuradio.gr")
    import pmt

    class Source(gr.sync_block):
        def __init__(self):
            gr.sync_block.__init__(self, "made-up radio", None, [np.complex64])
            self.due, self.next, self.tag = None, every, True

        def work(self, _inputs, outputs):
            out = outputs[0]
            self.due = self.due or time.monotonic()
            self.due += len(out) / rate
            if self.nitems_written(0) >= self.next:
                self.next += every
                self.due += lose
                self.tag = True
            time.sleep(max(0.0, self.due - time.monotonic()))
            if self.tag:
                self.tag = False
                key = pmt.intern("rx_rate")
                self.add_item_tag(0, self.nitems_written(0), key, pmt.from_double(rate))
            out[:] = 0.1
            return len(out)

    return Source()


@pytest.fixture
def lossy_source(monkeypatch):
    pytest.importorskip("gnuradio.gr")
    from sdrdsp import sources

    kept = []

    def open_source(spec, freq=None, rate=None, **_):
        block = lossy_block(240e3, 96_000, 0.3)  # 0.3 s lost after every 0.4 s
        kept.append(block)  # GNU Radio holds no Python reference
        return sources.SourceInfo(block, 240e3, 145e6, "made-up radio", soapy=block)

    monkeypatch.setattr(sources, "open_source", open_source)


@pytest.mark.parametrize("channel", [None, "48k"])
def test_a_recording_with_gaps_says_so_and_still_ends(lossy_source, tmp_path, capsys, channel):
    from sdrdsp.__main__ import main

    argv = ["record", "rtlsdr", "145M", "--seconds", "1.4", "--out", str(tmp_path), "--events"]
    main([*argv, "--channel", channel] if channel else argv)
    out, err = capsys.readouterr()
    done = json.loads(out.splitlines()[-1])
    assert done["overflows"] in (2, 3) and done["seconds"] == pytest.approx(1.4, abs=0.02)
    # Two looks at most follow the last loss. A busy computer makes them late, and the
    # recording longer by as much: more than that extra time is never missing.
    extra = done["wall_s"] - done["seconds"]
    assert 0.3 * done["overflows"] - 0.2 <= done["lost_s"] <= extra + 0.05
    fields = json.loads(next(tmp_path.glob("*.sigmf-meta")).read_text())["global"]
    assert fields["sdrbox:overflows"] == done["overflows"]
    assert fields["sdrbox:lost_s"] == done["lost_s"] and "core:extensions" in fields
    assert "lost samples" in err


def test_a_receiver_tells_before_its_heartbeat(lossy_source, capsys):
    from sdrdsp.__main__ import main

    main(["rx", "rtlsdr", "145M", "nbfm", "--out", "null", "--seconds", "2.4", "--heartbeat"])
    err = capsys.readouterr().err.splitlines()
    assert next(i for i, x in enumerate(err) if "lost samples" in x) < err.index(
        "sdrdsp: sample progress"
    )


def test_live_monitors_tell_it_with_every_result(lossy_source):
    from sdrdsp import sources

    src = sources.open_source(None)
    lost, lines = {}, []
    blocks = live.iq_blocks(src, 145e6, None, 1.2, lost=lost)
    module = SimpleNamespace(run=lambda path, opts: {"heard": 0})
    live.run_iq("dmr", module, blocks, {}, max_blocks=2, emit=lines.append, lost=lost)
    blocks.close()
    assert lines[-1]["overflows"] >= 2 and lines[-1]["result"] == {"heard": 0}
    assert lines[-1]["blocks_left_out"] == 0


def test_live_monitors_tell_how_many_blocks_a_slow_analysis_left_out(lossy_source, capsys):
    from sdrdsp import sources

    waits, lines, lost = iter([1.2, None, 0]), [], {}

    def run(path, opts):  # slow, then broken, then fine
        time.sleep(next(waits))
        return {"heard": 0}

    blocks = live.iq_blocks(sources.open_source(None), 145e6, None, 0.1, lost=lost)
    paused = iter([None, None, "somebody transmits", None])
    module, last = SimpleNamespace(run=run), {"max_blocks": 2, "tx_check": lambda f: next(paused)}
    live.run_iq("dmr", module, blocks, {}, emit=lines.append, lost=lost, **last)
    blocks.close()
    assert [next(k for k in ("result", "error", "why") if k in x) for x in lines] == [
        "result", "error", "why", "result",
    ]  # fmt: skip
    # At least 8 blocks came while the first was analysed, and 4 of them can wait.
    counts = [x["blocks_left_out"] for x in lines]
    assert counts[0] >= 3 and counts == sorted(counts)
    err = capsys.readouterr().err
    assert f"a block was left out ({counts[0]} so far)" in err
    live.verbose_emit(lines[0])
    assert f"dmr block 0 (0 s of IQ) ({counts[0]} blocks left out" in capsys.readouterr().err


def test_a_replayed_recording_leaves_no_block_out(tmp_path):
    lines = []
    sigmf_io.write_samples(tmp_path / "x", np.zeros(48000, np.complex64), 48e3, 1e8)
    module = SimpleNamespace(run=lambda path, opts: {"heard": 0})
    live.run_iq("dmr", module, live.file_blocks(str(tmp_path / "x"), 0.5), {}, emit=lines.append)
    assert len(lines) == 2 and "blocks_left_out" not in lines[0]


def test_a_recording_played_back_is_not_watched(tmp_path):
    pytest.importorskip("gnuradio.gr")
    from gnuradio import gr
    from sdrdsp import sources

    sigmf_io.write_samples(tmp_path / "x", np.zeros(1000, np.complex64), 48e3, 1e8)
    src = sources.open_source(parse_spec(f"file:{tmp_path / 'x'}"))
    assert sources.watch_losses(gr.top_block(), src) is None

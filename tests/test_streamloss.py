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
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp import spectrum as sp
from sdrdsp import streamloss
from sdrdsp.streamloss import END_ABRUPT, OVERFLOW, Loss, Teller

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

"""How many frames of a weather balloon came through (sdrdsp.sonde.tally)."""

from types import SimpleNamespace

import numpy as np
import pytest

from sdrdsp.inventions import live, radiosonde
from sdrdsp.sonde import dfm, meteomodem, rs41, synth, tally

RATE = 48_000
AIRTIME = 8 * 320 / 4800  # an RS41 frame: 0.533 s


def _frame(repaired=0, airtime=AIRTIME):
    return SimpleNamespace(repaired=repaired, airtime=airtime)


def _watch(x: np.ndarray, rate: int = RATE) -> list[dict]:
    size = round(2.5 * rate)
    blocks = [(x[at : at + size], rate, 403e6) for at in range(0, len(x) - size + 1, size)]
    out: list[dict] = []
    live.run_iq("radiosonde", radiosonde, iter(blocks), {}, emit=out.append)
    return [m for m in out if m["event"] == "radiosonde"]


def _rs41(seconds: int) -> np.ndarray:
    b = synth.Balloon(frequency=403e6)
    sent = [synth.frame(synth.moved(b, s), 100 + s) for s in range(seconds)]
    return synth.modulate(sent, RATE, 22, seed=3)


def _noise(x: np.ndarray, start: float, end: float) -> np.ndarray:
    """The same recording with nothing but noise for a while."""
    x, part = x.copy(), slice(round(start * RATE), round(end * RATE))
    r = np.random.default_rng(4)
    n = len(x[part])
    x[part] = (r.normal(size=n) + 1j * r.normal(size=n)) * np.abs(x).mean() / 1.5
    return x


@pytest.mark.parametrize(
    ("at", "fit"),
    # Whole ones begin at 0.1 and 1.1 (2.1 + 0.53 is too late), or at 0.9 and 1.9 (ends 2.43).
    [(0.1, 2), (1.1, 2), (0.9, 2), (1.9, 2), (0.0, 2), (0.96, 1)],
)
def test_frames_that_fit_into_a_block(at, fit):
    assert tally._fit(2.5, 1.0, AIRTIME, at) == fit


def test_a_block_shorter_than_a_frame_holds_none():
    assert tally._fit(0.5, 1.0, AIRTIME, 0.0) == 0


def test_every_frame_heard_and_a_silence_in_between():
    memory: dict = {}
    good = ("rs41", [(0.2, _frame()), (1.2, _frame())])
    assert tally.count(memory, {"A": good}, 2.5) == {"A": (2, 2)}
    # One of two frames was damaged beyond repair: it told the time, but does not count.
    half = ("rs41", [(0.2, _frame(None)), (1.2, _frame())])
    assert tally.count(memory, {"A": half}, 2.5) == {"A": (3, 4)}
    for _ in range(10):  # 25 s of nothing: 10 x (2.5 - 0.02 - 0.533) frames on average
        assert tally.count(memory, {}, 2.5) == {}
    assert tally.count(memory, {"A": good}, 2.5) == {"A": (5, 25)}  # 4 + 19.5 + 2


def test_what_is_no_fault_of_the_reception_does_not_count():
    memory: dict = {}
    good = ("rs41", [(0.2, _frame()), (1.2, _frame())])
    # Nothing before the first good frame.
    assert tally.count(memory, {"A": ("rs41", [(0.2, _frame(None))])}, 2.5) == {}
    tally.count(memory, {"A": good}, 2.5)
    # More signals than the watch examines: it may have been among the others.
    tally.count(memory, {}, 2.5, examined_all=False)
    assert tally.count(memory, {"A": good}, 2.5) == {"A": (4, 4)}


def test_a_sonde_is_forgotten_after_three_hours_and_the_memory_stays_small():
    memory: dict = {}
    good = ("rs41", [(0.2, _frame())])
    tally.count(memory, {"A": good}, 2.5)
    for _ in range(int(3 * 3600 / 60) + 1):
        tally.count(memory, {}, 60.0)
    assert memory["tally"] == {}
    for n in range(50):
        tally.count(memory, {f"S{n}": good}, 2.5)
    assert len(memory["tally"]) == tally.MAX_SONDES and "S49" in memory["tally"]


def test_a_watch_tells_the_frames_of_an_rs41():
    told = _watch(_rs41(20))
    assert len(told) == 8  # every block of 2.5 s
    last = told[-1]
    # One frame each second; those over the edge of a block are not counted as lost.
    assert last["frames_heard"] == last["frames_possible"]
    assert 12 <= last["frames_heard"] <= 17
    pairs = [(m["frames_heard"], m["frames_possible"]) for m in told]
    assert pairs == sorted(pairs)


def test_a_watch_knows_what_it_missed():
    whole = _watch(_rs41(30))[-1]
    told = _watch(_noise(_rs41(30), 9.0, 21.5))[-1]
    lost = told["frames_possible"] - told["frames_heard"]
    # 12.5 s of noise; a third of the frames falls on the edges of blocks.
    assert 6 <= lost <= 13
    assert told["frames_possible"] == pytest.approx(whole["frames_possible"], abs=2)


def test_the_other_makes_are_counted_by_their_own_clock():
    b = synth.Balloon("803-2-10732", 48.8, 2.1, 12_000, 14.0, 3.0, 5.4, frequency=403.05e6)
    x = synth.scene([b], 403_000_000, 256_000, 15.0, snr_db=22, seed=2, kinds=("M10",))
    m10 = _watch(x, 256_000)[-1]
    assert m10["frames_heard"] == m10["frames_possible"] >= 11
    d = synth.Balloon("637797", frequency=403e6)
    x = synth.dfm_signal(synth.dfm_frames(d, 30), 30.0, snr_db=22, seed=9)
    told = _watch(x)
    assert told[-1]["frames_heard"] / told[-1]["frames_possible"] > 0.95
    # 11 frames of 0.224 s in 2.5 s, 10 of them whole.
    step = told[-1]["frames_possible"] - told[-2]["frames_possible"]
    assert step in (10, 11)


def test_the_airtime_of_each_make():
    assert rs41.read(synth.frame(synth.Balloon(), 1)).airtime == pytest.approx(0.5333, abs=1e-4)
    long = rs41.read(synth.frame(synth.Balloon(xdata=b"0501"), 1))
    assert long.airtime == pytest.approx(518 * 8 / 4800)
    b = synth.Balloon("911-2-00269", 47.6, 4.2, 18_000, 9.0, 7.0, 5.0)
    m20 = meteomodem.read(synth.meteomodem_frame(b, 1, "M20"))
    assert m20.airtime == pytest.approx((32 + 16 * 0x44) / 9600)  # 0.117 s
    d = dfm.read(synth.dfm_frames(synth.Balloon("637797"), 1)[0])
    assert d.airtime == 0.224

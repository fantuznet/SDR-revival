"""Aircraft read by helper processes: the same as by one alone, and nothing is left behind."""

import subprocess
import sys

import numpy as np
import pytest
from test_adsb import POSITIONS, signal

from sdrdsp import adsb, helpers

RATE = 2_400_000


@pytest.fixture(scope="module")
def blocks():
    iq = signal(POSITIONS, seconds=2, snr_db=12)
    return np.split(iq, 20)


def decode(blocks, using=None, each=None):
    docs, sky = [], adsb.Sky()

    def on_second(doc):
        docs.append(doc)
        if each:
            each()

    adsb.run(blocks, RATE, sky, on_second, lambda: 0.0, False, using)
    return docs, sky.messages


def test_helpers_read_the_same_in_the_same_order(blocks):
    alone = decode(blocks)
    assert alone[1] > 30 and len(alone[0]) == 3
    with helpers.Helpers(2) as two:
        assert decode(blocks, two) == alone
        processes = [*two._free, *two._busy]
        assert len(processes) == 2 and all(p.poll() is None for p in processes)
    assert all(p.returncode == 0 for p in processes)


def test_it_goes_on_alone_when_a_helper_ends(blocks, capfd):
    alone = decode(blocks)
    with helpers.Helpers(2) as two:
        docs, messages = decode(blocks, two, each=lambda: [p.kill() for p in two._free])
    assert messages == alone[1] and docs[-1] == alone[0][-1]
    assert "goes on with one core" in capfd.readouterr().err


def test_helpers_start_when_one_is_too_slow(blocks, monkeypatch):
    alone = decode(blocks)
    given, clock = [], iter(np.arange(0, 1e4, 0.07))  # each block takes 70 % of its time

    class Two(helpers.Helpers):
        def give(self, job):
            given.append(job)
            super().give(job)

    later = helpers.Later(lambda: Two(2))
    assert later.ready() is None
    monkeypatch.setattr(adsb, "PACE_S", 0.5)
    monkeypatch.setattr(adsb.time, "monotonic", lambda: next(clock))

    def slowly():
        for k, block in enumerate(blocks):
            if k == 8:  # asked for by now
                later._thread.join(20)
            yield block

    docs, sky = [], adsb.Sky()
    try:
        adsb.run(slowly(), RATE, sky, docs.append, lambda: 0.0, True, later=later)
    finally:
        later.close()
    assert len(given) == 12 and (docs, sky.messages) == alone and not later.ask()
    assert all(p.returncode == 0 for p in (*later._helpers._free, *later._helpers._busy))


def test_a_file_needs_no_helpers(blocks):
    later = helpers.Later(lambda: pytest.fail("nobody asked for it"))
    adsb.run(blocks, RATE, adsb.Sky(), lambda doc: None, lambda: 0.0, False, later=later)
    later.close()


def test_without_helpers_it_reads_alone(monkeypatch, capsys):
    monkeypatch.setattr(helpers.os, "cpu_count", lambda: 2)
    assert helpers.for_this_computer() is None
    monkeypatch.setattr(helpers.os, "cpu_count", lambda: 8)
    monkeypatch.setattr(helpers.sys, "executable", "no-such-python")
    assert helpers.for_this_computer() is None
    assert "reads on one core" in capsys.readouterr().err


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="counts threads in /proc")
def test_no_command_keeps_the_other_cores_busy():
    # NumPy's math library had a thread on every core, and each waited with its core busy.
    code = "import sdrdsp.__main__, numpy, os; print(len(os.listdir('/proc/self/task')))"
    env = {k: v for k, v in helpers.os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
    root = helpers.Path(helpers.__file__).parents[1]
    out = subprocess.run([sys.executable, "-c", code], cwd=root, env=env, capture_output=True)
    assert out.stdout.split() == [b"1"]


def test_helpers_end_with_the_process_that_started_them():
    code = (
        "import time; from sdrdsp import helpers; two = helpers.Helpers(2);"
        "print('ready', flush=True); time.sleep(60)"
    )
    root = str(helpers.Path(helpers.__file__).parents[1])
    pipes = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    first = subprocess.Popen([sys.executable, "-c", code], cwd=root, **pipes)
    assert first.stdout.readline().split() == [b"ready"]
    first.kill()  # it cannot tell them
    # The helpers have its error output too, so that ends when all of them did.
    first.communicate(timeout=20)

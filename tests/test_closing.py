"""Closing a radio: one thread alone waits for the flowgraph.

Found with a real RTL-SDR on Windows: 1 of 6 runs of `sdrdsp adsb` never ended and kept
the radio. Two threads waited for the same flowgraph there. The C++ library under GNU
Radio allows that on Linux; on Windows the second one can end up waiting for the end of
the process, which is itself.
"""

import signal
import sys
import threading
import time
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from sdrdsp import __main__ as main
from sdrdsp.inventions import live


class Flowgraph:
    """Stands in for gr.top_block: runs its last block in a thread until stop()."""

    def __init__(self, name=""):
        self.ended, self.waiting, self.together = threading.Event(), 0, 0
        self.sink = None
        Flowgraph.last = self

    def connect(self, *chain):
        self.sink = chain[-1]

    def start(self):
        self.stopped = threading.Event()
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        while not self.stopped.is_set():
            if self.sink is not None:
                self.sink.work([np.zeros(10, np.complex64)], None)
            time.sleep(0.001)
        self.ended.set()

    def stop(self):
        self.stopped.set()

    def wait(self):
        self.waiting += 1
        self.together = max(self.together, self.waiting)
        self.ended.wait()
        self.waiting -= 1


@pytest.fixture
def gnuradio(monkeypatch):
    block = type("Block", (), {"__init__": lambda self, *a, **k: None})
    package = ModuleType("gnuradio")
    package.gr = SimpleNamespace(top_block=Flowgraph, sync_block=block)
    monkeypatch.setitem(sys.modules, "gnuradio", package)
    monkeypatch.setitem(sys.modules, "sdrdsp.chains", SimpleNamespace(Channelizer=None))
    sources = SimpleNamespace(watch_losses=lambda *_a: None)
    monkeypatch.setitem(sys.modules, "sdrdsp.sources", sources)


@pytest.mark.parametrize("drop", [True, False])
def test_live_blocks_end_when_nobody_reads_on(gnuradio, drop):
    # drop=False: the flowgraph itself waits for a place in the full queue.
    source = SimpleNamespace(block="radio", sample_rate=100.0, center=1e8, description="a radio")
    blocks = live.iq_blocks(source, 1e8, None, 0.2, drop=drop)
    assert len(next(blocks)[0]) == 20
    time.sleep(0.1)  # the queue is full now
    closing = threading.Thread(target=blocks.close, daemon=True)
    closing.start()
    closing.join(5)
    assert not closing.is_alive() and Flowgraph.last.ended.is_set()
    assert Flowgraph.last.together == 1


def test_a_run_of_some_seconds_ends():
    handlers = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        main._run(tb := Flowgraph(), seconds=0.1)
    finally:
        for s, handler in handlers.items():
            signal.signal(s, handler)
    assert tb.ended.is_set() and tb.together == 1

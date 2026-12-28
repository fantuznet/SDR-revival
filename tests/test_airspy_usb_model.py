"""Executable design test for the proposed Airspy One bulk IN recovery.

Stock 4008185 uses one descriptor (airspy_m0/usb_endpoint.c, endpoint 0x81).
common/usb_queue.c spins on a failed completion and waits for a free slot
in usb_transfer_schedule_block. Model both sides of a bounded alternative.
Ticks and producer generations are synthetic. Block numbers must continue
across starts and identify callbacks even after buffer reuse. DMA ownership,
interrupt timing and the endpoint flush still need physical verification.
"""

from dataclasses import dataclass

import pytest

# libopencm3/include/libopencm3/lpc43xx/usb.h in the same revision.
ACTIVE, HALTED, BUFFER_ERROR, TRANSACTION_ERROR = 0x80, 0x40, 0x20, 0x08
ERRORS = HALTED | BUFFER_ERROR | TRANSACTION_ERROR
MASK = (1 << 32) - 1
TIMEOUT = 3


@dataclass
class BulkIn:
    pending: int | None = None  # generation, independent of the circular buffer offset
    last_seen: int = -1
    deadline: int | None = None
    stopped: bool = False
    restarting: int | None = None
    retried: bool = False
    gaps: int = 0
    skipped: int = 0

    def tick(self, now):
        if self.deadline is not None and now >= self.deadline:
            self.stopped = True  # keep any active descriptor until flush acknowledgement

    def offer(self, generation, now):
        self.tick(now)
        if self.stopped or generation <= self.last_seen:
            return False
        self.last_seen = generation
        if self.pending is not None or self.restarting is not None:
            self.skipped = (self.skipped + 1) & MASK
            return False
        self.pending = generation
        self.deadline = now + TIMEOUT
        return True

    def complete(self, generation, now, status=0, remaining=0):
        self.tick(now)
        if self.stopped or generation != self.pending or status & ACTIVE:
            return
        self.pending = self.deadline = None
        if status & ERRORS or remaining:
            # The host may already have a prefix. Never queue the same block again.
            self.gaps = (self.gaps + 1) & MASK
            if self.retried:
                self.stopped = True
            else:
                self.restarting = generation
                self.retried = True
                self.deadline = now + TIMEOUT
        else:
            self.retried = False

    def restart_result(self, generation, now, ok):
        self.tick(now)
        if self.restarting == generation and not self.stopped:
            self.restarting = None
            self.deadline = None
            self.stopped = not ok

    def cancel(self):
        self.stopped = True

    def start_after_flush(self):
        assert self.stopped
        self.pending = self.deadline = self.restarting = None
        self.stopped = self.retried = False


@pytest.mark.parametrize("status", [HALTED, BUFFER_ERROR, TRANSACTION_ERROR, ERRORS])
def test_active_transfer_keeps_ownership_even_with_error_flags(status):
    rx = BulkIn(skipped=MASK)
    assert rx.offer(0, 0)
    rx.complete(0, 1, status | ACTIVE)
    assert not rx.offer(1, 2)
    assert rx.pending == 0 and rx.skipped == 0 and rx.gaps == 0
    rx.complete(0, 2, status)
    assert rx.pending is None and rx.gaps == 1
    rx.complete(0, 2, status)  # duplicate interrupt
    assert rx.gaps == 1 and rx.restarting == 0


@pytest.mark.parametrize("status", [0, TRANSACTION_ERROR])
def test_partial_transfer_cannot_be_replayed_after_restart(status):
    rx = BulkIn(gaps=MASK)
    assert rx.offer(0, 0)
    rx.complete(0, 0, status, remaining=2)
    assert rx.gaps == 0 and rx.restarting == 0
    assert not rx.offer(1, 1)  # missed during recovery
    rx.restart_result(0, 1, True)
    assert not rx.offer(0, 1)  # host may already have a prefix
    assert not rx.offer(1, 1)
    assert rx.offer(2, 2)  # producer wraps to the first of two offsets
    rx.complete(0, 2, HALTED)  # stale interrupt against the reused offset
    assert rx.pending == 2
    rx.complete(2, 2)
    assert rx.pending is None and not rx.retried and not rx.stopped
    assert rx.gaps == 0 and rx.skipped == 1


@pytest.mark.parametrize("fault", ["no completion", "no restart reply", "restart refused", "again"])
def test_one_restart_budget_and_no_silent_resume(fault):
    rx = BulkIn()
    assert rx.offer(0, 0)
    if fault != "no completion":
        rx.complete(0, 0, HALTED)
        assert not rx.offer(1, 1)
        if fault == "restart refused":
            rx.restart_result(0, 1, False)
        elif fault == "again":
            rx.restart_result(0, 1, True)
            assert rx.offer(2, 1)
            rx.complete(2, 2, BUFFER_ERROR)
            assert rx.gaps == 2
    rx.tick(TIMEOUT)
    assert rx.stopped
    rx.restart_result(0, TIMEOUT + 1, True)
    assert not rx.offer(3, TIMEOUT + 1)


def test_cancel_requires_a_flush_before_reuse():
    rx = BulkIn()
    assert rx.offer(0, 0)
    rx.cancel()
    assert not rx.offer(1, 1) and rx.pending == 0
    rx.start_after_flush()
    assert rx.offer(2, 2)
    rx.complete(0, 2, BUFFER_ERROR)
    assert rx.pending == 2 and rx.gaps == 0
    rx.complete(2, 2)
    assert rx.pending is None


def test_late_restart_reply_after_cancel_cannot_resume_another_transfer():
    rx = BulkIn()
    assert rx.offer(0, 0)
    rx.complete(0, 0, HALTED)
    rx.cancel()
    rx.start_after_flush()
    assert rx.offer(1, 1)
    rx.complete(1, 1, BUFFER_ERROR)
    rx.restart_result(0, 1, True)
    assert not rx.offer(2, 2)
    rx.restart_result(1, 2, True)
    assert rx.offer(3, 2)

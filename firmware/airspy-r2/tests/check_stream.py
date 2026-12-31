# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise coordinated pauses in the 32 KiB ARM guests. No device or host I/O."""

import sys
from pathlib import Path

from check_ram import BLOCK, PIPE
from check_reset import (
    ANSWERED,
    ARMED,
    FAILED,
    READY,
    RECORD,
    STAGE,
    STREAM,
    Trial,
    interleave,
    reset_images,
    words,
)
from return_check import Rehearsal
from unicorn import UC_HOOK_MEM_WRITE


def complete(trial, ticket, token=0):
    m0 = trial.m0
    assert m0.call("finish", token, ticket)
    assert not m0.call("finish", token, ticket)
    m0.invoke(m0.vector(24))
    m0.invoke(m0.vector(24))
    assert not m0.call("finish", 0, ticket)


def callbacks(trial, epoch, count=16):
    # The coordinator confirms one final callback per host slot after
    # natural drain. Slot reuse within a stream is tested in test_host.c.
    m0, run = trial.m0, trial.run
    for i in range(count):
        tag = epoch * 16 + (i * 7) % 16
        assert not m0.call("returned", run, tag - 16)
        assert not m0.call("returned", run + 1, tag)
        assert m0.call("returned", run, tag)
        assert not m0.call("returned", run, tag)
        if i < 15:
            assert not m0.call("drain", run, epoch)


def disturbed(trial, packed):
    # Simulate a DMA cursor disagreement during a copy. Keep the previous
    # USB descriptor live throughout. Only the unstable draft should be lost.
    desc = trial.stage_frame(packed)
    m0, m4 = trial.m0, trial.m4
    size = 6144 if packed else BLOCK
    previous = bytes(trial.u.mem_read(STAGE, size))
    lli = m4.names["dma"] + 4

    def move(*_):
        trial.u.mem_write(lli, words(0))

    for n, offset in enumerate((0, 32, size // 2, size - 4) * 2):
        address = STAGE + (n + 1) % 4 * BLOCK
        before = bytes(m0.u.mem_read(desc, 32))
        hook = trial.u.hook_add(
            UC_HOOK_MEM_WRITE, move, begin=address + offset, end=address + offset
        )
        trial.capture(3 + n * 2, packed, n + 1)
        trial.u.hook_del(hook)
        assert trial.u.mem_read(PIPE + 84, 4) == words(n + 1)
        assert m0.call("poll") == STAGE + n % 4 * BLOCK
        assert m0.u.mem_read(desc, 32) == before
        clean = trial.capture(4 + n * 2, packed, n + 2)
        assert m0.u.mem_read(STAGE + n % 4 * BLOCK, size) == previous
        complete(trial, n)
        assert m0.call("poll") == address
        assert m0.u.mem_read(address, size) == clean
        # The sequence gap is visible even though the USB ticket is consecutive.
        assert trial.u.mem_read(PIPE + 36 + (n + 1) % 4 * 12, 4) == words(2 * n + 3)
        previous = clean
        for core in (m0, m4):
            assert core.call("progress")
    complete(trial, 8)
    assert trial.u.mem_read(PIPE, 16) == words(9, 9, 1, 1)
    assert trial.u.mem_read(PIPE + 76, 20) == words(17, 0, 8, 2, 0)


def pause_in_copy(trial, epoch, address, *, clock_loss=False):
    # Dispatch the other guest halfway through a real Thumb copy. An
    # already started DMA event must finish before M4 grants the freeze.
    events = []

    def interrupt(*_):
        events.append(address)
        if clock_loss:
            trial.u.mem_write(READY, words(2))
        else:
            assert trial.m0.call("pause", trial.run, epoch)
            assert not trial.m0.call("drain", trial.run, epoch)

    handle = trial.u.hook_add(UC_HOOK_MEM_WRITE, interrupt, begin=address, end=address)
    return handle, events


def cycles(trial, packed):
    m0, m4, run = trial.m0, trial.m4, trial.run
    desc = trial.stage_frame(packed)
    size = 6144 if packed else BLOCK
    held = bytes(trial.u.mem_read(STAGE, size))
    ticket, sample = 0, 3
    # Alternate format on every re-arm. Queue depths include a single live
    # transfer, a complete ring and wrap at nonzero indices.
    for epoch, depth in enumerate((4, 1, 3, 2, 4, 3, 1, 2), start=1):
        queued = [held]
        assert not m4.call("capture", sample % 2, 1 - packed)
        assert not m0.call("pause", run + 1, epoch)
        assert not m0.call("pause", run, epoch - 1)
        for i in range(1, depth):
            final = i == depth - 1
            if final:
                cut = STAGE + (ticket + i) % 4 * BLOCK + size // 2
                hook, events = pause_in_copy(trial, epoch, cut)
            queued.append(trial.capture(sample, packed, ticket + i + 1))
            sample += 1
            if final:
                trial.u.hook_del(hook)
                assert events == [cut]
        if depth == 1:
            assert m0.call("pause", run, epoch)
        assert not m0.call("pause", run, epoch)
        assert not m4.call("capture", 0, packed)
        assert not m0.call("drain", run, epoch)
        assert m4.call("freeze", run, epoch)
        assert not m4.call("resume", run, epoch - 1)
        assert trial.u.mem_read(m4.names["dma"] + 16, 4) == words(0)
        for data in queued:
            address = STAGE + ticket % 4 * BLOCK
            assert m0.call("poll") == address
            assert m0.u.mem_read(address, size) == data
            assert m0.u.mem_read(desc + 4, 4) == words(size << 16 | 0x8080)
            assert not m0.call("returned", run, epoch * 16)
            assert not m4.call("restart", run, epoch)
            if ticket:
                assert not m0.call("finish", 0, ticket - 1)
            complete(trial, ticket)
            ticket += 1
        assert trial.u.mem_read(PIPE, 8) == words(ticket, ticket)
        assert trial.u.mem_read(RECORD + 40, 8) == words(run, ticket)
        for core in (m0, m4):
            assert core.call("progress")
        callbacks(trial, epoch)
        assert not m0.call("drain", run, epoch)
        assert not m4.call("restart", run, epoch)
        # Last admissible scheduling boundary. Host confirmations do not
        # count as USB progress. Neither guest may fabricate a receipt.
        for _ in range(7):
            for core in (m0, m4):
                assert not core.call("progress")
        assert m0.call("drain", run, epoch)
        assert not m0.call("reopen", run, epoch)
        assert not m4.call("restart", run, epoch - 1)
        assert m4.call("restart", run, epoch)
        assert not m4.call("restart", run, epoch)
        assert not m4.call("capture", 0, packed)
        assert not m4.call("resume", run, epoch)
        assert not m0.call("ready")
        assert m0.call("reopen", run, epoch)
        assert not m0.call("reopen", run, epoch)
        assert not m4.call("capture", 0, packed)
        assert m4.call("resume", run, epoch)
        assert not m4.call("resume", run, epoch)
        for core in (m0, m4):
            assert not core.call("progress")
        packed = 1 - packed
        size = 6144 if packed else BLOCK
        for i in range(3):
            held = trial.capture(sample, packed, ticket + int(i == 2))
            sample += 1
            if i < 2:
                assert not m0.call("poll")
        address = STAGE + ticket % 4 * BLOCK
        assert m0.call("poll") == address
        assert m0.u.mem_read(address, size) == held
        assert trial.u.mem_read(PIPE + 28 + (ticket % 4) * 12, 12) == words(
            epoch + 1, size, ticket + 1
        )
        assert trial.u.mem_read(PIPE + 76, 20) == words(ticket + 1, 0, 0, 2 * (epoch + 1), 0)
    complete(trial, ticket)
    assert trial.u.mem_read(PIPE, 8) == words(ticket + 1, ticket + 1)
    for core in (m0, m4):
        assert core.call("progress")
    return ticket + 1


def stopped(trial, desc):
    # Supply late events to both CPUs. Even after clock return the failed
    # trial must leave the controller, held descriptor and payload alone.
    m0, m4, run = trial.m0, trial.m4, trial.run
    before = bytes(m0.u.mem_read(desc, 32)), trial.shared[1].raw
    count = bytes(trial.u.mem_read(PIPE, 8))
    assert not m0.call("progress")
    assert not m4.call("progress")
    assert not m0.call("progress")
    trial.expect(FAILED, FAILED)
    trial.u.mem_write(READY, words(3))
    assert not m0.call("drain", run, 1)
    assert not m4.call("restart", run, 1)
    assert not m0.call("reopen", run, 1)
    assert not m4.call("resume", run, 1)
    assert not m4.call("capture", 0, 0)
    m0.invoke(m0.vector(24))
    assert not m0.call("poll")
    assert trial.u.mem_read(m4.names["dma"] + 16, 4) == words(0)
    assert trial.u.mem_read(PIPE, 8) == count
    assert (m0.u.mem_read(desc, 32), trial.shared[1].raw) == before


def expire(trial, observer):
    for _ in range(7):
        assert not observer.call("progress")
        assert trial.u.mem_read(RECORD + 20, 8) == words(ARMED, ANSWERED)
    assert not observer.call("progress")
    assert trial.u.mem_read(RECORD + (20 if observer is trial.m4 else 24), 4) == words(FAILED)


def fault(trial, packed, cause):
    m0, m4, run = trial.m0, trial.m4, trial.run
    desc = trial.stage_frame(packed)
    dma = m4.names["dma"]
    if cause == "clock-copy":
        cut = STAGE + BLOCK + (3072 if packed else 4096)
        hook, events = pause_in_copy(trial, 1, cut, clock_loss=True)
        trial.capture(3, packed, 1)
        trial.u.hook_del(hook)
        assert events == [cut]
        return desc
    if cause == "pending":
        assert m4.call("capture", 1, packed)
    if cause in ("stale-stage", "stale-sequence"):
        trial.capture(3, packed, 2)
        if cause == "stale-stage":
            trial.u.mem_write(PIPE + 40, words(2))
        else:
            trial.u.mem_write(PIPE + 48, words(1))
    assert m0.call("pause", run, 1)
    if cause == "freeze-timeout":
        expire(trial, m0)
        assert not m4.call("freeze", run, 1)
        return desc
    if cause == "pending":
        assert not m4.call("freeze", run, 1)
        m4.invoke(m4.vector(18))
        assert trial.u.mem_read(PIPE, 4) == words(2)
    assert m4.call("freeze", run, 1)
    if cause in ("clock-freeze", "usb-freeze"):
        assert m0.call("finish", 0, 0)
        trial.u.mem_write(READY, words(2 if cause == "clock-freeze" else 1))
        m0.invoke(m0.vector(24))
        assert trial.u.mem_read(PIPE + 4, 4) == words(0)
        return desc
    if cause in ("pending", "usb-timeout"):
        expire(trial, m4)
        return desc
    if cause in ("short", "active", "halt", "buffer", "transaction"):
        token = {"short": 1 << 16, "active": 128, "halt": 64, "buffer": 32, "transaction": 8}
        complete(trial, 0, token[cause])
        assert trial.u.mem_read(PIPE + 4, 4) == words(0)
        return desc
    complete(trial, 0)
    if cause in ("stale-stage", "stale-sequence"):
        assert not m0.call("poll")
        assert trial.u.mem_read(PIPE, 8) == words(2, 1)
        return desc
    for core in (m0, m4):
        assert core.call("progress")
    if cause == "callback-timeout":
        callbacks(trial, 1, 15)
        expire(trial, m0)
        assert not m0.call("returned", run, 16 + (15 * 7) % 16)
        return desc
    callbacks(trial, 1)
    assert not m0.call("drain", run, 1)
    if cause in ("reactivated", "prime", "flush", "complete"):
        if cause == "reactivated":
            m0.u.mem_write(desc + 4, words(128))
        else:
            m0.u.mem_write(m0.names["USB0_ENDPT" + cause.upper()], words(1 << 17))
        assert not m0.call("drain", run, 1)
        return desc
    assert m0.call("drain", run, 1)
    if cause == "grant":
        trial.u.mem_write(STREAM + 12, words(1))
        assert not m4.call("restart", run, 1)
        expire(trial, m0)
        return desc
    bad = {
        "clock-restart": (READY, 2),
        "dma": (dma + 12, 1),
        "receipt": (RECORD + 44, 0),
        "ready": (PIPE + 16, 2),
        "armed": (PIPE + 20, 2),
        "priming": (PIPE + 24, 2),
    }
    if cause in bad:
        address, value = bad[cause]
        trial.u.mem_write(address, words(value))
        assert not m4.call("restart", run, 1)
        return desc
    assert m4.call("restart", run, 1)
    if cause == "reopen-timeout":
        expire(trial, m4)
    elif cause == "clock-reopen":
        trial.u.mem_write(READY, words(2))
        assert not m0.call("reopen", run, 1)
    else:
        assert m0.call("reopen", run, 1)
        if cause == "clock-resume":
            trial.u.mem_write(READY, words(2))
        elif cause == "peer-resume":
            trial.u.mem_write(RECORD + 24, words(FAILED))
        elif cause == "peer-enable":
            # M0 stops after the last profile check, just as DMA is enabled.
            def lose_peer(_cpu, _access, _address, _size, value, _arg):
                if value:
                    trial.u.mem_write(RECORD + 24, words(FAILED))

            trial.u.hook_add(UC_HOOK_MEM_WRITE, lose_peer, begin=dma + 16, end=dma + 16)
        else:
            assert cause == "resume-timeout"
            expire(trial, m0)
        assert not m4.call("resume", run, 1)
    return desc


def main():
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_stream.py ARM_SOURCE (assertions required)")
    images = reset_images(Path(sys.argv[1]).resolve())
    bench = Rehearsal()
    causes = (
        "clock-copy",
        "freeze-timeout",
        "pending",
        "clock-freeze",
        "usb-freeze",
        "usb-timeout",
        "short",
        "active",
        "halt",
        "buffer",
        "transaction",
        "stale-stage",
        "stale-sequence",
        "callback-timeout",
        "reactivated",
        "prime",
        "flush",
        "complete",
        "grant",
        "clock-restart",
        "dma",
        "receipt",
        "ready",
        "armed",
        "priming",
        "reopen-timeout",
        "clock-reopen",
        "clock-resume",
        "peer-resume",
        "peer-enable",
        "resume-timeout",
    )
    run, total = 5000, 0
    for packed in (0, 1):
        run += 1
        trial = Trial(images, bench, run)
        interleave(trial, (17, 17), packed)
        disturbed(trial, packed)
        bench = trial.interrupted_return()
        for cause in (None, *causes):
            run += 1
            trial = Trial(images, bench, run)
            interleave(trial, (17, 17), packed)
            if cause:
                desc = fault(trial, packed, cause)
                stopped(trial, desc)
            else:
                total += cycles(trial, packed)
            bench = trial.interrupted_return()
    print(
        f"32 KiB: 16 controlled restarts, {total} blocks in order, "
        f"16 isolated draft drops, {2 * len(causes)} fault stops and simulated cold returns."
    )


if __name__ == "__main__":
    main()

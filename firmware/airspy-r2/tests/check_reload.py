# SPDX-License-Identifier: GPL-3.0-or-later
"""Fault injection between volatile R2 loads. No ROM, transport or device."""

import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from check_handoff import Handoff, reject
from check_ram import ADC, BLOCK, M4, PIPE, RX, state_base
from check_reset import RECORD, STAGE, STREAM, Trial, advance, reset_images, words
from return_check import Rehearsal, simulated_after, simulated_return
from unicorn import UC_ERR_FETCH_UNMAPPED, UC_PROT_EXEC, UcError


def refuse_return(trial):
    bench, run = trial.bench, trial.run
    saved = bench.checkpoint
    after = simulated_after(run)
    reject(bench.observe, after[0])
    reject(bench.complete, after)
    reject(bench.begin, run + 1, simulated_return(run + 1)[0])
    assert bench.checkpoint is saved


def retired(pair):
    # Retain the pre-unload references. None can execute, grant access,
    # dispatch a stale event or recreate a shadow mapping.
    trial = pair.trial
    reject(Handoff, trial)
    reject(pair.load)
    reject(trial.capture, 0, 0, 0)
    for core, alias in zip(pair.cores, pair.shadows, strict=True):
        reject(core.vector, 1)
        reject(core.invoke, core.names["lab_irq"] | 1)
        reject(core.call, "progress")
        reject(advance, core, None, "park", 1)
        reject(alias.select, trial.run, core.base, alias.page)
        assert not list(core.u.mem_regions())
        try:
            core.u.emu_start(core.names["lab_irq"] | 1, core.stop, count=1)
        except UcError as exc:
            assert exc.errno == UC_ERR_FETCH_UNMAPPED
        else:
            raise AssertionError("executed an old translated block after unloading")


def dirty_capture(pair, packed):
    trial = pair.trial
    pair.load()
    desc = trial.stage_frame(packed)
    for i in range(3, 6):
        trial.capture(i, packed, i - 1)
    # Both interrupts pending, all four slots occupied, no USB retirement.
    assert trial.m4.call("capture", 0, packed)
    assert trial.m0.call("finish", 0, 0)
    assert trial.u.mem_read(PIPE, 8) == words(4, 0)
    assert trial.m0.u.mem_read(desc + 4, 4) != words(0)
    return desc


def carryover(images, bench, run, packed):
    trial = Trial(images, bench, run)
    pair = Handoff(trial)
    dirty_capture(pair, packed)
    # Retain only the bounded volatile regions, never the independent
    # boot evidence, a stock image, CPU contexts or the old vector source.
    snapshots = []
    for index, core in enumerate(pair.cores):
        areas = [(state_base(core.base), 4096), ((core.sp & ~4095) + 128, 4096 - 160)]
        if core.base == M4:
            areas += [(ADC, 2 * BLOCK), (STAGE, 4 * BLOCK), (PIPE, RECORD - PIPE)]
        for address, length in areas:
            snapshots.append((index, address, bytes(core.u.mem_read(address, length))))
    assert sum(len(data) for _, _, data in snapshots) < 65536
    banks = tuple(bank.raw for bank in trial.shared)
    refuse_return(trial)
    trial.unload()
    assert tuple(bank.raw for bank in trial.shared) == banks
    retired(pair)

    # A bad stock sector or a changed calibration remains a separate
    # recovery hold even if all guest pages are gone.
    after = simulated_after(run)
    field = "sector" if packed else "calibration"
    original = getattr(after[0].snapshot, field)
    damaged = original[:-1] + bytes([original[-1] ^ 1])
    read = replace(after[0].snapshot, **{field: damaged})
    bad = replace(after[0], snapshot=read)
    if packed:
        reject(bench.observe, bad)
    else:
        reject(bench.complete, (bad, *after[1:]))
    reject(bench.complete, after)
    reject(bench.observe, after[0])
    reject(bench.begin, run + 1, simulated_return(run + 1)[0])
    epoch = bench.reserve_recheck()
    reject(bench.finish_recheck, epoch, after)
    next_id = bench.reserve_recheck()
    assert next_id == run + 2
    bench.finish_recheck(next_id, simulated_after(next_id))
    reject(bench.begin, next_id, simulated_return(next_id)[0])

    fresh = Trial(images, bench, next_id + 1)
    loaded = Handoff(fresh)
    for index, address, data in snapshots:
        loaded.cores[index].u.mem_write(address, data)
    for core in loaded.cores:
        core.u.mem_write(core.base, b"\x55" * 0x3000)
    loaded.load()
    retired(pair)
    assert fresh.u.mem_read(STAGE, 4 * BLOCK) == bytes(4 * BLOCK)
    # A late IRQ on either new core cannot consume old pending work.
    fresh.m0.invoke(fresh.m0.vector(24))
    fresh.m4.invoke(fresh.m4.vector(18))
    assert fresh.u.mem_read(PIPE, 16) == words(0, 0, 1, 1)
    assert fresh.u.mem_read(RECORD + 40, 8) == bytes(8)
    assert not fresh.m0.call("poll")
    fresh.stage_frame(1 - packed)
    assert fresh.m0.call("finish", 0, 0)
    fresh.m0.invoke(fresh.m0.vector(24))
    assert fresh.u.mem_read(RECORD + 40, 8) == words(fresh.run, 1)
    fresh.cold_return()


def partial_copy(pair, index, seed, final):
    # A write returns normally after copying only a prefix. The destination
    # initially contains exactly the right data from an earlier session.
    core = pair.cores[index]
    target = core.names["data_seed"] if seed else core.base
    write = core.u.mem_write
    seen = 0

    def truncated(address, data):
        nonlocal seen
        if address == target:
            seen += 1
            if seen == (2 if final else 1):
                data = data[: len(data) // 2]
        write(address, data)

    with patch.object(core.u, "mem_write", truncated):
        reject(pair.stage, pair.parts)
    assert seen == (2 if final else 1)
    reject(pair.offer)
    reject(Handoff, pair.trial)
    assert all(not c.initialized for c in pair.cores)
    pair.trial.cold_return()


def cut_grant(pair, index, final, *, fail_revoke=False):
    pair.stage(pair.parts)
    if index or final:
        pair.offer()
    core = pair.cores[index]
    change = core.u.mem_protect
    failed = False

    def grant(address, size, flags):
        nonlocal failed
        if fail_revoke and flags != RX and not failed:
            failed = True
            raise InterruptedError("temporary revoke failed")
        change(address, size, flags)
        if not fail_revoke and flags == RX and core.initialized == final:
            raise InterruptedError("grant acknowledgement lost")

    with patch.object(core.u, "mem_protect", grant):
        try:
            if index or final:
                pair.accept()
            else:
                pair.offer()
        except InterruptedError:
            pass
        else:
            raise AssertionError("missed grant failure")
    if fail_revoke:
        assert failed and pair.trial.unloaded()
    assert not any(flags & UC_PROT_EXEC for c in pair.cores for _, _, flags in c.u.mem_regions())
    pair.trial.unload()
    retired(pair)
    pair.trial.cold_return()


def failed_revoke(trial, index, *, streaming):
    core = (trial.m4, trial.m0)[index]
    if streaming:
        pair = Handoff(trial)
        dirty_capture(pair, index)
    before = tuple(bank.raw for bank in trial.shared)
    with patch.object(core.u, "mem_protect", side_effect=InterruptedError("revoke failed")):
        try:
            if streaming:
                trial.unload()
            else:
                Handoff(trial)
        except InterruptedError:
            pass
        else:
            raise AssertionError("ignored a failed revoke")
    for guest in (trial.m4, trial.m0):
        assert not any(flags & UC_PROT_EXEC for _, _, flags in guest.u.mem_regions())
        reject(guest.vector, 1)
    assert not trial.unloaded()
    refuse_return(trial)
    trial.unload()
    assert trial.unloaded()
    assert tuple(bank.raw for bank in trial.shared) == before
    trial.cold_return()


def cut_detach(pair, cut, packed, *, lost_observer=False):
    trial = pair.trial
    inventory = trial.bench.inventory
    dirty_capture(pair, packed)
    saved = trial.bench.checkpoint
    before = tuple(bank.raw for bank in trial.shared)
    steps = 0

    def interrupt(unmap):
        def call(start, size):
            nonlocal steps
            unmap(start, size)
            steps += 1
            if steps == cut:
                raise InterruptedError("lost detach acknowledgement")

        return call

    m4, m0 = (c.u for c in pair.cores)
    with (
        patch.object(m4, "mem_unmap", interrupt(m4.mem_unmap)),
        patch.object(m0, "mem_unmap", interrupt(m0.mem_unmap)),
    ):
        try:
            trial.unload()
        except InterruptedError:
            assert cut == steps and not trial.unloaded()
        else:
            assert cut is None
            trial.cold_return()
            return steps
    assert trial.bench.checkpoint is saved
    assert tuple(bank.raw for bank in trial.shared) == before
    for core in pair.cores:
        assert not any(flags & UC_PROT_EXEC for _, _, flags in core.u.mem_regions())
        reject(core.call, "progress")
        reject(core.vector, 1)
    refuse_return(trial)
    if lost_observer:
        # The supervisor has no checkpoint from the missing observer.
        old = trial.bench
        trial.bench = inventory.takeover()
        reject(old.reopen, saved)
        reject(trial.bench.reserve_recheck)
    else:
        trial.bench = trial.bench.reopen(saved)
    refuse_return(trial)
    trial.unload()
    assert trial.unloaded()
    assert tuple(bank.raw for bank in trial.shared) == before
    retired(pair)
    if lost_observer:
        refuse_return(trial)
        epoch = trial.bench.reserve_recheck()
        assert epoch == trial.run + 1
        trial.bench.finish_recheck(epoch, simulated_after(epoch))
        reject(inventory.takeover)
    else:
        trial.cold_return()
    return steps


def exercise(images):
    bench = Rehearsal()
    run = 6000
    for packed in (0, 1):
        carryover(images, bench, run, packed)
        run += 4

    def fresh():
        nonlocal run
        trial = Trial(images, bench, run)
        run += 1
        return Handoff(trial)

    for index in (0, 1):
        for streaming in (False, True):
            failed_revoke(Trial(images, bench, run), index, streaming=streaming)
            run += 1
        for seed in (True, False):
            for final in (True, False):
                partial_copy(fresh(), index, seed, final)
        for final in (True, False):
            cut_grant(fresh(), index, final)
        cut_grant(fresh(), index, False, fail_revoke=True)

    # Reject nonzero completion/handshake state even for a valid run and
    # profile. These words are evidence, independent of the dirty BSS.
    for offset in range(RECORD + 20, STREAM + 20, 4):
        pair = fresh()
        pair.trial.u.mem_write(offset, words(1))
        reject(pair.load)
        assert pair.trial.unloaded()
        pair.trial.cold_return()

    # Observer replacement after both grants but before resuming M4.
    pair = fresh()
    pair.stage(pair.parts)
    pair.offer()
    pair.accept()
    trial = pair.trial
    bench = trial.bench = bench.reopen(bench.checkpoint)
    for core in pair.cores:
        reject(advance, core, None, "park", 1)
        reject(core.call, "progress")
    refuse_return(trial)
    trial.cold_return()
    retired(pair)

    steps = cut_detach(fresh(), None, 0)
    assert 1 < steps <= 32
    for cut in range(1, steps + 1):
        for packed in (0, 1):
            for lost in (False, True):
                pair = fresh()
                cut_detach(pair, cut, packed, lost_observer=lost)
                bench = pair.trial.bench
                run += int(lost)  # The independent recheck consumed that ID.
    print(
        f"R2 unload: {steps * 4} interrupted detaches, partial loads and dirty SRAM replay passed."
    )


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) != 2:
        raise SystemExit("usage: python3 tests/check_reload.py ARM_SOURCE (assertions required)")
    exercise(reset_images(Path(sys.argv[1]).resolve()))

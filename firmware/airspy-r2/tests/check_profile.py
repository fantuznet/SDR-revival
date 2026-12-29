# SPDX-License-Identifier: GPL-3.0-or-later
"""A single fixed SRAM fixture for the 32 KiB reset test. No real radio profiles."""

from struct import pack

ADDRESS = 0x20001D00


def profile(run):
    import maintenance

    if type(run) is not int or not 1 <= run <= 0xFFFFFFFF:
        raise ValueError("expected a nonzero test run ID")
    board = maintenance.BENCH
    fields = board.serial, board.board, board.revision, board.layout, board.protocol
    identity = b"".join(field.encode("ascii") + b"\0" for field in fields)
    data = pack("<4I", run, 25_000_000, 0, 0) + maintenance.CALIBRATION + identity
    assert len(data) == 83
    return data


def exercise(images, Trial, bench):
    from check_reset import ANSWERED, FAILED, M0, M4, OFFERED, execute

    # Flip a bit in every byte once. Rotate the point of corruption across
    # initial reset, peer acknowledgement and the last check before arm.
    for i in range(len(profile(3000))):
        trial = Trial(images, bench, 3000 + i)
        at = i % 3
        if at:
            trial.offer()
        if at == 2:
            # Give M4 a valid second reply before altering the profile.
            # Otherwise a peer timeout alone could explain the refusal.
            trial.accept()
            execute(trial.m4, None, "confirm")
            execute(trial.m0, None)
            trial.expect(OFFERED, ANSWERED)
        value = trial.u.mem_read(ADDRESS + i, 1)[0]
        trial.u.mem_write(ADDRESS + i, bytes([value ^ 1]))
        if at == 0:
            execute(trial.m4, M4)
            trial.expect(FAILED, 0)
            assert not trial.m4.initialized
        elif at == 1:
            execute(trial.m0, M0)
            trial.expect(OFFERED, FAILED)
            assert not trial.m0.initialized
        else:
            execute(trial.m4, None)
            trial.expect(FAILED, ANSWERED)
            assert not any(trial.u.mem_read(trial.m4.names["dma"] + 16, 4))
        trial.cold_return()

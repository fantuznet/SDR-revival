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

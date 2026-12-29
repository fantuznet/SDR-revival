# SPDX-License-Identifier: GPL-3.0-or-later
"""In-memory rehearsal for #541. All three sectors are deliberately nonbootable.

The trust anchor, independent recovery channel and durable operator records
are assumptions of this model. Neither the preview nor a real radio provides
these interfaces. No transport, file access, clock changes or automatic retry.
"""

from dataclasses import dataclass, replace
from hashlib import sha256
from struct import pack

SECTOR = 65536
PAGE = 256
STOCK, LAB, NEWER = range(3)
HEADER = b"FAKE:R2:B1:"
# Reviewed test fixture pins, independent of any digest offered by a caller.
PINS = (
    "a4ac4a998f746f82fb4b0b72fe6d9a2217afb0f8350ac7f94164a8b0c471ecf7",
    "b09ee2e6a6a0afba94553ff4025f0a8f96c23fa4052cd9443b89263ada65a2df",
    "83fd14f2886e7055420308252e5d31fecd267b0193bae5cfb23c2e1e5edd6b5e",
)
IMAGES = tuple(
    HEADER + bytes([n]) + (bytes(j ^ n for j in range(PAGE)) * (SECTOR // PAGE))[len(HEADER) + 1 :]
    for n in range(len(PINS))
)
CALIBRATION = pack("<IIi", 0xCA1B0001, 1700000000, -23)
BEFORE = ("inspect", "backup", "arm")
PAGES = tuple(f"page-{i}-{part}" for i in range(SECTOR // PAGE) for part in ("half", "done"))
STAGES = (*BEFORE, "erase-half", "erase-done", *PAGES, "readback", "boot", "identify", "ack")
FAULTS = ("backup", "clock", "header", "payload", "calibration", "swap", "lost")


@dataclass(frozen=True)
class Identity:
    serial: str = "SIMULATED-R2"
    board: str = "R2"
    revision: str = "simulated-A"
    layout: str = "B1"
    protocol: str = "simulated-maintenance-1"


BENCH = Identity()  # Independent record of one specific board, never the shared NOS label.


@dataclass(frozen=True)
class Backup:
    identity: Identity
    sector: bytes
    calibration: bytes


def check_sector(data, version):
    if type(version) is not int or not 0 <= version < len(PINS):
        raise ValueError("unknown release")
    if type(data) is not bytes or len(data) != SECTOR:
        raise ValueError("need exactly one immutable 64 KiB sector")
    if not data.startswith(HEADER + bytes([version])):
        raise ValueError("wrong boot layout or release header")
    if sha256(data).hexdigest() != PINS[version]:
        raise ValueError("sector differs from the independent pin")


class Interrupted(Exception):
    """The operator must reassess the receiver before any further action."""


class Rehearsal:
    def __init__(self):
        self.identity = BENCH
        self.sector = IMAGES[STOCK]
        self.calibration = CALIBRATION
        self.source = "crystal"
        self.clkin = False
        self.powered = self.usb = True
        self.backup = None
        self.running = self.highest = STOCK
        self.pending = False
        self.attempts = 0

    def _check_board(self, offline):
        if self.identity != BENCH:
            raise ValueError("serial, board, revision, layout or maintenance protocol mismatch")
        if self.source != "crystal" or self.clkin is not False:
            raise ValueError("internal crystal and absent CLKIN required")
        if type(self.calibration) is not bytes or self.calibration != CALIBRATION:
            raise ValueError("separate calibration changed")
        if not self.powered or (not offline and not self.usb):
            raise ValueError("receiver unavailable")

    def inspect(self, version, image, *, offline=False):
        """Read-only eligibility check. A return to stock always uses the original backup."""
        if type(offline) is not bool or offline != self.pending:
            raise ValueError("only explicit offline recovery can clear an uncertain operation")
        self._check_board(offline)
        check_sector(image, version)
        if type(self.sector) is not bytes or len(self.sector) != SECTOR:
            raise ValueError("unknown flash geometry")
        if not offline:
            check_sector(self.sector, self.running)
        if self.backup is None:
            if offline or self.running != STOCK:
                raise ValueError("original stock backup missing")
        else:
            saved = self.backup
            if type(saved) is not Backup:
                raise ValueError("invalid backup record")
            check_sector(saved.sector, STOCK)
            if (
                saved.identity != self.identity
                or type(saved.calibration) is not bytes
                or saved.calibration != self.calibration
            ):
                raise ValueError("backup is for a different radio or calibration")
        if version == STOCK:
            if not offline and self.running == STOCK:
                raise ValueError("already on stock")
        elif offline or version <= self.highest:
            raise ValueError("offline lab installation or stale release")

    def run(self, version, image, *, approve=False, offline=False, cut=None, damage=None):
        """Request one transition. A cut is a (power or usb, stage) pair."""
        if approve is not True:
            raise ValueError("explicit approval required")
        if cut is not None and (
            type(cut) is not tuple
            or len(cut) != 2
            or cut[0] not in ("power", "usb")
            or cut[1] not in STAGES
            or (offline and cut[0] == "usb")
        ):
            raise ValueError("invalid interruption")
        if damage is not None and (
            damage not in FAULTS or (offline and damage == "lost") or cut is not None
        ):
            raise ValueError("unknown simulated fault")

        def checkpoint(stage):
            if cut and cut[1] == stage:
                self.usb = False
                if cut[0] == "power":
                    self.powered = False
                raise Interrupted(cut)

        self.inspect(version, image, offline=offline)
        checkpoint("inspect")
        saved = self.backup or Backup(self.identity, self.sector, self.calibration)
        second_read = bytes(SECTOR) if damage == "backup" else saved.sector
        check_sector(second_read, STOCK)
        if not offline and self.running == STOCK and second_read != self.sector:
            raise ValueError("stock sector reads disagree")
        self.backup = saved
        checkpoint("backup")
        if damage == "clock":
            self.clkin = True
        self.inspect(version, image, offline=offline)
        checkpoint("arm")
        expected = self.backup.sector if version == STOCK else image
        # Preserve the operator's uncertainty marker across power loss and USB loss.
        self.pending = True
        self.attempts += 1
        self.highest = max(self.highest, version)
        flash = bytearray(self.sector)
        try:
            flash[: SECTOR // 2] = b"\xff" * (SECTOR // 2)
            checkpoint("erase-half")
            flash[:] = b"\xff" * SECTOR
            checkpoint("erase-done")
            for step, start in zip(PAGES, range(0, SECTOR, PAGE // 2), strict=True):
                end = start + PAGE // 2
                flash[start:end] = expected[start:end]
                checkpoint(step)
            if damage in ("header", "payload"):
                flash[0 if damage == "header" else -1] ^= 1
        finally:
            self.sector = bytes(flash)

        checkpoint("readback")
        check_sector(self.sector, version)
        self.usb = False
        checkpoint("boot")
        self.running = self.sector[len(HEADER)]
        self.usb = not offline and damage != "lost"
        if damage == "swap":
            self.identity = replace(BENCH, serial="OTHER")
        if damage == "calibration":
            self.calibration = bytes(12)
        checkpoint("identify")
        self._check_board(offline)
        check_sector(self.sector, self.running)
        checkpoint("ack")
        self.pending = False

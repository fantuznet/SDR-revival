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
    "176fdef07c964915c17317b6d5b0d7748ce79f36aa3186b09e2ee9a84273741a",
    "18c8d513d395636f7e649dab9e310ff9c359b63cba8d671277c199da9581e424",
    "5b92e2e7a5cbad8a49871f6a21f2d1fdb02d92a63bd8eac0e1d08e7a4a4793e6",
)


def _fixture(version):
    # Tag every page, including the header page, with its index in the last byte.
    header = HEADER + bytes([version])
    pattern = bytes(j ^ version for j in range(PAGE - 1))
    data = b"".join(pattern + bytes([i]) for i in range(SECTOR // PAGE))
    return header + data[len(header) :]


IMAGES = tuple(_fixture(n) for n in range(len(PINS)))
CALIBRATION = pack("<IIi", 0xCA1B0001, 1700000000, -23)
BEFORE = ("inspect", "backup", "arm")
PAGES = tuple(f"page-{i}-{part}" for i in range(SECTOR // PAGE) for part in ("half", "done"))
STAGES = (*BEFORE, "erase-half", "erase-done", *PAGES, "readback", "boot", "identify", "ack")
FAULTS = ("backup", "clock", "header", "payload", "pages", "calibration", "swap", "lost", "stale")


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


@dataclass(frozen=True)
class RecoveryRecord:
    """One bounded operator record, stored separately from the simulated receiver."""

    backup: Backup
    attempts: int
    highest: int
    pending: bool
    awaiting_usb: bool
    verified_boot: int | None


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
        self.awaiting_usb = False
        self.attempts = 0
        self.journal = None

    def _record(self):
        return RecoveryRecord(
            self.backup,
            self.attempts,
            self.highest,
            self.pending,
            self.awaiting_usb,
            None if self.pending else self.running,
        )

    def _validate_record(self, record):
        if (
            type(record) is not RecoveryRecord
            or type(record.attempts) is not int
            or record.attempts < 1
            or type(record.highest) is not int
            or record.highest not in (LAB, NEWER)
            or type(record.pending) is not bool
            or type(record.awaiting_usb) is not bool
            or (record.awaiting_usb and not record.pending)
            or (record.pending and record.verified_boot is not None)
            or (not record.pending and type(record.verified_boot) is not int)
            # Only stock can run below the highest attempted release. A
            # restore needs a previous attempt, even before USB confirmation.
            or record.verified_boot not in (None, STOCK, record.highest)
            or (record.attempts == 1 and (record.awaiting_usb or record.verified_boot == STOCK))
            # LAB is the first possible upgrade. NEWER can be installed
            # directly or after LAB, including after a return to stock.
            or (record.verified_boot == LAB and record.attempts != 1)
        ):
            raise ValueError("missing, inconsistent or stale recovery record")
        self._check_backup(record.backup)

    def _check_record(self, record):
        # This assumes an independently retained, atomically committed latest
        # record. Validate both sides before comparing (True == 1 in Python).
        self._validate_record(self.journal)
        self._validate_record(record)
        if record != self.journal:
            raise ValueError("inconsistent or stale recovery record")

    def reopen(self, record):
        """Recreate the operator after a crash, without touching the receiver."""
        self._check_record(record)
        session = Rehearsal()
        # Simulated observations survive independently of the lost process.
        # Never substitute the defaults of a fresh, healthy bench receiver.
        session.identity, session.sector = self.identity, self.sector
        session.calibration, session.running = self.calibration, self.running
        session.source, session.clkin = self.source, self.clkin
        session.powered, session.usb = self.powered, self.usb
        session.journal = record
        session.backup = record.backup
        session.attempts, session.highest = record.attempts, record.highest
        session.pending, session.awaiting_usb = record.pending, record.awaiting_usb
        if not session.pending:
            session._verify_boot(record.verified_boot)
        return session

    def _check_backup(self, saved):
        if type(saved) is not Backup:
            raise ValueError("invalid backup record")
        check_sector(saved.sector, STOCK)
        if (
            type(saved.identity) is not Identity
            or saved.identity != BENCH
            or type(self.identity) is not Identity
            or saved.identity != self.identity
            or type(saved.calibration) is not bytes
            or saved.calibration != CALIBRATION
            or type(self.calibration) is not bytes
            or saved.calibration != self.calibration
        ):
            raise ValueError("backup is for a different radio or calibration")

    def _check_board(self, offline):
        if self.identity != BENCH:
            raise ValueError("serial, board, revision, layout or maintenance protocol mismatch")
        if self.source != "crystal" or self.clkin is not False:
            raise ValueError("internal crystal and absent CLKIN required")
        if type(self.calibration) is not bytes or self.calibration != CALIBRATION:
            raise ValueError("separate calibration changed")
        if self.powered is not True or (not offline and self.usb is not True):
            raise ValueError("receiver unavailable")

    def _read_sector(self):
        return memoryview(self.sector).tobytes()

    def _verify_boot(self, expected):
        self._check_board(offline=False)
        if type(self.running) is not int or self.running != expected:
            raise ValueError("running release differs from the requested release")
        check_sector(self.sector, expected)

    def confirm_recovery(self):
        """Only observe the re-enumerated receiver. Never repeat a write."""
        if not self.awaiting_usb:
            raise ValueError("no verified offline recovery to confirm")
        self._check_record(self._record())
        self._verify_boot(STOCK)
        self.pending = self.awaiting_usb = False
        self.journal = self._record()

    def inspect(self, version, image, *, offline=False):
        """Read-only eligibility check. A return to stock always uses the original backup."""
        if self.awaiting_usb:
            raise ValueError("confirm the recovered receiver over USB before another operation")
        if type(offline) is not bool or offline != self.pending:
            raise ValueError("an uncertain operation requires explicit offline recovery")
        self._check_board(offline)
        check_sector(image, version)
        if type(self.sector) is not bytes or len(self.sector) != SECTOR:
            raise ValueError("unknown flash geometry")
        if not offline:
            check_sector(self.sector, self.running)
        if self.journal is not None or self.pending or self.attempts:
            self._check_record(self._record())
        elif offline or self.running != STOCK or self.highest != STOCK:
            raise ValueError("only a fresh stock session can start without a recovery record")
        elif self.backup is not None:
            self._check_backup(self.backup)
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
            damage not in FAULTS
            or (offline and damage in ("lost", "stale"))
            or (damage == "backup" and self.backup is not None)
            or cut is not None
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
        if self.backup is None:
            saved = Backup(self.identity, self._read_sector(), self.calibration)
            second_read = self._read_sector()
            if damage == "backup":
                second_read = second_read[:-1] + bytes([second_read[-1] ^ 1])
            if second_read != saved.sector:
                raise ValueError("stock sector reads disagree")
            check_sector(saved.sector, STOCK)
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
        self.journal = self._record()  # Commit uncertainty before the first erase.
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
            if damage == "pages":
                flash[PAGE : 3 * PAGE] = flash[2 * PAGE : 3 * PAGE] + flash[PAGE : 2 * PAGE]
        finally:
            self.sector = bytes(flash)

        checkpoint("readback")
        check_sector(self.sector, version)
        self.usb = False
        checkpoint("boot")
        self.usb = not offline and damage != "lost"
        if not self.usb:
            self.running = None
        elif damage != "stale":
            self.running = version
        if damage == "swap":
            self.identity = replace(BENCH, serial="OTHER")
        if damage == "calibration":
            self.calibration = bytes(12)
        checkpoint("identify")
        if offline:
            self._check_board(offline=True)
            # Remember verified stock before the final acknowledgement.
            # Losing that acknowledgement must not force another erase.
            self.awaiting_usb = True
            self.journal = self._record()
        else:
            self._verify_boot(version)
        checkpoint("ack")
        # An offline readback cannot establish that normal USB recovered.
        self.pending = offline
        self.journal = self._record()

# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only replay of a cold return from a volatile R2 trial on a simulated spare.

The independent reader, power observations, new run ID and sample source are
assumptions of the simulator. They have no counterparts here on real hardware.
Only the deliberately nonbootable maintenance fixture can pass this check.
"""

from dataclasses import dataclass, field, fields
from struct import pack

import maintenance as m

PHASES = ("before", "independent", "off", "cold", "receive")


@dataclass(frozen=True)
class Readback(m.Backup):
    """A pinned fixture read with the simulated reader's independent receipt."""

    reader: str
    receipt: int


@dataclass(frozen=True, slots=True)
class Observation:
    run_id: int
    phase: str
    powered: bool
    usb: bool
    running: int | None
    receipt: int
    snapshot: Readback | None = field(repr=False)
    samples: bytes = field(default=b"", repr=False)


def _check_id(run_id):
    if type(run_id) is not int or not 1 <= run_id <= 0xFFFFFFFF:
        raise ValueError("expected a fresh, nonzero ARM run ID")


# Repeated markers cover the payload as well as the two block headers.
# Each pair of counter samples identifies its position inside a block.
_PAIRS = tuple(pack("<2H", i, 4095 - i) for i in range(512))


def _capture(run_id, boot):
    def block(n):
        tag = pack("<6H", *run_id.to_bytes(4, "little"), boot, n)
        return b"".join(tag + pair for pair in _PAIRS)

    return block(0) + block(1)


def simulated_return(run_id):
    """Generate five test observations. Receipts model order, not authentication."""
    _check_id(run_id)
    first = run_id << 3
    stock = Readback(m.BENCH, m.IMAGES[m.STOCK], m.CALIBRATION, "usb", first)
    before = Observation(run_id, "before", True, True, m.STOCK, first, stock, _capture(run_id, 0))
    return (before, *simulated_after(run_id))


def simulated_after(run_id):
    """Four fresh simulated observations. Never generate a replacement baseline."""
    _check_id(run_id)
    first = run_id << 3

    def read(index, reader="usb"):
        return Readback(m.BENCH, m.IMAGES[m.STOCK], m.CALIBRATION, reader, first + index)

    return (
        Observation(run_id, "independent", True, False, None, first + 1, read(1, "external")),
        Observation(run_id, "off", False, False, None, first + 2, None),
        Observation(run_id, "cold", True, True, m.STOCK, first + 3, read(3)),
        Observation(
            run_id, "receive", True, True, m.STOCK, first + 4, read(4), _capture(run_id, 1)
        ),
    )


def _check_stock(snapshot, reader, receipt):
    if (
        type(snapshot) is not Readback
        or type(snapshot.identity) is not m.Identity
        or type(snapshot.reader) is not str
        or snapshot.reader != reader
        or type(snapshot.receipt) is not int
        or snapshot.receipt != receipt
    ):
        raise ValueError("missing or stale independent readback")
    for item in fields(m.Identity):
        value = getattr(snapshot.identity, item.name)
        if type(value) is not str or value != getattr(m.BENCH, item.name):
            raise ValueError("receiver identity differs from the simulated spare")
    m.check_sector(snapshot.sector, m.STOCK)
    if type(snapshot.calibration) is not bytes or snapshot.calibration != m.CALIBRATION:
        raise ValueError("the separate calibration record changed")


def verify_return(run_id, observations):
    """Require the complete five observations in order. Raise on any uncertainty.

    The caller supplies the expected run ID independently of this replay. No
    result authorises a real recovery or proves a physical power cycle.
    """
    _check_id(run_id)
    if type(observations) is not tuple or len(observations) != 5:
        raise ValueError("expected exactly one complete rehearsal")
    for event, phase in zip(observations, PHASES, strict=True):
        _validate(run_id, event, phase)


def _check_envelope(run_id, event, phase):
    receipt = (run_id << 3) + PHASES.index(phase)
    if (
        type(event) is not Observation
        or type(event.run_id) is not int
        or event.run_id != run_id
        or type(event.phase) is not str
        or event.phase != phase
        or type(event.receipt) is not int
        or event.receipt != receipt
    ):
        raise ValueError("stale or out-of-order return evidence")


def _validate(run_id, event, phase):
    _check_envelope(run_id, event, phase)
    _check_contents(run_id, event, phase)


def _check_contents(run_id, event, phase):
    online = phase in ("before", "cold", "receive")
    if event.powered is not (phase != "off") or event.usb is not online:
        raise ValueError("missing independent readback or power cycle")
    if online:
        if type(event.running) is not int or event.running != m.STOCK:
            raise ValueError("stock did not start")
    elif event.running is not None:
        raise ValueError("no application status available without USB")
    if phase == "off":
        if event.snapshot is not None:
            raise ValueError("unexpected readback while unpowered")
    else:
        _check_stock(event.snapshot, "usb" if online else "external", event.receipt)
    data = _capture(run_id, int(phase == "receive")) if phase in ("before", "receive") else b""
    if type(event.samples) is not bytes or event.samples != data:
        raise ValueError("missing, stale or damaged sample blocks")


@dataclass(frozen=True, slots=True)
class Checkpoint:
    run_id: int
    events: tuple[Observation, ...]
    # The independent in-memory witness issues a fresh handle on every
    # transition. It cannot be recovered from a disk file or a guest.
    handle: object = field(default_factory=object, repr=False)


class Rehearsal:
    """One operator at a time. A reset of either guest leaves the witness intact."""

    def __init__(self):
        self._latest = None
        self._retired = False
        self._unloaded = None
        self._hold = None
        self._floor = 0

    def __reduce_ex__(self, protocol):
        raise TypeError("the in-memory recovery observer cannot be copied or saved")

    @property
    def checkpoint(self):
        if self._retired:
            raise ValueError("operator superseded")
        return self._latest

    def begin(self, run_id, before, *, unloaded=None):
        _check_id(run_id)
        last = self.checkpoint
        if run_id <= self._floor or (last and len(last.events) != len(PHASES)):
            raise ValueError("unresolved or reused simulated trial")
        _validate(run_id, before, "before")
        # A replay without guests needs only the observations. A live
        # emulation must also prove both CPUs have been detached, even
        # when the operator is replaced during shutdown.
        self._unloaded = unloaded
        self._floor = run_id
        self._latest = Checkpoint(run_id, (before,))

    def _require_unloaded(self):
        if self._unloaded is not None and self._unloaded() is not True:
            raise ValueError("emulated receiver still attached")

    def _check_event(self, last, event, phase):
        if self._hold is not None:
            raise ValueError("conflicting evidence requires a new independent check")
        # A late event belongs to a different attempt. A current receipt
        # contradicting the pre-load baseline cannot be replaced in place.
        _check_envelope(last.run_id, event, phase)
        try:
            _check_contents(last.run_id, event, phase)
        except ValueError:
            if self._unloaded is not None:
                self._hold = RecoveryHold(
                    last.run_id, trusted_before=last.events[0], trusted_high_water=self._floor
                )
            raise

    def reserve_recheck(self):
        if self._hold is None:
            raise ValueError("no conflicting guest recovery")
        self._require_unloaded()
        return self._hold.reserve()

    def finish_recheck(self, epoch, after):
        if self._hold is None:
            raise ValueError("no conflicting guest recovery")
        self._require_unloaded()
        self._hold.finish(epoch, after)
        self._floor = epoch
        self._hold = self._latest = self._unloaded = None

    def observe(self, event):
        """Record one return phase. An interrupted collector cannot skip a phase."""
        last = self.checkpoint
        if not last or len(last.events) >= len(PHASES):
            raise ValueError("no pending trial")
        self._require_unloaded()
        self._check_event(last, event, PHASES[len(last.events)])
        self._latest = Checkpoint(last.run_id, (*last.events, event))

    def complete(self, after):
        """Atomic alternative to observing each of the four phases separately."""
        last = self.checkpoint
        if not last or len(last.events) != 1 or type(after) is not tuple or len(after) != 4:
            raise ValueError("expected the four return observations for one pending trial")
        self._require_unloaded()
        events = last.events + after
        _validate(last.run_id, events[0], "before")
        for phase, event in zip(PHASES[1:], after, strict=True):
            self._check_event(last, event, phase)
        self._latest = Checkpoint(last.run_id, events)

    def reopen(self, record):
        """Replace an interrupted operator only while its independent witness survives."""
        last = self.checkpoint
        if (
            not last
            or type(record) is not Checkpoint
            or record.handle is not last.handle
            or type(record.run_id) is not int
            or record.run_id != last.run_id
            or type(record.events) is not tuple
            or len(record.events) != len(last.events)
        ):
            raise ValueError("missing, stale or unrelated checkpoint")
        # Validate each field before comparing. For example, False == STOCK.
        for i, event in enumerate(record.events):
            _validate(record.run_id, event, PHASES[i])
        if record.events != last.events:
            raise ValueError("checkpoint disagrees with the independent witness")
        other = Rehearsal()
        other._floor = self._floor
        other._hold, self._hold = self._hold, None
        if other._hold is not None:
            other._hold.interrupt()
        other._unloaded, self._unloaded = self._unloaded, None
        other._latest = Checkpoint(last.run_id, last.events)
        self._retired = True
        self._latest = None
        return other


class RecoveryHold:
    """Simulated off-host inventory surviving the loss of the entire observer.

    A trusted party must retain the original baseline, unresolved run and
    highest issued ID independently. This object models that single authority.
    It cannot infer its own history, resume a trial or operate a receiver.
    """

    def __init__(self, pending_run, *, trusted_before, trusted_high_water):
        _check_id(pending_run)
        _check_id(trusted_high_water)
        if trusted_high_water < pending_run:
            raise ValueError("inventory predates the unresolved trial")
        _validate(pending_run, trusted_before, "before")
        self._run = pending_run
        self._before = trusted_before
        self._highest = trusted_high_water
        self._collecting = False

    def __reduce_ex__(self, protocol):
        raise TypeError("only one external inventory can issue observation IDs")

    @property
    def pending(self):
        return self._run is not None

    def reserve(self):
        """Consume a new observation ID before collecting evidence, even if lost."""
        if not self.pending or self._collecting:
            raise ValueError("no unresolved trial or a collection is already outstanding")
        _check_id(self._highest + 1)
        self._highest += 1
        self._collecting = True
        return self._highest

    def interrupt(self):
        """Retire an in-flight collection while preserving its consumed ID."""
        self._collecting = False

    def finish(self, epoch, after):
        """Require a whole fresh return. Pass None on observer loss or timeout."""
        _check_id(epoch)
        if not self._collecting or epoch != self._highest:
            raise ValueError("unexpected or expired observation ID")
        self._collecting = False
        if type(after) is not tuple or len(after) != 4:
            raise ValueError("lost or incomplete return evidence")
        _validate(self._run, self._before, "before")
        for phase, event in zip(PHASES[1:], after, strict=True):
            # Each report must match the original independent stock pins
            # and carry the fresh ID through the reader and sample markers.
            _validate(epoch, event, phase)
        self._run = None

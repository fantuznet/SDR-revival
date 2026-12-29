# SPDX-License-Identifier: GPL-3.0-or-later
"""Read-only replay of a cold return from a volatile R2 trial on a simulated spare.

The independent reader, power observations, new run ID and sample source are
assumptions of the simulator. They have no counterparts here on real hardware.
Only the deliberately nonbootable maintenance fixture can pass this check.
"""

from dataclasses import dataclass, fields
from struct import pack

import maintenance as m


@dataclass(frozen=True, slots=True)
class Observation:
    run_id: int
    phase: str
    powered: bool
    usb: bool
    running: int | None
    snapshot: m.Backup | None
    samples: bytes = b""


def _check_id(run_id):
    if type(run_id) is not int or not 1 <= run_id <= 0xFFFFFFFF:
        raise ValueError("expected a fresh, nonzero ARM run ID")


def _capture(run_id, boot):
    # Two 4096-sample blocks from a synthetic 12-bit source. Put the run,
    # boot and block number in the signal so a queued old block fails.
    ramp = pack("<4090H", *range(4090))
    return b"".join(pack("<6H", *run_id.to_bytes(4, "little"), boot, n) + ramp for n in (0, 1))


def simulated_return(run_id):
    """Build a positive test fixture. No receiver, operator or filesystem actions."""
    _check_id(run_id)
    stock = m.Backup(m.BENCH, m.IMAGES[m.STOCK], m.CALIBRATION)
    return (
        Observation(run_id, "before", True, True, m.STOCK, stock, _capture(run_id, 0)),
        Observation(run_id, "independent", True, False, None, stock),
        Observation(run_id, "off", False, False, None, None),
        Observation(run_id, "cold", True, True, m.STOCK, stock),
        Observation(run_id, "receive", True, True, m.STOCK, stock, _capture(run_id, 1)),
    )


def _check_stock(snapshot):
    # Never take two agreeing observations as a substitute for the independent pin.
    if type(snapshot) is not m.Backup or type(snapshot.identity) is not m.Identity:
        raise ValueError("missing independent board identity")
    for field in fields(m.Identity):
        value = getattr(snapshot.identity, field.name)
        if type(value) is not str or value != getattr(m.BENCH, field.name):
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
    for event, phase in zip(
        observations, ("before", "independent", "off", "cold", "receive"), strict=True
    ):
        _validate(run_id, event, phase)


def _validate(run_id, event, phase):
    if (
        type(event) is not Observation
        or type(event.run_id) is not int
        or event.run_id != run_id
        or type(event.phase) is not str
        or event.phase != phase
    ):
        raise ValueError("stale or out-of-order return evidence")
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
        _check_stock(event.snapshot)
    data = _capture(run_id, int(phase == "receive")) if phase in ("before", "receive") else b""
    if type(event.samples) is not bytes or event.samples != data:
        raise ValueError("missing, stale or damaged sample blocks")


class Rehearsal:
    """In-memory coordinator. A reset of either guest cannot clear its pending trial."""

    def __init__(self):
        self._last = 0
        self._before = None

    def begin(self, run_id, before):
        _check_id(run_id)
        if self._before is not None or run_id <= self._last:
            raise ValueError("unresolved or reused simulated trial")
        _validate(run_id, before, "before")
        self._last, self._before = run_id, before

    def complete(self, after):
        if self._before is None or type(after) is not tuple or len(after) != 4:
            raise ValueError("expected the four return observations for one pending trial")
        verify_return(self._last, (self._before, *after))
        self._before = None

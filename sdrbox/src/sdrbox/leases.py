"""One device, one owner.

Only one program can open an SDR. Every job takes a lease on its device
before it starts and gives it back when it stops.
"""

from __future__ import annotations

import itertools
import threading
import time
from dataclasses import dataclass, field, replace


class DeviceBusy(RuntimeError):
    def __init__(self, device: str, holder: str):
        super().__init__(f"{device} is held by {holder}")
        self.device = device
        self.holder = holder


@dataclass(frozen=True)
class Lease:
    """A hold on one device. Every acquire() returns its own token, so the
    holder that gives it back can only give back its own hold."""

    device: str
    owner: str
    since: float
    token: int = field(default=0, compare=False)


class LeaseManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leases: dict[str, Lease] = {}
        # Holds of the current owner, by token. The owner may take a device
        # it already holds (re-entrant); the device is free again when every
        # one of those holds is given back.
        self._holds: dict[str, set[int]] = {}
        self._tokens = itertools.count(1)

    def acquire(self, device: str, owner: str) -> Lease:
        """Take the device for ``owner``; DeviceBusy when someone else holds it.

        Pass the returned Lease to release() to give back exactly this hold."""
        with self._lock:
            current = self._leases.get(device)
            if current and current.owner != owner:
                raise DeviceBusy(device, current.owner)
            token = next(self._tokens)
            if current is None:
                current = Lease(device, owner, time.time(), token)
                self._leases[device] = current
                self._holds[device] = set()
            self._holds[device].add(token)
            return replace(current, token=token)

    def release(self, device: str, owner: str, lease: Lease | None = None) -> bool:
        """Give the device back. Returns False if owner did not hold it.

        With ``lease`` only that hold is given back, and only if it is still
        held: a holder that finishes late cannot free the device under a newer
        holder with the same owner name. Without it every hold of ``owner``
        goes (the older form, for callers that hold a device once)."""
        with self._lock:
            current = self._leases.get(device)
            if not current or current.owner != owner:
                return False
            holds = self._holds.setdefault(device, set())
            if lease is not None:
                if lease.device != device or lease.owner != owner or lease.token not in holds:
                    return False
                holds.discard(lease.token)
                if holds:
                    return True
            del self._leases[device]
            self._holds.pop(device, None)
            return True

    def holds(self, device: str) -> int:
        """How many holds the current owner has on the device (0: free)."""
        with self._lock:
            return len(self._holds.get(device, ())) if device in self._leases else 0

    def holder(self, device: str) -> str | None:
        with self._lock:
            lease = self._leases.get(device)
            return lease.owner if lease else None

    def all(self) -> dict[str, Lease]:
        with self._lock:
            return dict(self._leases)

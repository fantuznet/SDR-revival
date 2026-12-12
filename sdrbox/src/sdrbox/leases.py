"""One device, one owner.

Only one program can open an SDR. Every job takes a lease on its device
before it starts and gives it back when it stops.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass


class DeviceBusy(RuntimeError):
    def __init__(self, device: str, holder: str):
        super().__init__(f"{device} is held by {holder}")
        self.device = device
        self.holder = holder


@dataclass(frozen=True)
class Lease:
    device: str
    owner: str
    since: float


class LeaseManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._leases: dict[str, Lease] = {}

    def acquire(self, device: str, owner: str) -> Lease:
        with self._lock:
            current = self._leases.get(device)
            if current and current.owner != owner:
                raise DeviceBusy(device, current.owner)
            if current:
                return current
            lease = Lease(device, owner, time.time())
            self._leases[device] = lease
            return lease

    def release(self, device: str, owner: str) -> bool:
        """Give the device back. Returns False if owner did not hold it."""
        with self._lock:
            current = self._leases.get(device)
            if not current or current.owner != owner:
                return False
            del self._leases[device]
            return True

    def holder(self, device: str) -> str | None:
        with self._lock:
            lease = self._leases.get(device)
            return lease.owner if lease else None

    def all(self) -> dict[str, Lease]:
        with self._lock:
            return dict(self._leases)

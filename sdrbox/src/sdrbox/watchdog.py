"""systemd watchdog: restart sdrbox when it hangs, not only when it crashes.

sdrbox.service sets ``WatchdogSec=``; systemd then expects ``WATCHDOG=1`` on
$NOTIFY_SOCKET at least that often and restarts the service when it stops
coming. The ping is sent from the web server's event loop, and only after
the station manager's lock could be taken: a stuck dashboard or a deadlock
between jobs both stop the pings. Outside systemd (no $NOTIFY_SOCKET or no
$WATCHDOG_USEC) nothing happens.
"""

from __future__ import annotations

import asyncio
import os
import socket
from typing import Any

LOCK_TIMEOUT = 20.0


def notify(message: str, environ: dict[str, str] | None = None) -> bool:
    """sd_notify(3) without libsystemd. True if sent."""
    env = os.environ if environ is None else environ
    addr = env.get("NOTIFY_SOCKET")
    if not addr or not hasattr(socket, "AF_UNIX"):
        return False
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(message.encode())
        return True
    except OSError:
        return False


def interval(environ: dict[str, str] | None = None) -> float | None:
    """Seconds between pings (half of WatchdogSec), or None when not watched."""
    env = os.environ if environ is None else environ
    usec = env.get("WATCHDOG_USEC")
    pid = env.get("WATCHDOG_PID")
    if not usec or (pid and pid != str(os.getpid())):
        return None
    try:
        return max(1.0, int(usec) / 2e6)
    except ValueError:
        return None


def alive(manager: Any, timeout: float = LOCK_TIMEOUT) -> bool:
    """The manager's lock can be taken (no job start/stop is stuck holding it)."""
    lock = getattr(manager, "_lock", None)
    if lock is None:
        return True
    if lock.acquire(timeout=timeout):
        lock.release()
        return True
    return False


async def run(manager: Any, every: float, send=notify) -> None:
    while True:
        if await asyncio.to_thread(alive, manager):
            send("WATCHDOG=1")
        await asyncio.sleep(every)

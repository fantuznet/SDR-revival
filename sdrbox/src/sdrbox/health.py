"""Periodic health: is each device on the bus and is its job well.

Results use the same tab-separated line as scripts/02-check-devices.sh
(time, device, check, PASS|WARN|FAIL, detail), so both land in one
health.log.
"""

from __future__ import annotations

import contextlib
import datetime as dt
from dataclasses import dataclass
from pathlib import Path

from . import names
from .manager import Manager


@dataclass(frozen=True)
class Result:
    device: str
    check: str
    status: str  # PASS WARN FAIL
    detail: str

    def line(self) -> str:
        now = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        return f"{now}\t{self.device}\t{self.check}\t{self.status}\t{self.detail}\n"


STUCK = "health checks"
LONGEST_S = 120.0  # all the checks together, also on a slow computer
LONGEST_START_S = 45.0  # the dashboard comes up without them then


def stuck(minutes: float) -> Result:
    """The checks do not end: most often a driver waits for a radio that hangs."""
    return Result(
        "sdrbox",
        STUCK,
        "FAIL",
        f"the checks have not ended for {max(1, round(minutes))} min, what the others say is"
        " older. Unplug a radio that hangs, or restart sdrbox",
    )


def check(manager: Manager) -> list[Result]:
    manager.refresh()
    snap = manager.snapshot()
    results: list[Result] = []
    stations = {s["name"]: s for s in snap["stations"]}
    for dev in snap["devices"]:
        if not dev["present"]:
            check = "answers" if dev.get("silent") else "present"
            results.append(Result(dev["name"], check, "FAIL", dev["problem"] or "missing"))
            continue
        active = dev["active"]
        detail = dev["key"]
        if dev.get("in_use") and active is None:
            # Open in a program sdrbox did not start (OpenWebRX+, SDR++, ...).
            detail += " (in use by another program)"
        results.append(Result(dev["name"], "present", "PASS", detail))
        if active is None:
            if dev.get("trouble"):
                results.append(Result(dev["name"], "job", "FAIL", dev["trouble"]))
            continue
        # A timed-out child can outlive the station removed by a reload.
        st = stations.get(active)
        if st is None or st["state"] == "stopping":
            results.append(Result(dev["name"], "job", "WARN", f"{active} still stopping"))
            continue
        restarts = (st["job"] or {}).get("restarts", 0)
        if st["state"] == "restarting":
            results.append(Result(dev["name"], "job", "WARN", f"{active} restarting ({restarts})"))
        elif restarts:
            results.append(
                Result(dev["name"], "job", "WARN", f"{active} {st['state']}, {restarts} restarts")
            )
        else:
            results.append(Result(dev["name"], "job", "PASS", f"{active} {st['state']}"))
    for d in snap["unnamed"]:
        results.append(
            Result(d["key"], "configured", "WARN", "plugged in but not in stations file")
        )
    results.extend(names.health(manager.config))
    # Checks added by features (dropped samples, USB errors, disk space, ...).
    for extra in getattr(manager, "health_checks", ()):
        try:
            results.extend(extra())
        except Exception as exc:  # one broken check must not hide the others
            results.append(Result("sdrbox", "health check", "WARN", f"check failed: {exc}"))
    if faults := getattr(manager, "faults", None):
        results.extend(faults.health())
    return results


def append_log(results: list[Result], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with path.open("a") as fh:
        fh.writelines(r.line() for r in results)
    if new:
        # Shared with the root health timer and manual checks (group plugdev):
        # readable by all, writable by the group, whatever the umask.
        with contextlib.suppress(OSError):
            path.chmod(0o664)

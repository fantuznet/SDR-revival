"""Opt-in decoder liveness, independent of signal level or successful decodes."""

from __future__ import annotations

import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .commands import Settings
    from .config import Station

MAX_WATCHES = 64
HEARTBEAT = "sdrdsp: sample progress"
POLL_SECONDS = 0.5


class Stalled(RuntimeError):
    """This launch missed its heartbeat deadline."""


@dataclass(frozen=True)
class Watch:
    timeout: float
    aircraft: Path | None = None


def validate(st: Station) -> None:
    if "stall_timeout" not in st.extra:
        return
    seconds = st.extra["stall_timeout"]
    if type(seconds) is not int or not 10 <= seconds <= 300:
        raise ValueError("stall_timeout must be an integer from 10 to 300 seconds")
    if st.extra.get("args"):
        # Extra flags could redirect the heartbeat or turn the job into a replay.
        raise ValueError("stall_timeout requires the standard command without extra args")
    if st.run == "decoder" and st.decoder in ("readsb", "dump1090"):
        if (
            not isinstance(st.name, str)
            or st.name in ("", ".", "..")
            or "\x00" in st.name
            or Path(st.name).name != st.name
        ):
            raise ValueError("stall_timeout needs a simple ADS-B station name")
        return
    if (
        st.run == "sdrdsp"
        and st.extra.get("command") in ("rx", "multi")
        and st.extra.get("source") is None
        and st.extra.get("seconds") is None
    ):
        return
    raise ValueError("stall_timeout needs readsb, dump1090 or continuous sdrdsp rx or multi")


def for_station(st: Station, settings: Settings) -> Watch | None:
    from .commands import live_json_dir

    validate(st)
    if "stall_timeout" not in st.extra or settings.demo:
        return None
    path = None
    if st.run == "decoder":
        path = live_json_dir(settings, st.name) / "aircraft.json"
    return Watch(st.extra["stall_timeout"], path)


def _version(path: Path) -> tuple[int, int] | None:
    # A quiet receiver still rewrites this file. No file contents are needed.
    try:
        info = path.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        return None
    return info.st_ino, info.st_mtime_ns


class Progress:
    """One launch. Only the owning supervisor worker reads or mutates this."""

    def __init__(self, watch: Watch):
        self.watch = watch
        self._previous = _version(watch.aircraft) if watch.aircraft else None
        self.last = time.monotonic()
        self._next_stat = self.last

    def heartbeat(self, line: str) -> bool:
        if self.watch.aircraft is None and line == HEARTBEAT:
            self.last = time.monotonic()
            return True
        return False

    def check(self) -> None:
        now = time.monotonic()
        path = self.watch.aircraft
        if path is not None and now >= self._next_stat:
            self._next_stat = now + POLL_SECONDS
            current = _version(path)
            if current is not None and current != self._previous:
                self._previous = current
                self.last = now
        if now - self.last >= self.watch.timeout:
            source = "aircraft.json update" if path is not None else "sample progress"
            raise Stalled(f"no {source} for {self.watch.timeout:g}s")

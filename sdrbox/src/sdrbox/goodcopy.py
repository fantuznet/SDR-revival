"""The last stations file that worked, for a start when the present one is damaged.

A power cut, a full disk or a typing mistake can leave a stations file that does not load.
A box that nobody looks after must not stay silent because of it: `sdrbox serve` keeps a
copy of each file it started with, goes on with that one, and says so.
"""

from __future__ import annotations

import contextlib
import logging
import os
from dataclasses import replace
from pathlib import Path

import yaml

from . import config as cfg

HEAD = "# sdrbox: the last stations file that worked, copied from "
log = logging.getLogger(__name__)


def place(path: Path, folder: Path) -> Path:
    return Path(folder) / f"{Path(path).name}.good"


def _head(path: Path) -> str:
    # The backup folder is the same for every file that somebody tries `sdrbox serve` with.
    return f"{HEAD}{str(Path(path).absolute())!r}\n"


def keep(path: Path, folder: Path, text: str) -> None:
    """Remember `text`, the content of the stations file at `path`, as one that works."""
    good = place(path, folder)
    wanted = (_head(path) + text).encode()
    with contextlib.suppress(OSError):
        if good.is_file() and good.read_bytes() == wanted:
            return
    part = good.with_name(f"{good.name}.part")
    try:
        with contextlib.suppress(FileNotFoundError):
            part.unlink()
        # The stations file can be private; the default mode of a new file may not be.
        with os.fdopen(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
            fh.write(wanted)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(part, good)
    except OSError as exc:
        log.warning("no copy of %s for a bad day: %s", path, exc)


def text_of(path: Path, folder: Path) -> str | None:
    """The text that worked last for the stations file at `path`."""
    with contextlib.suppress(OSError, ValueError):
        head, _, text = place(path, folder).read_bytes().decode().partition("\n")
        if f"{head}\n" == _head(path):
            return text
    return None


def _plain_ends(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def damage(path: Path, folder: Path) -> str | None:
    """Why the file at `path` is not what somebody wrote, though it may load."""
    try:
        now = Path(path).read_bytes()
    except OSError:
        return None  # `config.load` says it better
    if not now.strip(b"\0 \t\r\n"):
        return "it is empty"
    if now.endswith(b"\0"):
        return "its end is missing"
    # A file with Windows line ends (CR LF) was read as text with plain ones.
    now = _plain_ends(now)
    good = _plain_ends((text_of(path, folder) or "").encode())
    rest = good[len(now) :]
    if good.startswith(now) and rest and b"\n" not in (now[-1:], rest[:1], rest[1:2]):
        return "its end is missing"
    return None


class GoodCopy:
    """The service runs with a copy, because of `why`."""

    def __init__(self, path: Path, folder: Path, why: str):
        self.path, self.copy = Path(path), place(path, folder)
        self.why = " ".join(why.removeprefix(f"{path} ").split())

    def load(self) -> cfg.Config | None:
        """Its configuration, or None when there is no copy with a radio or station in it."""
        text = text_of(self.path, self.copy.parent)
        try:
            conf = cfg.parse(yaml.safe_load(text or "") or {})
        except (ValueError, RecursionError, yaml.YAMLError):
            return None
        if not conf.devices and not conf.stations:
            return None
        return cfg.with_location(replace(conf, source=self.path))

    def health(self) -> list:
        from .health import Result

        try:
            conf = cfg.load(self.path)
            mended = bool(conf.devices or conf.stations) and not damage(self.path, self.copy.parent)
        except (cfg.ConfigError, OSError):
            mended = False
        if mended:
            detail = f"{self.path} is in order again: restart sdrbox to use it"
            return [Result("sdrbox", "stations file", "WARN", detail)]
        detail = (
            f"{self.path} cannot be used: {self.why}. The station runs with the last file that"
            f" worked, {self.copy}. Transmitting and editing stations are off until the file"
            " is repaired and sdrbox restarted"
        )
        return [Result("sdrbox", "stations file", "FAIL", detail)]

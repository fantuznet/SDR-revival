"""Your WiGLE API name and token, kept only when you ask for it.

The RF map counts WiFi networks with your own WiGLE account. The token goes
to the helper in its environment, never as an argument, and into no log. With
"remember", it is kept in one file that only sdrbox's user can read; it is not
part of a backup.
"""

from __future__ import annotations

import json
import os
import secrets
import stat
from pathlib import Path

from . import fileio
from .paths import native

DEFAULT_FILE = "/var/lib/sdrbox/wigle.json"
MAX_LENGTH = 128
MAX_BYTES = 1024


def path() -> Path:
    return Path(os.environ.get("SDRBOX_WIGLE_FILE") or native(DEFAULT_FILE))


def check(name, token) -> tuple[str, str]:
    for value in (name, token):
        if (
            not isinstance(value, str)
            or len(value) > MAX_LENGTH
            or not value.strip()
            or not (value.isascii() and value.isprintable())
        ):
            raise ValueError(
                "your WiGLE API name and token are needed (wigle.net > Account > API Token)"
            )
    return name.strip(), token.strip()


def saved() -> tuple[str, str] | None:
    p = path()
    try:
        info = p.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            return None
        data = json.loads(p.read_text())
        return check(data["name"], data["token"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remember(name: str, token: str) -> None:
    p = path()
    tmp = p.with_name(f".{p.name}.{secrets.token_hex(6)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            json.dump({"name": name, "token": token}, fh)
        fileio.replace(tmp, p)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def forget() -> bool:
    try:
        path().unlink()
        return True
    except FileNotFoundError:
        return False

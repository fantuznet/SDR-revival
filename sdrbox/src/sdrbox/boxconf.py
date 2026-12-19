"""Read /etc/sdr-box.conf with the same grammar as ``scripts/lib.sh``.

The shell scripts load the file with ``load_sdr_box_conf`` (scripts/lib.sh);
the controller reads the same file here, so both agree on what a line means:

- blank lines and lines starting with ``#`` are skipped; a trailing CR is
  dropped and surrounding whitespace is trimmed;
- a setting is ``NAME=value`` with ``NAME`` matching ``[A-Z][A-Z0-9_]*``;
  whitespace is allowed around ``=``;
- a value is either quoted (``'...'`` or ``"..."``, ending at the first
  matching quote, optionally followed by a ``#`` comment) or unquoted; an
  unquoted value ends before whitespace followed by ``#`` (an inline comment)
  and may not itself contain whitespace or quotes;
- ``$(``, ``${``, ``$[`` and backticks are refused: nothing is expanded;
- when a name appears twice, the last value wins.

lib.sh refuses the whole file on the first bad line (the scripts stop). The
controller cannot stop, so :func:`values` skips a bad line (it logs it once)
and keeps the good ones. Nothing here is read at import time.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .paths import native

BOX_CONF = Path("/etc/sdr-box.conf")
DEFAULT_DATA = "/srv/sdr"
# Bash's [[:space:]] in the C locale.
_SPACE = " \t\n\r\f\v"
_LINE = re.compile(r"^([A-Z][A-Z0-9_]*)[ \t\n\r\f\v]*=(.*)$", re.DOTALL)
_INLINE_COMMENT = re.compile(r"^(.*[^ \t\n\r\f\v])[ \t\n\r\f\v]+#.*$", re.DOTALL)
_EXPANSIONS = ("$(", "${", "$[", "`")
# The same rule as _sdr_box_conf_validate in lib.sh.
_DATA_PATH = re.compile(r"^/[A-Za-z0-9._+@/:=-]+$")
# A config file is a few hundred bytes; refuse to read an absurd one.
MAX_CONF_BYTES = 256 * 1024

log = logging.getLogger(__name__)
_reported: set[tuple[str, int, str]] = set()


class ConfError(ValueError):
    def __init__(self, source: str, number: int, message: str):
        super().__init__(f"{source}:{number}: {message}")
        self.source = source
        self.number = number
        self.message = message


def _trim(text: str) -> str:
    return text.strip(_SPACE)


def parse_value(raw: str) -> str:
    """The value part of ``NAME=value`` (lib.sh _sdr_box_conf_value).

    Raises ValueError with lib.sh's message for a value the scripts refuse."""
    raw = _trim(raw)
    if not raw:
        return ""
    quote = raw[0]
    if quote in ("'", '"'):
        tail = raw[1:]
        if quote not in tail:
            raise ValueError("unterminated quoted value")
        value, _, rest = tail.partition(quote)
        rest = _trim(rest)
        if rest and not rest.startswith("#"):
            raise ValueError("text after quoted value")
    else:
        m = _INLINE_COMMENT.match(raw)
        if m:
            raw = m.group(1)
        raw = _trim(raw)
        if any(c in raw for c in _SPACE) or "'" in raw or '"' in raw:
            raise ValueError("quote values that contain whitespace")
        value = raw
    if any(x in value for x in _EXPANSIONS):
        raise ValueError("shell expansion is not valid configuration data")
    return value


def parse_line(line: str) -> tuple[str, str] | None:
    """``(name, value)`` for a setting, None for a blank or comment line."""
    line = _trim(line.removesuffix("\r"))
    if not line or line.startswith("#"):
        return None
    m = _LINE.match(line)
    if not m:
        raise ValueError("expected NAME=value")
    key, value = m.group(1), parse_value(m.group(2))
    if key == "MIN_FREE_GB" and not re.fullmatch(r"[0-9]+", value):
        raise ValueError("MIN_FREE_GB must be a non-negative integer")
    return key, value


def parse(text: str, source: str = "sdr-box.conf") -> dict[str, str]:
    """Every setting in ``text``, last one wins. Raises ConfError on a bad line."""
    out: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        try:
            item = parse_line(line)
        except ValueError as exc:
            raise ConfError(source, number, str(exc)) from None
        if item:
            out[item[0]] = item[1]
    return out


def values(conf: Path | None = None) -> dict[str, str]:
    """The settings in /etc/sdr-box.conf; {} when it is missing or unreadable.

    A line the scripts would refuse is skipped (and logged once), the others
    still count, so one typo does not move the data folder elsewhere."""
    path = conf if conf is not None else native(BOX_CONF)
    try:
        with open(path, "rb") as f:
            data = f.read(MAX_CONF_BYTES + 1)
    except OSError:
        return {}
    if len(data) > MAX_CONF_BYTES:
        _report(str(path), 0, f"larger than {MAX_CONF_BYTES} bytes; ignored")
        return {}
    text = data.decode("utf-8", errors="replace")
    out: dict[str, str] = {}
    for number, line in enumerate(text.split("\n"), 1):
        try:
            item = parse_line(line)
        except ValueError as exc:
            _report(str(path), number, str(exc))
            continue
        if item:
            out[item[0]] = item[1]
    return out


def value(key: str, default: str, conf: Path | None = None) -> str:
    """One setting from /etc/sdr-box.conf, else ``default``."""
    return values(conf).get(key, default)


def data_dir(conf: Path | None = None) -> Path:
    """SDR_DATA from /etc/sdr-box.conf when it is a valid absolute path, else /srv/sdr."""
    raw = values(conf).get("SDR_DATA", "")
    if raw and _DATA_PATH.match(raw):
        return native(raw)
    if raw:
        _report(str(conf or BOX_CONF), 0, "SDR_DATA must be an absolute path without whitespace")
    return native(DEFAULT_DATA)


def _report(source: str, number: int, message: str) -> None:
    key = (source, number, message)
    if key in _reported or len(_reported) > 64:
        return
    _reported.add(key)
    where = f"{source}:{number}" if number else source
    log.warning("%s: %s (line ignored, as `sdrbox` reads it)", where, message)

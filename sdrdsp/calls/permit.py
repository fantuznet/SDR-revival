"""May this box open the calls on a frequency? Three ways to a yes, and no other.

- The frequency lies in an amateur band of the country the station listens in.
  Amateur radio is meant for everybody to hear.
- The permanent switch: /etc/sdrdsp/clear-traffic.toml ($SDRDSP_CLEAR_TRAFFIC), a
  file that only the administrator of the box can write. On Windows it lies with the
  other settings of the person who runs the box, who can write it. It names who answers for
  it and why, and may hold a list of channels. Without a list it opens every channel:

      enabled = true
      who = "HB9XYZ, radio officer"
      reason = "network of our own club, agreed on 2026-12-01"
      channels = ["451.2125M", "451.4M"]
      keep_days = 30

- Test mode: the same for at most TEST_MAX_S, to check that decoding is right while
  a station is being set up. It ends by itself, and what it kept is deleted after
  TEST_KEEP_S. The dashboard writes it (clear-traffic-test.json next to its settings).

A yes here is not a permission by law. In many countries listening to company and
public-service radio is an offence even where it is not encrypted, so the box asks
for a name and a reason and says so where the switch is. Encrypted calls are
thrown away in every case (dmr.py, tetra.py).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .. import site
from ..boxpaths import native, replace
from ..countries import common, covering, itu_bands, joined
from ..units import fmt_hz, parse_hz

SYSTEM_FILE = native("/etc/sdrdsp/clear-traffic.toml")
MAX_BYTES = 16 * 1024
MAX_CHANNELS = 64
MAX_TEXT = 200
NEAR_HZ = 3_000  # a radio's own error, against the frequency in the list
HALF_CHANNEL_HZ = 6_250

DAY_S = 86_400.0
TEST_MAX_S = DAY_S
TEST_KEEP_S = 3 * DAY_S
KEEP_DAYS = 30


class NotAllowed(ValueError):
    pass


@dataclass(frozen=True)
class Grant:
    """Why the calls on a channel may be opened."""

    kind: str  # amateur, permanent, test
    who: str = ""
    reason: str = ""
    channels: tuple[float, ...] = ()  # none: every channel
    until: float | None = None  # when it ends (Unix time)
    keep_s: float = KEEP_DAYS * DAY_S  # how long its calls are kept

    def covers(self, hz: float) -> bool:
        return not self.channels or any(abs(hz - c) <= NEAR_HZ for c in self.channels)

    def describe(self) -> dict:
        return {
            "kind": self.kind,
            "who": self.who,
            "reason": self.reason,
            "channels": list(self.channels),
            "until": self.until,
            "keep_days": round(self.keep_s / DAY_S, 2),
        }


def switch_file() -> Path:
    return Path(os.environ.get("SDRDSP_CLEAR_TRAFFIC") or SYSTEM_FILE)


def test_file() -> Path:
    return site.dashboard_file().with_name("clear-traffic-test.json")


def amateur_bands() -> tuple[tuple[int, int], ...]:
    """The amateur bands where the station listens. Without a known country, what all
    three ITU regions have in common."""
    code = site.listening() or ""
    if country := covering(code):
        return joined((b.low, b.high) for b in country.table())
    if code in ("ITU1", "ITU2", "ITU3"):
        return itu_bands(int(code[3]))
    from ..countries import region_of

    with contextlib.suppress(ValueError, KeyError):
        if code:
            return itu_bands(region_of(code))
    return common(common(itu_bands(1), itu_bands(2)), itu_bands(3))


def writable(path: Path) -> bool:
    """Whether this user may write the file. It is replaced, so its folder decides."""
    folder = next((p for p in path.parents if p.exists()), None)
    return folder is not None and os.access(folder, os.W_OK)


WHO = "who (the person who answers for it)"
REASON = "reason (why listening is allowed)"


def _text(value, what: str) -> str:
    text = value.strip() if isinstance(value, str) else ""
    if not 3 <= len(text) <= MAX_TEXT or not text.isprintable():
        trouble = "takes" if text else "is missing:"
        raise NotAllowed(f"{what} {trouble} 3 to {MAX_TEXT} characters")
    return text


def checked(who, reason, channels=()) -> tuple[str, str, tuple[float, ...]]:
    """The three answers behind a switch, or NotAllowed with the first that will not do."""
    return _text(who, WHO), _text(reason, REASON), _channels(list(channels))


def _channels(value) -> tuple[float, ...]:
    if value in (None, [], ()):
        return ()
    if not isinstance(value, list) or len(value) > MAX_CHANNELS:
        raise NotAllowed(f"channels is a list of at most {MAX_CHANNELS} frequencies")
    out = tuple(float(parse_hz(v)) for v in value)
    if not all(math.isfinite(c) and 1e6 <= c <= 6e9 for c in out):
        raise NotAllowed("a channel is between 1 MHz and 6 GHz, such as 451.2125M")
    return out


def _bounded(path: Path) -> bytes | None:
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise NotAllowed(f"cannot read {path}: {exc.strerror or exc}") from None
    if len(raw) > MAX_BYTES:
        raise NotAllowed(f"{path} is too large")
    return raw


def _replace(path: Path, text: str) -> None:
    """Write a small file whole or not at all. Everybody on the box may read it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        with contextlib.suppress(OSError):  # not on every file system
            os.chmod(name, 0o644)
        replace(name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name)
        raise


def permanent() -> Grant | None:
    """The administrator's switch. A file with a mistake in it opens nothing."""
    path = switch_file()
    raw = _bounded(path)
    try:
        return None if raw is None else _switch(raw)
    except (ValueError, OverflowError, RecursionError) as exc:
        raise NotAllowed(f"{path} opens nothing: {str(exc)[:300]}") from None


def _switch(raw: bytes) -> Grant | None:
    doc = tomllib.loads(raw.decode("utf-8"))
    if extra := doc.keys() - {"enabled", "who", "reason", "channels", "keep_days"}:
        raise NotAllowed(f"unknown key {sorted(extra)[0]!r}")
    if doc.get("enabled") is not True:
        return None
    days = doc.get("keep_days", KEEP_DAYS)
    if type(days) is not int or not 1 <= days <= 365:
        raise NotAllowed("keep_days is 1 to 365")
    return Grant(
        "permanent",
        _text(doc.get("who"), WHO),
        _text(doc.get("reason"), REASON),
        _channels(doc.get("channels")),
        keep_s=days * DAY_S,
    )


def test_mode(now: float | None = None) -> Grant | None:
    """Test mode, while it runs."""
    now = time.time() if now is None else now
    raw = _bounded(test_file())
    if raw is None:
        return None
    try:
        doc = json.loads(raw)
        since, until = float(doc["since"]), float(doc["until"])
        # A clock that jumped back must not make it last for ever.
        if not (since - 60 <= now < until <= since + TEST_MAX_S):
            return None
        return Grant(
            "test",
            _text(doc.get("who"), "who"),
            _text(doc.get("reason"), "reason"),
            _channels(doc.get("channels")),
            until,
            TEST_KEEP_S,
        )
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None


def start_test(who: str, reason: str, hours: float, channels=(), now: float | None = None) -> Grant:
    """Switch test mode on for some hours."""
    now = time.time() if now is None else now
    if not isinstance(hours, int | float) or not 0 < hours * 3600 <= TEST_MAX_S:
        raise NotAllowed(f"test mode lasts at most {TEST_MAX_S / 3600:g} hours")
    grant = Grant("test", *checked(who, reason, channels), now + hours * 3600, TEST_KEEP_S)
    doc = {"since": now, "until": grant.until, "who": grant.who, "reason": grant.reason,
           "channels": list(grant.channels)}  # fmt: skip
    _replace(test_file(), json.dumps(doc))
    return grant


def stop_test() -> None:
    test_file().unlink(missing_ok=True)


def drafted(who: str, reason: str, channels=(), keep_days: int = KEEP_DAYS) -> tuple[Grant, str]:
    """What a permanent switch would open, and its file. NotAllowed where it opens nothing."""
    who, reason, opened = checked(who, reason, channels)
    doc = {"who": who, "reason": reason, "channels": list(opened), "keep_days": keep_days}
    lines = ["# Written by `sdrdsp calls switch on`. See docs/clear-traffic.md.", "enabled = true"]
    lines += [f"{key} = {json.dumps(value, ensure_ascii=False)}" for key, value in doc.items()]
    text = "\n".join(lines) + "\n"
    return _switch(text.encode()), text


def switch_on(who: str, reason: str, channels=(), keep_days: int = KEEP_DAYS) -> Grant:
    """Write the permanent switch. Only who may write below /etc can."""
    found, text = drafted(who, reason, channels, keep_days)
    _replace(switch_file(), text)
    return found


def switch_off() -> None:
    switch_file().unlink(missing_ok=True)


def grant(hz: float, now: float | None = None) -> Grant:
    """Why the calls on this channel may be opened, or NotAllowed."""
    low, high = hz - HALF_CHANNEL_HZ, hz + HALF_CHANNEL_HZ
    if any(a <= low and high <= b for a, b in amateur_bands()):
        return Grant("amateur", reason="amateur band")
    trouble = ""
    for opened in (permanent, lambda: test_mode(now)):
        try:
            if (found := opened()) and found.covers(hz):
                return found
        except NotAllowed as exc:
            trouble = f" ({exc})"
    raise NotAllowed(
        f"{fmt_hz(hz)} is not in an amateur band, and neither test mode nor the permanent "
        f"switch opens it{trouble}. See docs/clear-traffic.md"
    )


def state(now: float | None = None) -> dict:
    """The switches as they are now, for the dashboard and `sdrdsp calls allowed`."""
    trouble, fixed, test = None, None, None
    try:
        test = test_mode(now)
        fixed = permanent()
    except NotAllowed as exc:
        trouble = str(exc)
    return {
        "amateur_bands": [list(b) for b in amateur_bands()],
        "permanent": fixed and fixed.describe(),
        "test": test and test.describe(),
        "trouble": trouble,
        "switch_file": str(switch_file()),
        "test_max_hours": TEST_MAX_S / 3600,
    }

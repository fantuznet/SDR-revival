"""Does the last GPS fix put the box where its saved position says?

The transmit limits follow the saved position (sdrdsp.bands), and a box that
travels keeps the old one until somebody changes it. sdrbox writes every real
GPS fix to gps-fix.json next to the saved position, and a person's word that a
fix is wrong to gps-dismissed.json (sdrbox/gpsplace.py). The transmit check
reads both, so that every way to transmit goes by the same rule:

- A fix counts for COUNTS_S. A receiver that hears GPS makes one twice a day; no
  fix, a simulated one or an older one changes nothing. The time since the
  computer started counts as well as the clock: a box without a battery that was
  off for weeks takes its first fix weeks ago, until a time source sets the clock.
- It contradicts the saved position when that country (the one of the licence
  where no position is saved) is not among those the fix can be in: the one it
  lies in, and any whose border is nearer than the outlines and the fix are
  exact. Abroad a part of the country with another prefix contradicts as well.
- Then nothing is sent until the position is corrected, a newer fix agrees, or a
  person dismisses the fix. Nothing here guesses whether a fix is plausible: a
  jammed receiver and a box on a plane look the same.
- A dismissal is for one fix and one saved position. It covers later fixes in the
  same place for DISMISSED_S, and none anywhere else.
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from . import site
from .countries import Country, is_finite_position
from .countries.where import KM_PER_DEG, Where, locate, part_name

COUNTS_S = 7 * 86400.0
DISMISSED_S = 86400.0
SAME_KM = 2.0  # sdrbox/gpsplace.py has the same: a fix farther away is another place
MARGIN_KM = 0.3  # a cold fix over the outlines' own 100 m, more where the fixes spread more
MOST_MARGIN_KM = 5.0
SHORE_KM = 5.0  # a fix off the coast still agrees with the country behind it
MAX_BYTES = 4096
WATCH_S = 1.0
LAST_TIME = 253402300799  # the end of the year 9999, the last that can be written out
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


@dataclass(frozen=True)
class Fix:
    lat: float
    lon: float
    time: float  # Unix time, by the box's clock
    spread_km: float = 0.0
    boot: str = field(default="", compare=False)  # which run of the computer it is from
    up: float = field(default=0.0, compare=False)  # and how long that had been on


def fix_file() -> Path:
    return site.dashboard_file().with_name("gps-fix.json")


def dismissed_file() -> Path:
    return site.dashboard_file().with_name("gps-dismissed.json")


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    p, q = math.radians(a[0]), math.radians(b[0])
    dlon = math.radians(b[1] - a[1])
    h = math.sin((q - p) / 2) ** 2 + math.cos(p) * math.cos(q) * math.sin(dlon / 2) ** 2
    return 2 * math.degrees(math.asin(min(1.0, math.sqrt(h)))) * KM_PER_DEG


def _number(value, most: float = 1e15) -> bool:
    return type(value) in (int, float) and -most <= value <= most


def _fix(raw) -> Fix:
    lat, lon, at, spread = (raw.get(k) for k in ("lat", "lon", "time", "spread_m"))
    if not (_number(lat, 90) and _number(lon, 360) and is_finite_position(lat, lon)) or not (
        _number(at, LAST_TIME) and at >= 0
    ):
        raise ValueError("no lat, lon and time in it")
    boot, up = raw.get("boot"), raw.get("up")
    run = (boot, up) if isinstance(boot, str) and _number(up) else ("", 0.0)
    return Fix(lat, lon, at, max(0.0, spread / 1000) if _number(spread) else 0.0, *run)


def uptime() -> tuple[str, float]:
    """This run of the computer and the seconds since its start, sleep included, which no
    correction of the clock changes. ("", 0.0) where it cannot be told (not Linux).
    sdrbox/gpsplace.py has the same."""
    try:
        boot = BOOT_ID.read_text(encoding="ascii").strip()[:64]
        return boot, time.clock_gettime(time.CLOCK_BOOTTIME)
    except (OSError, UnicodeError, AttributeError):
        return "", 0.0


def _counts_until(fix: Fix, now: float) -> float:
    """When a fix is too old to count: by the clock, or by the time since the start of
    this computer where that is later."""
    until = fix.time + COUNTS_S
    boot, up = uptime()
    if fix.boot and fix.boot == boot and up >= fix.up:
        until = max(until, now + COUNTS_S - (up - fix.up))
    return until


def _read(path: Path) -> dict | None:
    """What sdrbox wrote; None when it wrote nothing. ValueError when it cannot be read."""
    try:
        with path.open("rb") as fh:
            raw = fh.read(MAX_BYTES + 1)
        doc = json.loads(raw) if len(raw) <= MAX_BYTES else None
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"cannot read the GPS position in {path}: {str(exc)[:120]}") from None
    if not isinstance(doc, dict):
        raise ValueError(f"cannot read the GPS position in {path}: not what sdrbox writes")
    return doc


def last() -> Fix | None:
    """The last real fix. One that is there and cannot be read is no "none"."""
    path = fix_file()
    raw = _read(path)
    try:
        return None if raw is None else _fix(raw)
    except ValueError as exc:
        raise ValueError(f"cannot read the GPS position in {path}: {exc}") from None


def _dismissal(
    fix: Fix, until: float, code: str | None, saved, now: float
) -> tuple[dict, float] | None:
    """Who dismissed this fix and until when that holds, `until` at most, when the fix no
    longer counts. An unreadable one holds for nothing."""
    try:
        raw = _read(dismissed_file())
        if raw is None:
            return None
        gone, at, about = _fix(raw["fix"]), raw["time"], raw["saved"]
        if (about is None) != (saved is None) or not _number(at):
            return None
        if saved is not None and km_between(tuple(about), saved) > 0.01:
            return None  # the position has changed since: look again
        who = {"who": str(raw.get("who") or "")[:80], "time": at}
        if gone == fix:
            return who, until
        same = km_between((gone.lat, gone.lon), (fix.lat, fix.lon)) <= SAME_KM
        same = same and locate(gone.lat, gone.lon).code == code
        if same and 0 <= now - at < DISMISSED_S:
            return who, min(at + DISMISSED_S, until)
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        pass
    return None


def _agrees(found: Where, where: Where | None, home: Country, spread_km: float) -> bool:
    if where is not None and not where.codes:
        return not found.codes  # both at sea, where nothing is sent anyway
    own = set(home.covers) if where is None else {where.code}
    margin = SHORE_KM if found.code is None else min(max(spread_km, MARGIN_KM), MOST_MARGIN_KM)
    can_be = {*found.codes, *(b.code for b in found.borders if b.km <= margin)}
    return bool(own & can_be)


def verdict(
    saved: tuple[float, float] | None,
    where: Where | None,
    home: Country,
    prefixes: Callable[[Where], tuple[str, ...]] = lambda _where: (),
    now: float | None = None,
) -> dict | None:
    """What the last fix says about the place whose rules count; None without a fix.

    saved, where: the position the limits follow, None when none is saved and the
    box takes itself to be at home. prefixes: what may stand in front of the call in
    a place. ValueError when the fix cannot be read.

    `refused` is the reason not to transmit, or None. `until`: when time alone
    changes the answer.
    """
    fix = last()
    if fix is None:
        return None
    now = time.time() if now is None else now
    found = locate(fix.lat, fix.lon)
    ours, theirs = (where.name if where else home.name), found.name
    elsewhere = not _agrees(found, where, home, fix.spread_km)
    if not elsewhere and where is not None and found.code == where.code:
        # The same country, but the call may say in which part of it the station is.
        here, there = prefixes(where), prefixes(found)
        if here and there and not set(here) & set(there):
            elsewhere = True
            ours, theirs = (part_name(w.area) or w.name for w in (where, found))
    until = _counts_until(fix, now)
    counts = now <= until  # also one from the future: the clock was set back
    out = {
        "lat": fix.lat,
        "lon": fix.lon,
        "time": fix.time,
        "country": found.code,
        "name": theirs,
        "saved": ours if where else None,
        "km": round(km_between(saved, (fix.lat, fix.lon)), 1) if saved else None,
        "elsewhere": elsewhere,
        "counts": counts,
        "dismissed": None,
        "until": until if counts and elsewhere else None,
        "refused": None,
    }
    if not (elsewhere and counts):
        return out
    if held := _dismissal(fix, until, found.code, saved, now):
        out["dismissed"], out["until"] = held
        return out
    at = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(fix.time))
    place = theirs if found.code is None else f"in {theirs}"
    out["refused"] = f"the GPS puts the box {place} ({at}), but " + (
        f"its saved position is in {ours}, {out['km']:.{0 if out['km'] >= 10 else 1}f} km away: "
        if where and where.code
        else f"its saved position is {ours}: "
        if where
        else f"no position is saved, which stands for home in {ours}: "
    )
    out["refused"] += (
        "save the right position, or dismiss the GPS position on the Transmit page "
        "or with `sudo sdrbox tx dismiss-gps`"
    )
    return out


def stamp() -> tuple:
    """Changes with every fix and every dismissal, without reading them."""
    return _stat(fix_file()), _stat(dismissed_file())


def _stat(path: Path) -> tuple | str:
    try:
        st = path.stat()
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError as exc:
        return type(exc).__name__


def place() -> tuple[float, float] | None:
    """The saved position, to be read before the check and handed to `watched`. One
    that cannot be read is refused by the check itself."""
    try:
        return site.saved()
    except ValueError:
        return None


NOW = object()  # "the position that is saved when the watch begins"


@contextlib.contextmanager
def watched(
    stop: Callable[[], object],
    check: Callable[[], object],
    every: float = WATCH_S,
    *,
    began=NOW,
) -> Iterator[list[str]]:
    """While something is on the air: `stop` it when a new fix or dismissal has come
    in and `check` raises, at each full hour too (limits with a date), or when the saved
    position is another one than `began`, the one that the call and the limits were made
    for. Yields the list that then holds the reason. It looks for the first time before
    that: with a reason in the list already, the caller must not transmit."""
    done, why = threading.Event(), []
    began = site.saved() if began is NOW else began
    seen = None

    def look() -> None:
        nonlocal seen
        files = (stamp(), _stat(site.dashboard_file()), _stat(site.stations_file()))
        if (now := (*files, time.time() // 3600)) == seen:
            return
        seen = now
        try:
            if site.saved() != began:
                raise ValueError("the saved position has changed: start again for the new one")
            check()
        except Exception as exc:  # whatever it is, what cannot be checked stops
            stop()
            why.append(str(exc) or type(exc).__name__)
            print(f"stopping: {why[0]}", file=sys.stderr, flush=True)

    def watch() -> None:
        while not done.wait(every):
            if why:
                stop()  # again: the first may have come before the flowgraph ran
            else:
                look()

    look()
    thread = threading.Thread(target=watch, name="gps-watch", daemon=True)
    thread.start()
    try:
        yield why
    finally:
        done.set()
        thread.join(timeout=5)

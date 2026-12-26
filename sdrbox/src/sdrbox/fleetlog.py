"""One message log: what paired boxes received, kept in this box's own store.

Off for every box until its owner here wants it: `messages: true` in its line of
`remotes:`, or the button on the Fleet page. The other box must allow it too
(`sudo sdrbox fleet share --messages` there), because its log says more than the
last decodes that the Fleet page shows.

After each report the box is asked for the next page of its log (fleetnode.py),
from the message where the last page ended. That place is a row number, the time
of that row, and the identity of the database it is in, and it is stored together
with the messages. So nothing is lost or stored twice when either box restarts,
starts a new database or restores an old copy of one.

What comes in is data from another machine: known fields, right types, bounded
lengths. It goes into a table of its own (store.py), which no map, survey or count
of this box's reception reads. It raises no event here, so it starts no rule and no
alert, and it is not handed on: a box hands out only what it received itself.

A box may add PER_MINUTE messages a minute. It is asked for one page per report, so
catching up after an absence goes on beside everything else and holds up nothing.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from .fleetnode import MAX_DATA_BYTES, MAX_ID, MAX_LABEL, MAX_PAGE_ROWS, MESSAGES_PATH, clip, plain
from .store import KINDS

PER_MINUTE = 3000  # messages from one box
CATCH_UP_DAYS = 7.0  # older ones are not fetched, after an absence or at the start
AHEAD = 300.0  # a message dated further in the future than this is left out
CLOCK_WAIT = 60.0  # clocks further apart: its messages wait until they agree
BACKOFF = 30.0  # after a failed question, doubled each time up to BACKOFF_MAX
BACKOFF_MAX = 900.0
FAILS_WORTH_A_WARNING = 3
SOURCE_RE = re.compile(r"[A-Za-z0-9_-]{1,80}")

TOO_OLD = "its sdrbox is too old to hand out its message log: update it there"
NOT_ALLOWED = (
    "it does not hand out its message log; allow it there with `sudo sdrbox fleet share --messages`"
)
NO_STORE = "this box keeps no messages itself (--no-store)"


@dataclass(frozen=True)
class View:
    """What the Fleet page says about the log of one box."""

    state: str = "off"  # off | new | on | behind | old | refused | clock | nostore | error
    message: str = ""
    behind: int = 0  # rows still to come, at most
    left_out: int = 0  # since this box started: wrong time, or nothing readable
    fails: int = 0  # questions in a row without a page

    @property
    def problem(self) -> str:
        """What the health check should say, or "". The clock has a line of its own there."""
        if self.state in ("old", "refused", "nostore"):
            return self.message
        return self.message if self.fails >= FAILS_WORTH_A_WARNING else ""


@dataclass(frozen=True)
class Page:
    rows: list[dict]
    source: str
    after: int
    at: float | None
    newest: int
    left_out: int


def _time(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if 0 <= value <= 1e15 else None  # False for NaN too


def _row_number(value: Any, low: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= MAX_ID:
        raise ValueError("a row number out of order")
    return value


def tidy_message(raw: dict, since: float, now: float) -> dict | None:
    """A message of another box as it is stored here, or None when it cannot be one."""
    when, station, data = _time(raw.get("time")), raw.get("station"), raw.get("data")
    if when is None or not since <= when <= now + AHEAD:
        return None
    if not isinstance(station, str) or not isinstance(data, dict) or not plain(data):
        return None
    if len(json.dumps(data)) > MAX_DATA_BYTES:
        return None
    kind, ident, label = raw.get("kind"), raw.get("ident"), raw.get("label")
    return {
        "time": when,
        "station": clip(station, 80) or "?",
        "kind": kind if isinstance(kind, str) and kind in KINDS else "other",
        "ident": (clip(ident, 80) or None) if isinstance(ident, str) else None,
        "label": (clip(label, MAX_LABEL) or None) if isinstance(label, str) else None,
        "data": data,
    }


def read_page(body: bytes, source: str, after: int, limit: int, since: float, now: float) -> Page:
    """An answer to "what comes after row `after` of `source`?". Raises ValueError when
    it does not fit the question; a single bad message is only left out."""
    raw = json.loads(body)
    if not isinstance(raw, dict) or not isinstance(raw.get("messages"), list):
        raise ValueError("not a page of messages")
    there = raw.get("source")
    if not isinstance(there, str) or not SOURCE_RE.fullmatch(there):
        raise ValueError("no database named")
    if raw.get("anew") is True:
        after = 0
    elif there != source:
        raise ValueError("another database than the one asked for")
    if len(raw["messages"]) > limit:
        raise ValueError("more messages than asked for")
    rows, last, left_out = [], after, 0
    for item in raw["messages"]:
        if not isinstance(item, dict):
            raise ValueError("not a message")
        last = _row_number(item.get("id"), last + 1)
        row = tidy_message(item, since, now)
        if row is None:
            left_out += 1
        else:
            rows.append(row)
    end = _row_number(raw.get("after"), last)
    return Page(
        rows, there, end, _time(raw.get("at")), _row_number(raw.get("newest"), end), left_out
    )


class BoxLog:
    """Copies the message log of one box into this box's store, a page at a time.
    One thread takes the turns (fleet.Watcher); `view` may be read by any."""

    def __init__(
        self,
        box: str,
        store: Callable[[], Any],
        clock: Callable[[], float] = time.time,
        tick: Callable[[], float] = time.monotonic,
    ):
        self.box = box
        self.store = store
        self.clock = clock
        self.tick = tick
        self.view = View()  # replaced as a whole, never changed
        self._allowance = float(PER_MINUTE)
        self._filled = tick()
        self._not_before = self._filled

    def _say(self, state: str, message: str = "", **more: Any) -> None:
        self.view = replace(self.view, state=state, message=message, **more)

    def off(self) -> None:
        self.view = View()
        self._not_before = self.tick()

    def _cannot(self, report: dict, offset: float | None) -> tuple[str, str] | None:
        """Why there is no point in asking now."""
        if self.store() is None:
            return "nostore", NO_STORE
        if report.get("messages") is None:
            return "old", TOO_OLD
        if not report["messages"]:
            return "refused", NOT_ALLOWED
        if offset is not None and abs(offset) > CLOCK_WAIT:
            return "clock", "its messages wait until the clocks of both boxes agree"
        return None

    def failed(self, message: str) -> None:
        fails = self.view.fails + 1
        self._not_before = self.tick() + min(BACKOFF_MAX, BACKOFF * 2 ** min(fails - 1, 10))
        self._say("error", clip(message), fails=fails)

    def turn(
        self, ask: Callable[[str], tuple[int, bytes]], report: dict, offset: float | None
    ) -> None:
        """Ask for one page and store it, if it is time to. `ask(path)`: (HTTP status, body)."""
        if why := self._cannot(report, offset):
            self._not_before = self.tick()
            self._say(*why, fails=0, behind=0)
            return
        now = self.tick()
        if now < self._not_before:
            return
        self._allowance += (now - self._filled) * PER_MINUTE / 60
        self._allowance, self._filled = min(float(PER_MINUTE), self._allowance), now
        limit = min(MAX_PAGE_ROWS, int(self._allowance))
        if limit < 1:
            return
        store = self.store()
        try:
            self._page(store, ask, limit)
        except sqlite3.Error as exc:
            self.failed(f"cannot store its messages here: {exc}")

    def _page(self, store: Any, ask: Callable[[str], tuple[int, bytes]], limit: int) -> None:
        source, after, at = store.box_cursor(self.box)
        days = min(CATCH_UP_DAYS, store.box_days or CATCH_UP_DAYS)
        since = self.clock() - days * 86400
        place = {} if at is None else {"at": repr(at)}
        asked = {"source": source, "after": after, **place, "since": repr(since), "limit": limit}
        status, body = ask(f"{MESSAGES_PATH}?{urllib.parse.urlencode(asked)}")
        if status != 200:
            self.failed(refusal(status, body))
            return
        try:
            page = read_page(body, source, after, limit, since, self.clock())
        except (ValueError, RecursionError) as exc:
            self.failed(f"its answer is not a page of its message log ({exc})")
            return
        self._allowance -= len(page.rows) + page.left_out
        if page.rows or (page.source, page.after, page.at) != (source, after, at):
            store.add_from_box(self.box, page.rows, page.source, page.after, page.at)
            store.trim_boxes()
        behind = page.newest - page.after
        self._say(
            "behind" if behind else "on",
            behind=behind,
            left_out=self.view.left_out + page.left_out,
            fails=0,
        )


def refusal(status: int, body: bytes) -> str:
    text = ""
    try:
        said = json.loads(body[:2000])
        if isinstance(said, dict) and isinstance(said.get("detail"), str):
            text = clip(said["detail"])
    except (ValueError, RecursionError):
        text = clip(body[:200].decode("utf-8", "replace")) if status == 0 else ""
    if status in (403, 404):
        return NOT_ALLOWED if status == 403 else TOO_OLD
    if status == 0:
        return f"no answer to the question for its messages: {text or 'no reason given'}"
    return text or f"unexpected answer to the question for its messages (HTTP {status})"

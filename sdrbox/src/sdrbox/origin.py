"""Who asked for a change: a person, another box, a program, or a part of sdrbox.

Every way to start a station ends in the Manager, which cannot see who called it.
Whoever starts something says so here first::

    with origin.by("schedule", "meteor-passes"):
        manager.start_station("meteor")

and Manager keeps it with the station (`started_by`). The web server does it for
every request (web.py). A start by somebody who may not know what it would cut
short, one of ASKS, is refused once with a question (manager.RadioKept); a
request that says `radio="take"` has the answer already, one that says "after"
starts when the radio is free again.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from contextvars import ContextVar
from dataclasses import dataclass, field

# Who is asked before a start cuts something short. The rest follows the rules of
# docs/radio-plan.md by itself.
ASKS = frozenset({"person", "box", "program"})
# Starts that put back what somebody else had started: the starter stays the same.
PUTS_BACK = frozenset({"back", "guard", "recovery"})
CHOICES = ("take", "after")


@dataclass
class Origin:
    kind: str = ""  # person box program | schedule booking rule recovery boot tx guard back
    name: str = ""  # which schedule, rule, booking ... or the person, on a box with accounts
    where: str = ""  # address of the computer that asked
    radio: str = ""  # its answer about a radio in use: one of CHOICES
    kept: dict | None = field(default=None, compare=False)  # the question, if one came up
    account: str = ""  # the number of a person's account (accounts.py)

    @property
    def who(self) -> str:
        """The same for one asker: the person if they have a name here, else the computer."""
        return self.account or self.where

    def text(self) -> str:
        """In a few words, for the hand-over log."""
        at = f" ({self.where})" if self.where else ""
        return {
            "person": f"{self.name}{at}" if self.name else f"the dashboard{at}",
            "box": f"another box{at}",
            "program": f"a program{at}",
            "schedule": f"schedule {self.name}",
            "booking": f"booking{f' ({self.name})' if self.name else ''}",
            "rule": f"rule {self.name}",
            "recovery": "automatic recovery",
            "boot": "start at boot",
            "tx": "a transmission",
            "guard": "the end of a transmission",
            "back": f"given back after {self.name}",
        }.get(self.kind, "")


_current: ContextVar[Origin] = ContextVar("sdrbox-origin", default=Origin())  # noqa: B039


def current() -> Origin:
    return _current.get()


@contextlib.contextmanager
def by(
    kind: str, name: str = "", *, where: str = "", radio: str = "", account: str = ""
) -> Iterator[Origin]:
    who = Origin(kind, name, where, radio, account=account)
    token = _current.set(who)
    try:
        yield who
    finally:
        _current.reset(token)

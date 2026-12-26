"""Names in a stations file that somebody wrote by hand.

The dashboard and the command line only make names that fit NAME_RE (editor.py). A file
may hold any other name, and most things work with it. This says which ones are there and
what each of them costs, for `sdrbox check` and for the health check. It is never an error: a file
that works today keeps working.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from . import fleetnode
from .config import Config, Station
from .editor import NAME_RE, NAME_RULE

MAX_LISTED = 20  # in `sdrbox check`
MAX_ROWS = 5  # in the health table
MAX_SHOWN = 60  # characters of one name


@dataclass(frozen=True)
class Odd:
    what: str  # station | radio | schedule | remote
    name: Any
    cost: str  # what does not work with it, "" when nothing is known to fail

    def __str__(self) -> str:
        shown = repr(self.name)
        if len(shown) > MAX_SHOWN:
            shown = shown[:MAX_SHOWN] + "…"
        return f"{self.what} {shown}"


def _not_text(name: Any) -> str:
    """`on:` and `433:` are no text to YAML, and what asks for "433" does not find them."""
    read = "true or false" if isinstance(name, bool) else type(name).__name__
    why = " (on, off, yes and no are)" if isinstance(name, bool) else ""
    return f"YAML reads this name as {read}{why}, not as text: put it in quotes"


def _no_address(name: str) -> bool:
    """A browser or the server changes such a name before it is looked up."""
    return name in (".", "..") or "\n" in name


def _records(st: Station) -> bool:
    return st.run == "recorder" or (st.run == "sdrdsp" and st.extra.get("command") == "record")


def _station(name: Any, st: Station) -> str:
    if not isinstance(name, str):
        return f"the dashboard cannot start, stop or change it. {_not_text(name)}"
    if _no_address(name):
        return "the dashboard cannot start, stop or change it"
    costs = ["the dashboard saves a change to it only under another name"]
    path = f"{fleetnode.REPORT_PATH}/stations/{name}/start"
    if not fleetnode.ACTION_RE.fullmatch(path):
        costs.append("it cannot be started or stopped from another box's Fleet page")
    if "/" in name and _records(st):
        costs.append("its recordings fail unless a schedule starts them")
    return ", and ".join(costs)


def _radio(name: Any, stations: list[Station]) -> str:
    if not isinstance(name, str):
        return f"no station can use it. {_not_text(name)}, here and in `device:`"
    if _no_address(name):
        return "its menu in the dashboard does nothing"
    if any(st.run == "openwebrx" for st in stations):
        if "|" in name:
            return "OpenWebRX+ cannot change to its profiles"
        if "/" in name:
            return "OpenWebRX+ cannot open its page in the settings"
    return ""


def _remote(name: Any) -> str:
    if not isinstance(name, str):
        return f"the dashboard cannot change its settings. {_not_text(name)}"
    if _no_address(name):
        return "the Fleet page cannot start or stop its stations or keep its messages"
    return "`sdrbox fleet join` refuses it, so a new pairing needs another name"


def _section(config: Config, name: str) -> dict:
    found = config.sections.get(name)
    return found if isinstance(found, dict) else {}


def odd(config: Config) -> Iterator[Odd]:
    """Every name that the dashboard's editor would refuse."""

    def fits(name: Any) -> bool:
        return isinstance(name, str) and NAME_RE.fullmatch(name) is not None

    for name, st in config.stations.items():
        if not fits(name):
            yield Odd("station", name, _station(name, st))
    for name in config.devices:
        if not fits(name):
            yield Odd("radio", name, _radio(name, config.stations_for(name)))
    for name in _section(config, "schedules"):
        if not fits(str(name)):  # numbers are fine: the scheduler makes text of them
            cost = (
                "Run now on the Schedule panel does not find it" if _no_address(str(name)) else ""
            )
            yield Odd("schedule", name, cost)
    for name in _section(config, "remotes"):
        if not fits(name):
            yield Odd("remote", name, _remote(name))


def notes(config: Config) -> list[str]:
    """For `sdrbox check`."""
    found = list(odd(config))
    out = [f"{o}: {o.cost or 'it works, but sdrbox itself never makes such a name'}" for o in found]
    if len(out) > MAX_LISTED:
        out = [*out[:MAX_LISTED], f"{len(found) - MAX_LISTED} more names like that"]
    if out:
        out.append(f"names that work everywhere: {NAME_RULE}")
    return out


def health(config: Config) -> list:
    """The ones that cost something, as rows of the health table."""
    from .health import Result

    found = [o for o in odd(config) if o.cost]
    rows = [Result("stations file", "name", "WARN", f"{o}: {o.cost}") for o in found[:MAX_ROWS]]
    if len(found) > MAX_ROWS:
        more = f"{len(found) - MAX_ROWS} more names like that: `sdrbox check` lists them"
        rows.append(Result("stations file", "name", "WARN", more))
    return rows

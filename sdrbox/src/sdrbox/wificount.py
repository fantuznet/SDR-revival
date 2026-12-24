"""How many WiFi networks this box's own card hears, as a number.

For the RF map: NetworkManager (`nmcli`) or, without it, `iw` lists what the
card heard; sdrbox counts the distinct networks and forgets the list. Neither
names nor addresses leave this module. Reading the list needs no privileges.
Asking the card to look again may; then the list of its last look counts.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from collections.abc import Callable
from pathlib import Path

from .processio import bounded_run

TIMEOUT_S = 20.0
MAX_BYTES = 1 << 20
_ADDRESS = "[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"


class WifiError(Exception):
    """Why there is no count, for the dashboard to show."""


def _cards() -> list[str]:
    return sorted(p.parent.name for p in Path("/sys/class/net").glob("*/wireless"))


def _run(argv: list[str], timeout: float):
    # Fixed locale: the lists are parsed.
    env = {**os.environ, "LC_ALL": "C"}
    return bounded_run(argv, timeout, env=env, stdout_limit=MAX_BYTES, stderr_limit=4096)


class Counter:
    def __init__(
        self,
        demo: bool = False,
        run: Callable = _run,
        which: Callable = shutil.which,
        cards: Callable = _cards,
    ):
        self.demo, self._run, self._which, self._cards = demo, run, which, cards
        self._counting = threading.Lock()

    def unavailable(self) -> str | None:
        if self.demo:
            return "this box is simulated: it has no WiFi card to ask"
        if not self._cards():
            return "no WiFi card found on this box"
        if not (self._which("nmcli") or self._which("iw")):
            return "counting needs nmcli or iw on the box (sudo apt install iw)"
        return None

    def _output(self, argv: list[str]) -> str | None:
        try:
            result = self._run(argv, TIMEOUT_S)
        except OSError:
            return None
        failed = result.returncode or result.error or result.timed_out
        return None if failed else result.stdout

    def _lists(self):
        """(tool, its list or None), the best first."""
        if nmcli := self._which("nmcli"):
            show = [nmcli, "-t", "-f", "BSSID", "device", "wifi", "list", "--rescan"]
            for again in ("yes", "no"):
                text = self._output([*show, again])
                # Terse output escapes the colons inside a field.
                yield "nmcli", text if text is None else text.replace("\\:", ":")
        if iw := self._which("iw"):
            for card in self._cards():
                text = self._output([iw, "dev", card, "scan", "dump"])
                yield "iw", text if text is None else re.sub(r"(?m)^BSS ", "", text)

    def count(self) -> dict:
        if why := self.unavailable():
            raise WifiError(why)
        if not self._counting.acquire(blocking=False):
            raise WifiError("a count is under way: wait for it")
        try:
            for tool, text in self._lists():
                if text is not None:
                    heard = {a.lower() for a in re.findall(rf"(?m)^{_ADDRESS}", text)}
                    return {"networks": len(heard), "tool": tool}
        finally:
            self._counting.release()
        raise WifiError("the WiFi card could not be asked (is it switched off or in use?)")

"""How many WiFi networks this box's own card hears, as a number.

For the RF map: NetworkManager (`nmcli`) or, without it, `iw` lists what the
card heard; sdrbox counts the distinct networks and forgets the list. Neither
names nor addresses leave this module. Reading the list needs no privileges.
Asking the card to look again does: NetworkManager allows it to people logged in
at the box, not to a service. Then the list of its last look counts, and says so.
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
# iw writes up to 12 kB about a network with everything WiFi 7 can announce, and
# the kernel keeps up to 1000 networks.
MAX_BYTES = 16 << 20
# NetworkManager's reasons not to look again that mean it has just done so.
JUST_LOOKED = re.compile(r"(?i)previous scan|already scanning")
_ADDRESS = "[0-9A-Fa-f]{2}(?::[0-9A-Fa-f]{2}){5}"
BANDS = (("2.4", 2400, 2500), ("5", 4900, 5925), ("6", 5925, 7125))  # GHz, and MHz from and to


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

    def _ask(self, *argv: str):
        """(whether it worked, what it printed, what it complained about)"""
        try:
            result = self._run(list(argv), TIMEOUT_S)
        except OSError:
            return False, "", ""
        failed = result.returncode or result.error or result.timed_out
        return not failed, result.stdout, getattr(result, "stderr", "") or ""

    def _bands(self, cards: list[str]) -> list[str]:
        """The bands these cards can hear, in GHz: a network on another one is not counted.

        Empty when nothing tells. Channels that the country's rules close do not count."""
        heard = set()
        for card in cards:
            if iw := self._which("iw"):
                _, text, _ = self._ask(iw, "dev", card, "info")
                if phy := re.search(r"(?m)^\s*wiphy (\d+)$", text):
                    _, text, _ = self._ask(iw, f"phy#{phy[1]}", "info")
                    for mhz in re.findall(r"(?m)^\s*\* (\d+)(?:\.\d+)? MHz(?!.*disabled)", text):
                        heard |= {name for name, low, high in BANDS if low <= int(mhz) < high}
                    continue
            if nmcli := self._which("nmcli"):
                show = ("-t", "-f", "WIFI-PROPERTIES", "device", "show", card)
                _, text, _ = self._ask(nmcli, *show)
                found = re.findall(r"(?m)^WIFI-PROPERTIES\.(\d)GHZ:yes$", text)
                heard |= {"2.4" if band == "2" else band for band in found}
        return [name for name, _, _ in BANDS if name in heard]

    def _lists(self):
        """(tool, the addresses it lists, whether the card heard them just now, the cards
        asked), the best first."""
        cards = self._cards()
        if nmcli := self._which("nmcli"):
            # `list --rescan yes` shows the old list, and calls it a success, when
            # this user may not have the card look again: so ask for that first.
            looked, _, why = self._ask(nmcli, "device", "wifi", "rescan")
            fresh = looked or JUST_LOOKED.search(why) is not None
            again = "yes" if fresh else "no"
            show = ("-t", "-f", "BSSID", "device", "wifi", "list", "--rescan", again)
            worked, text, _ = self._ask(nmcli, *show)
            if worked:  # terse output escapes the colons inside a field
                yield (
                    "nmcli",
                    re.findall(rf"(?m)^{_ADDRESS}", text.replace("\\:", ":")),
                    fresh,
                    cards,
                )
        if iw := self._which("iw"):
            for card in cards:
                fresh, text, _ = self._ask(iw, "dev", card, "scan")  # as root only
                worked = fresh
                if not fresh:
                    worked, text, _ = self._ask(iw, "dev", card, "scan", "dump")
                    # The kernel forgets a network half a minute after it was last
                    # heard. Only the one the card is connected to stays.
                    fresh = re.search(rf"(?m)^BSS {_ADDRESS}(?!.*associated)", text) is not None
                if worked:
                    yield "iw", re.findall(rf"(?m)^BSS ({_ADDRESS})", text), fresh, [card]

    def count(self) -> dict:
        """{"networks", "tool", "fresh": False when it is the card's last list,
        "bands": what the card can hear, if known}"""
        if why := self.unavailable():
            raise WifiError(why)
        if not self._counting.acquire(blocking=False):
            raise WifiError("a count is under way: wait for it")
        old = False
        try:
            for tool, addresses, fresh, cards in self._lists():
                heard = {a.lower() for a in addresses}
                if fresh or len(heard) > 1:
                    count = {"networks": len(heard), "tool": tool, "fresh": fresh}
                    bands = self._bands(cards)
                    return {**count, "bands": bands} if bands else count
                old = True  # nothing, or only the network the card is connected to
        finally:
            self._counting.release()
        if old:
            raise WifiError(
                "sdrbox may not ask the card to look again, and its last list is empty or only "
                "holds the network it is connected to (docs/rf-map.md, WiFi networks)"
            )
        raise WifiError("the WiFi card could not be asked (is it switched off or in use?)")

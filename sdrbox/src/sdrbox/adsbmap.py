"""Whether the aircraft map (tar1090 container) runs and gets the traffic.

sdrbox starts neither Docker nor the map, and has no Docker rights. It asks the
map's own web server on this computer for the aircraft it draws and compares
the message count with the merged readsb's. An old BEASTPORT in adsb/.env or a
firewall between container and host leaves an empty map that looks healthy.
"""

from __future__ import annotations

import http.client
import json
import math
import time
from collections.abc import Callable
from typing import Any

INTERVAL = 30.0
TIMEOUT = 2.0
MAX_BYTES = 8 * 1024 * 1024
MAX_AIRCRAFT = 10_000
MIN_NEW = 20  # messages the map must miss: one or two may still be on their way
STALE_S = 60.0  # the map's readsb writes the file every second
PATH = "/data/aircraft.json"

HINTS = {
    "no data": "the map runs but gets none of the aircraft received here: "
    "sudo scripts/06-adsb.sh writes its settings again and restarts it",
    "stale": "the map's web page answers but its receiver stopped: docker restart tar1090",
}


class NotAMap(ValueError):
    pass


def fetch(port: int) -> dict[str, Any]:
    """The map's aircraft.json. OSError: nothing answers. NotAMap: something else does."""
    end = time.monotonic() + TIMEOUT
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=TIMEOUT)
    try:
        conn.connect()
        try:
            conn.request("GET", PATH)
            answer = conn.getresponse()
            if answer.status != 200:
                raise NotAMap(f"HTTP {answer.status}")
            body = bytearray()
            while chunk := answer.read1(65536):
                body += chunk
                if len(body) > MAX_BYTES or time.monotonic() > end:
                    raise NotAMap("the answer is too long or too slow")
            return _checked(json.loads(body))
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            raise NotAMap(str(exc)) from None
    finally:
        conn.close()


def _checked(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise NotAMap("not an aircraft list")
    aircraft = doc.get("aircraft", [])
    if not isinstance(aircraft, list) or len(aircraft) > MAX_AIRCRAFT:
        raise NotAMap("not an aircraft list")
    now, messages = (_number(doc.get(key)) for key in ("now", "messages"))
    if now is None or messages is None:
        raise NotAMap("not an aircraft list")
    return {"now": now, "messages": messages, "aircraft": len(aircraft)}


def _number(value: Any) -> float | None:
    good = isinstance(value, int | float) and not isinstance(value, bool)
    return float(value) if good and math.isfinite(value) else None


class MapWatch:
    """Looks at the map now and then. One background thread calls it."""

    def __init__(self, port: int):
        self.port = port
        self.state = "unknown"
        self.aircraft: int | None = None
        self._next = 0.0
        self._last: tuple[float, float] | None = None  # (map, merged readsb) messages

    def poll(self, now: float, merged_messages: Callable[[], float | None]) -> None:
        if now >= self._next:
            self._next = now + INTERVAL
            self.check(now, merged_messages())

    def check(self, now: float, merged_messages: float | None) -> None:
        last, self._last, self.aircraft = self._last, None, None
        try:
            doc = fetch(self.port)
        except NotAMap:
            self.state = "not a map"
            return
        except OSError:
            self.state = "off"
            return
        self.aircraft = doc["aircraft"]
        if now - doc["now"] > STALE_S:
            self.state = "stale"
            return
        self.state = "running"
        if merged_messages is None:
            return
        self._last = (doc["messages"], merged_messages)
        if last and doc["messages"] == last[0] and merged_messages - last[1] >= MIN_NEW:
            self.state = "no data"

    def report(self) -> dict[str, Any]:
        return {"state": self.state, "port": self.port, "aircraft": self.aircraft}

    def problem(self) -> str | None:
        """What is wrong with a map that answers, or None. No map at all is a choice."""
        if self.state == "not a map":
            return (
                f"port {self.port} answers, but not with the aircraft map: another program has it"
            )
        return HINTS.get(self.state)

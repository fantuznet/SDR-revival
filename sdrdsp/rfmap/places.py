"""Find a place by its name with OpenStreetMap's geocoder, Nominatim.

Asked once per search that somebody starts: the server's usage policy forbids
autocomplete and more than one question a second
(https://operations.osmfoundation.org/policies/nominatim/). The question holds
the typed name and nothing about the box. Neither names nor answers are kept.
"""

from __future__ import annotations

import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from .sources import USER_AGENT

URL = "https://nominatim.openstreetmap.org/search"
CREDIT = "Place search: Nominatim, © OpenStreetMap contributors"
LIMIT = 6
LONGEST = 120  # characters asked for
NAME = 160  # characters shown
MAX_BYTES = 256 << 10
TIMEOUT_S = 15


def _text(value, limit: int) -> str:
    return "".join(c for c in value if c.isprintable())[:limit] if isinstance(value, str) else ""


def _place(row) -> dict | None:
    try:
        lat, lon = float(row["lat"]), float(row["lon"])
        name = _text(row["display_name"], NAME)
    except (KeyError, TypeError, ValueError):
        return None
    if not (name and abs(lat) <= 90 and abs(lon) <= 180):
        return None
    kind = _text(row.get("addresstype"), 40).replace("_", " ")
    return {"name": name, "kind": kind, "lat": round(lat, 6), "lon": round(lon, 6)}


def search(name, opener: Callable | None = None) -> list[dict]:
    """Up to LIMIT places called `name`, best match first."""
    asked = re.sub(" +", " ", name.strip()) if isinstance(name, str) else ""
    if not (2 <= len(asked) <= LONGEST and asked.isprintable()):
        raise ValueError(f"type the name of a place, 2 to {LONGEST} characters")
    query = urllib.parse.urlencode({"q": asked, "format": "jsonv2", "limit": LIMIT})
    request = urllib.request.Request(f"{URL}?{query}", headers={"User-Agent": USER_AGENT})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=TIMEOUT_S) as reply:
            data = reply.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"the place search answered HTTP {exc.code}: try again later") from None
    except (OSError, http.client.HTTPException):
        raise ValueError("could not reach the place search (offline?)") from None
    try:
        rows = json.loads(data) if len(data) <= MAX_BYTES else None
    except (ValueError, RecursionError):
        rows = None
    if not isinstance(rows, list):
        raise ValueError("could not understand the place search's answer")
    return [place for row in rows if (place := _place(row))][:LIMIT]

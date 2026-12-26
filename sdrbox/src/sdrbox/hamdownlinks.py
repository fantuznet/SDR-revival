"""On-demand, receive-only SatNOGS DB catalogue for a predicted satellite."""

from __future__ import annotations

import http.client
import json
import math
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from copy import deepcopy
from time import monotonic, time

ENDPOINT = "https://db.satnogs.org/api/transmitters/"
MAX_BYTES = 256 * 1024
MAX_ROWS = 256
MAX_DEPTH = 16
MAX_DOWNLINKS = 32
MAX_DRIFT = 100_000
MIN_HZ = 9_000
MAX_HZ = 6_000_000_000
IO_TIMEOUT = 5
TOTAL_TIMEOUT = 10
MAX_SATELLITES = 24
TTL = 6 * 3600
COOLDOWN = 3
FAILURE_COOLDOWN = 30
UNAVAILABLE = 75  # Worker exit for a temporary failure, distinct from invalid data.


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _download(norad: int) -> bytes:
    request = urllib.request.Request(
        f"{ENDPOINT}?satellite__norad_cat_id={norad}&format=json",
        headers={
            "User-Agent": "sdrbox",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(request, timeout=IO_TIMEOUT) as response:
            if (
                response.status != 200
                or response.headers.get_content_type() != "application/json"
                or response.headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                raise ValueError
            length = response.headers.get("Content-Length")
            if length is not None and not 0 < int(length) <= MAX_BYTES:
                raise ValueError
            body = response.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES or (length is not None and len(body) != int(length)):
                raise ValueError
            body.decode("utf-8")  # reject invalid text before crossing the binary pipe
            return body
    except urllib.error.HTTPError as exc:
        exc.close()
        raise


def _fetch(norad: int) -> str:
    # Socket timeouts alone cannot bound DNS resolution or a trickling peer.
    # The isolated worker needs only the standard library, including on Windows.
    from .processio import bounded_run

    result = bounded_run(
        [sys.executable, "-I", "-S", __file__],
        env={**os.environ, "SDRBOX_SATNOGS_NORAD": str(norad)},
        timeout=TOTAL_TIMEOUT,
        stdout_limit=MAX_BYTES,
        stderr_limit=4096,
    )
    if result.timed_out:
        raise TimeoutError
    if result.returncode == UNAVAILABLE and not result.error:
        raise ConnectionError
    if result.error or result.returncode:
        raise ValueError
    return result.stdout


def _label(raw: object, limit: int) -> str:
    if not isinstance(raw, str):
        return ""
    # Strip control/bidi characters and escaped surrogate code points too.
    return "".join(c if c.isprintable() else " " for c in raw[:limit]).strip()


def _parse(norad: int, raw: str) -> dict:
    # Bound recursive JSON decoding independently of the interpreter stack
    # limit. Brackets inside quoted descriptions are ordinary text.
    depth = 0
    quoted = escaped = False
    for c in raw:
        if escaped:
            escaped = False
        elif quoted and c == "\\":
            escaped = True
        elif c == '"':
            quoted = not quoted
        elif not quoted and c in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                raise ValueError
        elif not quoted and c in "]}":
            depth -= 1
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise ValueError
    unique = {}
    for row in rows:
        if (
            not isinstance(row, dict)
            or type(row.get("norad_cat_id")) is not int
            or row["norad_cat_id"] != norad
            or row.get("alive") is not True
            or row.get("status") != "active"
            or row.get("unconfirmed") is not False
        ):
            continue
        low, high = row.get("downlink_low"), row.get("downlink_high")
        if type(low) is not int or not MIN_HZ <= low <= MAX_HZ:
            continue
        if high is not None and (type(high) is not int or not low <= high <= MAX_HZ):
            continue
        mode = _label(row.get("mode"), 24)
        key = (low, high or low, mode.casefold())
        # Different uplinks can share a single receive channel. Prefer a record
        # explicitly listed under the amateur service when both are available.
        amateur = row.get("service") == "Amateur"
        if key not in unique or (amateur and not unique[key][0]):
            link = {
                "freq": low,
                "high": high if high != low else None,
                "mode": mode,
                "description": _label(row.get("description"), 120),
            }
            # Observers note how far off a transmitter really is, in parts per billion.
            drift = row.get("downlink_drift")
            if type(drift) is int and 0 < abs(drift) <= MAX_DRIFT:
                link["drift_hz"] = round(low * drift / 1e9)
            unique[key] = (amateur, link)
    ordered = sorted(unique, key=lambda k: (not unique[k][0], k))
    note = "SatNOGS DB lists active downlinks. Reception is unverified."
    if not ordered:
        note = "No confirmed active SatNOGS DB downlinks between 9 kHz and 6 GHz."
    elif len(ordered) > MAX_DOWNLINKS:
        note += f" Showing {MAX_DOWNLINKS} of {len(ordered)}, amateur service first."
    return {
        "norad": norad,
        "fetched": time(),
        "downlinks": [unique[k][1] for k in ordered[:MAX_DOWNLINKS]],
        "note": note,
    }


class Catalogue:
    """One per dashboard. Cache hits never wait behind a remote request."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cache: OrderedDict[int, tuple[float, dict]] = OrderedDict()
        self._busy = False
        self._retry = 0.0

    def lookup(self, norad: int) -> dict:
        if type(norad) is not int or not 1 <= norad <= 999_999_999:
            raise LookupError("Choose a valid NORAD catalogue number.")
        with self._lock:
            now = monotonic()
            entry = self._cache.get(norad)
            if entry and now < entry[0]:
                self._cache.move_to_end(norad)
                return deepcopy(entry[1])
            if self._busy:
                raise LookupError("A SatNOGS lookup is in progress. Please try again shortly.")
            if now < self._retry:
                raise LookupError(
                    f"Wait {math.ceil(self._retry - now)} s before another SatNOGS lookup."
                )
            self._busy = True

        result = None
        try:
            result = _parse(norad, _fetch(norad))
            return deepcopy(result)
        except (ValueError, RecursionError, OSError, subprocess.SubprocessError):
            raise LookupError(
                f"SatNOGS DB is unavailable or returned invalid data. Try again in {FAILURE_COOLDOWN} seconds."
            ) from None
        finally:
            with self._lock:
                now = monotonic()
                self._busy = False
                self._retry = now + (FAILURE_COOLDOWN if result is None else COOLDOWN)
                if result is not None:
                    self._cache[norad] = (now + TTL, result)
                    self._cache.move_to_end(norad)
                    if len(self._cache) > MAX_SATELLITES:
                        self._cache.popitem(last=False)


def _worker() -> int:
    try:
        identifier = os.environ.get("SDRBOX_SATNOGS_NORAD", "")
        if not 1 <= len(identifier) <= 9 or not identifier.isascii() or not identifier.isdecimal():
            raise ValueError
        number = int(identifier)
        if number == 0:
            raise ValueError
        body = _download(number)
    except urllib.error.HTTPError as exc:
        return UNAVAILABLE if exc.code in (408, 429) or 500 <= exc.code < 600 else 1
    except (OSError, http.client.IncompleteRead):
        return UNAVAILABLE
    except (ValueError, http.client.HTTPException):
        return 1
    sys.stdout.buffer.write(body)
    return 0


if __name__ == "__main__":
    sys.exit(_worker())

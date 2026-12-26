"""HearHam's worldwide receive directory. No station data goes to the provider."""

from __future__ import annotations

import errno
import http.client
import json
import os
import stat
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import repeaters

ENDPOINT = "https://hearham.com/api/repeaters/v1"
MAX_BYTES = 24 << 20
CACHE_BYTES = 8 << 20
MAX_ROW_BYTES = 16 << 10
MAX_ROWS = 50_000
IO_TIMEOUT = 10
DOWNLOAD_ERROR = "could not download the HearHam directory"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _unique_fields(pairs):
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("duplicate HearHam field")
    return record


def _invalid_constant(value):
    raise ValueError("invalid HearHam number")


def _rows(stream, length):
    """Read one flat JSON object at a time, including strings spanning reads."""
    decoder = json.JSONDecoder(object_pairs_hook=_unique_fields, parse_constant=_invalid_constant)
    total = count = 0
    row = bytearray()
    quoted = escaped = False
    # Outside a row only whitespace and these delimiters are legal.
    expect = b"["
    while chunk := stream.read(min(65536, MAX_BYTES + 1 - total)):
        total += len(chunk)
        if total > MAX_BYTES:
            raise ValueError("HearHam directory exceeds 24 MiB")
        for c in chunk:
            if not row:
                if c in b" \t\r\n":
                    continue
                if c not in expect:
                    raise ValueError("invalid HearHam directory")
                if c == ord("{"):
                    count += 1
                    if count > MAX_ROWS:
                        raise ValueError("too many HearHam records")
                    row.append(c)
                else:
                    expect = b"" if c == ord("]") else b"{"
                continue
            if len(row) >= MAX_ROW_BYTES:
                raise ValueError("HearHam record too large")
            row.append(c)
            if escaped:
                escaped = False
            elif quoted and c == ord("\\"):
                escaped = True
            elif c == ord('"'):
                quoted = not quoted
            elif not quoted:
                if c in b"[{]":
                    raise ValueError("expected flat HearHam records")
                if c == ord("}"):
                    yield decoder.decode(row.decode("utf-8"))
                    row.clear()
                    expect = b",]"
    if expect or row or (length is not None and total != length):
        raise ValueError("incomplete HearHam directory")


def _listing(raw):
    """Keep public listings marked operational. The output is already in Hz.

    offset is Hz to the repeater's input. encode is the tone that opens it (for
    DMR its colour code, "CC1") and decode the tone it sends, both as text.
    """
    name, mode = raw.get("callsign"), raw.get("mode")
    lat, lon, freq = raw.get("latitude"), raw.get("longitude"), raw.get("frequency")
    access = raw.get("restriction")
    if (
        type(raw.get("operational")) is not int
        or raw["operational"] != 1
        or not isinstance(access, str)
        or access.strip()
    ):
        return None
    site = _channel(name, mode, lat, lon, freq)
    if site:
        code = raw.get("encode")
        site.update(
            repeaters.details(
                freq,
                shift=raw.get("offset"),
                tone=code,
                tone_out=raw.get("decode"),
                cc=code if isinstance(code, str) and code.strip()[:2].upper() == "CC" else None,
            )
        )
    return site


def _channel(name, mode, lat, lon, freq, beacon=False):
    if (
        not isinstance(name, str)
        or not isinstance(mode, str)
        or type(lat) not in (int, float)
        or type(lon) not in (int, float)
        or not (-90 <= lat <= 90 and -180 <= lon <= 180)
        or (lat == 0 and lon == 0)
        or type(freq) is not int
        or not repeaters.MIN_HZ <= freq <= (repeaters.MAX_BEACON_HZ if beacon else repeaters.MAX_HZ)
    ):
        return None
    name, mode = name.strip(), mode.strip()
    if (
        not 1 <= len(name) <= repeaters.MAX_LABEL
        or not any(c.isalnum() for c in name)
        or len(mode) > 24
        or not (name + mode).isprintable()
    ):
        return None
    return dict(name=name, lat=lat, lon=lon, freq=freq, mode=mode)


def _parse(stream, length=None) -> list[dict]:
    unique = {}
    for raw in _rows(stream, length):
        site = _listing(raw)
        if not site:
            continue
        previous = unique.setdefault(repeaters.key(site), site)
        if site["mode"] != previous["mode"]:
            modes = dict.fromkeys((previous["mode"] + "/" + site["mode"]).split("/"))
            combined = "/".join(filter(None, modes))
            if len(combined) <= 24:
                previous["mode"] = combined
        # One listing gives the FM tone, the other the DMR colour code.
        for name, value in site.items():
            previous.setdefault(name, value)
    if not unique:
        raise ValueError("no usable HearHam listings")
    return list(unique.values())


def _open(request):
    """Retry one lost connection before a response, inside the same worker deadline."""
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        return opener.open(request, timeout=IO_TIMEOUT)
    except urllib.error.HTTPError:
        raise
    except OSError as exc:
        cause = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if not isinstance(cause, (TimeoutError, ConnectionResetError)) and getattr(
            cause, "errno", None
        ) not in (errno.ENETUNREACH, errno.EHOSTUNREACH):
            raise
    time.sleep(1)
    return opener.open(request, timeout=IO_TIMEOUT)


def fetch(url, parse, name, limit=None):
    """Read at most one response body. Never return a partial feed."""
    limit = limit or MAX_BYTES
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "sdrbox",
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        },
    )
    try:
        with _open(request) as response:
            headers = response.headers
            if (
                response.status != 200
                or headers.get_content_type() != "application/json"
                or headers.get("Content-Encoding", "identity").lower() != "identity"
            ):
                raise ValueError(f"unexpected {name} response")
            length = headers.get("Content-Length")
            if length is not None:
                if not length.isascii() or not length.isdecimal() or len(length) > 10:
                    raise ValueError(f"invalid {name} content length")
                length = int(length)
                if not 0 < length <= limit:
                    raise ValueError(f"invalid {name} response size")
            return parse(response, length)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise ValueError(f"{name} returned HTTP {exc.code}") from None
    except (OSError, http.client.HTTPException) as exc:
        raise ValueError(f"could not download the {name} directory") from exc


def download() -> list[dict]:
    return fetch(ENDPOINT, _parse, "HearHam")


def cached(folder: Path, source: str = "hearham"):
    """Read only a complete regular snapshot. A bad feed never hides CSV or OSM sites."""
    path = folder / f"{source}.json"
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            return
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= CACHE_BYTES:
                return
            data = stream.read(CACHE_BYTES + 1)
            if len(data) != info.st_size:
                return
        rows = json.loads(data.decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        site = _channel(
            row.get("name"),
            row.get("mode", ""),
            row.get("lat"),
            row.get("lon"),
            row.get("freq"),
            row.get("kind") == "beacon",
        )
        if site:
            yield {**site, **repeaters.checked(row), "source": source}

"""Bearings from a direction finder, for the fox hunt (foxhunt.py, docs/tracks.md).

None of the box's own radios can measure a direction by itself. A separate
unit can, and two kinds of them say it in a way that is easy to read:

    KrakenSDR   five coherent receivers. Its software writes one line of text
                per channel to DOA_value.html, served on port 8081: time (ms),
                bearing, confidence, power, frequency, array, latency, station,
                latitude, longitude, heading, and the whole pattern.
    Doppler     a Doppler unit with the "Agrelo" serial format, `%BBB/Q` or
                `%BBB/Q/SS`: bearing 000 to 359, quality 0 (poor) to 8 or 9,
                and an optional signal level. A GPS on the same line may add
                $..RMC sentences.

Both give the bearing against the front of the antenna, clockwise. The heading
of the antenna turns it into one against north: the one the unit reports (a
KrakenSDR, or the GPS course while driving), plus `heading:` from the stations
file for how the antenna is mounted.

    direction_finder: {kraken: 192.168.1.30}
    direction_finder: {serial: /dev/ttyUSB0, baud: 4800, heading: 90, min_quality: 5}

Read only: nothing is sent to the unit.
"""

from __future__ import annotations

import functools
import math
import os
import re
import select
import stat
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

SECTION = "direction_finder"
KRAKEN_PORT, KRAKEN_PAGE = 8081, "DOA_value.html"
BAUDS = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200)
MIN_QUALITY = {"kraken": 3.0, "serial": 4.0}
TAKE_SECONDS = 4.0  # one bearing is the mean of this long
POLL = 0.5  # seconds between two looks at the KrakenSDR's page
HTTP_TIMEOUT = 2.0
MAX_PAGE = 128 * 1024  # 16 channels with their patterns are about 45 KB
MAX_SERIAL = 64 * 1024
MAX_LINE = 256
NEAR_HZ = 50e3  # a KrakenSDR channel this near the fox is the fox's
MAX_SPREAD = 30.0  # degrees: beyond this the bearings do not agree
MOVING_KNOTS = 3.0  # a GPS course means nothing below walking speed

AUTO_EVERY = 5.0  # seconds between two automatic bearings
AUTO_SECONDS = 2 * 3600.0
AUTO_KEEP = 300  # readings one automatic run may add
AUTO_TURN, AUTO_MOVE, AUTO_REPEAT = 5.0, 30.0, 300.0  # degrees, metres, seconds


class FinderError(Exception):
    """Why there is no bearing, for the person at the panel."""


@dataclass(frozen=True)
class Finder:
    kind: str  # "kraken" or "serial"
    target: str  # the page's address, or the serial port
    baud: int = 4800
    heading: float = 0.0
    min_quality: float = 0.0

    @property
    def name(self) -> str:
        return "KrakenSDR" if self.kind == "kraken" else "Doppler finder"


@dataclass(frozen=True)
class Sample:
    bearing: float  # degrees clockwise from north
    quality: float
    lat: float | None = None
    lon: float | None = None


def _number(section: dict, key: str, low: float, high: float, default: float) -> float:
    value = section.get(key, default)
    if type(value) not in (int, float) or not low <= value <= high:
        raise ValueError(f"{SECTION}: {key} must be a number from {low:g} to {high:g}")
    return float(value)


def _page(address: object) -> str:
    if not isinstance(address, str) or not 0 < len(address) <= 200:
        raise ValueError(f"{SECTION}: kraken needs an address, for example 192.168.1.30")
    parts = urlsplit(address if "://" in address else f"http://{address}")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"{SECTION}: kraken has a bad port in {address!r}") from None
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.username:
        raise ValueError(f"{SECTION}: kraken must be HOST, HOST:PORT or an http address")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        return address  # a full address of the page itself
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    return f"{parts.scheme}://{host}:{port or KRAKEN_PORT}/{KRAKEN_PAGE}"


def parse(section: object) -> Finder | None:
    """The `direction_finder:` section; ValueError says what is wrong with it."""
    if section in (None, False, {}):
        return None
    if not isinstance(section, dict):
        raise ValueError(f"{SECTION}: give kraken: ADDRESS or serial: /dev/ttyUSB0")
    known = {"kraken", "serial", "baud", "heading", "min_quality"}
    if unknown := sorted(str(k) for k in set(section) - known):
        raise ValueError(
            f"{SECTION}: unknown {', '.join(unknown)}; known: {', '.join(sorted(known))}"
        )
    if ("kraken" in section) == ("serial" in section):
        raise ValueError(f"{SECTION}: give either kraken: or serial:")
    kind = "kraken" if "kraken" in section else "serial"
    heading = _number(section, "heading", -360, 360, 0.0)
    quality = _number(section, "min_quality", 0, 100, MIN_QUALITY[kind])
    if kind == "kraken":
        if "baud" in section:
            raise ValueError(f"{SECTION}: baud belongs to serial:")
        return Finder(kind, _page(section["kraken"]), heading=heading, min_quality=quality)
    port = section["serial"]
    if not isinstance(port, str) or not re.fullmatch(r"/dev/[\w./:\-]{1,120}", port, re.ASCII):
        raise ValueError(f"{SECTION}: serial needs a port such as /dev/ttyUSB0")
    if ".." in port:
        raise ValueError(f"{SECTION}: serial needs a port such as /dev/ttyUSB0")
    baud = section.get("baud", 4800)
    if baud not in BAUDS or isinstance(baud, bool):
        raise ValueError(f"{SECTION}: baud must be one of {', '.join(map(str, BAUDS))}")
    return Finder(kind, port, baud, heading, quality)


# -- what the units say -------------------------------------------------------


def agrelo(line: str) -> tuple[float, int] | None:
    """Bearing and quality of one `%BBB/Q` or `%BBB/Q/SS` line, else None."""
    m = re.fullmatch(r"%?(\d{3})/(\d)(?:/\d{2})?", line.strip(), re.ASCII)
    if m is None or int(m[1]) > 360:
        return None
    return float(int(m[1]) % 360), int(m[2])


def rmc(line: str) -> tuple[float, float, float | None] | None:
    """Latitude, longitude and course of an NMEA RMC sentence with a fix.

    The course is None below walking speed, where a receiver makes it up."""
    m = re.fullmatch(r"\$(G[A-Z]RMC,[^*\r\n]{10,90})\*([0-9A-Fa-f]{2})", line.strip())
    if m is None:
        return None
    check = 0
    for c in m[1].encode():
        check ^= c
    f = m[1].split(",")
    if check != int(m[2], 16) or len(f) < 9 or f[2] != "A":
        return None
    try:
        lat = int(f[3][:2]) + float(f[3][2:]) / 60
        lon = int(f[5][:3]) + float(f[5][3:]) / 60
        course = float(f[8]) if f[8] and float(f[7] or 0) >= MOVING_KNOTS else None
    except ValueError:
        return None
    if lat > 90 or lon > 180 or f[4] not in "NS" or f[6] not in "EW":
        return None
    return -lat if f[4] == "S" else lat, -lon if f[6] == "W" else lon, course


def kraken(text: str) -> list[dict]:
    """The channels on a KrakenSDR's page. FinderError when it is another format."""
    if text.lstrip().startswith("<"):
        raise FinderError("Set the KrakenSDR's output format to Kraken App.")
    out = []
    for line in text.splitlines()[:16]:
        f = [x.strip() for x in line.split(",", 13)]
        if len(f) < 13:
            continue
        try:
            stamp, bearing, quality, _power, freq = (float(x) for x in f[:5])
            lat, lon, heading = (float(x) for x in f[8:11])
        except ValueError:
            continue
        numbers = (stamp, bearing, quality, freq, lat, lon, heading)
        if not all(map(math.isfinite, numbers)) or abs(lat) > 90 or abs(lon) > 180:
            continue
        # The page counts the bearing from the array. Its own maps add the heading.
        out.append(
            {
                "stamp": stamp, "bearing": (bearing + heading) % 360, "quality": quality,
                "freq": freq, "lat": lat, "lon": lon,
            }
        )  # fmt: skip
    return out


def mean(samples: list[Sample]) -> tuple[float, float]:
    """Mean bearing weighted by quality, and the spread around it in degrees."""
    weights = [max(s.quality, 0.1) for s in samples]
    east = sum(w * math.sin(math.radians(s.bearing)) for w, s in zip(weights, samples, strict=True))
    north = sum(
        w * math.cos(math.radians(s.bearing)) for w, s in zip(weights, samples, strict=True)
    )
    length = min(1.0, math.hypot(east, north) / sum(weights))
    spread = math.degrees(math.sqrt(-2 * math.log(length))) if length > 0 else 180.0
    return math.degrees(math.atan2(east, north)) % 360, min(spread, 180.0)


# -- reading them -------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@functools.cache
def _opener() -> urllib.request.OpenerDirector:
    """No proxy, no redirect. Kept: a new one loads the system's certificates every time."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def fetch(url: str) -> str:
    """The page, from the address in the stations file only."""
    try:
        with _opener().open(url, timeout=HTTP_TIMEOUT) as answer:
            data = answer.read(MAX_PAGE + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise FinderError(f"The KrakenSDR answers {exc.code}. Check its address.") from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", None) or exc
        raise FinderError(f"The KrakenSDR does not answer: {str(reason)[:120]}") from None
    if len(data) > MAX_PAGE:
        raise FinderError("The KrakenSDR's page is too long. Check the address.")
    return data.decode("utf-8", "replace")


def _kraken_samples(
    finder: Finder, freq: float, seconds: float, stop: threading.Event, get: Callable[[str], str]
) -> list[Sample]:
    out: list[Sample] = []
    # The page keeps its last lines when the signal is gone, and its clock may
    # be off. Only what changes while we look was just received.
    seen: dict[float, float] | None = None
    # So one look is never enough, however slow the page is.
    end = time.monotonic() + seconds
    others: list[float] = []
    while True:
        rows = kraken(get(finder.target))
        near = [r for r in rows if abs(r["freq"] - freq) <= NEAR_HZ]
        if rows and not near:
            others = sorted(r["freq"] for r in rows)
        if near:
            best = min(near, key=lambda r: abs(r["freq"] - freq))
            if seen is not None and seen.get(best["freq"]) != best["stamp"]:
                placed = bool(best["lat"] or best["lon"])  # 0, 0: no position set
                out.append(
                    Sample(
                        (best["bearing"] + finder.heading) % 360,
                        best["quality"],
                        best["lat"] if placed else None,
                        best["lon"] if placed else None,
                    )
                )
        last = seen is not None and time.monotonic() >= end
        seen = {r["freq"]: r["stamp"] for r in rows}
        if last or stop.wait(POLL):
            break
    if not out and others:
        tuned = ", ".join(f"{f / 1e6:.4f}" for f in others[:4])
        raise FinderError(f"The KrakenSDR listens on {tuned} MHz, not on the fox's frequency.")
    return out


def _open_serial(path: str, baud: int) -> int:
    try:
        import termios
    except ImportError:
        raise FinderError("A serial direction finder needs Linux.") from None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except PermissionError:
        raise FinderError(f"No access to {path}: add the sdrbox user to dialout.") from None
    except OSError as exc:
        raise FinderError(f"Cannot open {path}: {exc.strerror}") from None
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            raise FinderError(f"{path} is no serial port.")
        speed = getattr(termios, f"B{baud}")
        attrs = termios.tcgetattr(fd)
        attrs[0] = attrs[1] = attrs[3] = 0  # raw: no translation, no echo
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[4] = attrs[5] = speed
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIFLUSH)  # what waited there is old
    except termios.error:
        os.close(fd)
        raise FinderError(f"{path} is no serial port.") from None
    except BaseException:
        os.close(fd)
        raise
    return fd


def _serial_samples(finder: Finder, seconds: float, stop: threading.Event) -> list[Sample]:
    fd = _open_serial(finder.target, finder.baud)
    out: list[Sample] = []
    lat = lon = None
    course = 0.0
    total, rest = 0, b""
    end = time.monotonic() + seconds
    try:
        while (left := end - time.monotonic()) > 0 and total < MAX_SERIAL and not stop.is_set():
            if not select.select([fd], [], [], min(left, 0.25))[0]:
                continue
            try:
                data = os.read(fd, 4096)
            except BlockingIOError:
                continue
            except OSError as exc:
                raise FinderError(f"{finder.target} went away: {exc.strerror}") from None
            if not data:
                raise FinderError(f"{finder.target} went away.")
            total += len(data)
            *lines, rest = re.split(rb"[\r\n]+", rest + data)
            rest = rest[-MAX_LINE:]
            for raw in lines:
                line = raw[:MAX_LINE].decode("ascii", "replace")
                if place := rmc(line):
                    lat, lon = place[:2]
                    course = course if place[2] is None else place[2]
                elif reading := agrelo(line):
                    bearing = (reading[0] + course + finder.heading) % 360
                    out.append(Sample(bearing, reading[1], lat, lon))
    finally:
        os.close(fd)
    return out


def take(
    finder: Finder,
    freq: float,
    home: dict | None,
    *,
    seconds: float = TAKE_SECONDS,
    stop: threading.Event | None = None,
    get: Callable[[str], str] = fetch,
) -> dict:
    """One reading for the hunt: the mean bearing of a few seconds and its place."""
    stop = stop or threading.Event()
    if finder.kind == "kraken":
        samples = _kraken_samples(finder, freq, seconds, stop, get)
    else:
        samples = _serial_samples(finder, seconds, stop)
    if not samples:
        raise FinderError(f"No bearing from the {finder.name} in {seconds:g} s: no signal?")
    good = [s for s in samples if s.quality >= finder.min_quality]
    if not good:
        best = max(s.quality for s in samples)
        raise FinderError(
            f"Only weak bearings: quality {best:.1f} at best, min_quality is {finder.min_quality:g}."
        )
    bearing, spread = mean(good)
    if spread > MAX_SPREAD:
        raise FinderError(f"The bearings do not agree (±{spread:.0f}°): a reflection, or moving?")
    quality = sum(s.quality for s in good) / len(good)
    out = {
        "freq": freq,
        "bearing": round(bearing, 1),
        "radio": finder.name,
        "note": f"{len(good)} of {len(samples)} bearings, ±{spread:.0f}°, quality {quality:.1f}",
    }
    if good[-1].lat is not None:
        out.update(lat=good[-1].lat, lon=good[-1].lon, where="finder")
    elif home:
        out.update(lat=home["lat"], lon=home["lon"], where="box")
    return out


def worth_keeping(last: dict | None, new: dict) -> bool:
    """Whether an automatic bearing says something the last one did not."""
    if last is None or new["time"] - last["time"] >= AUTO_REPEAT:
        return True
    turned = abs((new["bearing"] - last["bearing"] + 180) % 360 - 180)
    if turned >= AUTO_TURN or ("lat" in new) != ("lat" in last):
        return True
    if "lat" not in new:
        return False
    from . import positions

    return (
        1000 * positions.distance_km((last["lat"], last["lon"]), (new["lat"], new["lon"]))
        >= AUTO_MOVE
    )


class Auto:
    """Takes a bearing every few seconds and keeps the ones that add something."""

    def __init__(self, bearing: Callable[[threading.Event], dict], keep: Callable[[dict], dict]):
        self._bearing, self._keep = bearing, keep
        self._stop = threading.Event()
        self.kept = 0
        self.last: dict | None = None
        self.error = ""
        self.ended = ""
        self._thread = threading.Thread(target=self._run, name="fox-bearings", daemon=True)
        self._thread.start()

    @property
    def running(self) -> bool:
        return self._thread.is_alive() and not self._stop.is_set()

    def _run(self) -> None:
        end = time.monotonic() + AUTO_SECONDS
        while not self._stop.is_set():
            if time.monotonic() >= end or self.kept >= AUTO_KEEP:
                self.ended = f"stopped by itself after {self.kept} readings"
                return
            try:
                reading = {"time": time.time(), **self._bearing(self._stop)}
                if self._stop.is_set():
                    return
                if worth_keeping(self.last, reading):
                    self.last = self._keep(reading)
                    self.kept += 1
                self.error = ""
            except FinderError as exc:
                self.error = str(exc)
            except Exception as exc:  # the hunt's file, say: show it and stop
                self.error = self.ended = f"stopped: {exc}"[:200]
                return
            self._stop.wait(AUTO_EVERY)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=HTTP_TIMEOUT + 1)

    def state(self) -> dict:
        return {"on": self.running, "kept": self.kept, "error": self.error, "ended": self.ended}

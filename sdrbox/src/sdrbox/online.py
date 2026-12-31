"""`sdrbox online`: what the box asks the internet by itself, and the switch that stops it.

    sdrbox online               every service: what it is sent, and when
    sdrbox online off | on      nothing by itself any more | as before
    sdrbox online releases on   ask GitHub once a day for a new version (off by default)
    sdrbox online check         ask that now

The dashboard has the same on its System page, and the setup program for Windows asks
it. The switches are files under /var/lib/sdrbox/online, looked at before each question,
so they count at once and survive an update.

Whoever adds a question that nobody presses a button for puts it into SERVICES (which
docs/privacy.md follows, tests/test_online.py) and calls `need()` before it asks.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
import urllib.request
from collections.abc import Callable
from typing import Any, NamedTuple

from . import __version__
from .paths import native

FOLDER = native("/var/lib/sdrbox/online")
RELEASE_URL = "https://api.github.com/repos/fantuznet/sdr-revival/releases/latest"
RELEASE_PAGE = "https://github.com/fantuznet/sdr-revival/releases"
DAY = 24 * 3600
RETRY = 2 * 3600
MAX_BYTES = 1024 * 1024
TAG = re.compile(r"v(\d{1,6}(?:\.\d{1,6}){1,3})")


class Service(NamedTuple):
    what: str
    who: str
    sent: str
    when: str
    off: str  # how to turn off this one alone


SERVICES = (
    Service("Space weather", "NOAA SWPC, KC2G, GFZ Potsdam",
            "nothing about the box", "every 5 minutes to 3 hours, each source at its own pace",
            "`serve --spacewx-offline`"),
    Service("Magnetic field", "INTERMAGNET",
            "the name of the observatory nearest to the box", "every 15 minutes",
            "`serve --spacewx-offline`"),
    Service("Weather", "Open-Meteo",
            "the place of the box, rounded to about 1 km", "every 30 minutes, once a place is set",
            "`serve --spacewx-offline`"),
    Service("Street map", "OpenStreetMap",
            "which part of the map is looked at, so usually the area of the box",
            "while a map is open, for pictures that are not stored yet", "`serve --map-tiles off`"),
    Service("Orbits of satellites", "CelesTrak",
            "the numbers of the satellites, or which list", "every 12 hours, with `sdrbox[sat]` installed",
            "`satellites: {tle_file: ...}` in the stations file"),
    Service("Reports about amateur satellites", "AMSAT",
            "nothing about the box", "every 45 minutes, while their passes are planned or listed",
            "`satellites: {amsat_reports: false}` in the stations file"),
)  # fmt: skip
# On only when somebody has switched them on.
CHOSEN = (
    Service("Repeater directories", "HearHam, ÖVSV",
            "nothing about the box", "once a day, after “Enable daily updates” on the Spectrum & RF page",
            "the same button"),
    Service("New version", "GitHub",
            "nothing about the box", "once a day", "`sdrbox online releases off`"),
)  # fmt: skip


class Offline(OSError):
    def __init__(self) -> None:
        super().__init__("nothing goes online by itself: System page, or `sdrbox online on`")


# -- the switches --------------------------------------------------------------------


def is_on(name: str) -> bool:
    with contextlib.suppress(OSError):
        return (FOLDER / name).exists()
    return False


def _folder() -> None:
    """Made by root (`sudo sdrbox online off`), it still belongs to the service, which
    has to change the switches too."""
    if FOLDER.is_dir():
        return
    FOLDER.mkdir(parents=True, exist_ok=True)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        above = FOLDER.parent.stat()
        os.chown(FOLDER, above.st_uid, above.st_gid)


def put(name: str, on: bool) -> None:
    if on:
        _folder()
        (FOLDER / name).write_text("on\n", encoding="utf-8")
    else:
        (FOLDER / name).unlink(missing_ok=True)


def off() -> bool:
    """Whether the box keeps from asking anything by itself."""
    return is_on("offline")


def need() -> None:
    """Call it before a question that nobody pressed a button for."""
    if off():
        raise Offline


def releases_wanted() -> bool:
    return is_on("releases") and not off()


# -- a new version -------------------------------------------------------------------


def _ask(url: str) -> bytes:  # pragma: no cover - network
    headers = {"User-Agent": "sdrbox", "Accept": "application/vnd.github+json"}
    with urllib.request.urlopen(
        urllib.request.Request(url, headers=headers), timeout=30
    ) as r:  # fmt: skip
        return r.read(MAX_BYTES + 1)


def ask_release(ask: Callable[[str], bytes] = _ask) -> dict[str, Any]:
    """GitHub's newest published version, kept for the pages. OSError or ValueError."""
    data = ask(RELEASE_URL)
    if len(data) > MAX_BYTES:
        raise ValueError("the answer is too long")
    raw = json.loads(data)
    found = TAG.fullmatch(str(raw.get("tag_name", ""))) if isinstance(raw, dict) else None
    if not found:
        raise ValueError("the answer names no version")
    known = {"version": found[1], "published": str(raw.get("published_at") or "")[:10],
             "asked": round(time.time())}  # fmt: skip
    with contextlib.suppress(OSError):  # shown now, asked again after a restart
        _folder()
        (FOLDER / "release.json").write_text(json.dumps(known), encoding="utf-8")
    return known


def release() -> dict[str, Any] | None:
    """What the last question brought: {version, published, asked}."""
    try:
        with (FOLDER / "release.json").open("rb") as f:
            raw = json.loads(f.read(4096))
        if TAG.fullmatch("v" + raw["version"]) and isinstance(raw["asked"], int):
            return {"version": raw["version"], "asked": raw["asked"],
                    "published": str(raw.get("published", ""))[:10]}  # fmt: skip
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def newest() -> str | None:
    """The newest version, when somebody asked for it and it is newer than this one."""
    from .fleet import other_version

    known = release()
    return known["version"] if known and other_version(known["version"]) == "newer" else None


class Watcher:
    """Asks for a new version once a day, only while that is switched on."""

    def __init__(
        self,
        ask: Callable[[], Any] = ask_release,
        clock: Callable[[], float] = time.time,
    ):
        self.error: str | None = None
        self._ask = ask
        self._clock = clock
        self._again = 0.0  # not before, after a failure
        self._wake = threading.Event()
        self._stop = False
        self._thread: threading.Thread | None = None

    def look(self) -> None:
        now = self._clock()
        if not releases_wanted() or now < self._again:
            return
        known = release()
        if known and 0 <= now - known["asked"] < DAY:
            return
        # Whatever comes of it: a folder that takes no file must not mean a question a minute.
        self._again = now + RETRY
        try:
            self._ask()
            self.error = None
        except Exception as exc:
            self.error = str(exc)[:200] or type(exc).__name__

    def _loop(self) -> None:
        while not self._stop:
            self.look()
            self._wake.wait(600)
            self._wake.clear()

    def wake(self) -> None:
        self._again = 0.0
        self._wake.set()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="releases", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()
        if self._thread:
            self._thread.join(2)  # it may be waiting for an answer


# -- dashboard -----------------------------------------------------------------------


def state() -> dict[str, Any]:
    return {
        "offline": off(),
        "releases": is_on("releases"),
        "version": __version__,
        "release": release(),
        "newest": newest(),
        "page": RELEASE_PAGE,
        "services": [s._asdict() for s in SERVICES],
        "chosen": [s._asdict() for s in CHOSEN],
    }


def make_extension(args: Any, config: Any, manager: Any):
    from .extensions import Extension

    # A simulation shows the switches of the box it runs on and leaves them alone.
    made_up = getattr(args, "simulate", None) is not None
    editable = bool(getattr(args, "allow_edit", False)) and not made_up

    class Online(Extension):
        name = "online"
        script = "online.js"
        page = "system"

        def __init__(self) -> None:
            self.watcher = Watcher()

        def routes(self, app: Any) -> None:
            from fastapi import HTTPException

            def answer() -> dict:
                return {**state(), "error": self.watcher.error, "editable": editable}

            @app.get("/api/online")
            def get() -> dict:
                return answer()

            @app.post("/api/online")
            def change(body: dict) -> dict:
                if not editable:
                    raise HTTPException(403, "changing it needs serve --allow-edit")
                wanted = {k: v for k, v in body.items() if k in ("offline", "releases")}
                if (
                    not wanted
                    or wanted != body
                    or not all(v in (True, False) for v in body.values())
                ):
                    raise HTTPException(422, "offline or releases: true or false")
                try:
                    for name, on in wanted.items():
                        put(name, on is True)
                except OSError as exc:
                    raise HTTPException(500, f"cannot save it: {exc.strerror}") from None
                self.watcher.wake()
                return answer()

        def start(self) -> None:
            if not made_up:
                self.watcher.start()

        def stop(self) -> None:
            self.watcher.stop()

    return Online()


# -- command -------------------------------------------------------------------------


def _version_line() -> str:
    known = release()
    if not known:
        return f"this is sdrbox {__version__}"
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(known["asked"]))
    if newest():
        return f"sdrbox {known['version']} is out ({known['published']}), this is {__version__}: {RELEASE_PAGE}"
    return f"sdrbox {__version__}: nothing newer (asked {when})"


def cmd_online(args: Any, out: Any) -> int:
    try:
        if args.what in ("on", "off"):
            put("offline", args.what == "off")
        elif args.what == "releases":
            if args.value not in ("on", "off"):
                out.write("error: sdrbox online releases on, or off\n")
                return 2
            put("releases", args.value == "on")
        elif args.what == "check":
            ask_release()
    except (OSError, ValueError) as exc:
        sudo = " (sudo?)" if isinstance(exc, PermissionError) else ""
        out.write(f"error: {exc}{sudo}\n")
        return 1
    if args.what == "check":
        out.write(_version_line() + "\n")
        return 0
    if off():
        out.write("Nothing goes online by itself. What somebody asks for by a press still does.\n")
        return 0
    if args.what != "status":
        out.write("The box asks online by itself: sdrbox online lists it.\n")
    else:
        for s in SERVICES + (CHOSEN[1:] if is_on("releases") else ()):
            out.write(f"{s.what} ({s.who})\n  sent: {s.sent}\n  when: {s.when}\n  off:  {s.off}\n")
        out.write("All of it off: sdrbox online off\n")
    out.write(f"New versions: {'asked for once a day' if is_on('releases') else 'not asked for'}; "
              f"{_version_line()}\n")  # fmt: skip
    return 0


def add_commands(sub: Any) -> None:
    p = sub.add_parser("online", help="what the box asks the internet by itself, and stop it")
    p.add_argument("what", nargs="?", default="status",
                   choices=["status", "off", "on", "releases", "check"])  # fmt: skip
    p.add_argument("value", nargs="?", help="on or off, after releases")
    p.set_defaults(func=cmd_online)

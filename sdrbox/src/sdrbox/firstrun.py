"""The dashboard of a box that has no radios yet.

sdrbox-firstboot.service runs `sdrbox setup --firstboot`, which writes a
stations file for the radios it finds. Without radios there is nothing to
write, but the dashboard starts all the same: it says that no radio was found
and has a "Find radios" button. The button looks for radios and, when there
are any, asks root for the same setup: writing REQUEST_FILE starts
sdrbox-firstboot.service through sdrbox-find-radios.path. The setup restarts
sdrbox, which then serves the new stations.

Until then the packaged example is still in place as the stations file. Its
radios are examples, not radios of this box, so none of it is served.
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

from . import config as cfg
from . import wizard
from .paths import native

REQUEST_FILE = native("/var/lib/sdrbox/find-radios")
REQUEST_UNIT = Path("/usr/lib/systemd/system/sdrbox-find-radios.path")
SETUP_S = 120.0  # one setup at a time; it looks for radios again, which takes a while

# What a stations file says about the place, not about radios.
KEEP = ("location", "regions", "licence")

NOTHING = (
    "No radio answered. Check the cable and the power (several radios need a powered "
    "USB hub), wait a few seconds and look again. On the box, lsusb lists what is on USB."
)
FOUND = "Setting the box up for {n} radio{s}. The dashboard is back in a moment."


def pending(path: str | Path) -> bool:
    """True on an installed box whose stations file is still the packaged example."""
    path = Path(path)
    try:
        return (
            path == Path(cfg.DEFAULT_PATH)
            and not wizard.MARKER.exists()
            and wizard.PRISTINE.exists()
            and path.read_bytes() == wizard.PRISTINE.read_bytes()
        )
    except OSError:
        return False


def blank(conf: cfg.Config) -> cfg.Config:
    """The same configuration without the example's radios, stations and jobs."""
    sections = {k: v for k, v in conf.sections.items() if k in KEEP}
    return replace(conf, devices={}, stations={}, sections=sections)


def ready() -> str | None:
    """None when the dashboard can ask for the setup, else why not."""
    if not REQUEST_UNIT.exists():
        return "the setup unit is not installed (sdrbox package)"
    folder = REQUEST_FILE.parent
    if not folder.is_dir() or not os.access(folder, os.W_OK):
        return f"{folder} is not writable for this user"
    return None


def make_extension(args, config, manager):
    from .extensions import Extension

    first = bool(getattr(args, "first_run", False))

    class FirstRun(Extension):
        name = "firstrun"
        script = "firstrun.js" if first else None

        def __init__(self):
            self.manager = manager
            self.asked = 0.0
            self.lock = threading.Lock()

        def find(self) -> dict:
            from .inventory import discover_radios

            found = discover_radios(self.manager.backend, self.manager.config)
            if not found:
                return {"found": [], "queued": False, "message": NOTHING}
            if why := ready():
                raise PermissionError(f"A radio is there, but {why}. On the box: sudo sdrbox setup")
            now = time.time()
            REQUEST_FILE.write_text(json.dumps({"time": now, "found": len(found)}) + "\n")
            self.asked = now
            return {
                "found": [d.label or d.key for d in found],
                "queued": True,
                "message": FOUND.format(n=len(found), s="" if len(found) == 1 else "s"),
            }

        def routes(self, app):
            from fastapi import HTTPException

            @app.get("/api/firstrun")
            def firstrun():
                return {"pending": first}

            @app.post("/api/firstrun/find")
            def find_radios():
                if not first:
                    raise HTTPException(409, "this box is set up; use Rescan USB")
                if time.time() - self.asked < SETUP_S or not self.lock.acquire(blocking=False):
                    raise HTTPException(429, "already looking for radios")
                try:
                    return self.find()
                except OSError as exc:
                    raise HTTPException(409, str(exc)) from None
                except Exception as exc:  # a radio driver that fails
                    raise HTTPException(503, f"cannot look for radios: {exc}") from None
                finally:
                    self.lock.release()

    return FirstRun()

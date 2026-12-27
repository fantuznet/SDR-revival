"""Guided paths: the box's own tools in the order a goal needs them (docs/guide.md).

The Guide page shows one path per goal ("calibrate the radios with a GPS clock",
"catch a weather satellite"). Every step opens a panel that is there already, says
what to do in it and how to see that it worked, and which hardware it takes. A
strip at the bottom of the screen (static/guidebar.js) goes along to that panel.

Nothing here measures or switches anything. A step's `check` only reads what the
other features have kept (messages, surveys, clock measurements, bearings ...), so
the page knows what was done on this box, also outside the paths. No check opens
a radio, waits for a program or asks the internet. Steps that leave no trace are
ticked by hand.

What was seen done once stays done: `<data dir>/guide.json` remembers it, because
messages and recordings are deleted after a while.

    GET  /api/guide                      goals, steps, and how far this box is
    POST /api/guide/done {step, done}    tick a step by hand, or take the tick back

The goals and steps are in guidepaths.py, what a step can see in guidechecks.py.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import fileio
from .extensions import Extension
from .guidechecks import Box, Found
from .guidepaths import GOALS, STEPS, Step

log = logging.getLogger(__name__)

LOOK_S = 4.0  # one look at the box serves every page that asks within this time
MAX_FILE_BYTES = 64 * 1024


# -- what was done, kept --------------------------------------------------------


class Done:
    """Steps done on this box: {step: {"time": seconds, "by": "box" or "you"}}."""

    def __init__(self, path: Path | None):
        self.path = path  # None: a simulated box keeps nothing
        self._unreadable = False
        self.steps = self._read()
        self._warned = False

    def _read(self) -> dict[str, dict]:
        if self.path is None:
            return {}
        try:
            raw = fileio.read_json(self.path, maximum=MAX_FILE_BYTES)
            rows = raw["done"].items()
            return {
                k: {"time": float(v["time"]), "by": "you" if v["by"] == "you" else "box"}
                for k, v in rows
                if k in STEPS and 0 <= float(v["time"]) < 1e11
            }
        except FileNotFoundError:
            return {}
        except OSError as exc:
            # The guide loads once at startup. Saving a partial set later
            # would erase every tick that we could not see at that point.
            self._unreadable = True
            log.warning("cannot keep new guide progress in %s until restart (%s)", self.path, exc)
            return {}
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            log.warning("%s cannot be read (%s): the guide starts afresh", self.path, exc)
            return {}

    def save(self) -> None:
        if self.path is None or self._unreadable:
            return
        tmp = self.path.with_name(self.path.name + ".tmp")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"version": 1, "done": self.steps}, indent=1, sort_keys=True)
            tmp.write_text(text + "\n", encoding="utf-8")
            fileio.replace(tmp, self.path)
        except OSError as exc:  # it still counts until the next restart
            if not self._warned:
                log.warning("cannot keep the guide's progress in %s: %s", self.path, exc)
            self._warned = True


class Guide:
    def __init__(self, manager: Any, path: Path | None, clock: Callable[[], float] = time.time):
        self.manager, self.clock = manager, clock
        self.done = Done(path)
        self._lock = threading.Lock()
        self._seen: tuple[float, dict] | None = None
        self._broken: set[str] = set()

    def view(self) -> dict:
        with self._lock:
            if self._seen is None or time.monotonic() - self._seen[0] >= LOOK_S:
                view = self._look()
                self._seen = (time.monotonic(), view)
            return self._seen[1]

    def tick(self, step: str, done: bool) -> dict:
        """The user says that a step is done, or not. What the box sees itself counts again
        at the next look."""
        if step not in STEPS:
            raise KeyError(step)
        with self._lock:
            if done:
                self.done.steps[step] = {"time": self.clock(), "by": "you"}
            else:
                self.done.steps.pop(step, None)
            self.done.save()
            self._seen = None
        return self.view()

    def _look(self) -> dict:
        box = Box(self.manager, self.clock())
        before = dict(self.done.steps)
        rows = {s.id: self._step(box, s) for s in STEPS.values()}
        if self.done.steps != before:
            self.done.save()
        goals = []
        for p in GOALS:
            mine = [rows[s.id] for s in p.steps]
            possible = [r for r in mine if r["state"] != "blocked"]
            nxt = next((r["id"] for r in mine if r["state"] == "open"), None)
            goals.append(
                {
                    "id": p.id,
                    "title": p.title,
                    "about": p.about,
                    "needs": p.needs,
                    "note": p.note,
                    "doc": p.doc,
                    "steps": [s.id for s in p.steps],
                    "done": sum(r["state"] == "done" for r in mine),
                    "of": len(possible),
                    "next": nxt,
                }
            )
        # Where to begin: the first goal that is not reached, and without any
        # radio the one that needs none.
        begin = [p for p in goals if p["next"]]
        if not box.radios:
            begin.sort(key=lambda p: p["id"] != "practice")
        return {
            "simulated": self.done.path is None,
            "goals": goals,
            "steps": rows,
            "begin": begin[0]["id"] if begin else None,
        }

    def _step(self, box: Box, s: Step) -> dict:
        here = not s.ext or box.ext(s.ext) is not None
        found, why, broken = Found(False), "", False
        if not here and not s.makes:
            why = "This box does not have this feature, or it is switched off."
        elif here:
            try:
                why = s.lack(box) if s.lack else ""
                found = s.check(box) if s.check else found
            except Exception as exc:  # one broken source must not hide the other steps
                if s.id not in self._broken:  # once, not at every look
                    log.warning("guide: %s cannot be checked: %r", s.id, exc)
                self._broken.add(s.id)
                broken = True
                found = Found(False, "The box cannot tell. Tick this step yourself.")
        kept = self.done.steps.get(s.id)
        if found.done and (kept is None or kept["by"] == "you"):
            when = found.time or (kept or {}).get("time") or self.clock()
            kept = self.done.steps[s.id] = {"time": when, "by": "box"}
        said = found.said
        if kept and not found.done:  # done before; say how it is now, if the box can tell
            said = f"Now: {said}" if said and not broken else ""
        return {
            "id": s.id,
            "title": s.title,
            "do": s.do,
            "know": s.know,
            "needs": s.needs,
            "page": s.page,
            "panel": s.panel if here else "",
            "ask": s.ask,
            "here": here,
            "doc": s.doc,
            "state": "done" if kept else "blocked" if why else "open",
            "why": "" if kept else why,
            "said": said,
            # None for what is so now and has no time of its own, such as a connected radio.
            "time": found.time if found.done else (kept or {}).get("time"),
            "by": kept["by"] if kept else None,
        }


def make_extension(args, config, manager):
    settings = getattr(manager, "settings", None)

    class GuideExtension(Extension):
        name = "guide"
        script = "guide.js"
        page = "guide"

        def attach(self, m: Any) -> None:
            keeps = settings is not None and not settings.demo
            self.guide = Guide(m, Path(settings.data_dir) / "guide.json" if keeps else None)

        def routes(self, app: Any) -> None:
            from fastapi import Body, HTTPException

            @app.get("/api/guide")
            def guide():
                return self.guide.view()

            @app.post("/api/guide/done")
            def done(data: dict = Body(...)):  # noqa: B008
                step, value = data.get("step"), data.get("done", True)
                if not isinstance(step, str) or not isinstance(value, bool):
                    raise HTTPException(400, "send {step: name, done: true or false}")
                try:
                    return self.guide.tick(step, value)
                except KeyError:
                    raise HTTPException(404, "no such step") from None

    return GuideExtension()

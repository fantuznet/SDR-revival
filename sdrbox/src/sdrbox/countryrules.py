"""Rules panel: which country the station is in, and what its licence may do there.

`sdrdsp country` knows the amateur bands, power and visitors' rules of each
country and the outlines of all of them; this panel shows the answer for the
box's position and for the countries across the next borders, side by side, with
the calling and emergency frequencies of each.
Nothing is asked on the internet, so the position stays in the box.

    GET /api/rules                here, and across the next borders
    GET /api/rules?to=IT          compared with one country, near or far

It shows; it does not decide. The transmit check is sdrdsp's own
(sdrdsp/bands.py) and reads the same tables.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any

from .invent import PanelError, sdrdsp_json

TIMEOUT_S = 30.0
KEEP_S = 600.0  # a band file or country file may change under it
MOST = 16  # answers kept: the box's place, and the countries looked at
_ISO = re.compile(r"[A-Z]{2}")


def make_extension(args: Any, config: Any, manager: Any):
    from .extensions import Extension
    from .location import LocationError, standing
    from .regions import licence

    class CountryRules(Extension):
        name = "rules"
        script = "countryrules.js"
        page = "ham"

        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.kept: dict[tuple, tuple[float, dict]] = {}

        def position(self) -> tuple[float, float] | None:
            return standing(getattr(manager, "config", None) or config)

        def fix(self) -> tuple[float, float] | None:
            """The last GPS position, to notice a box that has moved to another country."""
            last = getattr(getattr(manager, "gps", None), "last_fix", None)
            if not isinstance(last, dict) or last.get("simulated"):
                return None
            try:  # to about a kilometre: only the country counts
                return round(float(last["lat"]), 2), round(float(last["lon"]), 2)
            except (KeyError, TypeError, ValueError):
                return None

        def answer(self, to: str | None = None) -> dict:
            here, fix = self.position(), self.fix()
            key = (here, fix, to)
            with self.lock:  # one run at a time; the others take its answer
                at, got = self.kept.get(key, (0.0, {}))
                if not got or time.monotonic() - at > KEEP_S:
                    argv = ["country"]
                    if here:
                        argv += [f"--lat={here[0]}", f"--lon={here[1]}"]
                    if fix:
                        argv += ["--fix", str(fix[0]), str(fix[1])]
                    if to:
                        argv += ["--to", to]
                    got = sdrdsp_json(argv, timeout=TIMEOUT_S)
                    self.kept.pop(key, None)
                    while len(self.kept) >= MOST:
                        self.kept.pop(next(iter(self.kept)))
                    self.kept[key] = (time.monotonic(), got)
            return got

        def snapshot(self, to: str | None = None) -> dict:
            conf = getattr(manager, "config", None) or config
            try:
                own = licence(conf) or {}
            except Exception:  # a bad licence: line is reported elsewhere
                own = {}
            out = {
                "callsign": (own.get("callsign") or "").upper() or None,
                "licence_country": own.get("country"),
                "abroad_as": (own.get("abroad_as") or "").upper() or None,
            }
            try:
                out["has_location"] = self.position() is not None
                return {**out, "rules": self.answer(to), "error": None}
            except (PanelError, LocationError) as exc:
                return {"has_location": True, **out, "rules": None, "error": str(exc)}

        def routes(self, app: Any) -> None:
            from fastapi import HTTPException

            @app.get("/api/rules")
            def rules(to: str = ""):
                code = to.strip().upper()
                if code and not _ISO.fullmatch(code):
                    raise HTTPException(400, "to: an ISO country code such as IT")
                return self.snapshot(code or None)

    return CountryRules()

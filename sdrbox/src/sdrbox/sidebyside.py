"""Two radios side by side on one band: which one hears it better (docs/side-by-side.md).

The panel (static/sidebyside.js) opens the live spectrum of both radios and compares
them in the browser. It uses the addresses of spectrum.py and has none of its own, so
it is there when they are.
"""

from __future__ import annotations

from typing import Any

from .extensions import Extension


class SideBySide(Extension):
    name = "sidebyside"
    script = "sidebyside.js"
    page = "spectrum"


def make_extension(args: Any, config: Any, manager: Any) -> SideBySide | None:
    return None if getattr(args, "no_spectrum", False) else SideBySide()

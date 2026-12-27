"""Gated digital coverage view: follow and draw DMR/TETRA for a coverage test.

The gated counterpart to the digital-stations map (sdrbox/digistations.py). That map is
receive-only and public. This view adds what a coverage test needs and what the law lets
only an authorised operator read: which radios are which (terminal IDs for CLEAR DMR and
TETRA only), where they are (a clear position, or a bearing or an area when none is sent),
the space a network reaches and how efficiently.

All of it lives ONLY inside the time-limited test mode (sdrdsp/calls/permit.py): off by
default, started by hand with a name and a reason, for at most a day, by an operator who
answers for it. The "Clear calls" panel and `sdrdsp calls test start` turn it on.

Hard limits, whatever the view later shows:
- Receive only. Nothing encrypted is opened, ever. The 380-400 MHz band (the authorities'
  networks, Polycom among them) is never drawn and its radio numbers stay unread. Terminal
  IDs are read only for clear DMR and TETRA.
- "Place unknown", never a guessed spot; the real antenna's place is never stated.
- The demodulated data stays on the box; results leave only as counts and shares.

This module is the gate alone so far. The coverage data (positions, bearings, terminal IDs,
the transmission field) is added slice by slice behind this gate, so a bug can never show
any of it while the gate is shut.

    GET /api/coverage/digital/state   whether the view is unlocked, and by whom and until
    GET /api/coverage/digital         the coverage data; 403 unless test mode is on
"""

from __future__ import annotations

from typing import Any

from .extensions import Extension

GATE_KIND = "test"  # only the time-limited test mode unlocks the coverage view
LOCKED = (
    "The digital coverage view is off. It reads radios for a coverage test, so it opens "
    "only in test mode, which an operator turns on by hand with a name and a reason for a "
    "limited time. See docs/clear-traffic.md and the Clear calls panel."
)


def _grant(now: float | None = None) -> Any:
    """The active test-mode grant, or None. A mistake in the switch file opens nothing.

    The permanent switch and the amateur bands are not enough on their own: drawing and
    following radios is a test feature, so it waits for the operator to start test mode.
    """
    from sdrdsp.calls import permit

    try:
        found = permit.test_mode(now)
    except permit.NotAllowed:
        return None
    return found if found is not None and found.kind == GATE_KIND else None


def view_state(grant: Any) -> dict:
    """Whether the coverage view is unlocked, and the grant behind it. No radio data."""
    if grant is None:
        return {"unlocked": False, "why": LOCKED}
    told = grant.describe()
    return {
        "unlocked": True,
        "who": told["who"],
        "reason": told["reason"],
        "until": told["until"],
        "channels": told["channels"],
    }


class DigitalCoverage(Extension):
    """The gated digital coverage view. Holds the gate; the data comes slice by slice."""

    name = "digicoverage"

    def __init__(self, args: Any, manager: Any):
        self.args, self.manager = args, manager

    def data(self, grant: Any) -> dict:
        """The coverage data, once test mode is on. Empty until later slices fill it.

        `grant` is the active test-mode grant (never None here: the route has checked it).
        """
        return {
            "grant": view_state(grant),
            "placed": [],
            "radios": [],
            "note": "coverage data is added behind this gate in later slices",
        }

    def routes(self, app: Any) -> None:
        from fastapi import HTTPException

        @app.get("/api/coverage/digital/state")
        def coverage_state():
            return view_state(_grant())

        @app.get("/api/coverage/digital")
        def coverage():
            grant = _grant()
            if grant is None:
                raise HTTPException(403, LOCKED)
            return self.data(grant)


def make_extension(args: Any, config: Any, manager: Any) -> DigitalCoverage:
    return DigitalCoverage(args, manager)

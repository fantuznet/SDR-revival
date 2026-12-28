"""Compare receive setups without opening a device or accepting file names."""

import asyncio

from .extensions import Extension
from .invent import PanelError, Slot, sdrdsp_json, slot_owner
from .units import parse_freq

CHOICES = {
    "equipment": ("mixed", "single", "kraken"),
    "clock": ("independent", "reference", "verified"),
    "method": ("auto", "pair", "triangle", "switched", "array"),
    "antenna": ("auto", "omni", "directional", "yagi", "loop", "dipole"),
    "mode": ("auto", "carrier", "am", "fm", "ssb", "digital", "burst"),
}


def arguments(data: dict) -> list[str]:
    if data.keys() - CHOICES.keys() - {"frequencies", "spacing", "channels"}:
        raise ValueError("Unknown direction finding option.")
    text = data.get("frequencies")
    if not isinstance(text, str) or len(text) > 528 or text.count(",") >= 16:
        raise ValueError("Enter up to 16 frequencies separated by commas.")
    argv = ["configure"]
    for raw in text.split(","):
        try:
            if len(raw.strip()) > 32:
                raise ValueError
            hz = parse_freq(raw, "M")
            if not 1000 <= hz <= 7_000_000_000:
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError("Use 1 kHz to 7 GHz, for example 28, 145, 433.92 MHz.") from None
        argv.extend(("--freq", str(hz)))
    spacing = data.get("spacing", 3)
    if type(spacing) not in (int, float) or not 0.001 <= spacing <= 1000:
        raise ValueError("Use a longest baseline from 0.001 to 1000 metres.")
    argv.extend(("--spacing", str(spacing)))
    if "channels" in data:
        if type(data["channels"]) is not int or not 1 <= data["channels"] <= 5:
            raise ValueError("Choose one to five channels.")
        argv.extend(("--channels", str(data["channels"])))
    for key, options in CHOICES.items():
        if key in data:
            if data[key] not in options:
                raise ValueError(f"Unknown {key} setting.")
            argv.extend(("--" + key, data[key]))
    return argv


class BearingPlan(Extension):
    name = "bearingplan"
    script = "bearingplan.js"
    page = "spectrum"

    def routes(self, app):
        from fastapi import HTTPException, Request

        slot = Slot()

        @app.post("/api/bearing/plan")
        async def plan(request: Request, data: dict):
            try:
                argv = arguments(data)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from None
            async with slot_owner(request, slot) as owner:
                try:
                    return await asyncio.to_thread(sdrdsp_json, argv, 10, slot=slot, owner=owner)
                except PanelError:
                    raise HTTPException(
                        503,
                        "Planner unavailable. Retry when idle and check that sdrdsp matches sdrbox.",
                    ) from None


def make_extension(args, config, manager):
    return BearingPlan()

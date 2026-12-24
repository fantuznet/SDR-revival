"""DMR channels in saved recordings or a synthetic fixture: who, how busy, encrypted or not.

The helper owns all sample processing. This panel never opens a radio, starts a
station, or sends sample bytes to the browser. One job at a time per dashboard.
"""

import asyncio
import threading
from pathlib import Path

from . import boxconf, fileio
from .invent import MAX_DEPTH, PanelError, Slot, input_listing, sdrdsp_json, slot_owner
from .tetra import region_notes
from .units import parse_freq

TIMEOUT_S = 45
NETWORKS_TIMEOUT_S = 120  # up to 80 million samples, on small computers too
SUFFIX = ".sigmf-meta"


def _recording(root: Path, body: dict, options: set[str]) -> str:
    rel = body.get("path")
    if (
        body.keys() - {"path", *options}
        or not isinstance(rel, str)
        or len(rel) > 1024
        or not rel.isprintable()
        or not rel.endswith(SUFFIX)
        or rel.count("/") > MAX_DEPTH
        or "\\" in rel
        or ":" in rel
        or any(not part or part.startswith(".") for part in rel.split("/"))
    ):
        raise ValueError("Choose a SigMF recording from the data folder.")
    # Keep the requested components intact. The DSP reader opens both members
    # of this pair under the same directory without following links.
    return str(fileio.anchored_path(root, root / rel))


def _scan_args(root: Path, body: dict) -> list[str]:
    argv = ["dmr-scan", _recording(root, body, {"freq"})]
    freq = body.get("freq")
    if freq not in ("", None):
        try:
            if not isinstance(freq, (str, int, float)) or len(str(freq)) > 32:
                raise ValueError
            hz = parse_freq(freq)
            if not 100_000 <= hz <= 6_000_000_000:
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError("Use a frequency such as 438.5M or leave it empty.") from None
        argv += ["--freq", str(hz)]
    return argv


def _valid(result, argv: list[str]) -> bool:
    """Whether the helper answered in the shape this panel version expects."""
    source = "synthetic" if argv[0] == "dmr-demo" else "recording"
    if not isinstance(result, dict) or result.get("source") != source:
        return False
    if argv[0] == "dmr-networks" or "--networks" in argv:
        return isinstance(result.get("channels"), list) and isinstance(result.get("networks"), list)
    slots = result.get("slot_syncs")
    return isinstance(result.get("dmr"), bool) and isinstance(slots, list) and len(slots) == 2


def make_extension(args, config, manager):
    from .extensions import Extension

    settings = getattr(manager, "settings", None)
    root = (Path(settings.data_dir) if settings else boxconf.data_dir()).resolve()

    class DMR(Extension):
        name = "dmr"
        script = "dmr.js"
        page = "decode"

        def __init__(self):
            self.slot = Slot()
            self.listing = threading.Lock()
            self.working = threading.Lock()

        def stop(self):
            self.slot.cancel()

        def routes(self, app):
            from fastapi import HTTPException, Request

            @app.get("/api/dmr/files")
            def files():
                if not self.listing.acquire(blocking=False):
                    raise HTTPException(429, "Recording list busy. Refresh in a moment.")
                try:
                    listing = input_listing(root, suffixes=(SUFFIX,))
                    return {
                        "files": [item["path"] for item in listing["files"]],
                        "partial": listing["partial"],
                        "notes": region_notes(config),
                    }
                finally:
                    self.listing.release()

            async def run(request, argv, timeout=TIMEOUT_S):
                unavailable = "DMR helper unavailable. Install matching sdrdsp and sdrbox packages."
                async with slot_owner(request, self.slot) as owner:
                    if not self.working.acquire(blocking=False):
                        raise HTTPException(409, "Another DMR check is still running.")

                    def compute():
                        try:
                            return sdrdsp_json(argv, timeout, slot=self.slot, owner=owner)
                        finally:
                            # Keep the reservation until the worker has reaped its
                            # child, even when a viewer leaves the page mid-scan.
                            self.working.release()

                    try:
                        worker = asyncio.get_running_loop().run_in_executor(None, compute)
                    except BaseException:
                        self.working.release()
                        raise
                    try:
                        result = await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        # Consume any late cancellation exception from the worker.
                        worker.add_done_callback(lambda f: None if f.cancelled() else f.exception())
                        raise
                    except PanelError as exc:
                        message = str(exc)
                        if message == "cancelled":
                            raise HTTPException(499, message) from None
                        if "still running" in message:
                            raise HTTPException(429, "DSP busy. Try again shortly.") from None
                        if "invalid choice" in message or "not installed" in message:
                            raise HTTPException(503, unavailable) from None
                        raise HTTPException(422, message[:300]) from None
                    if not _valid(result, argv):
                        raise HTTPException(503, unavailable)
                    return result

            @app.post("/api/dmr/scan")
            async def scan(request: Request, body: dict):
                try:
                    argv = _scan_args(root, body)
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                return await run(request, argv)

            @app.post("/api/dmr/networks")
            async def networks(request: Request, body: dict):
                try:
                    argv = ["dmr-networks", _recording(root, body, set())]
                except ValueError as exc:
                    raise HTTPException(422, str(exc)) from None
                return await run(request, argv, NETWORKS_TIMEOUT_S)

            @app.post("/api/dmr/demo")
            async def demo(request: Request):
                return await run(request, ["dmr-demo"])

            @app.post("/api/dmr/networks/demo")
            async def networks_demo(request: Request):
                return await run(request, ["dmr-demo", "--networks"])

    return DMR()

#!/usr/bin/env python3
"""Screenshots of the demo website for the README, the docs and the site's own
overview page: docs/img/demo-*.png.

    python3 tools/make_site.py --out _site
    python3 tools/site_screenshots.py _site        # needs playwright + chromium

Map tiles are left out (a plain background), so the pictures carry only the
repo's own drawing and no third-party map imagery.
"""

from __future__ import annotations

import argparse
import functools
import http.server
import os
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[1] / "docs" / "img"

# name, page, replay position (0-1000 on the slider, None: leave), extra steps
SHOTS = [
    ("demo-dashboard", "dashboard/", None, []),
    ("demo-tdoa", "tdoa.html", 610, ["#show-plan"]),
    ("demo-adsb", "adsb.html", 300, []),
    ("demo-signals", "signals.html", 1000, []),
    ("demo-inventions", "inventions.html", None, []),
]


def shrink(png: Path) -> None:
    """256 colours: a third of the size, and these flat pages look the same."""
    try:
        from PIL import Image
    except ImportError:
        return
    Image.open(png).convert("RGB").quantize(256, dither=Image.Dither.NONE).save(png)


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("site", help="folder built by tools/make_site.py")
    ap.add_argument("--scale", type=float, default=2, help="device pixel ratio (default 2)")
    ap.add_argument(
        "--only",
        action="append",
        choices=[name for name, *_ in SHOTS],
        help="capture only this image (repeatable; default: every image)",
    )
    args = ap.parse_args()
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=args.site)
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        page = browser.new_page(
            viewport={"width": 1280, "height": 800}, device_scale_factor=args.scale
        )
        page.route("https://tile.openstreetmap.org/**", lambda r: r.abort())
        for name, path, pos, clicks in SHOTS:
            if args.only and name not in args.only:
                continue
            page.goto(f"{base}/{path}")
            page.wait_for_load_state("networkidle")
            if path.startswith("dashboard"):
                # Since the dashboard split into themed pages, Overview no
                # longer loads the Tracking-only TDOA panel. Wait for content
                # that belongs to the page this screenshot actually captures.
                page.wait_for_selector("#devices .card")
                page.wait_for_selector("#feed .msg")
                page.wait_for_timeout(6000)  # a few replay frames
                page.locator("#replay-pause").click()
            else:
                page.wait_for_selector(".leaflet-container, canvas")
                page.wait_for_timeout(1500)  # refused tiles switch the map to its plain background
            if pos is not None:
                page.locator(".player button").click()  # pause
                page.locator(".player input[type=range]").fill(str(pos))
            for sel in clicks:
                page.locator(sel).check()
            page.evaluate("window.scrollTo(0, 0)")
            page.wait_for_timeout(800)
            png = OUT / f"{name}.png"
            page.screenshot(path=str(png))
            shrink(png)
            print(OUT / f"{name}.png")
        browser.close()
    httpd.shutdown()


if __name__ == "__main__":
    main()

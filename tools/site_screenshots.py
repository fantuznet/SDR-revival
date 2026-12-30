#!/usr/bin/env python3
"""Screenshots of the demo website.

Three sets, all from a site that tools/make_site.py built:

    python3 tools/site_screenshots.py _site            # docs/img/demo-*.png, for README and docs
    python3 tools/site_screenshots.py _site --cards    # _site/img/cards/*.jpg, the site's own cards
    python3 tools/site_screenshots.py _site --turning  # docs/img/coverage-turning.*, the real 3D capture

The cards are not kept in git: `make_site.py --pictures` takes them at every
build, so the front page never shows an old dashboard. Both need playwright
and Chromium.

Map tiles are left out (a plain background), so the pictures carry only the
repo's own drawing and no third-party map imagery.
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import http.server
import io
import os
import threading
from dataclasses import dataclass
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parents[1] / "docs" / "img"

# name, page, replay position (0-1000 on the slider, None: leave), extra steps
SHOTS = [
    ("demo-dashboard", "dashboard/", None, []),
    ("demo-real-map", "measured.html", None, []),
    ("demo-real-3d", "dashboard/spectrum.html?capture=coverage-0", None, []),
    ("demo-tdoa", "tdoa.html", 610, ["#show-plan"]),
    ("demo-adsb", "adsb.html", 300, []),
    ("demo-signals", "signals.html", 1000, []),
    ("demo-tuner", "signals.html#tuner", None, []),
    ("demo-inventions", "inventions.html", None, []),
]


@dataclass(frozen=True)
class Card:
    """One picture of the site's own pages: a part of a page, 16 by 10 or, with
    `whole`, the part alone in its own shape (the page shows it uncropped).

    The front page shows a card about 330 pixels wide: a chart or a few large
    values can be read there, a whole table cannot."""

    name: str
    page: str  # from the site's root
    part: str = ""  # selector; empty: the top of the page
    width: int = 900  # CSS pixels the picture spans, measured from the part's left edge
    ready: str = ""  # selector that must be there first
    seek: int | None = None  # replay position, 0-1000 on the page's slider
    wait: float = 0.0  # seconds more before the picture
    below: int = 0  # start this many CSS pixels under the part's top edge
    ratio: float = 1.6
    window: int = 1280
    scale: float = 1.0
    click: str = ""  # press this first
    whole: bool = False
    narrow: bool = False  # a panel of text: its phone layout, so that it can be read


MORSE = "#wb-caps tr[data-id]:has-text('cw-beacon') button"  # opens that recording
CARDS = (
    Card("hero", "dashboard/spectrum.html?capture=coverage-0", "#r3-gl", 700, "#r3-gl", scale=2.0),
    Card("realmap", "measured.html", "#coverage-map", 780, "#coverage-map path", below=36),
    Card("realdecoder", "measured.html", "#chart-decoder svg", whole=True, narrow=True),
    Card("realgain", "measured.html", "#sweeps", 745, "#sweeps svg", window=820),
    Card("reception", "dashboard/spectrum.html", "#r3-gl", 700, "#r3-gl"),
    Card("traffic", "dashboard/map.html", "#map", 700, below=70),
    Card("rfmap", "dashboard/spectrum.html", "#rm-canvas", 620, "#rm-canvas"),
    Card("survey", "dashboard/spectrum.html", "#sv-canvas", 600, "#sv-canvas", below=100),
    Card("spectrum", "dashboard/spectrum.html", "#sp-trace", 530, "#sp-wf", wait=14),
    Card("gain", "dashboard/spectrum.html", "#gn-last svg", whole=True, narrow=True),
    Card(
        "calibration", "dashboard/spectrum.html", "#p-calibration table:visible", 406, narrow=True
    ),
    Card("sensors", "dashboard/decode.html", "#sn-grid", 406, narrow=True),
    Card("tetra", "dashboard/decode.html", "#p-tetra-networks h3:has(#tt-count)", 406, narrow=True),
    Card("gps", "dashboard/track.html", "#gps-sky svg", whole=True, narrow=True),
    Card("gadgets", "dashboard/track.html", "#p-gadgets .card", 406, narrow=True),
    Card("foxhunt", "dashboard/track.html", "#fx-plot", whole=True, narrow=True),
    Card(
        "point",
        "dashboard/point.html?mode=sweep",
        "#dial",
        whole=True,
        click="#s-list [data-show]",
        narrow=True,
    ),
    Card("ham", "dashboard/ham.html", "#hw-body h3:has-text('Band outlook')", 406, narrow=True),
    Card("guide", "dashboard/guide.html", "#gu-goals", 406, "#gu-goals .gu-goal", narrow=True),
    Card("captures", "dashboard/lab.html", "#wb-wf", 370, click=MORSE, narrow=True),
    Card("fleet", "dashboard/fleet.html", "#fl-boxes", 700, ".fl-box:nth-child(4)"),
    Card("system", "dashboard/index.html", "#p-schedule", 406, narrow=True),
    Card("kiosk", "dashboard/kiosk.html", "", 800, window=800),
    Card("transmit", "dashboard/tx.html", "main", 406, narrow=True),
    Card("tdoa", "tdoa.html", "#map", 720, ".leaflet-overlay-pane path", seek=610),
    Card("adsb", "adsb.html", "#map", 720, ".leaflet-marker-pane svg"),
    Card("signals", "signals.html", "#wf", 760, "#wf", seek=1000),
    Card("inventions", "inventions.html", "#cards .card:has(svg)", 900, "#cards .card svg"),
)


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


def take_cards(site: Path, only: list[str] | None = None) -> list[str]:
    """Pictures for the cards of the site's own pages, in site/img/cards."""
    out = site / "img" / "cards"
    out.mkdir(parents=True, exist_ok=True)
    cards = [c for c in CARDS if not only or c.name in only]
    with serve(site) as base, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        for (path, window, scale), group in _by_page(cards).items():
            page = browser.new_page(
                viewport={"width": window, "height": round(max(window, 800) / 1.6)},
                device_scale_factor=scale,
            )
            page.route("https://tile.openstreetmap.org/**", lambda r: r.abort())
            page.goto(f"{base}/{path}")
            page.wait_for_timeout(3500)  # the panels load and draw
            for card in sorted(group, key=lambda c: c.wait):
                if card.seek is not None:
                    page.locator(".player button").click()  # pause
                    page.locator(".player input[type=range]").fill(str(card.seek))
                if card.click:
                    page.locator(card.click).first.click()
                page.wait_for_timeout(500 + card.wait * 1000)
                page.screenshot(
                    path=str(out / f"{card.name}.jpg"),
                    type="jpeg",
                    quality=82,
                    full_page=True,
                    clip=_clip(page, card),
                )
            page.close()
        browser.close()
    return [c.name for c in cards]


def take_turning(site: Path, frames: int = 72) -> list[Path]:
    """The real coverage in the dashboard's 3D view, one full turn: a WebP that moves, and its
    first frame for those who want nothing to move. The README and the front page open with it."""
    from PIL import Image

    pictures = []
    with serve(site) as base, sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("SDRBOX_CHROMIUM") or None)
        page = browser.new_page(
            viewport={"width": 1280, "height": 900}, device_scale_factor=1.25, color_scheme="dark"
        )
        page.route("https://tile.openstreetmap.org/**", lambda r: r.abort())
        page.goto(f"{base}/dashboard/spectrum.html?capture=coverage-0")
        page.wait_for_selector("#r3-gl")
        page.wait_for_timeout(4000)
        page.add_style_tag(content="#r3-stage button { visibility: hidden !important }")
        box = page.locator("#r3-gl").bounding_box()
        y, turn = box["y"] + box["height"] - 20, 360 / 0.35  # reception.js: 0.35 degrees a pixel
        page.mouse.move(120, y)
        page.mouse.down()
        for i in range(frames):
            page.mouse.move(120 + turn * i / frames, y)
            page.wait_for_timeout(60)
            png = page.screenshot(
                clip={
                    "x": box["x"],
                    "y": box["y"] + 40,
                    "width": box["width"],
                    "height": box["height"] - 60,
                }
            )
            picture = Image.open(io.BytesIO(png)).convert("RGB")
            pictures.append(picture.resize((900, round(900 * picture.height / picture.width))))
        browser.close()
    moving, still = OUT / "coverage-turning.webp", OUT / "coverage-turning.png"
    pictures[0].save(
        moving, save_all=True, append_images=pictures[1:], duration=110, loop=0, quality=60
    )
    pictures[0].save(still)
    shrink(still)
    return [moving, still]


def _by_page(cards) -> dict[tuple, list[Card]]:
    pages: dict[tuple, list[Card]] = {}
    for c in cards:
        layout = (430, 2.0) if c.narrow else (c.window, c.scale)
        pages.setdefault((c.page, *layout), []).append(c)
    return pages


def _clip(page, card: Card) -> dict:
    if card.ready:
        page.wait_for_selector(card.ready, timeout=10_000)
    x = y = 0.0
    if card.part:
        spot = page.locator(card.part).first
        spot.wait_for(timeout=10_000)
        x, y, width, height = spot.evaluate(
            "e => { const r = e.getBoundingClientRect();"
            " return [r.x + scrollX, r.y + scrollY, r.width, r.height]; }"
        )
        if card.whole:
            return {"x": x, "y": y, "width": width, "height": height}
    return {"x": x, "y": y + card.below, "width": card.width, "height": card.width / card.ratio}


@contextlib.contextmanager
def serve(site: Path):
    httpd = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Quiet, directory=str(site))
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("site", help="folder built by tools/make_site.py")
    ap.add_argument(
        "--cards", action="store_true", help="the site's own cards, into SITE/img/cards"
    )
    ap.add_argument(
        "--turning", action="store_true", help="the real 3D capture, one turn, into docs/img"
    )
    ap.add_argument("--scale", type=float, default=2, help="device pixel ratio (default 2)")
    ap.add_argument(
        "--only",
        action="append",
        choices=[name for name, *_ in SHOTS],
        help="capture only this image (repeatable; default: every image)",
    )
    args = ap.parse_args()
    if args.cards:
        print(", ".join(take_cards(Path(args.site))))
        return
    if args.turning:
        print(*take_turning(Path(args.site)), sep="\n")
        return
    with serve(Path(args.site)) as base, sync_playwright() as pw:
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
            if "capture=" in path:
                page.wait_for_selector("#r3-gl")
                page.wait_for_timeout(3000)
            elif path.startswith("dashboard"):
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
            png = OUT / f"{name}.png"
            if "#" in path:  # this part of the page alone
                part = page.locator("#" + path.split("#")[1] + " + *")
                part.get_by_role("button", name="Pulsed").click()
                part.screenshot(path=str(png))
            else:
                page.evaluate("window.scrollTo(0, 0)")
                page.wait_for_timeout(800)
                page.screenshot(path=str(png))
            shrink(png)
            print(OUT / f"{name}.png")
        browser.close()


if __name__ == "__main__":
    main()

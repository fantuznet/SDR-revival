"""The TDOA panel: nodes, references and fixes, with the street map under them."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import json
import re

from test_dashboard import _blue_png, expect, go, log_in, page, server, show  # noqa: F401

FIXES = [
    {"time": f"2026-12-25T12:0{i}:00Z", "lat": 47.01 + i / 1000, "lon": 8.02, "ellipse_m": [90, 40, 30]}
    for i in range(3)
]  # fmt: skip


def with_fixes(page):
    def answer(route):
        body = json.loads(route.fetch().text())
        route.fulfill(content_type="application/json", body=json.dumps({**body, "fixes": FIXES}))

    page.route(re.compile(r".*/api/tdoa\?last=\d+$"), answer)


def test_tdoa_map_lies_on_the_street_map(page, server):
    asked = []

    def tile(route):
        asked.append(route.request.url)
        route.fulfill(status=200, content_type="image/png", body=_blue_png())

    page.route(re.compile(r".*/api/basemap/\d+/\d+/\d+$"), tile)
    with_fixes(page)
    log_in(page)
    go(page, "track")
    show(page, "#tdoa-map")
    tiles = page.locator("#tdoa-tiles image")
    expect(page.locator("#tdoa-map")).to_contain_text("pi-north")
    expect(tiles.first).to_have_attribute("href", re.compile("^blob:"))
    expect(page.locator("#tdoa-attrib")).to_contain_text("Test tile credit")
    expect(page.locator("#tdoa-note")).to_have_text("")
    assert 1 < len(asked) == tiles.count() <= 24
    # The tiles cover the drawing without a gap, and a node is where it is on them.
    placed = page.evaluate("""() => [...document.querySelectorAll("#tdoa-tiles image")].map((t) => ({
        tile: t.dataset.tile.split("/").map(Number),
        box: ["x", "y", "width", "height"].map((k) => +t.getAttribute(k))}))""")
    assert min(t["box"][0] for t in placed) <= 0 and min(t["box"][1] for t in placed) <= 0
    assert max(t["box"][0] + t["box"][2] for t in placed) >= 600
    assert max(t["box"][1] + t["box"][3] for t in placed) >= 420
    # pi-north is at 47.03, 8.01.
    x, y = page.evaluate("""() => {
        const c = [...document.querySelectorAll("#tdoa-marks circle")].find((c) => c.nextSibling?.textContent === "pi-north");
        return [+c.getAttribute("cx"), +c.getAttribute("cy")];
    }""")
    z = placed[0]["tile"][0]
    tx = (8.01 + 180) / 360 * 2**z
    ty = page.evaluate(
        "([z]) => (1 - Math.asinh(Math.tan(47.03 * Math.PI / 180)) / Math.PI) / 2 * 2 ** z", [z]
    )
    (under,) = [t for t in placed if t["tile"][1:] == [int(tx), int(ty)]]
    left, top, width, height = under["box"]
    assert abs(left + (tx % 1) * width - x) < 1.5 and abs(top + (ty % 1) * height - y) < 1.5
    # Off: the drawing alone, and the choice is kept for the next visit.
    page.uncheck("#tdoa-street")
    expect(tiles).to_have_count(0)
    expect(page.locator("#tdoa-attrib")).to_have_text("")
    asked.clear()
    page.reload()
    show(page, "#tdoa-map")
    expect(page.locator("#tdoa-map")).to_contain_text("pi-north")
    expect(page.locator("#tdoa-street")).not_to_be_checked()
    assert not asked
    page.check("#tdoa-street")
    expect(tiles.first).to_have_attribute("href", re.compile("^blob:"))


def test_tdoa_map_without_tiles_says_so_and_still_draws(page, server):
    with_fixes(page)  # the tile folder of the test server is empty
    log_in(page)
    go(page, "track")
    show(page, "#tdoa-map")
    expect(page.locator("#tdoa-note")).to_contain_text("No map tiles here")
    expect(page.locator("#tdoa-marks circle")).to_have_count(len(FIXES) + 4)
    expect(page.locator("#tdoa-marks ellipse")).to_have_count(1)

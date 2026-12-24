"""RF map: zoom, pan, the spot picker and typed places, on the real page."""

# Reuse the dashboard's browser and server fixtures.
# ruff: noqa: F811
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401

VIEW = "() => sdrbox.rfmap.view()"
# A map with a chessboard of scores: 5 x 5 cells, 15 km around 46.5, 7.0.
N = 5


def chessboard(route):
    """The demo town's answer with a known pattern, as a real place."""
    import json

    query = parse_qs(urlsplit(route.request.url).query)
    lat, lon = (float(query.get(k, [d])[0]) for k, d in (("lat", 46.5), ("lon", 7.0)))
    radius = float(query["radius"][0].rstrip("k")) * 1000
    body = json.loads(route.fetch(url=route.request.url + "&demo=1").text())
    dlat, dlon = radius / 111_320, radius / (111_320 * 0.68835)
    grid = [[float((i + j) % 2) for j in range(N)] for i in range(N)]
    body |= {
        "source": "store",
        "note": "",
        "cells": N,
        "centre": [lat, lon],
        "radius_m": radius,
        "bounds": {
            "north": lat + dlat,
            "south": lat - dlat,
            "west": lon - dlon,
            "east": lon + dlon,
        },
        "layers": {k: grid for k in body["layers"]} | {"measured_db": grid},
        "has_location": True,
        "spot": "lat" in query,
        "sites": [],
        "emitters": [],
        "lines": [],
    }
    route.fulfill(status=200, content_type="application/json", body=json.dumps(body))


@pytest.fixture
def rf(page, server):
    """The RF map panel with the chessboard, no real map and no overlays."""
    page.route(re.compile(r".*/api/rfmap\?.*"), chessboard)
    log_in(page)
    go(page, "spectrum")
    show(page, "#rm-card")
    expect(page.locator("#rm-summary")).to_contain_text("score at map centre", timeout=30000)
    page.select_option("#rm-map", "off")
    page.uncheck("#rm-overlay")
    page.locator("#rm-canvas").scroll_into_view_if_needed()
    yield page
    page.unroute_all(behavior="ignoreErrors")


def view(page):
    page.evaluate("() => new Promise(requestAnimationFrame)")
    return page.evaluate(VIEW)


def under(page, fx, fy):
    """The place under a point of the canvas (fractions of its size)."""
    b = view(page)["bounds"]
    return b["north"] - fy * (b["north"] - b["south"]), b["west"] + fx * (b["east"] - b["west"])


def point(page, fx, fy):
    box = page.locator("#rm-canvas").bounding_box()
    return box["x"] + fx * box["width"], box["y"] + fy * box["height"]


def test_heatmap_cells_sit_under_the_places_they_describe(rf):
    """The model's first and last cells are centred on its bounds: every cell
    is painted around its own place, not shifted by up to half a cell."""
    seen = rf.evaluate(
        """n => {
          const cv = document.getElementById("rm-canvas"), v = sdrbox.rfmap.view(), b = v.bounds, m = v.map;
          const ctx = cv.getContext("2d");
          const at = (lat, lon) => {
            const x = Math.round((lon - b.west) / (b.east - b.west) * cv.width);
            const y = Math.round((b.north - lat) / (b.north - b.south) * cv.height);
            return [...ctx.getImageData(x, y, 1, 1).data].join();
          };
          const dy = (m.north - m.south) / (n - 1), dx = (m.east - m.west) / (n - 1);
          const out = [];
          for (const [i, j] of [[0, 0], [0, 4], [1, 2], [4, 4], [3, 1]]) {
            const lat = m.north - i * dy, lon = m.west + j * dx;
            out.push([at(lat, lon), at(lat + 0.4 * dy, lon + 0.4 * dx), at(lat - 0.4 * dy, lon - 0.4 * dx)]);
          }
          return out;
        }""",
        N,
    )
    even, odd = seen[0][0], seen[2][0]
    assert even != odd
    assert [set(s) for s in seen] == [{even}, {even}, {odd}, {even}, {even}], seen


def test_zoom_buttons_go_closer_and_back_to_the_whole_map(rf):
    whole = view(rf)
    assert whole["whole"] and whole["map"]["north"] < whole["bounds"]["north"]
    expect(rf.locator("#rm-zfit")).to_be_disabled()
    rf.click("#rm-zin")
    near = view(rf)
    assert not near["whole"]
    assert near["r"] == pytest.approx(whole["r"] / 2, rel=1e-6)
    assert near["lat"] == pytest.approx(whole["lat"]) and near["lon"] == pytest.approx(whole["lon"])
    # A closer look at the same map, not another calculation.
    expect(rf.locator("#rm-canvas")).to_have_css("touch-action", "none")
    rf.click("#rm-zout")
    assert view(rf)["whole"]
    rf.click("#rm-zin")
    rf.click("#rm-zfit")
    assert view(rf)["whole"]
    expect(rf.locator("#rm-canvas")).to_have_css("touch-action", "auto")


def test_wheel_zooms_only_with_ctrl_and_keeps_the_place_under_the_pointer(rf):
    rf.mouse.move(*point(rf, 0.25, 0.4))
    before = view(rf)
    place = under(rf, 0.25, 0.4)
    # The plain wheel scrolls the page past the map.
    top = rf.evaluate("scrollY")
    rf.mouse.wheel(0, -120)
    rf.wait_for_function("t => scrollY !== t", arg=top)
    assert view(rf) == before
    rf.locator("#rm-canvas").scroll_into_view_if_needed()
    rf.mouse.move(*point(rf, 0.25, 0.4))
    rf.keyboard.down("Control")
    rf.mouse.wheel(0, -240)
    rf.wait_for_function("r => sdrbox.rfmap.view().r < r", arg=before["r"])
    rf.keyboard.up("Control")
    assert under(rf, 0.25, 0.4) == pytest.approx(place, abs=1e-3)  # about a pixel


def test_drag_moves_the_map_and_never_takes_a_reading(rf):
    asked = []
    rf.on("request", lambda r: asked.append(r.url) if r.url.endswith("/rfmap/measure") else None)
    rf.click("#rm-zin")
    place = under(rf, 0.5, 0.5)
    rf.evaluate("document.getElementById('rm-m-go').disabled = false")
    rf.select_option("#rm-m-where", "click")
    rf.evaluate("document.getElementById('rm-m-go').disabled = false")
    rf.locator("#rm-m-go").dispatch_event("click")
    rf.locator("#rm-canvas").scroll_into_view_if_needed()
    rf.mouse.move(*point(rf, 0.5, 0.5))
    rf.mouse.down()
    rf.mouse.move(*point(rf, 0.6, 0.4), steps=4)
    rf.mouse.up()
    assert under(rf, 0.6, 0.4) == pytest.approx(place, abs=5e-4)
    rf.wait_for_timeout(200)
    assert asked == []


def test_keyboard_moves_and_zooms_the_focused_map(rf):
    canvas = rf.locator("#rm-canvas")
    canvas.focus()
    start = view(rf)
    canvas.press("+")
    near = view(rf)
    assert near["r"] < start["r"]
    canvas.press("ArrowRight")
    canvas.press("ArrowUp")
    moved = view(rf)
    assert moved["lon"] > near["lon"] and moved["lat"] > near["lat"]
    canvas.press("-")
    assert view(rf)["r"] == pytest.approx(start["r"], rel=1e-6)
    canvas.press("0")
    assert view(rf)["whole"]


def test_two_fingers_pinch(rf):
    rf.click("#rm-zin")
    before = view(rf)
    rf.evaluate(
        """() => {
          const cv = document.getElementById("rm-canvas"), r = cv.getBoundingClientRect();
          const send = (type, id, fx, fy) => cv.dispatchEvent(new PointerEvent(type, {pointerId: id,
            pointerType: "touch", bubbles: true, cancelable: true, button: 0,
            clientX: r.left + fx * r.width, clientY: r.top + fy * r.height}));
          send("pointerdown", 11, .4, .5); send("pointerdown", 12, .6, .5);
          send("pointermove", 11, .3, .5); send("pointermove", 12, .7, .5);
          send("pointerup", 11, .3, .5); send("pointerup", 12, .7, .5);
        }"""
    )
    after = view(rf)
    assert after["r"] == pytest.approx(before["r"] / 2, rel=0.01)
    assert (after["lat"], after["lon"]) == pytest.approx((before["lat"], before["lon"]), abs=1e-4)


def test_map_this_view_calculates_the_area_on_screen(rf):
    go_view = rf.locator("#rm-view-go")
    expect(go_view).to_be_hidden()
    rf.click("#rm-zin")
    rf.click("#rm-zin")
    canvas = rf.locator("#rm-canvas")
    canvas.press("ArrowRight")
    canvas.press("ArrowRight")
    seen = view(rf)
    expect(go_view).to_have_text("Map this view (5 km around)")
    with rf.expect_request(re.compile(r"/api/rfmap\?")) as asked:
        go_view.click()
    query = parse_qs(urlsplit(asked.value.url).query)
    assert query["radius"] == ["5k"]
    assert float(query["lat"][0]) == pytest.approx(seen["lat"], abs=1e-4)
    assert float(query["lon"][0]) == pytest.approx(seen["lon"], abs=1e-4)
    expect(rf.locator("#rm-spot")).to_contain_text("Mapping a spot, not the box")
    rf.wait_for_function("() => sdrbox.rfmap.view().whole && sdrbox.rfmap.view().r < 8000")
    expect(go_view).to_be_hidden()
    # The same place on another band keeps the closer look.
    rf.click("#rm-zin")
    near = view(rf)
    with rf.expect_response(re.compile(r"/api/rfmap\?")):
        rf.select_option("#rm-band", "435M")
    expect(rf.locator("#rm-go")).to_be_enabled()
    rf.wait_for_timeout(200)
    assert view(rf) == near


def test_picker_opens_on_what_the_map_shows_and_outlines_the_area(rf):
    rf.click("#rm-zin")
    near = view(rf)
    rf.click("#rm-locate")
    picking = view(rf)
    assert picking["r"] == pytest.approx(near["r"]) and picking["lat"] == pytest.approx(near["lat"])
    expect(rf.locator("#rm-legend")).to_contain_text("15 km around")
    # Another radius only redraws the outline while picking.
    asked = []
    rf.on("request", lambda r: asked.append(r.url) if "/api/rfmap?" in r.url else None)
    rf.select_option("#rm-radius", "5k")
    expect(rf.locator("#rm-legend")).to_contain_text("5 km around")
    # The plain wheel zooms here, around the pointer.
    rf.locator("#rm-canvas").scroll_into_view_if_needed()
    rf.mouse.move(*point(rf, 0.7, 0.3))
    place = under(rf, 0.7, 0.3)
    rf.mouse.wheel(0, -240)
    rf.wait_for_function("r => sdrbox.rfmap.view().r < r", arg=picking["r"])
    assert under(rf, 0.7, 0.3) == pytest.approx(place, abs=1e-3)
    # Enter puts the mark at the middle, Escape leaves the picker.
    rf.locator("#rm-canvas").press("Enter")
    middle = view(rf)
    assert float(rf.locator("#rm-lat").input_value()) == pytest.approx(middle["lat"], abs=1e-5)
    rf.locator("#rm-canvas").press("Escape")
    expect(rf.locator("#rm-pick")).to_be_hidden()
    assert view(rf) == near
    rf.wait_for_timeout(200)
    assert asked == []


def test_picker_takes_a_typed_place_or_locator(rf):
    rf.click("#rm-locate")
    place = rf.locator("#rm-goto")
    place.fill("JN36ml")
    place.press("Enter")
    expect(rf.locator("#rm-lat")).to_have_value("46.47917")
    expect(rf.locator("#rm-lon")).to_have_value("7.04167")
    expect(rf.locator("#rm-legend")).to_contain_text("JN36ml")
    place.fill("somewhere")
    place.press("Enter")
    expect(rf.locator("#rm-pick-err")).to_contain_text("not coordinates")
    expect(rf.locator("#rm-find")).to_be_visible()
    expect(rf.locator("#rm-lat")).to_have_value("46.47917")
    place.fill("47°22'12\"N 8°32'24\"E")
    place.press("Enter")
    expect(rf.locator("#rm-pick-err")).to_have_text("")
    expect(rf.locator("#rm-find")).to_be_hidden()
    expect(rf.locator("#rm-lat")).to_have_value("47.37")
    expect(rf.locator("#rm-lon")).to_have_value("8.54")


def test_picker_finds_a_place_by_name_only_when_asked(rf):
    asked = []

    def geocoder(route):
        asked.append(route.request.post_data_json)
        found = [
            {"name": "Made-up Hill, <b>Some</b> Valley", "kind": "peak", "lat": 46.6, "lon": 7.1},
            {"name": "Made-up Hill, Far Away", "kind": "village", "lat": -33.5, "lon": 18.2},
        ]
        body = {"places": found if len(asked) == 1 else [], "credit": "Place search: made up"}
        route.fulfill(status=200, json=body)

    rf.route("**/api/rfmap/place", geocoder)
    rf.click("#rm-locate")
    place = rf.locator("#rm-goto")
    place.fill("made-up hill")
    expect(rf.locator("#rm-find-note")).to_be_hidden()
    place.press("Enter")
    # Nothing leaves the box before the button, which says where the name goes.
    expect(rf.locator("#rm-find-note")).to_contain_text("nominatim.openstreetmap.org")
    assert not asked
    rf.click("#rm-find")
    found = rf.locator("#rm-found button")
    expect(found).to_have_count(2)
    expect(found.first).to_contain_text("Made-up Hill, <b>Some</b> Valley (peak)")
    expect(rf.locator("#rm-found")).to_contain_text("Place search: made up")
    assert asked == [{"name": "made-up hill"}]
    found.first.click()
    expect(rf.locator("#rm-lat")).to_have_value("46.6")
    expect(rf.locator("#rm-lon")).to_have_value("7.1")
    expect(rf.locator("#rm-found")).to_be_hidden()
    place.fill("nowhere")
    place.press("Enter")
    rf.click("#rm-find")
    expect(rf.locator("#rm-pick-err")).to_contain_text("No place called")


PLACES = {
    "46.51, 7.0": [46.51, 7.0],
    "  -34.75 -58.5 ": [-34.75, -58.5],
    "46,51; 7,02": [46.51, 7.02],
    "46,51 7,02": [46.51, 7.02],
    "46.51N 7.02W": [46.51, -7.02],
    "S 34.6 W 58.4": [-34.6, -58.4],
    "46° 30.6' N, 7° 1.2' E": [46.51, 7.02],
    "jn36": [46.5, 7.0],
    "geo:46.51,7.02?z=14": [46.51, 7.02],
    "https://www.openstreetmap.org/#map=15/46.51/7.02": [46.51, 7.02],
    "https://www.openstreetmap.org/?mlat=46.51&mlon=7.02#map=15/46.6/7.1": [46.51, 7.02],
    "https://www.google.com/maps/@46.51,7.02,15z": [46.51, 7.02],
    "91, 7": None,
    "46.51, 181": None,
    "46.51": None,
    "ZZ99": None,
    "JN": None,
    "": None,
    "1 2 3": None,
    "7.0E": None,
    "7.0E 8.0E": None,
}


def test_typed_places(page):
    got = page.evaluate("all => all.map(t => sdrboxPlace.parse(t))", list(PLACES))
    want = [v if v is None else pytest.approx(v, abs=1e-5) for v in PLACES.values()]
    assert got == want
    assert page.evaluate("sdrboxPlace.locator(46.51, 7.02)") == "JN36mm"
    # Bern to Zurich: 95 km to the east-north-east.
    km, deg = page.evaluate("sdrboxPlace.between([46.948, 7.447], [47.377, 8.541])")
    assert km == pytest.approx(95.5, abs=1) and deg == pytest.approx(60, abs=1)

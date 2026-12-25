"""The kiosk's map: tracks of the last hour on the street map, made for fingers."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import json
import re
import time

from test_dashboard import _blue_png, expect, open_kiosk, page, server  # noqa: F401


def track(ident, kind, points, **more):
    now = time.time()
    return {
        "id": f"{kind}:{ident}",
        "kind": kind,
        "layer": kind,
        "ident": ident,
        "label": None,
        "last": now - 5,
        "points": [[now - 5 - 60 * (len(points) - 1 - i), *p] for i, p in enumerate(points)],
        **more,
    }


def with_traffic(page, near_only=False, extra=()):
    """An aircraft 22 km north of the box flying east, a car 3 km away and a far ship."""
    asked = []
    layers = {
        "adsb": [
            track(
                "4b1805",
                "adsb",
                [[47.57, 8.40, 9000], [47.57, 8.54, 9500]],
                label="SWR123",
                course=90,
                speed_kmh=800,
                alt_m=9500,
                km=22.2,
                bearing=0,
            )
        ],
        "aprs": [
            track("HB9XYZ-9", "aprs", [[47.35, 8.57, None]], km=3.2, bearing=134),
            *extra,
        ],
        "ais": []
        if near_only
        else [track("269000001", "ais", [[45.0, 8.54, None]], km=263.5, bearing=180)],
    }

    def answer(route):
        asked.append(route.request.url)
        body = {"home": {"lat": 47.37, "lon": 8.54}, "layers": layers, "notes": []}
        route.fulfill(content_type="application/json", body=json.dumps(body))

    page.route(re.compile(r".*/api/map/traffic\?"), answer)
    return asked


def open_map(page, server):
    open_kiosk(page, server)
    page.set_viewport_size({"width": 800, "height": 480})
    page.locator("#tabs button", has_text="Map").click()


def spot(page, ident):
    return page.evaluate(
        "(id) => document.querySelector(`#map [data-id='${id}']`).getAttribute('transform')", ident
    )


def test_map_shows_tracks_with_course_and_trail(page, server):
    asked = with_traffic(page)
    open_map(page, server)
    expect(page.locator("#map")).to_contain_text("SWR123")
    expect(page.locator("#map-legend")).to_contain_text("3 positions, last hour")
    assert spot(page, "adsb:4b1805").endswith("rotate(90)")
    expect(page.locator("#map polyline")).to_have_count(1)  # only the aircraft moved
    assert all("window=3600" in url for url in asked)
    # Live updates arrive every second; the drawing changes only with new positions.
    page.evaluate("document.querySelector('#map [data-id]').dataset.kept = 'yes'")
    page.wait_for_timeout(2500)
    expect(page.locator("#map [data-kept]")).to_have_count(1)


def test_map_zooms_and_tells_about_a_tapped_marker(page, server):
    with_traffic(page)
    open_map(page, server)
    expect(page.locator("#map")).to_contain_text("400 km")  # far enough for the ship
    for _ in range(4):
        page.locator("#map-in").click()
    expect(page.locator("#map")).to_contain_text("25 km")
    expect(page.locator("#map [data-id='ais:269000001']")).to_have_count(0)
    page.locator("#map [data-id='adsb:4b1805']").click()
    info = page.locator("#map-info")
    expect(info).to_contain_text("SWR123")
    expect(info).to_contain_text("9500 m")
    expect(info).to_contain_text("800 km/h")
    expect(info).to_contain_text("22.2 km")
    page.locator("#map-fit").click()
    expect(page.locator("#map")).to_contain_text("400 km")
    # A tap beside the markers closes it.
    page.locator("#map").click(position={"x": 100, "y": 200})
    expect(info).to_be_hidden()
    page.locator("#map [data-id='ais:269000001']").click()
    expect(info).to_contain_text("263.5 km away, 180°")
    info.click()  # and so does a tap on the text
    expect(info).to_be_hidden()
    for button in ("#map-in", "#map-out", "#map-fit"):
        size = page.locator(button).bounding_box()
        assert size["width"] >= 44 and size["height"] >= 44, button


def name_boxes(page):
    """The names on the map with where each is drawn: {name: [left, top, right, bottom]}."""
    return page.evaluate(
        """() => Object.fromEntries([...document.querySelectorAll('#map text[data-name]')].map((t) => {
             const r = t.getBoundingClientRect();
             return [t.textContent, [r.left, r.top, r.right, r.bottom]];
           }))"""
    )


def overlapping(boxes):
    items = sorted(boxes.items())
    return [
        (a, b)
        for i, (a, p) in enumerate(items)
        for b, q in items[i + 1 :]
        if p[0] < q[2] and q[0] < p[2] and p[1] + 3 < q[3] and q[1] + 3 < p[3]
    ]


def test_names_never_lie_on_each_other(page, server):
    # Eight more cars in the same street: every marker is there, a name only where it fits.
    cars = [
        track(f"HB9AB{c}-7", "aprs", [[47.35 + i / 1000, 8.571, None]], km=3.1, bearing=133)
        for i, c in enumerate("CDEFGHIJ")
    ]
    for i, car in enumerate(cars):
        car["points"][0][0] -= 60 * (i + 1)
    with_traffic(page, extra=cars)
    open_map(page, server)
    expect(page.locator("#map [data-id^='aprs:']")).to_have_count(9)
    boxes = name_boxes(page)
    assert "HB9XYZ-9" in boxes and "SWR123" in boxes  # the newest ones come first
    assert 3 <= len(boxes) < 11
    assert not overlapping(boxes)
    # The oldest car had no room; a tapped marker always has its name.
    assert "HB9ABJ-7" not in boxes
    page.evaluate("mapPick = 'aprs:HB9ABJ-7'; drawMapTab()")
    boxes = name_boxes(page)
    assert "HB9ABJ-7" in boxes
    assert not overlapping(boxes)


def test_map_lies_on_the_street_map(page, server):
    page.route(
        re.compile(r".*/api/basemap/\d+/\d+/\d+$"),
        lambda route: route.fulfill(status=200, content_type="image/png", body=_blue_png()),
    )
    with_traffic(page, near_only=True)
    open_map(page, server)
    tiles = page.locator("#map-tiles image")
    expect(tiles.first).to_have_attribute("href", re.compile("^blob:"))
    expect(page.locator("#map-attrib")).to_contain_text("Test tile credit")
    boxes = page.evaluate("""() => [...document.querySelectorAll("#map-tiles image")].map(
        (t) => ["x", "y", "width", "height"].map((k) => +t.getAttribute(k)))""")
    wide, high = page.evaluate("[$('map').clientWidth, $('map').clientHeight]")
    assert min(b[0] for b in boxes) <= 0 and max(b[0] + b[2] for b in boxes) >= wide
    assert min(b[1] for b in boxes) <= 0 and max(b[1] + b[3] for b in boxes) >= high


def test_map_slide_of_the_screensaver(page, server):
    with_traffic(page)
    open_kiosk(page, server, "idle=1&slide=30&slides=map")
    expect(page.locator("#saver")).to_be_visible(timeout=10000)
    expect(page.locator("#saver [data-map]")).to_contain_text("SWR123", timeout=10000)

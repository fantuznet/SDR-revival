"""Sender links and the selected traffic trail in the simulated dashboard."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import re
import time
from urllib.parse import parse_qs, quote, urlsplit

from test_dashboard import expect, go, log_in, page, server, show  # noqa: F401


def test_sender_links_from_feed_tracks_and_callsigns(page):
    log_in(page)
    row = page.locator("#feed .msg").filter(has=page.locator(".fv-id", has_text="4b1805")).first
    chip = row.locator(".fv-chips a")
    expect(chip).to_have_attribute("href", "/map?focus=adsb%3A4b1805", timeout=30000)
    row.locator(".fv-id").click()
    expect(page.locator("#tk-detail a[href^='/map']")).to_have_attribute(
        "href", "/map?focus=adsb%3A4b1805&window=86400", timeout=30000
    )
    expect(page.locator("#tk-table tr[data-track='adsb:4b1805'] a")).to_have_attribute(
        "href", "/map?focus=adsb%3A4b1805&window=21600"
    )
    go(page, "ham")
    show(page, "#cs-table")
    page.locator("#cs-table tr[data-call='HB9XYZ-9']").click()
    page.locator("#cs-detail a[href^='/map']").click()
    expect(page.locator("#detail")).to_contain_text("HB9XYZ-9")
    expect(page.locator("#detail")).to_contain_text("No path yet")
    expect(page.locator("#window")).to_have_value("604800")
    assert page.evaluate("sdrmap.state().view.lat") == 47


def test_focus_draws_only_valid_positions_and_respects_manual_navigation(page, server):
    log_in(page)
    page.evaluate(
        """localStorage.setItem("sdrbox.map", JSON.stringify({window:"900", trail:"-1",
            layers:{aprs:false, sats:false}, basemap:"off", overlays:{night:false, rings:false}}))"""
    )
    now = time.time()
    ident = 'obj:A & "B"'
    key = "aprs:" + ident
    track = {
        "id": key,
        "layer": "aprs",
        "ident": ident,
        "stations": ["simulated"],
        "count": 4,
        "points": [
            [now - 5100, 42, -2],
            [now - 4500, 42, -1],
            [now - 10, 0, 0],
            [now - 5, None, 1],
        ],
    }
    traffic = {"until": now, "since": now - 21600, "window": 21600, "layers": {"aprs": [track]}}
    page.route("**/api/map/traffic?*", lambda route: route.fulfill(json=traffic))
    page.goto(server["url"] + "/map?focus=" + quote(key) + "&window=21600")
    expect(page.locator("#detail")).to_contain_text(ident)
    expect(page.locator("#detail")).to_contain_text("stale")
    expect(page.locator("#detail")).to_contain_text("2 positions")
    expect(page.locator("#list-body tr.sel")).to_have_count(1)
    expect(page.locator("input[data-layer=aprs]")).to_be_checked()
    expect(page.locator("#window")).to_have_value("21600")
    assert page.evaluate("sdrmap.state().view") == {"lat": 42, "lon": -1, "z": 9}
    # Sample the path west of the marker. Disable satellites in this fixture
    # because a moving footprint can shade this pixel even with the path hidden.
    path_visible = """() => {
        const c = document.querySelector("#map");
        return !!c.getContext("2d").getImageData(c.width/2 - 40, c.height/2, 1, 1).data[3];
    }"""
    page.wait_for_function(path_visible)
    page.locator("#d-path").uncheck()
    page.wait_for_function("() => !(" + path_visible + ")()")
    page.locator("input[data-overlay=grid]").check()
    prefs = page.evaluate("JSON.parse(localStorage.getItem('sdrbox.map'))")
    assert prefs["window"] == "900" and not prefs["layers"]["aprs"]
    page.locator("#map").press("ArrowRight")
    lon = page.evaluate("sdrmap.state().view.lon")
    assert lon > -1
    page.locator("#time").fill("0")
    expect(page.locator("#detail")).to_be_hidden()
    expect(page.locator("#focus-note")).to_contain_text("replay time")
    page.locator("#live").click()
    expect(page.locator("#detail")).to_be_visible()
    assert page.evaluate("sdrmap.state().view.lon") == lon
    page.locator("#d-close").click()
    assert "focus=" not in page.url


def test_absent_or_malformed_focus_leaves_a_usable_map(page, server):
    log_in(page)
    key = "aprs:<b>absent</b>"
    page.goto(server["url"] + "/map?focus=" + quote(key) + "&window=999999999")
    expect(page.locator("#focus-note")).to_contain_text("No position for " + key)
    expect(page.locator("#focus-note b")).to_have_count(0)
    expect(page.locator("#window")).to_have_value("3600")
    expect(page.locator("#detail")).to_be_hidden()
    page.goto(server["url"] + "/map?focus=aprs%3A" + "a" * 161)
    expect(page.locator("#focus-note")).to_contain_text("Invalid sender")
    page.locator("#list-body tr", has_text="HB9DMO-9").click()
    expect(page.locator("#detail")).to_contain_text("HB9DMO-9")
    expect(page.locator("#focus-note")).to_be_hidden()


def test_reported_accuracy_does_not_follow_a_track_back_in_time(page, server):
    log_in(page)
    now = time.time()
    track = {
        "id": "acars:TEST01",
        "layer": "other",
        "ident": "TEST01",
        "stations": ["simulated"],
        "count": 2,
        "points": [[now - 2700, 42, -1, 9000], [now - 5, 43, -1, 8600]],
        "adsc": {"below_nm": 0.25},
    }
    traffic = {"until": now, "since": now - 3600, "window": 3600, "layers": {"other": [track]}}
    page.route("**/api/map/traffic?*", lambda route: route.fulfill(json=traffic))
    page.goto(server["url"] + "/map?focus=acars%3ATEST01")
    detail = page.locator("#detail")
    expect(detail).to_contain_text("ADS-C aircraft report")
    expect(detail).to_contain_text("< 0.25 NM")
    page.locator("#time").fill("500")
    expect(detail).to_contain_text("42.00000")
    expect(detail).not_to_contain_text("Reported accuracy")


def test_a_balloon_shows_where_it_will_land(page, server):
    log_in(page)
    page.evaluate(
        """localStorage.setItem("sdrbox.map", JSON.stringify({layers:{sats:false, nodes:false},
            basemap:"off", overlays:{night:false, rings:false, labels:false}}))"""
    )
    now = time.time()
    landing = {
        "lat": 42.0, "lon": -1.4, "radius_km": 6.5, "time": now + 1800, "phase": "climbing",
        "km": 12.3, "bearing": 88, "burst_m": 30000, "path": [[42.0, -1.0], [42.0, -1.2], [42.0, -1.4]],
    }  # fmt: skip
    track = {
        "id": "other:S1234567",
        "layer": "other",
        "ident": "S1234567",
        "stations": ["simulated"],
        "count": 2,
        "points": [[now - 60, 42, -0.99, 9000], [now - 5, 42, -1, 8600]],
        "landing": landing,
    }
    traffic = {"until": now, "since": now - 3600, "window": 3600, "layers": {"other": [track]}}
    page.route("**/api/map/traffic?*", lambda route: route.fulfill(json=traffic))
    page.goto(server["url"] + "/map?focus=other%3AS1234567#42,-1.2,10")
    detail = page.locator("#detail")
    expect(detail).to_contain_text("Expected landing")
    expect(detail).to_contain_text("42.0000, -1.4000")
    expect(detail).to_contain_text("within 6.5 km")
    expect(detail).to_contain_text("12.3 km, 88° from the box")
    expect(detail).to_contain_text("if it bursts at 30 km")
    when = page.evaluate(
        "t => new Date(t * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})",
        landing["time"],
    )
    expect(detail).to_contain_text(when)
    # The way down is drawn west of the balloon, where it has not been.
    page.wait_for_function(
        """() => {
        const c = document.querySelector("#map"), d = c.width / c.clientWidth;
        const row = c.getContext("2d").getImageData(c.width / 2 - 60 * d, c.height / 2, 60 * d, 1).data;
        return row.some((v, i) => i % 4 === 3 && v);
    }"""
    )
    page.locator("#time").fill("990")  # the past needs no forecast
    expect(detail).not_to_contain_text("Expected landing")


def test_a_busy_map_asks_for_the_part_in_view(page, server):
    """More decodes than one answer may read: trafficmap.py then reads those in view."""
    log_in(page)
    now, asked = time.time(), []

    def answer(route):
        area = parse_qs(urlsplit(route.request.url).query).get("area", [None])[0]
        asked.append(area)
        south, west, north, east = map(float, area.split(",")) if area else (None,) * 4
        ship = {"id": "ais:269000001", "layer": "ais", "ident": "269000001", "count": 1,
                "stations": ["simulated"], "points": [[now - 5, 42.0, -1.0]]}  # fmt: skip
        seen = area is None or (south < 42 < north and west < -1 < east)
        route.fulfill(
            json={
                "until": now,
                "since": now - 3600,
                "window": 3600,
                "truncated": area is None,
                "area": area and {"south": south, "west": west, "north": north, "east": east},
                "layers": {"ais": [ship] if seen else []},
                "notes": ["Busy window: said by the box"],
            }
        )

    page.route("**/api/map/traffic?*", answer)
    page.goto(server["url"] + "/map#42,-1,9")
    expect(page.locator("#notes")).to_contain_text("Busy window")
    page.wait_for_function("() => sdrmap.state().traffic?.area")
    assert asked[0] is None  # to see where there is something at all
    south, west, north, east = map(float, asked[1].split(","))
    assert south < 42 < north and west < -1 < east and north - south < 5
    # A small move stays within what was read, a large one does not.
    count = len(asked)
    page.locator("#map").press("ArrowRight")
    page.wait_for_timeout(700)
    assert len(asked) == count
    page.locator("#list-body tr", has_text="269000001").click()
    for _ in range(14):
        page.locator("#map").press("ArrowUp")
    page.wait_for_function("(n) => sdrmap.state().traffic.area?.south > n", arg=42)
    assert float(asked[-1].split(",")[0]) > 42
    expect(page.locator("#focus-note")).to_contain_text("269000001 is not in the part in view")
    page.wait_for_timeout(700)
    assert len(asked) <= count + 3  # after the move has ended, and never in a loop


def test_messages_from_around_a_place(page, server):
    log_in(page)
    page.goto(server["url"] + "/map?focus=aprs%3AHB9XYZ-9&window=604800")
    page.locator("#detail a", has_text="Messages from around here").click()
    expect(page.locator("#msg-near")).to_have_value(re.compile(r"^4\d\.\d+, \d\.\d+$"))
    expect(page.locator("#msg-km")).to_have_value("5")
    expect(page.locator("#msg-total")).to_contain_text("matching", timeout=15000)
    expect(page.locator("#msg-table")).to_contain_text("HB9XYZ-9")
    expect(page.locator("#msg-csv")).to_have_attribute("href", re.compile("[?&]near=4.*km=5"))
    page.locator("#msg-near").fill("-33.9, 18.4")
    page.locator("#msg-near").press("Enter")
    expect(page.locator("#msg-total")).to_contain_text("Showing 0 of 0")
    page.locator("#msg-near").fill("")
    page.locator("#msg-near").press("Enter")
    expect(page.locator("#msg-km")).to_be_hidden()
    expect(page.locator("#msg-table")).to_contain_text("HB9XYZ-9")

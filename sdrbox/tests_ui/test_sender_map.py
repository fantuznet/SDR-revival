"""Sender links and the selected traffic trail in the simulated dashboard."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import time
from urllib.parse import quote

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

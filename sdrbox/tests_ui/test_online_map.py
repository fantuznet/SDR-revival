"""The map's layer of missed aircraft: nothing is asked before the button is pressed."""

# Imported pytest fixtures intentionally share names with test parameters.
# ruff: noqa: F811

import os

from test_dashboard import expect, log_in, page, server  # noqa: F401


def test_missed_aircraft_on_the_map(page, server):
    log_in(page)
    asked = []
    page.on(
        "request", lambda r: asked.append((r.method, r.url)) if "adsb/online" in r.url else None
    )
    page.goto(server["url"] + "/map")
    expect(page.locator("#map-live")).to_contain_text("live", timeout=15000)
    box = page.locator('[data-layer="online"]')
    expect(box).not_to_be_checked()
    assert not asked
    box.check()
    key = page.locator("#online-key")
    expect(key).to_contain_text("given to 0.1°")
    expect(key.locator("a")).to_have_attribute("href", "https://adsb.fi/")
    assert {method for method, _ in asked} == {"GET"}
    key.get_by_text("Compare 10 min").click()
    expect(key).to_contain_text("aircraft in sight heard", timeout=60_000)
    if folder := os.environ.get("SHOTS"):
        page.wait_for_timeout(40_000)
        page.screenshot(path=f"{folder}/online.png")
    key.get_by_text("Stop").click()
    expect(key.get_by_text("Compare 10 min")).to_be_visible()


def test_the_antenna_meter(page, server):
    log_in(page)
    page.goto(server["url"] + "/map")
    page.locator('[data-layer="online"]').check()
    key = page.locator("#meter-key")
    key.get_by_text("Antenna meter").click()
    expect(key).to_contain_text("Waiting for a ground station")
    expect(key.get_by_text("Set to zero")).to_be_disabled()
    expect(key).to_contain_text("dBFS", timeout=40_000)
    key.get_by_text("Set to zero").click()
    expect(key.locator("b")).to_contain_text(" dB", timeout=5000)
    if folder := os.environ.get("SHOTS"):
        page.wait_for_timeout(7000)
        page.locator("#layers").screenshot(path=f"{folder}/meter.png")
    key.get_by_text("Close").click()
    expect(key.get_by_text("for turning and moving it")).to_be_visible()


def test_without_a_position_it_says_what_it_works_with(page, server):
    log_in(page)
    about = {"aircraft": 11, "needs": 25}

    def online(route):
        said = route.fetch().json()
        route.fulfill(json={**said, "place": "km" in about, "about": about})

    def traffic(route):
        route.fulfill(json={**route.fetch().json(), "home": None})

    page.route("**/api/adsb/online", online)
    page.route("**/api/map/traffic*", traffic)
    page.route("**/api/location", lambda r: r.fulfill(json={"location": None, "stations": []}))
    page.goto(server["url"] + "/map")
    page.locator('[data-layer="online"]').check()
    key = page.locator("#online-key")
    expect(key).to_contain_text("from about 25 aircraft")
    expect(key).to_contain_text("11 so far")
    about = {"lat": 46.9, "lon": 7.4, "km": 8.0, "aircraft": 40}
    page.reload()
    expect(key).to_contain_text("From 40 aircraft the antenna is within about 8 km", timeout=15000)
    expect(key.get_by_text("Compare 10 min")).to_be_visible()
    if folder := os.environ.get("SHOTS"):
        page.wait_for_timeout(1500)
        page.screenshot(path=f"{folder}/about.png")

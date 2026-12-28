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
    with page.expect_response(
        lambda r: r.url.endswith("/api/adsb/online") and r.request.method == "POST"
    ) as started:
        key.get_by_text("Compare 10 min").click()
    assert started.value.ok and started.value.json()["running"]
    expect(key.get_by_text("Stop")).to_be_visible()
    # An aircraft must be present for 30 s. Both the receiver and the map
    # sample every 15 s independently. The 30 s observation can fall just
    # short, then a map poll can precede the 45 s update. Leave one poll
    # of scheduling margin beyond 60 s, and require an actual refresh.
    expect(key).to_contain_text("aircraft in sight heard", timeout=75_000)
    methods = [method for method, _ in asked]
    assert "GET" in methods[methods.index("POST") + 1 :]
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


def test_without_a_position_it_asks_for_one(page, server):
    log_in(page)

    def online(route):
        route.fulfill(json={**route.fetch().json(), "place": False})

    page.route("**/api/adsb/online", online)
    page.goto(server["url"] + "/map")
    page.locator('[data-layer="online"]').check()
    key = page.locator("#online-key")
    expect(key).to_contain_text("Set the antenna’s position on the RF map first")
    expect(key.get_by_text("Compare 10 min")).to_have_count(0)
